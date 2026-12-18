import { useState } from 'react';
import type { ReactNode } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { ArrowLeft, ArrowRight, Check, Copy } from 'lucide-react';
import { useAuth } from '../lib/auth';
import Brand from '../components/Brand';
import { PROJECT_ISSUES_URL, REPOSITORY_URL } from '../lib/project';
import './docs.css';

const SDK_INSTALL_COMMAND = 'python -m pip install "https://github.com/mxyptlik/telestore-python/releases/download/v0.2.2/telestore-0.2.2-py3-none-any.whl#sha256=63240cf10508c20800e2034935a9d896d626f56a8ab65b596cabf1db24eedf4d"';

const topics = [
  { id: 'quickstart', label: 'Quickstart', description: 'Upload your first file.' },
  { id: 'installation', label: 'Installation', description: 'Set up the Python SDK.' },
  { id: 'authentication', label: 'Authentication', description: 'Connect your application.' },
  { id: 'upload', label: 'Upload files', description: 'Paths, bytes and background uploads.' },
  { id: 'download', label: 'Download files', description: 'Read a file or save it to disk.' },
  {
    id: 'sharing',
    label: 'Sharing and trash',
    description: 'Share a link. Revoke it whenever you need.',
  },
  {
    id: 'errors',
    label: 'Handle errors',
    description: 'Recover without sending the same file again.',
  },
  { id: 'self-host', label: 'Self-host TeleStore', description: 'Run the backend and web app on your infrastructure.' },
  { id: 'contributing', label: 'Contributing', description: 'Work on TeleStore, report issues and propose changes.' },
];

const topicUrl = (id: string) => `${['self-host', 'contributing'].includes(id) ? '/docs/' : '/docs/client-library/'}?topic=${id}`;

const clientCode = `import os
from telestore import TeleStoreClient

client = TeleStoreClient(
    api_key=os.environ["TELESTORE_API_KEY"],
    base_url=os.environ["TELESTORE_BASE_URL"],
)`;

function Code({ children, language = 'python' }: { children: string; language?: string }) {
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState(false);
  async function copy() {
    try {
      await navigator.clipboard.writeText(children);
      setCopied(true);
      setError(false);
    } catch {
      setError(true);
    }
  }
  return (
    <div className="docs-snippet">
      <div className="docs-snippet-bar">
        <span>{language}</span>
        <button type="button" onClick={copy} aria-label={`Copy ${language} example`}>
          {copied ? <Check size={14} /> : <Copy size={14} />}
          {copied ? 'Copied' : 'Copy'}
        </button>
      </div>
      <pre tabIndex={0}>
        <code>{children}</code>
      </pre>
      {error && (
        <p role="status" className="docs-copy-error">
          Select the code to copy it.
        </p>
      )}
    </div>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="docs-section">
      <h2>{title}</h2>
      {children}
    </section>
  );
}

