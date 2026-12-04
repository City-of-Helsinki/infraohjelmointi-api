import json
from datetime import date, timedelta
from unittest.mock import patch

from dateutil.relativedelta import relativedelta
from django.db import DatabaseError
from django.test import TestCase
from helusers.models import ADGroup
from rest_framework.test import APIClient

from infraohjelmointi_api.models import (
    AuditLog,
    ConstructionHandover,
    Person,
    Project,
    ProjectPhase,
    ProjectProgramme,
    ProjectProgrammeBasicInfo,
    ProjectProgrammer,
    TalpaProjectOpening,
    Task,
    User,
)
from infraohjelmointi_api.services.PersonalDataRetentionService import (
    clear_personal_data,
    is_past_retention,
    overdue_projects,
    personal_data_summary,
)

ADMIN_GROUP = "sg_kymp_sso_io_admin"


def _years_ago(years: int, extra_days: int = 0) -> date:
    return date.today() - relativedelta(years=years) + timedelta(days=extra_days)


class PersonalDataRetentionFixtureMixin:
    def _make_person(self, first, last):
        return Person.objects.create(
            firstName=first, lastName=last, email=f"{last.lower()}@example.com",
            title="Title", phone="0401234567",
        )

    def _phase(self, value):
        phase, _ = ProjectPhase.objects.get_or_create(value=value)
        return phase

    def _make_project(self, name, warranty_end, phase="warrantyPeriod", **links):
        return Project.objects.create(
            name=name, description="Test", estWarrantyPhaseEnd=warranty_end,
            phase=self._phase(phase), **links
        )

    def _make_full_project(self, name, warranty_end, phase="warrantyPeriod"):
        """Project with personal data in every category the retention job clears."""
        planner = self._make_person("Pekka", f"Planner{name}")
        construction = self._make_person("Kalle", f"Builder{name}")
        other = self._make_person("Olli", f"Other{name}")
        favourite = self._make_person("Fanny", f"Fav{name}")
        talpa_author = self._make_person("Tiina", f"Talpa{name}")
        programmer = ProjectProgrammer.objects.create(firstName="Ada", lastName=f"Coder{name}")
        project = self._make_project(
            name, warranty_end, phase=phase,
            personPlanning=planner,
            personConstruction=construction,
            personProgramming=programmer,
        )
        project.otherPersons.add(other)
        project.favPersons.add(favourite)

        handover = ConstructionHandover.objects.create(
            project=project,
            personPlanning=planner,
            personFinancing=programmer,
            constructionProjectManager=construction,
        )
        handover.name = "Edited handover"
        handover.save()
        Task.objects.create(
            projectId=project, taskType="task", person=other,
            realizedCost=0, plannedCost=0, riskAssessment="",
        )
        programme = ProjectProgramme.objects.create(project=project)
        basic_info = ProjectProgrammeBasicInfo.objects.create(
            project_programme=programme,
            personsInvolved="Pekka Planner",
            projectProgrammeCompiler="Kalle Builder",
            inspector="Olli Other",
        )
        basic_info.summary = "Edited summary"
        basic_info.save()
        talpa = TalpaProjectOpening.objects.create(
            project=project,
            subject="Uusi",
            responsiblePerson="Tiina Talpa",
            responsiblePersonEmail="tiina.talpa@example.com",
            responsiblePersonPhone="0407654321",
            createdBy=talpa_author,
            updatedBy=talpa_author,
        )
        return project, {
            "talpa": talpa,
            "talpaAuthor": talpa_author,
            "planner": planner,
            "construction": construction,
            "other": other,
            "favourite": favourite,
            "programmer": programmer,
            "handover": handover,
        }


