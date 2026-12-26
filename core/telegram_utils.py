import os
import atexit
import tempfile
import asyncio
import inspect
import logging
import queue
import secrets
import threading
import time
from typing import Any
from pathlib import Path
import httpx
import requests
from telethon import TelegramClient, functions, types
from telethon.errors import ChannelPrivateError, FloodWaitError
import random
from django.conf import settings
from django.core.cache import cache

from .download_login import DownloadLoginUnavailable, get_owner, login_rejected, report_unavailable


class TelegramSendOutcomeUnknown(Exception):
    """The provider may have accepted the document; a resend could duplicate it."""


class ChatNotFoundError(Exception):
    """Raised when Telegram returns chat/channel not found errors."""

# Telegram API credentials
API_ID = settings.TELEGRAM_API_ID
API_HASH = settings.TELEGRAM_API_HASH
BOT_TOKEN = settings.TELEGRAM_BOT_TOKEN
USER_PHONE = settings.TELEGRAM_USER_PHONE
SESSION_NAME = settings.TELEGRAM_SESSION_NAME
TELEGRAM_HTTP_TIMEOUT = getattr(settings, "TELEGRAM_HTTP_TIMEOUT", 300)
BOT_COOLDOWN_SECONDS = getattr(settings, "TELEGRAM_BOT_COOLDOWN_SECONDS", 300)
BOT_MEMBERSHIP_CACHE_SECONDS = getattr(settings, "TELEGRAM_BOT_MEMBERSHIP_CACHE_SECONDS", 24 * 60 * 60)
BOT_POOL_MAX_ATTEMPTS = getattr(settings, "TELEGRAM_BOT_POOL_MAX_ATTEMPTS", 3)
USER_SESSION_LOCK_TIMEOUT = getattr(settings, "TELEGRAM_USER_SESSION_LOCK_TIMEOUT", 600)
DOWNLOAD_CHUNK_SIZE = getattr(settings, "TELEGRAM_DOWNLOAD_CHUNK_SIZE", 512 * 1024)
DOWNLOAD_START_TIMEOUT = getattr(settings, "TELEGRAM_DOWNLOAD_START_TIMEOUT", 30)
logger = logging.getLogger(__name__)
_client_session_locks = {}
_client_session_locks_guard = threading.Lock()


def telegram_bot_api_url(bot_token, method):
    """Build a hosted or self-hosted Bot API method URL without exposing tokens."""
    base_url = getattr(settings, 'TELEGRAM_BOT_API_BASE_URL', 'https://api.telegram.org').rstrip('/')
    return f'{base_url}/bot{bot_token}/{method}'


def telegram_bot_file_url(bot_token, file_path):
    base_url = getattr(settings, 'TELEGRAM_BOT_API_BASE_URL', 'https://api.telegram.org').rstrip('/')
    return f'{base_url}/file/bot{bot_token}/{file_path.lstrip("/")}'


class TelegramSessionBusyError(TimeoutError):
    """Raised when another process owns the Telegram user session."""


class TelegramSessionAuthorizationError(RuntimeError):
    """Raised when the deployment session needs interactive authorization."""


class SessionFileLock:
    """Cross-process exclusive lock for one local Telethon session file."""

    def __init__(self, path, timeout):
        self.path = path
        self.timeout = timeout
        self.handle = None

    def acquire(self, stopped=None):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        self.handle = open(self.path, "a+b")
        self.handle.seek(0, os.SEEK_END)
        if self.handle.tell() == 0:
            self.handle.write(b"0")
            self.handle.flush()

        deadline = time.monotonic() + self.timeout
        while True:
            if stopped is not None and stopped.is_set():
                self._close()
                return None
            try:
                self.handle.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError as exc:
                if not self._is_contention(exc):
                    self._close()
                    raise
                if time.monotonic() >= deadline:
                    self._close()
                    raise TelegramSessionBusyError(
                        "Telegram user session is busy; retry after the active operation finishes."
                    )
                time.sleep(0.1)

    @staticmethod
    def _is_contention(exc):
        if isinstance(exc, BlockingIOError):
            return True
        if os.name == "nt":
            return getattr(exc, "winerror", None) in {33, 36} or exc.errno == 13
        return exc.errno in {11, 13}

    def release(self):
        if not self.handle:
            return
        try:
            self.handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
        finally:
            self._close()

    def _close(self):
        if self.handle:
            self.handle.close()
            self.handle = None


async def disconnect_client(client):
    """Disconnect real clients and test doubles without leaking coroutines."""
    try:
        # Telethon still owns background tasks and session state when its socket is down.
        result = client.disconnect()
        if inspect.isawaitable(result):
            closing = asyncio.ensure_future(result)
            try:
                await asyncio.shield(closing)
            except asyncio.CancelledError:
                await closing
                raise
    finally:
        with _client_session_locks_guard:
            session_lock = _client_session_locks.pop(id(client), None)
        if session_lock:
            session_lock.release()

