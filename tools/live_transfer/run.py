"""Launch an isolated live Telegram transfer drill using Docker Compose."""
import argparse
from contextlib import closing
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
PATHS = ("direct", "filesystem-resumable", "filesystem-multipart",
         "s3-resumable", "s3-multipart", "ui-filesystem-resumable",
         "ui-s3-resumable", "immediate-relay")
STAGED_PATHS = tuple(path for path in PATHS if path not in ("direct", "immediate-relay"))
TRANSPORTS = ("single-bot", "pool", "session")
BOT_BYTES = 4 * 1024**2
DIRECT_LIMIT = 5 * 1024**2
BOT_LIMIT = 20 * 1024**2
MAX_BYTES = 2_000 * 1024**2
TELEGRAM_KEYS = ("TELEGRAM_API_ID", "TELEGRAM_API_HASH",
                 "TELEGRAM_USER_PHONE", "TELEGRAM_BOT_TOKEN")


def credentials(env_file):
    values = {}
    for line in env_file.read_text(encoding="utf-8-sig").splitlines():
        key, separator, value = line.partition("=")
        if separator and key.strip() in (*TELEGRAM_KEYS, "TELEGRAM_BOT_TOKENS"):
            values[key.strip()] = value.strip().strip('"').strip("'")
    for key in TELEGRAM_KEYS:
        if not values.get(key):
            raise ValueError(f"Missing {key} in the private environment file.")
    return {"LIVE_QA_" + key: value for key, value in values.items()}


def select_session(path):
    if path:
        candidates = [path]
    else:
        staging = Path(tempfile.gettempdir()) / "telestore-live-stage-01a26731"
        candidates = [staging / "sessions" / "telestore_session.session",
                      ROOT / "sessions" / "telestore_session.session",
                      ROOT / "telestore_session.session"]
    session = next((item for item in candidates if item.is_file()), None)
    if session is None:
        raise ValueError("An authorized Telegram session is required. Pass --session PATH.")
    return session.resolve()


def copy_session(source, destination):
    # SQLite backup includes committed WAL data without modifying the source session.
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original:
        with closing(sqlite3.connect(destination)) as copy:
            original.backup(copy)


def is_s3(path):
    return path.startswith("s3-") or path.startswith("ui-s3-")


