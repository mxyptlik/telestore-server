import { create } from 'zustand';
import { apiRequest } from '../lib/api';
import { discardUnfinishedUpload, listUnfinishedUploads, uploadResumableFileWithProgress, type UnfinishedUpload } from '../lib/resumableUpload';
import { directoryOf, ensureFolderTree, type FolderEntry } from '../lib/folderUpload';
import { updateFile } from '../api/library';
import type { UploadResponse } from '../lib/types';

/**
 * queued     waiting for a sending slot
 * uploading  bytes are being sent
 * processing bytes were safely received by TeleStore ("Uploaded") and are
 *            being saved to storage; not yet downloadable
 * success    saved to storage and available
 * failed / paused / review as before
 */
export type TransferStatus = 'queued' | 'uploading' | 'processing' | 'success' | 'failed' | 'paused' | 'review';
export type Transfer = {
  id: string;
  name: string;
  size: number;
  file?: File;
  folderId: string | null;
  /** Relative path inside an uploaded folder, if any. */
  path?: string;
  progress: number;
  sentBytes?: number;
  speed?: number | null;
  eta?: number | null;
  status: TransferStatus;
  message: string;
  taskId?: string;
  jobId?: number;
  retryRequested?: boolean;
  controller: AbortController;
};
type State = { transfers: Transfer[]; revision: number; unfinished: UnfinishedUpload[] };
export const useTransfers = create<State>(() => ({ transfers: [], revision: 0, unfinished: [] }));
const active = new Set<string>();
const sending = new Set<string>();
let account: string | null = null;
const MAX_FILES_SENDING = 2;
const MAX_STATUS_CHECKS = 4;
const STATS_INTERVAL_MS = 250;

export const SAVING_MESSAGE = 'Uploaded · saving to storage…';

function handleKey(identity: string) {
  return `telestore:accepted:${encodeURIComponent(identity)}`;
}

function saveHandles() {
  if (!account) return;
  const handles = useTransfers
    .getState()
    .transfers.filter(item => item.taskId && item.status !== 'success')
    .map(({ id, name, size, folderId, taskId, jobId }) => ({ id, name, size, folderId, taskId, jobId }));
  try {
    if (handles.length) sessionStorage.setItem(handleKey(account), JSON.stringify(handles));
    else sessionStorage.removeItem(handleKey(account));
  } catch {
    /* In-memory handles remain available when storage is disabled. */
  }
}

export function setTransferAccount(identity: string | null) {
  if (account === identity) return;
  clearTransfers();
  account = identity;
  if (!identity) return;
  try {
    const handles = JSON.parse(sessionStorage.getItem(handleKey(identity)) || '[]');
    if (Array.isArray(handles)) {
      const transfers = handles
        .filter(item => item && typeof item.taskId === 'string' && typeof item.id === 'string' && typeof item.name === 'string' && typeof item.size === 'number')
        .map(item => ({
          id: item.id,
          taskId: item.taskId,
          jobId: item.jobId,
          folderId: item.folderId,
          name: item.name,
          size: item.size,
          controller: new AbortController(),
          status: 'paused' as const,
          progress: 100,
          message: 'Uploaded. Check status to continue.',
        }));
      useTransfers.setState({ transfers });
    }
  } catch {
    /* Ignore invalid or unavailable tab storage. */
  }
  void refreshUnfinished();
}

/** Ask the server which uploads this account left unfinished (for resume prompts). */
export async function refreshUnfinished() {
  const identity = account;
  if (!identity) return;
  try {
    const receipts = await listUnfinishedUploads();
    if (account === identity) useTransfers.setState({ unfinished: receipts });
  } catch {
    /* Optional hint; uploads work without it. */
  }
}

export async function discardUnfinished(receiptId: string) {
  await discardUnfinishedUpload(receiptId);
  useTransfers.setState(state => ({ unfinished: state.unfinished.filter(item => item.upload_id !== receiptId) }));
}