# Ensure session directory exists
_session_dir = os.path.dirname(SESSION_NAME)
if _session_dir and not os.path.exists(_session_dir):
    os.makedirs(_session_dir, exist_ok=True)

async def get_user_client(*, interactive=False, session_name=None, lock_timeout=None):
    """Create the sole active client for one Telethon session file.

    The default is the transfer login; core/download_login.py passes its own.
    """
    session_name = session_name or SESSION_NAME
    session_lock = SessionFileLock(
        f"{session_name}.owner.lock",
        USER_SESSION_LOCK_TIMEOUT if lock_timeout is None else lock_timeout,
    )
    stopped = threading.Event()
    acquisition = asyncio.create_task(asyncio.to_thread(session_lock.acquire, stopped))
    try:
        await asyncio.shield(acquisition)
    except asyncio.CancelledError:
        stopped.set()
        try:
            if await acquisition is not None:
                session_lock.release()
        except TelegramSessionBusyError:
            pass
        raise
    max_retries = 3
    try:
        for attempt in range(max_retries):
            client = None
            try:
                client: Any = TelegramClient(session_name, API_ID, API_HASH)
                if interactive:
                    await client.start(phone=USER_PHONE)
                else:
                    await client.connect()
                    if not await client.is_user_authorized():
                        raise TelegramSessionAuthorizationError(
                            'Authorize the Telegram session interactively on the deployment host first.'
                        )
                with _client_session_locks_guard:
                    _client_session_locks[id(client)] = session_lock
                return client
            except BaseException as exc:
                if client is not None:
                    try:
                        await disconnect_client(client)
                    except Exception:
                        logger.warning("Telegram client cleanup failed after startup interruption.")
                if (isinstance(exc, Exception) and "unable to open database file" in str(exc).lower()
                        and attempt < max_retries - 1):
                    await asyncio.sleep(1)
                    continue
                raise
    except BaseException:
        session_lock.release()
        raise


class TelegramUserSessionOwner:
    """One process-local Telethon owner with bounded concurrent transfers."""

    def __init__(self, max_transfers=None):
        self.max_transfers = max_transfers or getattr(
            settings, 'TELEGRAM_SESSION_TRANSFER_CONCURRENCY', 2,
        )
        self._loop = None
        self._thread = None
        self._client = None
        self._semaphore = None
        self._client_guard = asyncio.Lock()
        self._active_transfers = 0
        self._ready = threading.Event()
        self._startup_error = None
        self._lifecycle_lock = threading.Lock()

    def _start(self):
        with self._lifecycle_lock:
            if not self._thread or not self._thread.is_alive():
                self._ready.clear()
                self._startup_error = None
                self._thread = threading.Thread(
                    target=self._run, name='telestore-telegram-session-owner', daemon=True,
                )
                self._thread.start()
        if not self._ready.wait(USER_SESSION_LOCK_TIMEOUT):
            raise TelegramSessionBusyError('Telegram session owner did not become ready in time.')
        if self._startup_error:
            raise self._startup_error

    def _run(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._semaphore = asyncio.Semaphore(self.max_transfers)
        except Exception as exc:
            self._startup_error = exc
            self._ready.set()
            self._loop.close()
            return
        self._ready.set()
        try:
            self._loop.run_forever()
        finally:
            if self._client:
                self._loop.run_until_complete(disconnect_client(self._client))
            self._loop.close()

    async def transfer(self, file_path, filename, chat_id, operation_token=None, *, before_publish=None):
        self._start()
        future = asyncio.run_coroutine_threadsafe(
            self._transfer(file_path, filename, chat_id, operation_token, before_publish=before_publish), self._loop,
        )
        return await asyncio.wrap_future(future)

    async def _transfer(self, file_path, filename, chat_id, operation_token=None, *, before_publish=None):
        async with self._semaphore:
            async with self._client_guard:
                if self._client is None:
                    self._client = await get_user_client()
                self._active_transfers += 1
            try:
                return await _upload_file_with_client(
                    self._client, file_path, filename, chat_id, operation_token, before_publish=before_publish,
                )
            finally:
                async with self._client_guard:
                    self._active_transfers -= 1
                    if not self._active_transfers:
                        client, self._client = self._client, None
                        await disconnect_client(client)

    def shutdown(self):
        with self._lifecycle_lock:
            loop, thread = self._loop, self._thread
            if not loop or not thread or not thread.is_alive():
                return
            loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=10)


_user_session_owner = TelegramUserSessionOwner()
atexit.register(_user_session_owner.shutdown)

async def create_telegram_channel_async(channel_name, *, reconcile=False):
    """
    Create a new Telegram channel using Telethon
    Returns: (chat_id, invite_link)
    """
    client: Any = await get_user_client()
    try:

        channel = None
        if reconcile:
            async for dialog in client.iter_dialogs():
                if dialog.is_channel and dialog.name == channel_name and getattr(dialog.entity, 'creator', False):
                    channel = dialog.entity
                    break
        if channel is None:
            result = await client(functions.channels.CreateChannelRequest(
                title=channel_name,
                about="TeleStore storage channel",
                megagroup=False,
            ))
            channel = result.chats[0]
        chat_id = str(channel.id)

        # Create an invite link
        invite_result = await client(functions.messages.ExportChatInviteRequest(
            peer=channel
        ))
        invite_link = invite_result.link

        return chat_id, invite_link

    except Exception as e:
        raise Exception(f"Failed to create channel: {str(e)}")
    finally:
        await disconnect_client(client)

