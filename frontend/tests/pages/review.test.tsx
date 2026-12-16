// @vitest-environment jsdom
import type { ReactNode } from 'react';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import ApiKeysPage from '@/pages/ApiKeysPage';
import UploadedFilesPage from '@/pages/UploadedFilesPage';
import { MemoryRouter } from 'react-router-dom';

const mocks = vi.hoisted(() => ({ api: vi.fn(), toast: vi.fn(), upload: vi.fn() }));
vi.mock('@/lib/api', () => ({ apiRequest: mocks.api, uploadFileWithProgress: mocks.upload }));
vi.mock('@/lib/auth', () => ({ useToast: () => ({ addToast: mocks.toast }) }));
vi.mock('@/components/DashboardLayout', () => ({ default: ({ children }: { children: ReactNode }) => <>{children}</> }));
beforeEach(() => {
  vi.resetAllMocks();
  Object.defineProperty(window, 'matchMedia', { configurable: true, value: () => ({ matches: true }) });
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: vi.fn().mockResolvedValue(undefined) } });
});
afterEach(cleanup);

test('new API key gives feedback after asynchronous copying', async () => {
  mocks.api.mockImplementation(async (url: string) => {
    if (url === '/api-keys/json/') return { api_keys: [] };
    if (url === '/api-key/generate/') return { id: 1, key: 'sk-once', masked_key: 'sk-***', name: '', created_at: new Date().toISOString() };
    throw new Error(`Unexpected API request: ${url}`);
  });
  render(<ApiKeysPage />);
  fireEvent.click(await screen.findByRole('button', { name: 'Create key' }));
  const banner = await screen.findByRole('region', { name: 'New API key' });
  fireEvent.click(within(banner).getByRole('button', { name: 'Copy' }));
  await waitFor(() => expect(within(banner).getByRole('button', { name: /Copied/ }).classList.contains('copied')).toBe(true));
  expect(navigator.clipboard.writeText).toHaveBeenCalledWith('sk-once');
});

test('file cards do not depend on an entrance animation to be visible', async () => {
  mocks.api.mockImplementation(async (url: string) => {
    if (url.startsWith('/files/library/?')) return { files: [{ file_id: 'one', original_filename: 'visible.txt', size_bytes: 3, mime_type: 'text/plain', created_at: new Date().toISOString(), view_url: '/view', download_url: '/download', is_public: false }], folders: [], breadcrumbs: [], current_folder: null, next_cursor: null, has_more: false };
    throw new Error(`Unexpected API request: ${url}`);
  });
  render(<MemoryRouter><UploadedFilesPage /></MemoryRouter>);
  const filename = await screen.findByText('visible.txt');
  expect(filename.closest('.storage-file')?.classList.contains('animate')).toBe(false);
});
