import functools

from rest_framework.response import Response
from rest_framework.decorators import action
from rest_framework import status
from django.db import IntegrityError, transaction
from django.core.exceptions import FieldDoesNotExist

from infraohjelmointi_api.services.CacheService import CacheService
from infraohjelmointi_api.models.Project import Project
from infraohjelmointi_api.models.ProjectPhase import ProjectPhase
from .BaseViewSet import BaseViewSet


def cached_lookup_viewsets():
    """Every CachedLookupViewSet subclass, at any inheritance depth."""
    from infraohjelmointi_api import views  # noqa: F401  (registers them all)

    def walk(cls):
        for sub in cls.__subclasses__():
            yield sub
            yield from walk(sub)

    return list(walk(CachedLookupViewSet))


@functools.cache
def lookups_affected_by() -> dict:
    """{model: names of the cached lookup lists its rows appear in}.

    A lookup model affects its own list and every list whose viewset names it
    in ``cache_depends_on``.
    """
    affected = {}
    for viewset_cls in cached_lookup_viewsets():
        model = getattr(getattr(viewset_cls, "serializer_class", None), "Meta", None)
        model = getattr(model, "model", None)
        if model is None:
            continue
        for source in (model, *viewset_cls.cache_depends_on):
            affected.setdefault(source, set()).add(model.__name__)
    return affected


