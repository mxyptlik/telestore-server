import { apiRequest } from '../lib/api';
import type { UploadedFileItem } from '../lib/types';

export type LibraryFile = UploadedFileItem & { display_name?: string; folder_id?: string | null; starred?: boolean };
export type LibraryFolder = { id: string; name: string; parent_id: string | null; file_count: number };
export type LibraryResponse = { files: LibraryFile[]; folders: LibraryFolder[]; folders_next_cursor?: string | null; current_folder: LibraryFolder | null; breadcrumbs: LibraryFolder[]; next_cursor: string | null; has_more: boolean };
export function fetchLibrary(params: URLSearchParams, signal?: AbortSignal) {
  return apiRequest<LibraryResponse>(`/files/library/?${params.toString()}`, { signal });
}
export function updateFile(fileId: string, patch: { display_name?: string; folder_id?: string | null; starred?: boolean }) {
  return apiRequest(`/files/metadata/${encodeURIComponent(fileId)}/`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(patch) });
}
export function createFolder(name: string, parentId: string | null) {
  return apiRequest<{ folder: LibraryFolder }>('/files/folders/', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name, parent_id: parentId }) });
}
export function updateFolder(id: string, name: string) {
  return apiRequest(`/files/folders/${encodeURIComponent(id)}/`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name }) });
}
export function deleteFolder(id: string) {
  return apiRequest(`/files/folders/${encodeURIComponent(id)}/`, { method: 'DELETE' });
}
