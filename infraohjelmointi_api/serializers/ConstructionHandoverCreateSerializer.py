from rest_framework import serializers
from django.db import transaction
from infraohjelmointi_api.models import ConstructionHandover, ConstructionHandoverFinancing
from infraohjelmointi_api.models.ConstructionHandoverFinancing import FinancingParty
from infraohjelmointi_api.validators.LinkValidator import validate_link_value


class ConstructionHandoverCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = ConstructionHandover
        fields = "__all__"
        extra_kwargs = {
            field: {"validators": [validate_link_value]}
            for field in ("linkDesignDrawings", "linkCostAllocation", "linkContractBoundaries")
        }
        read_only_fields = [
            "createdDate",
            "updatedDate",
            "createdBy",
            "updatedBy",
            "name",
            "description",
            "constructionStart",
            "constructionEnd",
            "personPlanning",
            "personFinancing",
            "constructionProcurementMethod",
            "constructionProjectManager",
        ]

    def create(self, validated_data):
        project = validated_data["project"]
        validated_data.update(
            {
                "name": project.name,
                "description": project.description,
                "constructionStart": project.estConstructionStart,
                "constructionEnd": project.estConstructionEnd,
                "personPlanning": project.personPlanning,
                "personFinancing": project.personProgramming,
                "constructionProcurementMethod": project.constructionProcurementMethod,
                "constructionProjectManager": project.personConstruction,
            }
        )

        with transaction.atomic():
            handover = super().create(validated_data)
            ConstructionHandoverFinancing.objects.create(
                handover=handover,
                financingParty=FinancingParty.KYMP,
                projectNumber=project.sapProject if project.sapProject else "",
                budget=project.costForecast,
                budgetItem=project.typeQualifier,
            )

        return handover