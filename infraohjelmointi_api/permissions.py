from infraohjelmointi_api.models.Project import Project
from infraohjelmointi_api.models.ProjectClass import ProjectClass
from infraohjelmointi_api.models.ProjectGroup import ProjectGroup
from infraohjelmointi_api.models import ProjectProgrammer, ClassProgrammerAssignment
from rest_framework import permissions
from django.conf import settings
from collections.abc import Mapping
from infraohjelmointi_api.utils.hierarchy_utils import get_self_and_descendant_ids
import uuid

def parse_name_from_email(email):
    """Return lowercase first and last names from a firstname.lastname email."""
    if not email or "@" not in email:
        return None, None
    parts = [part.strip().lower() for part in email.split("@", 1)[0].split(".") if part.strip()]
    if len(parts) < 2:
        return None, None
    return parts[0], parts[1]


def get_restricted_programmer_group_name():
    """AD group name used for restricted programmers (IO-756)."""
    return getattr(
        settings,
        "RESTRICTED_PROGRAMMER_AD_GROUP",
        "sg_kymp_sso_io_rajoitetut_ohjelmoijat",
    )


def get_transport_landscape_planning_group_name():
    """AD group for transport and landscape planning users."""
    return getattr(
        settings,
        "TRANSPORT_LANDSCAPE_PLANNING_AD_GROUP",
        "sl_dyn_kymp_sso_io_liikenne-maisemasuunnittelijat",
    )


def get_planner_group_name():
    """AD group for planners, also allowed to start a new project programme."""
    return getattr(
        settings,
        "PLANNER_AD_GROUP",
        "sg_kymp_sso_io_ohjelmoijat",
    )


def user_in_restricted_programmer_group(request):
    """True if the authenticated user is in the restricted programmer AD group."""
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return False
    return get_restricted_programmer_group_name() in request.user.ad_groups.all().values_list(
        "name", flat=True
    )


# Groups that bypass the restricted programmer rules (IO-756).
RESTRICTION_BYPASS_GROUPS = ("sg_kymp_sso_io_koordinaattorit", "sg_kymp_sso_io_admin")


def is_restricted_programmer(user):
    """True if IsClassProgrammer restricts this user: in the restricted
    programmer group and not a coordinator or admin (IO-756)."""
    if not user or not user.is_authenticated:
        return False
    group_names = set(user.ad_groups.values_list("name", flat=True))
    return (
        get_restricted_programmer_group_name() in group_names
        and not group_names.intersection(RESTRICTION_BYPASS_GROUPS)
    )


def user_in_transport_landscape_planning_group(request):
    """True if the authenticated user belongs to the transport and landscape planning AD group."""
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return False
    return request.user.ad_groups.filter(
        name=get_transport_landscape_planning_group_name()
    ).exists()


def _get_legacy_class_ids_from_email(user_email):
    """Resolve class ids via email → name → ProjectClass.defaultProgrammer (IO-756 fallback)."""
    first_name, last_name = parse_name_from_email(user_email)
    if not first_name or not last_name:
        return set()
    programmer = ProjectProgrammer.objects.filter(
        firstName__iexact=first_name,
        lastName__iexact=last_name,
    ).first()
    if not programmer:
        return set()
    return set(
        ProjectClass.objects.filter(defaultProgrammer=programmer)
        .values_list("id", flat=True)
    )


def get_restricted_user_assigned_class_ids(user):
    """Ids of the project classes the restricted programmer is assigned to,
    without their sub classes."""
    # 1. Primary: direct ClassProgrammerAssignment rows
    assigned_ids = set(
        ClassProgrammerAssignment.objects.filter(user=user)
        .values_list("project_class_id", flat=True)
    )
    # 2. Fallback: legacy email -> name matching onto ProjectClass.defaultProgrammer
    assigned_ids.update(_get_legacy_class_ids_from_email(getattr(user, "email", None)))
    return assigned_ids


def get_restricted_user_assigned_class_paths(user):
    """Paths of the restricted programmer's assigned classes. Only for display:
    access is decided by get_restricted_user_class_scope_ids."""
    assigned_ids = get_restricted_user_assigned_class_ids(user)
    if not assigned_ids:
        return []
    return [
        path
        for path in ProjectClass.objects.filter(id__in=assigned_ids).values_list(
            "path", flat=True
        )
        if path
    ]


def get_restricted_user_class_scope_ids(user):
    """Ids, as strings, of the classes the restricted programmer may edit: their
    assigned classes and every sub class below them.

    Sub classes are found through the `parent` links, not by `path` prefix
    (IO-961): `path` is a denormalized string that can drift from the real
    hierarchy (IO-822/IO-960), which would wrongly grant or deny access.
    Coordinator-only classes hold no projects, so the walk skips them."""
    assigned_ids = get_restricted_user_assigned_class_ids(user)
    if not assigned_ids:
        return set()
    return {
        str(class_id)
        for class_id in get_self_and_descendant_ids(
            ProjectClass, assigned_ids, forCoordinatorOnly=False
        )
    }


def _normalize_id(value):
    """The id as a canonical UUID string, or None if it is not a valid id."""
    if isinstance(value, uuid.UUID):
        return str(value)
    if not isinstance(value, str):
        return None
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