function Topic({ topic }: { topic: string }) {
  switch (topic) {
    case 'self-host':
      return <>
        <Section title="What you run">
          <p>Your deployment runs the web app, Django API, metadata database, Redis and Celery workers. File contents live in your configured Telegram channels.</p>
          <p>Start with one Linux host, Python 3.11, Node.js 22, PostgreSQL and Redis. You also need a Telegram application API ID/hash, a dedicated Telegram account and bot token.</p>
        </Section>
        <Section title="Get the code">
          <Code language="bash">{`git clone ${REPOSITORY_URL}.git
cd TeleStore
python3.11 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env`}</Code>
          <p>Edit .env with your own credentials. For Windows development, create the virtualenv with Python and activate .venv/Scripts/Activate.ps1.</p>
        </Section>
        <Section title="Configure your deployment">
          <p>Set SECRET_KEY, DATABASE_URL, ALLOWED_HOSTS, Telegram credentials, Redis URLs and private durable paths for sessions, staging, scratch and resumable receipts. The checked-in .env.example lists the settings.</p>
          <Code language="env">{`DEBUG=False
ALLOWED_HOSTS=files.example.com
CSRF_TRUSTED_ORIGINS=https://files.example.com
SECURE_SSL_REDIRECT=True
DATABASE_URL=postgresql://USER:PASSWORD@HOST:5432/telestore
CELERY_BROKER_URL=redis://127.0.0.1:6379/0
CELERY_RESULT_BACKEND=redis://127.0.0.1:6379/1
CACHE_URL=redis://127.0.0.1:6379/2
FEATURE_SIGNUP=False
FEATURE_GOOGLE_LOGIN=False
TELEGRAM_SESSION_DIR=/srv/telestore/data/sessions
UPLOAD_DIRECT_ENABLED=False
UPLOAD_STAGING_DIR=/srv/telestore/data/staging
UPLOAD_SCRATCH_DIR=/srv/telestore/data/scratch
UPLOAD_RESUMABLE_DIR=/srv/telestore/data/receipts`}</Code>
          <p>Use DEBUG=True only for local HTTP development. Web and workers must see the same filesystem staging bytes; use the documented S3 staging mode when hosts cannot share that mount.</p>
        </Section>
        <Section title="Build and initialize">
          <Code language="bash">{`cd frontend
npm ci
npm run build
cd ..
python manage.py check_account_emails
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py check --deploy --fail-level WARNING
python manage.py check_empty_launch
python manage.py sync_bot_from_env`}</Code>
          <p>Run the empty-launch check before creating any users. Create a superuser when an operator needs access to /owner/.</p>
        </Section>
        <Section title="Authorize the Telegram session">
          <p>Before starting workers, run python manage.py shell interactively on the session host. Complete the phone/code and any Telegram two-step verification locally:</p>
          <Code>{`import asyncio
from core.telegram_utils import get_user_client, disconnect_client

async def authorize():
    client = await get_user_client(interactive=True)
    await disconnect_client(client)

asyncio.run(authorize())`}</Code>
          <p>Keep the session directory private and persistent. It belongs to the dedicated account used by this deployment.</p>
        </Section>
        <Section title="Run the services">
          <p>Run each process under your service manager, from the repository with the virtualenv and environment loaded. These commands use the default queue names:</p>
          <Code language="bash">{`gunicorn TeleStore.wsgi:application --config deploy/gunicorn.conf.py --bind 127.0.0.1:8000 --workers 2
celery -A TeleStore worker -Q celery -l info -c 2
celery -A TeleStore worker -Q telegram-session -P threads -c 2 -l info
celery -A TeleStore beat -l info`}</Code>
          <p>Run one Beat scheduler and one worker process per Telegram session. Keep the session worker concurrency at or below TELEGRAM_SESSION_TRANSFER_CONCURRENCY, which defaults to 2.</p>
          <p>Serve /static/ from STATIC_ROOT behind your HTTPS reverse proxy; proxy application routes to port 8000 and forward the original HTTPS scheme. The Dockerfile builds the application image; database, Redis, workers, Beat and private mounts are separate deployment services.</p>
        </Section>
        <Section title="Verify, operate and update">
          <p>In staging, register a test account, upload a synthetic file, download and compare it, then test sharing, revocation and Trash/restore. Check both queue heartbeats in the owner console.</p>
          <p>Before updates, back up the database and configuration. Build assets and run migrations before switching traffic, then restart web, workers and Beat together. Rehearse provider-verified restore and rollback with your own infrastructure.</p>
          <p>Source runbooks: docs/guides/SELF_HOSTING.md, docs/guides/UPLOAD_CONFIGURATION_GUIDE.md, docs/guides/BACKUP_RECOVERY.md and operations/README.md.</p>
          <a href={REPOSITORY_URL} target="_blank" rel="noopener noreferrer">Open the repository</a>
        </Section>
      </>;
    case 'contributing':
      return <>
        <Section title="Choose a starting point">
          <p>Fix a bug, improve the docs, add regression coverage or propose an improvement. Describe larger changes in an issue before implementation.</p>
          <a href={PROJECT_ISSUES_URL} target="_blank" rel="noopener noreferrer">Browse GitHub issues</a>
        </Section>
        <Section title="Set up a development checkout">
          <p>Fork the repository, clone your fork and create a branch. Install Python requirements and run npm ci in frontend/. Use the <Link to="/docs/?topic=self-host">self-hosting guide</Link> for real provider integration; the isolated preview can be used for UI work without Telegram credentials.</p>
          <Code language="bash">{`git switch -c describe-your-change
python -m pip install -r requirements.txt
cd frontend
npm ci
npm run build
cd ..
python tools/run_build_preview.py`}</Code>
          <p>The preview uses disposable local data on port 8010 and blocks provider traffic. It does not run a provider worker.</p>
        </Section>
        <Section title="Run relevant checks">
          <Code language="bash">{`python -m pip install -e ./sdk/python pytest responses
python -m pytest -q
cd frontend
npm test
npm run type-check
npm run lint
npm run build`}</Code>
          <p>The backend suite selects isolated test settings and blocks external provider connections. If you change models, include migrations. Keep API ownership, private-file defaults, upload outcome handling and SDK compatibility covered.</p>
        </Section>
        <Section title="Open a pull request">
          <p>Explain the problem and resulting behavior, link the issue, and include relevant checks. Add before/after screenshots for UI work and migration/rollout notes for schema changes. Update the affected docs with the code.</p>
          <p>Keep local secrets, session files, provider IDs and user content out of commits and issue reports. Use generated fixtures for reproductions.</p>
          <a href={`${REPOSITORY_URL}/pulls`} target="_blank" rel="noopener noreferrer">View pull requests</a>
        </Section>
      </>;
    case 'installation':
      return (
        <>
          <Section title="From the public SDK release">
            <p>With Python 3.10 or newer, install the verified wheel for SDK 0.2.2.</p>
            <Code language="shell">{SDK_INSTALL_COMMAND}</Code>
          </Section>
          <Section title="From a server checkout">
            <Code language="shell">{'python -m pip install ./sdk/python'}</Code>
            <Code language="shell">
              {'python -c "import telestore; print(telestore.__version__)"'}
            </Code>
          </Section>
          <Section title="Next">
            <p>Create an API key, then point the client at your TeleStore deployment.</p>
            <Link to="/docs/client-library/?topic=authentication">
              Set up authentication <ArrowRight size={15} />
            </Link>
          </Section>
        </>
      );
    case 'authentication':
      return (
        <>
          <Section title="Create a key">
            <p>
              Open <Link to="/api-keys">API keys</Link>, name your application and create a key.
              Copy it before dismissing the result.
            </p>
          </Section>
          <Section title="Configure your server">
            <p>
              Set TELESTORE_API_KEY and TELESTORE_BASE_URL in your application environment. The base
              URL is the origin of your TeleStore deployment.
            </p>
            <Code>{clientCode}</Code>
            <p>Use the SDK on your server. Browser users sign in with their account session.</p>
          </Section>
          <Section title="Rotate a key">
            <p>
              Create a replacement, update your application, then revoke the old key. Revocation
              stops requests using that key.
            </p>
          </Section>
        </>
      );
    case 'upload':
      return (
        <>
          <Section title="Upload a file">
            <Code>{`result = client.upload("report.pdf")
print(result.file_id)
print(result.original_filename)
print(result.size_bytes)`}</Code>
            <p>
              Files are private by default. Save file_id in your application to retrieve the file
              later.
            </p>
          </Section>
          <Section title="Upload bytes or structured content">
            <Code>{`result = client.upload(b"Hello", filename="note.txt")
result = client.upload_text("Hello", filename="note.txt")
result = client.upload_json({"project": "Launch"})

with open("archive.zip", "rb") as source:
    result = client.upload(source)`}</Code>
          </Section>
          <Section title="Upload in the background">
            <Code>{`pending = client.upload_async("recording.mp4")
task_id = pending.get("task_id")  # save this before polling
if task_id:
    status = client.get_upload_status(task_id)
    result = client.wait_for_upload(task_id)
else:
    file_id = pending["file_id"]  # already stored`}</Code>
            <p>
              Keep the task ID if waiting times out. Resume waiting for that task instead of
              uploading the bytes again.
            </p>
          </Section>
          <Section title="Resume a large or interrupted upload">
            <p>Use the resumable methods in SDK 0.2.2 for slow connections or hosts with request time limits.</p>
            <Code>{`from uuid import uuid4

request_key = str(uuid4())  # save this key before submitting
pending = client.upload_resumable_async("recording.mp4", idempotency_key=request_key)
result = client.wait_for_upload(pending["task_id"])`}</Code>
            <p>Retry the same source and filename with the same API key and request UUID to resume the verified receipt. Use <code>upload_resumable()</code> to wait automatically.</p>
          </Section>
        </>
      );
    case 'download':
      return (
        <>
          <Section title="Read or save">
            <Code>{`file_id = os.environ["TELESTORE_FILE_ID"]

content = client.download(file_id)  # bytes
path = client.download(file_id, destination="downloads/report.pdf")
text = client.download_text(file_id)
data = client.download_json(file_id)`}</Code>
            <p>Use the method that matches your file type. Downloads use the client's API key.</p>
          </Section>
          <Section title="Find your files">
            <Code>{`for file in client.list_files():
    print(file["file_id"], file["original_filename"])

file_ids = client.list_file_ids()`}</Code>
          </Section>
          <Section title="Build a URL">
            <Code>{`url = client.get_url(file_id, mode="download")`}</Code>
            <p>
              get_url builds a URL without a request. It does not enable public access. Use sharing
              to create a link anyone can open.
            </p>
          </Section>
        </>
      );
    case 'sharing':
      return (
        <>
          <Section title="Share a link">
            <Code>{`file_id = os.environ["TELESTORE_FILE_ID"]
shared = client.share(file_id, expires_in_seconds=3600)
print(shared["share_view_url"])
print(shared["share_download_url"])`}</Code>
            <p>
              The link expires after one hour. Omit expires_in_seconds for a link that stays
              available until you revoke it.
            </p>
          </Section>
          <Section title="Make it private again">
            <Code>{'client.make_private(file_id)'}</Code>
            <p>Revoking sharing stops public access to that file.</p>
          </Section>
          <Section title="Move to trash">
            <Code>{`client.delete(file_id)

# Restore within the deployment's recovery policy.
client.restore(file_id)`}</Code>
            <p>
              delete moves the file to trash. A restored file is private. Retention and permanent
              deletion follow your deployment policy.
            </p>
          </Section>
        </>
      );
    case 'errors':
      return (
        <>
          <Section title="Catch specific errors">
            <Code>{`from telestore import (
    AuthenticationError, FileSizeError,
    ServerError, UploadError,
)

try:
    result = client.upload("report.pdf")
except AuthenticationError:
    print("Check the API key")
except FileSizeError:
    print("Choose a smaller file")
except ServerError:
    print("TeleStore is temporarily unavailable")
except UploadError as error:
    print(error)`}</Code>
          </Section>
          <Section title="Resume a known upload">
            <Code>{`# A previous upload_async call already returned task_id.
status = client.get_upload_status(task_id)
result = client.wait_for_upload(task_id)`}</Code>
            <p>
              A timeout does not mean the upload failed. Check the existing task before starting
              another upload.
            </p>
          </Section>
          <Section title="Exception reference">
            <dl className="docs-definitions">
              <dt>AuthenticationError</dt>
              <dd>Missing or invalid credentials.</dd>
              <dt>FeatureDisabledError</dt>
              <dd>The deployment has disabled this capability.</dd>
              <dt>UploadError / DownloadError</dt>
              <dd>The operation could not complete.</dd>
              <dt>FileNotFoundError</dt>
              <dd>The requested file is unavailable.</dd>
              <dt>ServerError</dt>
              <dd>The service returned an error.</dd>
              <dt>TeleStoreError</dt>
              <dd>Base class for SDK errors.</dd>
            </dl>
          </Section>
        </>
      );
    default:
      return (
        <>
          <Section title="1. Install">
            <Code language="shell">{SDK_INSTALL_COMMAND}</Code>
            <p>
              For other setup options, see{' '}
              <Link to="/docs/client-library/?topic=installation">installation</Link>.
            </p>
          </Section>
          <Section title="2. Connect">
            <p>
              Create an <Link to="/api-keys">API key</Link> and set your key and deployment URL in
              the environment.
            </p>
            <Code>{clientCode}</Code>
          </Section>
          <Section title="3. Upload and retrieve">
            <Code>{`result = client.upload_json({"message": "Hello, TeleStore"})
file_id = result.file_id

saved = client.download_json(file_id)
print(saved["message"])
client.close()`}</Code>
            <p>
              Your file is private. Your application can retrieve it with the same account's key.
            </p>
          </Section>
        </>
      );
  }
}