def compose_config(run_dir, path, size, hours, minio_image, transport="auto"):
    project = run_dir.name
    password = secrets.token_urlsafe(24)
    minio_password = secrets.token_urlsafe(24)
    environment = {
        "DJANGO_SETTINGS_MODULE": "TeleStore.settings",
        "PYTHONPATH": "/app:/app/sdk/python",
        "DEBUG": "True", "SECRET_KEY": secrets.token_urlsafe(48),
        "ALLOWED_HOSTS": "web,localhost,127.0.0.1",
        "SECURE_SSL_REDIRECT": "False",
        "DATABASE_URL": f"postgresql://postgres:{password}@db:5432/postgres",
        "CELERY_BROKER_URL": "redis://broker:6379/0",
        "CELERY_RESULT_BACKEND": "redis://broker:6379/1",
        "CACHE_URL": "redis://broker:6379/2",
        "TELEGRAM_SESSION_DIR": "/qa/session",
        "TELEGRAM_BOT_API_BASE_URL": "https://api.telegram.org",
        "TELEGRAM_LOCAL_BOT_API_ENABLED": "False",
        "TELEGRAM_LOCAL_BOT_API_USE_FILE_URI": "False",
        "FEATURE_SIGNUP": "False", "FEATURE_GOOGLE_LOGIN": "False",
        "FEATURE_BACKUP_JOBS": "False", "FEATURE_DATABASE_BACKUPS": "False",
        "FEATURE_BACKUP_TRIGGER": "False", "FEATURE_OPERATIONAL_ALERTS": "False",
        "FEATURE_CHANNEL_FAILOVER": "False", "UPLOAD_DIRECT_ENABLED": "True" if path == "immediate-relay" else "False",
        "UPLOAD_STAGING_BACKEND": "s3" if is_s3(path) else "filesystem",
        "UPLOAD_STAGING_DOMAIN": project,
        "UPLOAD_STAGING_DIR": "/qa/staging", "UPLOAD_RESUMABLE_DIR": "/qa/receipts",
        "UPLOAD_SCRATCH_DIR": "/qa/scratch", "TMPDIR": "/tmp",
        "UPLOAD_MAX_FILE_BYTES": str(MAX_BYTES),
        "UPLOAD_DISK_MIN_FREE_BYTES": str(1024**3),
        "UPLOAD_SCRATCH_MAX_BYTES": str(MAX_BYTES),
        "TELEGRAM_SESSION_TRANSFER_CONCURRENCY": "1",
        "TELEGRAM_UPLOAD_PARTS_IN_FLIGHT": "4",
        "QA_MODE": path, "QA_TRANSPORT": transport, "QA_BYTES": str(size), "QA_SECONDS": str(int(hours * 3600)),
        "PORT": "8000",
        "BOT_UPLOAD_MAX_SIZE": str(1 if transport == "session" and path != "immediate-relay" else BOT_LIMIT),
        "UPLOAD_DIRECT_MAX_BYTES": str(DIRECT_LIMIT),
        "QA_POOL_TOKENS": "${LIVE_QA_TELEGRAM_BOT_TOKENS:-}",
    }
    for key in TELEGRAM_KEYS:
        environment[key] = "${LIVE_QA_" + key + ":?private Telegram credential required}"
    if is_s3(path):
        environment.update({
            "UPLOAD_STAGING_S3_ENDPOINT": "http://minio:9000",
            "UPLOAD_STAGING_S3_REGION": "us-east-1",
            "UPLOAD_STAGING_S3_BUCKET": "qa-staging",
            "UPLOAD_STAGING_S3_PREFIX": "qa",
            "UPLOAD_STAGING_S3_ACCESS_KEY_ID": "telestore-qa",
            "UPLOAD_STAGING_S3_SECRET_ACCESS_KEY": minio_password,
        })
    app = {
        "image": "telestore-live-qa:local", "environment": environment,
        "volumes": [
            {"type": "bind", "source": str(run_dir), "target": "/qa"},
            {"type": "bind", "source": str(HERE / "drill.py"), "target": "/tmp/live-drill.py", "read_only": True},
        ],
    }
    runner_command = ["python", "/tmp/live-drill.py"]
    if path != "direct":
        runner_command = ["sh", "-c", "python -m pip install --disable-pip-version-check -q requests-toolbelt==1.0.0 && exec python /tmp/live-drill.py"]
    services = {
        "runner": {**app, "build": {"context": str(ROOT)}, "command": runner_command},
        "web": {**app, "command": ["python", "deploy/single_host.py"]},
        "db": {"image": "postgres:16-alpine", "environment": {"POSTGRES_PASSWORD": password},
               "healthcheck": {"test": ["CMD", "pg_isready", "-U", "postgres"], "interval": "2s", "retries": 40}},
        "broker": {"image": "redis:7-alpine"},
    }
    if is_s3(path):
        services["minio"] = {
            "image": minio_image, "command": ["server", "/data"],
            "environment": {"MINIO_ROOT_USER": "telestore-qa", "MINIO_ROOT_PASSWORD": minio_password},
            "volumes": ["objects:/data"],
        }
    return {"name": project, "services": services, "volumes": {"objects": {}} if is_s3(path) else {}}


def run_command(base, args, environment, check=True):
    return subprocess.run([*base, *args], cwd=ROOT, env=environment, check=check).returncode


