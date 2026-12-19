"""Container-side live drill. Invoked by run.py, never against an existing database."""
import asyncio
import hashlib
import json
import logging
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import django

django.setup()

import boto3
import requests
from django.conf import settings
from telethon import TelegramClient, functions
from core.models import APIKey, Bot, DiningRoom, DiningRoomMember, StoredFile, TelegramChannel, UploadJob, User
from core.telegram_utils import (
    add_bots_to_channel_async, disconnect_client, get_user_client,
    stream_file_via_user_client, telegram_bot_api_url,
    upload_file_via_owned_session_async,
)


logging.disable(logging.CRITICAL)
ROOT = Path("/qa")
MARKER = ROOT / "channel.json"
RESULT = ROOT / "result.json"
SOURCE = ROOT / "source.bin"
DOWNLOAD = ROOT / "download.bin"
SIZE = int(os.environ["QA_BYTES"])
SECONDS = int(os.environ["QA_SECONDS"])
MODE = os.environ["QA_MODE"]
TRANSPORT = os.environ.get("QA_TRANSPORT", "auto")
BASE = "http://web:8000"


def report(message):
    print(message, flush=True)


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def generate():
    digest = hashlib.sha256()
    block = hashlib.shake_128(b"TeleStore generated QA fixture").digest(1024**2)
    remaining = SIZE
    with SOURCE.open("xb") as output:
        index = 0
        while remaining:
            chunk = (index.to_bytes(8, "big") + block[8:])[:remaining]
            output.write(chunk)
            digest.update(chunk)
            remaining -= len(chunk)
            index += 1
    require(SOURCE.stat().st_size == SIZE, "Fixture size mismatch")
    report(f"Generated {SIZE:,} bytes; SHA-256 {digest.hexdigest()}")
    return digest.hexdigest()


async def create_channel():
    title = "TeleStore QA " + uuid4().hex[:12]
    client = await get_user_client()
    try:
        result = await client(functions.channels.CreateChannelRequest(
            title=title, about="Disposable generated-file transfer test", megagroup=False,
        ))
        chat = "-100" + str(result.chats[0].id)
        MARKER.write_text(json.dumps({"id": chat, "title": title}), encoding="utf-8")
        return chat, title
    finally:
        await disconnect_client(client)


async def remove_channel():
    if not MARKER.exists():
        return
    marker = json.loads(MARKER.read_text(encoding="utf-8"))
    client = await get_user_client()
    try:
        channel = await client.get_entity(int(marker["id"]))
        require(channel.title == marker["title"] and channel.title.startswith("TeleStore QA ")
                and not channel.username, "Channel identity changed; refusing deletion")
        await client(functions.channels.DeleteChannelRequest(channel))
        MARKER.unlink()
        report("Telegram confirmed deletion of the disposable private channel.")
    finally:
        await disconnect_client(client)


async def verify_provider(message_id, chat, count=1):
    client = await get_user_client()
    try:
        channel = await client.get_entity(int(chat))
        documents = [message async for message in client.iter_messages(channel)
                     if message.document]
        require(len(documents) == count, "Unexpected number of Telegram documents")
        result = next((item for item in documents if item.id == int(message_id)), None)
        require(result is not None, "Expected provider message missing")
        require(result.id == int(message_id) and result.document.size == SIZE,
                "Provider receipt ID or size mismatch")
    finally:
        await disconnect_client(client)


def verify_stream(message, chat, expected):
    digest = hashlib.sha256()
    received = 0
    start = time.monotonic()
    milestone = 64 * 1024**2
    stream = stream_file_via_user_client(int(message), chat, SIZE)
    try:
        for chunk in stream:
            digest.update(chunk)
            received += len(chunk)
            if received >= milestone:
                report(f"Telegram download: {received:,}/{SIZE:,} bytes")
                milestone += 64 * 1024**2
            if time.monotonic() - start > SECONDS:
                raise TimeoutError("Download time budget exceeded")
    finally:
        stream.close()
    require(received == SIZE and digest.hexdigest() == expected, "Download hash or size mismatch")
    report(f"Verified download in {time.monotonic() - start:.1f}s")