def class_id_in_scope(class_id, scope_ids):
    """True if class_id (a UUID or an id string) is in scope_ids."""
    normalized = _normalize_id(class_id)
    return normalized is not None and normalized in scope_ids


def project_class_id_by_project_id(project_id):
    """Class id of the Project with this id, or None if missing or not a valid id."""
    normalized = _normalize_id(project_id)
    if normalized is None:
        return None
    return (
        Project.objects.filter(id=normalized)
        .values_list("projectClass_id", flat=True)
        .first()
    )

GET = "GET"
POST = "POST"
PATCH = "PATCH"
DELETE = "DELETE"
PUT = "PUT"
SAFE_METHODS = [GET, POST, PATCH, DELETE, PUT]
DJANGO_BASE_READ_ONLY_ACTIONS = ["list", "retrieve"]
DJANGO_BASE_UPDATE_ONLY_ACTIONS = [
    "update",
    "partial_update",
    "send_to_talpa",
]
DJANGO_BASE_REORDER_ONLY_ACTIONS = [
    "reorder"
]
DJANGO_BASE_CREATE_ONLY_ACTIONS = ["create"]
DJANGO_BASE_DELETE_ONLY_ACTIONS = ["destroy"]
DJANGO_BASE_DELETE_OR_CREATE_ACTIONS = [
    *DJANGO_BASE_CREATE_ONLY_ACTIONS,
    *DJANGO_BASE_DELETE_ONLY_ACTIONS
]

#### Project Class Custom Actions ####
PROJECT_CLASS_COORDINATOR_GET_ACTIONS = ["get_coordinator_classes"]
PROJECT_CLASS_PLANNING_GET_ACTIONS = []
PROJECT_CLASS_ALL_GET_ACTIONS = [
    *PROJECT_CLASS_COORDINATOR_GET_ACTIONS,
    *PROJECT_CLASS_PLANNING_GET_ACTIONS,
]
PROJECT_CLASS_COORDINATOR_PATCH_ACTIONS = [
    "patch_coordinator_class_finances",
]
PROJECT_CLASS_PLANNING_PATCH_ACTIONS = []
PROJECT_CLASS_ALL_PATCH_ACTIONS = [
    *PROJECT_CLASS_COORDINATOR_PATCH_ACTIONS,
    *PROJECT_CLASS_PLANNING_PATCH_ACTIONS,
]
PROJECT_CLASS_ALL_ACTIONS = [
    *PROJECT_CLASS_ALL_GET_ACTIONS,
    *PROJECT_CLASS_ALL_PATCH_ACTIONS,
]

#### Project Location Custom Actions ####
PROJECT_LOCATION_COORDINATOR_GET_ACTIONS = ["get_coordinator_locations"]
PROJECT_LOCATION_PLANNING_GET_ACTIONS = []
PROJECT_LOCATION_ALL_GET_ACTIONS = [
    *PROJECT_LOCATION_COORDINATOR_GET_ACTIONS,
    *PROJECT_LOCATION_PLANNING_GET_ACTIONS,
]

PROJECT_LOCATION_COORDINATOR_PATCH_ACTIONS = ["patch_coordinator_location_finances"]
PROJECT_LOCATION_PLANNING_PATCH_ACTIONS = []
PROJECT_LOCATION_ALL_PATCH_ACTIONS = [
    *PROJECT_LOCATION_COORDINATOR_PATCH_ACTIONS,
    *PROJECT_LOCATION_PLANNING_PATCH_ACTIONS,
]
PROJECT_LOCATION_ALL_ACTIONS = [
    *PROJECT_LOCATION_ALL_GET_ACTIONS,
    *PROJECT_LOCATION_ALL_PATCH_ACTIONS,
]

#### Project Notes custom actions ####
PROJECT_NOTE_COORDINATOR_GET_ACTIONS = ["get_note_history", "get_note_history_by_user", "get_project_notes", "images", "image_file",]
PROJECT_NOTE_PLANNING_GET_ACTIONS = ["get_note_history", "get_note_history_by_user", "get_project_notes", "images", "image_file",]
PROJECT_NOTE_BASIC_ACTIONS = ["create", "images", "delete_image"]
PROJECT_NOTE_ALL_GET_ACTIONS = [
    *PROJECT_NOTE_PLANNING_GET_ACTIONS,
    *PROJECT_NOTE_COORDINATOR_GET_ACTIONS,
]
PROJECT_NOTE_ALL_ACTIONS = [*PROJECT_NOTE_ALL_GET_ACTIONS, *PROJECT_NOTE_BASIC_ACTIONS,]

#### PROJECT Finances custom actions ####
PROJECT_FINANCES_PLANNING_GET_ACTIONS = ["get_project_finances_by_year"]
PROJECT_FINANCES_COORDINATOR_GET_ACTIONS = []
PROJECT_FINANCES_ALL_GET_ACTIONS = [
    *PROJECT_FINANCES_PLANNING_GET_ACTIONS,
    *PROJECT_FINANCES_COORDINATOR_GET_ACTIONS,
]
PROJECT_FINANCES_ALL_ACTIONS = [*PROJECT_FINANCES_ALL_GET_ACTIONS]

