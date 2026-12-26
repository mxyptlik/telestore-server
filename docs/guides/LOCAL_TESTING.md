# Run and test TeleStore on your own Windows laptop

Every command is for **Git Bash**. There are two ways to run it:

- **Part A, quick look:** one window, fake files, no Telegram. Good for clicking around.
- **Part B, the real thing:** four windows, real uploads to your Telegram.

Part C is every promise TeleStore makes, and how to test it.

In every new Git Bash window, start with these two lines:

```bash
cd ~/Desktop/telestore_library/TeleStore-next
source ../.venv/Scripts/activate
```

To stop any server, click its window and press `Ctrl+C`.

## Part A: quick look (no Telegram)

```bash
python tools/run_build_preview.py
```

Open <http://127.0.0.1:8010/landing/> and sign in:

| Account | Email | Password |
|---|---|---|
| Normal user | `alex@example.invalid` | `LocalPreview!2026` |
| Owner | `owner@example.invalid` | `LocalPreview!2026` |

The files here are only names. Uploading to storage and downloading will not work in this mode.

## Part B: the real thing

### One-time setup

**1. Install Redis inside Ubuntu.** Redis is the to-do list the servers share. Ubuntu asks for your Ubuntu password.

```bash
wsl -d Ubuntu -- sudo apt update
wsl -d Ubuntu -- sudo apt install -y redis-server
```

**2. Make a folder for the test data.** It is separate from your old data.

```bash
mkdir -p ~/Desktop/telestore_library/telestore-local/sessions
```

**3. Make the settings file.** This copies your Telegram details from the old folder, then adds safe local settings at
the bottom. When a setting appears twice, the last one wins.

```bash
[ -e .env ] && echo "STOP: .env already exists" || { cp ../TeleStore/.env .env; cat >> .env <<'EOF'

# ---- Local test settings. The last value wins. ----
DEBUG=True
SECURE_SSL_REDIRECT=False
ALLOWED_HOSTS=localhost,127.0.0.1
CSRF_TRUSTED_ORIGINS=http://127.0.0.1:8020,http://localhost:8020
DATABASE_URL=sqlite:///C:/Users/User/Desktop/telestore_library/telestore-local/db.sqlite3
CELERY_BROKER_URL=redis://127.0.0.1:6379/0
CELERY_RESULT_BACKEND=redis://127.0.0.1:6379/1
CACHE_URL=
TELEGRAM_SESSION_DIR=C:/Users/User/Desktop/telestore_library/telestore-local/sessions
UPLOAD_STAGING_DIR=C:/Users/User/Desktop/telestore_library/telestore-local/staging
UPLOAD_SCRATCH_DIR=C:/Users/User/Desktop/telestore_library/telestore-local/scratch
UPLOAD_RESUMABLE_DIR=C:/Users/User/Desktop/telestore_library/telestore-local/resumable
EMAIL_BACKEND=django.core.mail.backends.console.EmailBackend
PASSWORD_RESET_ORIGIN=http://127.0.0.1:8020
BACKUP_SCHEDULE_ENABLED=False
FEATURE_SPLIT_UPLOADS=False
FEATURE_DOWNLOAD_LOGIN=False
EOF
echo "settings ready"; }
```

Do not skip the Redis lines. The old file points at a shared Redis on the internet, and your laptop could then pick up
another server's jobs. Never share or commit `.env`.

**4. Create the database.**

```bash
python manage.py migrate
```

**5. Sign in to Telegram.** Telegram sends a code. Type it in this window only. It shows as a new device on your account.

```bash
winpty python manage.py shell -c "import asyncio; from core.telegram_utils import get_user_client, disconnect_client; loop = asyncio.new_event_loop(); c = loop.run_until_complete(get_user_client(interactive=True)); loop.run_until_complete(disconnect_client(c)); print('Telegram login saved')"
```

**6. Register your bot.**

```bash
python manage.py sync_bot_from_env
```

**7. Create the owner account.** Use an email different from the one you will sign up with.

```bash
winpty python manage.py createsuperuser
```

### Start it (every time)

Four windows. Leave all of them open.

**Window 1, Redis:**

```bash
wsl -d Ubuntu -- redis-server --port 6379 --save "" --appendonly no
```

