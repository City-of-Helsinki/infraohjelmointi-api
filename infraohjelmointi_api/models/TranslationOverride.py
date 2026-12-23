import uuid

from django.db import models


class TranslationOverride(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    language = models.CharField(max_length=16)
    target = models.CharField(max_length=128)
    content = models.JSONField(null=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        "User", null=True, on_delete=models.SET_NULL, to_field="uuid", related_name="+"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["language", "target"], name="translation_override_target_unique"
            )
        ]


class TranslationOverrideAudit(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    language = models.CharField(max_length=16)
    target = models.CharField(max_length=128)
    action = models.CharField(max_length=16)
    previous_value = models.JSONField(null=True)
    new_value = models.JSONField(null=True)
    actor = models.ForeignKey(
        "User", null=True, on_delete=models.SET_NULL, to_field="uuid", related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]


class TranslationLookupCode(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    list_type = models.CharField(max_length=64)
    item_id = models.UUIDField()
    code = models.CharField(max_length=200)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["list_type", "item_id"], name="translation_lookup_item_unique"
            ),
            models.UniqueConstraint(
                fields=["list_type", "code"], name="translation_lookup_code_unique"
            ),
        ]