class PersonalDataRetentionServiceTests(PersonalDataRetentionFixtureMixin, TestCase):
    def test_overdue_lists_only_projects_past_five_years_with_personal_data(self):
        due, _ = self._make_full_project("Due", _years_ago(5, extra_days=-1))
        self._make_project("Not yet due", _years_ago(4))
        self._make_project("Due but empty", _years_ago(6))
        self._make_project("No warranty end", None)
        self._make_full_project("Stale estimate", _years_ago(6), phase="construction")

        overdue_ids = [project.id for project, _ in overdue_projects()]

        self.assertEqual(overdue_ids, [due.id])

    def test_exactly_five_years_after_warranty_end_is_due(self):
        project, _ = self._make_full_project("Boundary", _years_ago(5))

        self.assertTrue(is_past_retention(project))
        self.assertIn(project.id, [p.id for p, _ in overdue_projects()])

    def test_completed_project_is_due(self):
        project, _ = self._make_full_project("Completed", _years_ago(6), phase="completed")

        self.assertTrue(is_past_retention(project))
        self.assertIn(project.id, [p.id for p, _ in overdue_projects()])

    def test_project_before_warranty_phase_is_not_due(self):
        project, _ = self._make_full_project("Construction", _years_ago(6), phase="construction")

        self.assertFalse(is_past_retention(project))

    def test_leap_day_warranty_end_is_due_on_the_same_day_in_list_and_confirm(self):
        project = self._make_project("Leap", date(2020, 2, 29))
        planner = self._make_person("Lea", "Leap")
        Project.objects.filter(pk=project.pk).update(personPlanning=planner)
        project.refresh_from_db()

        self.assertFalse(is_past_retention(project, date(2025, 2, 27)))
        self.assertNotIn(project.id, [p.id for p, _ in overdue_projects(date(2025, 2, 27))])
        self.assertTrue(is_past_retention(project, date(2025, 2, 28)))
        self.assertIn(project.id, [p.id for p, _ in overdue_projects(date(2025, 2, 28))])

    def test_project_with_personal_data_only_in_history_is_listed(self):
        project = self._make_project("HistoryOnly", _years_ago(6))
        planner = self._make_person("Hilda", "History")
        handover = ConstructionHandover.objects.create(project=project, personPlanning=planner)
        handover.name = "Edited handover"
        handover.save()
        basic_info = ProjectProgrammeBasicInfo.objects.create(
            project_programme=ProjectProgramme.objects.create(project=project),
            inspector="Hilda History",
        )
        basic_info.summary = "Edited summary"
        basic_info.save()
        # The current values are cleared later; only the history keeps them
        ConstructionHandover.objects.filter(pk=handover.pk).update(personPlanning=None)
        ProjectProgrammeBasicInfo.objects.filter(pk=basic_info.pk).update(inspector="")

        summary = personal_data_summary(project)

        self.assertEqual(summary["handovers"], 1)
        self.assertEqual(summary["programmeNames"], 1)
        self.assertIn(project.id, [p.id for p, _ in overdue_projects()])

        clear_personal_data(project)

        self.assertFalse(any(personal_data_summary(project).values()))

    def test_one_day_before_five_years_is_not_due(self):
        project, _ = self._make_full_project("Almost", _years_ago(5, extra_days=1))

        self.assertFalse(is_past_retention(project))
        self.assertNotIn(project.id, [p.id for p, _ in overdue_projects()])

    def test_clear_removes_every_structured_personal_link(self):
        project, links = self._make_full_project("Full", _years_ago(6))

        result = clear_personal_data(project)

        project.refresh_from_db()
        self.assertIsNone(project.personPlanning)
        self.assertIsNone(project.personConstruction)
        self.assertIsNone(project.personProgramming)
        self.assertEqual(project.otherPersons.count(), 0)
        self.assertEqual(project.favPersons.count(), 0)

        links["handover"].refresh_from_db()
        self.assertIsNone(links["handover"].personPlanning)
        self.assertIsNone(links["handover"].personFinancing)
        self.assertIsNone(links["handover"].constructionProjectManager)
        self.assertFalse(Task.objects.filter(projectId=project, person__isnull=False).exists())

        basic_info = ProjectProgrammeBasicInfo.objects.get(project_programme__project=project)
        self.assertEqual(basic_info.personsInvolved, "")
        self.assertEqual(basic_info.projectProgrammeCompiler, "")
        self.assertEqual(basic_info.inspector, "")

        self.assertEqual(result["removed"]["projectPersons"], 4)
        self.assertEqual(result["removed"]["programmers"], 1)
        self.assertEqual(result["removed"]["handovers"], 1)
        self.assertEqual(result["removed"]["taskPersons"], 1)
        self.assertEqual(result["removed"]["programmeNames"], 1)
        self.assertEqual(result["removed"]["talpaContacts"], 1)
        self.assertEqual(personal_data_summary(project), {
            "projectPersons": 0,
            "programmers": 0,
            "handovers": 0,
            "taskPersons": 0,
            "programmeNames": 0,
            "talpaContacts": 0,
        })

    def test_clear_removes_talpa_contact_and_anonymizes_its_author(self):
        project, links = self._make_full_project("Talpa", _years_ago(6))
        Person.objects.filter(id=links["talpaAuthor"].id).update(deleted=True)

        clear_personal_data(project)

        talpa = TalpaProjectOpening.objects.get(id=links["talpa"].id)
        self.assertIsNone(talpa.responsiblePerson)
        self.assertIsNone(talpa.responsiblePersonEmail)
        self.assertIsNone(talpa.responsiblePersonPhone)
        self.assertIsNone(talpa.createdBy_id)
        self.assertIsNone(talpa.updatedBy_id)
        self.assertFalse(talpa.excelFile)
        author = Person.objects.get(id=links["talpaAuthor"].id)
        self.assertEqual(author.lastName, "")
        self.assertTrue(author.deleted)

    def test_clear_scrubs_handover_and_programme_history(self):
        project, links = self._make_full_project("History", _years_ago(6))
        handover_history = ConstructionHandover.history.model.objects.filter(id=links["handover"].id)
        programme_history = ProjectProgrammeBasicInfo.history.model.objects.filter(
            project_programme__project=project
        )
        self.assertTrue(handover_history.exists())
        self.assertTrue(programme_history.exists())

        clear_personal_data(project)

        self.assertFalse(handover_history.filter(personPlanning__isnull=False).exists())
        self.assertFalse(handover_history.filter(constructionProjectManager__isnull=False).exists())
        self.assertFalse(programme_history.exclude(personsInvolved="").exists())
        self.assertFalse(programme_history.exclude(inspector="").exists())

    def test_clear_keeps_deleted_person_referenced_in_other_projects_history(self):
        project, links = self._make_full_project("HistRef", _years_ago(6))
        other_id = links["other"].id
        Person.objects.filter(id=other_id).update(deleted=True)
        newer = self._make_project("NewerHistory", date.today())
        handover = ConstructionHandover.objects.create(project=newer, personPlanning=links["other"])
        handover.name = "Edited handover"
        handover.save()
        # Only the newer project's handover history still points at the person
        ConstructionHandover.objects.filter(pk=handover.pk).update(personPlanning=None)

        clear_personal_data(project)

        self.assertEqual(Person.objects.get(id=other_id).firstName, "Olli")

    def test_clear_deletes_a_stored_talpa_excel_after_commit(self):
        project, links = self._make_full_project("TalpaFile", _years_ago(6))
        TalpaProjectOpening.objects.filter(id=links["talpa"].id).update(excelFile="talpa_excel/old.xlsx")
        storage = TalpaProjectOpening._meta.get_field("excelFile").storage

        with patch.object(storage, "delete") as delete:
            with self.captureOnCommitCallbacks(execute=True):
                clear_personal_data(project)

        delete.assert_called_once_with("talpa_excel/old.xlsx")
        self.assertFalse(TalpaProjectOpening.objects.get(id=links["talpa"].id).excelFile)

    def test_clear_keeps_live_unreferenced_person_in_directory(self):
        project, links = self._make_full_project("Live", _years_ago(6))

        result = clear_personal_data(project)

        other = Person.objects.get(id=links["other"].id)
        self.assertEqual(other.firstName, "Olli")
        self.assertFalse(other.deleted)
        self.assertEqual(result["anonymizedPersons"], 0)
        project.refresh_from_db()
        self.assertEqual(project.otherPersons.count(), 0)

    def test_clear_anonymizes_persons_no_longer_referenced(self):
        project, links = self._make_full_project("Anon", _years_ago(6))
        other_id = links["other"].id
        Person.objects.filter(id=other_id).update(deleted=True)

        clear_personal_data(project)

        other = Person.objects.get(id=other_id)
        self.assertEqual(other.firstName, "")
        self.assertEqual(other.lastName, "")
        self.assertEqual(other.email, "")
        self.assertEqual(other.phone, "")
        self.assertEqual(other.title, "")
        self.assertTrue(other.deleted)

    def test_clear_keeps_person_still_used_by_newer_project(self):
        project, links = self._make_full_project("Shared", _years_ago(6))
        newer = self._make_project("Newer", date.today())
        Project.objects.filter(pk=newer.pk).update(personPlanning=links["planner"])

        clear_personal_data(project)

        planner = Person.objects.get(id=links["planner"].id)
        self.assertEqual(planner.firstName, "Pekka")
        self.assertFalse(planner.deleted)

    def test_clear_keeps_shared_programmer_lookup_row(self):
        """The programmer list is a shared directory: only the project's link is removed."""
        project, links = self._make_full_project("Programmer", _years_ago(6))

        clear_personal_data(project)

        programmer = ProjectProgrammer.objects.get(id=links["programmer"].id)
        self.assertEqual(programmer.lastName, "CoderProgrammer")

    def test_clear_keeps_project_and_warranty_dates(self):
        warranty_end = _years_ago(6)
        project, _ = self._make_full_project("Keep", warranty_end)

        clear_personal_data(project)

        project.refresh_from_db()
        self.assertEqual(project.name, "Keep")
        self.assertEqual(project.estWarrantyPhaseEnd, warranty_end)