If it says the address is already in use, Redis is already running. Leave it.

**Window 2, the website:**

```bash
python manage.py runserver 127.0.0.1:8020 --noreload
```

**Window 3, the worker that moves files to Telegram:**

```bash
python -m celery -A TeleStore worker -Q celery,telegram-session -P threads -c 2 -l info
```

**Window 4, the clock that hands out jobs:**

```bash
python -m celery -A TeleStore beat -l info -s ../telestore-local/celerybeat-schedule
```

Open <http://127.0.0.1:8020/> and **sign up** for a normal account. The first signup creates two private channels in your
Telegram, so it can take a while. The owner account is only for <http://127.0.0.1:8020/owner/>.

### If something goes wrong

| You see | Look at |
|---|---|
| Upload stays on "saving to storage" | Are windows 1, 3 and 4 still running? Read window 3. |
| "Unable to create your account right now" | Telegram sign-in (step 5) or the bot (step 6) |
| Redis connection refused | Window 1 |
| "database is locked" | Try again. The small test database handles one writer at a time. |
| Everything is slow | Close other heavy apps. |

## Part C: every promise TeleStore makes

This list was collected on 24 December 2026 from the website, the in-app docs, the README files, the guides, the app's
own screens and the safety rules in [docs/evaluation/ledger](../evaluation/ledger/README.md).

- **C1** is what you can test by hand, about an hour or two.
- **C2** is the developer promise. One command tests it.
- **C3** is what you cannot see by clicking. Automatic tests cover it.
- **C4** is where the words are bigger than the truth today.

Use copies of files, not your only copy. Have ready: a photo, a PDF, a video over 20 MB and a small folder. Files up to
20 MB travel through the bot and bigger ones through your Telegram login, so always test both sizes.

If you are short of time, do sections A, B, D and E. They decide whether you can trust it with your files.

### C1. Test by hand

**A. Your files come back exactly the same**

- [ ] A small file uploads and ends as stored, not only "uploaded".
- [ ] A file over 20 MB does too.
- [ ] Download both, then run `sha256sum "original" "downloaded"`. The two codes match.
- [ ] A file with spaces, accents or emoji in its name downloads with the same name.
- [ ] A photo shows in the file details, and **Open file** opens it in a tab.

**B. Uploads survive trouble**

- [ ] The tray shows progress, speed and time left, and says "saving to storage" before it says done.
- [ ] Pause a big upload, then resume. It continues and does not start again.
- [ ] Refresh the page during a big upload, then pick the same file. It continues.
- [ ] Turn Wi-Fi off for 20 seconds during an upload. It recovers or offers Retry.
- [ ] During "saving to storage", press `Ctrl+C` once in window 3, wait for it to stop, and start it again. The file
      still finishes and appears once. This can take a few minutes.
- [ ] Discard an unfinished upload. It goes away.
- [ ] A file over the size limit (2,000 MiB) is refused with a clear message.

**C. Organise and find**

- [ ] Upload several files at once, drag files in, and upload a whole folder. The folder keeps its shape.
- [ ] Make a folder, rename it, and put a folder in it.
- [ ] Removing a folder that still has files is refused. Files in the bin count too. An empty one is removed.
- [ ] Rename, move and star a file.
- [ ] The tabs My files, Recent, Shared links and Starred each show the right files.
- [ ] Search by name, filter by type, sort by date and name, switch between grid and list.
- [ ] Select several files and move them to the bin together.
- [ ] Copy a file's ID from its details.

**D. Private until you share**

Use a private browser window that is not signed in.

- [ ] An unshared file's address is refused there.
- [ ] Create a share link. It opens there without an account.
- [ ] Turn sharing off. The same link stops working.
- [ ] Make a link that expires in 1 hour. After an hour it is refused.
- [ ] A second account cannot see or open the first account's files.

**E. Deleted files can come back**

- [ ] Move a shared file to the bin. It leaves your files and its link stops working.
- [ ] Restore it. It opens, it is back in its folder, and it is private again.
- [ ] The permanent delete button is greyed out. See C4.

**F. Your account**