def create_telegram_channel(channel_name, *, reconcile=False):
    """Synchronous wrapper for create_telegram_channel_async"""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(create_telegram_channel_async(channel_name, reconcile=reconcile))
    finally:
        loop.close()

async def add_bots_to_channel_async(chat_id, bot_usernames):
    """
    Add bots to a channel as admins
    """
    client: Any = await get_user_client()
    try:

        # Get the channel entity using the chat_id
        try:
            channel_id = int(chat_id)
            if not str(channel_id).startswith('-100'):
                channel_id = int(f'-100{channel_id}')

            channel = await client.get_entity(channel_id)
        except ValueError:
            dialogs = await client.get_dialogs()
            channel = None
            for dialog in dialogs:
                if dialog.id == int(chat_id) or str(dialog.id) == chat_id:
                    channel = dialog.entity
                    break

            if not channel:
                raise ValueError(f"Could not find channel with ID {chat_id}")

        success_count = 0
        for username in bot_usernames:
            try:
                bot = await client.get_entity(username)
                await client(functions.channels.EditAdminRequest(
                    channel=channel,
                    user_id=bot,
                    admin_rights=types.ChatAdminRights(
                        post_messages=True,
                        edit_messages=True,
                        delete_messages=True,
                        ban_users=False,
                        invite_users=True,
                        pin_messages=True,
                        add_admins=False,
                        manage_call=False
                    ),
                    rank="Bot Admin"
                ))
                success_count += 1
                await asyncio.sleep(1)

            except Exception as bot_error:
                print(f"Error adding bot {username}: {str(bot_error)}")
                continue

        if success_count == 0 and bot_usernames:
            raise Exception("Failed to add any bots to the channel")

        return True

    except Exception as e:
        raise Exception(f"Failed to add bots to channel: {str(e)}")
    finally:
        await disconnect_client(client)

def add_bots_to_channel(chat_id):
    """Synchronous wrapper for add_bots_to_channel_async"""
    from core.models import Bot
    bots = Bot.objects.filter(is_active=True)
    bot_usernames = [bot.username for bot in bots]

    if not bot_usernames:
        return False

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(add_bots_to_channel_async(chat_id, bot_usernames))
    finally:
        loop.close()

async def check_channel_availability_async(chat_id):
    """Check if a channel is still accessible"""
    client: Any = await get_user_client()
    try:
        await client.get_entity(int(chat_id))
        return True
    except ChannelPrivateError:
        return False
    except Exception:
        return False
    finally:
        await disconnect_client(client)

def check_channel_availability(chat_id):
    """Synchronous wrapper for check_channel_availability_async"""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(check_channel_availability_async(chat_id))
    finally:
        loop.close()

def _raise_for_telegram_response(response):
    try:
        payload = response.json()
    except Exception:
        payload = None

    description = None
    if payload:
        description = payload.get("description") or payload.get("error")
    text = description or response.text
    lowered = (text or "").lower()

    if "chat not found" in lowered or "chat_id_invalid" in lowered or "channel_invalid" in lowered:
        raise ChatNotFoundError(text or "Chat not found or bot is not in the channel")

    if payload and not payload.get("ok", True):
        raise Exception(text or "Telegram API error")

    if not response.ok:
        raise Exception(text or "Telegram API error")


def upload_file_to_telegram(file_path, mime_type, bot_token, chat_id, operation_token=None):
    """Upload a file to Telegram using a bot as a document."""
    if not str(chat_id).startswith('-100'):
        chat_id = f'-100{chat_id}'

    method = 'sendDocument'
    url = telegram_bot_api_url(bot_token, method)
    payload = {'chat_id': chat_id}
    if operation_token:
        payload['caption'] = f'TeleStore operation:{operation_token}'
    try:
        if getattr(settings, 'TELEGRAM_LOCAL_BOT_API_USE_FILE_URI', False):
            payload['document'] = Path(file_path).resolve().as_uri()
            response = requests.post(url, data=payload, timeout=TELEGRAM_HTTP_TIMEOUT)
        else:
            with open(file_path, 'rb') as file_handle:
                # httpx streams multipart bodies from disk even for large gateway uploads.
                response = httpx.post(url, data=payload, files={'document': file_handle},
                                      timeout=TELEGRAM_HTTP_TIMEOUT)
        result = response.json()
    except (requests.RequestException, httpx.HTTPError, ValueError):
        raise TelegramSendOutcomeUnknown('Telegram did not confirm the upload.') from None
    if isinstance(result, dict) and result.get('ok') is False and 400 <= response.status_code < 500:
        _raise_for_telegram_response(response)
    try:
        file_id = result['result']['document']['file_id']
        message_id = result['result']['message_id']
    except (KeyError, TypeError):
        raise TelegramSendOutcomeUnknown('Telegram returned an incomplete upload receipt.') from None

    from django.db.models import F
    from core.models import Bot
    try:
        Bot.objects.filter(token=bot_token).update(file_count=F('file_count') + 1)
    except Exception:
        logger.warning('Unable to update upload counter after confirmed send')
    return file_id, message_id


