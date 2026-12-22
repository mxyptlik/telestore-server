# Item 10: replica backup and recovery

## What changed

Previously, delete removed Telegram content and the database row. A file had only
one legacy backup reference; synchronous backup loops could report success after
partial failure. Restore and retention were not complete workflows.

Now, normal delete moves a file to the recycle bin, revokes sharing, and keeps its
bytes. Separate replica records track destination messages and verification.
Backup runs record per-file results and partial failure. Operators can preview
and execute scoped recovery, reconcile uncertain copies, and purge expired bytes
when policy permits. The SDK and web app expose owner recovery and replica control.

## Storage and ownership

`StoredFile.file_id` stays stable across restoration. `channel` and `message_id`
point to the current primary. File content remains in Telegram. Database rows
retain uploader, file type, size, recovery deadline, replica locations, and audit
events. Primary storage is retained on soft deletion even if no scheduled backup
has run yet; therefore deleting a newly uploaded file does not destroy its only copy.

The default file manager hides deleted records from ordinary queries, including
the dashboard and SDK listing. View/download and upload-status endpoints reject
deleted files. `StoredFile.all_objects` exists for authorized recovery and audit.
User/channel deletion is protected when retained files refer to them; this change
does not introduce generic soft deletion across Django's entire database.

Backups are private channel copies, not owner-accessible Telegram URLs. Owner
replica responses expose opaque row IDs, generation, status, verification time,
and suppression state. They do not expose tokens, chat IDs, or channel invitations.

## Replication policy

Configure `BackupDestination` rows in Django admin for each dining room, using
channels the dedicated Telegram account can read/write. Existing known room backup
channels are imported by migration. New destinations are deliberately provisioned
by an administrator; the application does not create N Telegram channels on demand.

`BACKUP_REPLICA_TARGET` counts backup copies, excluding the primary. For example,
3 means one primary plus three backup destinations. A run selects up to that many
distinct configured destinations. Insufficient active destinations make the run
partial. Existing extra copies are not deleted when the target is lowered.

Each run captures a cutoff time and reads file IDs in bounded database chunks.
Newer uploads wait for the next run. Older failures are revisited; selection is
not solely a timestamp watermark. A verified destination is inspected instead of
copied again. Confirmed missing messages can be recopied. Suppressed destinations
remain intentional exceptions and are not automatically refilled elsewhere.

Copies may come from the primary or any verified surviving replica. `source` and
`generation` record lineage. A generation is not a content version, and an unchanged
file does not gain another full set of copies every 12 hours. Historical run and
audit records remain separate from the current replica inventory.

## Deletion and recovery policy

1. Delete immediately removes normal access and sets a recovery deadline.
2. The owner can restore during that window. Restored files are private.
3. At/after the deadline, only an administrator can restore retained content.
4. With final-copy retention enabled, content remains stored after the deadline.
5. With retention disabled, an explicit owner/API or operator purge can remove every known
   copy after the deadline. Minimal metadata/audit tombstones remain.

Owners can remove extra backup copies before or after soft deletion. The server
requires another accessible verified copy, prevents primary removal through the
replica endpoint, and records suppression before attempting deletion. If Telegram
does not confirm deletion, the row remains unresolved and retryable. No paid
direct-backup-access feature is included.

The policy currently retains all remaining copies when retention is enabled; it
does not automatically reduce them to exactly one. Already-running download streams
cannot be recalled. Signed links issued before delete/restore are invalidated with
a share version. Deliberately re-enabling indefinite public access exposes the
stable direct URL again, as expected for indefinite sharing.

Owner requests after expiry use an off-app process. A request portal is deferred;
revisit it after roadmap items 1-7. There is no background reminder configured.

## Configuration

```env
BACKUP_RECOVERY_DAYS=60
BACKUP_RETAIN_FINAL_COPY_AFTER_EXPIRY=True
BACKUP_REPLICA_TARGET=1
BACKUP_BATCH_SIZE=100
BACKUP_INTERVAL_HOURS=12
BACKUP_SCHEDULE_ENABLED=False
FEATURE_BACKUP_JOBS=True
FEATURE_BACKUP_TRIGGER=True
FEATURE_FILE_RESTORE=True
FEATURE_REPLICA_DELETION=True
FEATURE_DATABASE_BACKUPS=True
```