def direct(chat, expected):
    acknowledged = set()
    original_call = TelegramClient.__call__

    async def observe(client, request, *args, **kwargs):
        response = await original_call(client, request, *args, **kwargs)
        if isinstance(request, functions.upload.SaveBigFilePartRequest) and response:
            acknowledged.add(request.file_part)
            if len(acknowledged) == request.file_total_parts or len(acknowledged) % 64 == 0:
                report(f"Telegram upload: {len(acknowledged)}/{request.file_total_parts} parts acknowledged")
        return response

    async def before_publish():
        report("All temporary parts acknowledged; publishing the document.")

    async def upload():
        return await asyncio.wait_for(
            upload_file_via_owned_session_async(str(SOURCE), SOURCE.name, chat,
                                                operation_token=str(uuid4()), before_publish=before_publish),
            timeout=SECONDS,
        )

    started = time.monotonic()
    with patch.object(TelegramClient, "__call__", observe):
        _, message = asyncio.run(upload())
    report(f"Telegram document acknowledged in {time.monotonic() - started:.1f}s")
    asyncio.run(verify_provider(message, chat))
    verify_stream(message, chat, expected)


def wait_ready():
    for _ in range(120):
        try:
            if requests.get("http://web:8000/readyz/", timeout=4).status_code == 200:
                return
        except requests.RequestException:
            pass
        time.sleep(2)
    raise TimeoutError("Isolated service did not become ready")


def create_bucket():
    client = boto3.client(
        "s3", endpoint_url=settings.UPLOAD_STAGING_S3_ENDPOINT,
        region_name=settings.UPLOAD_STAGING_S3_REGION,
        aws_access_key_id=settings.UPLOAD_STAGING_S3_ACCESS_KEY_ID,
        aws_secret_access_key=settings.UPLOAD_STAGING_S3_SECRET_ACCESS_KEY,
    )
    for _ in range(45):
        try:
            client.create_bucket(Bucket=settings.UPLOAD_STAGING_S3_BUCKET)
            client.head_bucket(Bucket=settings.UPLOAD_STAGING_S3_BUCKET)
            report("Isolated MinIO bucket ready.")
            return
        except Exception:
            time.sleep(2)
    raise RuntimeError("MinIO did not become ready")


def prepare_fixtures(chat, title):
    require(User.objects.count() == 0 and UploadJob.objects.count() == 0,
            "Expected an empty disposable database")
    needs_bot = TRANSPORT in ("single-bot", "pool") or (TRANSPORT == "auto" and SIZE <= settings.BOT_UPLOAD_MAX_SIZE)
    if needs_bot:
        tokens = [settings.TELEGRAM_BOT_TOKEN]
        if TRANSPORT == "pool":
            tokens.extend(value.strip() for value in os.environ.get("QA_POOL_TOKENS", "").split(",") if value.strip())
        tokens = list(dict.fromkeys(tokens))
        require(TRANSPORT != "pool" or len(tokens) >= 2, "Pool requires two genuine bot tokens")
        usernames = []
        for token in tokens:
            response = requests.get(telegram_bot_api_url(token, "getMe"), timeout=30)
            require(response.ok and response.json().get("ok"), "A configured bot rejected authorization")
            username = response.json()["result"]["username"]
            require(username not in usernames, "Pool tokens must identify distinct bots")
            Bot.objects.create(token=token, name="Disposable QA bot", username=username)
            usernames.append(username)
        require(asyncio.run(add_bots_to_channel_async(chat, usernames)), "Could not add bots to private channel")
    channel = TelegramChannel.objects.create(name=title, chat_id=chat)
    room = DiningRoom.objects.create(name=title, current_channel=channel)
    password = uuid4().hex
    user = User.objects.create_user(username="live-transfer-fixture", email="live-qa@example.invalid", password=password)
    DiningRoomMember.objects.create(user=user, dining_room=room)
    key = APIKey.generate_key()
    APIKey.objects.create(user=user, key=key)
    return key, password


