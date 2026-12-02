import logging
import time
from datetime import timedelta
import requests
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.utils import timezone

from infraohjelmointi_api.models import Project, ProjectWiseFolder, ProjectWiseFolderRefreshRetry, ProjectWiseFolderRefreshState
from infraohjelmointi_api.services import ProjectWiseService
from infraohjelmointi_api.services.ProjectWiseService import (
    PWProjectNotFoundError,
    PWProjectResponseError,
)

logger = logging.getLogger("infraohjelmointi_api")
PW_FOLDER_LOOKUP_TIMEOUT_SECONDS = 5
RETRY_BACKOFF_SECONDS = 15 * 60
REFRESH_LOCK_ID = 0x5057465245465245


class RefreshIncomplete(CommandError):
    pass


class RefreshFailed(CommandError):
    def __init__(self, complete):
        super().__init__("ProjectWise folder refresh failed; failed IDs are queued for retry")
        self.complete = complete


class Command(BaseCommand):
    help = "Refresh ProjectWise folder identifiers for the external API."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=100)
        parser.add_argument("--time-budget", type=float, default=300)
        parser.add_argument("--max-consecutive-failures", type=int, default=5)
        parser.add_argument("--retry-only", action="store_true")

    def handle(self, *args, **options):
        if any(options[name] <= 0 for name in ("limit", "time_budget", "max_consecutive_failures")):
            raise CommandError("Refresh limits must be positive")
        if connection.vendor != "postgresql":
            raise CommandError("ProjectWise folder refresh requires PostgreSQL")
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_lock(%s)", [REFRESH_LOCK_ID])
            acquired = cursor.fetchone()[0]
        if not acquired:
            raise CommandError("Another ProjectWise folder refresh is running")
        try:
            self.refresh(options)
        finally:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(%s)", [REFRESH_LOCK_ID])

    def refresh(self, options):
        deadline = time.monotonic() + options["time_budget"]
        state, batch, active_ids, queued_ids, service = self._prepare_batch(options)
        stats = self._process_batch(options, deadline, state, batch, active_ids, queued_ids, service)
        self._complete_refresh(options, state, stats)

    def _process_batch(self, options, deadline, state, batch, active_ids, queued_ids, service):
        stats = {"updated": 0, "missing": 0, "failed": 0, "consecutive_failures": 0, "checked": 0}
        for hkr_id in batch[:options["limit"]]:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            result = self._refresh_one(
                hkr_id, service, active_ids, queued_ids,
                min(PW_FOLDER_LOOKUP_TIMEOUT_SECONDS, remaining),
            )
            self._record_result(result, hkr_id, state, stats)
            if stats["consecutive_failures"] >= options["max_consecutive_failures"]:
                break
        stats["complete"] = stats["checked"] == len(batch)
        return stats

    @staticmethod
    def _record_result(result, hkr_id, state, stats):
        if result == "skipped":
            stats["checked"] += 1
            return
        if result == "failed":
            stats["failed"] += 1
            stats["consecutive_failures"] += 1
        else:
            stats["updated"] += result == "updated"
            stats["missing"] += result == "missing"
            stats["consecutive_failures"] = 0
        stats["checked"] += 1
        if state is not None:
            state.lastHkrId = hkr_id
            state.save(update_fields=["lastHkrId"])

    def _complete_refresh(self, options, state, stats):
        complete = stats["complete"]
        if complete and state is not None:
            state.lastHkrId = None
            state.save(update_fields=["lastHkrId"])
        if stats["checked"] or not options["retry_only"]:
            self.stdout.write(
                f"updated={stats['updated']} missing={stats['missing']} failed={stats['failed']} "
                f"checked={stats['checked']} complete={complete}"
            )
        if stats["failed"]:
            raise RefreshFailed(complete)
        if not complete:
            raise RefreshIncomplete("ProjectWise folder refresh is incomplete; the next run will resume")

    def _prepare_batch(self, options):
        state = None
        if options["retry_only"]:
            hkr_ids = ProjectWiseFolderRefreshRetry.objects.filter(
                retryAfter__lte=timezone.now()
            ).order_by("retryAfter", "hkrId").values_list("hkrId", flat=True)
        else:
            state, _ = ProjectWiseFolderRefreshState.objects.get_or_create(pk=1)
            hkr_ids = (
                Project.objects.exclude(hkrId__isnull=True)
                .order_by("hkrId")
                .values_list("hkrId", flat=True)
                .distinct()
            )
            if state.lastHkrId is not None:
                hkr_ids = hkr_ids.filter(hkrId__gt=state.lastHkrId)
        batch = list(hkr_ids[:options["limit"] + 1])
        active_ids = set(Project.objects.filter(hkrId__in=batch).values_list("hkrId", flat=True)) if state is None else None
        queued_ids = set(batch) if state is None else set(
            ProjectWiseFolderRefreshRetry.objects.filter(hkrId__in=batch).values_list("hkrId", flat=True)
        )
        service = ProjectWiseService() if batch else None
        return state, batch, active_ids, queued_ids, service

    def _refresh_one(self, hkr_id, service, active_ids, queued_ids, timeout):
        if active_ids is not None and hkr_id not in active_ids:
            ProjectWiseFolderRefreshRetry.objects.filter(hkrId=hkr_id).delete()
            return "skipped"
        try:
            pw_project = service.get_project_from_pw(hkr_id, timeout=timeout)
            instance_id = pw_project.get("instanceId")
            changed = self._save_folder(hkr_id, instance_id)
            if hkr_id in queued_ids:
                ProjectWiseFolderRefreshRetry.objects.filter(hkrId=hkr_id).delete()
            return "updated" if changed else "unchanged"
        except PWProjectNotFoundError:
            ProjectWiseFolder.objects.filter(hkrId=hkr_id).delete()
            if hkr_id in queued_ids:
                ProjectWiseFolderRefreshRetry.objects.filter(hkrId=hkr_id).delete()
            return "missing"
        except (PWProjectResponseError, requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as exc:
            ProjectWiseFolderRefreshRetry.objects.update_or_create(
                hkrId=hkr_id,
                defaults={"retryAfter": timezone.now() + timedelta(seconds=RETRY_BACKOFF_SECONDS)},
            )
            logger.warning("ProjectWise folder refresh failed for HKR %s: %s", hkr_id, exc)
            return "failed"

    @staticmethod
    def _save_folder(hkr_id, instance_id):
        if not isinstance(instance_id, str) or not instance_id.strip() or len(instance_id) > 256:
            raise PWProjectResponseError("PW project has no valid folder instanceId")
        folder, created = ProjectWiseFolder.objects.get_or_create(
            hkrId=hkr_id, defaults={"instanceId": instance_id}
        )
        changed = folder.instanceId != instance_id
        if not created and changed:
            folder.instanceId = instance_id
            folder.save(update_fields=["instanceId"])
        return created or changed
