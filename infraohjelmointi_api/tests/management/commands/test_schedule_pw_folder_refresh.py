from unittest.mock import MagicMock, patch

from django.core.management.base import CommandError
from django.db import connections
from django.test import SimpleTestCase, TransactionTestCase

from infraohjelmointi_api.management.commands.refresh_pw_folder_links import RefreshFailed, RefreshIncomplete
from infraohjelmointi_api.management.commands.schedule_pw_folder_refresh import (
    Command,
    FAILED_REFRESH_RETRY_SECONDS,
    INCOMPLETE_REFRESH_RETRY_SECONDS,
    LOCK_RETRY_SECONDS,
    REFRESH_INTERVAL_SECONDS,
    RETRY_QUEUE_CHECK_SECONDS,
)


class SchedulePwFolderRefreshTestCase(SimpleTestCase):
    @patch.dict("os.environ", {"PW_USERNAME": "user", "PW_PASSWORD": "password"})
    @patch("infraohjelmointi_api.management.commands.schedule_pw_folder_refresh.call_command")
    @patch("infraohjelmointi_api.management.commands.schedule_pw_folder_refresh.connections")
    def test_leader_continues_incomplete_refresh(self, mock_connections, mock_call_command):
        mock_call_command.side_effect = [RefreshIncomplete("more projects"), None]
        command = Command()
        self.assertEqual(command.run_refresh(), INCOMPLETE_REFRESH_RETRY_SECONDS)
        self.assertEqual(command.run_refresh(), REFRESH_INTERVAL_SECONDS)

        self.assertEqual(mock_call_command.call_count, 2)
        self.assertEqual(mock_connections.__getitem__.return_value.close.call_count, 2)

    @patch.dict("os.environ", {"PW_USERNAME": "user", "PW_PASSWORD": "password"})
    @patch("infraohjelmointi_api.management.commands.schedule_pw_folder_refresh.call_command")
    @patch("infraohjelmointi_api.management.commands.schedule_pw_folder_refresh.connections")
    def test_leader_retries_failed_refresh(self, mock_connections, mock_call_command):
        mock_call_command.side_effect = [CommandError("missing credentials"), None]
        command = Command()
        with self.assertLogs("infraohjelmointi_api", level="ERROR"):
            self.assertEqual(command.run_refresh(), FAILED_REFRESH_RETRY_SECONDS)
        self.assertEqual(command.run_refresh(), REFRESH_INTERVAL_SECONDS)

        self.assertEqual(mock_call_command.call_count, 2)
        self.assertEqual(mock_connections.__getitem__.return_value.close.call_count, 2)

    @patch.dict("os.environ", {"PW_USERNAME": "", "PW_PASSWORD": ""})
    @patch("infraohjelmointi_api.management.commands.schedule_pw_folder_refresh.call_command")
    @patch("infraohjelmointi_api.management.commands.schedule_pw_folder_refresh.connections")
    def test_missing_credentials_are_logged_and_retried(self, mock_connections, mock_call_command):
        with self.assertLogs("infraohjelmointi_api", level="ERROR") as captured:
            self.assertEqual(Command().run_refresh(), FAILED_REFRESH_RETRY_SECONDS)

        self.assertIn("ProjectWise credentials are missing or empty", captured.output[0])
        mock_call_command.assert_not_called()
        mock_connections.__getitem__.return_value.close.assert_called_once()

    @patch.dict("os.environ", {"PW_USERNAME": "user", "PW_PASSWORD": "password"})
    @patch("infraohjelmointi_api.management.commands.schedule_pw_folder_refresh.call_command")
    @patch("infraohjelmointi_api.management.commands.schedule_pw_folder_refresh.connections")
    def test_failed_batches_use_failure_backoff(self, mock_connections, mock_call_command):
        for complete, retry_only in ((False, False), (False, True), (True, True)):
            with self.subTest(complete=complete, retry_only=retry_only):
                mock_call_command.side_effect = RefreshFailed(complete=complete)
                with self.assertLogs("infraohjelmointi_api", level="WARNING"):
                    delay = Command().run_refresh(retry_only=retry_only)
                self.assertEqual(delay, FAILED_REFRESH_RETRY_SECONDS)
                mock_call_command.assert_called_with("refresh_pw_folder_links", retry_only=retry_only)
        self.assertEqual(mock_connections.__getitem__.return_value.close.call_count, 3)

    @patch("infraohjelmointi_api.management.commands.schedule_pw_folder_refresh.connections")
    def test_rejects_non_postgresql_database(self, mock_connections):
        connection = MagicMock(vendor="sqlite")
        mock_connections.__getitem__.return_value.copy.return_value = connection
        with self.assertRaisesMessage(CommandError, "ProjectWise folder scheduling requires PostgreSQL"):
            Command().handle()
        connection.cursor.assert_not_called()

    @patch.dict("os.environ", {"PW_USERNAME": "user", "PW_PASSWORD": "password"})
    @patch("infraohjelmointi_api.management.commands.schedule_pw_folder_refresh.time.monotonic")
    @patch("infraohjelmointi_api.management.commands.schedule_pw_folder_refresh.time.sleep")
    @patch("infraohjelmointi_api.management.commands.schedule_pw_folder_refresh.call_command")
    @patch("infraohjelmointi_api.management.commands.schedule_pw_folder_refresh.connections")
    def test_retry_queue_runs_during_daily_scan_wait(self, mock_connections, mock_call_command, mock_sleep, mock_clock):
        connection = MagicMock(vendor="postgresql")
        mock_connections.__getitem__.return_value.copy.return_value = connection
        connection.cursor.return_value.__enter__.return_value.fetchone.return_value = [True]
        mock_call_command.side_effect = [RefreshFailed(complete=True), None]
        clock = [0]
        mock_clock.side_effect = lambda: clock[0]

        def sleep(delay):
            if clock[0]:
                raise KeyboardInterrupt
            clock[0] += delay

        mock_sleep.side_effect = sleep
        with self.assertLogs("infraohjelmointi_api", level="WARNING"):
            with self.assertRaises(KeyboardInterrupt):
                Command().handle()

        self.assertEqual(clock[0], RETRY_QUEUE_CHECK_SECONDS)
        self.assertEqual(mock_call_command.call_args_list[0].kwargs, {"retry_only": False})
        self.assertEqual(mock_call_command.call_args_list[1].kwargs, {"retry_only": True})
        self.assertEqual(mock_connections.__getitem__.return_value.close.call_count, 2)

    @patch("infraohjelmointi_api.management.commands.schedule_pw_folder_refresh.time.sleep")
    @patch("infraohjelmointi_api.management.commands.schedule_pw_folder_refresh.call_command")
    @patch("infraohjelmointi_api.management.commands.schedule_pw_folder_refresh.connections")
    def test_other_replica_waits(self, mock_connections, mock_call_command, mock_sleep):
        connection = MagicMock(vendor="postgresql")
        mock_connections.__getitem__.return_value.copy.return_value = connection
        connection.cursor.return_value.__enter__.return_value.fetchone.return_value = [False]
        mock_sleep.side_effect = KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            Command().handle()

        mock_call_command.assert_not_called()
        mock_sleep.assert_called_once_with(LOCK_RETRY_SECONDS)
        connection.close.assert_called()

    @patch("infraohjelmointi_api.management.commands.schedule_pw_folder_refresh.time.monotonic", return_value=0)
    @patch("infraohjelmointi_api.management.commands.schedule_pw_folder_refresh.time.sleep")
    @patch("infraohjelmointi_api.management.commands.schedule_pw_folder_refresh.call_command")
    @patch("infraohjelmointi_api.management.commands.schedule_pw_folder_refresh.connections")
    @patch.dict("os.environ", {"PW_USERNAME": "user", "PW_PASSWORD": "password"})
    def test_waiting_replica_acquires_lock_after_leader_leaves(self, mock_connections, mock_call_command, mock_sleep, mock_clock):
        connection = MagicMock(vendor="postgresql")
        mock_connections.__getitem__.return_value.copy.return_value = connection
        connection.cursor.return_value.__enter__.return_value.fetchone.side_effect = [[False], [True]]
        mock_sleep.side_effect = [None, KeyboardInterrupt]

        with self.assertRaises(KeyboardInterrupt):
            Command().handle()

        self.assertEqual(mock_sleep.call_args_list[0].args, (LOCK_RETRY_SECONDS,))
        mock_call_command.assert_called_once_with("refresh_pw_folder_links", retry_only=False)
        connection.close.assert_called()

    @patch("infraohjelmointi_api.management.commands.schedule_pw_folder_refresh.time.sleep", side_effect=KeyboardInterrupt)
    @patch("infraohjelmointi_api.management.commands.schedule_pw_folder_refresh.connections")
    def test_lock_connection_failure_is_logged_and_retried(self, mock_connections, mock_sleep):
        connection = MagicMock(vendor="postgresql")
        mock_connections.__getitem__.return_value.copy.return_value = connection
        connection.cursor.side_effect = RuntimeError("database unavailable")

        with self.assertLogs("infraohjelmointi_api", level="ERROR") as captured:
            with self.assertRaises(KeyboardInterrupt):
                Command().handle()

        self.assertIn("ProjectWise folder scheduler failed", captured.output[0])
        mock_sleep.assert_called_once_with(LOCK_RETRY_SECONDS)
        self.assertGreaterEqual(connection.close.call_count, 1)


