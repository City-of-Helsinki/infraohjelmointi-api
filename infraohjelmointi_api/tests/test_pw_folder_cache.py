from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from django.db import DatabaseError, IntegrityError, connection, connections, transaction
from django.db.models.signals import post_save, pre_save
from django.test import TestCase, TransactionTestCase
from unittest.mock import Mock, patch

from infraohjelmointi_api.models import Project
from infraohjelmointi_api.serializers import ProjectCreateSerializer, ProjectGetSerializer
from infraohjelmointi_api.serializers.ProjectWithFinancesSerializer import ProjectWithFinancesSerializer
from infraohjelmointi_api.serializers.serializer_utils import get_pw_folder_link_for_project
from infraohjelmointi_api.services.ProjectWiseService import (
    ProjectWiseService, PWProjectNotFoundError, PWProjectResponseError,
)
from infraohjelmointi_api.management.commands.util.BudgetFileHandler import BudgetFileHandler
from infraohjelmointi_api.management.commands.util.PlanningFileHandler import PlanningFileHandler
from infraohjelmointi_api.services.pw_folder_cache import cache_pw_folder_id


class ProjectFolderCacheTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="Project", description="Description", hkrId=123)
        Project.objects.filter(pk=self.project.pk).update(pwInstanceId="folder")
        self.project.refresh_from_db()

    def test_new_project_has_non_null_empty_folder_id(self):
        project = Project.objects.create(name="New", description="Description", hkrId=456)
        project.refresh_from_db()
        self.assertEqual(project.pwInstanceId, "")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Project.objects.filter(pk=project.pk).update(pwInstanceId=None)

    def test_project_serializers_do_not_expose_or_accept_cache(self):
        for serializer_class in (ProjectCreateSerializer, ProjectGetSerializer, ProjectWithFinancesSerializer):
            self.assertNotIn("pwInstanceId", serializer_class().fields)
        serializer = ProjectCreateSerializer(self.project, data={"pwInstanceId": "other"}, partial=True)
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertNotIn("pwInstanceId", serializer.validated_data)

    def test_changed_and_cleared_hkr_id_clear_cache(self):
        for new_id in (456, None):
            with self.subTest(hkrId=new_id):
                Project.objects.filter(pk=self.project.pk).update(hkrId=123, pwInstanceId="folder")
                self.project.refresh_from_db()
                self.project.hkrId = new_id
                self.project.save(update_fields=["hkrId"])
                self.project.refresh_from_db()
                self.assertEqual(self.project.hkrId, new_id)
                self.assertEqual(self.project.pwInstanceId, "")

    def test_unchanged_id_preserves_current_database_cache(self):
        Project.objects.filter(pk=self.project.pk).update(pwInstanceId="new-folder")
        self.project.hkrId = "123"
        self.project.name = "Changed"
        self.project.save()
        self.project.refresh_from_db()
        self.assertEqual(self.project.pwInstanceId, "new-folder")

    def test_partial_save_without_id_keeps_database_id_and_cache(self):
        self.project.hkrId = 456
        self.project.name = "Changed"
        self.project.save(update_fields=["name"])
        self.project.refresh_from_db()
        self.assertEqual(self.project.hkrId, 123)
        self.assertEqual(self.project.pwInstanceId, "folder")

    def test_save_preserves_cache_refreshed_during_save(self):
        def refresh_cache(sender, instance, **kwargs):
            Project.objects.filter(pk=instance.pk).update(pwInstanceId="new-folder")
        pre_save.connect(refresh_cache, sender=Project, weak=False)
        try:
            self.project.name = "Changed"
            self.project.save()
        finally:
            pre_save.disconnect(refresh_cache, sender=Project)
        self.project.refresh_from_db()
        self.assertEqual(self.project.pwInstanceId, "new-folder")

    def test_save_error_restores_in_memory_cache_and_database_cache(self):
        def fail_save(sender, instance, **kwargs):
            raise RuntimeError("save failed")
        pre_save.connect(fail_save, sender=Project, weak=False)
        try:
            self.project.name = "Changed"
            with self.assertRaisesMessage(RuntimeError, "save failed"):
                self.project.save(update_fields=["name"])
        finally:
            pre_save.disconnect(fail_save, sender=Project)
        self.project.refresh_from_db()
        self.assertEqual(self.project.pwInstanceId, "folder")

    def test_failed_hkr_save_rolls_back_id_and_restores_in_memory_cache(self):
        def fail_save(sender, instance, **kwargs):
            raise RuntimeError("save failed")

        post_save.connect(fail_save, sender=Project, weak=False)
        try:
            self.project.hkrId = 456
            with self.assertRaisesMessage(RuntimeError, "save failed"):
                self.project.save(update_fields=["hkrId"])
            self.assertEqual(self.project.pwInstanceId, "folder")
        finally:
            post_save.disconnect(fail_save, sender=Project)

        self.project.refresh_from_db()
        self.assertEqual(self.project.hkrId, 123)
        self.assertEqual(self.project.pwInstanceId, "folder")

    def test_keyword_hkr_save_clears_cache(self):
        self.project.hkrId = 456
        self.project.save(using="default", update_fields=["hkrId"])
        self.project.refresh_from_db()
        self.assertEqual(self.project.hkrId, 456)
        self.assertEqual(self.project.pwInstanceId, "")

    def test_partial_hkr_save_keeps_id_and_folder_together(self):
        def change_hkr(sender, instance, **kwargs):
            Project.objects.filter(pk=instance.pk).update(hkrId=456, pwInstanceId="other-folder")
        pre_save.connect(change_hkr, sender=Project, weak=False)
        try:
            self.project.save(update_fields=["hkrId"])
        finally:
            pre_save.disconnect(change_hkr, sender=Project)
        self.project.refresh_from_db()
        self.assertEqual(self.project.hkrId, 123)
        self.assertEqual(self.project.pwInstanceId, "")

    def test_deferred_project_save_keeps_cache(self):
        project = Project.objects.only("id", "name", "description").get(pk=self.project.pk)
        project.name = "Changed"
        project.save()
        project.refresh_from_db()
        self.assertEqual(project.hkrId, 123)
        self.assertEqual(project.pwInstanceId, "folder")

    def test_partial_save_accepts_iterable_update_fields(self):
        self.project.hkrId = 456
        self.project.name = "Changed"
        self.project.save(update_fields=iter(["hkrId", "name"]))
        self.project.refresh_from_db()
        self.assertEqual(self.project.hkrId, 456)
        self.assertEqual(self.project.name, "Changed")
        self.assertEqual(self.project.pwInstanceId, "")

    def test_stale_save_clears_cache_when_restoring_old_id(self):
        Project.objects.filter(pk=self.project.pk).update(hkrId=456, pwInstanceId="other-folder")
        self.project.name = "Changed"
        self.project.save()
        self.project.refresh_from_db()
        self.assertEqual(self.project.hkrId, 123)
        self.assertEqual(self.project.pwInstanceId, "")

    @patch.dict("os.environ", {"PW_PROJECT_FOLDER_LINK": "https://example.test/{}"})
    def test_existing_link_lookup_caches_valid_id(self):
        service = Mock()
        service.get_project_from_pw.return_value = {"instanceId": "new-folder"}
        self.assertEqual(get_pw_folder_link_for_project(self.project, service), "https://example.test/new-folder")
        self.project.refresh_from_db()
        self.assertEqual(self.project.pwInstanceId, "new-folder")
        service.get_project_from_pw.assert_called_once_with(id=123)

    def test_invalid_ids_do_not_replace_cache(self):
        service = Mock()
        for invalid in (None, "", "  ", "x" * 257, 123):
            with self.subTest(instance_id=invalid):
                service.get_project_from_pw.return_value = {"instanceId": invalid}
                self.assertIsNone(get_pw_folder_link_for_project(self.project, service))
                self.project.refresh_from_db()
                self.assertEqual(self.project.pwInstanceId, "folder")

    def test_missing_folder_clears_cache_but_unavailable_pw_does_not(self):
        service = Mock()
        service.get_project_from_pw.side_effect = PWProjectResponseError("unavailable")
        self.assertIsNone(get_pw_folder_link_for_project(self.project, service))
        self.project.refresh_from_db()
        self.assertEqual(self.project.pwInstanceId, "folder")
        service.get_project_from_pw.side_effect = PWProjectNotFoundError("missing")
        self.assertIsNone(get_pw_folder_link_for_project(self.project, service))
        self.project.refresh_from_db()
        self.assertEqual(self.project.pwInstanceId, "")

    def test_unchanged_folder_does_not_write(self):
        with self.assertNumQueries(0):
            cache_pw_folder_id(self.project.pk, 123, "folder", {"instanceId": "folder"})

    def test_missing_folder_does_not_clear_newer_cache(self):
        service = Mock()
        def lookup(**kwargs):
            Project.objects.filter(pk=self.project.pk).update(pwInstanceId="newer")
            raise PWProjectNotFoundError("missing")
        service.get_project_from_pw.side_effect = lookup
        self.assertIsNone(get_pw_folder_link_for_project(self.project, service))
        self.project.refresh_from_db()
        self.assertEqual(self.project.pwInstanceId, "newer")

    def test_lookup_does_not_overwrite_changed_id_or_cache(self):
        service = Mock()
        for changes in ({"hkrId": 456, "pwInstanceId": ""}, {"pwInstanceId": "newer"}):
            with self.subTest(changes=changes):
                Project.objects.filter(pk=self.project.pk).update(hkrId=123, pwInstanceId="folder")
                self.project.refresh_from_db()
                def lookup(**kwargs):
                    Project.objects.filter(pk=self.project.pk).update(**changes)
                    return {"instanceId": "old-response"}
                service.get_project_from_pw.side_effect = lookup
                get_pw_folder_link_for_project(self.project, service)
                self.project.refresh_from_db()
                self.assertEqual(self.project.pwInstanceId, changes["pwInstanceId"])

    @patch.dict("os.environ", {"PW_SYNC_ENABLED": "True"})
    def test_sync_to_pw_caches_even_when_no_fields_need_updating(self):
        service = ProjectWiseService()
        with patch.object(service, "get_project_from_pw", return_value={"instanceId": "top-level"}):
            service.sync_project_to_pw(data={}, project=self.project)
        self.project.refresh_from_db()
        self.assertEqual(self.project.pwInstanceId, "top-level")

    def test_sync_from_pw_reloads_and_skips_changed_hkr_id(self):
        service = ProjectWiseService()
        def lookup(hkr_id):
            Project.objects.filter(pk=self.project.pk).update(hkrId=456, pwInstanceId="")
            return {"instanceId": "old-response"}
        with patch.object(service, "get_project_from_pw", side_effect=lookup), patch.object(
            service, "_ProjectWiseService__proceed_with_pw_project"
        ) as apply_data, self.assertLogs("infraohjelmointi_api", level="INFO") as logs:
            service.sync_projects_from_pw([self.project])
        apply_data.assert_not_called()
        self.assertIn(str(self.project.pk), logs.output[0])
        self.assertIn("123", logs.output[0])
        self.assertIn("Skipping PW sync", logs.output[0])
        self.project.refresh_from_db()
        self.assertEqual(self.project.hkrId, 456)
        self.assertEqual(self.project.pwInstanceId, "")

    @patch.dict("os.environ", {"PW_SYNC_ENABLED": "True"})
    def test_missing_folder_clears_cache_in_both_sync_directions(self):
        service = ProjectWiseService()
        with patch.object(service, "get_project_from_pw", side_effect=PWProjectNotFoundError("missing")):
            with self.assertLogs("infraohjelmointi_api", level="WARNING") as logs:
                service.sync_projects_from_pw([self.project])
            self.assertEqual(len(logs.records), 1)
            self.assertEqual(logs.records[0].levelname, "WARNING")
            self.assertIn("missing", logs.output[0])
            self.assertIsNone(logs.records[0].exc_info)
            self.project.refresh_from_db()
            self.assertEqual(self.project.pwInstanceId, "")
            Project.objects.filter(pk=self.project.pk).update(pwInstanceId="folder")
            self.project.refresh_from_db()
            with self.assertRaises(PWProjectNotFoundError):
                service.sync_project_to_pw(data={}, project=self.project)
            self.project.refresh_from_db()
            self.assertEqual(self.project.pwInstanceId, "")

    def test_sync_from_pw_preserves_cached_folder_when_pw_is_unavailable(self):
        service = ProjectWiseService()
        with patch.object(service, "get_project_from_pw", side_effect=PWProjectResponseError("unavailable")), \
             patch.object(service, "_ProjectWiseService__proceed_with_pw_project") as apply_data, \
             self.assertLogs("infraohjelmointi_api", level="ERROR") as logs:
            service.sync_projects_from_pw([self.project])

        apply_data.assert_not_called()
        self.assertIn("unavailable", logs.output[0])
        self.assertEqual(logs.records[0].levelname, "ERROR")
        self.assertIsNone(logs.records[0].exc_info)
        self.project.refresh_from_db()
        self.assertEqual(self.project.pwInstanceId, "folder")

    @patch.dict("os.environ", {"PW_SYNC_ENABLED": "True"})
    def test_sync_to_pw_preserves_cached_folder_when_pw_is_unavailable(self):
        service = ProjectWiseService()
        with patch.object(service, "get_project_from_pw", side_effect=PWProjectResponseError("unavailable")):
            with self.assertRaisesMessage(PWProjectResponseError, "unavailable"):
                service.sync_project_to_pw(data={}, project=self.project)

        self.project.refresh_from_db()
        self.assertEqual(self.project.pwInstanceId, "folder")

    def test_sync_from_pw_caches_folder_when_data_cannot_be_applied(self):
        service = ProjectWiseService()
        with patch.object(service, "get_project_from_pw", return_value={"instanceId": "new-folder"}), \
             patch.object(service, "_ProjectWiseService__proceed_with_pw_project", side_effect=ValueError("bad data")):
            service.sync_projects_from_pw([self.project])
        self.project.refresh_from_db()
        self.assertEqual(self.project.pwInstanceId, "new-folder")

    def test_pw_response_shape_distinguishes_missing_from_errors(self):
        service = ProjectWiseService()
        response = Mock(status_code=200)
        with patch.object(service.session, "get", return_value=response):
            for payload in ({}, [], {"instances": None}, {"instances": {}}, {"instances": [None]}):
                with self.subTest(payload=payload):
                    response.json.return_value = payload
                    with self.assertRaises(PWProjectResponseError):
                        service.get_project_from_pw(123)
            response.json.return_value = {"instances": []}
            with self.assertRaises(PWProjectNotFoundError):
                service.get_project_from_pw(123)
            response.json.return_value = {"instances": [{"instanceId": "folder"}]}
            self.assertEqual(service.get_project_from_pw(123), {"instanceId": "folder"})
            response.json.side_effect = ValueError("bad JSON")
            with self.assertRaises(PWProjectResponseError):
                service.get_project_from_pw(123)

    def test_cache_update_does_not_emit_project_save_signal(self):
        receiver = Mock()
        post_save.connect(receiver, sender=Project, weak=False)
        try:
            cache_pw_folder_id(self.project.pk, 123, "folder", {"instanceId": "new"})
            receiver.assert_not_called()
            self.project.name = "Changed"
            with self.captureOnCommitCallbacks() as callbacks:
                self.project.save()
            receiver.assert_called_once()
            self.assertTrue(callbacks)
        finally:
            post_save.disconnect(receiver, sender=Project)

    def test_ordinary_save_keeps_after_commit_notification(self):
        with patch("infraohjelmointi_api.signals.ProjectGetSerializer") as serializer, \
             patch("infraohjelmointi_api.signals.send_event") as send_event:
            serializer.return_value.data = {"id": str(self.project.pk)}
            with self.captureOnCommitCallbacks(execute=True):
                self.project.name = "Changed"
                self.project.save()
                send_event.assert_not_called()
            send_event.assert_called_once()

    @patch.dict("os.environ", {"PW_SYNC_ENABLED": "True"})
    def test_mass_sync_caches_existing_lookup(self):
        Project.objects.filter(pk=self.project.pk).update(programmed=True)
        service = ProjectWiseService()
        with patch.object(service, "get_project_from_pw", return_value={"instanceId": "mass-folder"}), \
             patch.object(service, "_create_project_data_for_mass_update", return_value={"name": "Project"}), \
             patch.object(service, "_apply_overwrite_rules", return_value={}):
            service.sync_all_projects_to_pw()
        self.project.refresh_from_db()
        self.assertEqual(self.project.pwInstanceId, "mass-folder")

    def test_sync_from_pw_caches_on_fresh_project(self):
        service = ProjectWiseService()
        self.project.hkrId = "123"
        def apply_data(pw_project, project):
            project.name = "Updated from PW"
            project.save(update_fields=["name"])
        with patch.object(service, "get_project_from_pw", return_value={"instanceId": "from-folder"}), \
             patch.object(service, "_ProjectWiseService__proceed_with_pw_project", side_effect=apply_data):
            service.sync_projects_from_pw([self.project])
        self.project.refresh_from_db()
        self.assertEqual(self.project.name, "Updated from PW")
        self.assertEqual(self.project.pwInstanceId, "from-folder")

    def test_excel_handlers_clear_cache_for_changed_id(self):
        for handler_type, id_column in ((BudgetFileHandler, 30), (PlanningFileHandler, 27)):
            with self.subTest(handler=handler_type.__name__):
                Project.objects.filter(pk=self.project.pk).update(hkrId=123, pwInstanceId="folder")
                self.project.refresh_from_db()
                row = [SimpleNamespace(value=None) for _ in range(31)]
                row[id_column].value = 456
                handler = handler_type()
                if isinstance(handler, PlanningFileHandler):
                    handler.phaseColumnIndex = 0
                with patch("infraohjelmointi_api.services.ProjectService.ProjectService.get", return_value=self.project), \
                     patch("infraohjelmointi_api.services.ProjectPhaseService.ProjectPhaseService.get_by_value", return_value=None), \
                     patch("infraohjelmointi_api.services.ProjectFinancialService.ProjectFinancialService.update_or_create_bulk"):
                    handler.proceed_with_project_row(row, self.project.name, None, None, None)
                self.project.refresh_from_db()
                self.assertEqual(self.project.hkrId, 456)
                self.assertEqual(self.project.pwInstanceId, "")