#### Project Custom Actions ####
PROJECT_COORDINATOR_GET_ACTIONS = [
    "get_coordinator_projects",
    "list_for_coordinator",
    "get_projects_for_coordinator",
]
PROJECT_PLANNING_GET_ACTIONS = [
    "get_projects_by_financial_year",
    "get_project_by_financial_year",
    "get_search_results",
]
PROJECT_ALL_GET_ACTIONS = [
    *PROJECT_COORDINATOR_GET_ACTIONS,
    *PROJECT_PLANNING_GET_ACTIONS,
]
# IO-935: PW project name lookup used to confirm an hkrId before it is saved.
# Granted explicitly, and only, to the roles that can set an hkrId: coordinator,
# planner, project area planner, admin and restricted class programmer. Not to
# viewers, project managers (hkrId is a denied field for them) or construction
# management leads (read-only).
PROJECT_PW_LINK_GET_ACTIONS = ["get_pw_project_name"]
PROJECT_COORDINATOR_PATCH_ACTIONS = []
PROJECT_PLANNING_PATCH_ACTIONS = [
    "patch_bulk_projects",
]
PROJECT_FORCED_TO_FRAME_PATCH = [
    "patch_bulk_forced_to_frame",
]
PROJECT_ALL_PATCH_ACTIONS = [
    *PROJECT_COORDINATOR_PATCH_ACTIONS,
    *PROJECT_PLANNING_PATCH_ACTIONS,
]
PROJECT_ALL_ACTIONS = [*PROJECT_ALL_GET_ACTIONS, *PROJECT_ALL_PATCH_ACTIONS]

#### SAP COST CUSTOM ACTIONS ####
SAP_COST_PLANNING_GET_ACTIONS = ["get_sap_cost_by_year", "get_current_year_sap_cost_by_year"]
SAP_COST_COORDINATOR_GET_ACTIONS = []
SAP_COST_ALL_GET_ACTIONS = [
    *SAP_COST_PLANNING_GET_ACTIONS,
    *SAP_COST_COORDINATOR_GET_ACTIONS,
]
SAP_COST_ALL_ACTIONS = [*SAP_COST_ALL_GET_ACTIONS]

#### Project group custom actions ####
PROJECT_GROUP_COORDINATOR_GET_ACTIONS = ["get_groups_for_coordinator"]
PROJECT_GROUP_PLANNING_GET_ACTIONS = []
PROJECT_GROUP_ALL_GET_ACTIONS = [
    *PROJECT_GROUP_COORDINATOR_GET_ACTIONS,
    *PROJECT_GROUP_PLANNING_GET_ACTIONS,
]
PROJECT_GROUP_ALL_ACTIONS = [*PROJECT_GROUP_ALL_GET_ACTIONS]

#### Construction handover custom actions ####
# The per-handover change-history feed rides along with the regular handover
# read permission: every role that can view a handover can view its history.
CONSTRUCTION_HANDOVER_GET_ACTIONS = [
    "get_construction_handovers",
    "get_construction_handover_history",
    # IO-857: listing and downloading attachments follow read access. Both are
    # GET-only actions, so granting them never grants a write.
    "attachments",
    "download_attachment",
]
CONSTRUCTION_HANDOVER_POST_ACTIONS = ["transitions"]
# IO-857: uploading and deleting are content edits, so they go to the roles that can
# edit a handover, not to construction management leads, whose write rights are
# limited to update/transition. The viewset additionally rejects both with 409 while
# the handover is locked.
CONSTRUCTION_HANDOVER_ATTACHMENT_WRITE_ACTIONS = ["upload_attachment", "delete_attachment"]

#### Project programme custom actions ####
PROJECT_PROGRAMME_GET_ACTIONS = [
    "get_by_project",
    # IO-914 / IO-936: listing and downloading files follow read access. All three
    # are GET-only actions, so granting them never grants a write.
    "section_attachments",
    "download_section_attachment",
    "location_map",
]
PROJECT_PROGRAMME_POST_ACTIONS = [
    "switch_type",
    "transitions",
    "section_basic_info",
    "section_design_criteria",
    "section_traffic_planning_criteria",
    "section_urban_spacing_planning_criteria",
    "section_maintenance_needs",
    "section_interaction_and_related_projects",
    "section_other_attachments",
    "section_links",
    "section_link_detail",
    "section_transitions",
    # IO-914 / IO-936: file uploads and deletes. The viewset additionally rejects
    # them with 409 unless the programme (and section) is in DRAFT.
    "upload_section_attachment",
    "delete_section_attachment",
    "upload_location_map",
    "delete_location_map",
]

#### Project change-history custom actions (IO-879) ####
# Per-project audit-log history powering the "Näytä muutoshistoria" UI.
# Read-only and scoped to a single project, so it is granted to every role
# that can view a project (including plain viewers and restricted programmers).
PROJECT_HISTORY_GET_ACTIONS = ["get_project_history"]

