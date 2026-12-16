// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { vi, it, expect, beforeEach, afterEach } from 'vitest';
import { apiRequest } from '@/lib/api';
import UsagePage from '@/pages/UsagePage';

vi.mock('@/lib/api', () => ({ apiRequest: vi.fn() }));
vi.mock('@/components/DashboardLayout', () => ({ default: ({ children }: { children: React.ReactNode }) => <main>{children}</main> }));
beforeEach(() => vi.resetAllMocks());
afterEach(cleanup);
function mount() {
  return render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter><UsagePage /></MemoryRouter></QueryClientProvider>);
}
it('shows actual personal storage and file activity without fabricated HTTP metrics', async () => {
  vi.mocked(apiRequest).mockResolvedValue({ summary: { file_count: 1, used_bytes: 1024, added_today: 1, added_week: 1, added_month: 1 }, daily: [{ date: '2026-10-21', count: 1 }], file_types: [{ label: 'text/plain', count: 1 }], recent: [{ file_id: 'abc', name: 'Report.txt', size_bytes: 1024, created_at: '2026-10-21T12:00:00Z', source: 'My app' }] });
  mount();
  expect(await screen.findByRole('link', { name: 'Report.txt' })).toHaveAttribute('href', '/files/uploaded/?q=Report.txt');
  expect(screen.getByText('My app')).toBeInTheDocument();
  expect(screen.getByRole('img')).toHaveAccessibleName('Files added per day: 2026-10-21: 1');
  expect(screen.queryByText('201')).not.toBeInTheDocument();
  expect(apiRequest).toHaveBeenCalledWith('/dashboard/usage/json/');
});
it('has recoverable error feedback', async () => {
  vi.mocked(apiRequest).mockRejectedValue(new Error('Offline'));
  mount();
  expect(await screen.findByRole('alert')).toHaveTextContent('Unable to load usage.');
  expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument();
});
it('keeps an empty account empty', async () => {
  vi.mocked(apiRequest).mockResolvedValue({ summary: { file_count: 0, used_bytes: 0, added_today: 0, added_week: 0, added_month: 0 }, daily: [], file_types: [], recent: [] });
  mount();
  expect(await screen.findByText('No files yet.')).toBeInTheDocument();
  expect(screen.getByText('Upload your first file to get started.')).toBeInTheDocument();
});
