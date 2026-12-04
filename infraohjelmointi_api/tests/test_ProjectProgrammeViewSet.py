import importlib
import uuid
from unittest.mock import patch

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, transaction
from django.test import SimpleTestCase, TestCase, override_settings
from helusers.models import ADGroup
from rest_framework import status
from rest_framework.test import APIClient

from infraohjelmointi_api.models import (
    ClassProgrammerAssignment,
    Person,
    Project,
    ProjectClass,
    ProjectDistrict,
    ProjectProgramme,
    ProjectProgrammeBasicInfo,
    ProjectProgrammeDesignCriteria,
    ProjectProgrammeLink,
    ProjectProgrammeLocationMap,
    ProjectProgrammeOtherAttachments,
    ProjectProgrammer,
)
from infraohjelmointi_api.serializers import (
    ProjectProgrammeBasicInfoGetSerializer,
    ProjectProgrammeBasicInfoUpdateSerializer,
    ProjectProgrammeLinkUpdateSerializer,
    ProjectProgrammeUpdateSerializer,
    ProjectCreateSerializer,
    ProjectGetSerializer,
)
from infraohjelmointi_api.permissions import get_transport_landscape_planning_group_name
from infraohjelmointi_api.serializers.ProjectProgrammeSerializer import ProjectProgrammeSectionLinkSerializer
from infraohjelmointi_api.views.BaseViewSet import BaseViewSet
from infraohjelmointi_api.validators.ProjectProgrammeValidator import get_required_section_fields

User = get_user_model()


class ProjectProgrammeLinkValidationTestCase(SimpleTestCase):
    def test_link_schemes(self):
        for serializer_class in (ProjectProgrammeSectionLinkSerializer, ProjectProgrammeLinkUpdateSerializer):
            for value, expected in (
                ("www.news.com", True),
                ("https://example.com", True),
                ("HTTP://example.com", True),
                ("pw:projectwise-document", True),
                ("javascript:alert(1)", False),
                ("data:text/html,example", False),
                ("JaVaScRiPt:alert(1)", False),
                ("java\nscript:alert(1)", False),
                ("localhost:8080", False),
            ):
                with self.subTest(serializer=serializer_class.__name__, value=value):
                    serializer = serializer_class(data={"value": value}, partial=True)
                    self.assertEqual(serializer.is_valid(), expected, serializer.errors)
                    if not expected:
                        self.assertIn("value", serializer.errors)


def add_location_map(programme):
    """IO-936: completing a programme also requires its location map."""
    ProjectProgrammeLocationMap.objects.get_or_create(
        project_programme=programme,
        defaults={
            "file": "project_programme_location_maps/map.png",
            "originalName": "map.png",
            "contentType": "image/png",
        },
    )