- [ ] The signup page says files are kept in Telegram channels.
- [ ] A weak password is refused. A wrong password does not sign you in.
- [ ] Change your name and password. The old password stops working.
- [ ] Sign in from a second browser, then end that session from Settings. That browser is signed out.
- [ ] "Forgot password" prints an email in window 2. The link works once only.
- [ ] "Forgot password" for an unknown email shows the same message, so it does not reveal who has an account.
- [ ] Light, dark and device theme work and are remembered. So does Reduce motion.

**G. Storage usage**

- [ ] Total size and file count match what you uploaded. Files in the bin are not counted.
- [ ] Usage by file type, the 30-day chart and recent additions look right.

**H. API keys**

- [ ] A new key is shown in full once only.
- [ ] After you delete the key, C2 is refused.

**I. The owner's page**

- [ ] The owner account opens `/owner/`. A normal account is refused.
- [ ] Accounts, signups, storage, uploads and downloads match what you did.
- [ ] Something that was never measured says so. It does not show zero.
- [ ] Both queues show a recent heartbeat. Stop window 3 for over two minutes and they show as stale.
- [ ] **Start backup** makes a second copy of your files. A file's details then list the copy.
- [ ] You can remove that extra copy, and the file still opens.
- [ ] A failed upload appears in the list, and an eligible one can be retried from there.

**J. Easy to use**

- [ ] You can sign in, open a file and close it with only the keyboard (`Tab`, `Enter`, `Esc`).
- [ ] The website still works in a narrow, phone-sized window.

**K. You can run it yourself**

- [ ] Part B worked by following the steps.
- [ ] A switch works. Add `FEATURE_PUBLIC_SHARING=False` to `.env`, restart windows 2, 3 and 4, and sharing is refused.
      Remove it afterwards.

### C2. The developer promise

Create a key under **API keys**, then:

```bash
export TELESTORE_API_KEY='paste-your-key-here'
python tools/local_sdk_check.py --large-mb 25
```

It checks 18 things: uploads from memory, disk, text, JSON, an image and in the background; the same bytes back;
downloading to disk; no duplicate when a request is sent twice; listing; private by default; share and revoke; delete
and restore; permanent delete refused too early; backup copies; and clear errors. It uses its own small files and moves
them to the bin afterwards.

- [ ] It ends with `ALL PASSED`.

Not covered by the script: continuing an interrupted download, `url_upload`, share expiry, and retrying a failed upload.

### C3. Covered by automatic tests

You cannot check these by clicking. They were tested with a fake Telegram.

- Pieces of an upload can arrive in any order, twice, or at the same time, and the file is still right.
- A file with missing or wrong bytes is never marked complete.
- A crash at any of the marked points leaves an upload that can continue, be retried, or is clearly failed.
- Sending the same upload request twice never makes two files.
- A file's Telegram messages are deleted only when the rules allow it.
- One user cannot take all the upload capacity.
- Asking for any part of a file returns exactly that part.
- The last verified copy cannot be removed.
- Owner actions are recorded and happen at most once.
- Apps using SDK 0.2.2 and 0.2.3 keep working.

To run them all (about 25 minutes on this laptop):

```bash
python -m pytest -q
```

### C4. Where the words are bigger than the truth

| What is said | What is true today |
|---|---|
| "Quick previews" | Only JPG, PNG, GIF and WebP photos show in the browser, and plain text opens in a tab. **Videos, music and PDFs download instead of playing or opening.** |
| "Your files, everywhere" | It is a website. There is no phone app or desktop sync folder. On your laptop, it works only while the servers run. |
| Permanent delete | Blocked for 60 days. With the default settings it stays blocked after that too. |
| "Files can be replicated to backup channels" | Automatic backups are off. Until you press **Start backup**, each file has one copy. |
| "Uploads up to 2 GiB" | The server's default limit is 2,000 MiB, a little less. The full size was never tried on real Telegram. |
| `upload_image` "rejects non-image content" | It can go by the file's name. A text file renamed to `.png` is accepted. |
| Files above 2 GB | Built, tried once with small pieces on real Telegram, switched off. |
| Faster downloads with a second login | Built, not tried on real Telegram, switched off. Until then, one big download can make other big transfers wait or fail. |
| Google sign-in | Needs its own setup. Off here. |

These are not promised and do not exist yet: thumbnails, older versions of a file, sharing a whole folder, sharing with a
named person, and editing files in the browser.