class PersonalDataRetentionApiTests(PersonalDataRetentionFixtureMixin, TestCase):
    def setUp(self):
        self.admin_group = ADGroup.objects.create(name=ADMIN_GROUP, display_name="admin")
        self.admin = User.objects.create_user(username="retention_admin", password="x")
        self.admin.ad_groups.add(self.admin_group)

        self.viewer = User.objects.create_user(username="retention_viewer", password="x")

        self.client = APIClient()

    def _list_url(self):
        return "/personal-data-retention/"

    def _confirm_url(self, project):
        return f"/personal-data-retention/{project.id}/confirm/"

    def test_list_forbidden_for_non_admin(self):
        self.client.force_authenticate(user=self.viewer)

        response = self.client.get(self._list_url())

        self.assertEqual(response.status_code, 403)

    def test_list_returns_overdue_projects_with_counts_only(self):
        project, links = self._make_full_project("Listed", _years_ago(6))
        self.client.force_authenticate(user=self.admin)

        response = self.client.get(self._list_url())

        self.assertEqual(response.status_code, 200)
        entry = next(item for item in response.json() if item["projectId"] == str(project.id))
        self.assertEqual(entry["projectName"], "Listed")
        self.assertEqual(entry["personalData"]["projectPersons"], 4)
        self.assertNotIn(links["planner"].lastName, json.dumps(response.json()))

    def test_confirm_forbidden_for_non_admin_and_nothing_removed(self):
        project, links = self._make_full_project("Guarded", _years_ago(6))
        self.client.force_authenticate(user=self.viewer)

        response = self.client.post(self._confirm_url(project))

        self.assertEqual(response.status_code, 403)
        project.refresh_from_db()
        self.assertEqual(project.personPlanning_id, links["planner"].id)

    def test_confirm_rejects_project_not_yet_due(self):
        project, links = self._make_full_project("Early", _years_ago(4))
        self.client.force_authenticate(user=self.admin)

        response = self.client.post(self._confirm_url(project))

        self.assertEqual(response.status_code, 400)
        project.refresh_from_db()
        self.assertEqual(project.personPlanning_id, links["planner"].id)

    def test_confirm_rejects_invalid_and_unknown_ids(self):
        self.client.force_authenticate(user=self.admin)

        self.assertEqual(self.client.post("/personal-data-retention/not-a-uuid/confirm/").status_code, 400)
        unknown = "6f1d3b0c-9d1e-4a6b-8f5e-2c7a9b1d4e5f"
        self.assertEqual(self.client.post(f"/personal-data-retention/{unknown}/confirm/").status_code, 404)

    def test_confirm_clears_project_and_audits_without_names(self):
        project, links = self._make_full_project("Confirmed", _years_ago(6))
        self.client.force_authenticate(user=self.admin)

        response = self.client.post(self._confirm_url(project))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["removed"]["projectPersons"], 4)
        project.refresh_from_db()
        self.assertIsNone(project.personPlanning)

        audit = AuditLog.objects.get(project=project)
        self.assertEqual(audit.actor, self.admin)
        self.assertEqual(audit.origin, "infrahankkeiden_ohjelmointi")
        audit_text = json.dumps({"old": audit.old_values, "new": audit.new_values})
        for name in ("Planner", "Builder", "Other", "Fav", "Coder", "Pekka", "Kalle", "Olli", "Tiina"):
            self.assertNotIn(name, audit_text)

    def test_confirm_rejects_project_before_warranty_phase(self):
        project, links = self._make_full_project("Building", _years_ago(6), phase="construction")
        self.client.force_authenticate(user=self.admin)

        response = self.client.post(self._confirm_url(project))

        self.assertEqual(response.status_code, 400)
        project.refresh_from_db()
        self.assertEqual(project.personPlanning_id, links["planner"].id)

    def test_confirm_rolls_back_removal_when_audit_fails(self):
        project, links = self._make_full_project("NoAudit", _years_ago(6))
        self.client.force_authenticate(user=self.admin)

        with patch.object(AuditLog.objects, "create", side_effect=DatabaseError("audit down")):
            with self.assertRaises(DatabaseError):
                self.client.post(self._confirm_url(project))

        project.refresh_from_db()
        self.assertEqual(project.personPlanning_id, links["planner"].id)
        self.assertEqual(Person.objects.get(id=links["other"].id).firstName, "Olli")
        self.assertEqual(
            TalpaProjectOpening.objects.get(id=links["talpa"].id).responsiblePerson, "Tiina Talpa"
        )

    def test_second_confirm_is_a_no_op_for_cleared_project(self):
        project, _ = self._make_full_project("Twice", _years_ago(6))
        self.client.force_authenticate(user=self.admin)
        self.client.post(self._confirm_url(project))

        response = self.client.post(self._confirm_url(project))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(AuditLog.objects.filter(project=project).count(), 1)