# IO-970: coordinator reads that viewers need for the strategy and coordination view reports.
# view.action is the method name: list_for_coordinator is project-locations/coordinator/.
VIEWER_REPORT_GET_ACTIONS = [
    "get_coordinator_classes",
    "list_for_coordinator",
    "get_groups_for_coordinator",
    "get_projects_for_coordinator",
]

LIST_OF_DENIED_FIELDS_FOR_PROJECT_MANAGER = [
    "finances",
    "name", #* Kohde/hanke Ei (No) # name
    "hkrId", # * PW hanketunnus Ei (No) # hkrId
    "type", # * Hanketyyppi Ei (No) # type
    "entityName", # * Hankekokonaisuuden nimi Ei (No) #entityName
    "sapProject", # * Projektinumero Ei (No) # sapProject
    "sapNetwork", # * Verkkonumerot Ei (No) # sapNetwork
    "programmed", # * Ohjelmoitu Ei (No) # programmed
    "planningStartYear", # * Suunnittelun aloitusvuosi Ei (No) # planningStartYear
    "constructionEndYear", # * Rakentamisen valmistumisvuosi Ei (No) # constructionEndYear
    "category", # * Kategoria Ei (No) # category
    "effectHousing", # * Vaikutus asuntotuotantoon Ei (No) # effectHousing
    "riskAssessment", # * Riskiarvio Ei (No) # riskAssessment
    "projectClass", # luokka: value can be masterClass/class/subClass
    "costForecast",
    "realizedCost", # * Toteumatiedot Ei (No) # realizedCost
    "comittedCost", # * Sidotut Ei (No) # comittedCost
    "spentCost", # * Käytetty Ei (No) # spentCost
    "budgetOverrunYear", # ylistysoikeus vuosi Ei (No) # budgetOverrunYear
    "budgetOverrunAmount", # * Ylitysoikeus Ei (No) # budgetOverrunAmount
    "personProgramming", # * Ohjelmoija Ei (No) # personProgramming
    "responsibleZone", # * Alueen vastuujaon mukaan Ei (No) # responsibleZone
    "projectLocation", # value can be district/division/subDivision

    # preliminaryBudgetDivision is not yet implemented in UI
    #"preliminaryBudgetDivision", # * Kustannusarvion alustava jakautuminen Ei (No)
    # preliminaryBudgetDivision # ei löydy project.py
]

# ALL THE PERMISSION LOGIC GOES HERE, CAN BE REFACTORED LATER.
# THESE CLASSES CAN BE ADDED TO BaseViewSet.py To APPLY THE REQUIRED PERMISSIONS AND ROLES
# WORK STILL NEEDED

class IsViewer(permissions.BasePermission):
    def user_in_viewer_group(self, request):
        if "sl_dyn_kymp_sso_io_katselijat" in request.user.ad_groups.all().values_list(
            "name", flat=True
        ) or "sg_kymp_sso_io_katselijat_muut" in request.user.ad_groups.all().values_list(
            "name", flat=True
        ) or "az_kymp_asgd_u_infraohjelmointi_ulkopuoliset" in request.user.ad_groups.all().values_list(
            "name", flat=True
        ) or "952da398-75b3-404a-b274-c8f351d7f5a7" in request.user.ad_groups.all().values_list(
            "name", flat=True
        ):
            return True

    def has_permission(self, request, view):
        if (
            request.user.is_authenticated
            and self.user_in_viewer_group(request=request)
            and request.method == GET
            and view.action
            in [
                *DJANGO_BASE_READ_ONLY_ACTIONS,
                *PROJECT_PLANNING_GET_ACTIONS,
                *PROJECT_CLASS_PLANNING_GET_ACTIONS,
                *PROJECT_LOCATION_PLANNING_GET_ACTIONS,
                *PROJECT_FINANCES_PLANNING_GET_ACTIONS,
                *PROJECT_GROUP_PLANNING_GET_ACTIONS,
                *SAP_COST_PLANNING_GET_ACTIONS,
                *PROJECT_HISTORY_GET_ACTIONS,
                *PROJECT_PROGRAMME_GET_ACTIONS,
                *VIEWER_REPORT_GET_ACTIONS,
            ]
        ):
            return True

        return False

    def has_object_permission(self, request, view, obj):
        # Viewer can only access project object, to be able to see the project card
        _type = obj._meta.model.__name__

        if _type == "ProjectProgramme":
            return True

        if view.action in [*DJANGO_BASE_READ_ONLY_ACTIONS] and _type == "Project":
            return True

        return False


class IsTransportLandscapePlanning(permissions.BasePermission):
    def has_permission(self, request, view):
        if (
            request.user.is_authenticated
            and user_in_transport_landscape_planning_group(request=request)
            and getattr(view, "basename", None) == "whoAmI"
            and request.method == GET
            and view.action in DJANGO_BASE_READ_ONLY_ACTIONS
        ):
            return True

        return (
            request.user.is_authenticated
            and user_in_transport_landscape_planning_group(request=request)
            and getattr(view, "basename", None) == "projectProgrammes"
            and view.action
            in [
                *DJANGO_BASE_READ_ONLY_ACTIONS,
                *PROJECT_PROGRAMME_GET_ACTIONS,
                *DJANGO_BASE_CREATE_ONLY_ACTIONS,
                *DJANGO_BASE_UPDATE_ONLY_ACTIONS,
                *PROJECT_PROGRAMME_POST_ACTIONS,
            ]
        )

    def has_object_permission(self, request, view, obj):
        return obj._meta.model.__name__ == "ProjectProgramme"