class ProjectFolderCacheLockTests(TransactionTestCase):
    def test_project_is_not_locked_before_pre_save(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL row locks required")
        project = Project.objects.create(name="Project", description="Description", hkrId=123)

        def try_lock():
            try:
                with transaction.atomic():
                    Project.objects.select_for_update(nowait=True).get(pk=project.pk)
            except DatabaseError:
                return False
            finally:
                connections.close_all()
            return True

        def check_lock(sender, instance, **kwargs):
            with ThreadPoolExecutor(max_workers=1) as executor:
                self.assertTrue(executor.submit(try_lock).result(timeout=10))

        pre_save.connect(check_lock, sender=Project, weak=False)
        try:
            with patch("infraohjelmointi_api.signals.ProjectGetSerializer") as serializer, \
                 patch("infraohjelmointi_api.signals.send_event"):
                serializer.return_value.data = {}
                project.name = "Changed"
                project.save()
        finally:
            pre_save.disconnect(check_lock, sender=Project)

    def test_outer_transaction_retains_lock_and_rollback_restores_cache(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL row locks required")
        project = Project.objects.create(name="Project", description="Description", hkrId=123)
        Project.objects.filter(pk=project.pk).update(pwInstanceId="folder")

        def try_lock():
            try:
                with transaction.atomic():
                    Project.objects.select_for_update(nowait=True).get(pk=project.pk)
            except DatabaseError:
                return False
            finally:
                connections.close_all()
            return True

        with self.assertRaisesMessage(RuntimeError, "rollback"):
            with transaction.atomic():
                project.hkrId = 456
                project.save(update_fields=["hkrId"])
                with ThreadPoolExecutor(max_workers=1) as executor:
                    self.assertFalse(executor.submit(try_lock).result(timeout=10))
                raise RuntimeError("rollback")
        project.refresh_from_db()
        self.assertEqual(project.hkrId, 123)
        self.assertEqual(project.pwInstanceId, "folder")