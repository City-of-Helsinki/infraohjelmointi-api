import logging
import time

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connections

from infraohjelmointi_api.management.commands.refresh_pw_folder_links import RefreshFailed, RefreshIncomplete
from infraohjelmointi_api.services.ProjectWiseService import env

logger = logging.getLogger("infraohjelmointi_api")

LOCK_ID = 0x5057464F4C444552
REFRESH_INTERVAL_SECONDS = 24 * 60 * 60
FAILED_REFRESH_RETRY_SECONDS = 15 * 60
INCOMPLETE_REFRESH_RETRY_SECONDS = 60
RETRY_QUEUE_CHECK_SECONDS = 60
LOCK_RETRY_SECONDS = 60


class Command(BaseCommand):
    help = "Run the ProjectWise folder refresh periodically on one replica."

    def run_refresh(self, retry_only=False):
        try:
            if not env("PW_USERNAME", default="").strip() or not env("PW_PASSWORD", default="").strip():
                raise CommandError("ProjectWise credentials are missing or empty")
            call_command("refresh_pw_folder_links", retry_only=retry_only)
        except RefreshIncomplete:
            return INCOMPLETE_REFRESH_RETRY_SECONDS
        except RefreshFailed as error:
            logger.warning("ProjectWise folder refresh failed; failed IDs are queued for retry")
            if error.complete and not retry_only:
                return REFRESH_INTERVAL_SECONDS
            return FAILED_REFRESH_RETRY_SECONDS
        except Exception:
            logger.exception("ProjectWise folder refresh failed; will retry")
            return FAILED_REFRESH_RETRY_SECONDS
        finally:
            connections["default"].close()
        return RETRY_QUEUE_CHECK_SECONDS if retry_only else REFRESH_INTERVAL_SECONDS

    def handle(self, *args, **options):
        lock_connection = connections["default"].copy()
        if lock_connection.vendor != "postgresql":
            raise CommandError("ProjectWise folder scheduling requires PostgreSQL")

        while True:
            try:
                with lock_connection.cursor() as cursor:
                    cursor.execute("SELECT pg_try_advisory_lock(%s)", [LOCK_ID])
                    acquired = cursor.fetchone()[0]
                if not acquired:
                    lock_connection.close()
                    time.sleep(LOCK_RETRY_SECONDS)
                    continue

                next_refresh = 0
                next_retry = time.monotonic() + RETRY_QUEUE_CHECK_SECONDS
                while True:
                    with lock_connection.cursor() as cursor:
                        cursor.execute("SELECT 1")
                    if time.monotonic() >= next_refresh:
                        delay = self.run_refresh()
                        next_refresh = time.monotonic() + delay
                    if time.monotonic() >= next_retry:
                        delay = self.run_refresh(retry_only=True)
                        next_retry = time.monotonic() + delay
                    time.sleep(max(0, min(next_refresh, next_retry) - time.monotonic()))
            except Exception:
                logger.exception("ProjectWise folder scheduler failed; will retry")
                lock_connection.close()
                time.sleep(LOCK_RETRY_SECONDS)
            finally:
                lock_connection.close()