# TeleStore — In-Depth Technical Documentation

> **Historical snapshot:** This February 2026 document describes the original
> architecture. It is not authoritative for current key hashing, private sharing,
> upload routing, streaming, recovery, or RAIC. Use `docs/architecture/SYSTEM_DESIGN.md` and
> `docs/development/PROJECT_GUIDE.md` for current behavior.

> **Prepared by:** Senior Software Engineer Review  
> **Date:** February 26, 2026  
> **Repository:** [github.com/mxyptlik/TeleStore](https://github.com/mxyptlik/TeleStore)

---

## Table of Contents

1. [Project Overview](#1-project-overview)
2. [Core Concept & Problem Statement](#2-core-concept--problem-statement)
3. [Tech Stack](#3-tech-stack)
4. [Architecture Overview](#4-architecture-overview)
5. [Django Application Structure](#5-django-application-structure)
   - 5.1 [core app](#51-core-app)
   - 5.2 [authentication app](#52-authentication-app)
   - 5.3 [files app](#53-files-app)
6. [Data Models (Domain Model)](#6-data-models-domain-model)
7. [The "Dining Room" Abstraction](#7-the-dining-room-abstraction)
8. [RAIC System — Resilience, Availability & Integrity Control](#8-raic-system--resilience-availability--integrity-control)
9. [Telegram Integration Layer](#9-telegram-integration-layer)
10. [File Upload & Download Flow](#10-file-upload--download-flow)
11. [API Design](#11-api-design)
12. [Authentication & Authorization](#12-authentication--authorization)
13. [Background Task System (Celery + Redis)](#13-background-task-system-celery--redis)
14. [Configuration & Environment Variables](#14-configuration--environment-variables)
15. [Database Design](#15-database-design)
16. [URL Routing Map](#16-url-routing-map)
17. [Frontend / Templates](#17-frontend--templates)
18. [Deployment & Infrastructure Notes](#18-deployment--infrastructure-notes)
19. [Known Limitations & Technical Debt](#19-known-limitations--technical-debt)
20. [Glossary](#20-glossary)

---

## 1. Project Overview

**TeleStore** is a free, cloud-storage platform built on top of Telegram's infrastructure. It repurposes Telegram channels as file-storage buckets, allowing users to upload, retrieve, and manage files up to **2 GB** in size — at zero storage cost — by exploiting Telegram's own storage guarantees.

Users interact with TeleStore exclusively through a **REST API** using an API key, making it suitable for integration into other apps, scripts, or services. A lightweight web dashboard lets users manage their API keys from a browser.

**One-line pitch:**  
> *"Use Telegram as a free, reliable, 2 GB-capped object-storage backend, hidden behind an HTTP API you control."*

---

## 2. Core Concept & Problem Statement

### The Problem
Traditional object storage (AWS S3, Google Cloud Storage, Azure Blob) is either pay-per-use or has tight free-tier limits. Developers and small teams often need cheap or free file hosting for documents, images, backups, or media assets.

### The Solution
Telegram provides:
- **Free storage** for files in channels/groups.
- **Up to 2 GB per file** (raised limit as of 2022).
- **Reliable CDN-backed delivery** via `api.telegram.org`.
- **Bot API** for programmatic file upload/download (up to 50 MB per upload via bot).
- **MTProto user client** (via Telethon) for files up to 2 GB.

TeleStore wraps all of this behind a clean HTTP API, managing the Telegram infrastructure (channels, bots, backups) transparently so that the end-user only sees a standard file storage service.

---

## 3. Tech Stack

| Layer | Technology | Version / Notes |
|---|---|---|
| **Web Framework** | Django | 5.1.7 |
| **REST Framework** | Django REST Framework (DRF) | 3.15.2 |
| **Telegram Bot API** | python-telegram-bot | 22.0 |
| **Telegram MTProto Client** | Telethon | 1.39.0 |
| **Task Queue** | Celery | 5.4.0 |
| **Task Broker** | Redis | via `redis==5.2.1` |
| **Task Result Backend** | Redis | `django-celery-results` |
| **Periodic Tasks** | django-celery-beat | 2.7.0 |
| **Database (dev)** | SQLite | `db.sqlite3` |
| **Database (prod-ready)** | PostgreSQL | `psycopg2`, `dj-database-url` |
| **Configuration** | python-decouple | `.env`-based |
| **Cloud Storage (optional)** | AWS S3 / django-storages | `boto3`, `django-storages` |
| **WSGI Server** | Django WSGI | `TeleStore/wsgi.py` |
| **Language** | Python | 3.x |
| **Frontend** | Plain HTML + CSS | Jinja/Django templates |

---

## 4. Architecture Overview

```
┌─────────────────────────────────────────────────────────────────────┐
│                         Client (Browser / API Consumer)             │
│        HTTP requests with x-api-key header or session cookie        │
└────────────────────────────┬────────────────────────────────────────┘
                             │
                    ┌────────▼────────┐
                    │  Django (WSGI)   │
                    │  TeleStore app   │
                    └────────┬────────┘
           ┌─────────────────┼─────────────────┐
           │                 │                 │
    ┌──────▼──────┐  ┌───────▼───────┐  ┌─────▼──────┐
    │  core app   │  │  files app    │  │  auth app  │
    │  (models,   │  │  (upload,     │  │  (login,   │
    │   API keys, │  │   download,   │  │   signup,  │
    │   dashboard)│  │   delete,     │  │   logout)  │
    └──────┬──────┘  │   backup)     │  └────────────┘
           │         └───────┬───────┘
           │                 │
    ┌──────▼─────────────────▼──────┐
    │         SQLite / PostgreSQL    │
    │   (Users, Bots, Channels,     │
    │    DiningRooms, Files, Keys)  │
    └───────────────────────────────┘   
           │
    ┌──────▼────────────────────────────────┐
    │       Telegram Integration Layer       │
    │  telegram_utils.py                    │
    │                                       │
    │  ┌──────────────┐  ┌───────────────┐  │
    │  │  Bot API     │  │ Telethon      │  │
    │  │  (≤50 MB)    │  │ User Client   │  │
    │  │  HTTP REST   │  │ (up to 2 GB)  │  │
    │  └──────────────┘  └───────────────┘  │
    └───────────────────────────────────────┘
           │
    ┌──────▼──────────────────────────────────┐
    │          Telegram Servers               │
    │  (Primary Channel + Backup Channel per  │
    │   DiningRoom group of ≤5 users)         │
    └─────────────────────────────────────────┘
           │
    ┌──────▼───────────────────────────┐
    │   Celery Workers + Beat (Redis)  │
    │   - Channel health checks        │
    │   - Scheduled file backups       │
    │   - RAIC system tasks            │
    └──────────────────────────────────┘
```

### Key Architectural Decisions

1. **Telegram as object storage** — No server-side file storage costs.
2. **Dual-channel per group** — Every group of users has a *primary* channel and a *backup* channel on Telegram, mirroring all files.
3. **Dining Room isolation** — Up to 5 users share one pair of channels, limiting blast radius if Telegram bans a channel.
4. **Bot + UserClient hybrid** — Bots handle ≤50 MB ordinary uploads; a privileged Telegram user account (via Telethon MTProto) handles ≥50 MB uploads, sidestepping the Bot API size limit.
5. **API-key auth for file operations** — Stateless, suitable for machine-to-machine use.

---

## 5. Django Application Structure

The project has three Django apps plus a settings package:

```
TeleStore/
├── TeleStore/          ← Django project package (settings, urls, celery, wsgi, asgi)
├── core/               ← Domain models, admin, API key views, Telegram utilities, RAIC
├── authentication/     ← User registration, login, logout
├── files/              ← File upload / view / download / delete / backup endpoints
├── templates/          ← HTML templates (login, signup, API key page)
└── static/             ← CSS stylesheets
```

### 5.1 `core` app

The backbone of TeleStore. Owns:

- **All domain models** (`User`, `Bot`, `TelegramChannel`, `DiningRoom`, `DiningRoomMember`, `APIKey`, `StoredFile`).
- **`telegram_utils.py`** — the complete Telegram integration library (async + sync wrappers).
- **`backup.py`** — standalone backup/migration helpers (partially duplicated by `raic/utils.py`).
- **`raic/`** — the RAIC subsystem (Celery tasks + utility functions for resilience).
- **Views** for the API-key management dashboard.
- **`management/commands/add_bots_to_channels.py`** — Django management command scaffold (currently empty stub).
- **`admin.py`** — all models registered in Django admin.

### 5.2 `authentication` app

Handles the user-facing web flows:

| View | URL | Notes |
|---|---|---|
| `signup_view` | `auth/signup/` | Creates user + assigns to a DiningRoom (triggers Telegram channel creation) |
| `login_view` | `auth/login/` | Email+password login via Django `authenticate()` |
| `logout_view` | `auth/logout/` | Session logout, redirect to login |

On signup, the critical `assign_user_to_dining_room()` function is called, which either places the user in an existing room with < 5 members or creates entirely new primary + backup Telegram channels.

### 5.3 `files` app

All file-operation endpoints (API-key-authenticated):

| View | URL | Method | Notes |
|---|---|---|---|
| `upload_file_view` | `files/upload/` | POST | Main upload, routes to bot or user-client |
| `view_file` | `files/view/<file_id>/` | GET | Inline browser display |
| `download_file` | `files/download/<file_id>/` | GET | Force-download (`attachment`) |
| `delete_file` | `files/delete/` | DELETE | Auth required, owner-only |
| `backup_dining_rooms` | `files/backup/` | POST | Manual trigger for full backup cycle |

The `files` app has no models of its own — it operates on `core.StoredFile` and related models.

---

## 6. Data Models (Domain Model)

### `User` (`core.User`)
Extends Django's `AbstractUser`. Only adds `full_name`. Email is used as the username.

| Field | Type | Notes |
|---|---|---|
| `username` | CharField | Populated with email on signup |
| `email` | EmailField | Unique identifier |
| `full_name` | CharField | Display name |
| (inherited) | ... | All Django auth fields |

---

### `Bot` (`core.Bot`)
Represents a Telegram bot that TeleStore uses to upload files.

| Field | Type | Notes |
|---|---|---|
| `name` | CharField | Human label |
| `token` | CharField(unique) | Telegram bot token |
| `username` | CharField(unique) | `@botusername` |
| `file_count` | IntegerField | Load-balancing counter |
| `is_active` | BooleanField | Soft-disable a bot |

**Load balancing**: When uploading, the system picks `Bot.objects.filter(is_active=True).order_by('file_count').first()` — the least-used active bot.

---

### `TelegramChannel` (`core.TelegramChannel`)
Represents one Telegram channel used for file storage.

| Field | Type | Notes |
|---|---|---|
| `name` | CharField | e.g. `TeleStore-1` |
| `chat_id` | CharField(unique) | Telegram numeric channel ID |
| `invite_link` | CharField | Telegram invite link |
| `is_active` | BooleanField | Channel operational status |
| `is_banned` | BooleanField | Set when Telegram bans the channel |

---

### `DiningRoom` (`core.DiningRoom`)
A logical grouping of up to 5 users that share a pair of Telegram channels.

| Field | Type | Notes |
|---|---|---|
| `name` | CharField | e.g. `TeleStore-1` |
| `current_channel` | FK→TelegramChannel | Primary storage channel |
| `backup_channel` | FK→TelegramChannel | Backup/mirror channel |
| `last_backup_date` | DateTimeField | When last full backup ran |

Key methods:
- `is_full()` — returns `True` if 5 members already exist.
- `needs_backup()` — `True` if `last_backup_date` is older than `RAIC_BACKUP_INTERVAL_DAYS` (default: 7).

---

### `DiningRoomMember` (`core.DiningRoomMember`)
Join table between `User` and `DiningRoom`.

| Field | Notes |
|---|---|
| `user` FK | The member |
| `dining_room` FK | The room |
| `joined_at` | Timestamp |
| unique_together | `(user, dining_room)` — one user per room |

---

### `APIKey` (`core.APIKey`)
An API key scoped to a user for programmatic file API access.

| Field | Notes |
|---|---|
| `user` FK | Owner |
| `key` | `sk-<uuid4 hex>` format |
| `name` | Optional label |
| `created_at` | Creation timestamp |
| `last_used` | Updated on each API call |

---

### `StoredFile` (`core.StoredFile`)
The central file record — every uploaded file has exactly one row here.

| Field | Type | Notes |
|---|---|---|
| `file_id` | CharField(unique) | Telegram `file_id` (bot uploads) or `message_id` (large files via user client) |
| `message_id` | IntegerField | Telegram message ID in the primary channel |
| `backup_message_id` | IntegerField | Message ID in the backup channel |
| `original_filename` | CharField | Original name as uploaded |
| `mime_type` | CharField | MIME type (derived or `application/octet-stream`) |
| `size_bytes` | BigIntegerField | File size |
| `uploader` FK | The user who uploaded |
| `bot` FK (nullable) | Bot used for upload; `null` for large files |
| `channel` FK | Primary `TelegramChannel` |
| `backup_file_id` | CharField (nullable) | Telegram file_id on backup channel |
| `backup_channel` FK (nullable) | Backup `TelegramChannel` |
| `is_backed_up` | BooleanField | Whether backup copy exists |
| `is_large_file` | BooleanField | `True` if >50 MB (user-client upload) |

Helper methods:
- `extension()` — extracts file extension.
- `view_url(request)` — returns `http://<host>/files/view/<file_id>/`.
- `download_url(request)` — returns `http://<host>/files/download/<file_id>/`.

---

## 7. The "Dining Room" Abstraction

The **Dining Room** is TeleStore's core multi-tenancy design pattern.

### Rationale
Telegram may ban or restrict channels, especially if they contain many files or unusual activity. To limit data loss, TeleStore partitions users into small groups:

- Each **Dining Room** holds a maximum of **5 users**.
- Each Dining Room is backed by **one primary channel** and **one backup channel** on Telegram.
- All files uploaded by users in the same room land in the same pair of channels.
- If Telegram bans the primary channel, the RAIC system promotes the backup to primary and creates a fresh backup.

### User Assignment Flow
```
User registers
      │
      ▼
search DiningRooms for one with < 5 members
      │
   Found?─────Yes──→ Add user to that room
      │
     No
      │
      ▼
Create new DiningRoom:
  1. create_telegram_channel("TeleStore-N")      ← primary
  2. create_telegram_channel("TeleStore-Backup-N") ← backup
  3. TelegramChannel.objects.create(...)  ×2
  4. DiningRoom.objects.create(...)
  5. add_bots_to_channel(primary_chat_id)
  6. add_bots_to_channel(backup_chat_id)
  7. DiningRoomMember.objects.create(user, room)
```

The naming convention is `TeleStore-{N}` for primary and `TeleStore-Backup-{N}` for backup, where `N` is `DiningRoom.objects.count() + 1` at creation time.

---

## 8. RAIC System — Resilience, Availability & Integrity Control

The `core/raic/` package implements automated resilience. It is composed of:

### `core/raic/tasks.py` — Celery Tasks

#### `check_channel_status` (runs every 6 hours by default)
1. Fetches all `TelegramChannel` records where `is_active=True` and `is_banned=False`.
2. For each, calls `check_channel_availability(chat_id)`.
3. If a channel is unreachable → calls `handle_banned_channel(channel)`.

#### `perform_scheduled_backups` (runs every 24 hours)
1. Finds all `DiningRoom` records where `last_backup_date < now - RAIC_BACKUP_INTERVAL_DAYS`.
2. Calls `backup_dining_room_files(room)` for each.

### `core/raic/utils.py` — Recovery Utilities

#### `check_channel_availability(chat_id)`
Uses the least-used active bot to call `/getChat` on Telegram. Returns `True` if the API responds successfully.

#### `handle_banned_channel(banned_channel)`
Atomically:
1. Marks channel `is_banned=True`, `is_active=False`.
2. For each affected `DiningRoom`:
   - If backup channel is healthy → promote it to `current_channel`.
   - Otherwise → create brand new primary channel via Telethon.
3. Always creates a new backup channel.
4. Adds all active bots to the new channels.
5. Calls `migrate_files_from_banned_channel()`.

#### `migrate_files_from_banned_channel(banned_channel, new_primary, new_backup)`
For each `StoredFile` in the banned channel:
1. Downloads the file via `get_file_from_telegram()` (uses backup copy if available).
2. Re-uploads to both new primary and new backup channels.
3. Updates `StoredFile` record with new `file_id`, `backup_file_id`, and channel FKs.

#### `backup_dining_room_files(dining_room)`
For each non-backed-up `StoredFile` in the room's primary channel:
1. Downloads it.
2. Re-uploads to the backup channel.
3. Sets `is_backed_up=True` and stores `backup_file_id`.

### Schedule Configuration (in `settings.py`)
```python
RAIC_BACKUP_INTERVAL_DAYS = 7
RAIC_CHANNEL_CHECK_INTERVAL_HOURS = 6

CELERY_BEAT_SCHEDULE = {
    'check-channel-status': {
        'task': 'core.raic.tasks.check_channel_status',
        'schedule': 60 * 60 * 6,   # every 6 hours
    },
    'perform-scheduled-backups': {
        'task': 'core.raic.tasks.perform_scheduled_backups',
        'schedule': 60 * 60 * 24,  # every 24 hours
    },
}
```

---

## 9. Telegram Integration Layer

The single file `core/telegram_utils.py` is the interface to all Telegram operations. It cleanly separates the **async Telethon MTProto** operations from the **synchronous Bot HTTP API** operations, providing sync wrappers for all async functions.

### Two Upload Paths

| Property | Bot API path | User Client (Telethon) path |
|---|---|---|
| **Max file size** | 50 MB | 2 GB |
| **Auth** | Bot token | User phone + API_ID + API_HASH |
| **Transport** | HTTPS REST | MTProto TCP |
| **Session file** | — | `telestore_session.session` |
| **Used when** | `size_bytes <= 50 MB` | `size_bytes > 50 MB` |
| **`file_id` stored** | Telegram `file_id` string | Telegram `message_id` integer (as string) |

### Bot API Functions

- `upload_file_to_telegram(file_path, mime_type, bot_token, chat_id)` — selects the right Telegram method (`sendPhoto`, `sendVideo`, `sendAudio`, `sendDocument`) based on MIME type. Returns `(file_id, message_id)`.
- `get_file_from_telegram(file_id, bot_token)` — calls `/getFile`, returns a direct CDN download URL.
- `upload_file_to_telegram_with_link(file_url, ...)` — fetches a remote URL and uploads its bytes.
- `ensure_bot_in_channel(bot_token, chat_id)` — checks membership via `/getChatMember`; adds bot via Telethon if absent.
- `delete_message_via_bot(chat_id, message_id, bot_token)` — calls `/deleteMessage`.

### User Client (Telethon MTProto) Functions

All async, with sync wrappers:

- `get_user_client()` — creates a `TelegramClient` from the `telestore_session.session` file and starts it with the user's phone.
- `create_telegram_channel(channel_name)` → `(chat_id, invite_link)` — creates a new broadcast channel programmatically.
- `add_bots_to_channel(chat_id)` — fetches all active bots from DB, grants them admin rights (`post_messages`, `edit_messages`, `delete_messages`, `invite_users`, `pin_messages`).
- `upload_file_via_user_client(file_path, filename, chat_id)` → `(document_id, message_id)`.
- `download_file_via_user_client(message_id, chat_id)` → `bytes` of the file.
- `forward_message_via_user_client(message_id, from_chat_id, to_chat_id)` — forwards a message between channels (used for backup).
- `delete_message_via_user_client(chat_id, message_id)`.
- `check_channel_availability_async(chat_id)` → `bool`.

### Channel ID Format Handling
Telegram broadcast channels require a `-100` prefix internally. `telegram_utils.py` consistently handles this:
```python
if not str(chat_id).startswith('-100'):
    chat_id = f'-100{chat_id}'
```

### Session Management
Two `.session` files exist at the project root:
- `telestore_session.session` — the user account session (admin Telegram account).
- `admin_session.session` — appears to be an alternative admin session.

These are Telethon SQLite session files and must be present and authenticated before the application can run.

---

## 10. File Upload & Download Flow

### Upload Flow (POST `files/upload/`)

```
Client ──HTTP POST (file, x-api-key)──────────────────▶ upload_file_view
                                                              │
                                        Validate API key ──▶ APIKey.objects.get(key=...)
                                                              │
                                        Get user's DiningRoom ─▶ DiningRoomMember → DiningRoom → channel
                                                              │
                                        Write file to tempfile.NamedTemporaryFile
                                                              │
                                        size > 50 MB?
                                           │                  │
                                          YES                NO
                                           │                  │
                             upload_file_via_user_client    select least-used Bot
                             (Telethon MTProto)             ensure_bot_in_channel
                                           │                  │
                                           │            upload_file_to_telegram
                                           │            (Bot HTTP API)
                                           │                  │
                                        ◀──┴──────────────────┘
                                        (file_id, message_id)
                                                              │
                                        StoredFile.objects.create(...)
                                                              │
                                        Return JSON { file_id, view_url, download_url, upload_method }
                                                              │
                                        os.unlink(temp_file_path)  ← cleanup
```

### Download Flow (GET `files/download/<file_id>/`)

```
Client ──GET /files/download/<file_id>/──────────────────▶ download_file
                                                                │
                                            StoredFile.objects.get(file_id=...)
                                                                │
                                            is_large_file?
                                               │              │
                                              YES             NO
                                               │              │
                                download_file_via_user_client  get_file_from_telegram
                                (returns bytes)               (returns CDN URL, then fetch)
                                               │              │
                                            ◀──┴──────────────┘
                                            HttpResponse(content, content_type)
                                            Content-Disposition: attachment
```

### View Flow (GET `files/view/<file_id>/`)

Same as download but:
- Authentication check is **commented out** (public access by file_id).
- `Content-Disposition: inline` instead of `attachment`.
- Streams content via `requests.get(file_url, stream=True)`.

> **Security note:** As of the reviewed code, `view_file` and `download_file` do **not** require authentication. Anyone with a `file_id` can access the file.

---

## 11. API Design

TeleStore exposes a simple REST-style API. All file endpoints authenticate via the `x-api-key` HTTP header.

### Authentication Header
```
x-api-key: sk-<32-char-hex>
```

### Endpoints

#### Upload File
```
POST /files/upload/
Headers: x-api-key: <key>
Body: multipart/form-data
  - file: <binary>

Response 200:
{
  "status": "success",
  "file_id": "<telegram_file_id>",
  "view_url": "http://<host>/files/view/<file_id>/",
  "download_url": "http://<host>/files/download/<file_id>/",
  "upload_method": "bot" | "user_client",
  "existing": true|false  // true when the file_id already exists (idempotent upload)
}

Response 401: { "error": "Invalid or missing API key" }
Response 400: { "error": "No file provided" }
Response 400: { "error": "File size exceeds the 2GB Telegram limit" }
Response 400: { "error": "Chat not found or bot is not in channel" }
Response 500: { "error": "<internal error message>" }

Notes:
- Uploads are idempotent by Telegram file_id; re-uploading the same blob returns the existing record instead of failing the unique constraint.
- Ensure the dining room channel id uses the `-100` prefix and that the bot/user account is a member; otherwise Telegram returns “chat not found”, surfaced as HTTP 400.
```

#### View File (inline)
```
GET /files/view/<file_id>/
Returns: file content with Content-Disposition: inline
```

#### Download File
```
GET /files/download/<file_id>/
Returns: file content with Content-Disposition: attachment
```

#### Delete File
```
DELETE /files/delete/?id=<file_id>
Headers: Session cookie (login_required)
Response 200: { "status": "success" }
Response 403: { "error": "You don't have permission to delete this file" }
Response 404: { "error": "File not found" }
```

#### Manual Backup Trigger
```
POST /files/backup/
Response 200:
{
  "message": "Backup completed",
  "results": [
    { "dining_room": "TeleStore-1", "status": "success", "files_backed_up": 3 },
    ...
  ]
}
```

#### API Key Management (web, session-auth)
```
GET  /api-keys/           → Dashboard page
POST /api-key/generate/   → Create new API key
POST /api-key/delete/     → Delete API key (also accepts DELETE)
```

---

## 12. Authentication & Authorization

### User Authentication
- Standard **Django session authentication** for web pages.
- Custom `User` model (`core.User`) extends `AbstractUser`; `AUTH_USER_MODEL = 'core.User'`.
- Login uses email as username (`username=email` on registration).
- `LOGIN_URL = 'auth/login/'`.

### API Authentication
- **API key** passed in `x-api-key` header.
- Validated via `APIKey.objects.get(key=key)`.
- Each successful API call updates `api_key.last_used`.
- Current implementation: any valid API key can read/write any file (no per-file user scoping on view/download — see Known Limitations).

### Authorization
- File deletion requires session login AND ownership check (`stored_file.uploader != request.user`).
- View/download endpoints have ownership checks **commented out** (intentionally public via file_id, similar to Dropbox/Google Drive sharable links).

---

## 13. Background Task System (Celery + Redis)

### Setup

```python
# TeleStore/celery.py
app = Celery('TeleStore')
app.config_from_object('django.conf:settings', namespace='CELERY')
app.autodiscover_tasks()
```

```python
# settings.py
CELERY_BROKER_URL = 'redis://localhost:6379/0'
CELERY_RESULT_BACKEND = 'redis://localhost:6379/0'
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
```

### Running the System

1. **Django web server**: `python manage.py runserver`
2. **Celery worker**: `celery -A TeleStore worker --loglevel=info`
3. **Celery beat** (scheduler): `celery -A TeleStore beat --loglevel=info`
4. **Redis**: Must be running on `localhost:6379`

### Tasks

| Task | Module | Schedule | Purpose |
|---|---|---|---|
| `check_channel_status` | `core.raic.tasks` | Every 6 hours | Detect banned Telegram channels |
| `perform_scheduled_backups` | `core.raic.tasks` | Every 24 hours | Back up files in rooms overdue for backup |

Both tasks are registered via `@shared_task` and discovered automatically by `app.autodiscover_tasks()`.

---

## 14. Configuration & Environment Variables

Configuration is managed via **python-decouple** reading from a `.env` file (not committed to the repository).

| Variable | Required | Description |
|---|---|---|
| `SECRET_KEY` | Yes | Django secret key |
| `DEBUG` | Yes | `True`/`False` |
| `DATABASE_URL` | Yes | PostgreSQL URL (used when `dj_database_url` config is uncommented) |
| `TELEGRAM_API_ID` | Yes | Telegram API ID from my.telegram.org |
| `TELEGRAM_API_HASH` | Yes | Telegram API hash |
| `TELEGRAM_USER_PHONE` | Yes | Phone number of the privileged Telegram user account |
| `TELEGRAM_BOT_TOKEN` | Yes | Token of the primary/admin bot |

### Telegram Credentials Setup
1. Go to [my.telegram.org](https://my.telegram.org).
2. Create an application → get `API_ID` and `API_HASH`.
3. Create one or more bots via [@BotFather](https://t.me/BotFather) → get bot tokens.
4. Add bots to the database via Django admin.
5. Run the app once; Telethon will prompt for the phone number OTP to create the session file.

---

## 15. Database Design

### Entity-Relationship Summary

```
User ──────────────M──< DiningRoomMember >──M──── DiningRoom
  │                                                 │         │
  │                                         current_channel  backup_channel
  │                                                 │         │
  1                                             TelegramChannel
  │                                                 │
  M                                                 1
StoredFile >─────────────────────────────────────── M
  │       │          │
  │       │      backup_channel (FK → TelegramChannel)
  │      bot (FK → Bot)
  │
uploader (FK → User)
```

### Migrations
- `0001_initial.py` — Creates all core tables.
- `0002_storedfile_is_large_file.py` — Adds `is_large_file` boolean.
- `0003_storedfile_backup_message_id_storedfile_message_id.py` — Adds `message_id` and `backup_message_id`.

---

## 16. URL Routing Map

```
/                       → core.views.home_page (redirects to /api-keys/)
/api-keys/              → core.views.api_key_page
/api-key/generate/      → core.views.generate_api_key [POST]
/api-key/delete/        → core.views.delete_api_key [POST/DELETE]

/files/upload/          → files.views.upload_file_view [POST, @csrf_exempt]
/files/view/<file_id>/  → files.views.view_file [GET]
/files/download/<file_id>/ → files.views.download_file [GET]
/files/delete/          → files.views.delete_file [DELETE]
/files/backup/          → files.views.backup_dining_rooms [POST, @csrf_exempt]

/auth/signup/           → authentication.views.signup_view
/auth/login/            → authentication.views.login_view
/auth/logout/           → authentication.views.logout_view

/admin/                 → Django admin site
```

---

## 17. Frontend / Templates

TeleStore has a minimal web frontend — it's primarily an API service.

### Templates

| Template | Purpose |
|---|---|
| `templates/login.html` | Email + password login form |
| `templates/signup.html` | Full name + email + password registration, with Google sign-up button placeholder (non-functional) |
| `templates/apikeypage.html` | Lists user's API keys (masked value shown); allows generating new key and copying to clipboard |

### Static Assets
- `static/styles.css` — Shared styles for login/signup pages.
- `static/api_keys.css` — Styles for the API key management page.

### Navigation
The sidebar in `apikeypage.html` contains dead links (`dashboard.html`, `price_listing.html`, `home.html`) — placeholders for future pages.

---

## 18. Deployment & Infrastructure Notes

### Development
```bash
# Install dependencies
pip install -r requirements.txt

# Configure environment
cp .env.example .env  # (create this manually — not committed)
# Fill in SECRET_KEY, DEBUG=True, TELEGRAM_API_ID, etc.

# Apply migrations
python manage.py migrate

# Run Redis (required for Celery)
redis-server

# Start Celery worker
celery -A TeleStore worker --loglevel=info

# Start Celery beat
celery -A TeleStore beat --loglevel=info --scheduler django_celery_beat.schedulers:DatabaseScheduler

# Start Django
python manage.py runserver
```

### Production Considerations

#### Database
- The config has SQLite active by default. For production, uncomment the PostgreSQL config:
  ```python
  DATABASES = { 'default': dj_database_url.config(default=DATABASE_URL) }
  ```
- A `DATABASE_URL` like `postgresql://user:pass@host:5432/telestore` is needed.

#### Static Files
- `STATIC_ROOT = os.path.join(BASE_DIR, 'staticfiles')`
- Run `python manage.py collectstatic` before deploying.

#### HTTPS & CORS
- `ALLOWED_HOSTS = ['*']` — must be tightened for production.
- `CORS_ALLOW_ALL_ORIGINS = True` — must be scoped to actual client origins.
- `CSRF_TRUSTED_ORIGINS` includes `https://telestore.onrender.com` — deployed on Render.

#### Render Deployment
- The project has been deployed (or is intended for) [Render.com](https://render.com) (`telestore.onrender.com`).
- `django-storages` + `boto3` are in requirements, suggesting static files may be served from S3.

#### Telegram Session
- The `telestore_session.session` file must exist on the server and be authenticated.
- Re-authentication requires interactive phone-number OTP — must be handled carefully in containerized/ephemeral environments.

---

## 19. Known Limitations & Technical Debt

### Security

| Issue | Severity | Notes |
|---|---|---|
| `view_file` and `download_file` require no auth | Medium | Intentional "shareable link" behavior, but not documented as such |
| `ALLOWED_HOSTS = ['*']` | High | Must be locked down in production |
| `CORS_ALLOW_ALL_ORIGINS = True` | High | Overly permissive for production |
| No rate limiting on upload | Medium | A single client can exhaust Telegram bot quotas |
| File deletion auth uses session (not API key) | Medium | Inconsistent with the rest of the API |
| `delete_file` view signature mismatch | High | Defined with `(request, file_id)` signature in view code but URL is `files/delete/` (no `file_id`); `@login_required` + `@DELETE` — functional gap |

### Functional Gaps

| Issue | Notes |
|---|---|
| Large file backup not supported | `backup_dining_room_files()` skips files where `bot is None` (large files uploaded via user client are never backed up) |
| File listing endpoint missing | There is no `GET /files/` to list a user's stored files |
| No file ownership enforcement on view/download | Any user with the `file_id` can access any file |
| Google Sign-Up button is a placeholder | Non-functional in signup page |
| `add_bots_to_channels.py` management command is empty | Stub only |
| `admin_session.session` is unexplained | May be a second admin account session; no code references it |
| Sidebar links in dashboard are dead | `dashboard.html`, `price_listing.html` pages don't exist yet |
| `core/backup.py` duplicates `core/raic/utils.py` | Two parallel implementations of the same backup/migration logic |
| `upload_file_via_user_client` sync wrapper returns wrong value | Calls `loop.run_until_complete(...)` and tries to use `message.media.document.id` but the async version returns `str(message.id)`; there may be a bug here |
| `check_channel_availability` in `raic/utils.py` uses bot API, but `telegram_utils.py` uses Telethon | Inconsistency in implementation |

### Performance

| Issue | Notes |
|---|---|
| Synchronous asyncio wrappers | Each Telethon call creates a new event loop (`asyncio.new_event_loop()`), connecting and disconnecting on every request — high overhead |
| No connection pooling for Telegram | Each operation opens a fresh MTProto session |
| No caching | File metadata is fetched from DB on every request |
| Temp file not cleaned on upload error path | `os.unlink` is in `finally` but exceptions before `temp_file_path` assignment could cause issues |

---

## 20. Glossary

| Term | Definition |
|---|---|
| **Bot API** | Telegram's HTTP REST API for bots; 50 MB upload limit |
| **MTProto** | Telegram's native binary protocol; used via Telethon; 2 GB upload limit |
| **Telethon** | Python library for Telegram MTProto (user client) |
| **Dining Room** | TeleStore's logical grouping of ≤5 users that share a pair of Telegram channels |
| **Primary Channel** | The active Telegram channel where files are stored |
| **Backup Channel** | A mirrored Telegram channel receiving copies of all files |
| **RAIC** | Resilience, Availability & Integrity Control — the automated recovery subsystem |
| **file_id** | For bot uploads: a Telegram opaque string identifier. For user-client uploads: a Telegram message ID |
| **message_id** | An integer index of a message within a Telegram channel |
| **API Key** | `sk-<uuid4hex>` token used to authenticate file API calls |
| **Session file** | Telethon's `.session` SQLite file storing the authenticated user client credentials |
| **DiningRoomMember** | Join table connecting a User to a DiningRoom |
| **Celery Beat** | Celery's periodic task scheduler (equivalent to cron) |
| **RAIC_BACKUP_INTERVAL_DAYS** | Settings variable controlling how often full backups run (default: 7 days) |
| **RAIC_CHANNEL_CHECK_INTERVAL_HOURS** | Settings variable controlling channel health check frequency (default: 6 hours) |

---

*End of TeleStore Technical Documentation*
