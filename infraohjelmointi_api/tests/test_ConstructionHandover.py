from importlib import import_module

from django.apps import apps
from django.db import connection, transaction
from django.test import SimpleTestCase, TestCase

from infraohjelmointi_api.models import ConstructionHandover, Project
from infraohjelmointi_api.serializers.ConstructionHandoverCreateSerializer import ConstructionHandoverCreateSerializer
from infraohjelmointi_api.serializers.ConstructionHandoverUpdateSerializer import ConstructionHandoverUpdateSerializer
from infraohjelmointi_api.serializers.ProjectCreateSerializer import ProjectCreateSerializer
from infraohjelmointi_api.serializers.ProjectGetSerializer import ProjectGetSerializer


class ConstructionHandoverLinkValidationTestCase(SimpleTestCase):
    def test_link_schemes(self):
        for serializer_class in (ConstructionHandoverCreateSerializer, ConstructionHandoverUpdateSerializer):
            for field in ("linkDesignDrawings", "linkCostAllocation", "linkContractBoundaries"):
                for value, expected in (
                    ("", True),
                    ("www.news.com", True),
                    ("https://example.com", True),
                    ("pw:projectwise-document", True),
                    ("javascript:alert(1)", False),
                    ("data:text/html,example", False),
                    ("java\tscript:alert(1)", False),
                    ("localhost:8080", False),
                ):
                    with self.subTest(serializer=serializer_class.__name__, field=field, value=value):
                        serializer = serializer_class(data={field: value}, partial=True)
                        self.assertEqual(serializer.is_valid(), expected, serializer.errors)
                        if not expected:
                            self.assertIn(field, serializer.errors)