@patch.object(BaseViewSet, "authentication_classes", new=[])
@patch.object(BaseViewSet, "permission_classes", new=[])
class ProjectProgrammeViewSetTestCase(TestCase):
    LINK_SECTIONS = (
        ("basic-info", "basicInfo", "summary"),
        ("design-criteria", "designCriteria", "guidingZoningRegulations"),
        ("traffic-planning-criteria", "trafficPlanningCriteria", "targetTrafficChanges"),
        ("urban-spacing-planning-criteria", "urbanSpacingPlanningCriteria", "targetUrbanAppearance"),
        ("maintenance-needs", "maintenanceNeeds", "maintenanceNeeds"),
        ("interaction-and-related-projects", "interactionAndRelatedProjects", "interactionNotes"),
        ("other-attachments", "otherAttachments", None),
    )

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create(
            username="project_programme_user",
            first_name="Project",
            last_name="Programme",
            email="projectprogramme@example.com",
        )
        self.planner_group = ADGroup.objects.create(
            name="sg_kymp_sso_io_ohjelmoijat",
            display_name="Planners",
        )
        self.coordinator_group = ADGroup.objects.create(
            name="sg_kymp_sso_io_koordinaattorit",
            display_name="Coordinators",
        )
        self.project_area_planner_group = ADGroup.objects.create(
            name="sg_kymp_sso_io_projektialueiden_ohjelmoijat",
            display_name="Project area planners",
        )
        self.user.ad_groups.add(self.planner_group)
        self.client.force_authenticate(user=self.user)

        self.responsible_person = Person.objects.create(
            firstName="Project",
            lastName="Programme",
            email=self.user.email,
            title="Planner",
            phone="1234567",
        )

        self.project_district = ProjectDistrict.objects.create(
            name="Kallio",
            level="district",
            path="Kallio",
        )

        self.project = Project.objects.create(
            name="Test project programme project",
            description="Project used for project programme tests",
            projectDistrict=self.project_district,
            personPlanning=self.responsible_person,
        )

        self.second_project = Project.objects.create(
            name="Second project",
            description="Second project used for list tests",
            projectDistrict=self.project_district,
            personPlanning=self.responsible_person,
        )

    def _create_project_programme(self, **kwargs):
        defaults = {
            "project": self.project,
            "briefProjectProgramme": True,
            "status": "DRAFT",
        }
        defaults.update(kwargs)
        return ProjectProgramme.objects.create(**defaults)

    def _basic_info_payload(self):
        return {
            "projectProgrammeCompiler": "Compiler",
            "personsInvolved": "Person",
            "inspector": "Inspector",
            "estimatedCosts": "100000",
        }

    def test_project_programme_summary_status_mapping(self):
        self.project.refresh_from_db()
        self.assertEqual(self.project.projectProgrammeStatus, "NOT_STARTED")
        for is_brief, programme_status, expected in [
            (True, "DRAFT", "NOT_STARTED"),
            (None, "DRAFT", "NOT_STARTED"),
            (False, "DRAFT", "IN_PROGRESS"),
            (True, "COMPLETE", "READY"),
            (False, "COMPLETE", "READY"),
            (None, "COMPLETE", "READY"),
        ]:
            with self.subTest(is_brief=is_brief, status=programme_status):
                programme = self._create_project_programme(
                    briefProjectProgramme=is_brief, status=programme_status
                )
                self.project.refresh_from_db()
                self.assertEqual(self.project.projectProgrammeStatus, expected)
                programme.delete()
                self.project.refresh_from_db()
                self.assertEqual(self.project.projectProgrammeStatus, "NOT_STARTED")

    def test_project_programme_summary_survives_stale_project_save(self):
        self._create_project_programme(briefProjectProgramme=False)
        self.project.name = "Updated project name"
        self.project.save()
        self.project.refresh_from_db()
        self.assertEqual(self.project.projectProgrammeStatus, "IN_PROGRESS")

    def test_project_programme_summary_follows_admin_reassignment(self):
        programme = self._create_project_programme(briefProjectProgramme=False)
        programme.project = self.second_project
        programme.save()
        self.project.refresh_from_db()
        self.second_project.refresh_from_db()
        self.assertEqual(self.project.projectProgrammeStatus, "NOT_STARTED")
        self.assertEqual(self.second_project.projectProgrammeStatus, "IN_PROGRESS")

    def test_project_programme_summary_in_internal_project_responses(self):
        self._create_project_programme(briefProjectProgramme=False)
        for url in [f"/projects/{self.project.pk}/", "/projects/?limit=10"]:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, status.HTTP_200_OK)
                data = response.data
                if "results" in data:
                    data = next(project for project in data["results"]
                                if project["id"] == str(self.project.pk))
                self.assertEqual(data["projectProgrammeStatus"], "IN_PROGRESS")
                self.assertEqual(data["projectProgrammeStatusLabel"], "k\u00e4ynniss\u00e4")

    def test_project_programme_summary_uses_persisted_partial_update(self):
        programme = self._create_project_programme(briefProjectProgramme=False)
        programme.status = "COMPLETE"
        programme.save(update_fields=["updatedDate"])
        self.project.refresh_from_db()
        self.assertEqual(self.project.projectProgrammeStatus, "IN_PROGRESS")

    def test_queryset_delete_resets_project_programme_summary(self):
        programme = self._create_project_programme(briefProjectProgramme=False)
        ProjectProgramme.objects.filter(pk=programme.pk).delete()
        self.project.refresh_from_db()
        self.assertEqual(self.project.projectProgrammeStatus, "NOT_STARTED")

    def test_project_programme_summary_backfill(self):
        expected_statuses = {self.second_project.pk: "NOT_STARTED"}
        for is_brief, programme_status, expected in [
            (True, "DRAFT", "NOT_STARTED"),
            (None, "DRAFT", "NOT_STARTED"),
            (False, "DRAFT", "IN_PROGRESS"),
            (True, "COMPLETE", "READY"),
            (False, "COMPLETE", "READY"),
            (None, "COMPLETE", "READY"),
        ]:
            project = Project.objects.create(name="Backfill project", description="Test")
            self._create_project_programme(
                project=project, briefProjectProgramme=is_brief, status=programme_status
            )
            expected_statuses[project.pk] = expected
        Project.objects.filter(pk__in=expected_statuses).update(
            projectProgrammeStatus="IN_PROGRESS"
        )
        migration = importlib.import_module(
            "infraohjelmointi_api.migrations.0129_project_projectprogrammestatus"
        )
        for iteration in range(2):
            with self.subTest(iteration=iteration):
                migration.backfill_project_programme_status(apps, connection.schema_editor())
                self.assertEqual(
                    dict(Project.objects.filter(pk__in=expected_statuses).values_list(
                        "pk", "projectProgrammeStatus"
                    )),
                    expected_statuses,
                )

    def test_project_programme_summary_and_save_are_atomic(self):
        with patch.object(
            ProjectProgramme, "sync_project_status", side_effect=RuntimeError("Sync failed")
        ):
            with self.assertRaisesMessage(RuntimeError, "Sync failed"):
                self._create_project_programme(briefProjectProgramme=False)
        self.assertFalse(ProjectProgramme.objects.filter(project=self.project).exists())
        self.project.refresh_from_db()
        self.assertEqual(self.project.projectProgrammeStatus, "NOT_STARTED")

    def test_project_programme_summary_rolls_back_with_deletion(self):
        programme = self._create_project_programme(briefProjectProgramme=False)
        with self.assertRaisesMessage(RuntimeError, "Rollback"):
            with transaction.atomic():
                programme.delete()
                raise RuntimeError("Rollback")
        self.project.refresh_from_db()
        self.assertEqual(self.project.projectProgrammeStatus, "IN_PROGRESS")
        self.assertTrue(ProjectProgramme.objects.filter(project=self.project).exists())

    def test_project_programme_summary_is_read_only(self):
        serializer = ProjectCreateSerializer(
            instance=self.project,
            data={"projectProgrammeStatus": "READY", "projectProgrammeStatusLabel": "valmis"},
            partial=True,
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertTrue(serializer.fields["projectProgrammeStatus"].read_only)
        self.assertNotIn("projectProgrammeStatus", serializer.validated_data)
        self.assertNotIn("projectProgrammeStatusLabel", serializer.validated_data)
        self.project.projectProgrammeStatus = "READY"
        self.project.save()
        self.project.refresh_from_db()
        self.assertEqual(self.project.projectProgrammeStatus, "NOT_STARTED")

    def test_project_programme_summary_serialization_needs_no_related_query(self):
        self._create_project_programme(briefProjectProgramme=False)
        self.project.refresh_from_db()
        with self.assertNumQueries(0):
            data = ProjectGetSerializer(
                self.project, fields=("projectProgrammeStatus", "projectProgrammeStatusLabel")
            ).data
        self.assertEqual(data, {
            "projectProgrammeStatus": "IN_PROGRESS",
            "projectProgrammeStatusLabel": "k\u00e4ynniss\u00e4",
        })

    def test_project_programme_summary_follows_completion_and_reopening(self):
        for is_brief, reopened_status in [(True, "NOT_STARTED"), (False, "IN_PROGRESS")]:
            with self.subTest(is_brief=is_brief):
                programme = self._create_project_programme(briefProjectProgramme=is_brief)
                self._fill_required_sections(programme)
                response = self.client.post(
                    f"/project-programmes/{programme.id}/transitions/",
                    {"to": "COMPLETE"}, format="json",
                )
                self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
                self.project.refresh_from_db()
                self.assertEqual(self.project.projectProgrammeStatus, "READY")
                response = self.client.post(
                    f"/project-programmes/{programme.id}/transitions/",
                    {"to": "DRAFT"}, format="json",
                )
                self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
                self.project.refresh_from_db()
                self.assertEqual(self.project.projectProgrammeStatus, reopened_status)
                programme.delete()

    def _create_section_with_link(self, programme, relation_name):
        model = ProjectProgramme._meta.get_field(relation_name).related_model
        section = model.objects.create(project_programme=programme)
        link = ProjectProgrammeLink.objects.create(
            contentType=ContentType.objects.get_for_model(model),
            objectId=section.id,
            value="https://old-link.fi",
        )
        return section, link

    def test_all_sections_create_and_return_links(self):
        programme = self._create_project_programme()

        for route, relation_name, field in self.LINK_SECTIONS:
            with self.subTest(section=relation_name):
                links = [f"https://example.com/{route}", "https://hel.fi"]
                payload = {"links": [{"value": link} for link in links]}
                if field:
                    payload[field] = "Section content"
                response = self.client.post(
                    f"/project-programmes/{programme.id}/sections/{route}/",
                    payload,
                    format="json",
                )

                self.assertEqual(response.status_code, status.HTTP_201_CREATED)
                self.assertEqual([link["value"] for link in response.data["links"]], links)
                section = getattr(ProjectProgramme.objects.get(pk=programme.pk), relation_name)
                self.assertEqual(
                    list(ProjectProgrammeLink.objects.filter(
                        contentType=ContentType.objects.get_for_model(section),
                        objectId=section.id,
                    ).values_list("value", flat=True)),
                    links,
                )
                if field:
                    self.assertEqual(getattr(section, field), "Section content")

        response = self.client.get(f"/project-programmes/{programme.id}/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        for route, relation_name, _ in self.LINK_SECTIONS:
            with self.subTest(reloaded_section=relation_name):
                self.assertEqual(
                    [link["value"] for link in response.data[relation_name]["links"]],
                    [f"https://example.com/{route}", "https://hel.fi"],
                )

    def test_all_sections_save_descriptions_and_schemeless_links(self):
        programme = self._create_project_programme()
        for route, relation_name, _ in self.LINK_SECTIONS:
            with self.subTest(section=relation_name):
                url = f"/project-programmes/{programme.id}/sections/{route}/"
                response = self.client.post(url, {"links": [
                    {"value": "www.news.com", "description": "News"},
                    {"value": "www.example.com"},
                ]}, format="json")
                self.assertEqual(response.status_code, status.HTTP_201_CREATED)
                self.assertEqual(
                    [(link["value"], link["description"]) for link in response.data["links"]],
                    [("www.news.com", "News"), ("www.example.com", "")],
                )
                response = self.client.patch(url, {"links": [
                    {"value": "www.news.com", "description": "Updated news"},
                ]}, format="json")
                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.assertEqual(response.data["links"][0]["description"], "Updated news")
        response = self.client.get(f"/project-programmes/{programme.id}/")
        for _, relation_name, _ in self.LINK_SECTIONS:
            self.assertEqual(response.data[relation_name]["links"][0]["description"], "Updated news")

    def test_all_sections_replace_links_without_affecting_other_sections(self):
        programme = self._create_project_programme()
        sections = {
            relation_name: self._create_section_with_link(programme, relation_name)
            for _, relation_name, _ in self.LINK_SECTIONS
        }

        for route, relation_name, _ in self.LINK_SECTIONS:
            with self.subTest(section=relation_name):
                section, old_link = sections[relation_name]
                response = self.client.patch(
                    f"/project-programmes/{programme.id}/sections/{route}/",
                    {"links": [{"value": f"https://example.com/{route}"}]},
                    format="json",
                )

                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.assertEqual(
                    [link["value"] for link in response.data["links"]],
                    [f"https://example.com/{route}"],
                )
                self.assertFalse(ProjectProgrammeLink.objects.filter(pk=old_link.pk).exists())
                self.assertEqual(
                    ProjectProgrammeLink.objects.filter(
                        contentType=ContentType.objects.get_for_model(section),
                        objectId=section.id,
                    ).count(),
                    1,
                )
                self.assertEqual(ProjectProgrammeLink.objects.count(), len(self.LINK_SECTIONS))

    def test_all_sections_preserve_omitted_links_and_clear_empty_links(self):
        programme = self._create_project_programme()

        for route, relation_name, field in self.LINK_SECTIONS:
            with self.subTest(section=relation_name):
                section, link = self._create_section_with_link(programme, relation_name)
                url = f"/project-programmes/{programme.id}/sections/{route}/"
                payload = {field: "Updated content"} if field else {}
                response = self.client.patch(url, payload, format="json")

                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.assertTrue(ProjectProgrammeLink.objects.filter(pk=link.pk).exists())
                self.assertEqual(response.data["links"][0]["value"], link.value)
                if field:
                    section.refresh_from_db()
                    self.assertEqual(getattr(section, field), "Updated content")

                response = self.client.patch(url, {"links": []}, format="json")
                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.assertEqual(response.data["links"], [])
                self.assertFalse(ProjectProgrammeLink.objects.filter(pk=link.pk).exists())

    def test_all_sections_reject_invalid_links_on_create_and_update(self):
        programme = self._create_project_programme()

        for route, relation_name, _ in self.LINK_SECTIONS:
            for method in ("post", "patch"):
                with self.subTest(section=relation_name, method=method):
                    url = f"/project-programmes/{programme.id}/sections/{route}/"
                    if method == "patch":
                        _, link = self._create_section_with_link(programme, relation_name)
                    response = getattr(self.client, method)(
                        url, {"links": [{"value": " ", "description": "Description"}]}, format="json",
                    )

                    self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                    self.assertIn("links", response.data)
                    if method == "post":
                        model = ProjectProgramme._meta.get_field(relation_name).related_model
                        self.assertFalse(model.objects.filter(project_programme=programme).exists())
                    else:
                        self.assertTrue(ProjectProgrammeLink.objects.filter(pk=link.pk).exists())

    def test_all_sections_reject_non_object_links_and_missing_values(self):
        programme = self._create_project_programme()
        for route, relation_name, _ in self.LINK_SECTIONS:
            _, link = self._create_section_with_link(programme, relation_name)
            url = f"/project-programmes/{programme.id}/sections/{route}/"
            for invalid_link in ("https://example.com", {"description": "Description"}):
                with self.subTest(section=relation_name, link=invalid_link):
                    response = self.client.patch(url, {"links": [invalid_link]}, format="json")
                    self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                    self.assertTrue(ProjectProgrammeLink.objects.filter(pk=link.pk).exists())

    def test_all_sections_validate_link_schemes_on_create_and_update(self):
        programme = self._create_project_programme()
        for route, relation_name, _ in self.LINK_SECTIONS:
            with self.subTest(section=relation_name):
                url = f"/project-programmes/{programme.id}/sections/{route}/"
                response = self.client.post(url, {"links": [{"value": "javascript:alert(1)"}]}, format="json")
                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                response = self.client.post(url, {"links": [{"value": "pw:document"}]}, format="json")
                self.assertEqual(response.status_code, status.HTTP_201_CREATED)
                response = self.client.patch(url, {"links": [{"value": "data:text/html,test"}]}, format="json")
                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                section = getattr(ProjectProgramme.objects.get(pk=programme.pk), relation_name)
                self.assertTrue(ProjectProgrammeLink.objects.filter(
                    contentType=ContentType.objects.get_for_model(section),
                    objectId=section.id,
                    value="pw:document",
                ).exists())

    def test_all_sections_reject_link_changes_when_section_is_complete(self):
        programme = self._create_project_programme()

        for route, relation_name, _ in self.LINK_SECTIONS:
            with self.subTest(section=relation_name):
                section, link = self._create_section_with_link(programme, relation_name)
                section.status = "COMPLETE"
                section.save()
                response = self.client.patch(
                    f"/project-programmes/{programme.id}/sections/{route}/",
                    {"links": [{"value": "https://new-link.fi"}]},
                    format="json",
                )

                self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
                self.assertTrue(ProjectProgrammeLink.objects.filter(pk=link.pk).exists())

    def test_all_sections_reject_link_changes_when_programme_is_complete(self):
        programme = self._create_project_programme(status="COMPLETE")

        for route, relation_name, _ in self.LINK_SECTIONS:
            with self.subTest(section=relation_name):
                _, link = self._create_section_with_link(programme, relation_name)
                response = self.client.patch(
                    f"/project-programmes/{programme.id}/sections/{route}/",
                    {"links": []},
                    format="json",
                )

                self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
                self.assertTrue(ProjectProgrammeLink.objects.filter(pk=link.pk).exists())

    def _fill_required_sections(self, programme):
        for relation_name, fields in get_required_section_fields(programme).items():
            model = ProjectProgramme._meta.get_field(relation_name).related_model
            model.objects.update_or_create(
                project_programme=programme,
                defaults={field: "Filled" for field in fields},
            )
        add_location_map(programme)

    def test_completion_rejects_missing_required_sections(self):
        programme = self._create_project_programme(briefProjectProgramme=False)
        response = self.client.post(
            f"/project-programmes/{programme.id}/transitions/",
            {"to": "COMPLETE"}, format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            set(response.data["errors"]),
            set(get_required_section_fields(programme)) | {"locationMap"},
        )
        programme.refresh_from_db()
        self.assertEqual(programme.status, "DRAFT")

    def test_completion_rejects_whitespace_in_draft_section(self):
        programme = self._create_project_programme(briefProjectProgramme=False)
        self._fill_required_sections(programme)
        section = programme.maintenanceNeeds
        section.maintenanceNeeds = "   "
        section.save()
        response = self.client.post(
            f"/project-programmes/{programme.id}/transitions/",
            {"to": "COMPLETE"}, format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(set(response.data["errors"]), {"maintenanceNeeds"})
        programme.refresh_from_db()
        programme.basicInfo.refresh_from_db()
        self.assertEqual(programme.status, "DRAFT")
        self.assertEqual(programme.basicInfo.status, "DRAFT")

    def test_completion_does_not_revalidate_completed_sections(self):
        programme = self._create_project_programme(briefProjectProgramme=False)
        self._fill_required_sections(programme)
        basic_info = programme.basicInfo
        basic_info.status = "COMPLETE"
        basic_info.summary = ""
        basic_info.save()
        section = programme.maintenanceNeeds
        section.status = "COMPLETE"
        section.maintenanceNeeds = "   "
        section.save()

        response = self.client.post(
            f"/project-programmes/{programme.id}/transitions/",
            {"to": "COMPLETE"}, format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        programme.refresh_from_db()
        self.assertEqual(programme.status, "COMPLETE")

    def test_completion_marks_all_filled_draft_sections_ready(self):
        programme = self._create_project_programme(briefProjectProgramme=False)
        self._fill_required_sections(programme)
        response = self.client.post(
            f"/project-programmes/{programme.id}/transitions/",
            {"to": "COMPLETE"}, format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        programme.refresh_from_db()
        self.assertEqual(programme.status, "COMPLETE")
        for relation_name in get_required_section_fields(programme):
            section = getattr(programme, relation_name)
            self.assertEqual(section.status, "COMPLETE")
            self.assertEqual(section.updatedBy_id, self.user.uuid)

    def test_section_completion_marks_only_selected_section_ready(self):
        programme = self._create_project_programme(briefProjectProgramme=False)
        self._fill_required_sections(programme)

        response = self.client.post(
            f"/project-programmes/{programme.id}/sections/basic-info/transitions/",
            {"to": "COMPLETE"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        programme.refresh_from_db()
        self.assertEqual(programme.status, "DRAFT")
        self.assertEqual(programme.basicInfo.status, "COMPLETE")
        for relation_name in get_required_section_fields(programme):
            if relation_name != "basicInfo":
                self.assertEqual(getattr(programme, relation_name).status, "DRAFT")

    def test_section_completion_ignores_missing_fields_in_other_draft_sections(self):
        programme = self._create_project_programme(briefProjectProgramme=False)
        self._fill_required_sections(programme)
        programme.maintenanceNeeds.maintenanceNeeds = " "
        programme.maintenanceNeeds.save()

        response = self.client.post(
            f"/project-programmes/{programme.id}/sections/basic-info/transitions/",
            {"to": "COMPLETE"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        programme.refresh_from_db()
        self.assertEqual(programme.basicInfo.status, "COMPLETE")
        self.assertEqual(programme.maintenanceNeeds.status, "DRAFT")

    def test_completion_brief_ignores_optional_fields_and_extended_sections(self):
        programme = self._create_project_programme()
        self._fill_required_sections(programme)
        response = self.client.post(
            f"/project-programmes/{programme.id}/transitions/",
            {"to": "COMPLETE"}, format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_completion_null_programme_type_uses_brief_requirements(self):
        programme = self._create_project_programme(briefProjectProgramme=None)
        self._fill_required_sections(programme)
        response = self.client.get(f"/project-programmes/{programme.id}/")
        self.assertIn("estimatedCosts", response.data["basicInfo"])
        response = self.client.post(
            f"/project-programmes/{programme.id}/transitions/",
            {"to": "COMPLETE"}, format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_completion_section_rejects_missing_required_fields(self):
        programme = self._create_project_programme()
        ProjectProgrammeBasicInfo.objects.create(project_programme=programme)
        response = self.client.post(
            f"/project-programmes/{programme.id}/sections/basic-info/transitions/",
            {"to": "COMPLETE"}, format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("summary", response.data["errors"]["basicInfo"])

    def test_section_completion_rejects_whitespace_for_each_required_section(self):
        programme = self._create_project_programme(briefProjectProgramme=False)
        self._fill_required_sections(programme)
        sections = (
            ("basicInfo", "basic-info", "summary"),
            ("designCriteria", "design-criteria", "relationshipToPublicAreaServices"),
            ("trafficPlanningCriteria", "traffic-planning-criteria", "targetTrafficChanges"),
            ("urbanSpacingPlanningCriteria", "urban-spacing-planning-criteria", "targetUrbanAppearance"),
            ("maintenanceNeeds", "maintenance-needs", "maintenanceNeeds"),
            ("interactionAndRelatedProjects", "interaction-and-related-projects", "interactionNotes"),
        )

        for relation_name, section_key, field in sections:
            with self.subTest(section=relation_name):
                section = getattr(programme, relation_name)
                setattr(section, field, "   ")
                section.save()

                response = self.client.post(
                    f"/project-programmes/{programme.id}/sections/{section_key}/transitions/",
                    {"to": "COMPLETE"}, format="json",
                )

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn(field, response.data["errors"][relation_name])
                section.refresh_from_db()
                self.assertEqual(section.status, "DRAFT")

    def test_completion_cannot_be_bypassed_by_direct_status_writes(self):
        response = self.client.post(
            "/project-programmes/",
            {"project": str(self.project.id), "status": "COMPLETE"}, format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        programme = ProjectProgramme.objects.get(pk=response.data["id"])
        self.assertEqual(programme.status, "DRAFT")
        response = self.client.post(
            f"/project-programmes/{programme.id}/sections/basic-info/",
            {"status": "COMPLETE"}, format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        programme.refresh_from_db()
        self.assertEqual(programme.basicInfo.status, "DRAFT")
        response = self.client.patch(
            f"/project-programmes/{programme.id}/sections/basic-info/",
            {"status": "COMPLETE"}, format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        programme.basicInfo.refresh_from_db()
        self.assertEqual(programme.basicInfo.status, "DRAFT")

    def test_create_project_programme(self):
        self.client.force_authenticate(user=self.user)

        response = self.client.post(
            "/project-programmes/",
            {
                "project": str(self.project.id),
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        created = ProjectProgramme.objects.get(id=response.data["id"])
        self.assertEqual(created.status, "DRAFT")
        self.assertTrue(created.briefProjectProgramme)
        self.assertEqual(created.createdBy_id, self.user.uuid)
        self.assertEqual(created.updatedBy_id, self.user.uuid)

    def test_create_project_programme_returns_409_if_already_exists(self):
        existing = self._create_project_programme(project=self.project)

        response = self.client.post(
            "/project-programmes/",
            {
                "project": str(self.project.id),
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(response.data["id"], str(existing.id))

    def test_list_and_retrieve_project_programmes(self):
        programme_1 = self._create_project_programme(project=self.project)
        programme_2 = self._create_project_programme(project=self.second_project)

        list_response = self.client.get("/project-programmes/")
        self.assertEqual(list_response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(list_response.data), 2)

        retrieve_response = self.client.get(f"/project-programmes/{programme_1.id}/")
        self.assertEqual(retrieve_response.status_code, status.HTTP_200_OK)
        self.assertEqual(retrieve_response.data["id"], str(programme_1.id))
        self.assertEqual(str(retrieve_response.data["project"]), str(self.project.id))

        retrieve_response_2 = self.client.get(f"/project-programmes/{programme_2.id}/")
        self.assertEqual(retrieve_response_2.status_code, status.HTTP_200_OK)
        self.assertEqual(retrieve_response_2.data["id"], str(programme_2.id))

    def test_get_by_project_returns_project_programme(self):
        programme = self._create_project_programme()

        response = self.client.get(f"/project-programmes/by-project/{self.project.id}/")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["id"], str(programme.id))

    def test_get_by_project_accepts_uppercase_uuid(self):
        programme = self._create_project_programme()

        uppercase_project_id = str(self.project.id).upper()
        response = self.client.get(f"/project-programmes/by-project/{uppercase_project_id}/")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["id"], str(programme.id))

    def test_get_by_project_invalid_uuid_returns_400(self):
        response = self.client.get("/project-programmes/by-project/1234/")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_get_by_project_not_found_returns_404(self):
        response = self.client.get(f"/project-programmes/by-project/{self.project.id}/")

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_partial_update_requires_draft_status(self):
        programme = self._create_project_programme(status="COMPLETE")

        response = self.client.patch(
            f"/project-programmes/{programme.id}/",
            {"briefProjectProgramme": False},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_partial_update_cannot_change_project(self):
        programme = self._create_project_programme(project=self.project)

        response = self.client.patch(
            f"/project-programmes/{programme.id}/",
            {"project": str(self.second_project.id)},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("project", response.data)
        programme.refresh_from_db()
        self.assertEqual(programme.project_id, self.project.id)

    def test_partial_update_cannot_change_status(self):
        programme = self._create_project_programme(status="DRAFT")

        response = self.client.patch(
            f"/project-programmes/{programme.id}/",
            {"status": "COMPLETE"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        programme.refresh_from_db()
        self.assertEqual(programme.status, "DRAFT")

    def test_switch_type_toggles_brief_project_programme(self):
        programme = self._create_project_programme(briefProjectProgramme=True)

        response = self.client.post(
            f"/project-programmes/{programme.id}/switch-type/",
            {},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        programme.refresh_from_db()
        self.assertFalse(programme.briefProjectProgramme)
        self.project.refresh_from_db()
        self.assertEqual(self.project.projectProgrammeStatus, "IN_PROGRESS")

        response = self.client.post(
            f"/project-programmes/{programme.id}/switch-type/", {}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.project.refresh_from_db()
        self.assertEqual(self.project.projectProgrammeStatus, "NOT_STARTED")

    def test_switch_type_treats_null_as_brief_project_programme(self):
        programme = self._create_project_programme(briefProjectProgramme=None)

        response = self.client.post(
            f"/project-programmes/{programme.id}/switch-type/",
            {},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        programme.refresh_from_db()
        self.assertIs(programme.briefProjectProgramme, False)

    def test_switch_type_rejects_extensive_to_brief_when_content_exists(self):
        programme = self._create_project_programme(briefProjectProgramme=False)
        ProjectProgrammeDesignCriteria.objects.create(
            project_programme=programme,
            status="DRAFT",
            guidingZoningRegulations="Some content",
        )

        response = self.client.post(
            f"/project-programmes/{programme.id}/switch-type/",
            {},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("briefProjectProgramme", response.data)
        self.project.refresh_from_db()
        self.assertEqual(self.project.projectProgrammeStatus, "IN_PROGRESS")

    def test_switch_type_rejects_when_project_programme_is_complete(self):
        programme = self._create_project_programme(
            briefProjectProgramme=True,
            status="COMPLETE",
        )

        response = self.client.post(
            f"/project-programmes/{programme.id}/switch-type/",
            {},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("status", response.data)

    def test_transitions_updates_status(self):
        programme = self._create_project_programme(status="DRAFT")
        self._fill_required_sections(programme)

        response = self.client.post(
            f"/project-programmes/{programme.id}/transitions/",
            {"to": "COMPLETE"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        programme.refresh_from_db()
        self.assertEqual(programme.status, "COMPLETE")

    def test_transitions_same_status_returns_409(self):
        programme = self._create_project_programme(status="DRAFT")

        response = self.client.post(
            f"/project-programmes/{programme.id}/transitions/",
            {"to": "DRAFT"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)

    def test_transitions_invalid_target_status_returns_400(self):
        programme = self._create_project_programme(status="DRAFT")

        response = self.client.post(
            f"/project-programmes/{programme.id}/transitions/",
            {"to": "INVALID"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("to", response.data)

    def test_transitions_to_complete_updates_draft_sections_to_complete(self):
        programme = self._create_project_programme(status="DRAFT")
        basic_info = ProjectProgrammeBasicInfo.objects.create(
            project_programme=programme,
            status="DRAFT",
            projectName="Test name",
            district="Test district",
            projectProgrammeCompiler="Compiler",
            summary="Summary",
            estimatedCosts="100000",
        )
        design_criteria = ProjectProgrammeDesignCriteria.objects.create(
            project_programme=programme,
            status="COMPLETE",
            guidingZoningRegulations="Existing",
        )
        add_location_map(programme)

        response = self.client.post(
            f"/project-programmes/{programme.id}/transitions/",
            {"to": "COMPLETE"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        programme.refresh_from_db()
        basic_info.refresh_from_db()
        design_criteria.refresh_from_db()
        self.assertEqual(programme.status, "COMPLETE")
        self.assertEqual(basic_info.status, "COMPLETE")
        self.assertEqual(design_criteria.status, "COMPLETE")

    def test_section_transitions_updates_status(self):
        programme = self._create_project_programme(status="DRAFT")
        basic_info = ProjectProgrammeBasicInfo.objects.create(
            project_programme=programme,
            status="DRAFT",
            projectName="Test name",
            district="Test district",
            projectProgrammeCompiler="Compiler",
            summary="Summary",
            estimatedCosts="100000",
        )

        response = self.client.post(
            f"/project-programmes/{programme.id}/sections/basic-info/transitions/",
            {"to": "COMPLETE"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        basic_info.refresh_from_db()
        self.assertEqual(basic_info.status, "COMPLETE")
        self.assertEqual(response.data["section"], "basicInfo")

    def test_section_transitions_same_status_returns_409(self):
        programme = self._create_project_programme(status="DRAFT")
        ProjectProgrammeBasicInfo.objects.create(
            project_programme=programme,
            status="DRAFT",
            projectName="Test name",
            district="Test district",
        )

        response = self.client.post(
            f"/project-programmes/{programme.id}/sections/basic-info/transitions/",
            {"to": "DRAFT"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)

    def test_section_transitions_unknown_section_key_returns_404(self):
        programme = self._create_project_programme(status="DRAFT")

        response = self.client.post(
            f"/project-programmes/{programme.id}/sections/unknown/transitions/",
            {"to": "COMPLETE"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_section_transitions_missing_section_returns_404(self):
        programme = self._create_project_programme(status="DRAFT")

        response = self.client.post(
            f"/project-programmes/{programme.id}/sections/basic-info/transitions/",
            {"to": "COMPLETE"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_section_transitions_rejects_when_parent_programme_is_complete(self):
        programme = self._create_project_programme(status="COMPLETE")
        ProjectProgrammeBasicInfo.objects.create(
            project_programme=programme,
            status="COMPLETE",
            projectName="Test name",
            district="Test district",
        )

        response = self.client.post(
            f"/project-programmes/{programme.id}/sections/basic-info/transitions/",
            {"to": "DRAFT"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            response.data["detail"],
            "Sections can only be transitioned when the project programme is in DRAFT status.",
        )

    def test_destroy_project_programme(self):
        programme = self._create_project_programme()

        response = self.client.delete(f"/project-programmes/{programme.id}/")

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(ProjectProgramme.objects.filter(id=programme.id).exists())

    def test_destroy_complete_project_programme_returns_409(self):
        programme = self._create_project_programme(status="COMPLETE")

        response = self.client.delete(f"/project-programmes/{programme.id}/")

        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            response.data["detail"],
            "Only project programmes in DRAFT status can be deleted.",
        )
        self.assertTrue(ProjectProgramme.objects.filter(id=programme.id).exists())

    def test_post_section_basic_info_creates_section(self):
        programme = self._create_project_programme()

        response = self.client.post(
            f"/project-programmes/{programme.id}/sections/basic-info/",
            {"summary": "A summary"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(str(response.data["project_programme"]), str(programme.id))
        self.assertEqual(response.data["summary"], "A summary")
        self.assertEqual(response.data["estimatedCosts"], "")

    def test_post_section_basic_info_sets_created_by(self):
        self.client.force_authenticate(user=self.user)
        programme = self._create_project_programme()

        response = self.client.post(
            f"/project-programmes/{programme.id}/sections/basic-info/",
            self._basic_info_payload(),
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        basic_info = ProjectProgrammeBasicInfo.objects.get(project_programme=programme)
        self.assertEqual(basic_info.createdBy_id, self.user.uuid)
        self.assertEqual(basic_info.updatedBy_id, self.user.uuid)

    def test_post_section_basic_info_returns_409_if_already_exists(self):
        programme = self._create_project_programme()
        ProjectProgrammeBasicInfo.objects.create(project_programme=programme, status="DRAFT")

        response = self.client.post(
            f"/project-programmes/{programme.id}/sections/basic-info/",
            {},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)

    def test_patch_section_basic_info_updates_section(self):
        programme = self._create_project_programme()
        ProjectProgrammeBasicInfo.objects.create(
            project_programme=programme,
            status="DRAFT",
            projectName=self.project.name,
            district=self.project_district.name,
            summary="Original",
        )

        response = self.client.patch(
            f"/project-programmes/{programme.id}/sections/basic-info/",
            {**self._basic_info_payload(), "summary": "Updated"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["summary"], "Updated")

    def test_patch_section_basic_info_succeeds_with_partial_payload_when_required_fields_already_saved(self):
        programme = self._create_project_programme()
        ProjectProgrammeBasicInfo.objects.create(
            project_programme=programme,
            status="DRAFT",
            projectName=self.project.name,
            district=self.project_district.name,
            **self._basic_info_payload(),
        )

        response = self.client.patch(
            f"/project-programmes/{programme.id}/sections/basic-info/",
            {"summary": "Only summary changed"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["summary"], "Only summary changed")
        self.assertEqual(response.data["projectProgrammeCompiler"], "Compiler")

    def test_post_section_basic_info_creates_links(self):
        programme = self._create_project_programme()

        response = self.client.post(
            f"/project-programmes/{programme.id}/sections/basic-info/",
            {
                "summary": "A summary",
                "links": [{"value": "https://example.com"}, {"value": "https://hel.fi"}],
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(len(response.data["links"]), 2)
        self.assertEqual(response.data["links"][0]["value"], "https://example.com")
        self.assertEqual(response.data["links"][1]["value"], "https://hel.fi")

    def test_patch_section_basic_info_replaces_links(self):
        programme = self._create_project_programme()
        basic_info = ProjectProgrammeBasicInfo.objects.create(
            project_programme=programme,
            status="DRAFT",
            summary="Original",
            projectName=self.project.name,
            district=self.project_district.name,
            **self._basic_info_payload(),
        )
        content_type = ContentType.objects.get_for_model(ProjectProgrammeBasicInfo)
        ProjectProgrammeLink.objects.create(
            contentType=content_type,
            objectId=basic_info.id,
            value="https://old-link.fi",
        )

        response = self.client.patch(
            f"/project-programmes/{programme.id}/sections/basic-info/",
            {
                "links": [{"value": "https://new-link.fi"}],
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data["links"]), 1)
        self.assertEqual(response.data["links"][0]["value"], "https://new-link.fi")
        self.assertEqual(
            ProjectProgrammeLink.objects.filter(
                contentType=content_type,
                objectId=basic_info.id,
            ).count(),
            1,
        )

    def test_patch_section_basic_info_rejects_description_without_link(self):
        programme = self._create_project_programme()
        ProjectProgrammeBasicInfo.objects.create(
            project_programme=programme,
            status="DRAFT",
            summary="Original",
        )

        response = self.client.patch(
            f"/project-programmes/{programme.id}/sections/basic-info/",
            {
                "links": [{"value": "", "description": "Description"}],
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(ProjectProgrammeLink.objects.exists())

    def test_patch_section_basic_info_returns_404_if_not_exists(self):
        programme = self._create_project_programme()

        response = self.client.patch(
            f"/project-programmes/{programme.id}/sections/basic-info/",
            {"summary": "Updated"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_patch_section_basic_info_blocked_when_section_is_complete(self):
        programme = self._create_project_programme()
        ProjectProgrammeBasicInfo.objects.create(
            project_programme=programme,
            status="COMPLETE",
            projectName="Existing",
            district="Existing",
        )

        response = self.client.patch(
            f"/project-programmes/{programme.id}/sections/basic-info/",
            {**self._basic_info_payload(), "summary": "Blocked update"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            response.data["detail"],
            "Only sections of project programmes in DRAFT status can be edited.",
        )

    def test_section_mutation_blocked_when_parent_programme_is_complete(self):
        programme = self._create_project_programme(status="COMPLETE")

        post_response = self.client.post(
            f"/project-programmes/{programme.id}/sections/basic-info/",
            {"summary": "Blocked create"},
            format="json",
        )

        self.assertEqual(post_response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            post_response.data["detail"],
            "Only sections of project programmes in DRAFT status can be edited.",
        )
        self.assertFalse(
            ProjectProgrammeBasicInfo.objects.filter(project_programme=programme).exists()
        )

        programme.status = "DRAFT"
        programme.save(update_fields=["status"])
        ProjectProgrammeBasicInfo.objects.create(
            project_programme=programme,
            status="DRAFT",
            summary="Original",
        )
        programme.status = "COMPLETE"
        programme.save(update_fields=["status"])

        patch_response = self.client.patch(
            f"/project-programmes/{programme.id}/sections/basic-info/",
            {"summary": "Blocked update"},
            format="json",
        )

        self.assertEqual(patch_response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            patch_response.data["detail"],
            "Only sections of project programmes in DRAFT status can be edited.",
        )
        self.assertEqual(
            ProjectProgrammeBasicInfo.objects.get(project_programme=programme).summary,
            "Original",
        )

    def test_patch_section_basic_info_cannot_change_parent_programme(self):
        programme = self._create_project_programme(project=self.project)
        second_programme = self._create_project_programme(project=self.second_project)
        section = ProjectProgrammeBasicInfo.objects.create(
            project_programme=programme,
            status="DRAFT",
            summary="Original",
        )

        response = self.client.patch(
            f"/project-programmes/{programme.id}/sections/basic-info/",
            {"project_programme": str(second_programme.id)},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        section.refresh_from_db()
        self.assertEqual(section.project_programme_id, programme.id)

    def test_patch_section_design_criteria_cannot_change_parent_programme(self):
        programme = self._create_project_programme(project=self.project, briefProjectProgramme=False)
        second_programme = self._create_project_programme(
            project=self.second_project,
            briefProjectProgramme=False,
        )
        section = ProjectProgrammeDesignCriteria.objects.create(
            project_programme=programme,
            status="DRAFT",
            guidingZoningRegulations="Original",
        )

        response = self.client.patch(
            f"/project-programmes/{programme.id}/sections/design-criteria/",
            {"project_programme": str(second_programme.id)},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        section.refresh_from_db()
        self.assertEqual(section.project_programme_id, programme.id)

    def test_patch_section_other_attachments_cannot_change_parent_programme(self):
        programme = self._create_project_programme(project=self.project, briefProjectProgramme=False)
        second_programme = self._create_project_programme(
            project=self.second_project,
            briefProjectProgramme=False,
        )
        section = ProjectProgrammeOtherAttachments.objects.create(
            project_programme=programme,
            status="DRAFT",
        )

        response = self.client.patch(
            f"/project-programmes/{programme.id}/sections/other-attachments/",
            {"project_programme": str(second_programme.id)},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        section.refresh_from_db()
        self.assertEqual(section.project_programme_id, programme.id)

    def test_post_section_design_criteria_creates_section(self):
        programme = self._create_project_programme(briefProjectProgramme=False)

        response = self.client.post(
            f"/project-programmes/{programme.id}/sections/design-criteria/",
            {"guidingZoningRegulations": "Some text"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(str(response.data["project_programme"]), str(programme.id))

    def test_post_section_design_criteria_creates_links(self):
        programme = self._create_project_programme(briefProjectProgramme=False)

        response = self.client.post(
            f"/project-programmes/{programme.id}/sections/design-criteria/",
            {
                "guidingZoningRegulations": "Some text",
                "links": [{"value": "https://example.com"}, {"value": "https://hel.fi"}],
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(len(response.data["links"]), 2)
        self.assertEqual(response.data["links"][0]["value"], "https://example.com")
        self.assertEqual(response.data["links"][1]["value"], "https://hel.fi")

    def test_patch_section_design_criteria_replaces_links(self):
        programme = self._create_project_programme(briefProjectProgramme=False)
        design_criteria = ProjectProgrammeDesignCriteria.objects.create(
            project_programme=programme,
            status="DRAFT",
            guidingZoningRegulations="Original",
        )
        content_type = ContentType.objects.get_for_model(ProjectProgrammeDesignCriteria)
        ProjectProgrammeLink.objects.create(
            contentType=content_type,
            objectId=design_criteria.id,
            value="https://old-link.fi",
        )

        response = self.client.patch(
            f"/project-programmes/{programme.id}/sections/design-criteria/",
            {
                "links": [{"value": "https://new-link.fi"}],
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data["links"]), 1)
        self.assertEqual(response.data["links"][0]["value"], "https://new-link.fi")
        self.assertEqual(
            ProjectProgrammeLink.objects.filter(
                contentType=content_type,
                objectId=design_criteria.id,
            ).count(),
            1,
        )

    def test_patch_section_design_criteria_rejects_description_without_link(self):
        programme = self._create_project_programme(briefProjectProgramme=False)
        ProjectProgrammeDesignCriteria.objects.create(
            project_programme=programme,
            status="DRAFT",
            guidingZoningRegulations="Original",
        )

        response = self.client.patch(
            f"/project-programmes/{programme.id}/sections/design-criteria/",
            {
                "links": [{"value": "", "description": "Description"}],
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(ProjectProgrammeLink.objects.exists())

    def test_post_section_traffic_planning_criteria_creates_section(self):
        programme = self._create_project_programme(briefProjectProgramme=False)

        response = self.client.post(
            f"/project-programmes/{programme.id}/sections/traffic-planning-criteria/",
            {},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(str(response.data["project_programme"]), str(programme.id))

    def test_post_section_urban_spacing_planning_criteria_creates_section(self):
        programme = self._create_project_programme(briefProjectProgramme=False)

        response = self.client.post(
            f"/project-programmes/{programme.id}/sections/urban-spacing-planning-criteria/",
            {},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(str(response.data["project_programme"]), str(programme.id))

    def test_post_section_maintenance_needs_creates_section(self):
        programme = self._create_project_programme(briefProjectProgramme=False)

        response = self.client.post(
            f"/project-programmes/{programme.id}/sections/maintenance-needs/",
            {"maintenanceNeeds": "Some needs"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(str(response.data["project_programme"]), str(programme.id))

    def test_post_section_interaction_and_related_projects_creates_section(self):
        programme = self._create_project_programme(briefProjectProgramme=False)

        response = self.client.post(
            f"/project-programmes/{programme.id}/sections/interaction-and-related-projects/",
            {},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(str(response.data["project_programme"]), str(programme.id))

    def test_post_section_other_attachments_creates_section(self):
        programme = self._create_project_programme(briefProjectProgramme=False)

        response = self.client.post(
            f"/project-programmes/{programme.id}/sections/other-attachments/",
            {},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(str(response.data["project_programme"]), str(programme.id))

    def test_post_link_creates_link(self):
        programme = self._create_project_programme()
        other_attachments = ProjectProgrammeOtherAttachments.objects.create(
            project_programme=programme, status="DRAFT"
        )
        content_type = ContentType.objects.get_for_model(ProjectProgrammeOtherAttachments)

        response = self.client.post(
            f"/project-programmes/{programme.id}/sections/links/",
            {
                "contentType": content_type.id,
                "objectId": str(other_attachments.id),
                "value": "https://example.com",
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["value"], "https://example.com")
        self.assertTrue(ProjectProgrammeLink.objects.filter(id=response.data["id"]).exists())

    def test_post_link_rejects_section_from_different_programme(self):
        programme = self._create_project_programme(project=self.project)
        second_programme = self._create_project_programme(project=self.second_project)
        other_attachments = ProjectProgrammeOtherAttachments.objects.create(
            project_programme=second_programme,
            status="DRAFT",
        )
        content_type = ContentType.objects.get_for_model(ProjectProgrammeOtherAttachments)

        response = self.client.post(
            f"/project-programmes/{programme.id}/sections/links/",
            {
                "contentType": content_type.id,
                "objectId": str(other_attachments.id),
                "value": "https://example.com",
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertFalse(ProjectProgrammeLink.objects.filter(objectId=other_attachments.id).exists())

    def test_post_link_rejects_non_programme_section_content_type(self):
        programme = self._create_project_programme(project=self.project)
        non_section_content_type = ContentType.objects.get_for_model(Project)

        response = self.client.post(
            f"/project-programmes/{programme.id}/sections/links/",
            {
                "contentType": non_section_content_type.id,
                "objectId": str(self.project.id),
                "value": "https://example.com",
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertFalse(ProjectProgrammeLink.objects.exists())

    def test_patch_link_updates_link(self):
        programme = self._create_project_programme()
        other_attachments = ProjectProgrammeOtherAttachments.objects.create(
            project_programme=programme, status="DRAFT"
        )
        content_type = ContentType.objects.get_for_model(ProjectProgrammeOtherAttachments)
        link = ProjectProgrammeLink.objects.create(
            contentType=content_type,
            objectId=other_attachments.id,
            value="https://original.com",
        )

        response = self.client.patch(
            f"/project-programmes/{programme.id}/sections/links/{link.id}/",
            {"value": "https://updated.com"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["value"], "https://updated.com")

    def test_delete_link_removes_link(self):
        programme = self._create_project_programme()
        other_attachments = ProjectProgrammeOtherAttachments.objects.create(
            project_programme=programme, status="DRAFT"
        )
        content_type = ContentType.objects.get_for_model(ProjectProgrammeOtherAttachments)
        link = ProjectProgrammeLink.objects.create(
            contentType=content_type,
            objectId=other_attachments.id,
            value="https://example.com",
        )

        response = self.client.delete(
            f"/project-programmes/{programme.id}/sections/links/{link.id}/",
        )

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(ProjectProgrammeLink.objects.filter(id=link.id).exists())

    def test_delete_link_rejects_link_from_completed_section(self):
        programme = self._create_project_programme()
        other_attachments = ProjectProgrammeOtherAttachments.objects.create(
            project_programme=programme, status="COMPLETE"
        )
        content_type = ContentType.objects.get_for_model(ProjectProgrammeOtherAttachments)
        link = ProjectProgrammeLink.objects.create(
            contentType=content_type,
            objectId=other_attachments.id,
            value="https://example.com",
        )

        response = self.client.delete(
            f"/project-programmes/{programme.id}/sections/links/{link.id}/",
        )

        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            response.data["detail"],
            "Links can only be modified for entities in DRAFT status.",
        )
        self.assertTrue(ProjectProgrammeLink.objects.filter(id=link.id).exists())

    def test_link_writes_are_blocked_when_programme_is_complete(self):
        programme = self._create_project_programme(status="COMPLETE")
        section = ProjectProgrammeOtherAttachments.objects.create(
            project_programme=programme,
            status="DRAFT",
        )
        content_type = ContentType.objects.get_for_model(ProjectProgrammeOtherAttachments)
        link = ProjectProgrammeLink.objects.create(
            contentType=content_type,
            objectId=section.id,
            value="https://original.com",
        )

        create_response = self.client.post(
            f"/project-programmes/{programme.id}/sections/links/",
            {
                "contentType": content_type.id,
                "objectId": str(section.id),
                "value": "https://new.com",
            },
            format="json",
        )
        update_response = self.client.patch(
            f"/project-programmes/{programme.id}/sections/links/{link.id}/",
            {"value": "https://updated.com"},
            format="json",
        )
        delete_response = self.client.delete(
            f"/project-programmes/{programme.id}/sections/links/{link.id}/",
        )

        self.assertEqual(create_response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(update_response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(delete_response.status_code, status.HTTP_409_CONFLICT)
        link.refresh_from_db()
        self.assertEqual(link.value, "https://original.com")

    def test_patch_link_rejects_link_from_different_programme(self):
        programme = self._create_project_programme(project=self.project)
        second_programme = self._create_project_programme(project=self.second_project)
        other_attachments = ProjectProgrammeOtherAttachments.objects.create(
            project_programme=second_programme,
            status="DRAFT",
        )
        content_type = ContentType.objects.get_for_model(ProjectProgrammeOtherAttachments)
        link = ProjectProgrammeLink.objects.create(
            contentType=content_type,
            objectId=other_attachments.id,
            value="https://original.com",
        )

        response = self.client.patch(
            f"/project-programmes/{programme.id}/sections/links/{link.id}/",
            {"value": "https://updated.com"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        link.refresh_from_db()
        self.assertEqual(link.value, "https://original.com")

    def test_patch_link_cannot_change_target(self):
        programme = self._create_project_programme(project=self.project)
        other_attachments = ProjectProgrammeOtherAttachments.objects.create(
            project_programme=programme,
            status="DRAFT",
        )
        second_programme = self._create_project_programme(project=self.second_project)
        another_attachments = ProjectProgrammeOtherAttachments.objects.create(
            project_programme=second_programme,
            status="DRAFT",
        )
        content_type = ContentType.objects.get_for_model(ProjectProgrammeOtherAttachments)
        link = ProjectProgrammeLink.objects.create(
            contentType=content_type,
            objectId=other_attachments.id,
            value="https://original.com",
        )

        response = self.client.patch(
            f"/project-programmes/{programme.id}/sections/links/{link.id}/",
            {"objectId": str(another_attachments.id)},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        link.refresh_from_db()
        self.assertEqual(link.objectId, other_attachments.id)

    def test_delete_link_rejects_link_from_different_programme(self):
        programme = self._create_project_programme(project=self.project)
        second_programme = self._create_project_programme(project=self.second_project)
        other_attachments = ProjectProgrammeOtherAttachments.objects.create(
            project_programme=second_programme,
            status="DRAFT",
        )
        content_type = ContentType.objects.get_for_model(ProjectProgrammeOtherAttachments)
        link = ProjectProgrammeLink.objects.create(
            contentType=content_type,
            objectId=other_attachments.id,
            value="https://example.com",
        )

        response = self.client.delete(
            f"/project-programmes/{programme.id}/sections/links/{link.id}/",
        )

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertTrue(ProjectProgrammeLink.objects.filter(id=link.id).exists())

    def test_patch_nonexistent_link_returns_404(self):
        programme = self._create_project_programme()

        response = self.client.patch(
            f"/project-programmes/{programme.id}/sections/links/{uuid.uuid4()}/",
            {"value": "https://example.com"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_patch_link_on_locked_section_returns_409(self):
        """Every link write on a locked section answers 409, like section attachments."""
        programme = self._create_project_programme()
        other_attachments = ProjectProgrammeOtherAttachments.objects.create(
            project_programme=programme, status="COMPLETE"
        )
        link = ProjectProgrammeLink.objects.create(
            contentType=ContentType.objects.get_for_model(ProjectProgrammeOtherAttachments),
            objectId=other_attachments.id,
            value="https://example.com",
        )

        response = self.client.patch(
            f"/project-programmes/{programme.id}/sections/links/{link.id}/",
            {"value": "https://hel.fi"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        link.refresh_from_db()
        self.assertEqual(link.value, "https://example.com")

    def test_invalid_link_on_draft_section_still_returns_400(self):
        programme = self._create_project_programme()
        other_attachments = ProjectProgrammeOtherAttachments.objects.create(
            project_programme=programme, status="DRAFT"
        )

        response = self.client.post(
            f"/project-programmes/{programme.id}/sections/links/",
            {
                "contentType": ContentType.objects.get_for_model(
                    ProjectProgrammeOtherAttachments
                ).id,
                "objectId": str(other_attachments.id),
                "value": " ",
                "description": "Description",
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_individual_link_create_and_update_description(self):
        programme = self._create_project_programme()
        section = ProjectProgrammeOtherAttachments.objects.create(project_programme=programme)
        response = self.client.post(
            f"/project-programmes/{programme.id}/sections/links/",
            {
                "contentType": ContentType.objects.get_for_model(section).id,
                "objectId": str(section.id),
                "value": "www.news.com",
                "description": "News",
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["description"], "News")
        response = self.client.patch(
            f"/project-programmes/{programme.id}/sections/links/{response.data['id']}/",
            {"description": "Updated"}, format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["value"], "www.news.com")
        self.assertEqual(response.data["description"], "Updated")
        response = self.client.patch(
            f"/project-programmes/{programme.id}/sections/links/{response.data['id']}/",
            {"value": " "}, format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_individual_link_validates_schemes_on_create_and_update(self):
        programme = self._create_project_programme()
        section = ProjectProgrammeOtherAttachments.objects.create(project_programme=programme)
        url = f"/project-programmes/{programme.id}/sections/links/"
        payload = {
            "contentType": ContentType.objects.get_for_model(section).id,
            "objectId": str(section.id),
            "value": "javascript:alert(1)",
        }
        response = self.client.post(url, payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        payload["value"] = "pw:document"
        response = self.client.post(url, payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        link = ProjectProgrammeLink.objects.get(pk=response.data["id"])
        response = self.client.patch(f"{url}{link.id}/", {"value": "data:text/html,test"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        link.refresh_from_db()
        self.assertEqual(link.value, "pw:document")

    def test_link_on_locked_section_returns_409(self):
        """Regression: link serializer must check section_instance.is_locked, not the undefined `instance`."""
        programme = self._create_project_programme()
        other_attachments = ProjectProgrammeOtherAttachments.objects.create(
            project_programme=programme, status="COMPLETE"
        )
        content_type = ContentType.objects.get_for_model(ProjectProgrammeOtherAttachments)

        response = self.client.post(
            f"/project-programmes/{programme.id}/sections/links/",
            {
                "contentType": content_type.id,
                "objectId": str(other_attachments.id),
                "value": "https://example.com",
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)

class ProjectProgrammeSerializerTestCase(TestCase):
    def setUp(self):
        self.project_district = ProjectDistrict.objects.create(
            name="Pasila",
            level="district",
            path="Pasila",
        )
        self.project = Project.objects.create(
            name="Serializer project",
            description="Serializer test project",
            projectDistrict=self.project_district,
        )
        self.project_programme = ProjectProgramme.objects.create(
            project=self.project,
            status="DRAFT",
            briefProjectProgramme=True,
        )

    def _basic_info_payload(self):
        return {
            "projectProgrammeCompiler": "Compiler",
            "personsInvolved": "Person",
            "inspector": "Inspector",
            "estimatedCosts": "100000",
        }

    def test_basic_info_create_allows_incomplete_brief_fields(self):
        serializer = ProjectProgrammeBasicInfoUpdateSerializer(
            data={
                "project_programme": str(self.project_programme.id),
            }
        )

        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertFalse(serializer.fields["projectProgrammeCompiler"].required)
        self.assertFalse(serializer.fields["personsInvolved"].required)
        self.assertFalse(serializer.fields["inspector"].required)
        self.assertFalse(serializer.fields["estimatedCosts"].required)

    def test_basic_info_partial_update_allows_omitting_previously_saved_required_fields(self):
        basic_info = ProjectProgrammeBasicInfo.objects.create(
            project_programme=self.project_programme,
            status="DRAFT",
            projectName=self.project.name,
            district=self.project_district.name,
            **self._basic_info_payload(),
        )

        serializer = ProjectProgrammeBasicInfoUpdateSerializer(
            basic_info,
            data={"projectProgrammeCompiler": "Updated compiler"},
            partial=True,
        )

        self.assertTrue(serializer.is_valid(), serializer.errors)
        updated = serializer.save()
        self.assertEqual(updated.projectProgrammeCompiler, "Updated compiler")
        self.assertEqual(updated.personsInvolved, "Person")

    def test_basic_info_complete_fields_are_required_and_brief_field_hidden(self):
        programme = ProjectProgramme.objects.create(
            project=Project.objects.create(
                name="Complete serializer project",
                description="Complete serializer test project",
                projectDistrict=self.project_district,
            ),
            status="DRAFT",
            briefProjectProgramme=False,
        )
        basic_info = ProjectProgrammeBasicInfo.objects.create(
            project_programme=programme,
            status="DRAFT",
        )
        serializer = ProjectProgrammeBasicInfoUpdateSerializer(
            basic_info,
            data={},
            partial=False,
        )

        self.assertFalse(serializer.is_valid())
        self.assertIn("summary", serializer.errors)
        self.assertIn("strategyGoals", serializer.errors)
        self.assertNotIn("estimatedCosts", serializer.fields)
        self.assertFalse(serializer.fields["inspector"].required)
        self.assertFalse(serializer.fields["specialConsiderations"].required)

        get_serializer = ProjectProgrammeBasicInfoGetSerializer(basic_info)
        self.assertNotIn("estimatedCosts", get_serializer.fields)
        self.assertIn("specialConsiderations", get_serializer.fields)

    def test_basic_info_update_serializer_requires_draft_status(self):
        basic_info = ProjectProgrammeBasicInfo.objects.create(
            project_programme=self.project_programme,
            status="COMPLETE",
            projectName="Existing name",
            district="Existing district",
        )

        serializer = ProjectProgrammeBasicInfoUpdateSerializer(
            basic_info,
            data={"summary": "Updated"},
            partial=True,
        )

        self.assertFalse(serializer.is_valid())
        self.assertIn("status", serializer.errors)

    def test_project_programme_update_serializer_blocks_extensive_to_brief_with_content(self):
        project_programme = ProjectProgramme.objects.create(
            project=Project.objects.create(
                name="Extensive project",
                description="Project with content",
                projectDistrict=self.project_district,
            ),
            status="DRAFT",
            briefProjectProgramme=False,
        )
        ProjectProgrammeDesignCriteria.objects.create(
            project_programme=project_programme,
            status="DRAFT",
            guidingZoningRegulations="Existing content",
        )

        serializer = ProjectProgrammeUpdateSerializer(
            project_programme,
            data={"briefProjectProgramme": True},
            partial=True,
        )

        self.assertFalse(serializer.is_valid())
        self.assertIn("briefProjectProgramme", serializer.errors)

    def test_project_programme_update_serializer_rejects_project_change(self):
        other_project = Project.objects.create(
            name="Other serializer project",
            description="Other serializer test project",
            projectDistrict=self.project_district,
        )

        serializer = ProjectProgrammeUpdateSerializer(
            self.project_programme,
            data={"project": str(other_project.id)},
            partial=True,
        )

        self.assertFalse(serializer.is_valid())
        self.assertIn("project", serializer.errors)

    def test_link_update_serializer_blocks_locked_section(self):
        other_attachments = ProjectProgrammeOtherAttachments.objects.create(
            project_programme=self.project_programme, status="COMPLETE"
        )
        content_type = ContentType.objects.get_for_model(ProjectProgrammeOtherAttachments)

        serializer = ProjectProgrammeLinkUpdateSerializer(
            data={
                "contentType": content_type.id,
                "objectId": str(other_attachments.id),
                "value": "https://example.com",
            }
        )

        self.assertFalse(serializer.is_valid())
        self.assertIn("detail", serializer.errors)

    def test_link_update_serializer_cannot_change_target(self):
        attachments_1 = ProjectProgrammeOtherAttachments.objects.create(
            project_programme=self.project_programme,
            status="DRAFT",
        )
        other_programme = ProjectProgramme.objects.create(
            project=Project.objects.create(
                name="Another serializer project",
                description="Another serializer test project",
                projectDistrict=self.project_district,
            ),
            status="DRAFT",
            briefProjectProgramme=True,
        )
        attachments_2 = ProjectProgrammeOtherAttachments.objects.create(
            project_programme=other_programme,
            status="DRAFT",
        )
        content_type = ContentType.objects.get_for_model(ProjectProgrammeOtherAttachments)
        link = ProjectProgrammeLink.objects.create(
            contentType=content_type,
            objectId=attachments_1.id,
            value="https://example.com",
        )

        serializer = ProjectProgrammeLinkUpdateSerializer(
            link,
            data={"objectId": str(attachments_2.id)},
            partial=True,
        )

        self.assertFalse(serializer.is_valid())
        self.assertIn("detail", serializer.errors)


class ProjectProgrammePermissionTestCase(TestCase):
    def setUp(self):
        self.client = APIClient()

        restricted_group_name = getattr(
            settings,
            "RESTRICTED_PROGRAMMER_AD_GROUP",
            "sg_kymp_sso_io_rajoitetut_ohjelmoijat",
        )
        self.restricted_programmer_group = ADGroup.objects.create(
            name=restricted_group_name,
            display_name="Restricted Programmers",
        )
        self.viewer_group = ADGroup.objects.create(
            name="sg_kymp_sso_io_katselijat_muut",
            display_name="Viewers",
        )
        self.project_manager_group = ADGroup.objects.create(
            name="sg_kymp_sso_io_projektipaallikot",
            display_name="Project managers",
        )
        self.transport_landscape_planning_group = ADGroup.objects.create(
            name=get_transport_landscape_planning_group_name(),
            display_name="Transport and landscape planning",
        )
        self.planner_group = ADGroup.objects.create(
            name="sg_kymp_sso_io_ohjelmoijat",
            display_name="Planners",
        )
        self.coordinator_group = ADGroup.objects.create(
            name="sg_kymp_sso_io_koordinaattorit",
            display_name="Coordinators",
        )
        self.project_area_planner_group = ADGroup.objects.create(
            name="sg_kymp_sso_io_projektialueiden_ohjelmoijat",
            display_name="Project area planners",
        )

        self.allowed_user = User.objects.create_user(
            username="allowed.programmer@test.fi",
            email="allowed.programmer@test.fi",
        )
        self.allowed_user.ad_groups.add(self.restricted_programmer_group)

        self.unassigned_user = User.objects.create_user(
            username="unassigned.programmer@test.fi",
            email="unassigned.programmer@test.fi",
        )
        self.unassigned_user.ad_groups.add(self.restricted_programmer_group)

        self.project_manager_user = User.objects.create_user(
            username="project.manager@test.fi",
            email="project.manager@test.fi",
        )
        self.project_manager_user.ad_groups.add(self.project_manager_group)

        self.responsible_viewer_user = User.objects.create_user(
            username="responsible.viewer@test.fi",
            email="responsible.viewer@test.fi",
        )
        self.responsible_viewer_user.ad_groups.add(self.viewer_group)

        self.transport_landscape_planning_user = User.objects.create_user(
            username="transport.landscape.planning.user@test.fi",
            email="transport.landscape.planning.user@test.fi",
        )
        self.transport_landscape_planning_user.ad_groups.add(self.transport_landscape_planning_group)

        self.planner_user = User.objects.create_user(
            username="planner.user@test.fi",
            email="planner.user@test.fi",
        )
        self.planner_user.ad_groups.add(self.planner_group)

        self.coordinator_user = User.objects.create_user(
            username="coordinator.user@test.fi",
            email="coordinator.user@test.fi",
        )
        self.coordinator_user.ad_groups.add(self.coordinator_group)

        self.project_area_planner_user = User.objects.create_user(
            username="project.area.planner@test.fi",
            email="project.area.planner@test.fi",
        )
        self.project_area_planner_user.ad_groups.add(self.project_area_planner_group)

        self.responsible_person = Person.objects.create(
            firstName="Responsible",
            lastName="Viewer",
            email="responsible.viewer@test.fi",
            title="Landscape architect",
            phone="0401234567",
        )
        self.responsible_programmer_person = Person.objects.create(
            firstName="Allowed",
            lastName="Programmer",
            email="allowed.programmer@test.fi",
            title="Programmer",
            phone="0402345678",
        )
        self.responsible_programmer = ProjectProgrammer.objects.create(
            firstName="Allowed",
            lastName="Programmer",
            person=self.responsible_programmer_person,
        )

        self.district = ProjectDistrict.objects.create(
            name="Auth district",
            level="district",
            path="Auth district",
        )

        self.allowed_class = ProjectClass.objects.create(
            name="Allowed class",
            path="8 03/Allowed class",
        )
        self.unassigned_class = ProjectClass.objects.create(
            name="Unassigned class",
            path="8 03/Unassigned class",
        )
        self.project_area_class = ProjectClass.objects.create(
            name="Project area class",
            path="8 08 Project areas/8 08 01 Project area",
        )

        self.allowed_project = Project.objects.create(
            name="Allowed programme project",
            description="Project in assigned class",
            projectDistrict=self.district,
            projectClass=self.allowed_class,
            personPlanning=self.responsible_person,
            personProgramming=self.responsible_programmer,
        )
        self.unassigned_project = Project.objects.create(
            name="Unassigned programme project",
            description="Project outside assigned class",
            projectDistrict=self.district,
            projectClass=self.unassigned_class,
        )
        self.responsible_project = Project.objects.create(
            name="Responsible project",
            description="Project for responsible creator",
            projectDistrict=self.district,
            personPlanning=self.responsible_person,
        )
        self.project_area_project = Project.objects.create(
            name="Project area project",
            description="Project in the project-area class",
            projectDistrict=self.district,
            projectClass=self.project_area_class,
        )

        self.allowed_programme = ProjectProgramme.objects.create(
            project=self.allowed_project,
            status="DRAFT",
            briefProjectProgramme=True,
        )
        self.unassigned_programme = ProjectProgramme.objects.create(
            project=self.unassigned_project,
            status="DRAFT",
            briefProjectProgramme=True,
        )

        ClassProgrammerAssignment.objects.create(
            user=self.allowed_user,
            project_class=self.allowed_class,
        )

    def test_restricted_programmer_can_retrieve_project_programme(self):
        self.client.force_authenticate(user=self.allowed_user)

        response = self.client.get(f"/project-programmes/{self.allowed_programme.id}/")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["id"], str(self.allowed_programme.id))

    def test_restricted_programmer_can_partial_update_assigned_project_programme(self):
        self.client.force_authenticate(user=self.allowed_user)

        response = self.client.patch(
            f"/project-programmes/{self.allowed_programme.id}/",
            {"briefProjectProgramme": False},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.allowed_programme.refresh_from_db()
        self.assertFalse(self.allowed_programme.briefProjectProgramme)

    def test_restricted_programmer_cannot_reassign_assigned_programme_to_unassigned_project(self):
        self.client.force_authenticate(user=self.allowed_user)

        response = self.client.patch(
            f"/project-programmes/{self.allowed_programme.id}/",
            {"project": str(self.unassigned_project.id)},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("project", response.data)
        self.allowed_programme.refresh_from_db()
        self.assertEqual(self.allowed_programme.project_id, self.allowed_project.id)

    def test_restricted_programmer_can_switch_type_for_assigned_project_programme(self):
        self.client.force_authenticate(user=self.allowed_user)

        response = self.client.post(
            f"/project-programmes/{self.allowed_programme.id}/switch-type/",
            {},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.allowed_programme.refresh_from_db()
        self.assertFalse(self.allowed_programme.briefProjectProgramme)

    def test_restricted_programmer_can_transition_assigned_project_programme_to_complete(self):
        self.client.force_authenticate(user=self.allowed_user)
        ProjectProgrammeViewSetTestCase._fill_required_sections(self, self.allowed_programme)

        response = self.client.post(
            f"/project-programmes/{self.allowed_programme.id}/transitions/",
            {"to": "COMPLETE"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.allowed_programme.refresh_from_db()
        self.assertEqual(self.allowed_programme.status, "COMPLETE")

    def test_restricted_programmer_can_transition_assigned_section_to_complete(self):
        self.client.force_authenticate(user=self.allowed_user)
        basic_info = ProjectProgrammeBasicInfo.objects.create(
            project_programme=self.allowed_programme,
            status="DRAFT",
            projectName="Allowed",
            district="District",
            projectProgrammeCompiler="Compiler",
            summary="Summary",
            estimatedCosts="100000",
        )

        response = self.client.post(
            f"/project-programmes/{self.allowed_programme.id}/sections/basic-info/transitions/",
            {"to": "COMPLETE"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        basic_info.refresh_from_db()
        self.assertEqual(basic_info.status, "COMPLETE")

    def test_restricted_programmer_cannot_update_unassigned_project_programme(self):
        self.client.force_authenticate(user=self.unassigned_user)

        response = self.client.patch(
            f"/project-programmes/{self.unassigned_programme.id}/",
            {"briefProjectProgramme": False},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_restricted_transport_planner_can_edit_only_assigned_programmes(self):
        self.allowed_user.ad_groups.add(self.transport_landscape_planning_group)
        self.client.force_authenticate(user=self.allowed_user)

        allowed_response = self.client.patch(
            f"/project-programmes/{self.allowed_programme.id}/",
            {"briefProjectProgramme": False},
            format="json",
        )
        self.assertEqual(allowed_response.status_code, status.HTTP_200_OK)

        denied_response = self.client.patch(
            f"/project-programmes/{self.unassigned_programme.id}/",
            {"briefProjectProgramme": False},
            format="json",
        )
        self.assertEqual(denied_response.status_code, status.HTTP_403_FORBIDDEN)

        ProjectProgrammeBasicInfo.objects.create(
            project_programme=self.unassigned_programme,
            status="DRAFT",
            summary="Outside assigned scope",
        )
        denied_section_response = self.client.patch(
            f"/project-programmes/{self.unassigned_programme.id}/sections/basic-info/",
            {"summary": "Must remain unchanged"},
            format="json",
        )
        self.assertEqual(denied_section_response.status_code, status.HTTP_403_FORBIDDEN)

    def test_restricted_transport_planner_can_return_only_assigned_programmes_to_draft(self):
        self.allowed_user.ad_groups.add(self.transport_landscape_planning_group)
        self.allowed_programme.status = "COMPLETE"
        self.allowed_programme.save()
        self.unassigned_programme.status = "COMPLETE"
        self.unassigned_programme.save()
        self.client.force_authenticate(user=self.allowed_user)

        allowed_response = self.client.post(
            f"/project-programmes/{self.allowed_programme.id}/transitions/",
            {"to": "DRAFT"},
            format="json",
        )
        self.assertEqual(allowed_response.status_code, status.HTTP_200_OK)

        denied_response = self.client.post(
            f"/project-programmes/{self.unassigned_programme.id}/transitions/",
            {"to": "DRAFT"},
            format="json",
        )
        self.assertEqual(denied_response.status_code, status.HTTP_403_FORBIDDEN)

    def test_restricted_programmer_can_create_only_in_assigned_class_scope(self):
        assigned_project = Project.objects.create(
            name="Assigned class project without programme",
            description="Project in assigned class with no existing programme",
            projectDistrict=self.district,
            projectClass=self.allowed_class,
        )
        self.client.force_authenticate(user=self.allowed_user)

        allowed_response = self.client.post(
            "/project-programmes/",
            {"project": str(assigned_project.id)},
            format="json",
        )
        self.assertEqual(allowed_response.status_code, status.HTTP_201_CREATED)

        outside_scope_project = Project.objects.create(
            name="Outside assigned class project",
            description="Project outside the restricted programmer's scope",
            projectDistrict=self.district,
            projectClass=self.unassigned_class,
        )
        denied_response = self.client.post(
            "/project-programmes/",
            {"project": str(outside_scope_project.id)},
            format="json",
        )
        self.assertEqual(denied_response.status_code, status.HTTP_403_FORBIDDEN)

    def test_coordinator_can_create_project_programme(self):
        self.client.force_authenticate(user=self.coordinator_user)

        response = self.client.post(
            "/project-programmes/",
            {"project": str(self.responsible_project.id)},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    def test_project_area_planner_can_create_only_for_project_area_project(self):
        self.project_area_planner_user.ad_groups.add(self.planner_group)
        self.client.force_authenticate(user=self.project_area_planner_user)

        allowed_response = self.client.post(
            "/project-programmes/",
            {"project": str(self.project_area_project.id)},
            format="json",
        )
        self.assertEqual(allowed_response.status_code, status.HTTP_201_CREATED)

        denied_response = self.client.post(
            "/project-programmes/",
            {"project": str(self.responsible_project.id)},
            format="json",
        )
        self.assertEqual(denied_response.status_code, status.HTTP_403_FORBIDDEN)

    def test_project_area_planner_can_read_all_and_modify_only_area_programmes(self):
        area_programme = ProjectProgramme.objects.create(
            project=self.project_area_project,
            status="DRAFT",
            briefProjectProgramme=True,
        )
        self.client.force_authenticate(user=self.project_area_planner_user)

        read_response = self.client.get(f"/project-programmes/{self.allowed_programme.id}/")
        self.assertEqual(read_response.status_code, status.HTTP_200_OK)

        self.project_area_planner_user.ad_groups.add(self.planner_group)
        in_area_update_response = self.client.patch(
            f"/project-programmes/{area_programme.id}/",
            {"briefProjectProgramme": False},
            format="json",
        )
        self.assertEqual(in_area_update_response.status_code, status.HTTP_200_OK)

        out_of_area_update_response = self.client.patch(
            f"/project-programmes/{self.allowed_programme.id}/",
            {"briefProjectProgramme": False},
            format="json",
        )
        self.assertEqual(out_of_area_update_response.status_code, status.HTTP_403_FORBIDDEN)

    def test_project_area_planner_can_switch_type_only_for_area_programmes(self):
        area_programme = ProjectProgramme.objects.create(
            project=self.project_area_project,
            status="DRAFT",
            briefProjectProgramme=True,
        )
        self.client.force_authenticate(user=self.project_area_planner_user)

        in_area_response = self.client.post(
            f"/project-programmes/{area_programme.id}/switch-type/"
        )
        self.assertEqual(in_area_response.status_code, status.HTTP_200_OK)

        out_of_area_response = self.client.post(
            f"/project-programmes/{self.unassigned_programme.id}/switch-type/"
        )
        self.assertEqual(out_of_area_response.status_code, status.HTTP_403_FORBIDDEN)

    def test_planner_can_create_project_programme(self):
        self.client.force_authenticate(user=self.planner_user)

        response = self.client.post(
            "/project-programmes/",
            {"project": str(self.responsible_project.id)},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    def test_transport_landscape_planning_user_can_create_project_programme(self):
        self.client.force_authenticate(user=self.transport_landscape_planning_user)

        response = self.client.post(
            "/project-programmes/",
            {"project": str(self.responsible_project.id)},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    def test_who_am_i_includes_transport_landscape_planning_and_other_memberships(self):
        for extra_group in (
            None,
            self.viewer_group,
            self.project_manager_group,
            self.restricted_programmer_group,
        ):
            with self.subTest(extra_group=extra_group):
                groups = [self.transport_landscape_planning_group]
                if extra_group:
                    groups.append(extra_group)
                self.transport_landscape_planning_user.ad_groups.set(groups)
                self.client.force_authenticate(user=self.transport_landscape_planning_user)

                response = self.client.get("/who-am-i/")

                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.assertCountEqual(
                    [group["name"] for group in response.json()["ad_groups"]],
                    [group.name for group in groups],
                )

    @override_settings(TRANSPORT_LANDSCAPE_PLANNING_AD_GROUP="transport_landscape_planning") 
    def test_who_am_i_includes_configured_transport_landscape_planning_group(self):
        group = ADGroup.objects.create(name="transport_landscape_planning", display_name="Transport and Landscape Planning")
        self.transport_landscape_planning_user.ad_groups.set([group])
        self.client.force_authenticate(user=self.transport_landscape_planning_user)

        response = self.client.get("/who-am-i/")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            response.json()["ad_groups"],
            [{"id": group.name, "name": group.name, "display_name": group.display_name}],
        )


    def test_transport_landscape_planning_mixed_memberships_can_create_except_restricted(self):
        for extra_group, expected_status in (
            (self.viewer_group, status.HTTP_201_CREATED),
            (self.project_manager_group, status.HTTP_201_CREATED),
            (self.restricted_programmer_group, status.HTTP_403_FORBIDDEN),
        ):
            with self.subTest(extra_group=extra_group.name):
                self.transport_landscape_planning_user.ad_groups.set(
                    [self.transport_landscape_planning_group, extra_group]
                )
                self.client.force_authenticate(user=self.transport_landscape_planning_user)

                response = self.client.post(
                    "/project-programmes/",
                    {"project": str(self.responsible_project.id)},
                    format="json",
                )

                self.assertEqual(response.status_code, expected_status)
                ProjectProgramme.objects.filter(project=self.responsible_project).delete()

    def test_transport_landscape_planning_user_can_edit_switch_and_complete_with_other_memberships(self):
        programme = self.unassigned_programme
        programme.briefProjectProgramme = False
        programme.save()
        ProjectProgrammeViewSetTestCase._fill_required_sections(self, programme)
        for extra_group, expected_update_status in (
            (None, status.HTTP_200_OK),
            (self.viewer_group, status.HTTP_200_OK),
            (self.project_manager_group, status.HTTP_200_OK),
            (self.restricted_programmer_group, status.HTTP_403_FORBIDDEN),
        ):
            with self.subTest(extra_group=extra_group):
                groups = [self.transport_landscape_planning_group]
                if extra_group:
                    groups.append(extra_group)
                self.transport_landscape_planning_user.ad_groups.set(groups)
                self.client.force_authenticate(user=self.transport_landscape_planning_user)
                programme.status = "DRAFT"
                programme.briefProjectProgramme = True
                programme.save()

                response = self.client.patch(
                    f"/project-programmes/{programme.id}/",
                    {"briefProjectProgramme": True},
                    format="json",
                )
                self.assertEqual(response.status_code, expected_update_status)
                if expected_update_status == status.HTTP_403_FORBIDDEN:
                    continue

                response = self.client.post(f"/project-programmes/{programme.id}/switch-type/")
                self.assertEqual(response.status_code, status.HTTP_200_OK)
                programme.refresh_from_db()
                self.assertFalse(programme.briefProjectProgramme)

                response = self.client.post(
                    f"/project-programmes/{programme.id}/transitions/",
                    {"to": "COMPLETE"},
                    format="json",
                )
                self.assertEqual(response.status_code, status.HTTP_200_OK)
                programme.refresh_from_db()
                self.assertEqual(programme.status, "COMPLETE")

    def test_project_manager_can_edit_and_switch_draft_programme(self):
        self.client.force_authenticate(user=self.project_manager_user)

        update_response = self.client.patch(
            f"/project-programmes/{self.allowed_programme.id}/",
            {"briefProjectProgramme": False},
            format="json",
        )
        self.assertEqual(update_response.status_code, status.HTTP_200_OK)

        switch_response = self.client.post(
            f"/project-programmes/{self.allowed_programme.id}/switch-type/"
        )

        self.assertEqual(switch_response.status_code, status.HTTP_200_OK)
        self.allowed_programme.refresh_from_db()
        self.assertTrue(self.allowed_programme.briefProjectProgramme)

    def test_project_manager_can_mark_programme_ready_with_or_without_transport_membership(self):
        programme = self.allowed_programme
        programme.briefProjectProgramme = False
        programme.save()
        ProjectProgrammeViewSetTestCase._fill_required_sections(self, programme)
        self.client.force_authenticate(user=self.project_manager_user)

        response = self.client.post(
            f"/project-programmes/{programme.id}/transitions/",
            {"to": "COMPLETE"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        programme.refresh_from_db()
        self.assertEqual(programme.status, "COMPLETE")

        self.project_manager_user.ad_groups.add(self.transport_landscape_planning_group)
        programme.status = "DRAFT"
        programme.save(update_fields=["status"])

        response = self.client.post(
            f"/project-programmes/{programme.id}/transitions/",
            {"to": "COMPLETE"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        programme.refresh_from_db()
        self.assertEqual(programme.status, "COMPLETE")

    def test_responsible_viewer_cannot_create_project_programme(self):
        self.client.force_authenticate(user=self.responsible_viewer_user)

        response = self.client.post(
            "/project-programmes/",
            {"project": str(self.responsible_project.id)},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_programmer_name_match_cannot_create_project_programme(self):
        user = User.objects.create_user(
            username="fallback.programmer@test.fi",
            email="fallback.programmer@test.fi",
        )
        user.ad_groups.add(self.viewer_group)
        programmer = ProjectProgrammer.objects.create(
            firstName="Fallback",
            lastName="Programmer",
        )
        project = Project.objects.create(
            name="Fallback project",
            description="Project for programmer-name fallback",
            projectDistrict=self.district,
            personProgramming=programmer,
        )
        self.client.force_authenticate(user=user)

        response = self.client.post(
            "/project-programmes/",
            {"project": str(project.id)},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_non_responsible_viewer_cannot_create_project_programme(self):
        non_responsible_viewer = User.objects.create_user(
            username="stranger.viewer@test.fi",
            email="stranger.viewer@test.fi",
        )
        non_responsible_viewer.ad_groups.add(self.viewer_group)
        self.client.force_authenticate(user=non_responsible_viewer)

        response = self.client.post(
            "/project-programmes/",
            {"project": str(self.responsible_project.id)},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_viewer_cannot_update_project_programme(self):
        self.client.force_authenticate(user=self.responsible_viewer_user)

        response = self.client.patch(
            f"/project-programmes/{self.allowed_programme.id}/",
            {"briefProjectProgramme": False},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_project_manager_can_edit_project_programme_data_in_draft(self):
        self.client.force_authenticate(user=self.project_manager_user)

        response = self.client.patch(
            f"/project-programmes/{self.allowed_programme.id}/",
            {"briefProjectProgramme": False},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.allowed_programme.refresh_from_db()
        self.assertFalse(self.allowed_programme.briefProjectProgramme)

    def test_project_manager_can_edit_draft_section_links_and_attachments(self):
        basic_info = ProjectProgrammeBasicInfo.objects.create(
            project_programme=self.allowed_programme,
            status="DRAFT",
            summary="Original summary",
        )
        self.client.force_authenticate(user=self.project_manager_user)

        section_response = self.client.patch(
            f"/project-programmes/{self.allowed_programme.id}/sections/basic-info/",
            {"summary": "Updated summary"},
            format="json",
        )
        self.assertEqual(section_response.status_code, status.HTTP_200_OK)

        link_response = self.client.post(
            f"/project-programmes/{self.allowed_programme.id}/sections/links/",
            {
                "contentType": ContentType.objects.get_for_model(
                    ProjectProgrammeBasicInfo
                ).id,
                "objectId": str(basic_info.id),
                "value": "https://example.com/project-manager-edit",
            },
            format="json",
        )
        self.assertEqual(link_response.status_code, status.HTTP_201_CREATED)

        attachment = SimpleUploadedFile(
            "project-manager.pdf",
            b"%PDF-1.4 project manager attachment",
            content_type="application/pdf",
        )
        attachment_response = self.client.post(
            f"/project-programmes/{self.allowed_programme.id}/sections/basic-info/attachments/",
            {"file": attachment},
            format="multipart",
        )
        self.assertEqual(attachment_response.status_code, status.HTTP_201_CREATED)

    def test_project_manager_cannot_edit_completed_project_programme(self):
        self.allowed_programme.status = "COMPLETE"
        self.allowed_programme.save()
        self.client.force_authenticate(user=self.project_manager_user)

        update_response = self.client.patch(
            f"/project-programmes/{self.allowed_programme.id}/",
            {"briefProjectProgramme": False},
            format="json",
        )
        self.assertEqual(update_response.status_code, status.HTTP_400_BAD_REQUEST)

        switch_response = self.client.post(
            f"/project-programmes/{self.allowed_programme.id}/switch-type/"
        )
        self.assertEqual(switch_response.status_code, status.HTTP_400_BAD_REQUEST)

        self.allowed_programme.refresh_from_db()
        self.assertTrue(self.allowed_programme.briefProjectProgramme)

    def test_project_manager_cannot_return_project_programme_to_draft(self):
        self.client.force_authenticate(user=self.project_manager_user)
        self.allowed_programme.status = "COMPLETE"
        self.allowed_programme.save()

        response = self.client.post(
            f"/project-programmes/{self.allowed_programme.id}/transitions/",
            {"to": "DRAFT"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.allowed_programme.refresh_from_db()
        self.assertEqual(self.allowed_programme.status, "COMPLETE")

    def test_transport_landscape_planning_user_can_return_programme_to_draft(self):
        self.client.force_authenticate(user=self.transport_landscape_planning_user)
        self.allowed_programme.status = "COMPLETE"
        self.allowed_programme.save()

        response = self.client.post(
            f"/project-programmes/{self.allowed_programme.id}/transitions/",
            {"to": "DRAFT"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.allowed_programme.refresh_from_db()
        self.assertEqual(self.allowed_programme.status, "DRAFT")

    def test_project_area_planner_can_only_return_own_area_programmes_to_draft(self):
        area_programme = ProjectProgramme.objects.create(
            project=self.project_area_project,
            status="COMPLETE",
            briefProjectProgramme=True,
        )
        self.allowed_programme.status = "COMPLETE"
        self.allowed_programme.save()
        self.client.force_authenticate(user=self.project_area_planner_user)

        allowed_response = self.client.post(
            f"/project-programmes/{area_programme.id}/transitions/",
            {"to": "DRAFT"},
            format="json",
        )
        self.assertEqual(allowed_response.status_code, status.HTTP_200_OK)

        denied_response = self.client.post(
            f"/project-programmes/{self.allowed_programme.id}/transitions/",
            {"to": "DRAFT"},
            format="json",
        )
        self.assertEqual(denied_response.status_code, status.HTTP_403_FORBIDDEN)

    def test_project_manager_can_mark_project_programme_complete(self):
        self.client.force_authenticate(user=self.project_manager_user)
        ProjectProgrammeViewSetTestCase._fill_required_sections(self, self.allowed_programme)

        response = self.client.post(
            f"/project-programmes/{self.allowed_programme.id}/transitions/",
            {"to": "COMPLETE"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.allowed_programme.refresh_from_db()
        self.assertEqual(self.allowed_programme.status, "COMPLETE")

    def test_project_manager_can_mark_project_programme_section_ready(self):
        self.client.force_authenticate(user=self.project_manager_user)
        ProjectProgrammeViewSetTestCase._fill_required_sections(self, self.allowed_programme)

        response = self.client.post(
            f"/project-programmes/{self.allowed_programme.id}/sections/basic-info/transitions/",
            {"to": "COMPLETE"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.allowed_programme.refresh_from_db()
        self.assertEqual(self.allowed_programme.status, "DRAFT")
        self.assertEqual(self.allowed_programme.basicInfo.status, "COMPLETE")

    def test_transport_landscape_planning_user_can_update_project_programme_without_membership(self):
        self.client.force_authenticate(user=self.transport_landscape_planning_user)

        response = self.client.patch(
            f"/project-programmes/{self.unassigned_programme.id}/",
            {"briefProjectProgramme": False},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_transport_landscape_planning_user_can_mark_project_programme_complete_without_membership(self):
        self.client.force_authenticate(user=self.transport_landscape_planning_user)
        ProjectProgrammeViewSetTestCase._fill_required_sections(self, self.unassigned_programme)

        response = self.client.post(
            f"/project-programmes/{self.unassigned_programme.id}/transitions/",
            {"to": "COMPLETE"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_transport_landscape_planning_user_can_mark_section_complete_without_membership(self):
        self.client.force_authenticate(user=self.transport_landscape_planning_user)
        basic_info = ProjectProgrammeBasicInfo.objects.create(
            project_programme=self.unassigned_programme,
            status="DRAFT",
            projectName="Unassigned",
            district="District",
            projectProgrammeCompiler="Compiler",
            summary="Summary",
            estimatedCosts="100000",
        )

        response = self.client.post(
            f"/project-programmes/{self.unassigned_programme.id}/sections/basic-info/transitions/",
            {"to": "COMPLETE"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        basic_info.refresh_from_db()
        self.assertEqual(basic_info.status, "COMPLETE")

    def test_project_programme_endpoint_requires_authentication(self):
        response = self.client.get(f"/project-programmes/{self.allowed_programme.id}/")

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_restricted_programmer_can_create_section_for_assigned_programme(self):
        self.client.force_authenticate(user=self.allowed_user)

        response = self.client.post(
            f"/project-programmes/{self.allowed_programme.id}/sections/basic-info/",
            {
                "projectProgrammeCompiler": "Compiler",
                "personsInvolved": "Person",
                "inspector": "Inspector",
                "estimatedCosts": "100000",
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    def test_restricted_programmer_cannot_create_section_for_unassigned_programme(self):
        self.client.force_authenticate(user=self.unassigned_user)

        response = self.client.post(
            f"/project-programmes/{self.unassigned_programme.id}/sections/basic-info/",
            {},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
