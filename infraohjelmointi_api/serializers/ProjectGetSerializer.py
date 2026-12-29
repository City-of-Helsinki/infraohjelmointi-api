from datetime import date
import datetime
from os import path
from infraohjelmointi_api.models import Project
from infraohjelmointi_api.serializers import (
    BaseMeta,
    DynamicFieldsModelSerializer,
    PersonSerializer,
    ProjectLockSerializer,
)
from infraohjelmointi_api.serializers.ProjectProgrammerSerializer import ProjectProgrammerSerializer
from infraohjelmointi_api.services.ProjectWiseService import (
    PWProjectNotFoundError,
    PWProjectResponseError,
)
from infraohjelmointi_api.serializers.BudgetItemSerializer import BudgetItemSerializer
from infraohjelmointi_api.serializers.ProjectPhaseDetailSerializer import (
    ProjectPhaseDetailSerializer,
)
from infraohjelmointi_api.serializers.ConstructionProcurementMethodSerializer import (
    ConstructionProcurementMethodSerializer,
)
from infraohjelmointi_api.serializers.StaraProcurementReasonSerializer import (
    StaraProcurementReasonSerializer,
)
from infraohjelmointi_api.serializers.ConstructionPhaseSerializer import (
    ConstructionPhaseSerializer,
)
from infraohjelmointi_api.serializers.PlanningPhaseSerializer import (
    PlanningPhaseSerializer,
)
from infraohjelmointi_api.serializers.ProjectAreaSerializer import ProjectAreaSerializer
from infraohjelmointi_api.serializers.ProjectCategorySerializer import (
    ProjectCategorySerializer,
)
from infraohjelmointi_api.serializers.ProjectPhaseSerializer import (
    ProjectPhaseSerializer,
)
from infraohjelmointi_api.serializers.ProjectPrioritySerializer import (
    ProjectPrioritySerializer,
)
from infraohjelmointi_api.serializers.ProjectQualityLevelSerializer import (
    ProjectQualityLevelSerializer,
)
from infraohjelmointi_api.serializers.ProjectResponsibleZoneSerializer import (
    ProjectResponsibleZoneSerializer,
)
from infraohjelmointi_api.serializers.ProjectRiskSerializer import ProjectRiskSerializer
from infraohjelmointi_api.serializers.ProjectSetCreateSerializer import (
    ProjectSetCreateSerializer,
)
from infraohjelmointi_api.serializers.ProjectTypeSerializer import ProjectTypeSerializer
from infraohjelmointi_api.serializers.ProjectTypeQualifierSerializer import ProjectTypeQualifierSerializer
from infraohjelmointi_api.serializers.ProjectWithFinancesSerializer import (
    ProjectWithFinancesSerializer,
)
from infraohjelmointi_api.serializers.SapCurrentYearSerializer import SapCurrentYearSerializer
from infraohjelmointi_api.services.ProjectWiseService import ProjectWiseService
from infraohjelmointi_api.services.SapCurrentYearService import SapCurrentYearService
from infraohjelmointi_api.serializers.BudgetOverrunReasonSerializer import BudgetOverrunReasonSerializer
from infraohjelmointi_api.serializers.serializer_utils import (
    get_project_detail_planning_path,
    get_pw_folder_link_for_project,
)
from rest_framework import serializers
import environ
from overrides import override

env = environ.Env()
env.escape_proxy = True

if path.exists(".env"):
    env.read_env(".env")


