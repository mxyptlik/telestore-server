from contextlib import contextmanager
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.db.models import F
from django.test import TestCase, Client, override_settings
from django.utils import timezone
from core.models import (User, APIKey, TelegramChannel, DiningRoom, DiningRoomMember,
                         StoredFile, BackupDestination, BackupRun, FileReplica, RecoveryEvent)
from core import recovery


class RecoveryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='recovery-owner', password='test')
        self.staff = User.objects.create_user(username='recovery-admin', password='test', is_staff=True)
        self.key = APIKey.objects.create(user=self.user, key='sk-recovery')
        self.headers = {'HTTP_X_API_KEY': 'sk-recovery'}
        self.primary = TelegramChannel.objects.create(name='primary', chat_id='-10010')
        self.backup = TelegramChannel.objects.create(name='backup', chat_id='-10020')
        room = DiningRoom.objects.create(name='room', current_channel=self.primary, backup_channel=self.backup)
        DiningRoomMember.objects.create(user=self.user, dining_room=room)
        BackupDestination.objects.create(room=room, channel=self.backup)
        self.file = StoredFile.objects.create(file_id='stable-id', message_id=1, channel=self.primary,
            uploader=self.user, size_bytes=4, original_filename='test.txt', mime_type='text/plain', is_public=True)
        self.store = {(self.primary.chat_id, 1): {'size': 4, 'document_id': 55}}
        self.next_id = 10
        def inspect(channel, message):
            return self.store.get((channel.chat_id, message))
        def forward(message, source, target):
            self.next_id += 1
            self.store[target, self.next_id] = self.store[source, message].copy()
            return self.next_id
        def delete(channel, message):
            self.store.pop((channel, message), None)
        for name, effect in [('inspect_copy', inspect), ('forward_message_via_user_client', forward),
                             ('delete_message_via_user_client', delete)]:
            mock = patch(f'core.recovery.{name}', side_effect=effect)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)

    def run_backup(self):
        run = BackupRun.objects.create()
        recovery.execute_run(run.pk)
        run.refresh_from_db()
        return run

    def test_incremental_retries_verify_without_duplicate_copy(self):
        self.assertEqual(self.run_backup().status, 'success')
        replica = FileReplica.objects.get(file=self.file)
        self.assertEqual(replica.status, 'verified')
        self.assertEqual(self.run_backup().status, 'success')
        self.forward_message_via_user_client.assert_called_once()

    def test_missing_destination_is_repaired(self):
        self.run_backup()
        replica = FileReplica.objects.get(file=self.file)
        self.store.pop((self.backup.chat_id, replica.message_id))
        self.assertEqual(self.run_backup().status, 'success')
        self.assertEqual(self.forward_message_via_user_client.call_count, 2)

    def test_post_forward_save_failure_preserves_identifier(self):
        save = FileReplica.save
        failed = False
        def transient(instance, *args, **kwargs):
            nonlocal failed
            if instance.message_id and not failed:
                failed = True
                raise RuntimeError('one-shot persistence failure')
            return save(instance, *args, **kwargs)
        with patch.object(FileReplica, 'save', transient):
            self.assertEqual(self.run_backup().status, 'partial')
        self.assertIsNotNone(FileReplica.objects.get(file=self.file).message_id)
        self.assertEqual(self.run_backup().status, 'success')
        self.forward_message_via_user_client.assert_called_once()

    def test_legacy_replica_requires_original_identity(self):
        self.store[self.backup.chat_id, 90] = {'size': 4, 'document_id': 999}
        FileReplica.objects.create(file=self.file, channel=self.backup, message_id=90)
        self.assertEqual(self.run_backup().status, 'partial')
        self.assertNotEqual(FileReplica.objects.get(file=self.file).status, 'verified')

    @override_settings(BACKUP_RETAIN_FINAL_COPY_AFTER_EXPIRY=False)
    def test_repaired_legacy_mapping_does_not_block_purge(self):
        self.run_backup()
        replica = FileReplica.objects.get(file=self.file)
        StoredFile.all_objects.filter(pk=self.file.pk).update(
            backup_channel=self.backup, backup_message_id=replica.message_id, is_backed_up=True)
        self.store.pop((self.backup.chat_id, replica.message_id))
        self.assertEqual(self.run_backup().status, 'success')
        recovery.soft_delete(self.file.pk)
        StoredFile.all_objects.filter(pk=self.file.pk).update(recoverable_until=timezone.now()-timedelta(days=1))
        recovery.purge(self.file.pk)
        self.assertFalse(self.store)

    def test_ambiguous_send_is_not_repeated(self):
        self.forward_message_via_user_client.side_effect = TimeoutError('unknown')
        self.assertEqual(self.run_backup().status, 'partial')
        self.assertEqual(FileReplica.objects.get(file=self.file).status, 'uncertain')
        self.assertEqual(self.run_backup().status, 'partial')
        self.forward_message_via_user_client.assert_called_once()

    def test_identity_mismatch_stays_rejected_on_retry(self):
        def incorrect(message, source, target):
            self.store[target, 90] = {'size': 4, 'document_id': 999}
            return 90
        self.forward_message_via_user_client.side_effect = incorrect
        self.assertEqual(self.run_backup().status, 'partial')
        self.assertEqual(self.run_backup().status, 'partial')
        self.assertEqual(FileReplica.objects.get(file=self.file).status, 'unverified')
        self.forward_message_via_user_client.assert_called_once()

    def test_primary_inspection_timeout_does_not_create_replacement(self):
        self.run_backup()
        recovery.soft_delete(self.file.pk)
        self.inspect_copy.side_effect = TimeoutError('Primary outcome unknown')
        with self.assertRaises(TimeoutError):
            recovery.restore(self.file.pk, self.user)
        self.forward_message_via_user_client.assert_called_once()
        self.assertEqual(StoredFile.all_objects.get(pk=self.file.pk).message_id, 1)

    @override_settings(BACKUP_RETAIN_FINAL_COPY_AFTER_EXPIRY=False)
    def test_unrelated_replica_does_not_cover_unknown_legacy_backup(self):
        self.file.backup_file_id = 'legacy-unknown'
        self.file.is_backed_up = True
        self.file.save()
        FileReplica.objects.create(file=self.file, channel=self.backup, status='pending')
        recovery.soft_delete(self.file.pk)
        StoredFile.all_objects.filter(pk=self.file.pk).update(recoverable_until=timezone.now()-timedelta(days=1))
        with self.assertRaises(recovery.RecoveryConflict):
            recovery.purge(self.file.pk)
        self.delete_message_via_user_client.assert_not_called()

    def test_delete_blocks_old_links_but_preserves_bytes_and_audit(self):
        from files.views import make_share_token
        token = make_share_token(self.file, 'download')
        response = self.client.delete('/files/delete/stable-id/', **self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(StoredFile.objects.filter(pk=self.file.pk).exists())
        self.assertTrue(StoredFile.all_objects.get(pk=self.file.pk).deleted_at)
        self.assertEqual(self.client.get('/files/download/stable-id/', **self.headers).status_code, 404)
        self.assertEqual(self.client.get(f'/files/view/stable-id/?token={token}').status_code, 404)
        self.delete_message_via_user_client.assert_not_called()
        self.assertTrue(RecoveryEvent.objects.filter(file=self.file, action='soft_deleted').exists())

    def test_owner_restores_from_backup_with_same_id_and_private_access(self):
        self.run_backup()
        recovery.soft_delete(self.file.pk)
        self.store.pop((self.primary.chat_id, 1))
        response = self.client.post('/files/restore/stable-id/', **self.headers)
        self.assertEqual(response.status_code, 200, response.content)
        restored = StoredFile.objects.get(file_id='stable-id')
        self.assertFalse(restored.is_public)
        self.assertNotEqual(restored.message_id, 1)
        self.assertIsNone(restored.deleted_at)

    def test_admin_only_after_expiry(self):
        recovery.soft_delete(self.file.pk)
        StoredFile.all_objects.filter(pk=self.file.pk).update(recoverable_until=timezone.now()-timedelta(days=1))
        response = self.client.post('/files/restore/stable-id/', **self.headers)
        self.assertEqual(response.status_code, 403)
        recovery.restore(self.file.pk, self.staff)
        self.assertTrue(StoredFile.objects.filter(pk=self.file.pk).exists())

    def test_cross_owner_routes_do_not_expose_file(self):
        other = User.objects.create_user(username='unrelated')
        APIKey.objects.create(user=other, key='sk-unrelated')
        headers = {'HTTP_X_API_KEY': 'sk-unrelated'}
        for url in ['/files/replicas/stable-id/', '/files/restore/stable-id/']:
            response = self.client.get(url, **headers) if 'replicas' in url else self.client.post(url, **headers)
            self.assertEqual(response.status_code, 404)

    def test_recovery_session_requires_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post('/files/restore/stable-id/').status_code, 403)

    def test_lock_prevents_delete_while_backing_up(self):
        with recovery.exclusive(self.file.pk):
            self.assertEqual(self.client.delete('/files/delete/stable-id/', **self.headers).status_code, 409)
        self.assertTrue(StoredFile.objects.filter(pk=self.file.pk).exists())

    def test_replica_deletion_keeps_last_copy_and_suppresses_recreation(self):
        self.run_backup()
        replica = FileReplica.objects.get(file=self.file)
        recovery.remove_replica(self.file.pk, replica.pk, self.user)
        self.assertEqual(self.run_backup().status, 'success')
        self.forward_message_via_user_client.assert_called_once()
        self.assertIn((self.primary.chat_id, 1), self.store)

    def test_last_surviving_replica_cannot_be_deleted(self):
        self.run_backup()
        replica = FileReplica.objects.get(file=self.file)
        self.store.pop((self.primary.chat_id, 1))
        with self.assertRaises(recovery.RecoveryConflict):
            recovery.remove_replica(self.file.pk, replica.pk, self.user)
        self.delete_message_via_user_client.assert_not_called()

    @override_settings(BACKUP_RETAIN_FINAL_COPY_AFTER_EXPIRY=True)
    def test_default_policy_prevents_purge(self):
        recovery.soft_delete(self.file.pk)
        with self.assertRaises(recovery.RecoveryConflict):
            recovery.purge(self.file.pk)
        self.delete_message_via_user_client.assert_not_called()

    @override_settings(BACKUP_RETAIN_FINAL_COPY_AFTER_EXPIRY=False)
    def test_owner_permanent_delete_requires_expiry_and_retains_audit(self):
        recovery.soft_delete(self.file.pk)
        self.assertEqual(self.client.delete('/files/purge/stable-id/', **self.headers).status_code, 409)
        StoredFile.all_objects.filter(pk=self.file.pk).update(recoverable_until=timezone.now()-timedelta(days=1))
        self.assertTrue(self.client.get('/files/trash/', **self.headers).json()['files'][0]['can_permanently_delete'])
        self.assertEqual(self.client.delete('/files/purge/stable-id/', **self.headers).status_code, 200)
        self.assertFalse(self.store)
        self.assertEqual(self.client.get('/files/trash/', **self.headers).json()['files'], [])
        self.assertTrue(RecoveryEvent.objects.filter(file=self.file, action='purged', actor_id_value=self.user.pk).exists())
        self.assertEqual(self.client.delete('/files/purge/stable-id/', **self.headers).status_code, 200)

    def test_permanent_delete_auth_csrf_ownership_and_retention(self):
        self.assertEqual(self.client.delete('/files/purge/stable-id/').status_code, 401)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.delete('/files/purge/stable-id/').status_code, 403)
        other = User.objects.create_user(username='purge-other')
        APIKey.objects.create(user=other, key='sk-purge-other')
        self.assertEqual(self.client.delete('/files/purge/stable-id/', HTTP_X_API_KEY='sk-purge-other').status_code, 404)
        recovery.soft_delete(self.file.pk)
        self.assertEqual(self.client.delete('/files/purge/stable-id/', **self.headers).status_code, 409)
        self.delete_message_via_user_client.assert_not_called()

    @override_settings(BACKUP_RETAIN_FINAL_COPY_AFTER_EXPIRY=False)
    def test_purge_after_expiry_removes_all_bytes_keeps_tombstone(self):
        self.run_backup()
        recovery.soft_delete(self.file.pk)
        with self.assertRaises(recovery.RecoveryConflict):
            recovery.purge(self.file.pk)
        StoredFile.all_objects.filter(pk=self.file.pk).update(recoverable_until=timezone.now()-timedelta(days=1))
        recovery.purge(self.file.pk)
        self.assertFalse(self.store)
        self.assertTrue(StoredFile.all_objects.get(pk=self.file.pk).purged_at)
        with self.assertRaises(recovery.RecoveryConflict):
            recovery.restore(self.file.pk, self.staff)

    @override_settings(BACKUP_RETAIN_FINAL_COPY_AFTER_EXPIRY=False)
    def test_failed_purge_does_not_report_content_gone(self):
        recovery.soft_delete(self.file.pk)
        StoredFile.all_objects.filter(pk=self.file.pk).update(recoverable_until=timezone.now()-timedelta(days=1))
        self.delete_message_via_user_client.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            recovery.purge(self.file.pk)
        self.assertIsNone(StoredFile.all_objects.get(pk=self.file.pk).purged_at)

    def test_deleted_files_excluded_from_backup_and_trash_hides_locations(self):
        recovery.soft_delete(self.file.pk)
        run = self.run_backup()
        self.assertEqual(run.succeeded, 0)
        payload = self.client.get('/files/trash/', **self.headers).json()
        self.assertEqual(len(payload['files']), 1)
        self.assertNotIn('channel', payload['files'][0])

    def test_queryset_delete_and_parent_delete_cannot_bypass_retention(self):
        from django.db.models.deletion import ProtectedError
        StoredFile.objects.filter(pk=self.file.pk).delete()
        self.assertTrue(StoredFile.all_objects.get(pk=self.file.pk).deleted_at)
        with self.assertRaises(ProtectedError):
            self.user.delete()

    def test_restore_revokes_preexisting_signed_tokens(self):
        from files.views import make_share_token, has_signed_share_access
        from django.test import RequestFactory
        self.file.public_expires_at = timezone.now() + timedelta(days=1)
        self.file.save()
        token = make_share_token(self.file, 'download')
        recovery.soft_delete(self.file.pk)
        restored = recovery.restore(self.file.pk, self.user)
        restored.is_public = True
        restored.public_expires_at = self.file.public_expires_at
        restored.save()
        request = RequestFactory().get('/', {'token': token})
        self.assertFalse(has_signed_share_access(request, restored, 'download'))

    @pytest.mark.invariant('INV-SHR-001')
    def test_trash_and_restore_never_move_the_share_version_backwards(self):
        """S-2 (specs/sharing/LinksStaleRecovery.cfg): a share changed while trash or
        restore runs raises share_version; writing "the version I read + 1" undid that,
        so a later share could match a link that had been revoked."""
        bump = StoredFile.all_objects.filter(pk=self.file.pk)

        def share_changes_twice(*args, **kwargs):
            bump.update(share_version=F('share_version') + 2)

        with patch('core.recovery.exclusive', side_effect=_after_read(recovery.exclusive, share_changes_twice)):
            recovery.soft_delete(self.file.pk)
        self.assertEqual(bump.get().share_version, 3)

        with patch('core.recovery.exclusive', side_effect=_after_read(recovery.exclusive, share_changes_twice)):
            restored = recovery.restore(self.file.pk, self.user)
        self.assertEqual(bump.get().share_version, 6)
        self.assertEqual(restored.share_version, 6)

    @pytest.mark.invariant('INV-DEL-001')
    @override_settings(BACKUP_RETAIN_FINAL_COPY_AFTER_EXPIRY=False)
    def test_staff_cannot_restore_until_a_timed_out_purge_is_decided(self):
        """D-2 (specs/deletion/LifecycleD2.cfg): the purge's delete timed out, staff restored
        the file at once, and Telegram then carried out the delete of a live file."""
        recovery.soft_delete(self.file.pk)
        StoredFile.all_objects.filter(pk=self.file.pk).update(recoverable_until=timezone.now() - timedelta(days=1))
        self.delete_message_via_user_client.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            recovery.purge(self.file.pk)
        with self.assertRaises(recovery.RecoveryConflict):
            recovery.restore(self.file.pk, self.staff)
        self.assertIsNotNone(StoredFile.all_objects.get(pk=self.file.pk).deleted_at)
        # Once the request cannot be outstanding any more, the usual checks decide.
        later = timezone.now() + recovery.PURGE_SETTLE
        with patch('django.utils.timezone.now', return_value=later):
            recovery.restore(self.file.pk, self.staff)
        self.assertIsNone(StoredFile.all_objects.get(pk=self.file.pk).deleted_at)


def _after_read(exclusive, action):
    """Run ``action`` between an operation reading the file and writing it back."""
    @contextmanager
    def wrapped(file_pk):
        with exclusive(file_pk) as file:
            action()
            yield file
    return wrapped