# Pauses before repeating a read whose connection to Telegram was dropped.
TELEGRAM_READ_RETRY_DELAYS = (0.2, 0.8)


def telegram_get(url, **kwargs):
    """GET from Telegram, repeating a dropped connection.

    Only for reads: a send must not be repeated blindly. Slow answers are not
    repeated, so a caller never waits for several full timeouts. The URL holds
    the bot token, so neither it nor the exception text is logged.
    """
    for delay in (*TELEGRAM_READ_RETRY_DELAYS, None):
        try:
            return requests.get(url, **kwargs)
        except requests.Timeout:
            raise
        except requests.ConnectionError as error:
            if delay is None:
                raise
            logger.warning('Telegram connection dropped (%s); trying again', failure_kind(error))
            time.sleep(delay)


def failure_kind(error):
    """Name an exception and its causes without its text, which may hold a bot token."""
    names = []
    while error is not None and len(names) < 6:
        names.append(type(error).__name__)
        error = error.__cause__ or error.__context__
    return ' < '.join(names)


def get_file_from_telegram(file_id, bot_token):
    """Get a file URL from Telegram using a bot"""
    url = telegram_bot_api_url(bot_token, 'getFile')
    params = {"file_id": file_id}
    response = telegram_get(url, params=params, timeout=TELEGRAM_HTTP_TIMEOUT)
    _raise_for_telegram_response(response)
    result = response.json()
    file_path = result["result"]["file_path"]
    return telegram_bot_file_url(bot_token, file_path)

def ensure_bot_in_channel(bot_token, chat_id):
    """Check if a bot is in a channel and add it if not"""
    url = telegram_bot_api_url(bot_token, 'getChat')
    formatted_chat_id = chat_id if str(chat_id).startswith('-100') else f'-100{chat_id}'
    response = requests.post(url, data={'chat_id': formatted_chat_id}, timeout=TELEGRAM_HTTP_TIMEOUT)

    if response.ok:
        return True

    try:
        from core.models import Bot
        bot = Bot.objects.get(token=bot_token)
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        result = loop.run_until_complete(add_bots_to_channel_async(chat_id, [bot.username]))
        loop.close()
        return result
    except Exception as e:
        raise Exception(f"Failed to add bot to channel: {str(e)}")


def bot_cooldown_cache_key(bot_id):
    return f"telestore:bot-cooldown:{bot_id}"


def bot_membership_cache_key(bot_id, chat_id):
    return f"telestore:bot-membership:{bot_id}:{chat_id}"


def mark_bot_cooldown(bot, reason="upload_failed"):
    cache.set(bot_cooldown_cache_key(bot.id), reason, timeout=BOT_COOLDOWN_SECONDS)


def clear_bot_cooldown(bot):
    cache.delete(bot_cooldown_cache_key(bot.id))


def is_bot_available(bot):
    return not cache.get(bot_cooldown_cache_key(bot.id))


def mark_bot_channel_membership(bot, chat_id):
    cache.set(bot_membership_cache_key(bot.id, chat_id), True, timeout=BOT_MEMBERSHIP_CACHE_SECONDS)


def invalidate_bot_channel_membership(bot, chat_id):
    cache.delete(bot_membership_cache_key(bot.id, chat_id))


def ensure_bot_ready_for_channel(bot, chat_id):
    if cache.get(bot_membership_cache_key(bot.id, chat_id)):
        return True
    ensure_bot_in_channel(bot.token, chat_id)
    mark_bot_channel_membership(bot, chat_id)
    return True


def select_upload_bot():
    from core.models import Bot
    for bot in Bot.objects.filter(is_active=True).order_by('file_count', 'id'):
        if is_bot_available(bot):
            return bot
    return None


