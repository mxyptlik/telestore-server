# Faster files: downloads, thumbnails, duplicates and Telegram accounts

Status: plan v0.2, 2026-12-23. **Step 1 is built** locally as `download_login`, off by default and not yet tried on real Telegram. Nothing else is built. Follows the [Evaluation Philosophy](../evaluation/PHILOSOPHY.md).

## Goal

Storage first, with fast access to your own files and normal sharing. TeleStore is not a public streaming site.

| Piece | What the user gets | Risk tier |
|---|---|---|
| A. Telegram logins you control | Uploads and downloads stop blocking each other; more accounts can be added later | A |
| B. Connection kept open | Videos start and skip sooner | A |
| C. Several download pieces at once | Large files arrive sooner | A |
| D. Thumbnails | Photo and video folders load quickly | B (access to them is A) |
| E. Skip files you already have | A repeated upload finishes almost at once | A |

Not in this plan: a server cache of popular files, and compression.

## What happens today

Checked in the code on 2026-12-23. "Large file" means one sent through the Telegram user login. Small files go through bots and are not affected by the first four points.

1. **Only one process can use the Telegram login at a time.** `get_user_client()` takes an exclusive lock on `<session>.owner.lock`. A download (`TelegramDownloadStream`) keeps it until the last byte.
   - A second large download waits, and fails after 30 seconds (`TELEGRAM_DOWNLOAD_START_TIMEOUT`).
   - Two large uploads can run together, but a large upload waits for a running download for up to 10 minutes (`TELEGRAM_USER_SESSION_LOCK_TIMEOUT`).
   - A download started during a large upload can fail the same way.
2. Every download makes a new connection, looks up the channel and message, and then disconnects. A split file repeats this for every part.
3. Pieces of 512 KB, Telethon's maximum, are requested one after another.
4. The browser holds a web thread for the whole download. Gunicorn is set to 4 threads.
5. The file panel shows an image by loading the original. There are no thumbnails, and Pillow and FFmpeg are not installed.
6. The duplicate check is off (`UPLOAD_DEDUP_CHECK_ENABLED`). It covers one user's files, the browser uses it only up to 64 MB, and the Python SDK does not use it. It returns the existing file and never makes a second entry.
7. Permanent delete refuses to run when another file uses the same Telegram message (`ensure_unshared`). That is safe, but a shared copy could then never be purged.

Point 1 comes first: sending more pieces at once does not help someone who is waiting for the lock.

## A. Telegram logins you control

**First build.** The same Telegram account, logged in twice, with a separate session file for each job:

