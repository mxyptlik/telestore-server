import asyncio
from unittest.mock import patch
from asgiref.sync import async_to_sync, sync_to_async
from django.contrib.auth.models import AnonymousUser
from django.db import DatabaseError
from django.http import StreamingHttpResponse
from django.test import TransactionTestCase, RequestFactory
from django.urls import resolve
from core.models import User
from operations.middleware import PlatformMetricsMiddleware
from operations.models import StreamMinute, CollectionCoverage
from operations.streaming import instrument_stream


class StreamMetricsTests(TransactionTestCase):
    def response(self, chunks=(b'ab', b'c'), status=200, length='3'):
        response = StreamingHttpResponse(chunks, status=status, content_type='application/octet-stream')
        if length is not None:
            response['Content-Length'] = length
        response['Content-Disposition'] = 'attachment; filename="test.txt"'
        return instrument_stream(response, source='web', mode='download')

    def test_complete_counts_once_and_preserves_response(self):
        closed = []
        def chunks():
            try:
                yield b'ab'
                yield b'c'
            finally:
                closed.append(True)
        response = self.response(chunks())
        instrument_stream(response, source='share', mode='view')
        self.assertEqual(b''.join(response.streaming_content), b'abc')
        response.close()
        response.close()
        row = StreamMinute.objects.get()
        self.assertEqual((row.completed, row.aborted, row.failed, row.server_yielded_bytes), (1, 0, 0, 3))
        self.assertEqual(row.source, 'web')
        self.assertEqual(closed, [True])
        self.assertEqual(response['Content-Length'], '3')
        self.assertIn('test.txt', response['Content-Disposition'])

    def test_partial_close_records_only_emitted_bytes_and_aborted(self):
        response = self.response()
        self.assertEqual(next(iter(response.streaming_content)), b'ab')
        response.close()
        row = StreamMinute.objects.get()
        self.assertEqual((row.completed, row.aborted, row.server_yielded_bytes), (0, 1, 2))

    def test_source_failure_is_not_success(self):
        def chunks():
            yield b'ab'
            raise ValueError('provider failure')
        response = self.response(chunks())
        with self.assertRaises(ValueError):
            list(response.streaming_content)
        response.close()
        row = StreamMinute.objects.get()
        self.assertEqual((row.failed, row.aborted, row.server_yielded_bytes), (1, 0, 2))

    def test_short_content_length_is_failure(self):
        response = self.response((b'ab',), length='3')
        self.assertEqual(b''.join(response.streaming_content), b'ab')
        self.assertEqual(StreamMinute.objects.get().failed, 1)

    def test_range_is_separate_and_missing_length_can_complete(self):
        response = self.response(status=206, length=None)
        self.assertEqual(b''.join(response.streaming_content), b'abc')
        row = StreamMinute.objects.get()
        self.assertTrue(row.is_range)
        self.assertEqual(row.completed, 1)

    def test_telemetry_db_failure_preserves_bytes(self):
        response = self.response()
        with patch('operations.streaming.StreamMinute.objects.get_or_create', side_effect=DatabaseError('unavailable')):
            self.assertEqual(b''.join(response.streaming_content), b'abc')
        response.close()
        self.assertEqual(StreamMinute.objects.count(), 0)

    def test_middleware_classifies_public_stream_and_excludes_errors_and_head(self):
        for method, status in [('GET', 200), ('GET', 403), ('HEAD', 200)]:
            request = getattr(RequestFactory(), method.lower())('/files/download/example/')
            request.user = AnonymousUser()
            request.resolver_match = resolve(request.path)
            response = StreamingHttpResponse([b'abc'], status=status)
            result = PlatformMetricsMiddleware(lambda req: response)(request)
            self.assertEqual(b''.join(result.streaming_content), b'abc')
            result.close()
        row = StreamMinute.objects.get()
        self.assertEqual((row.source, row.completed), ('share', 1))

    def test_async_complete_and_close_preserve_async_source(self):
        closed = []
        async def chunks():
            try:
                yield b'ab'
                yield b'c'
            finally:
                closed.append(True)
        async def consume():
            response = self.response(chunks())
            self.assertTrue(response.is_async)
            data = [part async for part in response.streaming_content]
            await sync_to_async(response.close)()
            return data
        self.assertEqual(async_to_sync(consume)(), [b'ab', b'c'])
        self.assertEqual(closed, [True])
        row = StreamMinute.objects.get()
        self.assertEqual((row.completed, row.aborted, row.server_yielded_bytes), (1, 0, 3))

    def test_async_partial_close_records_abort(self):
        closed = []
        async def chunks():
            try:
                yield b'ab'
                yield b'c'
            finally:
                closed.append(True)
        async def consume():
            response = self.response(chunks())
            iterator = aiter(response.streaming_content)
            self.assertEqual(await anext(iterator), b'ab')
            await sync_to_async(response.close)()
        async_to_sync(consume)()
        self.assertEqual(closed, [True])
        row = StreamMinute.objects.get()
        self.assertEqual((row.completed, row.aborted, row.server_yielded_bytes), (0, 1, 2))

    def test_summary_superuser_only_and_missing_coverage_is_unknown(self):
        user = User.objects.create_user('customer-stream-test')
        self.client.force_login(user)
        self.assertEqual(self.client.get('/api/v1/ops/downloads/summary/').status_code, 403)
        user.is_superuser = True
        user.save()
        CollectionCoverage.objects.update_or_create(name='streams')
        response = self.response(status=206)
        list(response.streaming_content)
        data = self.client.get('/api/v1/ops/downloads/summary/').json()['metrics']
        self.assertEqual(data['downloads']['value'], 0)
        self.assertEqual(data['download_ranges_completed']['value'], 1)
        CollectionCoverage.objects.filter(name='streams').delete()
        data = self.client.get('/api/v1/ops/downloads/summary/').json()['metrics']
        self.assertIsNone(data['downloads']['value'])
        self.assertEqual(data['downloads']['status'], 'not_collected')