def cleanup(base, environment, run_dir):
    # Stop the worker before another process opens its Telegram session.
    run_command(base, ["stop", "-t", "70", "web"], environment, check=False)
    channel = run_dir / "channel.json"
    cleaned = True
    if channel.exists():
        cleaned = run_command(
            base, ["run", "--rm", "--no-deps", "runner", "python", "/tmp/live-drill.py", "cleanup"],
            environment, check=False,
        ) == 0
    down = run_command(base, ["down", "--volumes", "--remove-orphans"], environment, check=False)
    if cleaned and down == 0:
        for child in (run_dir / "session").glob("telestore_session.session*"):
            if child.is_file():
                for attempt in range(10):
                    try:
                        child.unlink()
                        break
                    except PermissionError:
                        if attempt == 9:
                            print(f"Session copy still locked; rerun --cleanup {run_dir}", flush=True)
                            return False
                        time.sleep(1)
        # The run owns this marker and these isolated temporary files only.
        for name in ("source.bin", "download.bin", "download.bin.part"):
            (run_dir / name).unlink(missing_ok=True)
        for name in ("staging", "receipts", "scratch", "tmp"):
            path = run_dir / name
            if path.is_dir():
                if path.resolve().parent != run_dir.resolve():
                    raise ValueError("Temporary directory escaped the run root.")
                shutil.rmtree(path)
    else:
        print(f"Cleanup incomplete. Retry with --cleanup {run_dir}", flush=True)
    return cleaned and down == 0


