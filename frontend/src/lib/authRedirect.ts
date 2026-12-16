/** Only return to known application pages, never a network or auth endpoint. */
export function safeAuthNext(search: string, origin = window.location.origin): string {
  const fallback = '/files/uploaded/';
  const next = new URLSearchParams(search).get('next');
  if (!next || !next.startsWith('/') || next.startsWith('//') || next.includes('\\') || [...next].some(character => character.charCodeAt(0) <= 32)) return fallback;
  try {
    const url = new URL(next, origin);
    const exact = ['/files/uploaded/', '/files/recycle-bin/', '/files/trash/', '/api-keys/', '/dashboard/', '/dashboard/settings/'];
    if (url.origin !== origin || !(exact.includes(url.pathname) || url.pathname === '/owner' || url.pathname.startsWith('/owner/') || url.pathname.startsWith('/docs/'))) return fallback;
    return `${url.pathname}${url.search}${url.hash}`;
  } catch { return fallback; }
}
