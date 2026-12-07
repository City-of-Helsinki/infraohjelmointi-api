import logging

import requests
from django.core.management.base import BaseCommand, CommandError

from infraohjelmointi_api.models import Project
from infraohjelmointi_api.services import ProjectWiseService
from infraohjelmointi_api.services.ProjectWiseService import PWProjectNotFoundError, PWProjectResponseError
from infraohjelmointi_api.services.pw_folder_cache import valid_pw_instance_id

logger = logging.getLogger("infraohjelmointi_api")


class Command(BaseCommand):
    help = "Refresh ProjectWise folder identifiers for the external API."

    def _get_instance_id(self, service, hkr_id):
        pw_project = service.get_project_from_pw(hkr_id, timeout=service.PW_NAME_LOOKUP_TIMEOUT_SECONDS)
        instance_id = pw_project.get("instanceId") if isinstance(pw_project, dict) else None
        if not valid_pw_instance_id(instance_id):
            raise PWProjectResponseError("PW project has no valid folder instanceId")
        return instance_id

    def _update_snapshot(self, hkr_id, snapshot, instance_id):
        snapshot_ids = {project_id for project_id, _ in snapshot}
        has_conflict = Project.objects.filter(hkrId=hkr_id).exclude(pk__in=snapshot_ids).exists()
        skipped = 0
        for project_id, previous_id in snapshot:
            changed = Project.objects.filter(pk=project_id, hkrId=hkr_id, pwInstanceId=previous_id).update(
                pwInstanceId=instance_id
            )
            if not changed:
                skipped += 1
                has_conflict = True
        return has_conflict, skipped

    def handle(self, *args, **options):
        hkr_ids = Project.objects.exclude(hkrId__isnull=True).order_by("hkrId").values_list("hkrId", flat=True).distinct()
        service = ProjectWiseService()
        updated = missing = failed = conflicted = skipped = 0
        for hkr_id in hkr_ids.iterator():
            snapshot = list(Project.objects.filter(hkrId=hkr_id).values_list("pk", "pwInstanceId"))
            if not snapshot:
                continue
            try:
                instance_id = self._get_instance_id(service, hkr_id)
            except PWProjectNotFoundError:
                instance_id = ""
            except (PWProjectResponseError, requests.RequestException) as exc:
                failed += 1
                logger.warning("ProjectWise folder refresh failed for HKR %s: %s", hkr_id, exc)
                continue

            has_conflict, skipped_count = self._update_snapshot(hkr_id, snapshot, instance_id)
            skipped += skipped_count
            if has_conflict:
                conflicted += 1
            elif not instance_id:
                missing += 1
            else:
                updated += 1

        self.stdout.write(f"updated={updated} missing={missing} failed={failed} conflicted={conflicted} skipped={skipped}")
        if failed or conflicted:
            raise CommandError("ProjectWise folder refresh failed or conflicted; rerun the command")