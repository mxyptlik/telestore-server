"""Per-user limit on chunk requests that hold a web worker thread.

A chunk request occupies its gunicorn thread from the moment the view starts
reading the body until the response is sent, and a slow connection makes that
long. The per-receipt limit in files/parallel_chunks.py is applied after the
body has been read, and it does not add up across a user's uploads. This limit
is taken before the body is read and covers all of a user's uploads.

The counter is per process on purpose: threads are a per-process resource, so a
process-local count is exact, needs no database or cache round trip, and cannot
leak after a crash.
"""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from threading import Lock


class UserSlots:
    def __init__(self):
        self._lock = Lock()
        self._held: Counter = Counter()

    @contextmanager
    def hold(self, user_id, limit, *, refuse=True):
        """Yield True while a slot is held, or False if the user is at the limit.

        ``refuse=False`` counts the request but always admits it.
        """
        with self._lock:
            admitted = not refuse or self._held[user_id] < limit
            if admitted:
                self._held[user_id] += 1
        try:
            yield admitted
        finally:
            with self._lock:
                if admitted:
                    self._held[user_id] -= 1
                if self._held[user_id] <= 0:
                    del self._held[user_id]

    def held(self, user_id) -> int:
        with self._lock:
            return self._held.get(user_id, 0)


chunk_slots = UserSlots()
