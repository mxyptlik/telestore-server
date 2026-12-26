"""A second login to the same Telegram account, used only for downloads.

The transfer login (uploads, deletes, backups) may be open in one process at a
time, so a large download through it makes uploads and other downloads wait.
With the ``download_login`` feature on, the web process keeps its own session
file open and shares that one connection between its downloads.

Each session file still has exactly one owner (INV-TGA-001): a second web
process, or a login that is missing or signed out, falls back to the transfer
login and reports it. Design: specs/session/DownloadLogin.tla.
"""
import asyncio
import atexit
import logging
import os
import threading
import time

from django.conf import settings

from .features import enabled

logger = logging.getLogger(__name__)
# Another web process holding the login will not let go soon; fall back quickly.
LOCK_TIMEOUT_SECONDS = 1
REPORT_INTERVAL_SECONDS = 600


class DownloadLoginUnavailable(RuntimeError):
    """This process cannot use the download login; ``reason`` is safe to log."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def session_exists():
    return os.path.isfile(f'{settings.TELEGRAM_DOWNLOAD_SESSION_NAME}.session')


def login_rejected(exc):
    """Telegram no longer accepts this session (signed out, revoked, duplicated)."""
    from telethon.errors import AuthKeyDuplicatedError, UnauthorizedError
    from .telegram_utils import TelegramSessionAuthorizationError
    return isinstance(exc, (AuthKeyDuplicatedError, UnauthorizedError, TelegramSessionAuthorizationError))


class DownloadLoginOwner:
    """One connection on its own event loop, borrowed by concurrent downloads."""

    def __init__(self):
        self._lock = threading.Lock()
        self._loop = None
        self._thread = None
        # The fields below are only touched on the event loop.
        self._guard = None
        self._client = None
        self._users = 0
        self._timer = None
        self._closer = None
        self._rejected = False

    def submit(self, coroutine_function):
        """Run a coroutine function on the owner's loop."""
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._loop = asyncio.new_event_loop()
                self._guard = asyncio.Lock()
                self._client, self._users, self._timer, self._rejected = None, 0, None, False
                self._thread = threading.Thread(
                    target=self._run, args=(self._loop,), daemon=True, name='telestore-download-login')
                self._thread.start()
            return asyncio.run_coroutine_threadsafe(coroutine_function(), self._loop)

    @staticmethod
    def _run(loop):
        asyncio.set_event_loop(loop)
        try:
            loop.run_forever()
        finally:
            loop.close()

    async def borrow(self):
        """Return the shared client. Pair every success with one give_back()."""
        from .telegram_utils import TelegramSessionBusyError, get_user_client
        async with self._guard:
            self._cancel_timer()
            if self._rejected:
                if self._users:
                    raise DownloadLoginUnavailable('login_needed')
                await self._disconnect()
            if self._client is not None and not self._client.is_connected():
                if self._users:
                    await self._client.connect()
                else:
                    await self._disconnect()
            if self._client is None:
                if not session_exists():
                    raise DownloadLoginUnavailable('login_needed')
                try:
                    self._client = await get_user_client(
                        session_name=settings.TELEGRAM_DOWNLOAD_SESSION_NAME,
                        lock_timeout=LOCK_TIMEOUT_SECONDS,
                    )
                except TelegramSessionBusyError as exc:
                    raise DownloadLoginUnavailable('used_by_another_process') from exc
                except Exception as exc:
                    if login_rejected(exc):
                        raise DownloadLoginUnavailable('login_needed') from exc
                    raise
            self._users += 1
            return self._client

    def give_back(self, *, rejected=False):
        """End one use. Never waits, so a cancelled download cannot skip it."""
        self._users -= 1
        self._rejected = self._rejected or rejected
        if not self._users:
            self._cancel_timer()
            quiet = 0 if self._rejected else settings.TELEGRAM_DOWNLOAD_KEEP_OPEN_SECONDS
            self._timer = asyncio.get_running_loop().call_later(quiet, self._quiet)

    def _quiet(self):
        self._timer = None
        self._closer = asyncio.ensure_future(self._close_if_unused())

    async def _close_if_unused(self):
        async with self._guard:
            # A download may have borrowed the connection since the timer fired.
            if not self._users:
                await self._disconnect()

    async def _disconnect(self):
        from .telegram_utils import disconnect_client
        client, self._client, self._rejected = self._client, None, False
        if client is not None:
            try:
                await disconnect_client(client)
            except Exception as exc:
                logger.warning('Download login cleanup failed error_type=%s', type(exc).__name__)

    def _cancel_timer(self):
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def shutdown(self):
        with self._lock:
            loop, thread = self._loop, self._thread
            if thread is None or not thread.is_alive():
                return

            async def close():
                async with self._guard:
                    self._cancel_timer()
                    await self._disconnect()

            try:
                asyncio.run_coroutine_threadsafe(close(), loop).result(timeout=10)
            except Exception as exc:
                logger.warning('Download login shutdown failed error_type=%s', type(exc).__name__)
            loop.call_soon_threadsafe(loop.stop)
            thread.join(timeout=10)


_owner = DownloadLoginOwner()
atexit.register(_owner.shutdown)
_last_report = {}


def get_owner():
    """The process-wide owner, or None when the feature is off."""
    return _owner if enabled('download_login') else None


def report_unavailable(reason):
    """Tell the operator, at most once per interval, that downloads fell back."""
    from .alerts import record_operational_alert
    now = time.monotonic()
    if now - _last_report.get(reason, -REPORT_INTERVAL_SECONDS) < REPORT_INTERVAL_SECONDS:
        return
    _last_report[reason] = now
    logger.warning('Download login unavailable reason=%s; using the transfer login.', reason)
    try:
        record_operational_alert(f'download_login.{reason}', severity='warning')
    except Exception as exc:
        logger.warning('Download login alert failed error_type=%s', type(exc).__name__)
