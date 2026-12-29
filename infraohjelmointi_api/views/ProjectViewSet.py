from datetime import date, timedelta, datetime
import datetime as dt_module
import logging
import re
from django_filters.rest_framework import DjangoFilterBackend
import django_filters
from infraohjelmointi_api.serializers import (
    AppStateValueSerializer,
    ProjectHashtagSerializer,
    ProjectPhaseSerializer,
    ProjectGetSerializer,
    ProjectCreateSerializer,
    ProjectFinancialSerializer,
    ProjectGroupSerializer,
    ProjectWithFinancesSerializer,
    SearchResultSerializer,
    ProjectNoteGetSerializer,
    ConstructionHandoverGetSerializer,
    AuditLogSerializer,
)
from infraohjelmointi_api.serializers.ProjectGetSerializer import ProjectDetailSerializer
from infraohjelmointi_api.models import (
    AuditLog,
    ConstructionHandover,
    ClassFinancial,
    LocationFinancial,
    Project,
    ProjectGroup,
    ProjectClass,
    ProjectLocation,
    ProjectFinancial,
    User,
)
from infraohjelmointi_api.services import (
    AppStateValueService,
    ProjectPhaseService,
    ProjectWiseService,
    ProjectFinancialService,
    ProjectClassService,
)
from infraohjelmointi_api.services.ProjectWiseService import (
    PWProjectNotFoundError,
    PWProjectResponseError,
)
from infraohjelmointi_api.services.utils import create_comprehensive_project_data
from infraohjelmointi_api.utils.hierarchy_utils import get_self_and_descendant_ids
from infraohjelmointi_api.permissions import (
    class_id_in_scope,
    get_restricted_user_class_scope_ids,
    is_restricted_programmer,
)
import json

from infraohjelmointi_api.services.SapCurrentYearService import SapCurrentYearService
from .BaseViewSet import BaseViewSet
from distutils.util import strtobool
from ..paginations import StandardResultsSetPagination
from overrides import override
from rest_framework.response import Response
from django.db import transaction
from rest_framework.decorators import action
from rest_framework.exceptions import ParseError, ValidationError
from rest_framework.pagination import PageNumberPagination
import uuid
from rest_framework import serializers, status
from itertools import chain
from django.db.models import Count, Case, When, Q, F, Prefetch
from django.db.models.signals import post_save
from collections import defaultdict
from dateutil.relativedelta import relativedelta

logger = logging.getLogger("infraohjelmointi_api")
audit_logger = logging.getLogger("audit")


class ProjectFilter(django_filters.FilterSet):
    withoutHkrId = django_filters.BooleanFilter(method="filter_without_hkr_id")

    def filter_without_hkr_id(self, queryset, name, value):
        if not value:
            return queryset
        if self.data.getlist("hkrId"):
            raise ValidationError(
                {"withoutHkrId": "Cannot be combined with hkrId."}
            )
        return queryset.filter(hkrId__isnull=True)

    hashtag = django_filters.ModelMultipleChoiceFilter(
        field_name="hashTags",
        queryset=ProjectHashtagSerializer.Meta.model.objects.all(),
    )
    phase = django_filters.ModelMultipleChoiceFilter(
        field_name="phase",
        queryset=ProjectPhaseSerializer.Meta.model.objects.all(),
    )

    programmed = django_filters.TypedMultipleChoiceFilter(
        choices=(
            ("false", "False"),
            ("true", "True"),
        ),
        coerce=strtobool,
    )

    class Meta:
        fields = {
            "hkrId": ["exact"],
            "category": ["exact"],
            "phase": ["exact"],
            "personPlanning": ["exact"],
            "personConstruction": ["exact"],
        }
        model = Project


# Relations ProjectGetSerializer renders, loaded with the project rows.
PROJECT_LIST_RELATIONS = (
    "projectProgramme",
    "projectClass",
    "projectLocation",
    "lock",
    "phase",
    "category",
    "personPlanning",
    "personConstruction",
    "personProgramming",
    "budgetOverrunReason",
    "siteId",
    "projectSet",
    "area",
    "type",
    "typeQualifier",
    "priority",
    "phaseDetail__projectPhase",
    "suspendedFromPhase",
    "constructionProcurementMethod",
    "staraProcurementReason",
    "riskAssessment",
    "constructionPhase",
    "planningPhase",
    "projectQualityLevel",
    "responsibleZone",
)
COORDINATOR_LIST_RELATIONS = (
    "projectClass__coordinatorClass",
    "projectLocation__coordinatorLocation",
    "projectClass__parent__coordinatorClass",
    "projectLocation__parent__coordinatorLocation",
    "projectLocation__parent__parent__coordinatorLocation",
)
PROJECT_LIST_PREFETCHES = (
    "favPersons", "hashTags", "otherPersons",
    Prefetch(
        "constructionhandover_set",
        queryset=ConstructionHandover.objects.only("id", "project_id", "status", "createdDate"),
    ),
)

# Map å, ä, ö to the characters right after "z" to get the Finnish alphabet order.
_FINNISH_LETTER_ORDER = str.maketrans({"å": "{", "ä": "|", "ö": "}"})


def _alphabetical_sort_key(name):
    normalized = (name or "").strip().casefold().translate(_FINNISH_LETTER_ORDER)
    return tuple(
        (0, int(part)) if part.isdigit() else (1, part)
        for part in re.split(r"(\d+)", normalized)
        if part
    )


