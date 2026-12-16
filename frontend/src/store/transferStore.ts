import { create } from 'zustand';
import { apiRequest, uploadResumableFileWithProgress } from '../lib/api';
import { updateFile } from '../api/library';
import type { UploadResponse } from '../lib/types';

export type Transfer = { id: string; name: string; size: number; file?: File; folderId: string | null; progress: number; status: 'queued' | 'uploading' | 'processing' | 'success' | 'failed' | 'paused' | 'review'; message: string; taskId?: string; jobId?: number; retryRequested?: boolean; controller: AbortController };
type State = { transfers: Transfer[]; revision: number };
export const useTransfers = create<State>(() => ({ transfers: [], revision: 0 }));
const active = new Set<string>();
const sending = new Set<string>();
let account: string | null = null;

function handleKey(identity: string) {
  return `telestore:accepted:${encodeURIComponent(identity)}`;
}

function saveHandles() {
  if (!account) return;
  const handles = useTransfers.getState().transfers.filter(item => item.taskId && item.status !== 'success')
    .map(({ id, name, size, folderId, taskId, jobId }) => ({ id, name, size, folderId, taskId, jobId }));
  try {
    if (handles.length) sessionStorage.setItem(handleKey(account), JSON.stringify(handles));
    else sessionStorage.removeItem(handleKey(account));
  } catch { /* In-memory handles remain available when storage is disabled. */ }
}

