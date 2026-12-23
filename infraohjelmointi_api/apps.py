from django.apps import AppConfig
from django.core.serializers import register_serializer


class InfraohjelmointiApiConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "infraohjelmointi_api"

    def ready(self):
        import infraohjelmointi_api.signals

        register_serializer("yml", "django.core.serializers.pyyaml")

        from django.db.models.signals import pre_delete
        from infraohjelmointi_api.services.TranslationOverrideService import (
            LIST_MODELS, cleanup_lookup_overrides,
        )

        for model in LIST_MODELS.values():
            pre_delete.connect(cleanup_lookup_overrides, sender=model, weak=False)

        from infraohjelmointi_api.utils import eventstream_setup

        eventstream_setup.install()
