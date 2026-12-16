from django.test import SimpleTestCase, TestCase

from infraohjelmointi_api.models import ConstructionHandover, Project
from infraohjelmointi_api.serializers.ConstructionHandoverCreateSerializer import ConstructionHandoverCreateSerializer
from infraohjelmointi_api.serializers.ConstructionHandoverUpdateSerializer import ConstructionHandoverUpdateSerializer
from infraohjelmointi_api.serializers.ProjectCreateSerializer import ProjectCreateSerializer
from infraohjelmointi_api.serializers.ProjectGetSerializer import ProjectGetSerializer
from infraohjelmointi_api.views.ProjectViewSet import PROJECT_LIST_PREFETCHES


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

    def summary(self, project=None):
        return ProjectGetSerializer(
            project or self.project,
            fields=("constructionHandoverStatus", "constructionHandoverStatusLabel"),
        ).data

    def test_project_summary_tracks_active_handover_and_deletion(self):
        self.assertEqual(self.summary()["constructionHandoverStatus"], "NOT_STARTED")
        completed = ConstructionHandover.objects.create(
            project=self.project, status="MOVED_TO_CONSTRUCTION_PREPARATION"
        )
        self.assertEqual(self.summary()["constructionHandoverStatus"], "READY")

        active = ConstructionHandover.objects.create(project=self.project)
        self.assertEqual(self.summary()["constructionHandoverStatus"], "STARTED")

        active.delete()
        self.assertEqual(self.summary()["constructionHandoverStatus"], "READY")

        completed.delete()
        self.assertEqual(self.summary()["constructionHandoverStatus"], "NOT_STARTED")

    def test_project_summary_follows_current_status(self):
        handover = ConstructionHandover.objects.create(project=self.project)
        for status, expected, label in (
            ("DRAFT", "STARTED", "aloitettu"),
            ("SUBMITTED_TO_PROGRAMMER", "STARTED", "aloitettu"),
            ("SUBMITTED_TO_CONSTRUCTION", "READY", "valmis"),
            ("PROJECT_MANAGER_NAMED", "READY", "valmis"),
            ("MOVED_TO_CONSTRUCTION_PREPARATION", "READY", "valmis"),
            ("DRAFT", "STARTED", "aloitettu"),
        ):
            with self.subTest(status=status):
                handover.status = status
                handover.save(update_fields=["status"])
                self.assertEqual(self.summary(), {
                    "constructionHandoverStatus": expected,
                    "constructionHandoverStatusLabel": label,
                })

    def test_project_serializers_expose_read_only_summary(self):
        ConstructionHandover.objects.create(project=self.project)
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
        self.assertEqual(self.summary()["constructionHandoverStatus"], "NOT_STARTED")
        self.assertEqual(self.summary(other)["constructionHandoverStatus"], "STARTED")
        ConstructionHandover.objects.filter(pk=handover.pk).delete()
        self.assertEqual(self.summary(other)["constructionHandoverStatus"], "NOT_STARTED")

    def test_newest_active_handover_takes_precedence(self):
        ConstructionHandover.objects.create(project=self.project, status="DRAFT")
        latest = ConstructionHandover.objects.create(
            project=self.project, status="SUBMITTED_TO_CONSTRUCTION"
        )
        self.assertEqual(self.summary()["constructionHandoverStatus"], "READY")
        latest.delete()
        self.assertEqual(self.summary()["constructionHandoverStatus"], "STARTED")

    def test_list_prefetch_avoids_queries_per_project(self):
        other = Project.objects.create(name="Other", description="Other project")
        ConstructionHandover.objects.create(project=self.project)
        ConstructionHandover.objects.create(project=other, status="PROJECT_MANAGER_NAMED")
        projects = Project.objects.filter(pk__in=[self.project.pk, other.pk]).prefetch_related(
            PROJECT_LIST_PREFETCHES[-1]
        )
        with self.assertNumQueries(2):
            result = ProjectGetSerializer(
                projects, many=True,
                fields=("constructionHandoverStatus", "constructionHandoverStatusLabel"),
            ).data
        self.assertEqual({item["constructionHandoverStatus"] for item in result}, {"STARTED", "READY"})

    def test_handover_has_draft_status_and_history_row_after_update(self):
        handover = ConstructionHandover.objects.create(project=self.project)

        self.assertEqual(handover.status, "DRAFT")

        handover.name = "Updated handover name"
        handover.save()

        self.assertEqual(handover.history.count(), 1)
        self.assertEqual(handover.history.latest().status, "DRAFT")