Restart Django, workers, and Beat after configuration changes. Existing recovery
deadlines are not recalculated when the default number of days changes. Changing
retention to False does not itself delete data; operator purge requires `--execute`,
or an owner must explicitly request DELETE /files/purge/{file_id}/. Both enforce
the recovery deadline and retention policy. FEATURE_FILE_DELETION gates the owner
endpoint. The UI requires confirmation; the SDK method is `permanently_delete(file_id)`.
Purged files leave the recycle bin but retain audit/tombstone records. Independent
database snapshots are not rewritten by file purge. Unknown legacy locations or
uncertain Telegram copy outcomes block purge until reconciled.

Scheduling is off by default. After a successful live drill, enable
`BACKUP_SCHEDULE_ENABLED` and start Celery Beat alongside the worker. This enables
the new replica task, not the old automatic channel promotion code. The single-host
Telethon owner lock remains in effect; no claim of 8,000-operation concurrency is
made. Replica scheduling is not a database-snapshot schedule.

## API and SDK

| Operation | Endpoint |
| --- | --- |
| Soft delete | Existing DELETE /files/delete/{file_id}/ and session variant |
| Recycle bin | GET /files/trash/?after={cursor} |
| Restore | POST /files/restore/{file_id}/ |
| Permanently delete eligible owned file | DELETE /files/purge/{file_id}/ |
| Replica status | GET /files/replicas/{file_id}/ |
| Remove extra copy | DELETE /files/replicas/{file_id}/{replica_id}/ |
| Queue backup run | POST /files/backup/ |
| Read run status | GET /files/backup/status/{run_id}/ |

Owner endpoints accept a valid API key or CSRF-protected session. Cross-owner
objects return 404. Restore permits staff access beyond owner/window scope.
Backup run endpoints require staff session access or `x-internal-token` matching
`INTERNAL_BACKUP_TOKEN`; an ordinary API key does not authorize global backup.
The trigger returns 202 with `run_id`, and status reports counters and errors.

```python
client.delete(file_id)                 # now recoverable; existing return contract unchanged
page = client.list_trash()
next_page = client.list_trash(after=page['next_cursor'])  # only when cursor is not None
copies = client.list_replicas(file_id)
client.delete_replica(file_id, replica_id)
client.restore(file_id)               # returns metadata; restored as private
```

Restore currently waits for verification/forwarding in the request. A connection
timeout does not mean the operation failed: inspect the file/recycle-bin state
before retrying. The CLI is appropriate for large scoped recovery operations.

## Operator workflow

Commands default to a dry run. Channel arguments are database IDs.

```bash
python manage.py recovery backup --all
python manage.py recovery backup --all --execute
python manage.py recovery inspect --file-id FILE_ID
python manage.py recovery restore --file-id FILE_ID --actor-id STAFF_ID
python manage.py recovery restore --file-id FILE_ID --actor-id STAFF_ID --execute
python manage.py recovery restore --user-id USER_ID --actor-id STAFF_ID --execute
python manage.py recovery restore --channel-id OLD_CHANNEL_ID --destination-id NEW_CHANNEL_ID --actor-id STAFF_ID --execute
python manage.py recovery purge --all
python manage.py recovery purge --all --execute
```

Restore can use the retained primary when it is healthy. If it is confirmed missing,
it copies a verified backup into the primary channel. Administrators can choose an
active replacement channel. A failed inspection is not treated as proof that the
primary is absent. Automatic bulk channel promotion is retired; legacy function
and Celery names route to the new backup path or reject unsafe promotion explicitly.

## Interrupted work and reconciliation

Each file uses an atomic database compare-and-set operation token. Backup, delete,
restore, replica removal, and purge acquire it before mutating the file. Network
calls occur outside database transactions. A process crash leaves the token held
for explicit inspection; it is never automatically stolen based only on elapsed time.

A copy intent is saved before forwarding. Its destination message ID is saved as
soon as Telegram returns it. If the response is lost, status becomes `uncertain`;
automatic retry must not send another copy. Known IDs are verified on later runs.
Operator reconciliation requires locating and verifying the actual message.

A purge that stops halfway leaves the file in the trash. Its last delete request may
still take effect, so restoring that file is refused for 10 minutes after the purge
stopped (`purge_interrupted` in the audit trail). Purging again is always allowed.

After stopping the worker that owned an interrupted operation:

