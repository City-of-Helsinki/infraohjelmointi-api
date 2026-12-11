import json
from collections import defaultdict
from datetime import date
from django.db.models import Prefetch
from ..BaseViewSet import BaseViewSet
from rest_framework.authentication import TokenAuthentication
from rest_framework.permissions import IsAuthenticated
from rest_framework import serializers
from infraohjelmointi_api.models import (
    ConstructionHandover, Project, ProjectFinancial, TalpaProjectOpening
)
from infraohjelmointi_api.serializers import (
    ProjectGetSerializer, ProjectFinancialSerializer
)
from infraohjelmointi_api.serializers.serializer_utils import env
import uuid
from django.http import StreamingHttpResponse
from .utils import generate_response, generate_streaming_response, send_logger_api_generate_data_start

from drf_yasg import openapi
from drf_yasg.utils import swagger_auto_schema

import logging

logger = logging.getLogger("infraohjelmointi_api")

class_parameter = openapi.Parameter(
    "class",
    in_=openapi.IN_QUERY,
    description="Get all projects by class ID",
    type=openapi.TYPE_STRING,
)


class ApiProjectGetSerializer(ProjectGetSerializer):
    holdingTime = serializers.SerializerMethodField()

    def get_pw_folder_link(self, project: Project):
        view = self.context.get("view")
        if getattr(view, "action", None) != "retrieve" or not project.pwInstanceId:
            return None
        return env("PW_PROJECT_FOLDER_LINK").format(project.pwInstanceId)

    def get_holdingTime(self, project: Project):
        talpa_opening = getattr(project, "talpaProjectOpening", None)
        if talpa_opening is None or talpa_opening.assetClass is None:
            return None
        return talpa_opening.assetClass.holdingPeriodYears or None


class ApiProjectsViewSet(BaseViewSet):
    http_method_names = ["get"]

    authentication_classes = [TokenAuthentication]
    permission_classes = [IsAuthenticated]

    queryset = (
        Project.objects.all()
        .select_related(
            "projectProgramme",
            "projectClass",
            "projectLocation",
            "lock",
            "phase",
            "category",
            "personPlanning",
            "personConstruction",
            "personProgramming",
            "personConstruction",
        )
        .prefetch_related("favPersons", "hashTags", "finances")
    )

    serializer_class = ApiProjectGetSerializer

    def get_queryset(self):
        queryset = super().get_queryset()
        if self.action == "retrieve":
            return queryset.select_related("talpaProjectOpening__assetClass").prefetch_related(
                "constructionhandover_set"
            )
        return queryset

    @swagger_auto_schema(
        operation_description="""
        `GET /api/projects/{id}`

        Get specific project data. `pwFolderLink` is null until a ProjectWise
        folder identifier has been stored for the project's current hkrId.
        """,
    )
    def retrieve(self, request, pk=None):
        return generate_response(self, request.user.id, pk, request.path)


    @swagger_auto_schema(
        manual_parameters=[
            openapi.Parameter(
                "class",
                openapi.IN_QUERY,
                description="The ID of the project class (UUID)",
                type=openapi.TYPE_STRING,
                format=openapi.FORMAT_UUID,
                required=False,
            ),
        ],
        operation_description="""
        `GET /api/projects/`

        Get all projects.

        `GET /api/projects/?class={id}`
        
        Get all projects filtered by the specified project class ID.
        """,
    )
    def list(self, request, *args, **kwargs):
        path = request.path
        if self.request.query_params.get("class"):
            path += "?class=" + self.request.query_params.get("class")

        send_logger_api_generate_data_start(request.user.id, path)
        project_class_id = self.request.query_params.get("class")
        queryset = self.queryset
        if project_class_id is not None:
            try:
                queryset = queryset.filter(projectClass__id=uuid.UUID(project_class_id))
            except Exception:
                return StreamingHttpResponse(json.dumps({"error":"Invalid UUID"}),status=400, content_type = "application/json")
        else:
            queryset = Project.objects.select_related("projectProgramme")
        queryset = queryset.prefetch_related(
            Prefetch(
                "constructionhandover_set",
                queryset=ConstructionHandover.objects.only("id", "project_id", "status", "createdDate"),
            ),
            Prefetch(
                "talpaProjectOpening",
                queryset=TalpaProjectOpening.objects.select_related("assetClass").only(
                    "id", "project_id", "assetClass_id", "assetClass__holdingPeriodYears"
                ),
            )
        )
        self.queryset = queryset

        year = date.today().year
        finances = ProjectFinancialSerializer(
            ProjectFinancial.objects.filter(
                year__in=range(year, year + 11),
                forFrameView=False,
            ),
            many=True,
            context={"discard_FK": False}
        ).data

        projects_to_finances = defaultdict(list)
        for f in finances:
            projects_to_finances[f["project"]].append(f)

        serializer_context = {
            "projects_to_finances": projects_to_finances
        }

        return StreamingHttpResponse(
            generate_streaming_response(
                self.queryset,
                self.serializer_class,
                request.user.id,
                path,
                chunk_size=500,
                serializer_context=serializer_context
            ),
            content_type="application/json",
        )