class SchedulePwFolderRefreshDatabaseTestCase(TransactionTestCase):
    @patch.dict("os.environ", {"PW_USERNAME": "user", "PW_PASSWORD": "password"})
    @patch("infraohjelmointi_api.management.commands.schedule_pw_folder_refresh.call_command")
    def test_refresh_reconnects_after_database_connection_is_terminated(self, mock_call_command):
        def terminate_connection(*args, **kwargs):
            with connections["default"].cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                backend_pid = cursor.fetchone()[0]
            other = connections["default"].copy()
            try:
                with other.cursor() as cursor:
                    cursor.execute("SELECT pg_terminate_backend(%s)", [backend_pid])
            finally:
                other.close()
            with connections["default"].cursor() as cursor:
                cursor.execute("SELECT 1")

        def check_connection(*args, **kwargs):
            with connections["default"].cursor() as cursor:
                cursor.execute("SELECT 1")
                self.assertEqual(cursor.fetchone()[0], 1)

        mock_call_command.side_effect = terminate_connection
        command = Command()
        with self.assertLogs("infraohjelmointi_api", level="ERROR"):
            self.assertEqual(command.run_refresh(), FAILED_REFRESH_RETRY_SECONDS)
        self.assertIsNone(connections["default"].connection)
        mock_call_command.side_effect = check_connection
        self.assertEqual(command.run_refresh(), REFRESH_INTERVAL_SECONDS)