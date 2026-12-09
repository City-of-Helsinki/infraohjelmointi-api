from io import StringIO
from unittest.mock import patch

import requests
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from infraohjelmointi_api.models import Project
from infraohjelmointi_api.services.ProjectWiseService import PWProjectNotFoundError, PWProjectResponseError


@patch("infraohjelmointi_api.management.commands.refresh_pw_folder_links.ProjectWiseService")
class RefreshPwFolderLinksTests(TestCase):
    def setUp(self):
        self.first = Project.objects.create(name="First", description="Description", hkrId=123)
        self.second = Project.objects.create(name="Second", description="Description", hkrId=123)
        Project.objects.filter(pk__in=[self.first.pk, self.second.pk]).update(pwInstanceId="old")

    def test_duplicates_use_one_lookup_and_update_both(self, service_class):
        service_class.return_value.get_project_from_pw.return_value = {"instanceId": "new"}
        output = StringIO()
        call_command("refresh_pw_folder_links", stdout=output)
        self.assertIn("updated=1 missing=0 failed=0 conflicted=0 skipped=0", output.getvalue())
        service_class.return_value.get_project_from_pw.assert_called_once()
        self.assertEqual(Project.objects.filter(hkrId=123, pwInstanceId="new").count(), 2)

    def test_missing_clears_and_errors_preserve(self, service_class):
        lookup = service_class.return_value.get_project_from_pw
        for error in (PWProjectResponseError("bad response"), requests.Timeout(), None):
            with self.subTest(error=error):
                lookup.side_effect = error
                lookup.return_value = {"instanceId": " "}
                with self.assertRaises(CommandError):
                    call_command("refresh_pw_folder_links", stdout=StringIO())
                self.assertEqual(Project.objects.filter(hkrId=123, pwInstanceId="old").count(), 2)
        lookup.side_effect = PWProjectNotFoundError("missing")
        output = StringIO()
        call_command("refresh_pw_folder_links", stdout=output)
        self.assertIn("missing=1", output.getvalue())
        self.assertEqual(Project.objects.filter(hkrId=123, pwInstanceId="").count(), 2)

    def test_failed_lookup_does_not_stop_later_projects(self, service_class):
        later = Project.objects.create(name="Later", description="Description", hkrId=456)
        service_class.return_value.get_project_from_pw.side_effect = [
            requests.Timeout("unavailable"), {"instanceId": "later-folder"}
        ]
        output = StringIO()

        with self.assertRaises(CommandError):
            call_command("refresh_pw_folder_links", stdout=output)

        self.assertIn("updated=1 missing=0 failed=1 conflicted=0 skipped=0", output.getvalue())
        self.assertEqual(Project.objects.filter(hkrId=123, pwInstanceId="old").count(), 2)
        later.refresh_from_db()
        self.assertEqual(later.pwInstanceId, "later-folder")

    def test_changed_cache_conflicts_and_rerun_succeeds(self, service_class):
        def lookup(hkr_id, timeout):
            Project.objects.filter(pk=self.first.pk).update(pwInstanceId="newer")
            return {"instanceId": "pw-folder"}
        service_class.return_value.get_project_from_pw.side_effect = lookup
        output = StringIO()
        with self.assertRaises(CommandError):
            call_command("refresh_pw_folder_links", stdout=output)
        self.first.refresh_from_db()
        self.assertEqual(self.first.pwInstanceId, "newer")
        self.assertIn("conflicted=1 skipped=1", output.getvalue())
        service_class.return_value.get_project_from_pw.side_effect = None
        service_class.return_value.get_project_from_pw.return_value = {"instanceId": "pw-folder"}
        call_command("refresh_pw_folder_links", stdout=StringIO())
        self.assertEqual(Project.objects.filter(hkrId=123, pwInstanceId="pw-folder").count(), 2)

    def test_projects_without_hkr_id_are_not_refreshed(self, service_class):
        Project.objects.all().update(hkrId=None)
        output = StringIO()

        call_command("refresh_pw_folder_links", stdout=output)

        self.assertIn("updated=0 missing=0 failed=0 conflicted=0 skipped=0", output.getvalue())
        service_class.return_value.get_project_from_pw.assert_not_called()

    def test_id_removed_before_its_snapshot_is_not_looked_up(self, service_class):
        later = Project.objects.create(name="Later", description="Description", hkrId=456)

        def lookup(hkr_id, timeout):
            Project.objects.filter(pk=later.pk).update(hkrId=None)
            return {"instanceId": "pw-folder"}

        service_class.return_value.get_project_from_pw.side_effect = lookup
        output = StringIO()
        call_command("refresh_pw_folder_links", stdout=output)

        service_class.return_value.get_project_from_pw.assert_called_once_with(123, timeout=service_class.return_value.PW_NAME_LOOKUP_TIMEOUT_SECONDS)
        self.assertIn("updated=1 missing=0 failed=0 conflicted=0 skipped=0", output.getvalue())
        self.assertEqual(Project.objects.filter(hkrId=123, pwInstanceId="pw-folder").count(), 2)
        later.refresh_from_db()
        self.assertIsNone(later.hkrId)
        self.assertEqual(later.pwInstanceId, "")

    def test_moved_project_is_skipped(self, service_class):
        def lookup(hkr_id, timeout):
            Project.objects.filter(pk=self.first.pk).update(hkrId=456, pwInstanceId="")
            return {"instanceId": "pw-folder"}
        service_class.return_value.get_project_from_pw.side_effect = lookup
        output = StringIO()
        with self.assertRaises(CommandError):
            call_command("refresh_pw_folder_links", stdout=output)
        self.first.refresh_from_db()
        self.assertEqual(self.first.pwInstanceId, "")
        self.assertIn("conflicted=1 skipped=1", output.getvalue())

    def test_new_matching_project_after_snapshot_is_left_for_rerun(self, service_class):
        def lookup(hkr_id, timeout):
            Project.objects.create(name="New", description="Description", hkrId=123)
            return {"instanceId": "pw-folder"}
        service_class.return_value.get_project_from_pw.side_effect = lookup
        with self.assertRaises(CommandError):
            call_command("refresh_pw_folder_links", stdout=StringIO())
        self.assertEqual(Project.objects.filter(hkrId=123, pwInstanceId="pw-folder").count(), 2)
        self.assertEqual(Project.objects.get(name="New").pwInstanceId, "")