function patch(id: string, values: Partial<Transfer>) {
  useTransfers.setState(state => ({ transfers: state.transfers.map(item => (item.id === id ? { ...item, ...values } : item)) }));
}
function sleep(ms: number, signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    const abort = () => {
      window.clearTimeout(timer);
      reject(new DOMException('Stopped', 'AbortError'));
    };
    const timer = window.setTimeout(() => {
      signal.removeEventListener('abort', abort);
      resolve();
    }, ms);
    if (signal.aborted) abort();
    else signal.addEventListener('abort', abort, { once: true });
  });
}
export async function pollTransfer(taskId: string, signal: AbortSignal): Promise<UploadResponse> {
  const deadline = Date.now() + 10 * 60 * 1000;
  while (Date.now() < deadline) {
    const result = await apiRequest<UploadResponse>(`/files/upload/status/${encodeURIComponent(taskId)}/`, { signal });
    if (result.status === 'success' || result.status === 'failed' || result.requires_review || result.phase === 'review_required') return result;
    await sleep(Math.min(15000, Math.max(1500, (result.next_poll_after_seconds || 2) * 1000)), signal);
  }
  throw new Error('Still saving to storage. Check status to continue.');
}
async function run(item: Omit<Transfer, 'file'>, file?: File) {
  active.add(item.id);
  if (!item.taskId) sending.add(item.id);
  const signal = item.controller.signal;
  patch(item.id, item.taskId ? { status: 'processing', message: SAVING_MESSAGE } : { status: 'uploading', message: 'Starting…' });
  try {
    let result: UploadResponse & { existing_file_id?: string };
    if (item.taskId) {
      result = await apiRequest<UploadResponse>(`/files/upload/status/${encodeURIComponent(item.taskId)}/`, { signal });
      if (item.retryRequested && result.status === 'failed' && result.retry_allowed && item.jobId) {
        result = await apiRequest<UploadResponse>(`/files/upload/retry/${item.jobId}/`, { method: 'POST', signal });
      }
    } else {
      if (!file) throw new Error('Select the file again to resume.');
      let lastStats = 0;
      result = await uploadResumableFileWithProgress<UploadResponse>(file, {
        signal,
        onProgress: progress => patch(item.id, { progress }),
        onStats: stats => {
          const now = Date.now();
          if (now - lastStats < STATS_INTERVAL_MS && stats.sentBytes < stats.totalBytes) return;
          lastStats = now;
          patch(item.id, { sentBytes: stats.sentBytes, speed: stats.speed, eta: stats.eta, message: 'Uploading' });
        },
      });
    }
    file = undefined;
    if (!useTransfers.getState().transfers.some(current => current.id === item.id)) return;
    if (result.existing_file_id) {
      patch(item.id, { status: 'success', progress: 100, message: 'Already in your files', file: undefined });
      useTransfers.setState(state => ({ revision: state.revision + 1 }));
      return;
    }
    const taskId = result.task_id || item.taskId;
    patch(item.id, { taskId, jobId: result.upload_id || item.jobId, speed: null, eta: null, ...(taskId ? { file: undefined } : {}) });
    saveHandles();
    if (result.requires_review || result.phase === 'review_required') {
      patch(item.id, { status: 'review', message: 'Awaiting storage confirmation' });
      return;
    }
    if (result.status === 'pending' || result.status === 'processing') {
      if (!taskId) throw new Error('Upload received. Refresh your files to check its status.');
      if (!item.taskId) {
        // Bytes are safely with TeleStore; free the sending slot and check storage separately.
        patch(item.id, { status: signal.aborted ? 'paused' : 'queued', progress: 100, message: SAVING_MESSAGE });
        return;
      }
      patch(item.id, { status: 'processing', progress: 100, message: SAVING_MESSAGE });
      result = await pollTransfer(taskId, signal);
    }
    if (signal.aborted) return;
    if (result.requires_review || result.phase === 'review_required') {
      patch(item.id, { status: 'review', message: 'Awaiting storage confirmation' });
      return;
    }
    if (result.status !== 'success') throw new Error(result.error || result.message || 'Saving to storage failed.');
    let message = 'Saved';
    if (item.folderId && result.file_id) {
      try {
        await updateFile(result.file_id, { folder_id: item.folderId });
      } catch {
        message = 'Saved to My files; move it to the folder again.';
      }
    }
    patch(item.id, { status: 'success', progress: 100, message, file: undefined });
    useTransfers.setState(state => ({ revision: state.revision + 1 }));
  } catch (error) {
    if (!useTransfers.getState().transfers.some(transfer => transfer.id === item.id)) return;
    patch(item.id, {
      status: signal.aborted ? 'paused' : 'failed',
      speed: null,
      eta: null,
      message: signal.aborted ? 'Paused' : error instanceof Error ? error.message : 'Upload interrupted',
    });
  } finally {
    active.delete(item.id);
    sending.delete(item.id);
    saveHandles();
    pump();
  }
}
function pump() {
  for (const item of useTransfers.getState().transfers) {
    if (item.status !== 'queued' || active.has(item.id)) continue;
    if (item.taskId ? active.size - sending.size >= MAX_STATUS_CHECKS : sending.size >= MAX_FILES_SENDING) continue;
    const { file, ...metadata } = item;
    void run(metadata, file);
  }
}
function newTransfer(file: File, folderId: string | null, path?: string): Transfer {
  return { id: crypto.randomUUID(), name: file.name, size: file.size, file, folderId, path, progress: 0, status: 'queued', message: 'Queued', controller: new AbortController() };
}
function knownUnfinished(file: File) {
  // Choosing a file that matches an unfinished upload resumes it; drop the hint.
  useTransfers.setState(state => ({ unfinished: state.unfinished.filter(item => !(item.filename === file.name && item.size_bytes === file.size)) }));
}
export function queueFiles(files: FileList | File[], folderId: string | null = null) {
  const next = Array.from(files).map(file => newTransfer(file, folderId));
  next.forEach(item => item.file && knownUnfinished(item.file));
  useTransfers.setState(state => ({ transfers: [...state.transfers, ...next] }));
  pump();
}
/** Recreate the folder structure under `folderId`, then queue every file into its folder. */
export async function queueFolder(entries: FolderEntry[], folderId: string | null = null): Promise<void> {
  if (!entries.length) return;
  const folders = await ensureFolderTree(entries.map(entry => entry.path), folderId);
  const next = entries.map(entry => newTransfer(entry.file, folders.get(directoryOf(entry.path)) ?? folderId, entry.path));
  next.forEach(item => item.file && knownUnfinished(item.file));
  useTransfers.setState(state => ({ transfers: [...state.transfers, ...next], revision: state.revision + 1 }));
  pump();
}
export function pauseTransfer(id: string) {
  const item = useTransfers.getState().transfers.find(transfer => transfer.id === id);
  if (!item || !['queued', 'uploading', 'processing'].includes(item.status)) return;
  item.controller.abort();
  patch(id, { status: 'paused', speed: null, eta: null, message: item.taskId ? 'Checks paused; TeleStore keeps saving' : 'Paused' });
}
export function retryTransfer(id: string) {
  const item = useTransfers.getState().transfers.find(transfer => transfer.id === id);
  if (!item || active.has(id)) return;
  patch(id, { status: 'queued', retryRequested: true, controller: new AbortController(), message: 'Queued' });
  pump();
}
export const resumeTransfer = retryTransfer;
export function pauseAll() {
  useTransfers.getState().transfers.forEach(item => pauseTransfer(item.id));
}
export function resumeAll() {
  useTransfers
    .getState()
    .transfers.filter(item => item.status === 'paused' && !active.has(item.id))
    .forEach(item => patch(item.id, { status: 'queued', controller: new AbortController(), message: 'Queued' }));
  pump();
}
export function dismissTransfer(id: string) {
  const item = useTransfers.getState().transfers.find(transfer => transfer.id === id);
  if (item) item.controller.abort();
  useTransfers.setState(state => ({ transfers: state.transfers.filter(transfer => transfer.id !== id) }));
  saveHandles();
}
export function clearFinished() {
  useTransfers.setState(state => ({ transfers: state.transfers.filter(transfer => transfer.status !== 'success') }));
  saveHandles();
}
export function clearTransfers() {
  useTransfers.getState().transfers.forEach(item => item.controller.abort());
  useTransfers.setState({ transfers: [], unfinished: [] });
}

/** Totals for the panel header: bytes across files that are still moving. */
export function summarize(transfers: Transfer[]) {
  const counts = { queued: 0, uploading: 0, processing: 0, success: 0, failed: 0, paused: 0, review: 0 } as Record<TransferStatus, number>;
  let size = 0;
  let sent = 0;
  let speed = 0;
  for (const item of transfers) {
    counts[item.status]++;
    if (item.status === 'success' || item.status === 'failed' || item.status === 'review') continue;
    size += item.size;
    sent += item.taskId ? item.size : item.sentBytes ?? (item.progress / 100) * item.size;
    if (item.status === 'uploading' && item.speed) speed += item.speed;
  }
  const eta = speed > 0 ? Math.max(0, size - sent) / speed : null;
  return { counts, size, sent, speed: speed || null, eta, percent: size ? Math.round((sent / size) * 100) : 100 };
}
