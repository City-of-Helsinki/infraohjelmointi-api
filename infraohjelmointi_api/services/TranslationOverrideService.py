import re

from django.db import transaction
from rest_framework.exceptions import ValidationError

from infraohjelmointi_api.models import (
    BudgetOverrunReason, ConstructionPhase, ConstructionProcurementMethod,
    PlanningPhase, ProjectCategory, ProjectPriority, ProjectQualityLevel,
    ProjectType, ResponsibleZone, StaraProcurementReason,
    TranslationLookupCode, TranslationOverride, TranslationOverrideAudit,
)


SUPPORTED_LANGUAGES = ("fi", "sv")

LIST_MODELS = {
    "categories": ProjectCategory,
    "types": ProjectType,
    "constructionProcurementMethods": ConstructionProcurementMethod,
    "staraProcurementReasons": StaraProcurementReason,
    "projectQualityLevels": ProjectQualityLevel,
    "planningPhases": PlanningPhase,
    "constructionPhases": ConstructionPhase,
    "responsibleZones": ResponsibleZone,
    "budgetOverrunReasons": BudgetOverrunReason,
    "priorities": ProjectPriority,
}


def validate_new_code(list_type, code):
    model = LIST_MODELS[list_type]
    if not isinstance(code, str) or not code.strip() or code != code.strip():
        raise ValidationError({"code": "Code must be non-blank without surrounding whitespace."})
    if len(code) > model._meta.get_field("value").max_length:
        raise ValidationError({"code": "Code exceeds this list's maximum length."})
    if list_type == "categories" and "K5" in code and not re.fullmatch(r"K5\.\d+", code, re.ASCII):
        raise ValidationError({"code": "K5 codes must use the K5.<number> format."})
    query = model.objects.filter(value=code)
    if hasattr(model, "deleted"):
        query = query.exclude(deleted=True)
    if query.exists():
        raise ValidationError({"code": "An active item already uses this code."})


def target_key(target):
    if target["targetType"] == "tooltip":
        return "selectTooltips/" + target["name"]
    section = "listLabels" if target["targetType"] == "label" else "listDescriptions"
    return f'{section}/{target["listType"]}/{target["itemId"]}'


def save_override(language, target, content, actor, reset=False):
    key = target_key(target)
    with transaction.atomic():
        record, _ = TranslationOverride.objects.get_or_create(
            language=language, target=key, defaults={"content": None}
        )
        record = TranslationOverride.objects.select_for_update().get(pk=record.pk)
        previous = record.content
        record.content = None if reset else content
        record.updated_by = actor
        record.save()
        TranslationOverrideAudit.objects.create(
            language=language, target=key, action="reset" if reset else "save",
            previous_value=previous, new_value=record.content, actor=actor,
        )
    return record


def cleanup_lookup_overrides(sender, instance, using, **kwargs):
    list_type = next((name for name, model in LIST_MODELS.items() if model is sender), None)
    if not list_type:
        return
    sender.objects.using(using).select_for_update().filter(pk=instance.pk).exists()
    keys = [
        f"listLabels/{list_type}/{instance.pk}",
        f"listDescriptions/{list_type}/{instance.pk}",
    ]
    records = TranslationOverride.objects.using(using).select_for_update().filter(target__in=keys)
    for record in records:
        if record.content is not None:
            TranslationOverrideAudit.objects.using(using).create(
                language=record.language, target=record.target, action="delete",
                previous_value=record.content, new_value=None,
                actor=getattr(instance, "_translation_delete_actor", None),
            )
    records.delete()
    TranslationLookupCode.objects.using(using).filter(
        list_type=list_type, item_id=instance.pk
    ).delete()