class IsCoordinator(permissions.BasePermission):
    def user_coordinator_group(self, request):
        if "sg_kymp_sso_io_koordinaattorit" in request.user.ad_groups.all().values_list(
            "name", flat=True
        ):
            return True

    def has_permission(self, request, view):
        if (
            request.user.is_authenticated
            and self.user_coordinator_group(request=request)
            and request.method in SAFE_METHODS
            and view.action in [
                *DJANGO_BASE_READ_ONLY_ACTIONS,
                *DJANGO_BASE_UPDATE_ONLY_ACTIONS,
                *DJANGO_BASE_CREATE_ONLY_ACTIONS,
                *DJANGO_BASE_DELETE_ONLY_ACTIONS,
                *PROJECT_CLASS_ALL_ACTIONS,
                *PROJECT_LOCATION_ALL_ACTIONS,
                *PROJECT_GROUP_ALL_ACTIONS,
                *PROJECT_FINANCES_ALL_ACTIONS,
                *PROJECT_ALL_ACTIONS,
                *PROJECT_PW_LINK_GET_ACTIONS,
                *SAP_COST_ALL_ACTIONS,
                *PROJECT_NOTE_ALL_ACTIONS,
                *CONSTRUCTION_HANDOVER_GET_ACTIONS,
                *PROJECT_HISTORY_GET_ACTIONS,
                *CONSTRUCTION_HANDOVER_POST_ACTIONS,
                *CONSTRUCTION_HANDOVER_ATTACHMENT_WRITE_ACTIONS,
                *PROJECT_PROGRAMME_GET_ACTIONS,
                *PROJECT_PROGRAMME_POST_ACTIONS,
            ]
        ):
            return True
        return False

    def has_object_permission(self, request, view, obj):
        # Coordinators can edit and perform all operations so return true for all model instance actions
        return True

class IsPlanner(permissions.BasePermission):
    def user_in_planner_group(self, request):
        if get_planner_group_name() in request.user.ad_groups.all().values_list(
            "name", flat=True
        ):
            return True

    def has_permission(self, request, view):
        # IO-756: restricted programmers must not inherit broader rights
        # via overlapping AD memberships; let IsClassProgrammer decide.
        if user_in_restricted_programmer_group(request):
            return False
        if (
            request.user.is_authenticated
            and self.user_in_planner_group(request=request)
            and request.method in SAFE_METHODS
            and view.action in [
                *DJANGO_BASE_READ_ONLY_ACTIONS,
                *DJANGO_BASE_UPDATE_ONLY_ACTIONS,
                *DJANGO_BASE_CREATE_ONLY_ACTIONS,
                *DJANGO_BASE_DELETE_ONLY_ACTIONS,
                *PROJECT_CLASS_ALL_ACTIONS,
                *PROJECT_LOCATION_ALL_ACTIONS,
                *PROJECT_GROUP_ALL_ACTIONS,
                *PROJECT_FINANCES_ALL_ACTIONS,
                *PROJECT_ALL_ACTIONS,
                *PROJECT_PW_LINK_GET_ACTIONS,
                *SAP_COST_ALL_ACTIONS,
                *PROJECT_NOTE_ALL_ACTIONS,
                *CONSTRUCTION_HANDOVER_GET_ACTIONS,
                *PROJECT_HISTORY_GET_ACTIONS,
                *CONSTRUCTION_HANDOVER_POST_ACTIONS,
                *CONSTRUCTION_HANDOVER_ATTACHMENT_WRITE_ACTIONS,
                *PROJECT_PROGRAMME_GET_ACTIONS,
                *PROJECT_PROGRAMME_POST_ACTIONS,
            ]
        ):
            return True
        return False

    def has_object_permission(self, request, view, obj):
        if user_in_restricted_programmer_group(request):
            return False
        # Planners can edit and perform all operations so return true for all model instance actions
        return True

