export type ApiErrorPayload = {
  error?: string;
  message?: string;
  errors?: Record<string, string | string[]>;
  [key: string]: unknown;
};

export type ApiRequestError = Error & {
  status?: number;
  payload?: ApiErrorPayload | null;
};

type UploadOptions = {
  onProgress?: (percent: number) => void;
  signal?: AbortSignal;
};

type ResumableUploadReceipt = {
  upload_id: string;
  status: 'receiving' | 'finalizing' | 'completed' | 'expired';
  offset: number;
  size_bytes: number;
  expires_at: string;
  chunk_max_bytes: number;
  task_id?: string | null;
  job_id?: number | null;
};

export type ResumableUploadResult<T = unknown> = T & {
  upload_id?: number;
  task_id?: string;
};

function getCookie(name: string): string {
  const value = `; ${document.cookie}`;
  const parts = value.split(`; ${name}=`);
  if (parts.length === 2) {
    return parts.pop()?.split(';').shift() ?? '';
  }
  return '';
}

export async function initCsrf(): Promise<void> {
  await fetch('/auth/csrf/', {
    credentials: 'include',
  });
}

export function getCsrfToken(): string {
  return getCookie('csrftoken');
}

export async function apiRequest<T = unknown>(url: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers || {});
  const method = (options.method || 'GET').toUpperCase();

  if (method !== 'GET' && method !== 'HEAD' && !headers.has('X-CSRFToken')) {
    headers.set('X-CSRFToken', getCsrfToken());
  }

  const response = await fetch(url, {
    ...options,
    headers,
    credentials: 'include',
  });

  if (!response.ok) {
    if (response.status === 401) window.dispatchEvent(new Event('telestore:session-expired'));
    let payload: ApiErrorPayload | null = null;
    try {
      payload = await response.json();
    } catch {
      payload = null;
    }

    const message = payload?.error || payload?.message || 'Request failed';
    const error: ApiRequestError = new Error(message);
    error.status = response.status;
    error.payload = payload;
    throw error;
  }

  const contentType = response.headers.get('content-type') || '';
  if (response.status !== 204 && !contentType.includes('application/json')) {
    if (response.redirected) window.dispatchEvent(new Event('telestore:session-expired'));
    throw new Error('Expected a JSON response. Check your session and try again.');
  }
  if (method !== 'GET' && method !== 'HEAD')
    window.dispatchEvent(new Event('telestore:data-changed'));

  if (response.status === 204) {
    return null as T;
  }

  return (await response.json()) as T;
}

let uploadAccount: string | null = null;
const MAX_CLIENT_UPLOAD_BYTES = 2 * 1024 ** 3;
let uploadMaxFileBytes = MAX_CLIENT_UPLOAD_BYTES;
const receiptMemory = new Map<string, string>();
const finalizingMemory = new Set<string>();

/** Call on each authenticated account change before accepting uploads. */
export function setUploadAccount(identity: string | null, maxFileBytes = MAX_CLIENT_UPLOAD_BYTES): void {
  uploadAccount = identity || null;
  uploadMaxFileBytes = identity ? maxFileBytes : MAX_CLIENT_UPLOAD_BYTES;
}

const fingerprints = new WeakMap<File, string>();

