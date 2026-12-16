"""Measure application iterator output, never claim remote-client receipt.

The response keeps its headers, byte conversion, streaming type and all existing
resource closers. Finalization is synchronous or explicitly awaited; it is not an
on_commit callback or a fire-and-forget task.
"""
import asyncio
import logging
from threading import Lock
from asgiref.sync import async_to_sync, sync_to_async
from django.db import DatabaseError, transaction
from django.db.models import F
from django.utils import timezone
from .models import StreamMinute

logger = logging.getLogger(__name__)


class StreamState:
    def __init__(self, *, source, mode, is_range, expected_bytes):
        self.source, self.mode, self.is_range = source, mode, is_range
        self.expected_bytes = expected_bytes
        self.bytes = 0
        self.finished = False
        self.lock = Lock()

    def add(self, size):
        with self.lock:
            if self.finished:
                return False
            self.bytes += size
            return True

    def finish(self, outcome):
        with self.lock:
            if self.finished:
                return
            self.finished = True
            emitted = self.bytes
        if outcome == 'completed' and self.expected_bytes is not None and emitted != self.expected_bytes:
            outcome = 'failed'
        minute = timezone.now().replace(second=0, microsecond=0)
        try:
            with transaction.atomic():
                bucket, _ = StreamMinute.objects.get_or_create(minute=minute, source=self.source,
                    mode=self.mode, is_range=self.is_range)
                StreamMinute.objects.filter(pk=bucket.pk).update(**{
                    outcome: F(outcome) + 1, 'server_yielded_bytes': F('server_yielded_bytes') + emitted})
        except DatabaseError:
            # No original exception text: providers can include credential URLs.
            logger.warning('Stream telemetry unavailable; stream delivery was preserved')


class SyncStreamProbe:
    def __init__(self, iterator, make_bytes, state):
        self.iterator, self.make_bytes, self.state = iterator, make_bytes, state

    def __iter__(self):
        return self

    def __next__(self):
        if self.state.finished:
            raise StopIteration
        try:
            chunk = self.make_bytes(next(self.iterator))
        except StopIteration:
            self.state.finish('completed')
            raise
        except GeneratorExit:
            self.state.finish('aborted')
            raise
        except BaseException:
            self.state.finish('failed')
            raise
        if not self.state.add(len(chunk)):
            raise StopIteration
        return chunk

    def close(self):
        # Django retains and invokes the source's original close callback.
        self.state.finish('aborted')


class AsyncStreamProbe:
    def __init__(self, iterator, make_bytes, state):
        self.iterator, self.make_bytes, self.state = iterator, make_bytes, state
        self.source_closed = False

    def __aiter__(self):
        return self

    async def _finish(self, outcome):
        try:
            await sync_to_async(self.state.finish, thread_sensitive=True)(outcome)
        finally:
            if not self.source_closed:
                self.source_closed = True
                close = getattr(self.iterator, 'aclose', None)
                if close:
                    try:
                        await close()
                    except Exception:
                        logger.warning('Async stream source cleanup failed')

    async def __anext__(self):
        if self.state.finished:
            raise StopAsyncIteration
        try:
            chunk = self.make_bytes(await self.iterator.__anext__())
        except StopAsyncIteration:
            await self._finish('completed')
            raise
        except (asyncio.CancelledError, GeneratorExit):
            await self._finish('aborted')
            raise
        except BaseException:
            await self._finish('failed')
            raise
        if not self.state.add(len(chunk)):
            raise StopAsyncIteration
        return chunk

    async def aclose(self):
        await self._finish('aborted')

    def close(self):
        if self.state.finished and self.source_closed:
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            # Django ASGI awaits sync_to_async(response.close), allowing
            # async_to_sync to return source cleanup to the original ASGI loop.
            async_to_sync(self.aclose)()
        else:
            # A synchronous close cannot await ORM/source cleanup in its own
            # running loop. Never launch an unowned background DB write.
            logger.warning('Close async file responses with await sync_to_async(response.close)()')


def instrument_stream(response, *, source, mode):
    if getattr(response, '_operations_stream_instrumented', False):
        return response
    try:
        expected = int(response.get('Content-Length'))
        if expected < 0:
            expected = None
    except (TypeError, ValueError):
        expected = None
    state = StreamState(source=source, mode=mode, is_range=response.status_code == 206, expected_bytes=expected)
    # Django 5.2 stores the single-use raw iterator here. Reading it preserves
    # async cancellation/cleanup and avoids losing aclose behind a bytes mapper.
    iterator = response._iterator
    probe = (AsyncStreamProbe if response.is_async else SyncStreamProbe)(iterator, response.make_bytes, state)
    response.streaming_content = probe
    response._operations_stream_instrumented = True
    return response
