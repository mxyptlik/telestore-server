// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { MemoryRouter } from 'react-router-dom';
import DashboardLayout from '@/components/DashboardLayout';

vi.mock('@/lib/auth', () => ({
  useAuth: () => ({ user: { email: 'local@example.test', full_name: 'Local customer' }, refreshSession: vi.fn() }),
  useToast: () => ({ addToast: vi.fn() })
}));
vi.mock('@tanstack/react-query', () => ({ useQuery: () => ({ data: { storage_summary: { file_count: 0, used_bytes: 0 } }, refetch: vi.fn() }) }));
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it('keeps keyboard focus in mobile navigation and restores the opener on Escape', () => {
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }));
  vi.spyOn(HTMLElement.prototype, 'getClientRects').mockReturnValue([{ width: 50, height: 40 }] as unknown as DOMRectList);
  render(<MemoryRouter><DashboardLayout><button>Page action</button></DashboardLayout></MemoryRouter>);
  const opener = screen.getByRole('button', { name: 'Open navigation' });
  fireEvent.click(opener);
  const drawer = screen.getByRole('dialog', { name: 'Storage navigation' });
  const first = screen.getByRole('link', { name: 'TeleStore home' });
  expect(drawer).toHaveAttribute('aria-modal', 'true');
  expect(first).toHaveFocus();
  expect(document.querySelector('.workspace-column')).toHaveProperty('inert', true);
  fireEvent.keyDown(document, { key: 'Tab', shiftKey: true });
  expect(screen.getByRole('button', { name: 'Sign out' })).toHaveFocus();
  fireEvent.keyDown(document, { key: 'Tab' });
  expect(first).toHaveFocus();
  fireEvent.keyDown(document, { key: 'Escape' });
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(document.querySelector('.workspace-column')).toHaveProperty('inert', false);
  expect(opener).toHaveFocus();
});