export default function DocsPage() {
  const { user } = useAuth();
  const [params] = useSearchParams();
  const requested = params.get('topic');
  const index = Math.max(
    0,
    topics.findIndex((item) => item.id === requested)
  );
  const current = topics[index];
  const previous = topics[index - 1];
  const next = topics[index + 1];
  return (
    <div className="docs-site">
      <a className="docs-skip" href="#docs-content">
        Skip to documentation
      </a>
      <header className="docs-topbar">
        <div className="docs-brand">
          <Brand />
          <span> / Developers</span>
        </div>
        <nav aria-label="Website">
          <Link to="/">Product</Link>
          <Link to="/developers/">Developers</Link>
          <a href={REPOSITORY_URL} target="_blank" rel="noopener noreferrer">GitHub</a>
          <Link to={user ? '/files/uploaded/' : '/auth/login/'}>
            {user ? 'My files' : 'Log in'} <ArrowRight size={15} />
          </Link>
        </nav>
      </header>
      <div className="docs-layout">
        <aside className="docs-navigation">
          <p>Documentation</p>
          <nav aria-label="Documentation">
            {topics.map((item, itemIndex) => (
              <Link
                key={item.id}
                to={topicUrl(item.id)}
                aria-current={current.id === item.id ? 'page' : undefined}
              >
                <span>{String(itemIndex + 1).padStart(2, '0')}</span>
                {item.label}
              </Link>
            ))}
          </nav>
          <Link className="docs-key-link" to="/api-keys">
            Manage API keys <ArrowRight size={14} />
          </Link>
        </aside>
        <main id="docs-content" className="docs-reading" key={current.id}>
          <div className="docs-page-kicker">Documentation / {current.id === 'self-host' ? 'Server' : current.id === 'contributing' ? 'Project' : 'Python'}</div>
          <h1>{current.label}</h1>
          <p className="docs-lead">{current.description}</p>
          <Topic topic={current.id} />
          <nav className="docs-pagination" aria-label="Documentation pages">
            {previous ? (
              <Link to={topicUrl(previous.id)}>
                <small>
                  <ArrowLeft size={13} /> Previous
                </small>
                {previous.label}
              </Link>
            ) : (
              <span />
            )}
            {next && (
              <Link to={topicUrl(next.id)}>
                <small>
                  Next <ArrowRight size={13} />
                </small>
                {next.label}
              </Link>
            )}
          </nav>
        </main>
        <aside className="docs-on-page">
          <span>Build with TeleStore</span>
          <p>
            Store files in your app.
            <br />
            Keep control of sharing.
          </p>
          <Link to="/docs/client-library/?topic=quickstart">
            Start with Python <ArrowRight size={14} />
          </Link>
        </aside>
      </div>
    </div>
  );
}