def upload_file_with_bot_pool(file_path, mime_type, chat_id, max_attempts=None, bot=None, operation_token=None):
    from core.models import Bot

    if max_attempts is None:
        max_attempts = BOT_POOL_MAX_ATTEMPTS
    if max_attempts <= 0:
        raise ValueError("max_attempts must be greater than zero")

    active_bots = [bot] if bot is not None else list(Bot.objects.filter(is_active=True).order_by('file_count', 'id'))
    if not active_bots:
        raise Exception("No active Telegram bot is available for upload")

    logger.info(
        "Bot-pool upload starting chat_id=%s active_bots=%s max_attempts=%s",
        chat_id,
        len(active_bots),
        max_attempts,
    )
    attempted_ids = []
    last_error = None
    for bot in active_bots:
        if len(attempted_ids) >= max_attempts:
            break
        if not is_bot_available(bot):
            logger.info("Bot-pool skipping bot_id=%s username=%s due to cooldown", bot.id, bot.username)
            continue

        attempted_ids.append(bot.id)
        try:
            logger.info(
                "Bot-pool attempt=%s bot_id=%s username=%s chat_id=%s",
                len(attempted_ids),
                bot.id,
                bot.username,
                chat_id,
            )
            ensure_bot_ready_for_channel(bot, chat_id)
            file_id, message_id = upload_file_to_telegram(file_path, mime_type, bot.token, chat_id, operation_token)
            try:
                clear_bot_cooldown(bot)
                mark_bot_channel_membership(bot, chat_id)
            except Exception:
                logger.warning('Unable to update bot health cache after confirmed send id=%s', bot.pk)
            logger.info(
                "Bot-pool upload success bot_id=%s username=%s file_id=%s message_id=%s",
                bot.id,
                bot.username,
                file_id,
                message_id,
            )
            return file_id, message_id, bot
        except TelegramSendOutcomeUnknown:
            raise
        except Exception as exc:
            if isinstance(exc, requests.RequestException):
                exc = RuntimeError("Telegram bot preflight request failed")
            last_error = exc
            invalidate_bot_channel_membership(bot, chat_id)
            mark_bot_cooldown(bot, str(exc))
            logger.warning(
                "Bot-pool upload failed bot_id=%s username=%s attempt=%s error=%s",
                bot.id,
                bot.username,
                len(attempted_ids),
                exc,
            )

    if last_error:
        logger.error(
            "Bot-pool exhausted attempts=%s active_bots=%s chat_id=%s error=%s",
            len(attempted_ids),
            len(active_bots),
            chat_id,
            last_error,
        )
        raise last_error
    raise Exception("No active Telegram bot is available for upload")

class _FloodGate:
    """Shared FloodWait pause for the part workers of one transfer.

    Telethon sleeps through short waits itself (below the client's
    flood_sleep_threshold). Longer waits arrive here as FloodWaitError: every
    worker pauses until the wait (plus a little jitter) has passed, then resends
    its part. Waits above TELEGRAM_FLOOD_WAIT_MAX_SECONDS, or more than
    TELEGRAM_FLOOD_WAIT_MAX_EVENTS waits in one transfer, are re-raised so the
    upload job's own retry/backoff policy takes over instead of holding a
    worker for a long time.
    """

    def __init__(self):
        self.resume_at = 0.0
        self.events = 0
        self.max_seconds = settings.TELEGRAM_FLOOD_WAIT_MAX_SECONDS
        self.max_events = settings.TELEGRAM_FLOOD_WAIT_MAX_EVENTS

    def hold(self, exc):
        seconds = max(0, int(getattr(exc, 'seconds', 0) or 0))
        self.events += 1
        if seconds > self.max_seconds or self.events > self.max_events:
            raise exc
        pause = seconds * (1 + 0.1 * random.random()) + random.random()
        loop = asyncio.get_running_loop()
        self.resume_at = max(self.resume_at, loop.time() + pause)
        logger.warning('Telegram FloodWait during part upload seconds=%s event=%s', seconds, self.events)

    async def wait(self):
        loop = asyncio.get_running_loop()
        while (delay := self.resume_at - loop.time()) > 0:
            await asyncio.sleep(delay)


async def _prepare_telegram_upload(client, file_path, filename):
    part_limit = settings.TELEGRAM_UPLOAD_PARTS_IN_FLIGHT
    if part_limit == 1:
        return await client.upload_file(file_path, file_name=filename)

    part_size = 512 * 1024
    part_timeout = settings.TELEGRAM_UPLOAD_PART_TIMEOUT_SECONDS
    with open(file_path, 'rb') as source:
        size = os.fstat(source.fileno()).st_size
        if size <= 10 * 1024**2:
            return await client.upload_file(source, file_size=size, file_name=filename)
        file_id = secrets.randbits(63)
        part_count = (size + part_size - 1) // part_size
        indices = iter(range(part_count))
        flood = _FloodGate()

        async def upload_parts():
            # Reads and index allocation have no await between them on the owner's loop.
            for index in indices:
                expected = min(part_size, size - index * part_size)
                part = source.read(expected)
                if len(part) != expected:
                    raise ValueError('Staged file size changed during Telegram transfer')
                request = functions.upload.SaveBigFilePartRequest(file_id, index, part_count, part)
                retried = False
                while True:
                    await flood.wait()
                    try:
                        async with asyncio.timeout(part_timeout):
                            if not await client(request):
                                raise ConnectionError('Telegram did not acknowledge an upload part')
                    except FloodWaitError as exc:
                        # Telegram asked every request on this session to back off;
                        # all part workers pause together, then the same part is resent.
                        flood.hold(exc)
                    except (ConnectionError, TimeoutError):
                        if retried:
                            raise
                        retried = True
                        # The same file ID and part index can be written again before publication.
                        await asyncio.sleep(1)
                    else:
                        break

        workers = [asyncio.create_task(upload_parts()) for _ in range(min(part_limit, part_count))]
        try:
            await asyncio.gather(*workers)
        finally:
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
        if source.read(1):
            raise ValueError('Staged file size changed during Telegram transfer')

    return types.InputFileBig(file_id, part_count, filename)