class CachedLookupViewSet(BaseViewSet):
    """ViewSet that caches list() responses for lookup tables.

    Supports three model shapes via the `preserved_fields` class attribute.
    When project_field is set and a referenced item is updated or deleted,
    a hidden copy of the old item is created for completed/warranty projects.

    Model shapes:
        ['value']                                  — simple lookup (default)
        ['firstName', 'lastName']                  — project programmer model
        ['firstName', 'lastName', 'email', 'phone', 'title']  — person model

    project_field can be either a single string (one Project FK referencing
    this lookup) or an iterable of strings (multiple FKs, e.g. Person is
    referenced by both `personPlanning` and `personConstruction`).

    cache_depends_on lists other models whose saves and deletes must also drop
    this cached list, because the serialized rows embed data from them.
    """

    preserved_fields = ['value']
    PRESERVED_PHASES = ('completed', 'warrantyPeriod')
    project_field = None
    cache_depends_on = ()

    def get_cache_key_name(self) -> str:
        return self.get_serializer_class().Meta.model.__name__

    def invalidate_cached_lists(self):
        """Drop this list and every cached list that embeds its rows."""
        model = self.get_serializer_class().Meta.model
        for name in lookups_affected_by().get(model, {model.__name__}):
            CacheService.invalidate_lookup(name)

    def get_queryset(self):
        queryset = super().get_queryset()
        model = self.get_serializer_class().Meta.model
        if hasattr(model, "deleted"):
            queryset = queryset.exclude(deleted=True)
        return queryset

    def _project_field_names(self) -> list:
        """Normalize project_field (str | iterable | None) to a list of field names."""
        if not self.project_field:
            return []
        if isinstance(self.project_field, str):
            return [self.project_field]
        return list(self.project_field)

    def _snapshot_fields(self, instance) -> dict:
        return {field: getattr(instance, field) for field in self.preserved_fields}

    def _has_changed(self, old_snapshot: dict, instance) -> bool:
        return any(old_snapshot[field] != getattr(instance, field) for field in self.preserved_fields)

    def list(self, request, *args, **kwargs):
        cache_key = self.get_cache_key_name()

        cached_data = CacheService.get_lookup(cache_key)
        if cached_data is not None:
            return Response(cached_data)

        response = super().list(request, *args, **kwargs)

        if response.status_code == 200:
            CacheService.set_lookup(cache_key, response.data)

        return response

    def create(self, request, *args, **kwargs):
        from rest_framework.exceptions import ValidationError
        from infraohjelmointi_api.models import TranslationLookupCode
        from infraohjelmointi_api.services.TranslationOverrideService import LIST_MODELS

        model = self.get_serializer_class().Meta.model
        list_type = next((name for name, cls in LIST_MODELS.items() if cls is model), None)
        try:
            with transaction.atomic():
                response = super().create(request, *args, **kwargs)
        except IntegrityError:
            if list_type and TranslationLookupCode.objects.filter(
                list_type=list_type, code=request.data.get("value")
            ).exists():
                raise ValidationError({"value": "An item already uses this code."})
            raise
        if response.status_code == 201:
            self.invalidate_cached_lists()
        return response

    def perform_create(self, serializer):
        from infraohjelmointi_api.models import TranslationLookupCode
        from infraohjelmointi_api.services.TranslationOverrideService import LIST_MODELS, validate_new_code

        model = self.get_serializer_class().Meta.model
        list_type = next((name for name, cls in LIST_MODELS.items() if cls is model), None)
        if list_type:
            validate_new_code(list_type, serializer.validated_data["value"])
        instance = serializer.save()
        if list_type:
            TranslationLookupCode.objects.create(
                list_type=list_type, item_id=instance.pk, code=instance.value
            )

    def _preserve_for_completed_projects(self, instance):
        """Return (old_snapshot, ids_by_field) if project_field is set, else (None, {}).

        ids_by_field maps each FK field name to the list of completed/warranty
        project IDs that reference this instance via that field.
        """
        fields = self._project_field_names()
        if not fields:
            return None, {}
        old_snapshot = self._snapshot_fields(instance)
        ids_by_field = {
            field: list(Project.objects.filter(
                **{field: instance},
                phase__value__in=self.PRESERVED_PHASES,
            ).values_list('id', flat=True))
            for field in fields
        }
        return old_snapshot, ids_by_field

    def _apply_preservation(self, instance, old_snapshot, ids_by_field):
        """Create a hidden copy with old field values and repoint completed projects to it.

        Assumes ``preserved_fields`` are not part of any unique constraint on
        the model — otherwise the hidden copy will fail to insert. Holds for
        Person and the simple ``['value']`` lookups; ``ProjectProgrammer`` has
        ``unique_together=[['firstName', 'lastName']]`` and would clash here
        on rename, but in practice rename of a ProjectProgrammer is gated by
        the unique check at validation time.
        """
        if not ids_by_field or not any(ids_by_field.values()):
            return
        instance.refresh_from_db()
        if not self._has_changed(old_snapshot, instance):
            return
        model = self.get_queryset().model
        new_item = model.objects.create(**old_snapshot, deleted=True)
        for field, project_ids in ids_by_field.items():
            if project_ids:
                Project.objects.filter(id__in=project_ids).update(**{field: new_item})

    def update(self, request, *args, **kwargs):
        self._validate_translation_code(request)
        old_snapshot, ids_by_field = self._preserve_for_completed_projects(
            self.get_object()
        )
        response = super().update(request, *args, **kwargs)
        if response.status_code == 200:
            self._apply_preservation(self.get_object(), old_snapshot, ids_by_field)
            self.invalidate_cached_lists()
        return response

    def partial_update(self, request, *args, **kwargs):
        self._validate_translation_code(request)
        old_snapshot, ids_by_field = self._preserve_for_completed_projects(
            self.get_object()
        )
        response = super().partial_update(request, *args, **kwargs)
        if response.status_code == 200:
            self._apply_preservation(self.get_object(), old_snapshot, ids_by_field)
            self.invalidate_cached_lists()
        return response

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        fields = self._project_field_names()

        with transaction.atomic():
            if fields:
                model = self.get_queryset().model
                snapshot = self._snapshot_fields(instance)
                ids_to_preserve_by_field = {
                    field: list(Project.objects.filter(
                        **{field: instance},
                        phase__value__in=self.PRESERVED_PHASES,
                    ).values_list('id', flat=True))
                    for field in fields
                }
                any_to_preserve = any(ids_to_preserve_by_field.values())

                preserved_copy = (
                    model.objects.create(**snapshot, deleted=True)
                    if any_to_preserve else None
                )
                for field, preserve_ids in ids_to_preserve_by_field.items():
                    if preserve_ids:
                        Project.objects.filter(id__in=preserve_ids).update(
                            **{field: preserved_copy}
                        )
                    Project.objects.filter(**{field: instance}).exclude(
                        id__in=preserve_ids
                    ).update(**{field: None})

            # NULL out any other nullable reverse FKs to this instance
            # (e.g. Task.person, ProjectLock.lockedBy). Without this, deferred
            # FK constraints would reject the delete at commit time.
            self._clear_other_reverse_fks(instance, skip_fields=set(fields))

            response = super().destroy(request, *args, **kwargs)

        if response.status_code == 204:
            self.invalidate_cached_lists()
        return response

    def _validate_translation_code(self, request):
        from rest_framework.exceptions import ValidationError
        from infraohjelmointi_api.models import TranslationLookupCode
        from infraohjelmointi_api.services.TranslationOverrideService import LIST_MODELS

        instance = self.get_object()
        list_type = next((name for name, model in LIST_MODELS.items() if isinstance(instance, model)), None)
        if list_type and "value" in request.data and not isinstance(request.data["value"], str):
            raise ValidationError({"value": "Code must be a string."})
        if list_type == "priorities" and "value" in request.data and request.data["value"] != instance.value:
            raise ValidationError({"value": "Priority codes are fixed."})
        if list_type and "value" in request.data and request.data["value"] != instance.value:
            if TranslationLookupCode.objects.filter(list_type=list_type, item_id=instance.pk).exists():
                raise ValidationError({"value": "This code is immutable; edit its label instead."})
            if TranslationLookupCode.objects.filter(list_type=list_type, code=request.data["value"]).exists():
                raise ValidationError({"value": "An item already uses this code."})

    def perform_destroy(self, instance):
        instance._translation_delete_actor = self.request.user
        super().perform_destroy(instance)

    def _clear_other_reverse_fks(self, instance, skip_fields):
        """NULL out reverse FK references not handled by the project_field
        preservation logic.

        Walks reverse one-to-many and one-to-one relations to this lookup
        model. For each nullable FK on a related model that points to
        ``instance``, runs an UPDATE that sets the FK to NULL. This prevents
        deferred FK constraint violations at commit time when the instance
        is deleted (Django's default FK constraints in PostgreSQL are
        DEFERRABLE INITIALLY DEFERRED, so a stray reference is only caught
        at COMMIT, manifesting as a 500 from `_commit`).

        Skipped:
        - many-to-many relations (Django auto-cleans the through-table).
        - Project FKs in ``skip_fields`` (handled above with hidden-copy
          preservation for completed/warranty projects).
        - non-nullable FKs (no safe generic policy; the underlying delete
          will surface a clear FK violation if such a reference exists).

        Note: this runs for every CachedLookupViewSet subclass, not only
        Person. For other lookups (ProjectPhase, etc.) this means stray
        references on nullable FKs that previously surfaced as deferred FK
        violations at COMMIT (HTTP 500) are now silently NULLed instead.
        """
        model = type(instance)
        for relation in model._meta.get_fields():
            if not (relation.one_to_many or relation.one_to_one):
                continue
            fk_field = relation.field
            if not fk_field.null:
                continue
            related_model = relation.related_model
            if related_model is Project and fk_field.name in skip_fields:
                continue
            related_model._default_manager.filter(
                **{fk_field.name: instance}
            ).update(**{fk_field.name: None})

    @action(detail=False, methods=["put"], url_path="reorder")
    def reorder(self, request):
        model = self.get_queryset().model

        try:
            model._meta.get_field("order")
        except FieldDoesNotExist:
            return Response(
                {"detail": "This model does not support ordering."},
                status=status.HTTP_400_BAD_REQUEST
            )

        data = request.data

        if not isinstance(data, list):
            return Response(
                {"detail": "Expected a list of objects."},
                status=status.HTTP_400_BAD_REQUEST
            )

        with transaction.atomic():
            for item in data:
                if "id" not in item or "order" not in item:
                    return Response(
                        {"detail": "Each item must contain 'id' and 'order'."},
                        status=status.HTTP_400_BAD_REQUEST
                    )
                self.get_queryset().filter(id=item["id"]).update(order=item["order"])

        self.invalidate_cached_lists()
        return Response({"status": "order updated"}, status=status.HTTP_200_OK)
