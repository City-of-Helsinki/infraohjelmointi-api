import re

from rest_framework import serializers


ALLOWED_LINK_SCHEMES = {"http", "https", "pw"}


def validate_link_value(value):
    if re.search(r"[\x00-\x1f\x7f]", value):
        raise serializers.ValidationError("Link must not contain control characters.")
    match = re.match(r"^([a-zA-Z][a-zA-Z0-9+.-]*):", value)
    if match and match.group(1).lower() not in ALLOWED_LINK_SCHEMES:
        raise serializers.ValidationError("Unsupported link scheme.")
    return value