class IsProjectManager(permissions.BasePermission):
    def user_in_project_manager_group(self, request):
        if (
            "sg_kymp_sso_io_projektipaallikot"
            in request.user.ad_groups.all().values_list("name", flat=True)
        ):
            return True

    def has_permission(self, request, view):
        if user_in_restricted_programmer_group(request):
            return False
        # has edit permissions for projects and notes
        # and read permissions
        if (
            request.user.is_authenticated
            and self.user_in_project_manager_group(request=request)
            and request.method in SAFE_METHODS
            and view.action
            in [
                *DJANGO_BASE_READ_ONLY_ACTIONS,
                *DJANGO_BASE_UPDATE_ONLY_ACTIONS,
                *PROJECT_ALL_ACTIONS,
                *PROJECT_CLASS_ALL_GET_ACTIONS,
                *PROJECT_LOCATION_ALL_GET_ACTIONS,
                *PROJECT_FINANCES_ALL_GET_ACTIONS,
                *PROJECT_GROUP_ALL_GET_ACTIONS,
                *SAP_COST_ALL_GET_ACTIONS,
                *PROJECT_NOTE_ALL_ACTIONS,
                *CONSTRUCTION_HANDOVER_GET_ACTIONS,
                *PROJECT_HISTORY_GET_ACTIONS,
                *CONSTRUCTION_HANDOVER_POST_ACTIONS,
                *CONSTRUCTION_HANDOVER_ATTACHMENT_WRITE_ACTIONS,
                *PROJECT_PROGRAMME_GET_ACTIONS,
                *PROJECT_PROGRAMME_POST_ACTIONS,
            ]
        ):
            return True

        return False

    def has_object_permission(self, request, view, obj):
        if user_in_restricted_programmer_group(request):
            return False
        # has edit permissions for projects nad notes only
        # and only specific project fields
        _type = obj._meta.model.__name__

        if view.action in [
            *DJANGO_BASE_UPDATE_ONLY_ACTIONS,
            *DJANGO_BASE_READ_ONLY_ACTIONS,
            *PROJECT_NOTE_ALL_ACTIONS,
            *CONSTRUCTION_HANDOVER_GET_ACTIONS] and _type in [
            "Project", "Note"
        ]:
            if _type == "Project" and any(
                [
                    item
                    for item in request.data.keys()
                    if item
                    in LIST_OF_DENIED_FIELDS_FOR_PROJECT_MANAGER
            ]):
                return False

            if _type == "Note":
                return True

        return True

class BaseProjectAreaPermissions(permissions.BasePermission):
    def project_belongs_to_808_main_class(self, obj: Project, request):
        projectClass = request.data.get("projectClass", None)
        try:
            projectClass = ProjectClass.objects.get(id=projectClass)
        except ProjectClass.DoesNotExist:
            projectClass = None

        if projectClass == None and obj.projectClass != None:
            projectClass = obj.projectClass

        return projectClass.path.startswith("8 08")

    def group_belongs_to_808_main_class(self, obj: ProjectGroup, request):
        groupClassRelation = request.data.get("classRelation", None)
        try:
            groupClassRelation = ProjectClass.objects.get(id=groupClassRelation)
        except ProjectClass.DoesNotExist:
            groupClassRelation = None

        if groupClassRelation == None and obj.classRelation != None:
            groupClassRelation = obj.classRelation

        return groupClassRelation.path.startswith("8 08")

    def project_programme_belongs_to_808_main_class(self, obj):
        project = getattr(obj, "project", None)
        project_class = getattr(project, "projectClass", None)
        return bool(project_class and (project_class.path or "").startswith("8 08"))

class IsPlannerOfProjectAreas(BaseProjectAreaPermissions):
    def user_in_project_area_planner_group(self, request):
        if (
            "sg_kymp_sso_io_projektialueiden_ohjelmoijat"
            in request.user.ad_groups.all().values_list("name", flat=True)
        ):
            return True

    def has_permission(self, request, view):
        if user_in_restricted_programmer_group(request):
            return False
        if (
            request.user.is_authenticated
            and self.user_in_project_area_planner_group(request=request)
            and request.method in SAFE_METHODS
            and view.action
            in [
                *DJANGO_BASE_READ_ONLY_ACTIONS,
                *DJANGO_BASE_UPDATE_ONLY_ACTIONS,
                *DJANGO_BASE_CREATE_ONLY_ACTIONS,
                *DJANGO_BASE_DELETE_ONLY_ACTIONS,
                *PROJECT_CLASS_ALL_GET_ACTIONS,
                *PROJECT_LOCATION_ALL_GET_ACTIONS,
                *PROJECT_GROUP_ALL_ACTIONS,
                *PROJECT_ALL_ACTIONS,
                *PROJECT_PW_LINK_GET_ACTIONS,
                *PROJECT_FINANCES_ALL_GET_ACTIONS,
                *SAP_COST_ALL_GET_ACTIONS,
                *PROJECT_NOTE_ALL_ACTIONS,
                *PROJECT_HISTORY_GET_ACTIONS,
                *PROJECT_PROGRAMME_GET_ACTIONS,
                *PROJECT_PROGRAMME_POST_ACTIONS,
            ]
        ):
            return True

        return False

    def has_object_permission(self, request, view, obj):
        if user_in_restricted_programmer_group(request):
            return False
        _type = obj._meta.model.__name__

        if _type == "ProjectProgramme":
            if request.method in permissions.SAFE_METHODS:
                return True
            return self.project_programme_belongs_to_808_main_class(obj)

        if view.action in [
            *DJANGO_BASE_READ_ONLY_ACTIONS,
            *DJANGO_BASE_UPDATE_ONLY_ACTIONS,
            *DJANGO_BASE_CREATE_ONLY_ACTIONS,
            *DJANGO_BASE_DELETE_ONLY_ACTIONS,
            *PROJECT_ALL_ACTIONS,
            *PROJECT_NOTE_ALL_ACTIONS,
        ] and _type in ["Project", "ProjectGroup", "Note"]:
            if (
                (_type == "Project" and self.project_belongs_to_808_main_class(obj, request))
                or (_type == "ProjectGroup" and self.group_belongs_to_808_main_class(obj, request))
            ):
                return True

            elif _type == "Note":
                return True

            elif _type == "Project" and view.action not in [*DJANGO_BASE_DELETE_OR_CREATE_ACTIONS] and not any(
                [
                    item
                    for item in request.data.keys()
                    if item
                    in LIST_OF_DENIED_FIELDS_FOR_PROJECT_MANAGER
                ]):
                    return True
        return False

