import { Link } from 'react-router-dom';
import { ArrowRight, ArrowUpRight, Terminal, GitPullRequest, Code2 } from 'lucide-react';
import Brand from '../components/Brand';
import { REPOSITORY_URL, PROJECT_ISSUES_URL } from '../lib/project';
import './developers.css';

export default function DevelopersPage() {
  return <div className="ts-landing ts-developers">
    <header className="ts-marketing-nav">
      <Brand />
      <nav aria-label="Product navigation">
        <Link to="/landing/">Product</Link>
        <Link to="/developers/" aria-current="page">Developers</Link>
        <Link to="/docs/client-library/">Docs</Link>
      </nav>
      <a className="ts-button" href={REPOSITORY_URL} target="_blank" rel="noopener noreferrer">GitHub<ArrowUpRight size={16} /></a>
    </header>
    <main id="main-content" className="dev-main">
      <section className="dev-intro">
        <div>
          <h1>Make it<br /><span>your own.</span></h1>
          <p>Run TeleStore on your infrastructure.<br />Build it into your apps. Help shape what comes next.</p>
          <div className="dev-actions">
            <Link className="ts-button" to="/docs/?topic=self-host">Self-host TeleStore<ArrowRight size={17} /></Link>
            <a className="dev-text-link" href={REPOSITORY_URL} target="_blank" rel="noopener noreferrer">Explore the source<ArrowUpRight size={16} /></a>
          </div>
        </div>
        <figure className="dev-stack" aria-label="Self-hosted TeleStore services">
          <figcaption><span><Terminal size={15} />telestore / deployment</span><span aria-hidden="true">— □ ×</span></figcaption>
          <div className="dev-stack-body">
            <div><span>Interface & API</span><strong>React + Django</strong></div>
            <div><span>Your metadata</span><strong>PostgreSQL</strong></div>
            <div><span>Background work</span><strong>Celery + Redis</strong></div>
            <div><span>File contents</span><strong>Telegram channels</strong></div>
          </div>
          <p>Your deployment. Your configuration.</p>
        </figure>
      </section>
      <section className="dev-paths" aria-label="Developer resources">
        <article>
          <Terminal size={23} aria-hidden="true" />
          <div><h2>Host your own.</h2><p>Set up the backend, connect Telegram, and run the web app and workers.</p></div>
          <Link to="/docs/?topic=self-host">Deployment guide<ArrowRight size={17} /></Link>
        </article>
        <article>
          <Code2 size={23} aria-hidden="true" />
          <div><h2>Build on TeleStore.</h2><p>Use the Python SDK with your deployment. Upload, find, share and retrieve files.</p></div>
          <Link to="/docs/client-library/">SDK quickstart<ArrowRight size={17} /></Link>
        </article>
        <article>
          <GitPullRequest size={23} aria-hidden="true" />
          <div><h2>Make it better.</h2><p>Report a bug, improve the docs, or contribute a change.</p></div>
          <Link to="/docs/?topic=contributing">Contributing guide<ArrowRight size={17} /></Link>
        </article>
      </section>
      <section className="dev-community">
        <h2>A place to build together.</h2>
        <div><a href={PROJECT_ISSUES_URL} target="_blank" rel="noopener noreferrer">Browse issues<ArrowUpRight size={17} /></a>
          <a href={`${REPOSITORY_URL}/pulls`} target="_blank" rel="noopener noreferrer">Pull requests<ArrowUpRight size={17} /></a>
          <Link to="/docs/?topic=contributing">Start contributing<ArrowRight size={17} /></Link></div>
      </section>
    </main>
    <footer className="ts-marketing-footer"><Brand /><span>Your files, everywhere.</span><Link to="/docs/?topic=self-host">Self-hosting</Link><Link to="/docs/client-library/">SDK docs</Link></footer>
  </div>;
}
