# Feature flags

## Configuration and scope

The implemented flags below are global deployment controls. Set them in the
server `.env` or process environment and restart Django and every Celery worker.
They are read at startup, not changed live. They are not browser preferences.

```env
FEATURE_SIGNUP=False
FEATURE_API_UPLOADS=False
FEATURE_PUBLIC_SHARING=False
```

Run `python manage.py list_feature_flags` to print effective values and descriptions.
The command prints no credentials. All flags in the first table default to True to preserve
existing behavior. A flag permits a feature to run; normal authorization still
applies. Flags do not grant ownership, bypass CSRF, or disable key hashing.

## Implemented catalog

| Environment variable | What False does |
| --- | --- |
| FEATURE_SIGNUP | Blocks password signup routes. Google signup uses its own control below. |
| FEATURE_PASSWORD_LOGIN | Blocks password login routes. Existing sessions remain active. |
| FEATURE_GOOGLE_LOGIN | Blocks Google authentication, including account creation through that flow. |
| FEATURE_API_KEY_CREATION | Blocks new key generation. Existing keys still authenticate and can be revoked. |
| FEATURE_API_UPLOADS | Blocks new HTTP API uploads, synchronous and async. |
| FEATURE_DASHBOARD_UPLOADS | Blocks new session uploads. |
| FEATURE_UPLOAD_RETRY | Blocks retry endpoint and shared retry helper used by the management command. |
| FEATURE_FILE_LISTING | Blocks dedicated API and dashboard file-list JSON routes. Does not redact dashboard statistics. |
| FEATURE_FILE_VIEW | Blocks inline delivery routes, including existing share links. |
| FEATURE_FILE_DOWNLOAD | Blocks attachment delivery, including SDK and range downloads. |
| FEATURE_FILE_DELETION | Blocks user file deletion routes. Does not override Django admin deletion. |
| FEATURE_FILE_RESTORE | Blocks restoration; normal owner deadlines and staff checks still apply. |
| FEATURE_REPLICA_DELETION | Blocks removing extra replica copies. |
| FEATURE_DATABASE_BACKUPS | Blocks creating encrypted database snapshots; recovery decryption remains available. |
| FEATURE_PUBLIC_SHARING | Blocks enabling sharing and anonymous file access, including existing signed links. Owners can access files and revoke sharing. |
| FEATURE_ANALYTICS | Blocks server analytics page route and JSON route. |
| FEATURE_PROFILE_EDITING | Blocks profile updates. |
| FEATURE_PREFERENCES_EDITING | Blocks preference updates. |
| FEATURE_BACKUP_TRIGGER | Blocks manual HTTP backup trigger. Does not block independently invoked backup jobs. |
| FEATURE_BACKUP_JOBS | Stops legacy backup entry points before they copy files. |
| FEATURE_CHANNEL_FAILOVER | Stops legacy monitoring task and channel reassignment/migration entry points. |
| FEATURE_OPERATIONAL_ALERTS | Stops creating and delivering application-level superadmin alerts. Existing alert records remain in Django admin. |

One flag defaults to **False** because it is new behaviour rather than a kill switch:

| Environment variable | What True does |
| --- | --- |
| FEATURE_SPLIT_UPLOADS | Stage 2 big files: stores large uploads as several Telegram messages (parts) and allows `UPLOAD_MAX_FILE_BYTES` above 2 GiB. Off, every upload is one message exactly as before; files already stored in parts stay readable. See [UPLOAD_CONFIGURATION_GUIDE.md](UPLOAD_CONFIGURATION_GUIDE.md) and [BIG_FILES_ROLLOUT.md](BIG_FILES_ROLLOUT.md). |
| FEATURE_DOWNLOAD_LOGIN | Off by default. Large downloads use a second login to the same Telegram account, so they do not block uploads or each other. Off, they use the transfer login as before. See [SELF_HOSTING.md](SELF_HOSTING.md#optional-a-second-login-for-downloads). |

Backup scheduling is disabled unless BACKUP_SCHEDULE_ENABLED=True. FEATURE_BACKUP_JOBS
also gates the new replica runner. Channel monitoring is read-only; automatic legacy
promotion remains disabled regardless of FEATURE_CHANNEL_FAILOVER. Disable both
FEATURE_BACKUP_TRIGGER and FEATURE_BACKUP_JOBS to close manual and job entry points.

Upload admission controls do not cancel already accepted jobs. Status polling
remains available. Background controls are checked at entry, not during every
network operation: work already executing can finish. Restart configuration
consistently across processes; mixed configurations otherwise produce mixed results.

Disabling public sharing suppresses access without changing saved sharing policy.
Re-enabling it can reactivate unexpired shares. To revoke permanently, use the
existing make-private operation on the file.

## Web and SDK behavior

Blocked routes return HTTP 403 with `code: feature_disabled`, the flag's short
name in `feature`, and a readable `error`. The SDK raises `FeatureDisabledError`
(a `TeleStoreError`) with a `feature` attribute. It does not automatically retry.
The existing frontend shows request errors; menus are not dynamically hidden.
The frontend development server serves its own routes, so server flags primarily
enforce their backing requests. Logout, key revocation, password changes, CSRF,
and upload-status polling remain available.

## Mandatory behavior and future dimensions

Ownership, CSRF, password hashing, key hashing, signature/expiry validation,
and private-file authorization are mandatory security rules, not switches.
Stream chunk sizes, timeouts, bot counts, and retention days are numeric settings,
not boolean feature flags. Transport selection is unchanged in this increment.

The resolver `core.features.enabled(name, context=...)` centralizes policy. Today
context has no effect. Future per-user, company, and region overrides require
trusted identity/membership resolution, precedence rules, persistent overrides,
audited changes, and worker context. No public request parameter may select a
different tenant or region policy. A future super-admin dashboard can use this
resolver; scoped enforcement is not implemented yet.

## Retention policy (implemented)

Normal deletion now soft-deletes StoredFile and revokes access. Retained references
protect parent users/channels against cascading deletion; this is not generic
soft deletion of every database table. Django admin file deletion is disabled.

- Keep N configurable replicas with independent per-copy records and run history.
- A user may remove N-1 copies; retain the final copy through the recovery window.
- BACKUP_RETAIN_FINAL_COPY_AFTER_EXPIRY=True retains that copy indefinitely
  after the window, with access restricted to administrators.
- False makes the final bytes eligible for explicit tracked purge after the window.
- Keep a minimal audit/tombstone record independently of retaining file contents.
- Owner restoration stops when the window expires; only administrators can restore
  afterwards, and only while retained bytes exist.
- Restored files are private, and previous public links must remain revoked.
- Replica count changes must not let a subsequent backup recreate deliberately
  removed copies without an explicit policy change.
- Policy changes that permit purging require reviewable impact, a dry run, and
  per-copy outcomes. Configuration alone must never silently purge historical data.

BACKUP_RECOVERY_DAYS defaults to 60. BACKUP_REPLICA_TARGET defaults to 1;
BACKUP_INTERVAL_HOURS defaults to 12 and BACKUP_BATCH_SIZE to 100. Scheduling
requires BACKUP_SCHEDULE_ENABLED=True, configured destinations, and a recovery drill.
Changing retention does not itself purge anything: the operator command defaults
to dry-run and requires --execute for mutations. See [Backup and recovery](BACKUP_RECOVERY.md).
The off-app owner request process is deferred; no request portal is included.
