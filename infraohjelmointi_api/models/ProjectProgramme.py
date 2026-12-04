import uuid
from django.db import models, router, transaction
from .ProjectProgrammeBase import ProjectProgrammeBase
from .Project import Project


class ProjectProgramme(ProjectProgrammeBase):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.OneToOneField(
        Project, on_delete=models.CASCADE, related_name="projectProgramme"
    )
    briefProjectProgramme = models.BooleanField(default=True, blank=True, null=True)

    history_fields = [
        "status",
        "briefProjectProgramme",
        "_history_user",
    ]

    @classmethod
    def sync_project_status(cls, project_id, using):
        programme = (
            cls.objects.using(using).filter(project_id=project_id)
            .values("status", "briefProjectProgramme").first()
        )
        project_status = Project.ProgrammeStatus.NOT_STARTED
        if programme:
            if programme["status"] == "COMPLETE":
                project_status = Project.ProgrammeStatus.READY
            elif programme["briefProjectProgramme"] is False:
                project_status = Project.ProgrammeStatus.IN_PROGRESS
        Project.objects.using(using).filter(pk=project_id).update(
            projectProgrammeStatus=project_status
        )

    def save(self, *args, **kwargs):
        using = kwargs.get("using") or router.db_for_write(type(self), instance=self)
        with transaction.atomic(using=using):
            project_ids = {self.project_id}
            if not self._state.adding:
                previous_project_id = (
                    type(self).objects.using(using).select_for_update().filter(pk=self.pk)
                    .values_list("project_id", flat=True).first()
                )
                if previous_project_id:
                    project_ids.add(previous_project_id)
            list(
                Project.objects.using(using).select_for_update()
                .filter(pk__in=project_ids).order_by("pk")
                .values_list("pk", flat=True)
            )
            super().save(*args, **kwargs)
            for project_id in project_ids:
                self.sync_project_status(project_id, using)
