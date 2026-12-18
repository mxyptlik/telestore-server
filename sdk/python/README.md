# TeleStore Python SDK

A synchronous Python client for TeleStore file storage. Upload, list, download, share and recover files from your own TeleStore deployment.

Python 3.10 or newer is required by the patched HTTP dependencies.

[Project](https://github.com/mxyptlik/telestore-server) · [Self-hosting](https://github.com/mxyptlik/telestore-server/blob/main/docs/guides/SELF_HOSTING.md) · [Issues](https://github.com/mxyptlik/telestore-python/issues)

## Install SDK 0.2.2

```bash
python -m pip install telestore==0.2.2
```

To install the same wheel from the public GitHub release:

```bash
python -m pip install "https://github.com/mxyptlik/telestore-python/releases/download/v0.2.2/telestore-0.2.2-py3-none-any.whl"
```

The [GitHub release](https://github.com/mxyptlik/telestore-python/releases/tag/v0.2.2) also includes the source archive and SHA-256 checksums.

## Install from source

From the repository root:

```bash
python -m pip install .
```

From the server checkout, use `python -m pip install ./sdk/python`. The backend reference environment uses Python 3.11.

## First upload

Create an API key in your deployment and set `TELESTORE_API_KEY` and `TELESTORE_BASE_URL` in your process environment.

```python
import os
from telestore import TeleStoreClient

with TeleStoreClient(
    api_key=os.environ["TELESTORE_API_KEY"],
    base_url=os.environ["TELESTORE_BASE_URL"],
) as client:
    uploaded = client.upload("photo.jpg")
    client.download(uploaded.file_id, destination="saved-photo.jpg")
```

The example reads environment variables in your code; the client does not load `.env` files automatically. Always specify your deployment URL when self-hosting. Files are private unless you explicitly share them; a returned download URL alone does not grant anonymous access.

## Uploads and background jobs

`upload(source, filename=None)` accepts a path, bytes or a file-like object and returns an `UploadedFile`. If processing is queued, it polls until completion or failure.

```python
uploaded = client.upload("report.pdf")
job = client.upload_async("video.mp4")
status = client.get_upload_status(job["task_id"])
finished = client.wait_for_upload(job["task_id"])
```

`upload_async()` submits a background server job. Retry eligible failed staged jobs with `client.retry_upload(upload_id)` without resending the source. Upload errors can include `task_id` and `upload_id` for inspection. On a server that supports upload idempotency, call `client.get_upload_request_status(error.idempotency_key)` after a connection interruption. To replay the request, reuse that UUID, filename and bytes with the creating API key. Additional helpers include `upload_text()`, `upload_json()` and `upload_image()`.

The client checks the application ceiling of 2 gibibytes (2,147,483,648 bytes, about 2.15 gigabytes). Standard deployments default to 2,000 mebibytes (2,097,152,000 bytes, about 2.10 gigabytes) because of the Telegram part-count limit. Operators can configure a lower limit. A smaller deployment limit is reported as an `UploadError`.

### Resumable uploads on hosted servers

For large files or slow connections use the resumable API introduced in SDK 0.2.2 and supported by current servers. Each request sends at most 8 MiB by default; set a smaller `chunk_size` in bytes when needed. The SDK computes a SHA-256 fingerprint before creating the receipt and checks the server's authoritative offset after an interrupted chunk.

```python
from uuid import uuid4

request_key = str(uuid4())  # Save this key before submitting.
job = client.upload_resumable_async("video.mp4", idempotency_key=request_key)
finished = client.wait_for_upload(job["task_id"])
```

Call `upload_resumable()` instead to wait for storage completion automatically. If the upload is interrupted, reopen the same source using the same filename, API key and request UUID. The server checks its content digest and resumes the receipt or returns the already accepted job. An expired receipt is reported as an error; check the request's job status before intentionally opening a new upload with a new UUID. Existing `upload()` and `upload_async()` retain their multipart behavior. Resumable methods require seekable binary inputs.

Upload timeouts and polling are configurable:

```python
client = TeleStoreClient(
    api_key=os.environ["TELESTORE_API_KEY"],
    base_url=os.environ["TELESTORE_BASE_URL"],
    timeout=120,
    poll_interval=2,
    upload_wait_timeout=600,
)
```

`upload_wait_timeout=None` waits indefinitely. Polling delays stay within the configured wait budget, and each HTTP request uses `timeout`. A malformed acceptance response preserves the `idempotency_key`. Errors during polling preserve the `task_id`. Use the context manager or call `client.close()` when finished.

## Downloads

```python
content = client.download(file_id)
path = client.download(file_id, destination="downloads/file.bin")
path = client.download(file_id, destination="downloads/file.bin", resume=True)
text = client.download_text(file_id)
data = client.download_json(file_id)
```

Passing a destination streams to disk. Without one, the returned bytes are held in memory. Resumable downloads retain a `.part` file after interruption, validate the server's range response and replace the destination after completion.

## Files and sharing

```python
files = client.list_files()
ids = client.list_file_ids()
shared = client.share(file_id, expires_in_seconds=3600)
client.make_private(file_id)
```

Omitting `expires_in_seconds` creates sharing without an expiry until revoked. Share links grant access to whoever holds them. `get_url(file_id, mode="view")` and `get_url(file_id, mode="download")` construct URLs; they do not change sharing or authentication requirements.

## Trash and replicas

```python
client.delete(file_id)                  # Move to Trash; returns None.
page = client.list_trash()
restored = client.restore(file_id)      # Restored file remains private.
replicas = client.list_replicas(file_id)
```

Use `list_trash(after=cursor)` for subsequent pages. The file owner can restore within the configured recovery window (60 days by default). `delete_replica(file_id, replica_id)` is subject to ownership and verified-survivor checks. `permanently_delete(file_id)` is irreversible and only succeeds when retention and deployment policy permit it. See the [recovery guide](https://github.com/mxyptlik/telestore-server/blob/main/docs/guides/BACKUP_RECOVERY.md).

## Errors

Catch `TeleStoreError` for SDK failures, or use the more specific `AuthenticationError`, `FeatureDisabledError`, `UploadError`, `DownloadError`, `FileSizeError`, `FileNotFoundError` and `ServerError` classes. Disabled operations are deployment policy; repeatedly retrying them does not enable access.

## Development

From this directory:

```bash
python -m pip install -e ".[dev]"
python -m pytest -q
```

The SDK suite uses mocked HTTP and needs no Telegram account, Redis or running backend. A manual listing example is in [examples/list_files.py](examples/list_files.py). It connects to the deployment you supply and is separate from the automated tests.

Public imports and flat client methods remain compatible; no MCP server or resource-namespace redesign is included. Please follow the [SDK contribution workflow](CONTRIBUTING.md) when proposing API changes.

## Project credits and maintainers

- [mxyptlik](https://github.com/mxyptlik) conceived TeleStore and developed the initial foundation into its current product.
- [Bayode (TSavage101)](https://github.com/TSavage101) wrote the initial Django implementation.

Both maintain the project and review community contributions.

## License

[MIT](LICENSE). The SDK uses the same licence as the project.