def sdk_once(key, filename, expected):
    from telestore import TeleStoreClient
    request_key = str(uuid4())
    started = time.monotonic()
    with TeleStoreClient(api_key=key, base_url="http://web:8000", timeout=600,
                         upload_wait_timeout=SECONDS, poll_interval=10) as sdk:
        if MODE.endswith("resumable"):
            original_patch = sdk._session.patch
            lost_response = False
            def track_patch(*args, **kwargs):
                nonlocal lost_response
                response = original_patch(*args, **kwargs)
                if response.ok:
                    offset = response.headers.get("Upload-Offset")
                    if offset and not lost_response:
                        lost_response = True
                        report("Discarding the first successful chunk acknowledgment to exercise SDK recovery.")
                        response.close()
                        raise requests.ConnectionError("Synthetic lost acknowledgment")
                    if offset and (int(offset) % (64 * 1024**2) == 0 or int(offset) == SIZE):
                        report(f"SDK receipt acknowledged {int(offset):,}/{SIZE:,} bytes")
                return response
            sdk._session.patch = track_patch
            job = sdk.upload_resumable_async(SOURCE, filename=filename, idempotency_key=request_key)
            require(lost_response, "SDK interruption test did not exercise a successful chunk")
        else:
            report("Submitting multipart request.")
            job = sdk.upload_async(SOURCE, filename=filename, idempotency_key=request_key)
        task = job["task_id"]
        require(sdk.get_upload_request_status(request_key)["task_id"] == task,
                "Idempotency request did not resolve to the existing task")
        report(f"SDK acceptance in {time.monotonic() - started:.1f}s; waiting for Telegram.")
        original_status = sdk._get_upload_status
        last = 0
        def track_status(url):
            nonlocal last
            status = original_status(url)
            if time.monotonic() - last >= 60:
                report(f"Worker: {status.get('phase', status.get('status', 'unknown'))}; elapsed {time.monotonic() - started:.0f}s")
                last = time.monotonic()
            return status
        sdk._get_upload_status = track_status
        record = sdk.wait_for_upload(task)
        original_get = sdk._session.get
        def track_download(*args, **kwargs):
            response = original_get(*args, **kwargs)
            original_chunks = response.iter_content
            def chunks(*chunk_args, **chunk_kwargs):
                received = 0
                milestone = 64 * 1024**2
                download_started = time.monotonic()
                for chunk in original_chunks(*chunk_args, **chunk_kwargs):
                    received += len(chunk)
                    if received >= milestone or received == SIZE:
                        report(f"SDK download: {received:,}/{SIZE:,} bytes")
                        milestone += 64 * 1024**2
                    if time.monotonic() - download_started > SECONDS:
                        raise TimeoutError("SDK download time budget exceeded")
                    yield chunk
            response.iter_content = chunks
            return response
        sdk._session.get = track_download
        saved = sdk.download(record.file_id, destination=DOWNLOAD)
        with Path(saved).open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        require(Path(saved).stat().st_size == SIZE and actual == expected, "SDK download size or hash mismatch")
    return record.file_id


def checked(response, expected_status=(200,)):
    require(response.status_code in expected_status, f"HTTP {response.status_code}; expected {expected_status}")
    return response.json()