async function fileFingerprint(file: File, checkActive: () => void): Promise<string> {
  const existing = fingerprints.get(file);
  if (existing) return existing;
  if (!crypto.subtle) {
    // In insecure contexts only the exact File object may resume its receipt.
    const nonce = Array.from(crypto.getRandomValues(new Uint8Array(32)), byte => byte.toString(16).padStart(2, '0')).join('');
    fingerprints.set(file, nonce);
    return nonce;
  }
  const chunkSize = 8 * 1024 * 1024;
  const digests = new Uint8Array(Math.ceil(file.size / chunkSize) * 32);
  for (let offset = 0; offset < file.size; offset += chunkSize) {
    checkActive();
    const chunk = file.slice(offset, offset + chunkSize);
    const bytes = await new Promise<ArrayBuffer>((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result as ArrayBuffer);
      reader.onerror = () => reject(reader.error);
      reader.readAsArrayBuffer(chunk);
    });
    digests.set(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)), (offset / chunkSize) * 32);
  }
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', digests));
  const fingerprint = Array.from(digest, byte => byte.toString(16).padStart(2, '0')).join('');
  fingerprints.set(file, fingerprint);
  return fingerprint;
}
function savedReceipt(key: string): string | null {
  try {
    return sessionStorage.getItem(key) || receiptMemory.get(key) || null;
  } catch {
    return receiptMemory.get(key) || null;
  }
}
function saveResumableReceipt(key: string, receiptId: string): void {
  receiptMemory.set(key, receiptId);
  try {
    sessionStorage.setItem(key, receiptId);
  } catch {
    /* Tab-memory still permits safe retries. */
  }
}
function clearResumableReceipt(key: string): void {
  receiptMemory.delete(key);
  finalizingMemory.delete(key);
  try {
    sessionStorage.removeItem(key);
  } catch {
    /* Storage can be disabled by browser policy. */
  }
  try {
    sessionStorage.removeItem(`${key}:finalizing`);
  } catch {
    /* Same tab fallback remains available. */
  }
}
function markFinalizing(key: string) {
  finalizingMemory.add(key);
  try {
    sessionStorage.setItem(`${key}:finalizing`, '1');
  } catch {
    /* Retained in memory. */
  }
}
function completionWasRequested(key: string) {
  try {
    return finalizingMemory.has(key) || sessionStorage.getItem(`${key}:finalizing`) === '1';
  } catch {
    return finalizingMemory.has(key);
  }
}
function requestError(message: string, status?: number): ApiRequestError {
  const error: ApiRequestError = new Error(message);
  error.status = status;
  return error;
}
function validateReceipt(receipt: ResumableUploadReceipt, size: number): void {
  if (
    !receipt ||
    typeof receipt.upload_id !== 'string' ||
    !receipt.upload_id ||
    !Number.isInteger(receipt.offset) ||
    receipt.offset < 0 ||
    receipt.offset > size ||
    receipt.size_bytes !== size
  ) {
    throw new Error('Upload receipt could not be verified. Try again after signing in.');
  }
}
async function readResumableReceipt(
  receiptId: string,
  signal?: AbortSignal
): Promise<ResumableUploadReceipt> {
  const response = await fetch(`/files/upload/resumable/${encodeURIComponent(receiptId)}/`, {
    method: 'HEAD',
    credentials: 'include',
    signal,
  });
  if (!response.ok)
    throw requestError(
      response.status === 401 || response.status === 403
        ? 'Sign in to resume this upload.'
        : 'Unable to check the saved upload.',
      response.status
    );
  const offset = response.headers.get('Upload-Offset');
  const length = response.headers.get('Upload-Length');
  if (offset === null || length === null)
    throw new Error('Upload receipt could not be verified. Sign in and try again.');
  const status = response.headers.get('Upload-Status') || 'receiving';
  if (!['receiving', 'finalizing', 'completed', 'expired'].includes(status))
    throw new Error('Invalid upload receipt state.');
  return {
    upload_id: receiptId,
    status: status as ResumableUploadReceipt['status'],
    offset: Number(offset),
    size_bytes: Number(length),
    expires_at: '',
    chunk_max_bytes: Number(response.headers.get('Upload-Chunk-Max-Bytes') || 0),
    task_id: response.headers.get('Upload-Task-Id'),
    job_id: response.headers.get('Upload-Job-Id')
      ? Number(response.headers.get('Upload-Job-Id'))
      : null,
  };
}

function uploadResumableChunk(
  receipt: ResumableUploadReceipt,
  chunk: Blob,
  offset: number,
  signal: AbortSignal | undefined,
  onProgress: ((completedBytes: number) => void) | undefined
): Promise<ResumableUploadReceipt> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('PATCH', `/files/upload/resumable/${receipt.upload_id}/`);
    xhr.withCredentials = true;
    xhr.setRequestHeader('Content-Type', 'application/offset+octet-stream');
    xhr.setRequestHeader('Upload-Offset', String(offset));
    const csrfToken = getCsrfToken();
    if (csrfToken) xhr.setRequestHeader('X-CSRFToken', csrfToken);

    xhr.upload.addEventListener('progress', (event) => {
      if (event.lengthComputable) onProgress?.(offset + event.loaded);
    });
    xhr.onerror = () => reject(new Error('Network error while sending an upload chunk.'));
    xhr.onabort = () => reject(new Error('Upload canceled.'));
    xhr.onload = () => {
      let payload: ResumableUploadReceipt | ApiErrorPayload | null = null;
      try {
        payload = xhr.responseText ? JSON.parse(xhr.responseText) : null;
      } catch {
        payload = null;
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(payload as ResumableUploadReceipt);
        return;
      }
      const error: ApiRequestError = new Error(
        (payload as ApiErrorPayload | null)?.error || `Chunk upload failed (${xhr.status})`
      );
      error.status = xhr.status;
      error.payload = payload as ApiErrorPayload | null;
      reject(error);
    };
    if (signal) {
      if (signal.aborted) {
        reject(new DOMException('Upload canceled.', 'AbortError'));
        return;
      }
      const onAbort = () => xhr.abort();
      signal.addEventListener('abort', onAbort, { once: true });
      xhr.addEventListener('loadend', () => signal.removeEventListener('abort', onAbort));
    }
    xhr.send(chunk);
  });
}