export function setTransferAccount(identity: string | null) {
  if (account === identity) return;
  clearTransfers();
  account = identity;
  if (!identity) return;
  try {
    const handles = JSON.parse(sessionStorage.getItem(handleKey(identity)) || '[]');
    if (!Array.isArray(handles)) return;
    const transfers = handles.filter(item => item && typeof item.taskId === 'string' && typeof item.id === 'string' &&
      typeof item.name === 'string' && typeof item.size === 'number').map(item => ({
      id: item.id, taskId: item.taskId, jobId: item.jobId, folderId: item.folderId, name: item.name, size: item.size,
      controller: new AbortController(), status: 'paused' as const, progress: 100, message: 'Upload received. Check status to continue.',
    }));
    useTransfers.setState({ transfers });
  } catch { /* Ignore invalid or unavailable tab storage. */ }
}
function patch(id: string, values: Partial<Transfer>) {
  useTransfers.setState(state => ({ transfers: state.transfers.map(item => item.id === id ? { ...item, ...values } : item) }));
}
function sleep(ms: number, signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    const abort = () => { window.clearTimeout(timer); reject(new DOMException('Stopped', 'AbortError')); };
    const timer = window.setTimeout(() => { signal.removeEventListener('abort', abort); resolve(); }, ms);
    if (signal.aborted) abort(); else signal.addEventListener('abort', abort, { once: true });
  });
}
export async function pollTransfer(taskId: string, signal: AbortSignal): Promise<UploadResponse> {
  const deadline = Date.now() + 10 * 60 * 1000;
  while (Date.now() < deadline) {
    const result = await apiRequest<UploadResponse>(`/files/upload/status/${encodeURIComponent(taskId)}/`, { signal });
    if (result.status === 'success' || result.status === 'failed' || result.requires_review || result.phase === 'review_required') return result;
    await sleep(Math.min(15000, Math.max(1500, (result.next_poll_after_seconds || 2) * 1000)), signal);
  }
  throw new Error('Still processing. Check status to continue.');
}
async function run(item: Omit<Transfer, 'file'>, file?: File) {
  active.add(item.id);
  if (!item.taskId) sending.add(item.id);
  const signal = item.controller.signal;
  patch(item.id, { status: item.taskId ? 'processing' : 'uploading', message: item.taskId ? 'Checking upload' : 'Sending file' });
  try {
    let result: UploadResponse;
    if (item.taskId) {
      result = await apiRequest<UploadResponse>(`/files/upload/status/${encodeURIComponent(item.taskId)}/`, { signal });
      if (item.retryRequested && result.status === 'failed' && result.retry_allowed && item.jobId) {
        result = await apiRequest<UploadResponse>(`/files/upload/retry/${item.jobId}/`, { method: 'POST', signal });
      }
    } else {
      if (!file) throw new Error('Select the file again to resume.');
      result = await uploadResumableFileWithProgress<UploadResponse>(file, { signal, onProgress: progress => patch(item.id, { progress }) });
    }
    file = undefined;
    if (!useTransfers.getState().transfers.some(current => current.id === item.id)) return;
    const taskId = result.task_id || item.taskId;
    patch(item.id, { taskId, jobId: result.upload_id || item.jobId, ...(taskId ? { file: undefined } : {}) });
    saveHandles();
    if (result.requires_review || result.phase === 'review_required') {
      patch(item.id, { status: 'review', message: 'Awaiting storage confirmation' });
      return;
    }
    if (result.status === 'pending' || result.status === 'processing') {
      if (!taskId) throw new Error('Upload accepted. Refresh your files to check its status.');
      if (!item.taskId) {
        patch(item.id, { status: signal.aborted ? 'paused' : 'queued', progress: 100, message: 'File received' });
        return;
      }
      patch(item.id, { status: 'processing', progress: 100, message: 'Finishing upload' });
      result = await pollTransfer(taskId, signal);
    }
    if (signal.aborted) return;
    if (result.requires_review || result.phase === 'review_required') {
      patch(item.id, { status: 'review', message: 'Awaiting storage confirmation' });
      return;
    }
    if (result.status !== 'success') throw new Error(result.error || result.message || 'Upload failed.');
    let message = 'Uploaded';
    if (item.folderId && result.file_id) {
      try { await updateFile(result.file_id, { folder_id: item.folderId }); }
      catch { message = 'Uploaded to All files; move to folder again.'; }
    }
    patch(item.id, { status: 'success', progress: 100, message, file: undefined });
    useTransfers.setState(state => ({ revision: state.revision + 1 }));
  } catch (error) {
    if (!useTransfers.getState().transfers.some(transfer => transfer.id === item.id)) return;
    patch(item.id, { status: signal.aborted ? 'paused' : 'failed', message: signal.aborted ? 'Paused' : error instanceof Error ? error.message : 'Upload interrupted' });
  } finally { active.delete(item.id); sending.delete(item.id); saveHandles(); pump(); }
}
function pump() {
  for (const item of useTransfers.getState().transfers) {
    if (item.status !== 'queued' || active.has(item.id)) continue;
    if (item.taskId ? active.size - sending.size >= 4 : sending.size >= 2) continue;
    const { file, ...metadata } = item;
    void run(metadata, file);
  }
}
export function queueFiles(files: FileList | File[], folderId: string | null = null) {
  const next: Transfer[] = Array.from(files).map(file => ({ id: crypto.randomUUID(), name: file.name, size: file.size, file, folderId, progress: 0, status: 'queued', message: 'Queued', controller: new AbortController() }));
  useTransfers.setState(state => ({ transfers: [...state.transfers, ...next] }));
  pump();
}
export function pauseTransfer(id: string) {
  const item = useTransfers.getState().transfers.find(transfer => transfer.id === id);
  if (!item) return;
  item.controller.abort();
  patch(id, { status: 'paused', message: item.taskId ? 'Checks paused; server continues' : 'Paused' });
}
export function retryTransfer(id: string) {
  const item = useTransfers.getState().transfers.find(transfer => transfer.id === id);
  if (!item || active.has(id)) return;
  patch(id, { status: 'queued', retryRequested: true, controller: new AbortController(), message: 'Queued' });
  pump();
}
export function dismissTransfer(id: string) {
  const item = useTransfers.getState().transfers.find(transfer => transfer.id === id);
  if (item) item.controller.abort();
  useTransfers.setState(state => ({ transfers: state.transfers.filter(transfer => transfer.id !== id) }));
  saveHandles();
}
export function clearTransfers() {
  useTransfers.getState().transfers.forEach(item => item.controller.abort());
  useTransfers.setState({ transfers: [] });
}