def http_download(session, file_id, expected):
    digest = hashlib.sha256()
    received = 0
    milestone = 64 * 1024**2
    start = time.monotonic()
    with session.get(f"{BASE}/files/download/{file_id}/", stream=True, timeout=600) as response:
        require(response.status_code == 200, f"Download HTTP {response.status_code}")
        for chunk in response.iter_content(1024**2):
            digest.update(chunk)
            received += len(chunk)
            if received >= milestone or received == SIZE:
                report(f"HTTP download: {received:,}/{SIZE:,} bytes")
                milestone += 64 * 1024**2
            if time.monotonic() - start > SECONDS:
                raise TimeoutError("HTTP download time budget exceeded")
    require(received == SIZE and digest.hexdigest() == expected, "HTTP download size or hash mismatch")


def ui_once(password, filename, expected):
    with requests.Session() as browser:
        checked(browser.get(f"{BASE}/auth/csrf/", timeout=30))
        browser.headers["X-CSRFToken"] = browser.cookies["csrftoken"]
        checked(browser.post(f"{BASE}/auth/login/json/", data={
            "email": "live-qa@example.invalid", "password": password,
        }, timeout=30))
        browser.headers["X-CSRFToken"] = browser.cookies["csrftoken"]
        receipt = checked(browser.post(f"{BASE}/files/upload/resumable/", json={
            "filename": filename, "size_bytes": SIZE, "mime_type": "application/octet-stream",
        }, timeout=60), (200, 201))
        endpoint = f"{BASE}/files/upload/resumable/{receipt['upload_id']}/"
        offset = receipt["offset"]
        chunk_size = min(receipt["chunk_max_bytes"], 8 * 1024**2)
        with SOURCE.open("rb") as stream:
            stream.seek(offset)
            while offset < SIZE:
                chunk = stream.read(min(chunk_size, SIZE - offset))
                response = checked(browser.patch(endpoint, data=chunk, headers={
                    "Content-Type": "application/offset+octet-stream", "Upload-Offset": str(offset),
                }, timeout=600))
                require(response["offset"] == offset + len(chunk), "Browser receipt offset mismatch")
                if offset == 0:
                    # Treat the first accepted response as lost; recover using the browser HEAD contract.
                    recovered = browser.head(endpoint, timeout=60)
                    require(recovered.status_code == 204, "Browser receipt lookup failed")
                    require(int(recovered.headers["Upload-Offset"]) == len(chunk), "Browser offset recovery mismatch")
                    report("Browser recovered the first acknowledged chunk using HEAD.")
                offset = response["offset"]
                if offset == SIZE or offset % (64 * 1024**2) == 0:
                    report(f"Browser receipt: {offset:,}/{SIZE:,} bytes")
        job = checked(browser.post(endpoint + "complete/", timeout=600), (200, 202))
        task = job["task_id"]
        # Replay completion to confirm the same durable job identity.
        replay = checked(browser.post(endpoint + "complete/", timeout=600), (200, 202))
        require(replay["task_id"] == task, "Browser completion created a second task")
        deadline = time.monotonic() + SECONDS
        while time.monotonic() < deadline:
            status = checked(browser.get(f"{BASE}/files/upload/status/{task}/", timeout=60))
            if status["status"] == "success":
                file_id = status["file_id"]
                break
            require(status["status"] != "failed" and not status.get("requires_review"), "Browser job failed or requires review")
            report(f"Browser worker: {status.get('phase', status['status'])}")
            time.sleep(10)
        else:
            raise TimeoutError("Browser job timed out")
        http_download(browser, file_id, expected)
        return file_id


def immediate_once(key, filename, expected):
    from requests_toolbelt.multipart.encoder import MultipartEncoder

    require(settings.UPLOAD_DIRECT_ENABLED, "Immediate relay is disabled")
    require(SIZE <= min(settings.UPLOAD_DIRECT_MAX_BYTES, settings.BOT_UPLOAD_MAX_SIZE),
            "Size exceeds the immediate relay limit")
    with requests.Session() as session:
        session.headers["X-API-Key"] = key
        with SOURCE.open("rb") as source:
            body = MultipartEncoder(fields={"file": (filename, source, "application/octet-stream")})
            # An idempotency header would intentionally route this request to durable staging.
            answer = checked(session.post(f"{BASE}/files/upload/?direct=true", data=body, headers={
                "Content-Type": body.content_type,
            }, timeout=SECONDS))
        require(answer.get("status") == "success", "Immediate relay did not return a stored file")
        file_id = answer["file_id"]
        http_download(session, file_id, expected)
        return file_id