ADMIN_AD_GROUP = "sg_kymp_sso_io_admin"


class IsAdmin(permissions.BasePermission):
    def user_in_test_group(self, request):
        if ADMIN_AD_GROUP in request.user.ad_groups.all().values_list(
            "name", flat=True
        ):
            return True

    def has_permission(self, request, view):
        if (
            request.user.is_authenticated
            and self.user_in_test_group(request=request)
            and request.method in SAFE_METHODS
            and view.action
            in [
                *DJANGO_BASE_READ_ONLY_ACTIONS,
                *DJANGO_BASE_UPDATE_ONLY_ACTIONS,
                *DJANGO_BASE_REORDER_ONLY_ACTIONS,
                *DJANGO_BASE_CREATE_ONLY_ACTIONS,
                *DJANGO_BASE_DELETE_ONLY_ACTIONS,
                *PROJECT_CLASS_ALL_ACTIONS,
                *PROJECT_LOCATION_ALL_ACTIONS,
                *PROJECT_GROUP_ALL_ACTIONS,
                *PROJECT_FINANCES_ALL_ACTIONS,
                *PROJECT_ALL_ACTIONS,
                *PROJECT_PW_LINK_GET_ACTIONS,
                *SAP_COST_ALL_ACTIONS,
                *PROJECT_NOTE_ALL_ACTIONS,
                *PROJECT_FORCED_TO_FRAME_PATCH,
                *CONSTRUCTION_HANDOVER_GET_ACTIONS,
                *PROJECT_HISTORY_GET_ACTIONS,
                *CONSTRUCTION_HANDOVER_POST_ACTIONS,
                *CONSTRUCTION_HANDOVER_ATTACHMENT_WRITE_ACTIONS,
                *PROJECT_PROGRAMME_GET_ACTIONS,
                *PROJECT_PROGRAMME_POST_ACTIONS,
            ]
        ):
            return True
        return False

    def has_object_permission(self, request, view, obj):
        _type = obj._meta.model.__name__
        return True


class IsPersonalDataRetentionAdmin(permissions.BasePermission):
    """
    Admins only, for every HTTP method. IsAdmin is read-only, but confirming
    a personal data removal is a write.
    """

    def has_permission(self, request, view):
        return bool(
            request.user.is_authenticated
            and request.user.ad_groups.filter(name=ADMIN_AD_GROUP).exists()
        )