async def _upload_file_with_client(
    client, file_path, filename, chat_id, operation_token=None, *, before_publish=None,
) -> tuple[str, str]:
    try:
        channel_id = int(chat_id)
        if not str(channel_id).startswith('-100'):
            channel_id = int(f'-100{channel_id}')
        channel = await client.get_entity(channel_id)
    except ValueError:
        dialogs = await client.get_dialogs()
        channel = next(
            (dialog.entity for dialog in dialogs if dialog.id == int(chat_id) or str(dialog.id) == chat_id),
            None,
        )
        if not channel:
            raise ChatNotFoundError(f"Could not find channel with ID {chat_id}")

    file = file_path
    if before_publish is not None:
        # Parts are temporary. Only sending the resulting handle can publish a document.
        file = await _prepare_telegram_upload(client, file_path, filename)
        await before_publish()

    try:
        message = await client.send_file(
            channel,
            file=file,
            caption=f"Filename: {filename}\nTeleStore operation:{operation_token}" if operation_token else f"Filename: {filename}",
            force_document=True,
        )
        return str(message.media.document.id), str(message.id)
    except ChatNotFoundError:
        raise
    except Exception as exc:
        raise Exception(f"Failed to upload file via user client: {exc}") from exc


async def upload_file_via_user_client_async(file_path, filename, chat_id, operation_token=None) -> tuple[str, str]:
    """One-off client upload retained for backwards-compatible callers."""
    client: Any = await get_user_client()
    try:
        return await _upload_file_with_client(client, file_path, filename, chat_id, operation_token)
    except ChatNotFoundError:
        raise
    except Exception as exc:
        raise Exception(f"Failed to upload file via user client: {exc}") from exc
    finally:
        await disconnect_client(client)


async def upload_file_via_owned_session_async(
    file_path, filename, chat_id, operation_token=None, *, before_publish=None,
) -> tuple[str, str]:
    """Upload through the long-lived owner used by concurrent large-file workers."""
    return await _user_session_owner.transfer(file_path, filename, chat_id, operation_token, before_publish=before_publish)

def upload_file_via_user_client(file_path, filename, chat_id) -> tuple[str, str]:
    """Synchronous wrapper for upload_file_via_user_client_async."""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(upload_file_via_user_client_async(file_path, filename, chat_id))
    finally:
        loop.close()

async def download_file_via_user_client_async(message_id, chat_id):
    """Download a file from Telegram using the user client"""
    client: Any = await get_user_client()
    try:
        try:
            channel_id = int(chat_id)
            if not str(channel_id).startswith('-100'):
                channel_id = int(f'-100{channel_id}')
            channel = await client.get_entity(channel_id)
        except ValueError:
            dialogs = await client.get_dialogs()
            channel = None
            for dialog in dialogs:
                if dialog.id == int(chat_id) or str(dialog.id) == chat_id:
                    channel = dialog.entity
                    break
            if not channel:
                raise ChatNotFoundError(f"Could not find channel with ID {chat_id}")

        message = await client.get_messages(channel, ids=int(message_id))
        if not message or not message.media:
            raise ValueError(f"Message {message_id} not found or has no media")

        return await client.download_media(message, file=bytes)

    except ChatNotFoundError:
        raise
    except Exception as e:
        raise Exception(f"Failed to download file via user client: {str(e)}")
    finally:
        await disconnect_client(client)


async def find_message_by_operation_token_async(chat_id, operation_token, limit=100):
    """Find one exact TeleStore correlation marker in a bounded recent history."""
    client: Any = await get_user_client()
    marker = f'TeleStore operation:{operation_token}'
    receipt = None
    try:
        channel = await client.get_entity(int(chat_id))
        async for message in client.iter_messages(channel, limit=limit):
            caption = getattr(message, 'message', '') or ''
            if caption != marker and not (caption.startswith('Filename: ') and caption.endswith('\n' + marker)):
                continue
            document = getattr(getattr(message, 'media', None), 'document', None)
            if not document:
                continue
            if receipt is not None:
                return None
            receipt = {
                'message_id': int(message.id),
                'file_id': str(document.id),
                'transport': 'user_client_reconciled',
                'operation_id': str(operation_token),
                'size_bytes': document.size,
            }
        return receipt
    finally:
        await disconnect_client(client)


def find_message_by_operation_token(chat_id, operation_token, limit=100, *, timeout=30):
    return asyncio.run(asyncio.wait_for(
        find_message_by_operation_token_async(chat_id, operation_token, limit), timeout=timeout,
    ))

