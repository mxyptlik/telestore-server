import { useId, useState } from 'react';
import { Link } from 'react-router-dom';
import { ArrowRight, ArrowDown, Code2, Folder, FileText, Plus } from 'lucide-react';
import Brand from '../components/Brand';
import { useAuth } from '../lib/auth';
import { REPOSITORY_URL } from '../lib/project';
import './landing-faq.css';
const art = `${import.meta.env.BASE_URL}art/`;

const questions = [
  {
    question: 'What is TeleStore?',
    answer: <>A home for your files. Upload, organise, find and share them in your browser, or connect your own app with the Python SDK.</>,
  },
  {
    question: 'Are my files private?',
    answer: <>Files are private by default. You choose which files to share, and you can revoke a shared link whenever you like.</>,
  },
  {
    question: 'How do I share a file?',
    answer: <>Select a file and create a share link. Add an expiry if you want it to stop working automatically, then send the link to your recipient.</>,
  },
  {
    question: 'Can I recover a deleted file?',
    answer: <>Deleted files go to Trash, where you can restore them while they are retained. Retention depends on your TeleStore deployment.</>,
  },
  {
    question: 'Can I use TeleStore in my own app?',
    answer: <>Yes. Create an API key and use the Python SDK to upload, download and manage files from your code. Start with the <Link to="/docs/client-library/">Python quickstart <ArrowRight size={14} aria-hidden="true" /></Link>.</>,
  },
  {
    question: 'Can I host TeleStore myself?',
    answer: <>Yes. Run the backend and web app on your own infrastructure. The <Link to="/developers/">developer hub <ArrowRight size={14} aria-hidden="true" /></Link> has the source, setup guide and ways to contribute.</>,
  },
];

function LandingFaq() {
  const [expanded, setExpanded] = useState<number | null>(0);
  const id = useId();
  return (
    <section className="ts-faq-section" id="faq" aria-labelledby={`${id}-heading`}>
      <div className="ts-faq-intro">
        <span className="ts-faq-label">A FEW THINGS TO KNOW</span>
        <h2 id={`${id}-heading`}>We give<br />a FAQ.</h2>
        <Link to="/docs/client-library/">More in the docs <ArrowRight size={16} aria-hidden="true" /></Link>
      </div>
      <div className="ts-faq-list">
        {questions.map((item, index) => {
          const open = expanded === index;
          const triggerId = `${id}-question-${index}`;
          const panelId = `${id}-answer-${index}`;
          return (
            <article className={`ts-faq-item${open ? ' is-open' : ''}`} key={item.question}>
              <h3>
                <button id={triggerId} type="button" aria-expanded={open} aria-controls={panelId} onClick={() => setExpanded(open ? null : index)}>
                  <span className="ts-faq-number" aria-hidden="true">0{index + 1}</span>
                  <span>{item.question}</span>
                  <Plus size={20} strokeWidth={1.5} aria-hidden="true" />
                </button>
              </h3>
              <div className="ts-faq-answer" id={panelId} role="region" aria-labelledby={triggerId} hidden={!open}>
                <p>{item.answer}</p>
              </div>
            </article>
          );
        })}
      </div>
    </section>
  );
}

export default function LandingPage() {
  const { user } = useAuth();
  return <LandingContent signedIn={Boolean(user)} />;
}