class IsClassProgrammer(permissions.BasePermission):
    """
    Permission class for restricted class programmers (IO-756).

    Allows programmers to edit only projects in their specifically assigned classes.
    Similar to IsPlannerOfProjectAreas but with individual class-level restrictions.

    Users must be in the restricted programmer AD group and have a ProjectProgrammer
    assignment to edit projects. They can only edit projects where the projectClass
    matches their assignment.

    Coordinators and admins bypass these restrictions.
    """

    def user_in_restricted_programmer_group(self, request):
        """Check if user is in restricted programmer AD group"""
        return user_in_restricted_programmer_group(request)

    def user_is_coordinator_or_admin(self, request):
        """Check if user is coordinator or admin (bypass restrictions)"""
        return request.user.ad_groups.filter(name__in=RESTRICTION_BYPASS_GROUPS).exists()

    def get_user_class_scope_ids(self, request):
        """Ids of the classes this user may edit, sub classes included."""
        return get_restricted_user_class_scope_ids(request.user)

    def has_permission(self, request, view):
        """Check if user has permission for the action"""
        # Only apply to authenticated users
        if not request.user.is_authenticated:
            return False

        # Coordinators and admins bypass restrictions (let other classes handle)
        if self.user_is_coordinator_or_admin(request):
            return False

        # Only apply to restricted programmer group
        if not self.user_in_restricted_programmer_group(request):
            return False

        # DRF runs no object-level check on create, so scope it here.
        if view.action in DJANGO_BASE_CREATE_ONLY_ACTIONS:
            return self._can_create(request, view)

        # Allow read actions
        if view.action in [
            *DJANGO_BASE_READ_ONLY_ACTIONS,
            *PROJECT_ALL_GET_ACTIONS,
            *PROJECT_PW_LINK_GET_ACTIONS,
            *PROJECT_CLASS_ALL_GET_ACTIONS,
            *PROJECT_LOCATION_ALL_GET_ACTIONS,
            *PROJECT_FINANCES_ALL_GET_ACTIONS,
            *PROJECT_GROUP_ALL_GET_ACTIONS,
            *SAP_COST_ALL_GET_ACTIONS,
            *PROJECT_NOTE_ALL_GET_ACTIONS,
            *PROJECT_HISTORY_GET_ACTIONS,
            *PROJECT_PROGRAMME_GET_ACTIONS,
        ]:
            return True

        # Allow edit actions (will be checked at object level, except
        # patch_bulk_projects which is enforced inside the view).
        if view.action in [
            *DJANGO_BASE_UPDATE_ONLY_ACTIONS,
            *PROJECT_NOTE_ALL_ACTIONS,
            "patch_bulk_projects",
            *PROJECT_PROGRAMME_POST_ACTIONS,
        ]:
            return True

        return False

    def _get_target_class_id_for_restricted_edit(self, obj):
        """Resolve the project class id for restricted programmer object checks."""
        _type = obj._meta.model.__name__
        if _type == "Project":
            return obj.projectClass_id
        if _type in ("ProjectProgramme", "Note"):
            target_project = getattr(obj, "project", None)
            return target_project.projectClass_id if target_project else None
        if _type == "ProjectGroup":
            return obj.classRelation_id
        return None

    def _can_create(self, request, view):
        """Restricted programmers may only create projects and notes inside
        their assigned classes. Project programme creation is decided by
        ProjectProgrammeViewSet itself."""
        basename = getattr(view, "basename", None)
        if basename == "projectProgrammes":
            return True
        if not isinstance(request.data, Mapping):
            return False
        if basename == "projects":
            target_class_id = request.data.get("projectClass")
        elif basename == "notes":
            target_class_id = project_class_id_by_project_id(request.data.get("project"))
        else:
            return False

        return class_id_in_scope(target_class_id, self.get_user_class_scope_ids(request))

    def has_object_permission(self, request, view, obj):
        """Check if user has permission for this specific object"""
        if self.user_is_coordinator_or_admin(request):
            return True

        # Restricted programmers may read everything, including custom read
        # actions such as history and note images. (permissions.SAFE_METHODS is
        # DRF's GET/HEAD/OPTIONS, not this module's SAFE_METHODS.)
        if (
            view.action in DJANGO_BASE_READ_ONLY_ACTIONS
            or request.method in permissions.SAFE_METHODS
        ):
            return True

        target_class_id = self._get_target_class_id_for_restricted_edit(obj)
        if not target_class_id:
            return False

        scope_ids = self.get_user_class_scope_ids(request)
        if not class_id_in_scope(target_class_id, scope_ids):
            return False

        return self._edit_stays_in_scope(request, obj, scope_ids)

    def _edit_stays_in_scope(self, request, obj, scope_ids):
        """An in-scope object must not be moved, or pull other projects, out
        of the user's classes."""
        data = request.data if isinstance(request.data, Mapping) else {}

        def in_scope(class_id):
            return class_id_in_scope(class_id, scope_ids)

        _type = obj._meta.model.__name__
        if _type == "Project" and "projectClass" in data:
            return in_scope(data.get("projectClass"))
        if _type == "Note" and "project" in data:
            return in_scope(project_class_id_by_project_id(data.get("project")))
        if _type == "ProjectGroup":
            if "classRelation" in data and not in_scope(data.get("classRelation")):
                return False
            if "projects" in data:
                project_ids = data.get("projects")
                if not isinstance(project_ids, list):
                    return False
                return all(
                    in_scope(project_class_id_by_project_id(project_id))
                    for project_id in project_ids
                )
        return True


class IsConstructionManagementLead(permissions.BasePermission):
    """Permission class for construction management leads (Rakennuttamisen esihenkilöt)."""

    CONSTRUCTION_HANDOVER_BASENAME = "constructionHandovers"

    def user_in_construction_management_lead_group(self, request):
        if (
            "sg_kymp_sso_io_rakennuttamisen_esihenkilot"
            in request.user.ad_groups.all().values_list("name", flat=True)
        ):
            return True
        else:
            return False

    def _is_construction_handover_view(self, view):
        return getattr(view, "basename", None) == self.CONSTRUCTION_HANDOVER_BASENAME

    def has_permission(self, request, view):
        if not request.user.is_authenticated:
            return False

        if not self.user_in_construction_management_lead_group(request=request):
            return False

        if request.method not in SAFE_METHODS:
            return False

        # Allow read rights for all resources this role can view.
        if request.method == GET and view.action in [
            *DJANGO_BASE_READ_ONLY_ACTIONS,
            *PROJECT_CLASS_ALL_GET_ACTIONS,
            *PROJECT_LOCATION_ALL_GET_ACTIONS,
            *PROJECT_GROUP_ALL_GET_ACTIONS,
            *PROJECT_FINANCES_ALL_GET_ACTIONS,
            *PROJECT_ALL_GET_ACTIONS,
            *SAP_COST_ALL_GET_ACTIONS,
            *CONSTRUCTION_HANDOVER_GET_ACTIONS,
            *PROJECT_PROGRAMME_GET_ACTIONS,
        ]:
            return True

        # Strict write rights: only update/transition actions on construction handovers.
        if self._is_construction_handover_view(view) and view.action in [
            *DJANGO_BASE_UPDATE_ONLY_ACTIONS,
            *CONSTRUCTION_HANDOVER_POST_ACTIONS,
        ]:
            return True

        return False

    def has_object_permission(self, request, view, obj):
        if request.method == GET:
            return True

        if self._is_construction_handover_view(view):
            return True

        return False
