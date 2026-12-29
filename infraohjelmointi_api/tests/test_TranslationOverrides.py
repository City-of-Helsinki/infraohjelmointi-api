import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase
from helusers.models import ADGroup
from rest_framework.test import APIClient

from infraohjelmointi_api.models import (
    ProjectCategory, ProjectPriority, TranslationLookupCode,
    TranslationOverride, TranslationOverrideAudit,
)


class TranslationOverrideTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.admin = user_model.objects.create_user(username="override-admin")
        self.viewer = user_model.objects.create_user(username="override-viewer")
        self.other = user_model.objects.create_user(username="override-other")
        admin_group = ADGroup.objects.create(name="sg_kymp_sso_io_admin")
        viewer_group = ADGroup.objects.create(name="sl_dyn_kymp_sso_io_katselijat")
        self.admin.ad_groups.add(admin_group)
        self.viewer.ad_groups.add(viewer_group)
        self.client = APIClient()
        self.category = ProjectCategory.objects.create(value="C1")
        self.priority = ProjectPriority.objects.create(value="high")
        self.target = {
            "targetType": "label", "listType": "categories", "itemId": str(self.category.pk)
        }

    def write(self, target=None, **values):
        return self.client.post(
            "/translation-overrides/",
            {"language": "fi", "target": target or self.target, **values},
            format="json",
        )

    def test_role_permissions_and_direct_write(self):
        self.assertIn(self.client.get("/translation-overrides/?language=fi").status_code, (401, 403))
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get("/translation-overrides/?language=fi").status_code, 403)
        self.client.force_authenticate(self.viewer)
        self.assertEqual(self.client.get("/translation-overrides/?language=fi").status_code, 200)
        self.assertEqual(self.write(content="Label").status_code, 403)
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.write(content="Label").status_code, 200)

    def test_upsert_reset_and_audit(self):
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.write(content="First").status_code, 200)
        self.assertEqual(self.write(content="Second").status_code, 200)
        result = self.client.get("/translation-overrides/?language=fi").json()
        self.assertEqual(result["listLabels"]["categories"][str(self.category.pk)], "Second")
        self.assertEqual(self.write(reset=True).status_code, 200)
        self.assertEqual(self.client.get("/translation-overrides/?language=fi").json(), {})
        events = list(TranslationOverrideAudit.objects.order_by("created_at"))
        self.assertEqual([(e.action, e.previous_value, e.new_value) for e in events], [
            ("save", None, "First"), ("save", "First", "Second"), ("reset", "Second", None),
        ])
        self.assertTrue(all(e.actor == self.admin for e in events))
        with self.assertRaises(IntegrityError), transaction.atomic():
            TranslationOverride.objects.create(language="fi", target=events[0].target)

    def test_batch_saves_label_and_description_atomically(self):
        self.client.force_authenticate(self.admin)
        description_target = {
            "targetType": "description",
            "listType": "categories",
            "itemId": str(self.category.pk),
        }
        response = self.client.post(
            "/translation-overrides/",
            {"overrides": [
                {"language": "fi", "target": self.target, "content": "Label"},
                {"language": "fi", "target": description_target, "content": "Description"},
            ]},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()), 2)
        result = self.client.get("/translation-overrides/?language=fi").json()
        self.assertEqual(result["listLabels"]["categories"][str(self.category.pk)], "Label")
        self.assertEqual(result["listDescriptions"]["categories"][str(self.category.pk)], "Description")

    def test_invalid_targets_languages_and_content(self):
        self.client.force_authenticate(self.admin)
        cases = [
            {"language": "en", "target": self.target, "content": "x"},
            {"language": "se", "target": self.target, "content": "x"},
            {"language": "fi", "target": {**self.target, "listType": "persons"}, "content": "x"},
            {"language": "fi", "target": {**self.target, "listType": "priorities"}, "content": "x"},
            {"language": "fi", "target": {**self.target, "itemId": str(uuid.uuid4())}, "content": "x"},
            {"language": "fi", "target": {**self.target, "targetType": "description", "listType": "types"}, "content": "x"},
            {"language": "fi", "target": self.target, "content": ""},
            {"language": "fi", "target": self.target, "reset": True, "content": ""},
            {"language": "fi", "target": {**self.target, "extra": "x"}, "content": "x"},
        ]
        for case in cases:
            with self.subTest(case=case):
                self.assertEqual(self.client.post("/translation-overrides/", case, format="json").status_code, 400)
        self.assertEqual(self.client.get("/translation-overrides/?language=en").status_code, 400)

    def test_languages_are_independent(self):
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.write(content="Finnish").status_code, 200)
        response = self.client.post(
            "/translation-overrides/",
            {"language": "sv", "target": self.target, "content": "Svenska"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        fi = self.client.get("/translation-overrides/?language=fi").json()
        sv = self.client.get("/translation-overrides/?language=sv").json()
        self.assertEqual(fi["listLabels"]["categories"][str(self.category.pk)], "Finnish")
        self.assertEqual(sv["listLabels"]["categories"][str(self.category.pk)], "Svenska")
        response = self.client.post(
            "/translation-overrides/",
            {"language": "sv", "target": self.target, "reset": True},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get("/translation-overrides/?language=sv").json(), {})
        fi = self.client.get("/translation-overrides/?language=fi").json()
        self.assertEqual(fi["listLabels"]["categories"][str(self.category.pk)], "Finnish")

    def test_tooltip_structure_and_priority_description(self):
        self.client.force_authenticate(self.admin)
        target = {"targetType": "tooltip", "name": "priority"}
        tooltip = [{"type": "paragraph", "children": [
            {"type": "text", "text": "Text "}, {"type": "bold", "text": "bold"}
        ]}]
        self.assertEqual(self.write(target, content=tooltip).status_code, 200)
        for invalid in ("<p>Text</p>", [{"type": "paragraph", "children": [
            {"type": "text", "text": "<script>alert(1)</script>"}
        ]}], [{"type": "paragraph", "children": [{"type": "link", "text": "x"}]}]):
            self.assertEqual(self.write(target, content=invalid).status_code, 400)
        description = {"targetType": "description", "listType": "priorities", "itemId": str(self.priority.pk)}
        self.assertEqual(self.write(description, content="Description").status_code, 200)
        result = self.client.get("/translation-overrides/?language=fi").json()
        self.assertEqual(result["selectTooltips"]["priority"], tooltip)
        self.assertEqual(result["listDescriptions"]["priorities"][str(self.priority.pk)], "Description")

    def test_hidden_copy_never_receives_override_and_delete_cleans_up(self):
        self.client.force_authenticate(self.admin)
        hidden = ProjectCategory.objects.create(value="C1", deleted=True)
        self.assertEqual(self.write(content="Active").status_code, 200)
        self.assertEqual(self.write({**self.target, "itemId": str(hidden.pk)}, content="Hidden").status_code, 400)
        result = self.client.get("/translation-overrides/?language=fi").json()
        self.assertNotIn(str(hidden.pk), result["listLabels"]["categories"])
        self.category.delete()
        self.assertEqual(self.client.get("/translation-overrides/?language=fi").json(), {})
        event = TranslationOverrideAudit.objects.order_by("created_at").last()
        self.assertEqual((event.action, event.previous_value, event.new_value), ("delete", "Active", None))

    def test_soft_hidden_item_is_excluded_from_resource(self):
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.write(content="Active").status_code, 200)
        self.category.deleted = True
        self.category.save()
        self.assertEqual(self.client.get("/translation-overrides/?language=fi").json(), {})

    def test_api_deletion_records_actor(self):
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.write(content="Active").status_code, 200)
        response = self.client.delete(f"/project-categories/{self.category.pk}/")
        self.assertEqual(response.status_code, 204)
        event = TranslationOverrideAudit.objects.order_by("created_at").last()
        self.assertEqual((event.action, event.actor), ("delete", self.admin))

    def test_create_item_atomically_and_make_code_immutable(self):
        self.client.force_authenticate(self.admin)
        payload = {"language": "fi", "listType": "categories", "code": "K5.9", "label": "New label"}
        response = self.client.post("/translation-overrides/items/", payload, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        item = ProjectCategory.objects.get(pk=response.data["id"])
        self.assertEqual(item.value, "K5.9")
        self.assertTrue(TranslationLookupCode.objects.filter(item_id=item.pk).exists())
        self.assertEqual(self.client.post("/translation-overrides/items/", payload, format="json").status_code, 400)
        self.assertEqual(self.client.post("/translation-overrides/items/", {**payload, "code": "K5"}, format="json").status_code, 400)
        # A coordinator can normally edit lookup values; locked codes must still be rejected.
        coordinator = ADGroup.objects.create(name="sg_kymp_sso_io_koordinaattorit")
        self.admin.ad_groups.add(coordinator)
        response = self.client.patch(f"/project-categories/{item.pk}/", {"value": "K5.8"}, format="json")
        self.assertEqual(response.status_code, 400)
        item.refresh_from_db()
        self.assertEqual(item.value, "K5.9")

    def test_legacy_create_also_locks_new_codes(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post("/project-categories/", {"value": "C99"}, format="json")
        self.assertEqual(response.status_code, 201)
        item_id = response.data["id"]
        response = self.client.patch(f"/project-categories/{item_id}/", {"value": "C98"}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_item_and_label_rollback_if_audit_fails(self):
        self.client.force_authenticate(self.admin)
        payload = {"language": "fi", "listType": "categories", "code": "C99", "label": "New"}
        with patch(
            "infraohjelmointi_api.services.TranslationOverrideService.TranslationOverrideAudit.objects.create",
            side_effect=RuntimeError("audit failure"),
        ):
            with self.assertRaises(RuntimeError):
                self.client.post("/translation-overrides/items/", payload, format="json")
        self.assertFalse(ProjectCategory.objects.filter(value="C99").exists())
        self.assertFalse(TranslationLookupCode.objects.filter(code="C99").exists())
        self.assertFalse(TranslationOverride.objects.exists())

    def test_priority_codes_are_fixed(self):
        self.client.force_authenticate(self.admin)
        coordinator = ADGroup.objects.create(name="sg_kymp_sso_io_koordinaattorit")
        self.admin.ad_groups.add(coordinator)
        self.assertIn(self.client.post("/project-priority/", {"value": "new"}, format="json").status_code, (403, 405))
        self.assertIn(self.client.delete(f"/project-priority/{self.priority.pk}/").status_code, (403, 405))
        self.assertEqual(self.client.patch(f"/project-priority/{self.priority.pk}/", {"value": "other"}, format="json").status_code, 400)
