"""One user's uploads share a bounded number of web threads (UPLOAD_USER_MAX_PARALLEL_CHUNKS)."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.core.handlers.wsgi import WSGIRequest
from django.test import SimpleTestCase, TestCase, override_settings

from core.models import ResumableUpload
from files.upload_slots import UserSlots, chunk_slots
from tests.files.test_parallel_resumable_upload import ParallelFixture


@pytest.mark.invariant('INV-CHK-009')
class UserSlotsTests(SimpleTestCase):
    def test_limit_is_per_user_and_slots_come_back(self):
        slots = UserSlots()
        with slots.hold(1, 2) as a, slots.hold(1, 2) as b, slots.hold(1, 2) as c, slots.hold(2, 2) as other:
            self.assertEqual((a, b, c, other), (True, True, False, True))
        self.assertEqual((slots.held(1), slots.held(2)), (0, 0))

    def test_slot_is_returned_when_the_request_fails(self):
        slots = UserSlots()
        with self.assertRaises(RuntimeError), slots.hold(1, 1):
            raise RuntimeError
        with slots.hold(1, 1) as admitted:
            self.assertTrue(admitted)

    def test_a_refused_request_does_not_free_somebody_elses_slot(self):
        slots = UserSlots()
        with slots.hold(1, 1):
            with slots.hold(1, 1) as refused:
                self.assertFalse(refused)
            self.assertEqual(slots.held(1), 1)

    def test_unrefusable_requests_still_count(self):
        slots = UserSlots()
        with slots.hold(1, 1), slots.hold(1, 1, refuse=False) as legacy, slots.hold(1, 1) as parallel:
            self.assertEqual((legacy, parallel), (True, False))

    def test_concurrent_requests_never_exceed_the_limit(self):
        slots, ready, decided = UserSlots(), Barrier(12), Barrier(12)

        def request(_):
            ready.wait(10)
            with slots.hold(7, 3) as admitted:
                decided.wait(10)
                return admitted

        with ThreadPoolExecutor(12) as pool:
            self.assertEqual(sum(pool.map(request, range(12))), 3)
        self.assertEqual(slots.held(7), 0)


@pytest.mark.invariant('INV-CHK-009')
@override_settings(UPLOAD_USER_MAX_PARALLEL_CHUNKS=3)
class UserChunkCapViewTests(ParallelFixture, TestCase):
    @contextmanager
    def busy(self, user=None):
        pk = (user or self.user).pk
        with chunk_slots.hold(pk, 3), chunk_slots.hold(pk, 3), chunk_slots.hold(pk, 3):
            yield

    def test_other_uploads_of_the_user_fill_the_cap_before_the_body_is_read(self):
        identifier = self.session_create().json()['upload_id']
        with self.busy(), patch.object(WSGIRequest, 'read', side_effect=AssertionError('body was read')):
            response = self.session_chunk(identifier, 0, b'0123')
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()['code'], 'too_many_user_chunks')
        self.assertEqual(response['Retry-After'], '1')
        self.assertEqual(ResumableUpload.objects.get(pk=identifier).received_ranges, [])
        self.assertEqual(self.session_chunk(identifier, 0, b'0123').status_code, 200)  # accepted once there is room
        self.assertEqual(chunk_slots.held(self.user.pk), 0)

    def test_one_busy_user_does_not_affect_another(self):
        other = get_user_model().objects.create_user('cap-other')
        with self.busy(other):
            identifier = self.session_create().json()['upload_id']
            self.assertEqual(self.session_chunk(identifier, 0, b'0123').status_code, 200)

    def test_released_sequential_clients_are_never_refused(self):
        identifier = self.session_create(parallel=None).json()['upload_id']
        with self.busy():
            self.assertEqual(self.session_chunk(identifier, 0, b'0123').status_code, 200)

    def test_slot_is_released_after_an_error_response(self):
        identifier = self.session_create().json()['upload_id']
        self.assertEqual(self.session_chunk(identifier, 0, b'').status_code, 400)
        self.assertEqual(chunk_slots.held(self.user.pk), 0)

    def test_split_uploads_use_the_same_cap(self):
        identifier = self.session_create().json()['upload_id']
        ResumableUpload.objects.filter(pk=identifier).update(
            chunk_mode=ResumableUpload.MODE_SPLIT, part_size=4, part_window=2)
        with self.busy(), patch.object(WSGIRequest, 'read', side_effect=AssertionError('body was read')):
            response = self.session_chunk(identifier, 0, b'0123')
        self.assertEqual((response.status_code, response.json()['code']), (429, 'too_many_user_chunks'))
