from rest_framework import serializers

from infraohjelmointi_api.services.TranslationOverrideService import LIST_MODELS, SUPPORTED_LANGUAGES


class StrictSerializer(serializers.Serializer):
    def to_internal_value(self, data):
        if isinstance(data, dict):
            unknown = set(data) - set(self.fields)
            if unknown:
                raise serializers.ValidationError(dict.fromkeys(sorted(unknown), "Unknown field."))
        return super().to_internal_value(data)


class TargetSerializer(StrictSerializer):
    targetType = serializers.ChoiceField(choices=["label", "description", "tooltip"])
    listType = serializers.CharField(required=False)
    itemId = serializers.UUIDField(required=False)
    name = serializers.ChoiceField(choices=["category", "priority"], required=False)

    def validate(self, attrs):
        target_type = attrs["targetType"]
        if target_type == "tooltip":
            if set(attrs) != {"targetType", "name"}:
                raise serializers.ValidationError("Tooltips require only targetType and name.")
        else:
            if set(attrs) != {"targetType", "listType", "itemId"}:
                raise serializers.ValidationError("Items require targetType, listType and itemId.")
            if attrs["listType"] not in LIST_MODELS:
                raise serializers.ValidationError({"listType": "Unsupported list type."})
            if target_type == "description" and attrs["listType"] not in ("categories", "priorities"):
                raise serializers.ValidationError({"listType": "Descriptions are not supported."})
        return attrs


def _validate_tooltip_segment(segment):
    if (
        not isinstance(segment, dict)
        or set(segment) != {"type", "text"}
        or segment["type"] not in ("text", "bold")
        or not isinstance(segment["text"], str)
        or "<" in segment["text"]
        or ">" in segment["text"]
    ):
        raise serializers.ValidationError("Invalid text segment; HTML is not permitted.")
    return segment["text"]


def _validate_tooltip_paragraph(paragraph):
    if not isinstance(paragraph, dict) or set(paragraph) != {"type", "children"}:
        raise serializers.ValidationError("Invalid paragraph.")
    children = paragraph["children"]
    if paragraph["type"] != "paragraph" or not isinstance(children, list) or not children:
        raise serializers.ValidationError("Invalid paragraph.")
    if len(children) > 100:
        raise serializers.ValidationError("Too many text segments.")
    return [_validate_tooltip_segment(segment) for segment in children]


def validate_tooltip(value):
    if not isinstance(value, list) or not value or len(value) > 30:
        raise serializers.ValidationError("Expected 1–30 paragraphs.")
    texts = [text for paragraph in value for text in _validate_tooltip_paragraph(paragraph)]
    length = sum(len(text) for text in texts)
    has_text = any(text.strip() for text in texts)
    if not has_text:
        raise serializers.ValidationError("Tooltip must not be blank.")
    if length > 10000:
        raise serializers.ValidationError("Tooltip exceeds 10000 characters.")
    return value


class TranslationOverrideSerializer(StrictSerializer):
    language = serializers.ChoiceField(choices=SUPPORTED_LANGUAGES)
    target = TargetSerializer()
    content = serializers.JSONField(required=False)
    reset = serializers.BooleanField(required=False, default=False)

    def validate(self, attrs):
        if attrs["reset"]:
            if "content" in attrs:
                raise serializers.ValidationError({"content": "Omit content when resetting."})
        elif "content" not in attrs:
            raise serializers.ValidationError({"content": "Content is required unless resetting."})
        elif attrs["target"]["targetType"] == "tooltip":
            attrs["content"] = validate_tooltip(attrs["content"])
        else:
            content = attrs["content"]
            limit = 500 if attrs["target"]["targetType"] == "label" else 5000
            if not isinstance(content, str) or not content.strip() or len(content) > limit:
                raise serializers.ValidationError(
                    {"content": f"Expected non-blank text of at most {limit} characters."}
                )
        return attrs


class TranslationOverrideBatchSerializer(StrictSerializer):
    overrides = serializers.ListField(
        child=TranslationOverrideSerializer(),
        allow_empty=False,
        max_length=50,
    )


class TranslationLookupCreateSerializer(StrictSerializer):
    language = serializers.ChoiceField(choices=SUPPORTED_LANGUAGES)
    listType = serializers.ChoiceField(choices=[name for name in LIST_MODELS if name != "priorities"])
    code = serializers.CharField(max_length=200, trim_whitespace=True)
    label = serializers.CharField(max_length=500, trim_whitespace=False)

    def validate_label(self, value):
        if not value.strip():
            raise serializers.ValidationError("Label must not be blank.")
        return value
