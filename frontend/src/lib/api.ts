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
let dedupCheckEnabled = false;
let splitUploadsEnabled = false;

/** Call on each authenticated account change before accepting uploads. */
export function setUploadAccount(
  identity: string | null,
  maxFileBytes = MAX_CLIENT_UPLOAD_BYTES,
  options: { dedupCheck?: boolean; split?: boolean } = {}
): void {
  uploadAccount = identity || null;
  splitUploadsEnabled = Boolean(identity && options.split);
  // Above one Telegram message (2 GiB) only when the server stores files in parts.
  const ceiling = splitUploadsEnabled ? maxFileBytes : Math.min(maxFileBytes, MAX_CLIENT_UPLOAD_BYTES);
  uploadMaxFileBytes = identity ? ceiling : MAX_CLIENT_UPLOAD_BYTES;
  dedupCheckEnabled = Boolean(identity && options.dedupCheck);
}

/** Whether the server stores this account's large files in parts (Stage 2). */
export function splitUploadsAvailable(): boolean {
  return splitUploadsEnabled;
}

/** The largest file stored as a single Telegram message. */
export const SINGLE_MESSAGE_MAX_BYTES = MAX_CLIENT_UPLOAD_BYTES;

/** The account uploads are scoped to; uploads stop when it changes. */
export function currentUploadAccount(): string | null {
  return uploadAccount;
}

export function uploadLimitBytes(): number {
  return uploadMaxFileBytes;
}

/** Whether the server lets this account ask "do I already store this file?". */
export function uploadDedupCheckEnabled(): boolean {
  return dedupCheckEnabled;
}
