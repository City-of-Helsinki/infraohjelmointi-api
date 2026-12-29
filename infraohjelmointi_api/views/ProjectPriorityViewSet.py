from infraohjelmointi_api.serializers.ProjectPrioritySerializer import ProjectPrioritySerializer

from .CachedLookupViewSet import CachedLookupViewSet
from rest_framework.exceptions import MethodNotAllowed


class ProjectPriorityViewSet(CachedLookupViewSet):
    """API endpoint for project priorities (cached)."""

    serializer_class = ProjectPrioritySerializer

    def create(self, request, *args, **kwargs):
        raise MethodNotAllowed(request.method)

    def destroy(self, request, *args, **kwargs):
        raise MethodNotAllowed(request.method)
