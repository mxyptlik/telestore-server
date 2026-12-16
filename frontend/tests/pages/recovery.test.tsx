// @vitest-environment jsdom
import { render, screen, fireEvent, waitFor, cleanup } from '@testing-library/react';
import { describe, it, vi, expect, afterEach } from 'vitest';
import RecycleBinPage from '@/pages/RecycleBinPage';
import { apiRequest } from '@/lib/api';

vi.mock('@/components/DashboardLayout', () => ({ default: ({ children }: { children: React.ReactNode }) => <div>{children}</div> }));
vi.mock('@/lib/api', () => ({ apiRequest: vi.fn() }));

describe('Recycle bin', () => {
  afterEach(() => { cleanup(); vi.resetAllMocks(); });
  it('keeps a renamed file name visible and searchable in Trash', async () => {
    vi.mocked(apiRequest).mockResolvedValueOnce({ files: [
      { file_id: 'renamed', original_filename: 'original.txt', display_name: 'Quarterly Report.txt', size_bytes: 12, recoverable_until: '2027-01-01', owner_can_restore: true, purged_at: null }
    ], next_cursor: null });
    render(<RecycleBinPage />);
    await screen.findByText('Quarterly Report.txt');
    expect(screen.queryByText('original.txt')).toBeNull();
    fireEvent.change(screen.getByLabelText('Search loaded deleted files'), { target: { value: 'quarterly' } });
    expect(screen.getByText('Quarterly Report.txt')).toBeTruthy();
    expect(screen.getByLabelText('Actions for Quarterly Report.txt')).toBeTruthy();
  });
  it('confirms eligible permanent deletion and removes the tile only on success', async () => {
    const confirmation = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
    vi.mocked(apiRequest).mockResolvedValueOnce({ files: [
      { file_id: 'a', original_filename: 'erase.txt', size_bytes: 4, recoverable_until: '2020-01-01', owner_can_restore: false, can_permanently_delete: true, purged_at: null }
    ], next_cursor: null }).mockResolvedValueOnce({ status: 'success' });
    render(<RecycleBinPage />);
    await screen.findByText('erase.txt');
    fireEvent.click(screen.getByLabelText('Actions for erase.txt'));
    fireEvent.click(screen.getByRole('button', { name: 'Permanently delete' }));
    expect(apiRequest).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: 'Permanently delete' }));
    await screen.findByText('Your recycle bin is empty');
    expect(apiRequest).toHaveBeenCalledWith('/files/purge/a/', { method: 'DELETE' });
    confirmation.mockRestore();
  });
  it('shows an empty state with a route back to files', async () => {
    vi.mocked(apiRequest).mockResolvedValueOnce({ files: [], next_cursor: null });
    render(<RecycleBinPage />);
    await screen.findByText('Your recycle bin is empty');
    expect(screen.getByRole('link', { name: 'Back to files' }).getAttribute('href')).toBe('/files/uploaded/');
  });
  it('keeps failed restores visible and protects permanent deletion', async () => {
    vi.mocked(apiRequest).mockResolvedValueOnce({ files: [
      { file_id: 'a', original_filename: 'report.pdf', size_bytes: 4, recoverable_until: '2027-01-01', owner_can_restore: true, purged_at: null }
    ], next_cursor: null }).mockRejectedValueOnce(new Error('Restore unavailable'));
    render(<RecycleBinPage />);
    await screen.findByText('report.pdf');
    fireEvent.click(screen.getByRole('button', { name: 'Restore' }));
    await screen.findByRole('alert');
    expect(screen.getByText('report.pdf')).toBeTruthy();
    fireEvent.click(screen.getByLabelText('Actions for report.pdf'));
    expect((screen.getByRole('button', { name: 'Permanently delete' }) as HTMLButtonElement).disabled).toBe(true);
  });
  it('restores eligible files and disables expired files', async () => {
    vi.mocked(apiRequest).mockResolvedValueOnce({ files: [
      { file_id: 'a', original_filename: 'active.txt', size_bytes: 4, recoverable_until: '2027-01-01', owner_can_restore: true, purged_at: null },
      { file_id: 'b', original_filename: 'expired.txt', size_bytes: 4, recoverable_until: '2020-01-01', owner_can_restore: false, purged_at: null }
    ], next_cursor: null }).mockResolvedValueOnce({ status: 'success' });
    render(<RecycleBinPage />);
    await screen.findByText('active.txt');
    const buttons = screen.getAllByRole('button', { name: 'Restore' });
    expect((buttons[1] as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(buttons[0]);
    await waitFor(() => expect(screen.queryByText('active.txt')).toBeNull());
    expect(apiRequest).toHaveBeenCalledWith('/files/restore/a/', { method: 'POST' });
  });
});