class ProjectGetSerializer(DynamicFieldsModelSerializer, ProjectWithFinancesSerializer):
    projectReadiness = serializers.SerializerMethodField()
    projectSet = ProjectSetCreateSerializer(read_only=True)
    siteId = BudgetItemSerializer(read_only=True)
    area = ProjectAreaSerializer(read_only=True)
    type = ProjectTypeSerializer(read_only=True)
    typeQualifier = ProjectTypeQualifierSerializer(read_only=True)
    priority = ProjectPrioritySerializer(read_only=True)
    phase = ProjectPhaseSerializer(read_only=True)
    personPlanning = PersonSerializer(read_only=True)
    personProgramming = ProjectProgrammerSerializer(read_only=True)
    personConstruction = PersonSerializer(read_only=True)
    otherPersons = PersonSerializer(many=True, read_only=True)
    estPlanningStart = serializers.DateField(format="%d.%m.%Y")
    estPlanningEnd = serializers.DateField(format="%d.%m.%Y")
    frameEstPlanningStart = serializers.DateField(format="%d.%m.%Y")
    frameEstPlanningEnd = serializers.DateField(format="%d.%m.%Y")
    category = ProjectCategorySerializer(read_only=True)
    phaseDetail = ProjectPhaseDetailSerializer(read_only=True)
    suspendedFromPhase = ProjectPhaseSerializer(read_only=True)
    constructionProcurementMethod = ConstructionProcurementMethodSerializer(read_only=True)
    staraProcurementReason = StaraProcurementReasonSerializer(read_only=True)
    riskAssessment = ProjectRiskSerializer(read_only=True)
    estConstructionStart = serializers.DateField(format="%d.%m.%Y")
    estConstructionEnd = serializers.DateField(format="%d.%m.%Y")
    frameEstConstructionStart = serializers.DateField(format="%d.%m.%Y")
    frameEstConstructionEnd = serializers.DateField(format="%d.%m.%Y")
    estWarrantyPhaseStart = serializers.DateField(format="%d.%m.%Y")
    estWarrantyPhaseEnd = serializers.DateField(format="%d.%m.%Y")
    frameEstWarrantyPhaseStart = serializers.DateField(format="%d.%m.%Y")
    frameEstWarrantyPhaseEnd = serializers.DateField(format="%d.%m.%Y")
    presenceStart = serializers.DateField(format="%d.%m.%Y")
    presenceEnd = serializers.DateField(format="%d.%m.%Y")
    visibilityStart = serializers.DateField(format="%d.%m.%Y")
    visibilityEnd = serializers.DateField(format="%d.%m.%Y")
    constructionPhase = ConstructionPhaseSerializer(read_only=True)
    planningPhase = PlanningPhaseSerializer(read_only=True)
    projectQualityLevel = ProjectQualityLevelSerializer(read_only=True)
    responsibleZone = ProjectResponsibleZoneSerializer(read_only=True)
    locked = serializers.SerializerMethodField()
    finances = serializers.SerializerMethodField()
    spentBudget = serializers.SerializerMethodField(method_name="get_spent_budget")
    pwFolderLink = serializers.SerializerMethodField(method_name="get_pw_folder_link")
    projectWiseService = None
    currentYearsSapValues = serializers.SerializerMethodField(method_name="get_currentYearsSapValue")
    budgetOverrunReason = BudgetOverrunReasonSerializer(read_only=True)
    projectProgrammeStatus = serializers.SerializerMethodField()
    projectProgrammeStatusLabel = serializers.SerializerMethodField()
    constructionHandoverStatus = serializers.SerializerMethodField()
    constructionHandoverStatusLabel = serializers.SerializerMethodField()

    class Meta(BaseMeta):
        model = Project
        exclude = BaseMeta.exclude + ["pwInstanceId"]

    def get_projectProgrammeStatus(self, project):
        programme = getattr(project, "projectProgramme", None)
        if programme is None:
            return "NOT_STARTED"
        if programme.status == "COMPLETE":
            return "READY"
        if programme.briefProjectProgramme is False:
            return "IN_PROGRESS"
        return "NOT_STARTED"

    def get_projectProgrammeStatusLabel(self, project):
        return {
            "NOT_STARTED": "ei aloitettu",
            "IN_PROGRESS": "aloitettu",
            "READY": "valmis",
        }[self.get_projectProgrammeStatus(project)]

    def get_constructionHandoverStatus(self, project):
        cached = getattr(self, "_handover_status", None)
        if cached is None or cached[0] != project.pk:
            handovers = list(project.constructionhandover_set.all())
            active = [
                handover for handover in handovers
                if handover.status != "MOVED_TO_CONSTRUCTION_PREPARATION"
            ]
            if active:
                latest = max(active, key=lambda handover: (handover.createdDate, handover.pk))
                status = (
                    "STARTED" if latest.status in ("DRAFT", "SUBMITTED_TO_PROGRAMMER")
                    else "READY"
                )
            else:
                status = "READY" if handovers else "NOT_STARTED"
            self._handover_status = (project.pk, status)
        return self._handover_status[1]

    def get_constructionHandoverStatusLabel(self, project):
        return {
            "NOT_STARTED": "ei aloitettu",
            "STARTED": "aloitettu",
            "READY": "valmis",
        }[self.get_constructionHandoverStatus(project)]

    def get_spent_budget(self, project: Project):
        # this data should come from SAP, but since we don't have the connection yet
        # we'll just return zero for now
        """ year = self.context.get("finance_year", date.today().year)
        if year is None:
            year = date.today().year
        spentBudget = ProjectFinancialService.find_by_project_id_and_max_year(
            project_id=project.id, max_year=year
        ).aggregate(spent_budget=Sum("value", default=0))["spent_budget"]

        return int(spentBudget) """
        return 0

    def get_pw_folder_link(self, project: Project):
        if not self.context.get("get_pw_link", False):
            return None

        return get_pw_folder_link_for_project(project, self.projectWiseService)

    def get_locked(self, project):
        try:
            lockData = ProjectLockSerializer(project.lock, many=False).data
            return lockData
        except:
            return None

    def get_projectReadiness(self, project):
        return project.projectReadiness()

    def get_currentYearsSapValue(self, project: Project):
        # Prefer canonical key; sap_values_by_project was a typo in planning list context (IO-796).
        projects_to_sap_values = self.context.get("projects_to_sap_values") or self.context.get(
            "sap_values_by_project", {}
        )
        if not isinstance(projects_to_sap_values, dict):
            projects_to_sap_values = {}
        sap_values = projects_to_sap_values.get(project.id)
        # projects_to_sap_values already holds every current year SAP row for the listed projects
        has_bulk_sap_values = isinstance(self.context.get("projects_to_sap_values"), dict)

        if not sap_values and not has_bulk_sap_values:
            current_year = datetime.datetime.now().year
            sap_values = SapCurrentYearService.get_by_project_id_year(project.id, int(current_year))

        if sap_values:
            sap_serializer = SapCurrentYearSerializer(sap_values, many=True)
            return sap_serializer.data

        return None

    def get_finances(self, project):
        """
        A function used to get financial fields of a project using context passed to the serializer.
        If no year is passed to the serializer using either the project id or finance_year as key
        the current year is used as the default.
        """

        allFinances = self.context.get("projects_to_finances", None)
        if allFinances is None:
            return super().get_finances(project)

        year = self.context.get(
            str(project.id), self.context.get("finance_year", date.today().year)
        )
        if year is None:
            year = date.today().year
        year = int(year)
        yearToFieldMapping = {
            year: "budgetProposalCurrentYearPlus0",
            year + 1: "budgetProposalCurrentYearPlus1",
            year + 2: "budgetProposalCurrentYearPlus2",
            year + 3: "preliminaryCurrentYearPlus3",
            year + 4: "preliminaryCurrentYearPlus4",
            year + 5: "preliminaryCurrentYearPlus5",
            year + 6: "preliminaryCurrentYearPlus6",
            year + 7: "preliminaryCurrentYearPlus7",
            year + 8: "preliminaryCurrentYearPlus8",
            year + 9: "preliminaryCurrentYearPlus9",
            year + 10: "preliminaryCurrentYearPlus10",
        }
        serializedFinances = {
            "year": year,
            "budgetProposalCurrentYearPlus0": "0.00",
            "budgetProposalCurrentYearPlus1": "0.00",
            "budgetProposalCurrentYearPlus2": "0.00",
            "preliminaryCurrentYearPlus3": "0.00",
            "preliminaryCurrentYearPlus4": "0.00",
            "preliminaryCurrentYearPlus5": "0.00",
            "preliminaryCurrentYearPlus6": "0.00",
            "preliminaryCurrentYearPlus7": "0.00",
            "preliminaryCurrentYearPlus8": "0.00",
            "preliminaryCurrentYearPlus9": "0.00",
            "preliminaryCurrentYearPlus10": "0.00",
        }

        for finance in allFinances[project.id]:
            serializedFinances[yearToFieldMapping[finance["year"]]] = finance["value"]

        return serializedFinances

    @override
    def to_representation(self, instance):
        rep = super().to_representation(instance)
        # use context to check if coordinator class/locations are needed
        for_coordinator = self.context.get("for_coordinator", False)
        if for_coordinator == True:
            # if class is suurpiiri then goto its parent and check for coordinationClass since suurpiiri classes have no
            # coordination class
            rep["projectClass"] = (
                instance.projectClass.coordinatorClass.id
                if hasattr(instance.projectClass, "coordinatorClass")
                else instance.projectClass.parent.coordinatorClass.id
                if (
                    instance.projectClass != None
                    and "suurpiiri" in instance.projectClass.name.lower()
                    and hasattr(instance.projectClass.parent, "coordinatorClass")
                )
                else None
            )
            # if project location is division/subdivision then goto its district and get related coordination location else none
            rep["projectLocation"] = (
                instance.projectLocation.coordinatorLocation.id
                if (hasattr(instance.projectLocation, "coordinatorLocation"))
                else instance.projectLocation.parent.coordinatorLocation.id
                if (
                    instance.projectLocation != None
                    and instance.projectLocation.parent != None
                    and instance.projectLocation.parent.parent == None
                    and hasattr(instance.projectLocation.parent, "coordinatorLocation")
                )
                else instance.projectLocation.parent.parent.coordinatorLocation.id
                if (
                    instance.projectLocation != None
                    and instance.projectLocation.parent != None
                    and instance.projectLocation.parent.parent != None
                    and hasattr(
                        instance.projectLocation.parent.parent, "coordinatorLocation"
                    )
                )
                else None
            )
        return rep


class ProjectDetailSerializer(ProjectGetSerializer):
    planningPath = serializers.SerializerMethodField(method_name="get_planning_path")

    def get_planning_path(self, project: Project):
        request = self.context.get("request")
        return get_project_detail_planning_path(project, request.user if request else None)
