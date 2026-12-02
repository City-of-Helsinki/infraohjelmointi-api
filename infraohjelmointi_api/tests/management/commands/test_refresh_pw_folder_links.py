from io import StringIO
from unittest.mock import patch

import requests
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, connections
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from infraohjelmointi_api.models import Project, ProjectWiseFolder, ProjectWiseFolderRefreshRetry, ProjectWiseFolderRefreshState
from infraohjelmointi_api.management.commands.refresh_pw_folder_links import REFRESH_LOCK_ID, RefreshIncomplete
from infraohjelmointi_api.services.ProjectWiseService import PWProjectNotFoundError


class RefreshPwFolderLinksTestCase(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="Project", description="-", hkrId=123)

    def test_rejects_nonpositive_refresh_limits(self):
        for option in ("limit", "time_budget", "max_consecutive_failures"):
            with self.subTest(option=option):
                with self.assertRaisesMessage(CommandError, "Refresh limits must be positive"):
                    call_command("refresh_pw_folder_links", **{option: 0})

    @patch("infraohjelmointi_api.management.commands.refresh_pw_folder_links.connection")
    def test_rejects_non_postgresql_database(self, mock_connection):
        mock_connection.vendor = "sqlite"
        with self.assertRaisesMessage(CommandError, "ProjectWise folder refresh requires PostgreSQL"):
            call_command("refresh_pw_folder_links")
        mock_connection.cursor.assert_not_called()

    @patch("infraohjelmointi_api.services.ProjectWiseService.ProjectWiseService.get_project_from_pw")
    def test_refresh_looks_up_each_hkr_once(self, mock_get):
        Project.objects.create(name="Other project", description="-", hkrId=123)
        Project.objects.create(name="Unlinked project", description="-")
        mock_get.return_value = {"instanceId": "folder-123"}
        output = StringIO()
        call_command("refresh_pw_folder_links", stdout=output)
        self.assertEqual(ProjectWiseFolder.objects.get(hkrId=123).instanceId, "folder-123")
        mock_get.assert_called_once_with(123, timeout=5)
        self.assertIn("updated=1 missing=0 failed=0", output.getvalue())

    @patch("infraohjelmointi_api.services.ProjectWiseService.ProjectWiseService.get_project_from_pw")
    def test_failure_retains_cache_and_not_found_clears_it(self, mock_get):
        ProjectWiseFolder.objects.create(hkrId=123, instanceId="folder-123")
        for error in (requests.Timeout("unavailable"), {"instanceId": None}):
            with self.subTest(error=error):
                if isinstance(error, Exception):
                    mock_get.side_effect = error
                else:
                    mock_get.side_effect = None
                    mock_get.return_value = error
                with self.assertRaises(CommandError):
                    call_command("refresh_pw_folder_links", stdout=StringIO())
                self.assertEqual(ProjectWiseFolder.objects.get(hkrId=123).instanceId, "folder-123")

        mock_get.side_effect = PWProjectNotFoundError("missing")
        call_command("refresh_pw_folder_links", stdout=StringIO())
        self.assertFalse(ProjectWiseFolder.objects.filter(hkrId=123).exists())

    @patch("infraohjelmointi_api.services.ProjectWiseService.ProjectWiseService.get_project_from_pw")
    def test_refresh_updates_existing_folder(self, mock_get):
        ProjectWiseFolder.objects.create(hkrId=123, instanceId="old-folder")
        mock_get.return_value = {"instanceId": "new-folder"}
        call_command("refresh_pw_folder_links", stdout=StringIO())
        self.assertEqual(ProjectWiseFolder.objects.get(hkrId=123).instanceId, "new-folder")

    @patch("infraohjelmointi_api.services.ProjectWiseService.ProjectWiseService.get_project_from_pw")
    def test_batches_resume_and_wrap(self, mock_get):
        Project.objects.create(name="Second", description="-", hkrId=456)
        mock_get.return_value = {"instanceId": "folder"}
        with self.assertRaises(RefreshIncomplete):
            call_command("refresh_pw_folder_links", limit=1, stdout=StringIO())
        self.assertEqual(ProjectWiseFolderRefreshState.objects.get(pk=1).lastHkrId, 123)
        call_command("refresh_pw_folder_links", limit=1, stdout=StringIO())
        self.assertEqual(mock_get.call_args.args, (456,))
        self.assertIsNone(ProjectWiseFolderRefreshState.objects.get(pk=1).lastHkrId)
        with self.assertRaises(CommandError):
            call_command("refresh_pw_folder_links", limit=1, stdout=StringIO())
        self.assertEqual(mock_get.call_args.args, (123,))

    @patch("infraohjelmointi_api.services.ProjectWiseService.ProjectWiseService.get_project_from_pw")
    def test_consecutive_failures_stop_and_resume(self, mock_get):
        for hkr_id in (456, 789):
            Project.objects.create(name=str(hkr_id), description="-", hkrId=hkr_id)
        mock_get.side_effect = requests.Timeout("unavailable")
        with self.assertRaises(CommandError):
            call_command("refresh_pw_folder_links", max_consecutive_failures=2, stdout=StringIO())
        self.assertEqual(mock_get.call_count, 2)
        self.assertEqual(ProjectWiseFolderRefreshState.objects.get(pk=1).lastHkrId, 456)

    @patch("infraohjelmointi_api.management.commands.refresh_pw_folder_links.time.monotonic")
    @patch("infraohjelmointi_api.services.ProjectWiseService.ProjectWiseService.get_project_from_pw")
    def test_time_budget_limits_requests(self, mock_get, mock_clock):
        Project.objects.create(name="Second", description="-", hkrId=456)
        mock_clock.side_effect = [0, 9, 10]
        mock_get.return_value = {"instanceId": "folder"}
        with self.assertRaises(CommandError):
            call_command("refresh_pw_folder_links", time_budget=10, stdout=StringIO())
        mock_get.assert_called_once_with(123, timeout=1)
        self.assertEqual(ProjectWiseFolderRefreshState.objects.get(pk=1).lastHkrId, 123)

    @patch("infraohjelmointi_api.services.ProjectWiseService.ProjectWiseService.get_project_from_pw")
    def test_unchanged_folder_is_not_written(self, mock_get):
        ProjectWiseFolder.objects.create(hkrId=123, instanceId="folder")
        mock_get.return_value = {"instanceId": "folder"}
        with CaptureQueriesContext(connection) as queries:
            call_command("refresh_pw_folder_links", stdout=StringIO())
        self.assertFalse(any(
            query["sql"].startswith("UPDATE") and '"infraohjelmointi_api_projectwisefolder"' in query["sql"]
            for query in queries
        ))
        self.assertFalse(any(
            query["sql"].startswith("DELETE") and '"infraohjelmointi_api_projectwisefolderrefreshretry"' in query["sql"]
            for query in queries
        ))

    @patch("infraohjelmointi_api.services.ProjectWiseService.ProjectWiseService.get_project_from_pw")
    def test_concurrent_command_is_skipped(self, mock_get):
        lock_connection = connections["default"].copy()
        try:
            with lock_connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_lock(%s)", [REFRESH_LOCK_ID])
            with self.assertRaisesMessage(CommandError, "Another ProjectWise folder refresh is running"):
                call_command("refresh_pw_folder_links", stdout=StringIO())
            mock_get.assert_not_called()
        finally:
            lock_connection.close()

    @patch("infraohjelmointi_api.services.ProjectWiseService.ProjectWiseService.get_project_from_pw")
    def test_not_found_resets_failure_count(self, mock_get):
        for hkr_id in (456, 789, 999):
            Project.objects.create(name=str(hkr_id), description="-", hkrId=hkr_id)
        mock_get.side_effect = [
            requests.Timeout("unavailable"), PWProjectNotFoundError("missing"),
            requests.Timeout("unavailable"), {"instanceId": "folder"},
        ]
        with self.assertRaises(CommandError):
            call_command("refresh_pw_folder_links", max_consecutive_failures=2, stdout=StringIO())
        self.assertEqual(mock_get.call_count, 4)

    @patch("infraohjelmointi_api.services.ProjectWiseService.ProjectWiseService.get_project_from_pw")
    def test_failed_id_retries_after_scan_completes(self, mock_get):
        Project.objects.create(name="Second", description="-", hkrId=456)
        mock_get.side_effect = [requests.Timeout("unavailable"), {"instanceId": "second"}]
        with self.assertRaises(CommandError):
            call_command("refresh_pw_folder_links", limit=1, stdout=StringIO())
        call_command("refresh_pw_folder_links", limit=1, stdout=StringIO())
        self.assertIsNone(ProjectWiseFolderRefreshState.objects.get(pk=1).lastHkrId)
        self.assertTrue(ProjectWiseFolderRefreshRetry.objects.filter(hkrId=123).exists())

        mock_get.reset_mock()
        call_command("refresh_pw_folder_links", retry_only=True, stdout=StringIO())
        mock_get.assert_not_called()
        ProjectWiseFolderRefreshRetry.objects.filter(hkrId=123).update(retryAfter=timezone.now())
        mock_get.side_effect = None
        mock_get.return_value = {"instanceId": "recovered"}
        call_command("refresh_pw_folder_links", retry_only=True, stdout=StringIO())
        self.assertEqual(ProjectWiseFolder.objects.get(hkrId=123).instanceId, "recovered")
        self.assertFalse(ProjectWiseFolderRefreshRetry.objects.exists())

    @patch("infraohjelmointi_api.services.ProjectWiseService.ProjectWiseService.get_project_from_pw")
    def test_failed_retry_is_deferred_and_does_not_change_scan_progress(self, mock_get):
        ProjectWiseFolderRefreshState.objects.create(pk=1, lastHkrId=456)
        ProjectWiseFolderRefreshRetry.objects.create(hkrId=123, retryAfter=timezone.now())
        mock_get.side_effect = requests.Timeout("unavailable")
        with self.assertRaises(CommandError):
            call_command("refresh_pw_folder_links", retry_only=True, stdout=StringIO())
        self.assertGreater(ProjectWiseFolderRefreshRetry.objects.get(hkrId=123).retryAfter, timezone.now())
        self.assertEqual(ProjectWiseFolderRefreshState.objects.get(pk=1).lastHkrId, 456)
        call_command("refresh_pw_folder_links", retry_only=True, stdout=StringIO())
        mock_get.assert_called_once()

    @patch("infraohjelmointi_api.services.ProjectWiseService.ProjectWiseService.get_project_from_pw")
    def test_retry_clears_missing_and_unlinked_projects(self, mock_get):
        ProjectWiseFolder.objects.create(hkrId=123, instanceId="old")
        ProjectWiseFolderRefreshRetry.objects.create(hkrId=123, retryAfter=timezone.now())
        ProjectWiseFolderRefreshRetry.objects.create(hkrId=456, retryAfter=timezone.now())
        mock_get.side_effect = PWProjectNotFoundError("missing")
        call_command("refresh_pw_folder_links", retry_only=True, stdout=StringIO())
        self.assertFalse(ProjectWiseFolderRefreshRetry.objects.exists())
        self.assertFalse(ProjectWiseFolder.objects.filter(hkrId=123).exists())
        mock_get.assert_called_once_with(123, timeout=5)

    @patch("infraohjelmointi_api.services.ProjectWiseService.ProjectWiseService.get_project_from_pw")
    def test_retry_batches_are_bounded(self, mock_get):
        Project.objects.create(name="Second", description="-", hkrId=456)
        for hkr_id in (123, 456):
            ProjectWiseFolderRefreshRetry.objects.create(hkrId=hkr_id, retryAfter=timezone.now())
        mock_get.return_value = {"instanceId": "folder"}
        with self.assertRaises(RefreshIncomplete):
            call_command("refresh_pw_folder_links", retry_only=True, limit=1, stdout=StringIO())
        self.assertEqual(mock_get.call_count, 1)
        call_command("refresh_pw_folder_links", retry_only=True, limit=1, stdout=StringIO())
        self.assertFalse(ProjectWiseFolderRefreshRetry.objects.exists())