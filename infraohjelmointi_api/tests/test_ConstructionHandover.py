from django.test import SimpleTestCase, TestCase

from infraohjelmointi_api.models import ConstructionHandover, Project
from infraohjelmointi_api.serializers.ConstructionHandoverCreateSerializer import ConstructionHandoverCreateSerializer
from infraohjelmointi_api.serializers.ConstructionHandoverUpdateSerializer import ConstructionHandoverUpdateSerializer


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

    def test_handover_has_draft_status_and_history_row_after_update(self):
        handover = ConstructionHandover.objects.create(project=self.project)

        self.assertEqual(handover.status, "DRAFT")

        handover.name = "Updated handover name"
        handover.save()

        self.assertEqual(handover.history.count(), 1)
        self.assertEqual(handover.history.latest().status, "DRAFT")