def download_file_via_user_client(message_id, chat_id):
    """Synchronous wrapper for download_file_via_user_client_async"""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(download_file_via_user_client_async(message_id, chat_id))
    finally:
        loop.close()


class _DownloadFailure:
    def __init__(self, error):
        self.error = error


class TelegramDownloadStream:
    """Bridge Telethon's async iterator to Django's synchronous WSGI stream."""

    _END = object()

    def __init__(self, message_id, chat_id, file_size, offset=0, length=None, chunk_size=None, owner=None):
        self.message_id = message_id
        self.chat_id = chat_id
        self.file_size = file_size
        self.offset = offset
        self.length = length
        self.chunk_size = chunk_size or DOWNLOAD_CHUNK_SIZE
        self.idle_timeout = settings.TELEGRAM_DOWNLOAD_IDLE_TIMEOUT_SECONDS
        if self.chunk_size <= 0:
            raise ValueError("chunk_size must be greater than zero")
        self._items = queue.Queue(maxsize=2)
        self._ready = threading.Event()
        self._stopped = threading.Event()
        self._startup_error = None
        # With an owner (core/download_login.py) the producer runs on the shared
        # connection's event loop, where nothing may block; otherwise it has its
        # own thread, loop and client.
        self._owner = owner
        self._thread = None if owner else threading.Thread(
            target=self._run, daemon=True, name="telegram-download",
        )
        self._producer_loop = None
        self._producer_task = None
        self._space = None

    def start(self):
        if self._owner:
            self._owner.submit(self._produce)
        else:
            self._thread.start()
        if not self._ready.wait(DOWNLOAD_START_TIMEOUT):
            self.close()
            raise TimeoutError("Storage provider did not start the download in time")
        if self._startup_error:
            self.close()
            raise self._startup_error
        return self

    def __iter__(self):
        return self

    def __next__(self):
        deadline = time.monotonic() + self.idle_timeout
        while not self._stopped.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.close()
                raise TimeoutError("Storage provider stopped delivering download data")
            try:
                item = self._items.get(timeout=min(remaining, 0.25))
                self._wake_producer()
                break
            except queue.Empty:
                continue
        if self._stopped.is_set():
            raise StopIteration
        if item is self._END:
            self.close()
            raise StopIteration
        if isinstance(item, _DownloadFailure):
            self.close()
            raise RuntimeError("Storage provider interrupted the download") from item.error
        return item

    def close(self):
        was_stopped = self._stopped.is_set()
        self._stopped.set()
        self._wake_producer()
        loop, task = self._producer_loop, self._producer_task
        if not was_stopped and loop is not None and task is not None and not task.done():
            def cancel_producer():
                # The producer might have begun disconnecting while this callback was queued.
                if self._producer_task is task:
                    task.cancel()

            try:
                loop.call_soon_threadsafe(cancel_producer)
            except RuntimeError:
                pass  # Producer already closed its loop.
        if self._thread is not None and self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout=1)

    def _put(self, item):
        while not self._stopped.is_set():
            try:
                self._items.put(item, timeout=0.1)
                return True
            except queue.Full:
                continue
        return False

    async def _emit(self, item):
        """_put() for the shared event loop: waits without blocking other downloads."""
        if not self._owner:
            return self._put(item)
        while not self._stopped.is_set():
            try:
                self._items.put_nowait(item)
                return True
            except queue.Full:
                self._space.clear()
                if self._items.full():  # the reader may have taken one just before clear()
                    await self._space.wait()
        return False

    def _wake_producer(self):
        """The reader took an item: let a producer on the shared event loop continue."""
        if self._owner and self._space is not None:
            try:
                self._producer_loop.call_soon_threadsafe(self._space.set)
            except RuntimeError:
                pass  # The owner has shut down.

    async def _release(self, client, chunks, error):
        if not self._owner:
            await disconnect_client(client)
            return
        try:
            # Hand back Telethon's per-datacentre sender; the client stays open.
            close = getattr(chunks, "close", None) or getattr(chunks, "aclose", None)
            if close is not None:
                await close()
        except Exception as exc:
            logger.debug("Telegram download iterator cleanup error_type=%s", type(exc).__name__)
        finally:
            self._owner.give_back(rejected=error is not None and login_rejected(error))

    def _run(self):
        asyncio.run(self._produce())

    async def _produce(self):
        self._producer_loop = asyncio.get_running_loop()
        self._space = asyncio.Event()
        self._producer_task = asyncio.current_task()
        if self._stopped.is_set():
            return
        client = None
        chunks = None
        failure = None
        stream_started = False
        bytes_streamed = 0
        error_name = None
        started_at = time.monotonic()
        try:
            client = await (self._owner.borrow() if self._owner else get_user_client())
            channel_id = int(self.chat_id)
            if not str(channel_id).startswith("-100"):
                channel_id = int(f"-100{channel_id}")
            try:
                channel = await client.get_entity(channel_id)
            except ValueError:
                dialogs = await client.get_dialogs()
                channel = next(
                    (
                        dialog.entity for dialog in dialogs
                        # Stored ids may lack the -100 prefix that dialog ids carry.
                        if dialog.id in (int(self.chat_id), channel_id)
                    ),
                    None,
                )
                if channel is None:
                    raise ChatNotFoundError(f"Could not find channel with ID {self.chat_id}")

            message = await client.get_messages(channel, ids=int(self.message_id))
            if not message or not message.media:
                raise ValueError(f"Message {self.message_id} not found or has no media")
            document = getattr(message.media, "document", None)
            provider_size = getattr(document, "size", None)
            if provider_size is not None and int(provider_size) != self.file_size:
                raise ValueError("Stored file size does not match the Telegram message")

            self._ready.set()
            stream_started = True
            remaining = self.length if self.length is not None else max(0, self.file_size - self.offset)
            chunks = client.iter_download(
                message.media,
                offset=self.offset,
                request_size=self.chunk_size,
                file_size=self.file_size,
            )
            async for chunk in chunks:
                if self._stopped.is_set() or remaining == 0:
                    break
                chunk = chunk[:remaining]
                if chunk and not await self._emit(bytes(chunk)):
                    break
                bytes_streamed += len(chunk)
                remaining -= len(chunk)
                if remaining == 0:
                    break
            if remaining and not self._stopped.is_set():
                raise OSError("Storage provider ended the download before delivering its declared length")
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            error_name = type(exc).__name__
            failure = exc
            if not stream_started:
                if self._owner and login_rejected(exc):
                    self._startup_error = DownloadLoginUnavailable('login_needed')
                else:
                    self._startup_error = exc
                self._ready.set()
            else:
                await self._emit(_DownloadFailure(exc))
        finally:
            self._producer_task = None
            if client is not None:
                try:
                    await self._release(client, chunks, failure)
                except Exception as exc:
                    logger.warning("Telegram download cleanup failed error_type=%s", type(exc).__name__)
            logger.info(
                "User-client download finished bytes=%s duration_seconds=%.3f cancelled=%s error_type=%s",
                bytes_streamed,
                time.monotonic() - started_at,
                self._stopped.is_set(),
                error_name,
            )
            self._ready.set()
            await self._emit(self._END)