class ProjectViewSet(BaseViewSet):
    """
    API endpoint that allows projects to be viewed or edited.
    """

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.projectWiseService = ProjectWiseService()

    pagination_class = StandardResultsSetPagination
    filter_backends = [DjangoFilterBackend]
    filterset_class = ProjectFilter
    serializer_class = ProjectGetSerializer

    @override
    def initialize_request(self, request, *args, **kwargs):
        # Capture the X-Request-Id header (set by Platta at the OpenShift route
        # level) so that audit log entries can be correlated with HTTP traces.
        # IO-845.
        drf_request = super().initialize_request(request, *args, **kwargs)
        drf_request._audit_request_id = request.META.get("HTTP_X_REQUEST_ID")
        return drf_request

    @override
    def destroy(self, request, *args, **kwargs):
        """
        Overriding destroy action to get the deleted project id as a response
        """
        project = self.get_object()
        old_project_values = {field: str(getattr(project, field)) for field in project.__dict__ if not field.startswith('_')}
        project_id = project.id
        project.delete()
        self.audit_log_project_card_changes(
            old_project_values,
            {},
            None,
            request.user,
            request.build_absolute_uri(),
            "DELETE"
        )
        return Response({"id": project_id})

    @transaction.atomic
    @override
    def partial_update(self, request, *args, **kwargs):
        """
        Overriden partial_update (PATCH) action to accomodate ProjectFinancial update from this endpoint

            Usage
            ----------

            projects/<project_id>/

            Returns
            -------

            JSON
                Patched Project Instance
        """
        # finances data appear with field names, convert to year to update
        finances = request.data.pop("finances", None)
        project = self.get_object()

        # chcking if request contains any data changes that needs to be audit logged
        # and getting the previous values from the project object before it changes
        audit_loggable_fields = [
            "category",
            "projectClass",
            "name",
            "description",
            "phase",
            "phaseDetail",
            "constructionProcurementMethod",
            "planningStartYear",
            "constructionEndYear",
            "estPlanningStart",
            "estPlanningEnd",
            "estConstructionStart",
            "estConstructionEnd",
            "estWarrantyPhaseStart",
            "estWarrantyPhaseEnd",
            "presenceStart",
            "presenceEnd",
            "visibilityStart",
            "visibilityEnd",
            "type",
            "sapProject",
        ]
        old_values_for_audit_log = {
            field: self._serialize_audit_value(project, field)
            for field in audit_loggable_fields
            if field in request.data
        }

        year = (
            finances.pop("year", date.today().year)
            if finances is not None
            else date.today().year
        )
        forced_to_frame = (
            finances.pop("forcedToFrame", False) if finances is not None else False
        )

        forced_to_frame_status, _ = AppStateValueService.get_or_create_by_name(name="forcedToFrameStatus")

        if forced_to_frame_status.value and forced_to_frame is False:
            if 'estPlanningStart' in request.data:
                request.data['frameEstPlanningStart'] = request.data['estPlanningStart']
            if 'estPlanningEnd' in request.data:
                request.data['frameEstPlanningEnd'] = request.data['estPlanningEnd']
            if 'estConstructionStart' in request.data:
                request.data['frameEstConstructionStart'] = request.data['estConstructionStart']
            if 'estConstructionEnd' in request.data:
                request.data['frameEstConstructionEnd'] = request.data['estConstructionEnd']
            if 'estWarrantyPhaseStart' in request.data:
                request.data['frameEstWarrantyPhaseStart'] = request.data['estWarrantyPhaseStart']
            if 'estWarrantyPhaseEnd' in request.data:
                request.data['frameEstWarrantyPhaseEnd'] = request.data['estWarrantyPhaseEnd']

        if finances is not None:
            finance_instances = self.create_updated_finance_instances(finances, project, forced_to_frame, year)
            # saving old/previous values for audit log
            old_finance_values = ProjectFinancialService.find_by_project_id_and_finance_years(
                project_id=project.id,
                finance_years=[instance.year for instance in finance_instances],
                for_frame_view=forced_to_frame
            )
            old_finance_values = {obj.year: str(obj.value) for obj in old_finance_values}
            if len(finance_instances) > 0:
                updated_finance_instance = ProjectFinancialService.update_or_create_bulk(
                    project_financials=finance_instances
                )
                new_finance_values = {obj.year: obj.value for obj in updated_finance_instance}
                self.audit_log_project_card_changes(
                    old_finance_values,
                    new_finance_values,
                    project,
                    request.user,
                    request.build_absolute_uri(),
                    "UPDATE"
                )
                updated_finance_instance = updated_finance_instance[0]
                if forced_to_frame_status.value and forced_to_frame is False:
                    existing_frame_view_map = defaultdict(dict)
                    frame_view_finances = ProjectFinancial.objects.filter(forFrameView=True, project_id=project.id)

                    for finance in frame_view_finances:
                        existing_frame_view_map[(finance.project_id, finance.year)] = finance

                    new_finances = []
                    update_finances = []

                    for finance in finance_instances:
                        key = (finance.project_id, finance.year)
                        if key in existing_frame_view_map:
                            # Update existing frame-view entry
                            frame_view_finance = existing_frame_view_map[key]
                            frame_view_finance.value = finance.value
                            update_finances.append(frame_view_finance)
                        else:
                            # Create new frame-view entry
                            new_finance = ProjectFinancial(
                                project_id=finance.project_id,
                                year=finance.year,
                                value=finance.value,
                                forFrameView=True
                            )
                            new_finances.append(new_finance)

                    ProjectFinancialService.update_or_create_bulk(project_financials=new_finances)

                    if update_finances:
                        ProjectFinancialService.update_or_create_bulk(project_financials=update_finances)

                # adding finance_year here so that on save the instance that gets to the post_save signal has this value on finance_update
                updated_finance_instance.finance_year = year
                post_save.send(
                    ProjectFinancial, instance=updated_finance_instance, created=False
                )
        # adding forcedToFrame here so that on save the instance that gets to the post_save signal has this value
        project.forcedToFrame = forced_to_frame
        # adding finance_year here so that on save the instance that gets to the post_save signal has this value
        project.finance_year = year


        # when project is moved to warrantyPeriod, we need to automatically set warranty phase end and start dates so that warranty period
        # lasts two years from construction end if no warranty period dates aren't already set for the project
        phase_from_data = request.data.get('phase')
        if phase_from_data:
            phase = ProjectPhaseService.get_by_id(phase_from_data)
            if phase.value == 'warrantyPeriod':
                project_warranty_phase_start = request.data.get('estWarrantyPhaseStart') or project.estWarrantyPhaseStart
                project_has_warranty_phase_end = request.data.get('estWarrantyPhaseEnd') or project.estWarrantyPhaseEnd
                if project_warranty_phase_start is None:
                    est_construction_end = request.data.get('estConstructionEnd') or project.estConstructionEnd
                    project_warranty_phase_start = self.parse_date(est_construction_end) + timedelta(days=1)
                    request.data['estWarrantyPhaseStart'] = project_warranty_phase_start.isoformat()
                if project_has_warranty_phase_end is None:
                    project_has_warranty_phase_end = self.parse_date(project_warranty_phase_start) + relativedelta(years=2)
                    request.data['estWarrantyPhaseEnd'] = project_has_warranty_phase_end.isoformat()

        project_serializer = self.get_serializer(
            project,
            data=request.data,
            many=False,
            partial=True,
            context={"finance_year": year, "forcedToFrame": forced_to_frame},
        )
        project_serializer.is_valid(raise_exception=True)
        updated_project = project_serializer.save()

        # saving audit logs after project data was changed
        if (old_values_for_audit_log):
            # Read new values from the saved project rather than request.data so
            # relations are stored consistently as their id (matching old_values),
            # regardless of how the client sent them.
            new_values_for_audit_log = {
                field: self._serialize_audit_value(updated_project, field)
                for field in audit_loggable_fields
                if field in request.data
            }
            self.audit_log_project_card_changes(
                old_values_for_audit_log,
                new_values_for_audit_log,
                updated_project,
                request.user,
                request.build_absolute_uri(),
                "UPDATE"
            )

        # updating changed data to ProjectWise
        self._sync_project_to_projectwise(request.data, project, updated_project)
        return Response(project_serializer.data)

    def parse_date(self, date):
        if isinstance(date, str):
            return datetime.strptime(date, '%d.%m.%Y').date()
        return date

    def _serialize_audit_value(self, instance, field):
        # Relations are stored as their id, scalars as a string, and an absent
        # value as null (not the string "None") so the Muutoshistoria UI can show
        # an empty previous/next value cleanly.
        value = getattr(instance, field)
        if value is None:
            return None
        related_id = getattr(value, 'id', None)
        if related_id is not None:
            return str(related_id)
        return str(value)

    def audit_log_project_card_changes(self, old_values, new_values, project, user, url, operation):
        # Existing local AuditLog write — kept so /audit-logs/ (used by the
        # IO-404 admin UI) keeps serving rows. IO-845 dual-write.
        audit_log = AuditLog(
            actor=user if isinstance(user, User) else None,
            operation=operation,
            log_level="INFO",
            origin='infrahankkeiden_ohjelmointi',
            status='SUCCESS',
            project=project,
            old_values=old_values,
            new_values=new_values,
            endpoint=url,
        )
        audit_log.save()

        # IO-845: also emit through the "audit" logger so the
        # ResilientLogHandler queues the entry into ResilientLogEntry, from
        # where Platta's submit_unsent_entries cron ships it to Elastic Cloud.
        actor_data = {}
        if isinstance(user, User):
            actor_data = {
                "name": f"{user.first_name} {user.last_name}".strip() or user.username,
                "email": user.email,
            }

        target_data = {}
        if project:
            target_data = {
                "type": "project",
                "id": str(project.id),
                "name": project.name,
            }

        request_id = getattr(self.request, "_audit_request_id", None)

        audit_logger.info(
            f"{operation} on {target_data.get('name', 'unknown')}",
            extra={
                "actor": actor_data,
                "operation": operation,
                "target": target_data,
                "status": "SUCCESS",
                "old_values": old_values,
                "new_values": new_values,
                "endpoint": url,
                **({"x_request_id": request_id} if request_id else {}),
            },
        )

    def create_updated_finance_instances(self, finances, project, forced_to_frame, year):
        finance_instances = []
        for field in finances.keys():
                if hasattr(project, "lock"):
                    raise ValidationError(
                        detail={
                            field: "The field {} cannot be modified when the project is locked".format(
                                field
                            )
                        },
                        code="project_locked",
                    )

                finance_year = ProjectFinancialService.convert_financial_field_to_year(field, year)
                finance_instance = ProjectFinancial(
                    project=project,
                    value=finances[field],
                    year=finance_year,
                    forFrameView=forced_to_frame,
                )

                finance_instances.append(finance_instance)

        return finance_instances

    @override
    def retrieve(self, request, *args, **kwargs):
        """
        Overriden retrieve action to get PW link with a single project and allow frame view financials retrieval.\n

            URL Query Parameters
            ----------

            project_id : UUID string

            forcedToFrame (optional) : Bool

            Query parameter to state if project returned should contain frame view financial values.
            Defaults to False.

            Usage
            ----------

            projects/<project_id>/?forcedToFrame=<bool>

            Returns
            -------

            JSON
                Project instance with financial values.
        """
        instance = self.get_object()
        forcedToFrame = request.query_params.get("forcedToFrame", False)
        if forcedToFrame in ["False", "false"]:
            forcedToFrame = False

        if forcedToFrame in ["true", "True"]:
            forcedToFrame = True

        if forcedToFrame not in [True, False]:
            raise ParseError(
                detail={"forcedToFrame": "Value must be a boolean"}, code="invalid"
            )
        serializer = self.get_serializer(
            instance,
            context={
                **self.get_serializer_context(),
                "get_pw_link": True,
                "forcedToFrame": forcedToFrame,
            },
        )
        return Response(serializer.data)

    @action(
        methods=["get"],
        detail=False,
        url_path=r"(?P<year>[0-9]{4})",
        name="get_projects_by_financial_year",
    )
    def get_projects_by_financial_year(self, request, year):
        """
        Custom action to get projects with financials starting from the year provided

            URL Parameters
            ----------

            year : int

            Starting year for financials

            Usage
            ----------

            projects/<year>/

            Returns
            -------

            JSON
                List of projects with finances starting from the year provided
        """
        project_queryset = self.get_queryset().select_related("projectProgramme").prefetch_related(
            Prefetch(
                "constructionhandover_set",
                queryset=ConstructionHandover.objects.only("id", "project_id", "status", "createdDate"),
            )
        )
        searchPaginator = PageNumberPagination()
        searchPaginator.page_size = 20

        result = searchPaginator.paginate_queryset(project_queryset, request)
        serializer = ProjectGetSerializer(
            result, many=True, context={"finance_year": year}
        )
        response = {
            "next": searchPaginator.get_next_link(),
            "previous": searchPaginator.get_previous_link(),
            "count": searchPaginator.page.paginator.count,
            "results": serializer.data,
        }
        return Response(response)

    @action(
        methods=["get"],
        detail=True,
        url_path=r"financials/(?P<year>[0-9]{4})",
        name="get_project_by_financial_year",
    )
    def get_project_with_specific_financial_year(self, request, pk, year):
        """
        Custom action to get a project with financials starting from the year provided

            URL Parameters
            ----------

            project_id : UUID string

            year : int

            Usage
            ----------

            projects/<project_id>/financials/<year>/

            Returns
            -------

            JSON
                Project instance with finances starting from the year provided
        """
        try:
            uuid.UUID(str(pk))  # validating UUID
            instance = self.get_object()
            qs = ProjectGetSerializer(
                instance, many=False, context={"finance_year": year}
            ).data
            return Response(qs)
        except ValueError:
            return Response(
                data={"message": "Invalid UUID"}, status=status.HTTP_400_BAD_REQUEST
            )

    @action(
        methods=["get"],
        detail=False,
        url_path=r"search-results",
        name="get_search_results",
    )
    def get_search_results(self, request):
        """
        Custom action to get filtered project related results. Response contains filtered projects and class,location, groups instances.

            URL Query Parameters (All Optional)
            ----------

            freeSearch : string

            Searches the provided string against project, groups and hashtag names and returns 3 lists.\n
            Defaults to empty lists if query param is empty.\n
            Usage: projects/search-results/?freeSearch=<string>


            group: UUID

            Filters the groups in response with the ids provided. Multiple group ids can be provided with the query.\n
            Usage: projects/search-results/?group=<uuid>&group=<uuid>

            masterClass : UUID

            Filters the projects related to the masterClass ids provided. Also responds with the masterClass instances.\n
            Usage: projects/search-results/?masterClass=<uuid>&masterClass=<uuid>

            class : UUID

            Filters the projects related to the Class ids provided. Also responds with the Class instances.\n
            Usage: projects/search-results/?class=<uuid>&class=<uuid>

            subclass : UUID

            Filters the projects related to the subClass ids provided. Also responds with the subClass instances.\n
            Usage: projects/search-results/?subClass=<uuid>&subClass=<uuid>

            district : UUID

            Filters the projects related to the district ids provided. Also responds with the district instances.\n
            Usage: projects/search-results/?district=<uuid>&district=<uuid>

            division : UUID

            Filters the projects related to the division ids provided. Also responds with the division instances.\n
            Usage: projects/search-results/?division=<uuid>&division=<uuid>

            subDivision : UUID

            Filters the projects related to the subDivision ids provided. Also responds with the subDivision instances.\n
            Usage: projects/search-results/?subDivision=<uuid>&subDivision=<uuid>

            hashtag : UUID

            Hashtag ids provided here are used to filter the hashtags related to the project instances in response.\n
            Only the hashtag ids provided using this query param are allowed in response if provided.\n
            Usage: projects/search-results/?hashtag=<uuid>&hashtag=<uuid>

            order : string [new | old | project | group | phase | alphabetical | alphabetical_desc]

            Orders the instances in response according to the query param.
            Usage: projects/search-results/?order=<string>

            prYearMin : int

            Filters projects by minimum programming year.\n
            Projects with finances > 0 starting from the year provided are returned.\n
            Usage: projects/search-results/?prYearMin=<int>

            prYearMax : int

            Filters projects by maximum programming year.\n
            Projects with finances > 0 and before the provided year are returned.\n
            Usage: projects/search-results/?prYearMax=<int>

            inGroup : bool

            Filters projects by if they belong to a group or not.\n
            Usage: projects/search-results/?inGroup=<bool>

            projectName : string

            Filters project name by string provided.\n
            Usage: projects/search-results/?projectName=<string>

            withoutHkrId : bool

            When true, returns only projects with no PW identifier (hkrId is NULL).
            False or omitted leaves PW identifiers unrestricted. Cannot be combined with hkrId.
            Usage: projects/search-results/?withoutHkrId=true

            limit : int [10 | 20 | 30]

            Limits the number of results in response and enables paginates the rest.\n
            Defaults to 10.
            Usage: projects/search-results/?limit=<int>

            Usage
            ----------

            projects/search-results/?<query_params>

            Returns
            -------
            List of mixed instances, ProjectGroup, ProjectClass, ProjectLocation, Project
            JSON
                [{
                name: <name of instance>,
                id: <uuid>,
                type: <type of instance>,
                hashtags: [] <list of hashtags associated with the Project instance>,
                phase: <ProjectPhase instance linked to the Project instance>,
                path: <Class and location path under which a Project instance falls>,
                programmed: <Boolean value stating if a Project instance is programmed>
                }]\n

                IF freeSearch in query params\n
                {
                    "projects": <list of project instances>,
                    "hashtags": <list of hashtag instances>,
                    "groups": <list of group instances>,
                }
        """

        response = {}
        freeSearch = request.query_params.get("freeSearch", None)
        projectGroup = request.query_params.getlist("group", [])
        masterClass = self.request.query_params.getlist("masterClass", [])
        _class = self.request.query_params.getlist("class", [])
        subClass = self.request.query_params.getlist("subClass", [])
        district = self.request.query_params.getlist("district", [])
        division = self.request.query_params.getlist("division", [])
        subDivision = self.request.query_params.getlist("subDivision", [])
        hashTags = request.query_params.getlist("hashtag", [])
        order = self.request.query_params.get("order", None)
        limit = self.request.query_params.get("limit", "10")
        if freeSearch is not None:
            if freeSearch == "":
                return Response(
                    {
                        "projects": [],
                        "hashtags": [],
                        "groups": [],
                    }
                )

            hashTagQs = ProjectHashtagSerializer.Meta.model.objects.filter(
                value__icontains=freeSearch
            )
            projectQs = ProjectGetSerializer.Meta.model.objects.filter(
                name__icontains=freeSearch
            )
            projectGroupQs = ProjectGroupSerializer.Meta.model.objects.filter(
                name__icontains=freeSearch
            )
            hashTagsSerializer = ProjectHashtagSerializer(
                hashTagQs, fields=("id", "value"), many=True
            )
            projectsSerializer = ProjectGetSerializer(
                projectQs, fields=("id", "name"), many=True
            )
            projectGroupsSerializer = ProjectGroupSerializer(
                projectGroupQs, fields=("id", "name"), many=True
            )

            return Response(
                {
                    "projects": [
                        {"id": project["id"], "value": project["name"]}
                        for project in projectsSerializer.data
                    ],
                    "hashtags": hashTagsSerializer.data,
                    "groups": [
                        {"id": group["id"], "value": group["name"]}
                        for group in projectGroupsSerializer.data
                    ],
                }
            )

        if not limit.isnumeric():
            raise ParseError(detail={"limit": "Invalid value"}, code="invalid")
        if limit not in ["10", "20", "30"]:
            raise ValidationError(
                detail={"limit": "Value out of range"}, code="out_of_range"
            )

        limit = int(limit)
        # already filtered queryset
        queryset = self.filter_queryset(self.get_queryset())
        groups = []
        projectClasses = []
        projectLocations = []
        combinedQuerysets = []

        if order is None:
            order = "new"

        if len(projectGroup) > 0:
            groups = ProjectGroup.objects.filter(name__in=projectGroup).select_related(
                "classRelation__parent__parent",
                "locationRelation__parent__parent",
            )

        if len(masterClass) > 0 or len(_class) > 0 or len(subClass) > 0:
            projectClasses = ProjectClass.objects.filter(
                id__in=queryset.values_list("projectClass", flat=True).distinct(),
                forCoordinatorOnly=False,
            ).select_related("parent__parent")
        if len(district) > 0 or len(division) > 0 or len(subDivision) > 0:
            projectLocations = ProjectLocation.objects.filter(
                id__in=queryset.values_list("projectLocation", flat=True).distinct(),
                forCoordinatorOnly=False,
            ).select_related("parent__parent", "parentClass__parent__parent")

        if order == "new":
            combinedQuerysets = sorted(
                chain(groups, projectClasses, projectLocations, queryset),
                key=lambda obj: obj.createdDate,
                reverse=True,
            )
        elif order == "old":
            combinedQuerysets = sorted(
                chain(groups, projectClasses, projectLocations, queryset),
                key=lambda obj: obj.createdDate,
                reverse=False,
            )
        elif order == "project":
            combinedQuerysets = list(
                chain(queryset, projectClasses, projectLocations, groups)
            )
        elif order == "group":
            combinedQuerysets = list(
                chain(groups, queryset, projectClasses, projectLocations)
            )
        elif order == "phase":
            queryset = queryset.annotate(
                relevancy=Count(Case(When(phase__value="proposal", then=1)))
            ).order_by("-relevancy")
            combinedQuerysets = list(
                chain(
                    queryset,
                    groups,
                    projectClasses,
                    projectLocations,
                )
            )
        elif order in ("alphabetical", "alphabetical_desc"):
            combinedQuerysets = sorted(
                chain(groups, projectClasses, projectLocations, queryset),
                key=lambda obj: _alphabetical_sort_key(obj.name),
                reverse=order == "alphabetical_desc",
            )
        else:
            return Response(
                data={"message": "Invalid value for order"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        searchPaginator = PageNumberPagination()
        searchPaginator.page_size = limit
        result = searchPaginator.paginate_queryset(combinedQuerysets, request)
        serializer = SearchResultSerializer(
            result, many=True, context={"hashtags_include": hashTags}
        )
        response = {
            "next": searchPaginator.get_next_link(),
            "previous": searchPaginator.get_previous_link(),
            "count": searchPaginator.page.paginator.count,
            "results": serializer.data,
        }

        return Response(response)

    @override
    def get_serializer_class(self):
        """
        Overriden ModelViewSet class method to get appropriate serializer depending on the request action
        """
        if self.action == "retrieve":
            return ProjectDetailSerializer
        if self.action == "list":
            return ProjectGetSerializer
        if self.action in ["create", "update", "partial_update"]:
            return ProjectCreateSerializer
        return super().get_serializer_class()

    def get_projects(
        self, request, for_coordinator=False, forFrameView=False
    ) -> ProjectGetSerializer:
        """
        Utility function to get a filtered project queryset

            Parameters
            ----------

            request : HttpRequest
            request object

            for_coordinator : Bool
            Paramter stating if the projects are needed for coordinator

            forFrameView : Bool
            Paramter to identify if projects being returned should have frame view finances.

            Returns
            -------

            Project Queryset
        """
        # Two steps: the filter picks the page's project ids, then only those rows
        # are loaded with the relations ProjectGetSerializer renders. As one
        # query, Postgres spent 1.5-3 s *planning* the ~30 relation joins on top
        # of the filter's joins (executing it took ~15 ms); by id it plans in ms.
        id_queryset = self.filter_queryset(
            self.get_queryset(for_coordinator=for_coordinator)
        ).values_list("id", flat=True)

        financeYear = request.query_params.get("year", None)
        limit = request.query_params.get("limit", None)
        if limit is None:
            limit = id_queryset.count() or 1

        if financeYear is not None and not financeYear.isnumeric():
            logger.error(f"{request.user.id}: Invalid financeYear provided: {financeYear}")
            raise ParseError(detail={f"{request.user.id}: limit": "Invalid value"}, code="invalid")

        # pagination
        paginator = PageNumberPagination()
        paginator.page_size = limit
        id_page = paginator.paginate_queryset(id_queryset, request)
        project_ids = list(id_page) if id_page is not None else list(id_queryset)

        relations = PROJECT_LIST_RELATIONS + (COORDINATOR_LIST_RELATIONS if for_coordinator else ())
        rows = Project.objects.select_related(*relations).prefetch_related(
            *PROJECT_LIST_PREFETCHES
        ).in_bulk(project_ids)
        queryset = [rows[project_id] for project_id in project_ids if project_id in rows]
        page = queryset if id_page is not None else None

        year = date.today().year if financeYear == None else int(financeYear)
        finances = ProjectFinancialSerializer(
            ProjectFinancial.objects.filter(
                project_id__in=project_ids,
                forFrameView=forFrameView,
                year__in=range(year, year + 11)
            ),
            many=True,
            context={"discard_FK": False}
        ).data

        projects_to_finances = defaultdict(list)
        for f in finances:
            projects_to_finances[f["project"]].append(f)

        current_year = dt_module.datetime.now().year
        sap_values = SapCurrentYearService.get_by_year(current_year).filter(
            project_id__in=project_ids
        )
        projects_to_sap_values = defaultdict(list)
        for sap_value in sap_values:
            # Append the SAP value to the list of SAP values for the corresponding project_id
            projects_to_sap_values[sap_value.project_id].append(sap_value)

        serializerContext = {
            "finance_year": financeYear,
            "for_coordinator": for_coordinator,
            "forcedToFrame": forFrameView,
            "projects_to_finances": projects_to_finances,
            "projects_to_sap_values": projects_to_sap_values,
        }

        if page is not None:
            serializer = self.get_serializer(
                page,
                many=True,
                context=serializerContext,
            )
            serializer_data = serializer.data
            return paginator.get_paginated_response(serializer_data)

        serializer = self.get_serializer(
            queryset,
            many=True,
            context=serializerContext,
        )

        return serializer

    @override
    def list(self, request, *args, **kwargs):
        """
        Overriden list action for projects to make use of the utility function and get projects for planning by default.\n
        All search result url query paramters can be used to filter projects here.
        """

        projects = self.get_projects(request, for_coordinator=False, forFrameView=False)
        return Response(projects.data)

    @action(
        methods=["get"],
        detail=False,
        url_path=r"coordinator",
        serializer_class=ProjectGetSerializer,
        name="get_coordinator_projects",
    )
    def get_projects_for_coordinator(self, request):
        """
        Custom action to get Projects with coordinator location and classes.\n
        All search result url query paramters can be used to filter projects here.

            URL Query Parameters
            ----------

            forcedToFrame (optional) : Bool

            Query parameter to state if projects returned should contain frame view financial values.
            Defaults to False.

            Usage
            ----------

            projects/coordinator/?forcedToFrame=<bool>

            Returns
            -------

            JSON
                List of Project Instances with coordinator class/locations and normal/frameView financial values.
        """
        forcedToFrame = request.query_params.get("forcedToFrame", False)
        if forcedToFrame in ["False", "false"]:
            forcedToFrame = False

        if forcedToFrame in ["true", "True"]:
            forcedToFrame = True

        if forcedToFrame not in [True, False]:
            raise ParseError(
                detail={"forcedToFrame": "Value must be a boolean"}, code="invalid"
            )

        projects = self.get_projects(
            request, for_coordinator=True, forFrameView=forcedToFrame
        )
        return Response(projects.data)

    @override
    def get_queryset(self, for_coordinator=False):
        """
        Overriden the default get_queryset method to apply filtering by URL query params.\n
        Provided url query params filter out the queryset before returning it.
        """
        qs = None
        year = int(self.request.query_params.get("year", date.today().year))
        if for_coordinator == True:
            # add select_related to the queryset to get in the same db query projectClass and projectLocation
            qs = (
                super()
                .get_queryset()
                .select_related(
                    "projectClass",
                    "projectLocation",
                    "lock",
                    "phase",
                    "category",
                    "personPlanning",
                    "personConstruction",
                    "personProgramming",
                    "personConstruction",
                    "budgetOverrunReason",
                    "projectClass__coordinatorClass",
                    "projectLocation__coordinatorLocation",
                    "projectClass__parent__coordinatorClass",
                    "projectLocation__parent__coordinatorLocation",
                    "projectLocation__parent__parent__coordinatorLocation",
                )
                .prefetch_related(
                    "favPersons",
                    "hashTags",
                )
                .filter(
                    Q(projectClass__isnull=False) | Q(projectLocation__isnull=False)
                )
            )
        else:
            qs = (
                super()
                .get_queryset()
                .select_related(
                    "projectClass",
                    "projectLocation",
                    "lock",
                    "phase",
                    "category",
                    "personPlanning",
                    "personConstruction",
                    "personProgramming",
                    "personConstruction",
                    "budgetOverrunReason",
                )
                .prefetch_related(
                    "favPersons",
                    "hashTags",
                )
            )
        if self.action == "retrieve":
            qs = qs.select_related(
                "projectClass__parent__parent",
                "projectLocation__parent__parent",
                "projectGroup__classRelation__parent__parent",
                "projectGroup__locationRelation__parent__parent",
            )
        elif self.action == "get_search_results":
            qs = qs.select_related(
                "projectClass__parent__parent",
                "projectLocation__parent__parent",
            ).prefetch_related(
                Prefetch(
                    "projectGroup",
                    queryset=ProjectGroup.objects.select_related(
                        "classRelation__parent__parent",
                        "locationRelation__parent__parent",
                    ),
                )
            )
        masterClass = self.request.query_params.getlist("masterClass", [])
        _class = self.request.query_params.getlist("class", [])
        subClass = self.request.query_params.getlist("subClass", [])
        collectiveSubLevel = self.request.query_params.getlist("collectiveSubLevel", [])
        otherClassification = self.request.query_params.getlist(
            "otherClassification", []
        )
        subLevelDistrict = self.request.query_params.getlist("subLevelDistrict", [])
        district = self.request.query_params.getlist("district", [])
        division = self.request.query_params.getlist("division", [])
        subDivision = self.request.query_params.getlist("subDivision", [])

        project_districts = self.request.query_params.getlist("projectdistrict", [])
        project_divisions = self.request.query_params.getlist("projectdivision", [])
        project_sub_divisions = self.request.query_params.getlist("projectsubDivision", [])

        prYearMin = self.request.query_params.get("prYearMin", None)
        overMillion = self.request.query_params.get("overMillion", False)
        prYearMax = self.request.query_params.get("prYearMax", None)
        projects = self.request.query_params.getlist("project", [])
        inGroup = self.request.query_params.get("inGroup", None)
        project_name = self.request.query_params.getlist("projectName", [])
        hash_tags = self.request.query_params.getlist("hashtag", [])
        project_group = self.request.query_params.getlist("group", [])

        # This query param gives the projects which are directly under any given location or class if set to True
        # Else the queryset will also contain the projects containing the child locations/districts
        direct = self.request.query_params.get("direct", False)

        try:
            q_objects = Q()

            if len(project_name) > 0 or len(project_group) > 0:
                q_objects |= Q(name__in=project_name)
                q_objects |= Q(projectGroup__name__in=project_group)

            if len(hash_tags) > 0:
                q_objects |= Q(hashTags__id__in=hash_tags)

            qs = qs.filter(q_objects)

            if len(project_sub_divisions) > 0:
                qs = qs.filter(projectDistrict__in=project_sub_divisions)

            elif len(project_divisions) > 0:
                qs = qs.filter(
                    Q(projectDistrict__in=project_divisions) |
                    Q(projectDistrict__parent__in=project_divisions)
                )

            elif len(project_districts) > 0:
                qs = qs.filter(
                    Q(projectDistrict__in=project_districts) |
                    Q(projectDistrict__parent__in=project_districts) |
                    Q(projectDistrict__parent__parent__in=project_districts)
                )

            if direct in ["true", "True"]:
                direct = True
            elif direct in ["false", "False"]:
                direct = False

            if inGroup is not None:
                if inGroup in ["true", "True"]:
                    qs = qs.filter(projectGroup__isnull=False)
                elif inGroup in ["false", "False"]:
                    qs = qs.filter(projectGroup__isnull=True)

            if overMillion in ["true", "True", True]:
                qs = qs.filter(costForecast__gte=1000)

            if len(projects) > 0:
                qs = qs.filter(id__in=projects)
            qs = self._filter_projects_by_programming_year(
                qs, prYearMin=prYearMin, prYearMax=prYearMax
            )
            if len(masterClass) > 0:
                qs = self._filter_projects_by_hierarchy(
                    qs=qs,
                    has_parent=False,
                    has_parent_parent=False,
                    has_parent_parent_parent=False,
                    has_parent_parent_parent_parent=False,
                    search_ids=masterClass,
                    model_class=ProjectClass,
                    direct=direct,
                    for_coordinator=for_coordinator,
                )

            if len(_class) > 0:
                qs = self._filter_projects_by_hierarchy(
                    qs=qs,
                    has_parent=True,
                    has_parent_parent=False,
                    has_parent_parent_parent=False,
                    has_parent_parent_parent_parent=False,
                    search_ids=_class,
                    model_class=ProjectClass,
                    direct=direct,
                    for_coordinator=for_coordinator,
                )

            if len(subClass) > 0:
                subClassModel = ProjectClassService.get_by_id(subClass[0])
                qs = self._filter_projects_by_hierarchy(
                    qs=qs,
                    has_parent=True,
                    has_parent_parent=True,
                    has_parent_parent_parent=False,
                    has_parent_parent_parent_parent=False,
                    search_ids=subClass,
                    model_class=ProjectClass,
                    direct=False
                    if len(subClass) == 1 and "suurpiiri" in subClassModel.name.lower()
                    else direct,
                    for_coordinator=for_coordinator,
                )

            if for_coordinator == True and len(collectiveSubLevel) > 0:
                qs = self._filter_projects_by_hierarchy(
                    qs=qs,
                    has_parent=True,
                    has_parent_parent=True,
                    has_parent_parent_parent=True,
                    has_parent_parent_parent_parent=False,
                    search_ids=collectiveSubLevel,
                    model_class=ProjectClass,
                    direct=direct,
                    for_coordinator=for_coordinator,
                )

            if for_coordinator == True and len(otherClassification) > 0:
                qs = self._filter_projects_by_hierarchy(
                    qs=qs,
                    has_parent=True,
                    has_parent_parent=True,
                    has_parent_parent_parent=True,
                    has_parent_parent_parent_parent=True,
                    search_ids=otherClassification,
                    model_class=ProjectClass,
                    direct=direct,
                    for_coordinator=for_coordinator,
                )
            if for_coordinator == True and len(subLevelDistrict) > 0:
                qs = self._filter_projects_by_hierarchy(
                    qs=qs,
                    has_parent=True,
                    has_parent_parent=True,
                    has_parent_parent_parent=True,
                    has_parent_parent_parent_parent=True,
                    search_ids=subLevelDistrict,
                    model_class=ProjectLocation,
                    direct=for_coordinator,
                    for_coordinator=for_coordinator,
                )

            if len(district) > 0:
                qs = self._filter_projects_by_hierarchy(
                    qs=qs,
                    has_parent=True if for_coordinator == True else False,
                    has_parent_parent=True if for_coordinator == True else False,
                    has_parent_parent_parent=True if for_coordinator == True else False,
                    has_parent_parent_parent_parent=False,
                    search_ids=district,
                    model_class=ProjectLocation,
                    direct=direct if for_coordinator == False else for_coordinator,
                    for_coordinator=for_coordinator,
                )
            if for_coordinator == False and len(division) > 0:
                qs = self._filter_projects_by_hierarchy(
                    qs=qs,
                    has_parent=True,
                    has_parent_parent=False,
                    has_parent_parent_parent=False,
                    has_parent_parent_parent_parent=False,
                    search_ids=division,
                    model_class=ProjectLocation,
                    direct=direct,
                    for_coordinator=for_coordinator,
                )
            if for_coordinator == False and len(subDivision) > 0:
                qs = self._filter_projects_by_hierarchy(
                    qs=qs,
                    has_parent=True,
                    has_parent_parent=True,
                    has_parent_parent_parent=False,
                    has_parent_parent_parent_parent=False,
                    search_ids=subDivision,
                    model_class=ProjectLocation,
                    direct=direct,
                    for_coordinator=for_coordinator,
                )

            return qs
        except Exception as e:
            raise e

    @action(methods=["get"], detail=True, url_path=r"notes", name="get_project_notes")
    def get_project_notes(self, request, pk):
        """
        Custom action to get notes related to a project

            URL Parameters
            ----------

            project_id : UUID string

            Usage
            ----------

            projects/<project_id>/notes/

            Returns
            -------

            JSON
                List of ProjectNote instances
        """
        try:
            uuid.UUID(str(pk))  # validating UUID
            instance = self.get_object()
            qs = ProjectNoteGetSerializer(
                instance.note_set.exclude(deleted=True).prefetch_related("images"),
                many=True,
                context={"request": request},
            ).data
            return Response(qs)
        except ValueError:
            return Response(
                data={"message": "Invalid UUID"}, status=status.HTTP_400_BAD_REQUEST
            )

    @transaction.atomic
    @action(
        methods=["patch"],
        detail=False,
        url_path=r"bulk-update/forced-to-frame",
        serializer_class=ProjectWithFinancesSerializer,
        name="patch_bulk_forced_to_frame",
    )
    def patch_bulk_forced_to_frame(self, request):
        """
        Custom action to get allow bulk forced to frame project updates in one PATCH request

            Usage
            ----------

            projects/bulk-update/forced-to-frame
            Request body format: [{id: project_id, data: {} }, ..]

            Returns
            -------

            JSON
                List of updated Project instances
        """

        def batch_process(queryset, batch_size):
            total = len(queryset)
            for start in range(0, total, batch_size):
                end = min(start + batch_size, total)
                yield queryset[start:end]

        bulk_size = 100
        current_year = date.today().year

        new_project_finances, update_project_finances = self.update_forced_to_frame_projects()
        # Filter out the finances for the current year as they should not be updated
        new_project_finances = [finance for finance in new_project_finances if finance.year != current_year]
        update_project_finances = [finance for finance in update_project_finances if finance.year != current_year]

        # Bulk create new ProjectFinancial entries
        ProjectFinancial.objects.bulk_create(new_project_finances, bulk_size)

        # Bulk update existing ProjectFinancial entries
        if update_project_finances:
            for batch in batch_process(update_project_finances, bulk_size):
                ProjectFinancial.objects.bulk_update(batch, ['value'])

        new_class_finances, update_class_finances = self.update_forced_to_frame_classes()
        # Filter out the finances for the current year as they should not be updated
        new_class_finances = [finance for finance in new_class_finances if finance.year != current_year]
        update_class_finances = [finance for finance in update_class_finances if finance.year != current_year]

        # Bulk create new ClassFinancial entries
        ClassFinancial.objects.bulk_create(new_class_finances, bulk_size)

        # Bulk update existing ClassFinancial entries
        if update_class_finances:
            for batch in batch_process(update_class_finances, bulk_size):
                ClassFinancial.objects.bulk_update(batch, ['frameBudget', 'budgetChange'])

        new_location_finances, update_location_finances = self.update_forced_to_frame_locations()
        # Filter out the finances for the current year as they should not be updated
        new_location_finances = [finance for finance in new_location_finances if finance.year != current_year]
        update_location_finances = [finance for finance in update_location_finances if finance.year != current_year]

        # Bulk create new LocationFinancial entries
        LocationFinancial.objects.bulk_create(new_location_finances, bulk_size)

        # Bulk update existing LocationFinancial entries
        if update_location_finances:
            for batch in batch_process(update_location_finances, bulk_size):
                LocationFinancial.objects.bulk_update(batch, ['frameBudget', 'budgetChange'])

        forced_to_frame_data_updated, _ = AppStateValueService.update_or_create(name="forcedToFrameDataUpdated", value=True)

        forced_to_frame_data_updated_serializer = AppStateValueSerializer(forced_to_frame_data_updated)

        return Response(
            data=forced_to_frame_data_updated_serializer.data,
            status=200
        )

    def update_forced_to_frame_projects(self):
        # updating the forced to frame schedule
        Project.objects.all().update(
            frameEstPlanningStart=F('estPlanningStart'),
            frameEstPlanningEnd=F('estPlanningEnd'),
            frameEstConstructionStart=F('estConstructionStart'),
            frameEstConstructionEnd=F('estConstructionEnd'),
            frameEstWarrantyPhaseStart=F('estWarrantyPhaseStart'),
            frameEstWarrantyPhaseEnd=F('estWarrantyPhaseEnd')
        )

        #updating the forced to frame finance data for projects
        planning_view_finances = ProjectFinancial.objects.filter(forFrameView=False)
        existing_frame_view_map = defaultdict(dict)
        frame_view_finances = ProjectFinancial.objects.filter(forFrameView=True)

        for finance in frame_view_finances:
            existing_frame_view_map[(finance.project_id, finance.year)] = finance

        new_finances = []
        update_finances = []

        for finance in planning_view_finances:
            key = (finance.project_id, finance.year)
            if key in existing_frame_view_map:
                # Update existing frame-view entry
                frame_view_finance = existing_frame_view_map[key]
                frame_view_finance.value = finance.value
                update_finances.append(frame_view_finance)
            else:
                # Create new frame-view entry
                new_finance = ProjectFinancial(
                    project_id=finance.project_id,
                    year=finance.year,
                    value=finance.value,
                    forFrameView=True
                )
                new_finances.append(new_finance)
        return new_finances, update_finances

    def update_forced_to_frame_classes(self):
        # updating forced to frame finance data for classes
        coordination_view_finances = ClassFinancial.objects.filter(forFrameView=False)
        existing_frame_view_map = defaultdict(dict)
        frame_view_finances = ClassFinancial.objects.filter(forFrameView=True)

        for finance in frame_view_finances:
            existing_frame_view_map[(finance.classRelation_id, finance.year)] = finance

        new_finances = []
        update_finances = []

        for finance in coordination_view_finances:
            key = (finance.classRelation_id, finance.year)
            if key in existing_frame_view_map:
                # Update existing frame-view entry
                frame_view_finance = existing_frame_view_map[key]
                frame_view_finance.frameBudget = finance.frameBudget
                frame_view_finance.budgetChange = finance.budgetChange
                update_finances.append(frame_view_finance)
            else:
                # Create new frame-view entry
                new_finance = ClassFinancial(
                    classRelation_id=finance.classRelation_id,
                    year=finance.year,
                    frameBudget=finance.frameBudget,
                    budgetChange=finance.budgetChange,
                    forFrameView=True
                )
                new_finances.append(new_finance)
        return new_finances, update_finances

    def update_forced_to_frame_locations(self):
        # updating forced to frame finance data for classes
        coordination_view_finances = LocationFinancial.objects.filter(forFrameView=False)
        existing_frame_view_map = defaultdict(dict)
        frame_view_finances = LocationFinancial.objects.filter(forFrameView=True)

        for finance in frame_view_finances:
            existing_frame_view_map[(finance.locationRelation_id, finance.year)] = finance

        new_finances = []
        update_finances = []

        for finance in coordination_view_finances:
            key = (finance.locationRelation_id, finance.year)
            if key in existing_frame_view_map:
                # Update existing frame-view entry
                frame_view_finance = existing_frame_view_map[key]
                frame_view_finance.frameBudget = finance.frameBudget
                frame_view_finance.budgetChange = finance.budgetChange
                update_finances.append(frame_view_finance)
            else:
                # Create new frame-view entry
                new_finance = LocationFinancial(
                    locationRelation_id=finance.locationRelation_id,
                    year=finance.year,
                    frameBudget=finance.frameBudget,
                    budgetChange=finance.budgetChange,
                    forFrameView=True
                )
                new_finances.append(new_finance)
        return new_finances, update_finances


    @transaction.atomic
    @action(
        methods=["patch"],
        detail=False,
        url_path=r"bulk-update",
        serializer_class=ProjectCreateSerializer,
        name="patch_bulk_projects",
    )
    def patch_bulk_projects(self, request):
        """
        Custom action to get allow bulk project updates in one PATCH request

            Usage
            ----------

            projects/bulk-update/
            Request body format: [{id: project_id, data: {fields to be updated} }, ..]

            Returns
            -------

            JSON
                List of updated Project instances
        """
        try:
            data = json.loads(request.body.decode("utf-8"))
            if self._is_bulk_project_update_data_valid(data):
                projectIds = [projectData["id"] for projectData in data]

                # IO-756: enforce per-project class assignments here; DRF
                # does not call check_object_permissions for bulk actions.
                forbidden_response = self._enforce_restricted_bulk_update_access(
                    request,
                    projectIds,
                    target_class_ids=[
                        projectData["data"].get("projectClass")
                        for projectData in data
                        if isinstance(projectData.get("data"), dict)
                        and "projectClass" in projectData["data"]
                    ],
                )
                if forbidden_response is not None:
                    return forbidden_response

                # Building an order by query which makes sure the order is preserved when filtering using __in clause
                preserved = Case(
                    *[When(id=val, then=pos) for pos, val in enumerate(projectIds)],
                    default=len(projectIds),
                )
                qs = self.get_queryset().filter(id__in=projectIds).order_by(preserved)

                # IO-775: Capture original values BEFORE update for PW sync detection
                original_hkr_ids = {str(p.id): p.hkrId for p in qs}
                original_programmed = {str(p.id): p.programmed for p in qs}
                # Also capture which projects are getting hkrId in this request
                hkr_ids_in_request = {
                    projectData["id"]: projectData["data"].get("hkrId")
                    for projectData in data
                    if "hkrId" in projectData.get("data", {})
                }

                financesData = [
                    {
                        "project": projectData["id"],
                        "finances": projectData["data"].pop("finances", None),
                    }
                    for projectData in data
                ]

                for financeData in financesData:
                    finances = financeData.get("finances", None)
                    if finances is not None:
                        year = finances.get("year", date.today().year)
                        forcedToFrame = finances.pop("forcedToFrame", False)

                        if year is None:
                            year = date.today().year
                        for field in finances.keys():
                            # skip the year field in finances
                            if field == "year":
                                continue
                            finance_year = ProjectFinancialService.convert_financial_field_to_year(field, year)
                            (
                                projectFinancialObject,
                                created,
                            ) = ProjectFinancialService.get_or_create(
                                year=finance_year,
                                project_id=Project(id=financeData["project"]).id,
                                for_frame_view=forcedToFrame,
                            )
                            financeSerializer = ProjectFinancialSerializer(
                                projectFinancialObject,
                                data={"value": finances[field]},
                                partial=True,
                                many=False,
                                context={"finance_year": year},
                            )
                            financeSerializer.is_valid(raise_exception=True)
                            financeSerializer.save()

                serializer = self.get_serializer(
                    qs,
                    data=[
                        {**projectData["data"], "projectId": projectData["id"]}
                        for projectData in data
                    ],
                    many=True,
                    partial=True,
                    context={
                        financeData["project"]: (
                            financeData["finances"].get("year", None)
                            if financeData["finances"] is not None
                            else None
                        )
                        for financeData in financesData
                    },
                )
                serializer.is_valid(raise_exception=True)
                updated_projects = serializer.save()

                # IO-775: Trigger PW sync for projects with hkrId (either newly added or existing)
                pw_sync_errors = []
                for updated_project in updated_projects:
                    project_id_str = str(updated_project.id)
                    original_hkr_id = original_hkr_ids.get(project_id_str)
                    new_hkr_id = hkr_ids_in_request.get(project_id_str)

                    # Check if hkrId was added for the first time
                    hkr_id_added_first_time = (
                        new_hkr_id and
                        (not original_hkr_id or str(original_hkr_id).strip() == "")
                    )

                    # Check if project has hkrId (either newly added or already existed)
                    has_hkr_id = bool(updated_project.hkrId and str(updated_project.hkrId).strip())

                    # IO-396/IO-775: Sync whenever the updated project has an hkrId
                    # IO-396 requirement: Only sync programmed projects
                    # Also sync when project WAS programmed (transitioning programmed→unprogrammed)
                    # so PW receives the updated phase/status
                    was_programmed = original_programmed.get(project_id_str, False)
                    should_sync = has_hkr_id and (updated_project.programmed or was_programmed)

                    if should_sync:
                        sync_reason = "HKR ID added for first time" if hkr_id_added_first_time else "updating existing PW project"
                        logger.info(f"BULK UPDATE: PW sync triggered for project '{updated_project.name}' (HKR ID: {updated_project.hkrId}) - {sync_reason}")
                        try:
                            automatic_update_data = create_comprehensive_project_data(updated_project)
                            self.projectWiseService.sync_project_to_pw(
                                data=automatic_update_data, project=updated_project
                            )
                            logger.info(f"BULK UPDATE: PW sync completed for '{updated_project.name}'")
                        except Exception as e:
                            logger.error(f"BULK UPDATE: PW sync failed for '{updated_project.name}': {str(e)}")
                            pw_sync_errors.append({
                                "project": updated_project.name,
                                "hkrId": updated_project.hkrId,
                                "error": str(e)
                            })

                response_data = serializer.data
                if pw_sync_errors:
                    # Include PW sync errors in response but don't fail the request
                    response_data = {
                        "projects": serializer.data,
                        "pw_sync_errors": pw_sync_errors,
                        "message": f"Projects updated successfully but {len(pw_sync_errors)} PW sync(s) failed"
                    }

                return Response(data=response_data, status=200)
            else:
                return Response(
                    data={"message": "Invalid data"}, status=status.HTTP_400_BAD_REQUEST
                )

        except Exception as e:
            raise e

    def _is_valid_uuid(self, val):
        try:
            uuid.UUID(str(val))
            return True
        except ValueError:
            return False

    def _enforce_restricted_bulk_update_access(self, request, project_ids, target_class_ids=()):
        """Return a 403 Response if a restricted programmer is bulk-updating
        projects outside their assigned classes, or moving projects to a class
        outside them, otherwise None (IO-756)."""
        if not is_restricted_programmer(request.user):
            return None

        scope_ids = get_restricted_user_class_scope_ids(request.user)
        if not scope_ids:
            return Response(
                data={
                    "message": (
                        "User has no class assignments; bulk project updates"
                        " are not allowed."
                    )
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        unauthorized_ids = []
        projects = Project.objects.filter(id__in=project_ids).values_list(
            "id", "projectClass_id"
        )
        found_ids = set()
        for project_id, class_id in projects:
            found_ids.add(str(project_id))
            if not class_id_in_scope(class_id, scope_ids):
                unauthorized_ids.append(str(project_id))

        # Treat unknown ids the same as out-of-class — deny by default.
        missing_ids = [pid for pid in project_ids if pid not in found_ids]
        if missing_ids:
            unauthorized_ids.extend(missing_ids)

        if unauthorized_ids:
            return Response(
                data={
                    "message": (
                        "Not allowed to bulk-update one or more projects"
                        " outside your assigned classes."
                    ),
                    "unauthorized_project_ids": unauthorized_ids,
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        if any(
            not class_id_in_scope(class_id, scope_ids)
            for class_id in target_class_ids
        ):
            return Response(
                data={"message": "Not allowed to move projects outside your assigned classes."},
                status=status.HTTP_403_FORBIDDEN,
            )

        return None

    def _is_bulk_project_update_data_valid(self, data):
        if type(data) is list and len(data) > 0:
            for d in data:
                if (
                    "id" in d
                    and self._is_valid_uuid(d["id"])
                    and "data" in d
                    and type(d["id"]) is str
                    and type(d["data"]) is dict
                ):
                    pass
                else:
                    return False
            return True
        else:
            return False

    def _filter_projects_directly_by_hierarchy(
        self, qs, search_ids, model_class, for_coordinator
    ):
        if model_class.__name__ == "ProjectLocation":
            if for_coordinator:
                return qs.filter(
                    Q(projectLocation__coordinatorLocation__in=search_ids)
                    | Q(projectLocation__parent__coordinatorLocation__in=search_ids)
                    | Q(
                        projectLocation__parent__parent__coordinatorLocation__in=search_ids
                    )
                )
            return qs.filter(projectLocation__in=search_ids)

        if model_class.__name__ == "ProjectClass":
            if for_coordinator:
                return qs.filter(projectClass__coordinatorClass__in=search_ids)
            return qs.filter(
                projectClass__in=search_ids, projectLocation__isnull=True
            )

        return None

    def _get_hierarchy_ids(
        self,
        search_ids,
        model_class,
        has_parent,
        has_parent_parent,
        has_parent_parent_parent,
        has_parent_parent_parent_parent,
        for_coordinator,
    ):
        matching_nodes = model_class.objects.filter(
            id__in=search_ids,
            parent__isnull=not has_parent,
            parent__parent__isnull=not has_parent_parent,
            parent__parent__parent__isnull=not has_parent_parent_parent,
            parent__parent__parent__parent__isnull=not has_parent_parent_parent_parent,
            forCoordinatorOnly=for_coordinator,
        ).distinct()

        root_ids = list(matching_nodes.values_list("id", flat=True))
        if not root_ids:
            return []

        return get_self_and_descendant_ids(
            model_class, root_ids, forCoordinatorOnly=for_coordinator
        )

    def _filter_projects_by_hierarchy(
        self,
        qs,
        has_parent: bool,
        has_parent_parent: bool,
        has_parent_parent_parent: bool,
        has_parent_parent_parent_parent: bool,
        search_ids,
        model_class,
        direct=False,
        for_coordinator=False,
    ):
        """
        Utility function to filter the provided Project queryset by the model_class instance and other paramters provided.\n
        Hierarchy includes location or class.

            Parameters
            ----------

            qs : Project Queryset

            model_class : ProjectLocation | ProjectClass

            The type of hierarchy being used to filter projects.

            search_ids : list[UUID]

            list of ids belonging to the model_class

            has_parent : bool
            has_parent_parent : bool
            has_parent_parent_parent : bool
            has_parent_parent_parent_parent : bool

            Constraint parameters used to enforce that the search_ids have a parent instance or not.\n
            Used to differentiate between masterClass/class/subClass/collectiveSubLevel or district/division/subDivision

            direct : bool

            True if projects must be directly under the provided search_ids, else projects under child class/locations of search_ids will also be included.\n
            Defaults to False

            for_coordinator : bool

            search_ids provided belong to coordinator or not. Defaults to False.

            Returns
            -------

            Queryset
                Filtered Project Queryset
        """
        # Coordinator locations use a direct relation because their hierarchy only has districts.
        if direct:
            direct_queryset = self._filter_projects_directly_by_hierarchy(
                qs, search_ids, model_class, for_coordinator
            )
            if direct_queryset is not None:
                return direct_queryset

        ids = self._get_hierarchy_ids(
            search_ids,
            model_class,
            has_parent,
            has_parent_parent,
            has_parent_parent_parent,
            has_parent_parent_parent_parent,
            for_coordinator,
        )
        if model_class.__name__ == "ProjectLocation":
            return qs.filter(projectLocation__in=ids)
        if model_class.__name__ == "ProjectClass":
            if for_coordinator:
                return qs.filter(projectClass__coordinatorClass__in=ids)
            return qs.filter(projectClass__in=ids)

    def _filter_projects_by_programming_year(self, qs, prYearMin, prYearMax):
        """
        Utility function to filter Project Queryset by financial years.\n

            Parameters
            ----------

            qs : Project Queryset

            prYearMin : int

            Used to filter for projects with financials starting from prYearMin and financials value > 0.

            prYearMax : int

            Used to filter for projects with financials before prYearMax and financials value > 0.

            Returns
            -------

            Queryset
                Filtered Project Queryset
        """

        if prYearMin is not None and prYearMax is not None:
            if not prYearMax.isnumeric():
                raise ParseError(detail={"prYearMax": "Invalid value"}, code="invalid")
            if not prYearMin.isnumeric():
                raise ParseError(detail={"prYearMin": "Invalid value"}, code="invalid")

            prYearMin = int(prYearMin)
            prYearMax = int(prYearMax)
            if prYearMin > prYearMax:
                raise ValidationError(
                    detail={"prYearMin": "prYearMin cannot be greater than prYearMax"},
                    code="prYearMin_gt_prYearMax",
                )

            financialProjectIds = (
                ProjectFinancialService.find_by_min_value_and_year_range(
                    min_value=0, year_range=range(prYearMin, prYearMax + 1)
                )
                .values_list("project", flat=True)
                .distinct()
            )
            qs = qs.filter(Q(id__in=financialProjectIds) & Q(programmed=True))

        elif prYearMin is not None:
            if not prYearMin.isnumeric():
                raise ParseError(detail={"prYearMin": "Invalid value"}, code="invalid")

            prYearMin = int(prYearMin)
            financialProjectIds = (
                ProjectFinancialService.find_by_min_value_and_min_year(
                    min_value=0, min_year=prYearMin
                )
                .values_list("project", flat=True)
                .distinct()
            )
            qs = qs.filter(Q(id__in=financialProjectIds) & Q(programmed=True))

        elif prYearMax is not None:
            if not prYearMax.isnumeric():
                raise ParseError(detail={"prYearMax": "Invalid value"}, code="invalid")
            prYearMax = int(prYearMax)

            financialProjectIds = (
                ProjectFinancialService.find_by_min_value_and_max_year(
                    min_value=0, max_year=prYearMax
                )
                .values_list("project", flat=True)
                .distinct()
            )
            qs = qs.filter(Q(id__in=financialProjectIds) & Q(programmed=True))

        return qs

    # IO-935: parse the lookup's hkrId exactly as ProjectCreateSerializer parses
    # hkrId (PositiveBigIntegerField -> IntegerField)
    _HKR_ID_FIELD = serializers.IntegerField(
        min_value=0, max_value=9223372036854775807
    )

    @action(
        methods=["get"],
        detail=False,
        url_path=r"pw-project-name",
        name="get_pw_project_name",
    )
    def get_pw_project_name(self, request):
        """
        IO-935: look up the PW project an hkrId points to, so the user can
        confirm it before the hkrId is saved.

            Usage
            ----------

            projects/pw-project-name/?hkrId=<PW hanketunnus>

            Returns
            -------

            JSON
                {"hkrId": str, "name": PW "Kohde" or null, "syncEnabled": bool}
                404 {"hkrId": ["PW_PROJECT_NOT_FOUND"]} if PW has no such project
                502 {"hkrId": ["PW_UNAVAILABLE"]} if PW could not be reached
                400 {"hkrId": ["INVALID_HKR_ID"]} if hkrId is not a valid id
        """
        try:
            hkr_id = str(self._HKR_ID_FIELD.run_validation(request.query_params.get("hkrId")))
        except ValidationError:
            raise ValidationError({"hkrId": ["INVALID_HKR_ID"]})

        if not self.projectWiseService.pw_sync_enabled:
            return Response({"hkrId": hkr_id, "name": None, "syncEnabled": False})

        try:
            name = self.projectWiseService.get_project_name_from_pw(hkr_id)
        except PWProjectNotFoundError:
            return Response(
                {"hkrId": ["PW_PROJECT_NOT_FOUND"]}, status=status.HTTP_404_NOT_FOUND
            )
        except PWProjectResponseError as e:
            logger.warning(f"PW project name lookup failed for HKR ID '{hkr_id}': {e}")
            return Response(
                {"hkrId": ["PW_UNAVAILABLE"]}, status=status.HTTP_502_BAD_GATEWAY
            )

        return Response({"hkrId": hkr_id, "name": name, "syncEnabled": True})

    def _sync_project_to_projectwise(self, request_data: dict, original_project: Project, updated_project: Project):
        """
        Handle ProjectWise synchronization with automatic update logic.

        Args:
            request_data: The data from the PATCH request
            original_project: Project state before update
            updated_project: Project state after update
        """
        # IO-775: Enhanced diagnostic logging for debugging sync issues
        hkr_id_in_request = 'hkrId' in request_data
        hkr_id_value = request_data.get('hkrId')
        original_had_hkr_id = bool(original_project.hkrId and str(original_project.hkrId).strip())
        updated_has_hkr_id = bool(updated_project.hkrId and str(updated_project.hkrId).strip())

        logger.debug(
            f"PW SYNC CHECK for '{updated_project.name}': "
            f"hkrId_in_request={hkr_id_in_request}, "
            f"hkrId_value={hkr_id_value}, "
            f"original_hkrId={original_project.hkrId}, "
            f"original_had_hkr_id={original_had_hkr_id}, "
            f"updated_has_hkr_id={updated_has_hkr_id}"
        )

        # Check if hkrId is being added for the first time (automatic update)
        hkr_id_added_first_time = (
            hkr_id_in_request and
            hkr_id_value and
            not original_had_hkr_id
        )

        # IO-396/IO-775: Sync when the updated project has an hkrId AND
        # 1. is programmed (initial sync or regular update of programmed project), OR
        # 2. was programmed before this update (transition programmed→unprogrammed,
        #    so PW receives the final phase/status before we stop syncing it).
        original_was_programmed = bool(original_project.programmed)
        should_sync = updated_has_hkr_id and (updated_project.programmed or original_was_programmed)

        if not should_sync:
            if not updated_has_hkr_id:
                logger.debug(f"PW SYNC SKIPPED for '{updated_project.name}': Project has no hkrId")
            elif not updated_project.programmed and not original_was_programmed:
                logger.debug(f"PW SYNC SKIPPED for '{updated_project.name}': Project is not and was not programmed")
            return

        if hkr_id_added_first_time:
            # This is the first time PW ID is added - perform automatic update with all project data
            logger.info(f"Automatic PW sync triggered for project '{updated_project.name}' (HKR ID: {updated_project.hkrId}) - hkrId added for first time")
        else:
            # Project already has hkrId and is being updated - sync changes to PW
            logger.info(f"Automatic PW sync triggered for project '{updated_project.name}' (HKR ID: {updated_project.hkrId}) - updating existing PW project")

        try:
            # Create comprehensive data dict for automatic update
            automatic_update_data = create_comprehensive_project_data(updated_project)
            logger.debug(f"Automatic update data includes {len(automatic_update_data)} fields: {list(automatic_update_data.keys())}")

            self.projectWiseService.sync_project_to_pw(
                data=automatic_update_data, project=updated_project
            )

            logger.info(f"Automatic PW sync completed successfully for project '{updated_project.name}'")

        except PWProjectNotFoundError:
            # IO-897 / IO-865: orphan hkrId — PW is reachable but has no project
            # for this HKR id. Roll back (via @transaction.atomic) and return a
            # stable error code so the UI can tell the user to fix or remove the
            # hkrId, after which the save succeeds.
            logger.warning(
                f"PW sync blocked for project '{updated_project.name}' "
                f"(HKR ID: {updated_project.hkrId}): PW project not found"
            )
            raise ValidationError({"hkrId": ["PW_PROJECT_NOT_FOUND"]})

        except PWProjectResponseError as e:
            # IO-851: PW outage / non-200 — let the local edit through
            # instead of rolling it back; re-sync once PW is healthy.
            logger.warning(
                f"PW sync skipped for project '{updated_project.name}' "
                f"(HKR ID: {updated_project.hkrId}): {e}. "
                f"Local update committed; project is temporarily out of sync with PW."
            )
            return

        except Exception as e:
            # Any other failure: re-raise so @transaction.atomic on
            # partial_update rolls back the local write and DB stays
            # consistent with PW.
            logger.error(f"Automatic PW sync failed for project '{updated_project.name}' (HKR ID: {updated_project.hkrId})")
            logger.error(f"Error type: {type(e).__name__}")
            logger.error(f"Error message: {str(e)}")
            raise ValidationError({
                "hkrId": f"Project could not be saved because syncing to ProjectWise failed: {str(e)}. Please retry, or use 'Update to PW' once the issue is resolved."
            })

    @action(methods=["get"], detail=True, url_path=r"construction-handovers", name="get_construction_handovers")
    def get_construction_handovers(self, request, pk):
        """
        Custom action to get construction handovers related to a project

            URL Parameters
            ----------

            project_id : UUID string

            Usage
            ----------

            projects/<project_id>/construction-handovers/

            Returns
            -------

            JSON
                List of ConstructionHandover instances
        """
        try:
            uuid.UUID(str(pk))  # validating UUID
            instance = self.get_object()
            qs = ConstructionHandoverGetSerializer(
                # Same prefetch as ConstructionHandoverViewSet.get_queryset, so the
                # embedded financing rows and attachments are not one query each.
                instance.constructionhandover_set.prefetch_related(
                    "financing", "financing__budgetItem", "attachments"
                ),
                many=True
            ).data
            return Response(qs)
        except ValueError:
            return Response(
                data={"message": "Invalid UUID"}, status=status.HTTP_400_BAD_REQUEST
            )

    @action(methods=["get"], detail=True, url_path=r"history", name="get_project_history")
    def get_project_history(self, request, pk):
        """
        Custom action returning the change history (audit log) of a single
        project, powering the "Muutoshistoria" UI (IO-879).

        Unlike the admin-only /audit-logs/ endpoint, this is scoped to one
        project, so it is available to any user allowed to view that project
        (the same role-based permissions as the rest of ProjectViewSet).

            URL Parameters
            ----------

            project_id : UUID string

            Query Parameters
            ----------

            year : keep only entries whose old/new values touch that year.
                   Financial figures are stored keyed by year, so this narrows
                   the history to a single budget cell (IO-880).
            field : keep only entries whose old/new values touch that field
                    name. Form fields are stored keyed by field name, so this
                    narrows the history to a single form field (IO-882).
            operation : CREATE / UPDATE / DELETE passthrough filter.

            Usage
            ----------

            projects/<project_id>/history/

            Returns
            -------

            JSON
                Paginated list of AuditLog entries for the project, newest first
        """
        try:
            uuid.UUID(str(pk))  # validating UUID
        except ValueError:
            return Response(
                data={"message": "Invalid UUID"}, status=status.HTTP_400_BAD_REQUEST
            )

        project = Project.objects.filter(pk=pk).first()
        if project is None:
            return Response(
                data={"message": "Project not found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        queryset = (
            AuditLog.objects.select_related("actor")
            .filter(project=project)
            .order_by("-createdDate")
        )

        operation = request.query_params.get("operation")
        if operation:
            queryset = queryset.filter(operation=operation)

        # Financial figures and form fields are both stored as JSON objects in
        # old_values / new_values - financial ones keyed by year ("2026"), form
        # ones keyed by field name ("phase"). A JSONB key-existence match on
        # either side narrows the history to a single budget cell or a single
        # form field without unpacking the JSON in Python.
        year = request.query_params.get("year")
        if year:
            queryset = queryset.filter(
                Q(old_values__has_key=year) | Q(new_values__has_key=year)
            )

        field = request.query_params.get("field")
        if field:
            queryset = queryset.filter(
                Q(old_values__has_key=field) | Q(new_values__has_key=field)
            )

        page = self.paginate_queryset(queryset)
        serializer = AuditLogSerializer(page, many=True)
        return self.get_paginated_response(serializer.data)