| Login | Used by | Behaviour |
|---|---|---|
| `transfer` (today's login) | Upload worker, backup, delete, channel setup | As now: lock taken when needed, released when idle |
| `download` (new, optional) | Web process | Kept open; shared by all downloads in that process |

Without a `download` login, everything works as it does today.

One session file must never be open in two processes. The first version therefore supports one web process with a `download` login. A server with several web processes needs one login for each, or a small download service that owns the login. Choose that only when such a server exists.

**Built so more accounts can be added.** A new `TelegramAccount` table:

| Field | Meaning |
|---|---|
| name, role | `transfer` or `download` |
| session name | File name inside the private sessions folder. Never the session contents, phone number or keys |
| state | `active`, `paused`, `draining` (finishes current work, takes no more), `login_needed` |
| limits | Transfers at once, pieces at once, daily bytes |
| health | Last success, last Telegram wait and its length |

A second table records which account can open which channel, and when that was last checked.

**Your controls:**

- `telegram_accounts` flag, off by default. With it off, only today's login is used.
- Commands to add, check, pause, resume and drain an account. The login itself is always done by a person at the server's terminal.
- An emergency pause for all downloads, leaving uploads running.
- Every change is recorded. The same controls move into the [Control Center](CONTROL-CENTER.md) later.

**Rules for choosing an account:**

- Use only active accounts that can open the file's channel, then the least busy one.
- Never add an account to a channel automatically.
- When Telegram tells an account to wait, that account waits. Its work is not moved to another account to get around the limit.
- Two accounts are not a backup: if one is lost, its private channels may be lost with it. Copies in other channels are still needed.

**Limit to accept:** using many accounts can get them restricted by Telegram. Start with one account and add another only when measurements show a need.

## B. Connection kept open

- One long-lived owner in the web process holds the `download` connection. Each download borrows it.
- It closes after a quiet period (start with 5 minutes) and reconnects after a drop.
- Channel and message lookups are remembered for a short time. If Telegram says a file reference has expired, look it up again and continue from the same byte.
- For split files, the next part is looked up before the current one ends.
- Closing the browser cancels only that download.
- Before each new response, access is checked as it is now. An open connection never skips an access check.

## C. Several download pieces at once

- Ask for up to 4 pieces of 512 KB and return them strictly in order.
- Begin with 1 piece, so a small range or a skip in a video does not fetch data nobody wants. Grow while it helps; shrink on errors or when Telegram asks to wait.
- Limits: pieces per download, pieces per login, and memory. Four pieces is 2 MB per download.
- If the browser reads slowly, stop asking for more.
- Retry one failed piece, not the whole download. If a piece has the wrong length, end the download with an error; never fill the gap.
- Share the login fairly, so one 10 GB download cannot starve a photo.
- The four web threads remain a limit. Measure first, then raise the number to match the server's memory.

Flags: `persistent_downloads` and `parallel_downloads`, both off by default.

## D. Thumbnails

- Pictures: 256 px and 1024 px WebP, with location and camera details removed. Videos: one still frame.
- Made by a background worker from the uploaded copy, before that copy is cleaned up, so nothing is fetched back from Telegram. The upload is "Done" without waiting for them.
- For split videos the first part may be deleted before the end arrives, and some MP4s keep their index at the end. Try from the first part; if that fails, show the normal icon.
- Stored on the server's disk with a size limit. They can always be made again, so they are not backed up.
- Older files get thumbnails slowly in the background, or when first opened. Large videos are skipped unless the owner allows them.
- A thumbnail has the same access rules as its file, including expired links and trash. It is removed when the file is purged.
- **Safety:** picture and video files can be built to attack the program that opens them. Run the work in a separate process with time, memory, pixel and file limits and no network. Never make SVG thumbnails.
- New dependencies: Pillow, and FFmpeg in the container. Without FFmpeg, videos keep their icon.

Flag: `thumbnails`, off by default.

## E. Skip files you already have

**Recommended behaviour:** the user gets a normal new file entry with its own name, folder, sharing and trash. Both entries point to the same Telegram message.

**The deleting decision (agreed by the owner, 2026-12-23):** deleting one entry never affects the other. The Telegram message is deleted only when the last entry using it is permanently deleted. Files in the trash still count as using it.

How it works:

1. The client sends the size. If the user has no file of that size, upload at once with no extra work.
2. If a size matches, the client calculates the SHA-256 and asks again. For very large files the interface says "Checking for a copy" and lets the user skip the check.
3. In one database transaction the server locks the original, checks that it is stored and not being purged, and creates the new entry.
4. If anything is uncertain, upload normally.

Safety and limits:

- Only the same user's files are compared. Matching across users would reveal who has a file.
- An API key matches only files that the key can already read. Otherwise, knowing a hash would be enough to get another key's file.
- The match uses hashes TeleStore calculated from the stored bytes. Files without a saved hash are not matched.
- Purge changes from "refuse if shared" to "remove this entry, keep the message". Copies in backup channels follow the same rule.
- One lost message now affects every entry that shares it, so backups matter more.
- The account's storage total counts each entry in full. The owner panel shows the real space separately.
- SDK 0.2.2 and 0.2.3 must keep working. A new SDK version can use the check.

This is also the base for "changed-pieces upload" in Stage 4, which shares messages between versions in the same way.

Flag: `shared_copies`, off by default. Turning it off stops new sharing; existing shared files keep working. The code that understands shared messages must therefore stay deployed once the flag has been used.

## Step 1 as built

- `core/download_login.py`: one connection shared by the web process's downloads, closed after 5 quiet minutes. This already includes the kept-open connection from B; faster lookups and preparing the next part early are still to do.
- One flag, `download_login`, instead of `telegram_accounts` and `persistent_downloads`. The account table and the pause and drain controls are postponed: with one owner and one account, they would have nothing to control.
- `manage.py telegram_download_login` signs in, and `--check` tests the login.
- If the login is missing, signed out or used by another process, downloads work as before and an alert is recorded.
- Step 0 and the live check of step 1 are ready as `tools/live_transfer/download_login_drill.py`. The owner runs it, because Telegram sends a sign-in code. Not run yet.

## Rules to add to the ledger

| ID | Rule |
|---|---|
| INV-DLD-001 | Bytes are returned in order and equal the requested slice, however many pieces are requested at once. |
| INV-DLD-002 | Memory and pieces in progress never exceed the set limits. |
| INV-DLD-003 | A failed or cancelled download never affects another download, and frees everything it borrowed. |
| INV-DLD-004 | A download in progress does not stop an upload from starting, or the reverse, when a `download` login is set up. |
| INV-TGA-001 | A session file is open in at most one process at a time. |
| INV-TGA-002 | A paused, draining or logged-out account is never given new work. |
| INV-TGA-003 | Work is given only to an account that can open the file's channel, and never moved to avoid a Telegram wait. |
| INV-THM-001 | A thumbnail is served only to someone who could open the file at that moment. |
| INV-THM-002 | A failed thumbnail never fails or delays an upload. |
| INV-DUP-001 | A shared Telegram message is deleted only when no entry, trash item, part or copy uses it. |
| INV-DUP-002 | A new entry is linked only to a fully stored message with the same size and SHA-256, owned by the same user and readable by the caller. |
| INV-DUP-003 | Renaming, moving, sharing, trashing or purging one entry never changes another. |

They become ledger rows when each step starts. INV-DUP-001 extends INV-PRT-004.

## Build order

Each step has a gate. The next step waits for it.

| Step | Work | Gate |
|---|---|---|
| 0 | **Measure first.** Extend `split_drill.py`: time to first byte, time to skip, full speed, 2 downloads together, download during upload | Numbers saved in RESULTS.md |
| 1 | A (first build): account table, `download` login, flags and commands | Existing tests pass with flags off; two processes cannot open one session |
| 2 | B: connection kept open | Drops, expired references and closed browsers tested against the fake Telegram |
| 3 | C: several pieces at once | Random sizes, ranges, delays and failures always give the exact bytes; live before and after |
| 4 | E: shared copies | TLA+ model of link against purge finds no violation, and its deliberately broken version fails; crash tests at each step |
| 5 | D: thumbnails | Access tests; harmful sample files are contained; uploads are no slower |
| 6 | More accounts | Only if step 0 numbers, repeated in real use, show that one account is the limit |

Steps 4 and 5 do not depend on 1 to 3 and can change places.

**Checks per piece**

- **TLA+:** account ownership and draining (A), link against purge (E, extending `specs/deletion/Lifecycle.tla`).
- **Property tests:** order and exact bytes (C), random delete, restore and purge sequences (E).
- **Fault tests:** dropped connection, Telegram wait, expired reference, wrong-length piece, crash between database steps.
- **Mutation tests:** the piece scheduler and the "can this message be deleted" check.
- **Monitors:** shared messages missing or deleted while in use; accounts needing a login; downloads that failed to start.
- **Live test:** small, on the QA login, only after the owner agrees.

## Targets

Set after step 0. No speed is promised before it is measured.

- Two large downloads run together, and an upload runs during a download. Today they cannot.
- Median time to first byte and time to skip are at most half of today's.
- Full download speed on one file improves, with no increase in failed downloads or Telegram waits.
- Repeating an upload of a file already stored sends no file data.

## Turning it on

1. Release with every flag off.
2. On a test server, create the `download` login and turn on the open connection, then several pieces.
3. Use it on the owner's account for a week and watch failures and Telegram waits.
4. Turn it on for everyone. Any flag can be turned off again; for shared copies, see the note in E.

Health monitoring (7a) should come before step 3 of this list, so the owner can see problems.

## Decisions for the owner

| # | Question | Answer |
|---|---|---|
| 1 | When one of two shared entries is deleted | **Agreed 2026-12-23.** The other is untouched; Telegram's copy goes only with the last one |
| 2 | How shared entries count towards storage | Recommended: each counts in full for the user |
| 3 | Log in the same account a second time for downloads | Recommended: yes. It is needed for steps 1 to 3 |
| 4 | Video thumbnails, which add FFmpeg to the server | Recommended: pictures first, videos after |
