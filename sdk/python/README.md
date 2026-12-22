# TeleStore Python SDK

[![PyPI](https://img.shields.io/pypi/v/telestore)](https://pypi.org/project/telestore/)
[![Python](https://img.shields.io/pypi/pyversions/telestore)](https://pypi.org/project/telestore/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](https://github.com/mxyptlik/telestore-python/blob/main/LICENSE)

The official Python client for [TeleStore](https://github.com/mxyptlik/telestore-server), a self-hostable file-storage service. Add uploads, downloads, sharing links and trash recovery to your application with a few lines of Python, backed by your own TeleStore deployment.

[TeleStore server](https://github.com/mxyptlik/telestore-server) · [Self-hosting guide](https://github.com/mxyptlik/telestore-server/blob/main/docs/guides/SELF_HOSTING.md) · [Releases](https://github.com/mxyptlik/telestore-python/releases) · [Issues](https://github.com/mxyptlik/telestore-python/issues)

## What is TeleStore?

TeleStore is a personal and developer file store you run yourself. Its web app lets people upload, organize, search, preview, share and restore files. Its API, and this SDK, give your application the same capabilities. Django manages accounts, metadata and access control; file contents are stored in Telegram channels that your deployment controls.

With this SDK you can:

- **Upload** paths, bytes or file objects up to 2 GiB, in the foreground or as background jobs.
- **Resume** large uploads after a dropped connection, without sending finished chunks again.
- **Download** to memory or stream to disk, with resumable `.part` files for large files.
- **List** every file the account owns, page by page.
- **Share** files through revocable public links with optional expiry, and make them private again.
- **Recover** deleted files from trash and inspect stored replicas.
- **Handle failures** with typed exceptions that keep the IDs you need to resume instead of re-uploading.

Files are private by default. The SDK is synchronous, depends on `requests` and `requests-toolbelt`, and needs Python 3.10 or newer.

## Install

```bash
python -m pip install telestore
```

To pin the current release, use `telestore==0.2.3`. The same wheel, a source archive and SHA-256 checksums are attached to the [v0.2.3 GitHub release](https://github.com/mxyptlik/telestore-python/releases/tag/v0.2.3):

```bash
python -m pip install "https://github.com/mxyptlik/telestore-python/releases/download/v0.2.3/telestore-0.2.3-py3-none-any.whl"
```

To install from a checkout, run `python -m pip install .` in this repository, or `python -m pip install ./sdk/python` from the server repository.

## Quickstart

1. Sign in to your TeleStore deployment, open **API keys** and create a key.
2. Set `TELESTORE_API_KEY` and `TELESTORE_BASE_URL` (the origin of your deployment, for example `https://files.example.com`) in your environment.
3. Upload and fetch a file:

```python
import os
from telestore import TeleStoreClient

with TeleStoreClient(
    api_key=os.environ["TELESTORE_API_KEY"],
    base_url=os.environ["TELESTORE_BASE_URL"],
) as client:
    uploaded = client.upload("photo.jpg")
    print(uploaded.file_id, uploaded.size_bytes, uploaded.mime_type)

    client.download(uploaded.file_id, destination="saved-photo.jpg")
```

Always pass `base_url`. The client does not read environment variables or `.env` files by itself; the example reads them explicitly. Store `file_id` in your own database to retrieve the file later.

## Uploads

`upload(source, filename=None)` accepts a path, bytes or a binary file object. It returns an `UploadedFile` once the file is stored, polling the server if processing is queued.

```python
uploaded = client.upload("report.pdf")
uploaded = client.upload(b"hello", filename="hello.txt")
uploaded = client.upload_text("Meeting notes", filename="notes.txt")
uploaded = client.upload_json({"project": "Launch"}, filename="project.json")
uploaded = client.upload_image("avatar.png")        # raises UploadError for non-images
uploaded = client.url_upload("https://example.com/brochure.pdf")
```

`url_upload()` downloads the URL in your process, stages it in a temporary file and then uploads it.

### Background jobs

```python
job = client.upload_async("video.mp4")
status = client.get_upload_status(job["task_id"])
finished = client.wait_for_upload(job["task_id"])
```

`upload_async()` returns as soon as the server accepts the job. Save `task_id`: if waiting times out, wait on the same task instead of uploading again. Retry an eligible failed staged job with `client.retry_upload(upload_id)`; the server reuses its staged bytes, so the source is not resent.

If the connection drops before a response arrives, the raised `UploadError` carries an `idempotency_key`. On servers that support upload idempotency, `client.get_upload_request_status(error.idempotency_key)` finds the job that request created. To replay it, reuse that UUID with the same filename, bytes and API key.

### Resumable uploads

For large files, slow connections or hosts with request time limits, the resumable methods send the file in chunks of at most 8 MiB (set a smaller `chunk_size` in bytes if needed). The SDK computes a SHA-256 fingerprint first and, after an interrupted chunk, continues from the offset the server reports.

```python
from uuid import uuid4

request_key = str(uuid4())  # Save this key before submitting.
job = client.upload_resumable_async("video.mp4", idempotency_key=request_key)
finished = client.wait_for_upload(job["task_id"])
```

**Coming in the next SDK release (not in 0.2.3):** resumable uploads send several chunks at once when the server supports it, sized and paced by an adaptive controller (2 to 6 chunks in flight, bounded by the server, backing off on errors, `429` and `Retry-After`). Against servers without parallel support the SDK falls back to one chunk at a time automatically. Options:

```python
client.upload_resumable("video.mp4", progress=lambda sent, total: print(sent, total))
client.upload_resumable("video.mp4", parallel=False)          # one chunk at a time, as in 0.2.x
client.upload_resumable("video.mp4", max_parallel_chunks=2)   # cap concurrency
client.upload_resumable("video.mp4", chunk_size=4 * 1024**2)  # fixed chunk size (max 8 MiB)
```

Leaving `chunk_size` unset lets the client size chunks. When resuming a parallel receipt, only the missing byte ranges are sent.

`upload_resumable()` does the same and waits for completion. After an interruption, call it again with the same source, filename, API key and request UUID: the server verifies the content digest and resumes the receipt or returns the job it already accepted. Resumable methods need seekable binary input. An expired receipt is reported as an error; check the request's job status before starting a new upload with a new UUID.

### Size limits

The client rejects files above the application ceiling of 2 GiB (2,147,483,648 bytes) with `FileSizeError`. Standard deployments default to 2,000 MiB (2,097,152,000 bytes) because of Telegram's part-count limit, and operators can set a lower limit. A deployment limit below the file size is reported as `UploadError`.

**Next release (not in 0.2.3):** servers with big files enabled store larger files as several parts. Pass `split=True` to `upload_resumable()` or `upload_resumable_async()` to use them; files up to 1 TiB are then accepted by the client and the server's own limit applies. Chunks are sent lowest offset first and never beyond the server's part window, and the call returns once every part is stored (`upload_resumable_async()` returns `{"status": "completed", "file_id": ...}`; there is no task ID). Without `split=True` nothing changes.

## Downloads

```python
content = client.download(file_id)                                   # bytes in memory
path = client.download(file_id, destination="downloads/file.bin")    # streamed to disk
path = client.download(file_id, destination="downloads/file.bin", resume=True)
text = client.download_text(file_id)
data = client.download_json(file_id)
```

Pass a destination for large files so they stream with bounded memory. With `resume=True`, an interrupted download keeps a `.part` file; call again to continue. The SDK validates the server's range response and replaces the destination only after completion.

## Listing files

```python
for item in client.iter_files(page_size=100):   # one page per request
    print(item["file_id"], item["original_filename"])

files = client.list_files()       # every file, as a list of dictionaries
ids = client.list_file_ids()      # just the file IDs
```

## Sharing

```python
shared = client.share(file_id, expires_in_seconds=3600)
print(shared["share_view_url"], shared["share_download_url"])

client.make_private(file_id)      # revoke public access
```

Omit `expires_in_seconds` for a link that works until revoked. Anyone holding a share link can open the file. `get_url(file_id, mode="view")` and `get_url(file_id, mode="download")` only build URLs locally: they do not make a file public, and opening them still requires your API key or an active share.

## Trash and replicas

```python
client.delete(file_id)                  # move to trash; returns None
page = client.list_trash()              # use list_trash(after=page["next_cursor"]) for more
restored = client.restore(file_id)      # restored files are private
replicas = client.list_replicas(file_id)
```

Owners can restore within the deployment's recovery window (60 days by default). `delete_replica(file_id, replica_id)` is refused unless a verified copy survives. `permanently_delete(file_id)` is irreversible and only succeeds when retention and deployment policy allow it. See the [backup and recovery guide](https://github.com/mxyptlik/telestore-server/blob/main/docs/guides/BACKUP_RECOVERY.md).

## Configuration

```python
client = TeleStoreClient(
    api_key=os.environ["TELESTORE_API_KEY"],
    base_url=os.environ["TELESTORE_BASE_URL"],
    timeout=120,              # seconds for each HTTP request
    poll_interval=2,          # minimum seconds between upload status checks
    upload_wait_timeout=600,  # seconds to wait for storage; None waits indefinitely
)
```

The client reuses one HTTP connection pool and sends the key in the `x-api-key` header. Use it as a context manager, or call `client.close()` when finished. Polling honours the server's suggested delay within your wait budget.

## Errors

Every SDK exception inherits from `TeleStoreError`.

| Exception | Raised when |
|---|---|
| `AuthenticationError` | The API key is missing, invalid or revoked. |
| `FeatureDisabledError` | The deployment has disabled this capability; `.feature` names it. Retrying does not help. |
| `FileSizeError` | The file exceeds the 2 GiB client ceiling. |
| `UploadError` | An upload, listing or job could not complete. Carries `.task_id`, `.upload_id` and `.idempotency_key` when known. |
| `DownloadError` | A download could not complete. |
| `FileNotFoundError` | The file does not exist or is not yours. |
| `ServerError` | The server returned a 5xx error. |

```python
from telestore import FileSizeError, UploadError

try:
    uploaded = client.upload("archive.zip")
except FileSizeError:
    print("Choose a file under 2 GiB")
except UploadError as error:
    if error.task_id:
        uploaded = client.wait_for_upload(error.task_id)  # resume waiting, don't re-upload
    else:
        raise
```

## API at a glance

| Method | Returns |
|---|---|
| `upload(source, filename=None)` | `UploadedFile` |
| `upload_async(source, filename=None, *, idempotency_key=None)` | job `dict` with `task_id` |
| `upload_resumable(source, filename=None, *, idempotency_key=None, chunk_size=None, parallel=True, max_parallel_chunks=None, progress=None)` (new options: next release) | `UploadedFile` |
| `upload_resumable_async(...)` | job `dict` |
| `upload_text(text, filename="file.txt", encoding="utf-8")` | `UploadedFile` |
| `upload_json(data, filename="data.json")` | `UploadedFile` |
| `upload_image(source, filename=None)` | `UploadedFile` |
| `url_upload(url, filename=None)` | `UploadedFile` |
| `get_upload_status(task_id)` / `wait_for_upload(task_id)` | status `dict` / `UploadedFile` |
| `get_upload_request_status(idempotency_key)` / `retry_upload(upload_id)` | `dict` |
| `download(file_id, destination=None, *, resume=False)` | `bytes` or `Path` |
| `download_text(file_id)` / `download_json(file_id)` | `str` / `dict` |
| `list_files(ids_only=False)` / `iter_files(page_size=100)` / `list_file_ids()` | `list` / iterator / `list[str]` |
| `get_url(file_id, mode="view")` | `str` |
| `share(file_id, expires_in_seconds=None)` / `make_private(file_id)` | `dict` |
| `delete(file_id)` | `None` |
| `list_trash(after=None)` / `restore(file_id)` / `permanently_delete(file_id)` | `dict` |
| `list_replicas(file_id)` / `delete_replica(file_id, replica_id)` | `dict` |
| `close()` | `None` |

`UploadedFile` is a dataclass with `file_id`, `original_filename`, `size_bytes`, `mime_type`, `view_url` and `download_url`.

## Development

From this directory:

```bash
python -m pip install -e ".[dev]"
python -m pytest -q
```

The test suite mocks HTTP and needs no Telegram account, Redis or running server. [examples/list_files.py](https://github.com/mxyptlik/telestore-python/blob/main/examples/list_files.py) is a manual example that connects to the deployment you configure.

Public imports and the flat client methods are kept backward compatible. Please follow the [contribution workflow](https://github.com/mxyptlik/telestore-python/blob/main/CONTRIBUTING.md) when proposing API changes, and see [RELEASING.md](https://github.com/mxyptlik/telestore-python/blob/main/RELEASING.md) for how releases reach PyPI.

## Project credits and maintainers

- [mxyptlik](https://github.com/mxyptlik) conceived TeleStore and developed the initial foundation into its current product.
- [Bayode (TSavage101)](https://github.com/TSavage101) wrote the initial Django implementation.

Both maintain the project and review community contributions.

## License

[MIT](https://github.com/mxyptlik/telestore-python/blob/main/LICENSE). TeleStore is an independent project and is not affiliated with Telegram.
