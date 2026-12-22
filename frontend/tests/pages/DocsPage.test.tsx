// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import DocsPage from '@/pages/DocsPage';

vi.mock('@/lib/auth', () => ({ useAuth: () => ({ user: null }) }));

describe('public SDK documentation', () => {
  afterEach(cleanup);
  it('reads documentation without a session and navigates between task URLs', () => {
    render(
      <MemoryRouter initialEntries={['/docs?topic=quickstart']}>
        <DocsPage />
      </MemoryRouter>
    );
    expect(screen.getByRole('heading', { level: 1, name: 'Quickstart' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Log in/ })).toHaveAttribute('href', '/auth/login/');
    expect(screen.getByText(/Your file is private/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('link', { name: /Sharing and trash/, current: false }));
    expect(
      screen.getByRole('heading', { level: 1, name: 'Sharing and trash' })
    ).toBeInTheDocument();
    expect(screen.getByText(/delete moves the file to trash/)).toBeInTheDocument();
    expect(screen.queryByText(/permanently remove/i)).not.toBeInTheDocument();
  });
  it('does not expose a role or endpoint catalogue through the old topic', () => {
    render(<MemoryRouter initialEntries={['/docs/client-library/?topic=permissions']}><DocsPage /></MemoryRouter>);
    expect(screen.getByRole('heading', { level: 1, name: 'Quickstart' })).toBeVisible();
    expect(screen.queryByText('Roles and permissions')).toBeNull();
    expect(screen.queryByText(/Internal backup service|platform.analytics|auth\/me|client.can/)).toBeNull();
  });
  it('loads a deep-linked download topic and keeps private URL semantics clear', () => {
    render(
      <MemoryRouter initialEntries={['/docs?topic=download']}>
        <DocsPage />
      </MemoryRouter>
    );
    expect(screen.getByRole('heading', { level: 1, name: 'Download files' })).toBeInTheDocument();
    expect(screen.getByText(/It does not enable public access/)).toBeInTheDocument();
    expect(screen.getByText(/content = client.download/)).toBeInTheDocument();
  });
  it('provides deployment instructions beyond SDK installation', () => {
    render(<MemoryRouter initialEntries={['/docs/?topic=self-host']}><DocsPage /></MemoryRouter>);
    expect(screen.getByRole('heading', { level: 1, name: 'Self-host TeleStore' })).toBeVisible();
    expect(screen.getByRole('heading', { name: 'Authorize the Telegram session' })).toBeVisible();
    expect(screen.getByText(/gunicorn TeleStore\.wsgi:application --config deploy\/gunicorn\.conf\.py/)).toBeVisible();
    expect(screen.getByText(/-Q telegram-session -P threads -c 2/)).toBeVisible();
    expect(screen.getByText(/python manage.py check_empty_launch/)).toBeVisible();
    expect(screen.getByRole('link', { name: 'Open the repository' })).toHaveAttribute('href', 'https://github.com/mxyptlik/telestore-server');
  });
  it('installs the current SDK release from PyPI and offers the hash-pinned wheel', () => {
    render(<MemoryRouter initialEntries={['/docs/?topic=installation']}><DocsPage /></MemoryRouter>);

    expect(screen.getByText('python -m pip install telestore==0.2.3')).toBeVisible();
    expect(screen.getByText('python -m pip install "https://github.com/mxyptlik/telestore-python/releases/download/v0.2.3/telestore-0.2.3-py3-none-any.whl#sha256=7a26d6c25cd2461d61fc4a1861872633ead13463dd2fff19348f9b4747d9d0ba"')).toBeVisible();
    expect(screen.getByRole('link', { name: 'PyPI' })).toHaveAttribute('href', 'https://pypi.org/project/telestore/');
  });
  it('lists every public SDK method in the reference without HTTP endpoints', () => {
    render(<MemoryRouter initialEntries={['/docs/client-library/?topic=reference']}><DocsPage /></MemoryRouter>);

    expect(screen.getByRole('heading', { level: 1, name: 'SDK reference' })).toBeVisible();
    for (const method of ['upload_resumable(', 'url_upload(', 'iter_files(', 'retry_upload(', 'get_upload_request_status(', 'permanently_delete(']) {
      expect(screen.getAllByText((text) => text.includes(method)).length).toBeGreaterThan(0);
    }
    expect(screen.queryByText(/\/files\//)).not.toBeInTheDocument();
  });
  it('uses the repository directory name in the self-hosting clone steps', () => {
    render(<MemoryRouter initialEntries={['/docs/?topic=self-host']}><DocsPage /></MemoryRouter>);

    expect(screen.getByText(/cd telestore-server/)).toBeVisible();
  });
  it('documents the resumable SDK upload and its original request key', () => {
    render(<MemoryRouter initialEntries={['/docs/?topic=upload']}><DocsPage /></MemoryRouter>);
    expect(screen.getByRole('heading', { name: 'Resume a large or interrupted upload' })).toBeVisible();
    expect(screen.getByText(/client\.upload_resumable_async/)).toBeVisible();
    expect(screen.getByText(/same API key and request UUID/)).toBeVisible();
  });
  it('explains parallel uploads, the escape hatch and when they ship', () => {
    render(<MemoryRouter initialEntries={['/docs/?topic=upload']}><DocsPage /></MemoryRouter>);
    expect(screen.getByRole('heading', { name: 'Faster uploads with parallel chunks' })).toBeVisible();
    expect(screen.getByText(/next SDK release \(not in 0\.2\.3\)/)).toBeVisible();
    expect(screen.getByText(/parallel=False/)).toBeVisible();
    expect(screen.queryByText(/\/files\//)).not.toBeInTheDocument();
  });
  it('explains files larger than 2 GiB and when the SDK option ships', () => {
    render(<MemoryRouter initialEntries={['/docs/?topic=upload']}><DocsPage /></MemoryRouter>);
    expect(screen.getByRole('heading', { name: 'Files larger than 2 GiB' })).toBeVisible();
    const sdkNote = screen.getByText(
      (_, element) => element?.tagName === 'P' && Boolean(element.textContent?.includes('pass split=True to the resumable methods'))
    );
    expect(sdkNote).toHaveTextContent('next SDK release, after 0.2.3');
    expect(screen.getByText(/client\.upload_resumable\("backup\.tar", split=True\)/)).toBeVisible();
  });
  it('links contribution instructions to issues and pull requests', () => {
    render(<MemoryRouter initialEntries={['/docs/?topic=contributing']}><DocsPage /></MemoryRouter>);
    expect(screen.getByRole('heading', { level: 1, name: 'Contributing' })).toBeVisible();
    expect(screen.getByRole('link', { name: 'Browse GitHub issues' })).toHaveAttribute('href', 'https://github.com/mxyptlik/telestore-server/issues');
    expect(screen.getByRole('heading', { name: 'Open a pull request' })).toBeVisible();
  });
});
