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
  it('shows the hash-pinned wheel for the current Python SDK release', () => {
    render(<MemoryRouter initialEntries={['/docs/?topic=installation']}><DocsPage /></MemoryRouter>);

    expect(screen.getByText('python -m pip install "https://github.com/mxyptlik/telestore-python/releases/download/v0.2.1/telestore-0.2.1-py3-none-any.whl#sha256=ac48219b77605602c76576e20645a07e09dbbfc82dea10d07f5b957942daec5c"')).toBeVisible();
    expect(screen.queryByText('python -m pip install telestore')).not.toBeInTheDocument();
  });
  it('links contribution instructions to issues and pull requests', () => {
    render(<MemoryRouter initialEntries={['/docs/?topic=contributing']}><DocsPage /></MemoryRouter>);
    expect(screen.getByRole('heading', { level: 1, name: 'Contributing' })).toBeVisible();
    expect(screen.getByRole('link', { name: 'Browse GitHub issues' })).toHaveAttribute('href', 'https://github.com/mxyptlik/telestore-server/issues');
    expect(screen.getByRole('heading', { name: 'Open a pull request' })).toBeVisible();
  });
});