```bash
python manage.py recovery unlock --file-id FILE_ID --expected-token TOKEN --actor-id STAFF_ID --reason "Worker stopped and outcome inspected" --execute
python manage.py recovery reconcile --file-id FILE_ID --replica-id REPLICA_ID --message-id MESSAGE_ID --actor-id STAFF_ID --reason "Located destination message" --execute
python manage.py recovery abandon-run --run-id RUN_ID --actor-id STAFF_ID --reason "Worker stopped; per-file records inspected" --execute
```

Do not abandon/unlock running work. Abandoning a run does not erase per-file copy
intents or release file locks. Reconcile those separately, then start a fresh run.
Legacy backups whose locations cannot be determined are marked unresolved and
block purge even if unrelated new replicas exist. They need operator investigation.

Verification checks existence, byte size, and known Telegram document identity.
This is not a full byte-by-byte cryptographic audit of Telegram storage. Current
same-channel replica slots represent current state; immutable events preserve run
history. Replication within Telegram cannot protect against every account-wide or
provider-wide loss.

## Independent database backup

Install updated requirements. Set `DATABASE_BACKUP_KEY` to a separately stored,
base64-encoded random 32-byte key. It must not be the Django secret key. Keep old
keys available for archives encrypted under them. Do not put keys in Git or in
the same backup bucket as the archives.

```bash
python -c "import os,base64; print(base64.b64encode(os.urandom(32)).decode())"
python manage.py database_backup create --output database_backups/UNIQUE_NAME.tsbackup
python manage.py database_backup create --output database_backups/UNIQUE_NAME.tsbackup --execute
python manage.py database_backup create --output database_backups/ANOTHER_UNIQUE_NAME.tsbackup --s3-bucket PRIVATE_BUCKET --execute
python manage.py database_backup decrypt --input database_backups/UNIQUE_NAME.tsbackup --output database_backups/drill.sqlite3 --execute
```

SQLite uses its native consistent backup API and an integrity check. PostgreSQL
uses `pg_dump --format=custom`; install a compatible PostgreSQL client on the host.
Connection passwords are passed in environment variables, not command arguments.
Restore PostgreSQL archives into a fresh isolated database using `pg_restore`;
the command deliberately never overwrites the live database.

Archives use streaming AES-256-GCM, a fresh 96-bit nonce, authenticated metadata,
and a SHA-256 snapshot checksum. Decryption publishes output only after tag and
manifest validation. Existing outputs are never overwritten. The archive size
limit is 60 GiB. See the [cryptography GCM documentation](https://cryptography.io/en/latest/hazmat/primitives/symmetric-encryption/#cryptography.hazmat.primitives.ciphers.modes.GCM).

Native snapshots temporarily exist as plaintext in the operator's temporary
directory; use a private, encrypted local disk and appropriate OS permissions.
Database snapshots include secrets stored in database rows, such as bot tokens.

Optional S3 upload uses the normal boto3 credential chain and supports an HTTPS
`--s3-endpoint`. The bucket must be private and support conditional writes for
both object creation and multipart completion. Upload confirmation checks object
length and checksum metadata, not an independent full readback. A failed upload
retains the local encrypted archive. The command asks S3 to create a new object
only and reports a conflict if the key is already in use. Download and decrypt
an archive from independent storage during drills. A local archive alone does
not protect against host loss.

Use your operator scheduler for periodic snapshot commands with unique names.
No external bucket, secret, snapshot schedule, archive pruning, or Telegram copy
of the database has been configured automatically. Database restore also requires
the separately protected Telegram session/credentials; snapshots do not contain
session files from disk. Retained physical deletions after an older snapshot must
be reconciled with Telegram when restoring that snapshot.

## Deployment and verification

1. Stop web/worker/Beat processes and take a native database backup.
2. Install requirements and run `python manage.py migrate` against the intended database.
3. Check imported backup destinations and unresolved legacy records.
4. Set flags and retention policy, then restart web and workers.
5. Run isolated tests; perform a live drill with disposable files and dedicated channels.
6. Verify content, ownership, private access, last-copy protection, expiry, and independent
   database restore before enabling scheduled replica backups.

Tests include soft deletion before the first backup, duplicate runs, uncertain sends,
identity mismatch on retry, absent vs timed-out primary, restoration from a surviving
backup, owner/admin expiry rules, CSRF, cross-owner rejection, lock conflicts, replica
suppression, last-copy protection, blocked/partial purge, and encrypted SQLite recovery.

Live Telegram, Redis, remote PostgreSQL, and S3 restore drills remain operator work.
No live file contents or credentials were used to validate this change.
