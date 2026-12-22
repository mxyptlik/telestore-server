"""Telegram operations used by split files, behind one replaceable object.

Production uses ``TelegramPartTransport`` (the owner's user session through
core.telegram_utils). Tests install a fake with ``set_transport`` so no test
ever reaches Telegram; the fake can be scripted to fail, FloodWait, time out
or duplicate a message.

Outcome rules (they matter for INV-PRT-007):

* ``PartFloodWait`` and ``PartSendFailed`` mean Telegram did not publish the
  message: the part may go back to "staged" and be retried.
* ``PartOutcomeUnknown`` means the message may exist. The part stays
  "transferring" until its lease expires; recovery then looks the message up
  by the part's operation token before anything else happens.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Callable, Iterable, Optional


class PartTransferError(Exception):
    code = 'part_transfer_failed'


class PartFloodWait(PartTransferError):
    code = 'telegram_flood_wait'

    def __init__(self, seconds):
        super().__init__(f'Telegram asked to wait {seconds} seconds')
        self.seconds = max(0, int(seconds or 0))


class PartSendFailed(PartTransferError):
    """Confirmed: nothing was published."""
    code = 'telegram_send_failed'


class PartOutcomeUnknown(PartTransferError):
    """The request may or may not have published a message."""
    code = 'telegram_outcome_unknown'


@dataclass(frozen=True)
class SentPart:
    message_id: int
    file_id: str
    document_id: str
    size: int


@dataclass(frozen=True)
class FoundMessage:
    message_id: int
    file_id: str
    document_id: str
    size: int


def _find_cause(exc, kind):
    seen = set()
    while exc is not None and id(exc) not in seen:
        if isinstance(exc, kind):
            return exc
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__
    return None


def operation_marker(token) -> str:
    return f'TeleStore operation:{token}'


class TelegramPartTransport:
    """The real Telegram transport (owner user session)."""

    def upload(self, path, filename, chat_id, operation_token, *, before_publish: Optional[Callable[[], None]] = None) -> SentPart:
        from telethon.errors import FloodWaitError
        from core.telegram_utils import upload_file_via_owned_session_async

        published = {'started': False}

        async def mark():
            published['started'] = True
            if before_publish is not None:
                await asyncio.to_thread(before_publish)

        loop = asyncio.new_event_loop()
        try:
            asyncio.set_event_loop(loop)
            document_id, message_id = loop.run_until_complete(upload_file_via_owned_session_async(
                path, filename, chat_id, operation_token=str(operation_token), before_publish=mark))
        except Exception as exc:
            flood = _find_cause(exc, FloodWaitError)
            if flood is not None:
                raise PartFloodWait(getattr(flood, 'seconds', 0)) from exc
            if published['started']:
                raise PartOutcomeUnknown(type(exc).__name__) from exc
            raise PartSendFailed(type(exc).__name__) from exc
        finally:
            loop.close()
        import os
        return SentPart(int(message_id), str(document_id), str(document_id), os.path.getsize(path))

    def find(self, chat_id, operation_token, *, limit=200) -> list[FoundMessage]:
        """Every message in the recent history carrying this operation token."""
        from core.telegram_utils import disconnect_client, get_user_client

        marker = operation_marker(operation_token)

        async def run():
            client = await get_user_client()
            found = []
            try:
                channel = await client.get_entity(int(chat_id))
                async for message in client.iter_messages(channel, limit=limit):
                    caption = getattr(message, 'message', '') or ''
                    if caption != marker and not caption.endswith('\n' + marker):
                        continue
                    document = getattr(getattr(message, 'media', None), 'document', None)
                    if document is None:
                        continue
                    found.append(FoundMessage(int(message.id), str(document.id), str(document.id), int(document.size)))
                return found
            finally:
                await disconnect_client(client)

        return asyncio.run(asyncio.wait_for(run(), timeout=60))

    def inspect(self, chat_id, message_id) -> Optional[dict]:
        """{'size', 'document_id'} for an existing media message, None when confirmed absent."""
        from core.telegram_utils import disconnect_client, get_user_client

        async def run():
            client = await get_user_client()
            try:
                entity = await client.get_entity(int(chat_id))
                message = await client.get_messages(entity, ids=int(message_id))
                if not message or not message.media:
                    return None
                document = getattr(message, 'document', None)
                size = getattr(getattr(message, 'file', None), 'size', None)
                return {'size': size, 'document_id': str(getattr(document, 'id', '') or '')}
            finally:
                await disconnect_client(client)

        return asyncio.run(run())

    def forward(self, message_id, from_chat_id, to_chat_id) -> int:
        from core.telegram_utils import forward_message_via_user_client
        return int(forward_message_via_user_client(message_id, from_chat_id, to_chat_id))

    def delete(self, chat_id, message_id) -> None:
        from core.telegram_utils import delete_message_via_user_client
        delete_message_via_user_client(chat_id, message_id)

    def stream(self, chat_id, message_id, part_size, offset, length) -> Iterable[bytes]:
        """Offset download inside one part message (bounded memory, closeable)."""
        from core.telegram_utils import stream_file_via_user_client
        return stream_file_via_user_client(message_id, chat_id, part_size, offset=offset, length=length)


_transport = None


def get_transport():
    global _transport
    if _transport is None:
        _transport = TelegramPartTransport()
    return _transport


def set_transport(transport):
    """Install a transport (tests). Returns the previous one."""
    global _transport
    previous, _transport = _transport, transport
    return previous
