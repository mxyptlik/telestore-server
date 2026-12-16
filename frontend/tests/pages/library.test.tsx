// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import UploadedFilesPage from '@/pages/UploadedFilesPage';
import { apiRequest } from '@/lib/api';

vi.mock('@/components/DashboardLayout', () => ({ default: ({ children }: { children: React.ReactNode }) => <main>{children}</main> }));
vi.mock('@/lib/auth', () => ({ useToast: () => ({ addToast: vi.fn() }) }));
vi.mock('@/lib/api', () => ({ apiRequest: vi.fn(), uploadResumableFileWithProgress: vi.fn() }));
const file = { file_id: 'file-1', original_filename: 'report.pdf', display_name: 'Annual report.pdf', size_bytes: 1024, mime_type: 'application/pdf', created_at: '2026-01-01', view_url: '/files/view/file-1/', download_url: '/files/download/file-1/', is_public: false, public_expires_at: null, share_view_url: null, share_download_url: null, folder_id: null, starred: false };
const response = { files: [file], folders: [], breadcrumbs: [], current_folder: null, next_cursor: null, has_more: false };
function show(route = '/files/uploaded/') { return render(<MemoryRouter initialEntries={[route]}><UploadedFilesPage /></MemoryRouter>); }
beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function () { this.setAttribute('open', ''); };
  HTMLDialogElement.prototype.close = function () { this.removeAttribute('open'); this.dispatchEvent(new Event('close')); };
});
afterEach(() => { cleanup(); vi.resetAllMocks(); });

describe('File library', () => {
  it('preserves the file page while fetching more folders', async () => {
    const first = { id: 'one', name: 'First folder', parent_id: null, file_count: 0 };
    const second = { ...first, id: 'two', name: 'Second folder' };
    vi.mocked(apiRequest)
      .mockResolvedValueOnce({ ...response, folders: [first], folders_next_cursor: 'next' })
      .mockResolvedValueOnce({ ...response, files: [], folders: [second] });
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Load more folders' }));
    await screen.findByText('Second folder');
    expect(screen.getByText('First folder')).toBeTruthy();
    expect(screen.getByText('Annual report.pdf')).toBeTruthy();
    expect(String(vi.mocked(apiRequest).mock.calls[1][0])).toContain('folders_cursor=next');
  });
  it('explains a type filter with no files even when folders remain visible', async () => {
    vi.mocked(apiRequest).mockResolvedValue({ ...response, files: [], folders: [{ id: 'folder-1', name: 'Documents', parent_id: null, file_count: 0 }] });
    show('/files/uploaded/?kind=video');
    await screen.findByRole('heading', { name: 'No matching files' });
    expect(screen.getByRole('button', { name: 'Documents 0 files' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Clear filters' })).toBeTruthy();
  });
  it('loads real file metadata, retaining the private access label', async () => {
    vi.mocked(apiRequest).mockResolvedValue(response);
    show();
    await screen.findByText('Annual report.pdf');
    expect(screen.getByText('Private')).toBeTruthy();
    const url = new URL(String(vi.mocked(apiRequest).mock.calls[0][0]), 'https://example.test');
    expect(url.searchParams.get('folder')).toBe('root');
    expect(url.searchParams.get('limit')).toBe('48');
  });
  it('searches across folders for the recent view', async () => {
    vi.mocked(apiRequest).mockResolvedValue({ ...response, files: [] });
    show('/files/uploaded/?view=recent&q=report');
    await screen.findByText('No matching files');
    const url = new URL(String(vi.mocked(apiRequest).mock.calls[0][0]), 'https://example.test');
    expect(url.searchParams.get('view')).toBe('recent');
    expect(url.searchParams.get('q')).toBe('report');
    expect(url.searchParams.has('folder')).toBe(false);
  });
  it('keeps a failed trash mutation visible and reports the failure', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    vi.mocked(apiRequest).mockResolvedValueOnce(response).mockRejectedValueOnce(new Error('Storage unavailable'));
    show(); await screen.findByText('Annual report.pdf');
    fireEvent.click(screen.getByLabelText('Select Annual report.pdf'));
    fireEvent.click(screen.getByRole('button', { name: 'Move to trash' }));
    await screen.findByRole('alert');
    expect(screen.getByText('Annual report.pdf')).toBeTruthy();
    expect(apiRequest).toHaveBeenCalledWith('/files/delete/file-1/session/', { method: 'DELETE' });
  });
  it('does not expose a share link until the backend confirms sharing', async () => {
    vi.mocked(apiRequest).mockResolvedValueOnce(response).mockResolvedValueOnce({ folders: [] }).mockRejectedValueOnce(new Error('Sharing unavailable'));
    show(); await screen.findByText('Annual report.pdf');
    fireEvent.click(screen.getByLabelText('Details and actions for Annual report.pdf'));
    fireEvent.click(screen.getByRole('button', { name: 'Create share link' }));
    await screen.findByText('Sharing unavailable');
    expect(screen.queryByLabelText('Public share link')).toBeNull();
    expect(apiRequest).toHaveBeenCalledWith('/files/share/file-1/', expect.objectContaining({ method: 'POST', body: JSON.stringify({ is_public: true, expires_in_seconds: 86400 }) }));
  });
  it('shows a loading failure instead of an empty library', async () => {
    vi.mocked(apiRequest).mockRejectedValue(new Error('Session expired'));
    show();
    await screen.findByRole('alert');
    expect(screen.queryByText('A little space for everything')).toBeNull();
    expect(screen.getByRole('button', { name: 'Try again' })).toBeTruthy();
  });
  it('loads a subsequent cursor without losing previously loaded files', async () => {
    vi.mocked(apiRequest).mockResolvedValueOnce({ ...response, has_more: true, next_cursor: 'next-1' }).mockResolvedValueOnce({ ...response, files: [{ ...file, file_id: 'file-2', display_name: 'Second.pdf' }] });
    show(); await screen.findByText('Annual report.pdf');
    fireEvent.click(screen.getByRole('button', { name: 'Load more files' }));
    await screen.findByText('Second.pdf');
    expect(screen.getByText('Annual report.pdf')).toBeTruthy();
    await waitFor(() => expect(vi.mocked(apiRequest).mock.calls[1][0]).toContain('cursor=next-1'));
  });
});
