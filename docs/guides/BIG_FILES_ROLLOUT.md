# Rolling out big files (Stage 2: split uploads)

Big files are stored as several Telegram messages ("parts"). The feature is
behind `FEATURE_SPLIT_UPLOADS`, which is **off by default**. This guide turns it
on in four steps, each with a check that must pass before the next one. How the
feature works and every setting: [UPLOAD_CONFIGURATION_GUIDE.md](UPLOAD_CONFIGURATION_GUIDE.md#big-files-storing-one-file-in-several-parts-stage-2).
The design rules it must keep are `INV-PRT-001`..`009` in
[docs/evaluation/ledger/parts.yaml](../evaluation/ledger/parts.yaml); the TLA+
model is [specs/upload/Parts.tla](../../specs/upload/Parts.tla).

## Before step 1: deploy with the flag off

1. Deploy the release. Migrations `core.0024` and `core.0025` run: every
   existing file gets one "part" row that mirrors its own location
   (`part_count = 1`). Reading those files does not change: one-part files keep
   the old single-message code path.
2. Check, with the flag still off:
   - `python manage.py check_part_invariants` prints `OK` for every rule.
   - Downloads, range downloads and SDK uploads behave as before (the full test
     suite covers this; spot-check a few real files).
   - Celery beat runs `sweep-split-uploads` (does nothing while no split upload
     exists) and `check-invariants` (every invariant monitor, every 15 minutes).
3. Make sure the Telegram session worker consumes `TELEGRAM_SESSION_QUEUE`:
   `files.tasks.transfer_part_task` and `files.tasks.sweep_split_uploads` are
   routed there.
4. Confirm the server has the fast SHA-256 backend (OpenSSL midstate). In a
   Django shell: `from files.parts.hashing import fast_backend_available; fast_backend_available()`
   must be `True`; otherwise split uploads stay off for everyone.

Rollback at this point: nothing to do. To leave the release entirely, migrate
`core` back to `0023` (allowed while no file has more than one part).

## Step 1: owner only

```env
FEATURE_SPLIT_UPLOADS=True
UPLOAD_SPLIT_USERS=superusers
UPLOAD_MAX_FILE_BYTES=53687091200   # 50 GiB
UPLOAD_PART_SIZE_BYTES=1073741824   # 1 GiB (default)
UPLOAD_PART_WINDOW=2                # default
```

Restart Django and every Celery worker. Staging disk needed per big upload is
at most `UPLOAD_PART_WINDOW × UPLOAD_PART_SIZE_BYTES` (2 GiB with the
defaults), not the file size. Check `UPLOAD_DISK_MIN_FREE_BYTES` headroom
for that.

Check:
- A superuser's session reports `upload_split.enabled: true` and a 50 GiB
  limit; any other account still reports 2 GiB or less.
- Upload a 3–5 GiB file from the web app as the owner. The receipt shows
  `chunk_mode: split`; staging never holds more than two part files; the file
  downloads byte-identical (compare SHA-256) and range requests across a part
  boundary work.
- Trash and restore it; purge a test copy and confirm its messages were
  deleted (`PartOrphan` rows end `deleted`), and that no other file lost a
  message.
- `check_part_invariants` stays `OK`.

Rollback: set `FEATURE_SPLIT_UPLOADS=False` and restart. New uploads go back to
one message (2 GiB). Files already stored in parts stay readable; unfinished
split uploads keep finishing or expire through the sweeper.

## Step 2: live drill with the transfer tools

Run the live transfer drill in `tools/live_transfer/` against the deployment,
as the owner, with a large file (at least three parts), including:
- killing the Telegram session worker in the middle of a part transfer and
  restarting it (the part's lease expires; recovery finds the message by its
  operation token or sends the part again; no duplicate message remains);
- a client that disconnects mid-upload and resumes from the same receipt;
- a FloodWait (heavy parallel uploads) — parts back off and finish.

Record results (sizes, times, any alert) in the drill log. This step was **not**
run as part of the Stage 2 implementation; it needs the owner's Telegram
account.

A small version without Docker passed on 2026-12-23: `python tools/live_transfer/split_drill.py`
(see [RESULTS.md](../evaluation/RESULTS.md)). It does not replace this step: its files are small and no
worker is killed.

## Step 3: everyone

```env
UPLOAD_SPLIT_USERS=
```

Optionally set `UPLOAD_USER_QUOTA_BYTES` first if accounts must be bounded now
that single files can be 50 GiB.

Check for a week: no `invariant_violation.*` alerts, no `split_upload.*`
failures without a known cause, receipts reporting `parts_failed` are rare and
were retried.

## What to watch

| Signal | Meaning | Action |
| --- | --- | --- |
| Alert `invariant_violation.<check>` | A ledger rule failed against real data. | Treat as an incident: stop new split uploads (flag off), inspect with `check_part_invariants`, do not delete anything by hand. |
| Alert `split_upload.checksum_mismatch` | Client bytes did not match the digest it sent. | Usually a client or proxy problem; the upload failed cleanly and its parts are deleted. |
| Alert `split_upload.staging_corrupted` | Staged bytes changed on disk after verification. | Check the staging disk. |
| `stalled_split_uploads` violations | A finalizing upload has not finished for 6 hours, or a part is parked. | Check the Telegram session worker; retry a parked part from **Failed file parts** in the owner console. |
| `orphan_part_messages` violations | Queued Telegram deletions are not draining. | Check the sweeper task and Telegram access. |
