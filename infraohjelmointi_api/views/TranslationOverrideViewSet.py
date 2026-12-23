from django.db import IntegrityError, transaction
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from infraohjelmointi_api.models import TranslationLookupCode, TranslationOverride
from infraohjelmointi_api.permissions import IsPersonalDataRetentionAdmin, user_in_transport_landscape_planning_group
from infraohjelmointi_api.serializers.TranslationOverrideSerializer import (
    TranslationLookupCreateSerializer, TranslationOverrideBatchSerializer,
    TranslationOverrideSerializer,
)
from infraohjelmointi_api.services.TranslationOverrideService import (
    LIST_MODELS, SUPPORTED_LANGUAGES, save_override, validate_new_code,
)
from infraohjelmointi_api.views.BaseViewSet import BaseViewSet


class TranslationOverrideViewSet(viewsets.ViewSet):
    authentication_classes = BaseViewSet.authentication_classes

    def get_permissions(self):
        if self.action == "list":
            return [IsAuthenticated()]
        return [IsPersonalDataRetentionAdmin()]

    def list(self, request):
        # Use the same app-role checks as the other lookup APIs, plus the
        # programme-only role whose general lookup access is intentionally restricted.
        if not (BaseViewSet.permission_classes[0]().has_permission(request, self)
                or user_in_transport_landscape_planning_group(request)):
            self.permission_denied(request)
        language = request.query_params.get("language")
        if language not in SUPPORTED_LANGUAGES:
            raise ValidationError({"language": f"Supported languages: {', '.join(SUPPORTED_LANGUAGES)}."})
        records = list(TranslationOverride.objects.filter(language=language, content__isnull=False))
        ids_by_list = {}
        for record in records:
            parts = record.target.split("/")
            if len(parts) == 3:
                ids_by_list.setdefault(parts[1], set()).add(parts[2])
        active_ids = {}
        for list_type, ids in ids_by_list.items():
            model = LIST_MODELS[list_type]
            query = model.objects.filter(pk__in=ids)
            if hasattr(model, "deleted"):
                query = query.exclude(deleted=True)
            if list_type == "priorities":
                query = query.filter(value__in=("high", "medium", "low"))
            active_ids[list_type] = {str(pk) for pk in query.values_list("pk", flat=True)}
        result = {}
        for record in records:
            parts = record.target.split("/")
            if len(parts) == 3 and parts[2] not in active_ids[parts[1]]:
                continue
            node = result
            for part in parts[:-1]:
                node = node.setdefault(part, {})
            node[parts[-1]] = record.content
        response = Response(result)
        response["Cache-Control"] = "no-store"
        return response

    def create(self, request):
        if "overrides" in request.data:
            batch_serializer = TranslationOverrideBatchSerializer(data=request.data)
            batch_serializer.is_valid(raise_exception=True)
            records = []
            with transaction.atomic():
                for override in batch_serializer.validated_data["overrides"]:
                    target = override["target"]
                    if target["kind"] != "tooltip":
                        model = LIST_MODELS[target["listType"]]
                        query = model.objects.select_for_update().filter(pk=target["itemId"])
                        if hasattr(model, "deleted"):
                            query = query.exclude(deleted=True)
                        if target["listType"] == "priorities":
                            query = query.filter(value__in=("high", "medium", "low"))
                        if not query.exists():
                            raise ValidationError({"target": "Active item not found in this list."})
                    records.append(save_override(
                        override["language"],
                        target,
                        override.get("content"),
                        request.user,
                        override["reset"],
                    ))
            return Response([{
                "language": record.language,
                "target": batch_serializer.data["overrides"][index]["target"],
                "content": record.content,
                "updatedAt": record.updated_at,
            } for index, record in enumerate(records)])

        serializer = TranslationOverrideSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        target = data["target"]
        with transaction.atomic():
            if target["kind"] != "tooltip":
                model = LIST_MODELS[target["listType"]]
                query = model.objects.select_for_update().filter(pk=target["itemId"])
                if hasattr(model, "deleted"):
                    query = query.exclude(deleted=True)
                if target["listType"] == "priorities":
                    query = query.filter(value__in=("high", "medium", "low"))
                if not query.exists():
                    raise ValidationError({"target": "Active item not found in this list."})
            record = save_override(
                data["language"], target, data.get("content"), request.user, data["reset"]
            )
        return Response({
            "language": record.language,
            "target": serializer.data["target"],
            "content": record.content,
            "updatedAt": record.updated_at,
        })

    @action(detail=False, methods=["post"], url_path="items")
    def items(self, request):
        serializer = TranslationLookupCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        list_type, code = data["listType"], data["code"]
        model = LIST_MODELS[list_type]
        try:
            with transaction.atomic():
                validate_new_code(list_type, code)
                item = model.objects.create(value=code)
                TranslationLookupCode.objects.create(list_type=list_type, item_id=item.pk, code=code)
                target = {"kind": "label", "listType": list_type, "itemId": item.pk}
                record = save_override(data["language"], target, data["label"], request.user)
        except IntegrityError:
            if TranslationLookupCode.objects.filter(list_type=list_type, code=code).exists():
                raise ValidationError({"code": "An item already uses this code."})
            raise
        from infraohjelmointi_api.services.CacheService import CacheService
        from infraohjelmointi_api.views.CachedLookupViewSet import lookups_affected_by
        for name in lookups_affected_by().get(model, {model.__name__}):
            transaction.on_commit(lambda name=name: CacheService.invalidate_lookup(name))
        return Response({
            "id": str(item.pk), "value": item.value, "label": record.content,
            "language": data["language"], "listType": list_type,
        }, status=status.HTTP_201_CREATED)