def app_transfer(chat, title, expected):
    key, password = prepare_fixtures(chat, title)
    count = 2 if TRANSPORT == "pool" else 1
    stored_ids = []
    bot_ids = []
    for index in range(count):
        filename = f"source-{index+1}.bin"
        if MODE == "immediate-relay":
            file_id = immediate_once(key, filename, expected)
        elif MODE.startswith("ui-"):
            file_id = ui_once(password, filename, expected)
        else:
            file_id = sdk_once(key, filename, expected)
        stored = StoredFile.objects.get(file_id=file_id)
        require(stored.size_bytes == SIZE, "Stored file metadata size mismatch")
        stored_ids.append(stored.pk)
        bot_ids.append(stored.bot_id)
        expected_session = TRANSPORT == "session" or (TRANSPORT == "auto" and SIZE > settings.BOT_UPLOAD_MAX_SIZE)
        require((stored.bot_id is None) == expected_session, "Actual Telegram transport differs from selected test")
        if MODE == "immediate-relay":
            require(UploadJob.objects.count() == 0, "Immediate relay unexpectedly created a staged job")
        else:
            require(UploadJob.objects.count() == index + 1, "Unexpected number of upload jobs")
            upload = UploadJob.objects.get(stored_file=stored)
            require(upload.phase == UploadJob.PHASE_COMPLETED, "Job did not complete durably")
            staged = upload.staged_objects.all()
            require(staged.exists() and all(item.backend_kind == settings.UPLOAD_STAGING_BACKEND for item in staged),
                    "Unexpected staging backend")
            require(any(item.sha256 == expected and item.actual_size_bytes == SIZE for item in staged),
                    "Staging size or SHA-256 evidence mismatch")
        asyncio.run(verify_provider(stored.message_id, chat, index + 1))
    require(len(set(stored_ids)) == count and StoredFile.objects.count() == count,
            "Unexpected number of stored files")
    if TRANSPORT == "pool":
        require(len(set(bot_ids)) == 2 and None not in bot_ids, "Two uploads did not use two distinct bots")
    report(f"Verified {count} file(s), transport={TRANSPORT}, path={MODE}.")

def main():
    action = sys.argv[1] if len(sys.argv) > 1 else "transfer"
    if action == "cleanup":
        asyncio.run(remove_channel())
        return
    if action == "bucket":
        create_bucket()
        return
    started = time.monotonic()
    if MODE != "direct":
        wait_ready()
    expected = generate()
    chat, title = asyncio.run(create_channel())
    if MODE == "direct":
        direct(chat, expected)
    else:
        app_transfer(chat, title, expected)
    result = {"path": MODE, "transport": TRANSPORT, "bytes": SIZE, "files": 2 if TRANSPORT == "pool" else 1, "sha256": expected,
              "elapsed_seconds": round(time.monotonic()-started, 2),
              "status": "passed"}
    RESULT.write_text(json.dumps(result, indent=2), encoding="utf-8")
    report(json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # API errors can contain URLs with credentials. Report only the class and safe local assertions.
        message = str(error) if isinstance(error, (AssertionError, TimeoutError)) else type(error).__name__
        report(f"FAILED: {message}")
        if not (len(sys.argv) > 1):
            RESULT.write_text(json.dumps({"path": MODE, "transport": TRANSPORT, "bytes": SIZE, "status": "failed",
                                         "error": type(error).__name__}, indent=2), encoding="utf-8")
        raise SystemExit(1) from None