def run_path(path, args, environment, transport, size):
    run_dir = Path(tempfile.mkdtemp(prefix="telestore-live-qa-")).resolve()
    print(f"Run directory: {run_dir}", flush=True)
    for name in ("session", "staging", "receipts", "scratch", "tmp"):
        (run_dir / name).mkdir()
    copy_session(select_session(args.session), run_dir / "session" / "telestore_session.session")
    config = compose_config(run_dir, path, size, args.hours, args.minio_image, transport)
    compose_file = run_dir / "compose.json"
    compose_file.write_text(json.dumps(config, indent=2), encoding="utf-8")
    base = ["docker", "compose", "-f", str(compose_file)]
    result = False
    try:
        if not args.no_build:
            run_command(base, ["build", "runner"], environment)
        if path != "direct":
            dependencies = ["db", "broker"]
            if is_s3(path):
                dependencies.append("minio")
            run_command(base, ["up", "-d", "--wait", *dependencies], environment)
            # Initialize the private object bucket before the web/worker processes start.
            if is_s3(path):
                run_command(base, ["run", "--rm", "--no-deps", "runner",
                                   "python", "/tmp/live-drill.py", "bucket"], environment)
            run_command(base, ["up", "-d", "web"], environment)
        result = run_command(base, ["run", "--rm", "--no-deps", "runner"], environment, check=False) == 0
    finally:
        cleaned = cleanup(base, environment, run_dir)
        report_file = run_dir / "result.json"
        report = json.loads(report_file.read_text(encoding="utf-8")) if report_file.exists() else {
            "path": path, "transport": transport, "bytes": size, "status": "failed"}
        report["cleanup_complete"] = cleaned
        report_file.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return result, cleaned, run_dir


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", nargs="?", choices=(*PATHS, "all", "matrix"))
    parser.add_argument("--size-bytes", type=int, help="Override per-case size; bot cases default to 4 MiB, session cases to 2,000 MiB.")
    parser.add_argument("--transport", choices=("auto", *TRANSPORTS), default="auto",
                        help="Choose the tested Telegram transport for a single path.")
    parser.add_argument("--hours", type=float, default=24, help="Per-transfer wait budget; default 24 hours.")
    parser.add_argument("--env", type=Path, default=ROOT / ".env")
    parser.add_argument("--session", type=Path, help="Authorized session file, used only while its normal service is stopped.")
    parser.add_argument("--minio-image", default="minio/minio:latest")
    parser.add_argument("--no-build", action="store_true", help="Reuse the last locally built QA image.")
    parser.add_argument("--dry-run", action="store_true", help="Print selected paths and size without touching Telegram or Docker.")
    parser.add_argument("--cleanup", type=Path, help="Retry cleanup of a prior run directory.")
    args = parser.parse_args()
    if (args.size_bytes is not None and not 0 < args.size_bytes <= MAX_BYTES) or not (0 < args.hours <= 72):
        parser.error("Size must be 1–2,097,152,000 bytes and hours must be positive and at most 72.")
    if not args.cleanup and not args.path:
        parser.error("Choose a path or --cleanup.")
    if args.path == "matrix":
        cases = [(path, transport) for path in STAGED_PATHS for transport in TRANSPORTS]
        cases += [("immediate-relay", transport) for transport in TRANSPORTS]
    elif args.path == "all":
        cases = [(path, args.transport) for path in PATHS]
    else:
        cases = [(args.path, args.transport)]
    planned = []
    for path, transport in cases:
        if path == "direct":
            transport = "session"
        if path == "immediate-relay" and transport == "auto":
            transport = "single-bot"
        size = args.size_bytes or (BOT_BYTES if transport in ("single-bot", "pool") or path == "immediate-relay" else MAX_BYTES)
        if path == "immediate-relay" and size > DIRECT_LIMIT:
            parser.error("Immediate relay supports at most 5 MiB; request a smaller fixture.")
        if transport in ("single-bot", "pool") and size > BOT_LIMIT:
            parser.error("Hosted bot cases support at most 20 MiB in this configuration.")
        if transport == "session" and path in STAGED_PATHS and size <= 1:
            parser.error("A forced session staging case needs at least 2 bytes.")
        if path == "direct" and args.transport in ("single-bot", "pool"):
            parser.error("The direct transport drill uses a Telegram user session.")
        planned.append((path, transport, size))
    if args.dry_run:
        if args.cleanup:
            parser.error("--dry-run cannot be combined with --cleanup.")
        for path, transport, size in planned:
            print(f"{path:26} {transport:12} {size:14,} bytes")
        print(f"{len(planned)} cases; timeout {args.hours:g} hours per operation.")
        return 0
    try:
        environment = os.environ.copy()
        environment.update(credentials(args.env))
        if args.cleanup:
            run_dir = args.cleanup.resolve()
            if not run_dir.name.startswith("telestore-live-qa-") or not (run_dir / "compose.json").is_file():
                raise ValueError("Cleanup must name a run directory created by this script.")
            return 0 if cleanup(["docker", "compose", "-f", str(run_dir / "compose.json")],
                                environment, run_dir) else 1
        select_session(args.session)
        subprocess.run(["docker", "compose", "version"], check=True, capture_output=True)
        if shutil.disk_usage(tempfile.gettempdir()).free < 4 * max(size for _, _, size in planned) + 2 * 1024**3:
            raise ValueError("Insufficient temporary disk space for the chosen fixture and staging copies.")
        failed = False
        pool_values = {value.strip() for value in (environment.get("LIVE_QA_TELEGRAM_BOT_TOKENS", "") + "," + environment["LIVE_QA_TELEGRAM_BOT_TOKEN"]).split(",") if value.strip()}
        summary_dir = Path(tempfile.mkdtemp(prefix="telestore-matrix-summary-"))
        summary_file = summary_dir / "results.json"
        results = []
        print(f"Matrix summary: {summary_file}", flush=True)
        for path, transport, size in planned:
            entry = {"path": path, "transport": transport, "bytes": size}
            if transport == "pool" and len(pool_values) < 2:
                print(f"SKIPPED: {path} / pool requires at least two distinct actual bot tokens in TELEGRAM_BOT_TOKENS.", flush=True)
                entry["status"] = "skipped_missing_bot_tokens"
                failed = True
            else:
                print(f"Starting {path} / {transport} with {size:,} bytes.", flush=True)
                result, cleaned, run_dir = run_path(path, args, environment, transport, size)
                entry.update({"status": "passed" if result and cleaned else "failed",
                              "cleanup_complete": cleaned, "run_directory": str(run_dir)})
                print(f"{entry['status'].upper()}: {path} / {transport}", flush=True)
                failed = failed or not result or not cleaned
                args.no_build = True
                if not cleaned:
                    results.append(entry)
                    summary_file.write_text(json.dumps(results, indent=2), encoding="utf-8")
                    print("Stopping the matrix because cleanup requires attention.", flush=True)
                    return 1
            results.append(entry)
            summary_file.write_text(json.dumps(results, indent=2), encoding="utf-8")
        return 1 if failed else 0
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"Runner stopped: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Interrupted. Inspect the latest run summary and retry cleanup if needed.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
