# deletion/Lifecycle.tla - trash, restore, purge and extra copies

Models `core/recovery.py` (one-message files) and, with `Split = TRUE`,
`files/parts/lifecycle.py` with its deletion queue. Rules: INV-DEL-001 and
INV-DEL-002. Operations are small processes that hold the file's operation lock
while they talk to Telegram; between their steps the clock moves, Telegram loses a
message, a timed-out delete is carried out late, or the process dies.
`tests/core/test_recovery_machine.py` drives the real code with the same action names.

| Config | Purpose | Expect | Result (2026-12-22, 1 worker) |
|---|---|---|---|
| `Lifecycle.cfg` | one-message file and its copy: 2 crashes, 1 lost message, 3 timeouts | pass | 146,300 states / 50,763 distinct, depth 57, 25 s |
| `LifecycleSplit.cfg` | the same for a file stored in parts | pass | 52,265 / 16,151 distinct, depth 30, 13 s |
| `LifecycleShared.cfg` | two files that share one message (what deduplication would create), 1 crash, 1 timeout | pass | 185,655 / 42,734 distinct, depth 26, 17 s |
| `LifecycleSharedSplit.cfg` | the same for files stored in parts | pass | 303,777 / 76,094 distinct, depth 28, 16 s |
| `LifecycleD2.cfg` | finding D-2: restore right after a timed-out purge | violation `NeededMessageNeverDeleted` | trace of 10 states |
| `LifecycleNoLock.cfg` | mistake: no operation lock | violation `NeededMessageNeverDeleted` | trace of 9 states |
| `LifecycleNoRefCheck.cfg` | mistake: purge ignores other files using the message | violation `NeededMessageNeverDeleted` | trace of 6 states |

Properties: `NeededMessageNeverDeleted` (INV-DEL-001), `RestorableUntilDeadline`
(INV-DEL-002), `LiveFilesKeepACopy`, `PurgedOnlyAfterDeadline`,
`PurgeLeavesNothingBehind`, `TypeOK`.

## Finding D-2 (real race, fixed in `core/recovery.py`)

An expired file is purged; the delete request times out, so its outcome is unknown and
the lock is released. A staff member restores the file, which is still there. Telegram
then carries out the delete and the restored, live file is gone. The fix records when a
purge was interrupted and refuses a restore for 10 minutes after that
(`PURGE_SETTLE`), because by then the request has either happened or never will. That
10 minutes is an assumption about Telegram, and it is the model's `PurgeSettles`.
Files stored in parts were never affected: they are marked purged before any delete.

## What the model shows but does not solve

- **A crash blocks a restore until an operator unlocks the file.** The lock is never
  taken over automatically (`docs/guides/BACKUP_RECOVERY.md`). `RestorableUntilDeadline`
  says the bytes are kept, not that the owner's click works at that moment, and the
  deadline keeps running meanwhile.
- **A timed-out replacement copy** of a one-message file also waits for an operator.
- **Two one-message files that share a message can never both be purged:** each purge
  refuses because of the other. Nothing shares messages today; deduplication must decide
  this. Files stored in parts do not have the problem.

Not modelled: more than one backup channel, staff choosing a new destination channel,
legacy backup fields, and the sizes and identities that verification compares. A split
file is one part, since every part takes the same steps.
