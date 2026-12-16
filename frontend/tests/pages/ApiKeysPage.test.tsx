// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import type { ReactNode } from 'react';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ApiKeysPage from '@/pages/ApiKeysPage';
import { apiRequest } from '@/lib/api';

const { addToast } = vi.hoisted(() => ({ addToast: vi.fn() }));
vi.mock('@/components/DashboardLayout', () => ({
  default: ({ children }: { children: ReactNode }) => <main>{children}</main>,
}));
vi.mock('@/lib/auth', () => ({ useToast: () => ({ addToast }) }));
vi.mock('@/lib/api', () => ({ apiRequest: vi.fn() }));
vi.mock('@/lib/ui', () => ({ applyAnimatedEntrance: vi.fn(), setCopiedState: vi.fn() }));

describe('API key creation', () => {
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });
  it('sends one generation request and clears the once-only reveal on dismiss', async () => {
    let complete: (value: unknown) => void = () => undefined;
    vi.mocked(apiRequest)
      .mockResolvedValueOnce({ api_keys: [] })
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            complete = resolve;
          })
      );
    const { container } = render(<ApiKeysPage />);
    await screen.findByRole('button', { name: 'Create key' });
    const form = container.querySelector('form');
    if (!form) throw new Error('Missing key form');
    fireEvent.submit(form);
    fireEvent.submit(form);
    expect(apiRequest).toHaveBeenCalledTimes(2); // one list + one create
    expect(screen.getByRole('button', { name: 'Creating…' })).toBeDisabled();
    complete({
      id: 8,
      key: 'sk-once-only-secret',
      masked_key: 'sk-********cret',
      name: 'App',
      created_at: '2026-10-21T12:00:00Z',
    });
    await waitFor(() => expect(screen.getByText('sk-once-only-secret')).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'Done' }));
    expect(screen.queryByText('sk-once-only-secret')).not.toBeInTheDocument();
    expect(screen.getByText('sk-********cret')).toBeInTheDocument();
  });
  it('shows a retryable list failure instead of claiming the account has no keys', async () => {
    vi.mocked(apiRequest)
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce({
        api_keys: [
          {
            id: 9,
            name: 'Existing app',
            masked_key: 'sk-********1234',
            created_at: '2026-10-21T12:00:00Z',
            last_used: null,
          },
        ],
      });
    render(<ApiKeysPage />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Unable to load API keys.');
    expect(screen.queryByText('No API keys yet.')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByText('Existing app')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(apiRequest).toHaveBeenCalledTimes(2);
  });
});