class ConstructionHandoverTestCase(TestCase):
    def setUp(self):
        self.project = Project.objects.create(
            name="Construction handover project",
            description="Project used for construction handover tests",
        )

    def test_project_summary_tracks_active_handover_and_deletion(self):
        self.project.refresh_from_db()
        self.assertEqual(self.project.constructionHandoverStatus, "NOT_STARTED")
        completed = ConstructionHandover.objects.create(
            project=self.project, status="MOVED_TO_CONSTRUCTION_PREPARATION"
        )
        self.project.refresh_from_db()
        self.assertEqual(self.project.constructionHandoverStatus, "READY")

        active = ConstructionHandover.objects.create(project=self.project)
        self.project.refresh_from_db()
        self.assertEqual(self.project.constructionHandoverStatus, "STARTED")

        active.delete()
        self.project.refresh_from_db()
        self.assertEqual(self.project.constructionHandoverStatus, "READY")

        completed.delete()
        self.project.refresh_from_db()
        self.assertEqual(self.project.constructionHandoverStatus, "NOT_STARTED")

    def test_project_summary_follows_current_status(self):
        handover = ConstructionHandover.objects.create(project=self.project)
        for status, expected in (
            ("DRAFT", "STARTED"),
            ("SUBMITTED_TO_PROGRAMMER", "STARTED"),
            ("SUBMITTED_TO_CONSTRUCTION", "READY"),
            ("PROJECT_MANAGER_NAMED", "READY"),
            ("MOVED_TO_CONSTRUCTION_PREPARATION", "READY"),
            ("DRAFT", "STARTED"),
        ):
            with self.subTest(status=status):
                handover.status = status
                handover.save(update_fields=["status"])
                self.project.refresh_from_db()
                self.assertEqual(self.project.constructionHandoverStatus, expected)

    def test_summary_survives_stale_project_save_and_rolls_back(self):
        stale_project = Project.objects.get(pk=self.project.pk)
        handover = ConstructionHandover.objects.create(project=self.project)
        stale_project.name = "Updated project"
        stale_project.save()
        self.project.refresh_from_db()
        self.assertEqual(self.project.constructionHandoverStatus, "STARTED")
        with self.assertRaises(RuntimeError):
            with transaction.atomic():
                handover.status = "SUBMITTED_TO_CONSTRUCTION"
                handover.save()
                raise RuntimeError("rollback")
        self.project.refresh_from_db()
        handover.refresh_from_db()
        self.assertEqual(self.project.constructionHandoverStatus, "STARTED")
        self.assertEqual(handover.status, "DRAFT")

    def test_project_serializers_expose_read_only_summary(self):
        ConstructionHandover.objects.create(project=self.project)
        self.project.refresh_from_db()
        data = ProjectGetSerializer(self.project).data
        self.assertEqual(data["constructionHandoverStatus"], "STARTED")
        self.assertEqual(data["constructionHandoverStatusLabel"], "aloitettu")
        serializer = ProjectCreateSerializer(
            self.project,
            data={"constructionHandoverStatus": "READY", "constructionHandoverStatusLabel": "valmis"},
            partial=True,
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertNotIn("constructionHandoverStatus", serializer.validated_data)
        self.assertNotIn("constructionHandoverStatusLabel", serializer.validated_data)

    def test_reassignment_and_queryset_deletion_recalculate_both_projects(self):
        other = Project.objects.create(name="Other", description="Other project")
        handover = ConstructionHandover.objects.create(project=self.project)
        handover.project = other
        handover.save(update_fields=["project"])
        self.project.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(self.project.constructionHandoverStatus, "NOT_STARTED")
        self.assertEqual(other.constructionHandoverStatus, "STARTED")
        ConstructionHandover.objects.filter(pk=handover.pk).delete()
        other.refresh_from_db()
        self.assertEqual(other.constructionHandoverStatus, "NOT_STARTED")

    def test_deleting_stale_instance_uses_current_project(self):
        other = Project.objects.create(name="Other", description="Other project")
        handover = ConstructionHandover.objects.create(project=self.project)
        stale = ConstructionHandover.objects.get(pk=handover.pk)
        handover.project = other
        handover.save(update_fields=["project"])
        stale.delete()
        other.refresh_from_db()
        self.assertEqual(other.constructionHandoverStatus, "NOT_STARTED")

    def test_newest_active_handover_takes_precedence(self):
        ConstructionHandover.objects.create(project=self.project, status="DRAFT")
        latest = ConstructionHandover.objects.create(
            project=self.project, status="SUBMITTED_TO_CONSTRUCTION"
        )
        self.project.refresh_from_db()
        self.assertEqual(self.project.constructionHandoverStatus, "READY")
        migration = import_module(
            "infraohjelmointi_api.migrations.0131_project_constructionhandoverstatus"
        )
        with connection.schema_editor() as editor:
            migration.backfill_handover_status(apps, editor)
        self.project.refresh_from_db()
        self.assertEqual(self.project.constructionHandoverStatus, "READY")
        latest.delete()
        self.project.refresh_from_db()
        self.assertEqual(self.project.constructionHandoverStatus, "STARTED")

    def test_backfill_uses_same_active_handover_precedence(self):
        other = Project.objects.create(name="Other", description="Other project")
        ConstructionHandover.objects.create(
            project=self.project, status="MOVED_TO_CONSTRUCTION_PREPARATION"
        )
        ConstructionHandover.objects.create(project=self.project, status="DRAFT")
        ConstructionHandover.objects.create(project=other, status="PROJECT_MANAGER_NAMED")
        empty = Project.objects.create(name="Empty", description="Empty project")
        Project.objects.filter(pk__in=[self.project.pk, other.pk, empty.pk]).update(
            constructionHandoverStatus="NOT_STARTED"
        )
        migration = import_module(
            "infraohjelmointi_api.migrations.0131_project_constructionhandoverstatus"
        )
        with connection.schema_editor() as editor:
            migration.backfill_handover_status(apps, editor)
        self.project.refresh_from_db()
        other.refresh_from_db()
        empty.refresh_from_db()
        self.assertEqual(self.project.constructionHandoverStatus, "STARTED")
        self.assertEqual(other.constructionHandoverStatus, "READY")
        self.assertEqual(empty.constructionHandoverStatus, "NOT_STARTED")

    def test_handover_has_draft_status_and_history_row_after_update(self):
        handover = ConstructionHandover.objects.create(project=self.project)

        self.assertEqual(handover.status, "DRAFT")

        handover.name = "Updated handover name"
        handover.save()

        self.assertEqual(handover.history.count(), 1)
        self.assertEqual(handover.history.latest().status, "DRAFT")