export function LandingContent({ signedIn: user = false }) {
  const showcase = import.meta.env.MODE === 'pages';
  const destination = showcase ? '/docs/?topic=self-host' : user ? '/files/uploaded/' : '/auth/signup/';
  return (
    <div className="ts-landing">
      <header className="ts-marketing-nav">
        <Brand />
        <nav aria-label="Product navigation">
          {showcase ? <a href="#your-files">Features</a> : <Link to="/files/uploaded/">Your files</Link>}
          <Link to="/developers/">Developers</Link>
          <Link to="/docs/client-library/">Docs</Link>
        </nav>
        <div>
          {showcase ? <a href={REPOSITORY_URL}>GitHub</a> : !user && <Link to="/auth/login/">Log in</Link>}
          <Link className="ts-button" to={destination}>
            {showcase ? 'Self-host' : user ? 'Open TeleStore' : 'Get started'}
            <ArrowRight size={17} />
          </Link>
        </div>
      </header>
      <main id="main-content">
        <section className="ts-hero">
          <div className="ts-sky" aria-hidden="true" />
          <h1>
            A home for
            <br />
            everything
            <br />
            you keep.
          </h1>
          <p>
            Your files, organised and easy to share.
            <br />
            In your browser. In your apps.
          </p>
          <div className="ts-hero-actions">
            <Link className="ts-button" to={destination}>
              {showcase ? 'Self-host TeleStore' : user ? 'Open your storage' : 'Start storing'}
              <ArrowRight size={17} />
            </Link>
            <Link className="ts-button secondary" to="/developers/">
              Build with TeleStore
              <Code2 size={17} />
            </Link>
          </div>
          <div className="ts-desktop-art" aria-hidden="true">
            <div className="ts-retro-window ts-photo-window">
              <div className="ts-retro-title">
                my_files / Photography<span>— □ ×</span>
              </div>
              <img
                src={`${art}landscape.svg`}
                alt=""
                width="960"
                height="640"
                fetchPriority="high"
              />
              <div className="ts-retro-caption">
                Alpine escape.jpg<span>4.8 MB</span>
              </div>
            </div>
            <div className="ts-retro-window ts-upload-window">
              <div className="ts-retro-title">
                TeleStore / Upload<span>— □ ×</span>
              </div>
              <Folder className="ts-art-folder" />
              <strong>Room for your next idea.</strong>
              <div className="ts-mini-progress">
                <span />
              </div>
              <small>Files, photos, and a little bit of everything.</small>
            </div>
            <div className="ts-folder-stamp">
              <Folder size={34} />
              <small>all your things.</small>
            </div>
          </div>
          <div className="ts-hero-foot">
            <span>STORE. FIND. SHARE.</span>
            <a href="#your-files">
              Take a look inside
              <ArrowDown size={12} />
            </a>
            <span>TELESTORE / WEB + SDK</span>
          </div>
        </section>
        <section className="ts-product-section" id="your-files">
          <div>
            <h2>
              Less searching.
              <br />
              More finding.
            </h2>
            <p>
              Folders, quick previews, and simple sharing.
              <br />
              Everything where you expect it.
            </p>
            <Link to={destination}>
              {showcase ? 'Run your own server' : 'Explore your files'}
              <ArrowRight size={17} />
            </Link>
          </div>
          <div className="ts-mini-app" aria-hidden="true">
            <div className="ts-mini-app-header">
              <Folder size={18} />
              All files<span>+ Upload</span>
            </div>
            <div className="ts-mini-folders">
              {['Work', 'Personal', 'Photos'].map((label) => (
                <div key={label}>
                  <Folder size={22} />
                  {label}
                </div>
              ))}
            </div>
            <img src={`${art}landscape.svg`} alt="" width="960" height="640" loading="lazy" />
          </div>
        </section>
        <section className="ts-sdk-section">
          <div>
            <h2>
              Your storage.
              <br />
              Your code.
            </h2>
            <p>The same files, connected to your product.</p>
            <Link className="ts-button" to="/docs/client-library/">
              Read the Python quickstart
              <ArrowRight size={17} />
            </Link>
          </div>
          <div className="ts-code-sample">
            <div>
              <span>hello_telestore.py</span>
              <span>Python SDK</span>
            </div>
            <pre>
              <code>{`import os
from telestore import TeleStoreClient

with TeleStoreClient(
    api_key=os.environ["TELESTORE_API_KEY"],
    base_url=os.environ["TELESTORE_BASE_URL"],
) as client:
    file = client.upload("hello.pdf")
    client.download(file.file_id, "saved-hello.pdf")`}</code>
            </pre>
          </div>
        </section>
        <LandingFaq />
        <section className="ts-close-section">
          <FileText size={25} />
          <h2>
            A little more room
            <br />
            for your next idea.
          </h2>
          <Link className="ts-button" to={destination}>
            {showcase ? 'Self-host TeleStore' : user ? 'Go to your files' : 'Create your account'}
            <ArrowRight size={17} />
          </Link>
        </section>
      </main>
      <footer className="ts-marketing-footer">
        <Brand />
        <span>Your files, everywhere.</span>
        <a href="#faq">FAQ</a>
        <Link to="/docs/client-library/">Documentation</Link>
        {showcase ? <a href={REPOSITORY_URL}>GitHub</a> : <Link to="/auth/login/">Account</Link>}
      </footer>
    </div>
  );
}
