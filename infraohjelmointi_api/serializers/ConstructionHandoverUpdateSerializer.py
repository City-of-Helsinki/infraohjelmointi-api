from rest_framework import serializers
from infraohjelmointi_api.models import ConstructionHandover
from infraohjelmointi_api.validators.LinkValidator import validate_link_value


class ConstructionHandoverUpdateSerializer(serializers.ModelSerializer):
    constructionStart = serializers.DateField(
        format="%d.%m.%Y",
        input_formats=["%d.%m.%Y", "iso-8601"],
        required=False,
        allow_null=True,
    )
    constructionEnd = serializers.DateField(
        format="%d.%m.%Y",
        input_formats=["%d.%m.%Y", "iso-8601"],
        required=False,
        allow_null=True,
    )

    class Meta:
        fields = "__all__"
        extra_kwargs = {
            field: {"validators": [validate_link_value]}
            for field in ("linkDesignDrawings", "linkCostAllocation", "linkContractBoundaries")
        }
        read_only_fields = ["createdDate", "updatedDate", "createdBy", "updatedBy", "status"]
        model = ConstructionHandover