def stream_file_via_user_client(message_id, chat_id, file_size, offset=0, length=None, chunk_size=None):
    """Return a bounded-memory iterable over a Telegram message's media bytes."""
    def start(owner):
        return TelegramDownloadStream(
            message_id=message_id,
            chat_id=chat_id,
            file_size=file_size,
            offset=offset,
            length=length,
            chunk_size=chunk_size,
            owner=owner,
        ).start()

    owner = get_owner()
    if owner is not None:
        try:
            return start(owner)
        except DownloadLoginUnavailable as exc:
            report_unavailable(exc.reason)
    return start(None)

async def forward_message_via_user_client_async(message_id, from_chat_id, to_chat_id):
    """Forward a message from one channel to another using the user client"""
    client: Any = await get_user_client()
    try:
        from_channel = await client.get_entity(int(from_chat_id))
        to_channel = await client.get_entity(int(to_chat_id))
        new_message = await client.forward_messages(to_channel, message_id, from_channel)
        if isinstance(new_message, (list, tuple)):
            return str(new_message[0].id) if new_message else ""
        return str(new_message.id)
    except Exception as e:
        raise Exception(f"Failed to forward message via user client: {str(e)}")
    finally:
        await disconnect_client(client)

def forward_message_via_user_client(message_id, from_chat_id, to_chat_id):
    """Synchronous wrapper for forward_message_via_user_client_async"""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(forward_message_via_user_client_async(message_id, from_chat_id, to_chat_id))
    finally:
        loop.close()

def delete_message_via_user_client(chat_id, message_id):
    """Synchronous wrapper for delete_message_via_user_client_async"""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(delete_message_via_user_client_async(chat_id, message_id))
    finally:
        loop.close()

def delete_message_via_bot(chat_id, message_id, bot_token):
    """Delete a message from a channel using a bot"""
    url = telegram_bot_api_url(bot_token, 'deleteMessage')
    if not str(chat_id).startswith('-100'):
        chat_id = f'-100{chat_id}'
    params = {'chat_id': chat_id, 'message_id': message_id}
    response = requests.post(url, params=params, timeout=TELEGRAM_HTTP_TIMEOUT)
    data = response.json()
    if not data.get('ok'):
        raise Exception(f"Failed to delete message via bot: {data.get('description')}")
    return True

async def delete_message_via_user_client_async(chat_id, message_id):
    """Delete a message from a channel using the user client"""
    client: Any = await get_user_client()
    try:
        chat_id = int(f'-100{chat_id}') if not str(chat_id).startswith('-100') else int(chat_id)
        await client.delete_messages(chat_id, message_id)
        return True
    except Exception as e:
        raise Exception(f"Failed to delete message via user client: {str(e)}")
    finally:
        await disconnect_client(client)