/** Receipts remain account-scoped until a durable job is confirmed. */
export async function uploadResumableFileWithProgress<T = unknown>(
  file: File,
  options: UploadOptions = {}
): Promise<ResumableUploadResult<T>> {
  const { onProgress, signal } = options;
  const account = uploadAccount;
  if (!account) throw new Error('Sign in to upload files.');
  if (file.size <= 0 || file.size > uploadMaxFileBytes)
    throw new Error(`Choose a file between 1 byte and ${uploadMaxFileBytes.toLocaleString()} bytes.`);
  const checkActive = () => {
    if (signal?.aborted || uploadAccount !== account)
      throw new DOMException('Upload canceled.', 'AbortError');
  };
  const fingerprint = await fileFingerprint(file, checkActive);
  const key = `telestore:resumable:v3:${encodeURIComponent(account)}:${file.name}:${file.size}:${fingerprint}`;
  const savedReceiptId = savedReceipt(key);
  let receipt: ResumableUploadReceipt | undefined;
  checkActive();
  if (savedReceiptId) {
    try {
      receipt = await readResumableReceipt(savedReceiptId, signal);
    } catch (error) {
      // Network, session and permission failures never create a second receipt.
      const status = (error as ApiRequestError).status;
      if (status !== 404 && status !== 410) throw error;
      if (completionWasRequested(key))
        throw new Error(
          'The previous upload may have completed. Check your files before starting a new upload.'
        );
      clearResumableReceipt(key);
    }
  }
  checkActive();
  if (!receipt) {
    receipt = await apiRequest<ResumableUploadReceipt>('/files/upload/resumable/', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      signal,
      body: JSON.stringify({ filename: file.name, size_bytes: file.size, mime_type: file.type }),
    });
    validateReceipt(receipt, file.size);
    saveResumableReceipt(key, receipt.upload_id);
  }
  checkActive();
  validateReceipt(receipt, file.size);
  const existingJob = (value: ResumableUploadReceipt): ResumableUploadResult<T> | undefined => {
    if (!value.task_id) return undefined;
    clearResumableReceipt(key);
    return {
      status: 'pending',
      task_id: value.task_id,
      upload_id: value.job_id || undefined,
    } as unknown as ResumableUploadResult<T>;
  };
  const recovered = existingJob(receipt);
  if (recovered) return recovered;
  // A fully received finalizing receipt can safely repeat the server's idempotent completion.
  if (
    receipt.status === 'completed' ||
    (receipt.status === 'finalizing' && receipt.offset !== file.size)
  ) {
    throw new Error('Storage confirmation is still in progress. Retry checks the existing upload.');
  }
  let offset = receipt.offset;
  const chunkSize =
    receipt.chunk_max_bytes > 0
      ? Math.min(receipt.chunk_max_bytes, 8 * 1024 * 1024)
      : 8 * 1024 * 1024;
  let noProgress = 0;
  onProgress?.(Math.round((offset / file.size) * 100));
  while (offset < file.size) {
    checkActive();
    const previousOffset = offset;
    try {
      receipt = await uploadResumableChunk(
        receipt,
        file.slice(offset, Math.min(offset + chunkSize, file.size)),
        offset,
        signal,
        (completedBytes) =>
          onProgress?.(Math.min(100, Math.round((completedBytes / file.size) * 100)))
      );
      validateReceipt(receipt, file.size);
      offset = receipt.offset;
    } catch (error) {
      checkActive();
      const status = (error as ApiRequestError).status;
      // Invalid payloads/auth/quotas need a user decision, not another PATCH.
      if (
        status &&
        status >= 400 &&
        status < 500 &&
        status !== 409 &&
        status !== 408 &&
        status !== 429
      )
        throw error;
      receipt = await readResumableReceipt(receipt.upload_id, signal);
      validateReceipt(receipt, file.size);
      const job = existingJob(receipt);
      if (job) return job;
      offset = receipt.offset;
    }
    checkActive();
    if (offset <= previousOffset) {
      noProgress++;
      if (noProgress >= 3)
        throw new Error(
          'Upload connection is interrupted. Resume to continue from the saved position.'
        );
    } else noProgress = 0;
    onProgress?.(Math.round((offset / file.size) * 100));
  }
  checkActive();
  markFinalizing(key);
  try {
    const result = await apiRequest<ResumableUploadResult<T> & Partial<ResumableUploadReceipt>>(
      `/files/upload/resumable/${encodeURIComponent(receipt.upload_id)}/complete/`,
      { method: 'POST', signal }
    );
    checkActive();
    // A repeat completion returns a receipt rather than the initial job payload.
    if (result && result.job_id && result.task_id) {
      clearResumableReceipt(key);
      return { ...result, status: 'pending', upload_id: result.job_id } as ResumableUploadResult<T>;
    }
    if (
      !result ||
      typeof result !== 'object' ||
      !('status' in result) ||
      (!result.task_id && String(result.status) !== 'success')
    )
      throw new Error('Unable to confirm this upload.');
    clearResumableReceipt(key);
    return result;
  } catch (error) {
    checkActive();
    const status = (error as ApiRequestError).status;
    if (status && status >= 400 && status < 500) throw error;
    // The completion response may have been lost after dispatch. HEAD finds
    // the exact existing job; no new receipt, bytes or automatic POST follows.
    const confirmed = await readResumableReceipt(receipt.upload_id, signal);
    validateReceipt(confirmed, file.size);
    const job = existingJob(confirmed);
    if (job) return job;
    if (status === 507) throw error;
    throw new Error(
      'Unable to confirm completion. Resume checks the existing upload before continuing.'
    );
  }
}
