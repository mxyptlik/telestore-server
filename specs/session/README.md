# Telegram logins

`DownloadLogin.tla` models who may open the transfer and download logins, and when a quiet
connection closes. Code: `core/download_login.py`, `get_user_client()` in `core/telegram_utils.py`.

| Config | Purpose | Expect | Distinct states |
|---|---|---|---|
| `DownloadLogin.cfg` | supported setup: one web process, own login; also checks that a waiting upload starts | pass | 27 |
| `DownloadLoginTwoWeb.cfg` | two web processes; the second falls back | pass | 119 |
| `DownloadLoginOff.cfg` | feature off: a download makes an upload wait | violation `DownloadNeverBlocksUpload` | 5 |
| `DownloadLoginNoLock.cfg` | no file lock | violation `OneProcessPerLogin` | 25 |
| `DownloadLoginNoRecheck.cfg` | quiet timer closes without checking again | violation `SharedConnectionStaysOpen` | 29 |

Limits: up to 3 downloads per process, one upload. Bytes, Telegram errors and reconnecting are not
modelled; `tests/core/test_download_login.py` covers them with a fake Telegram.
