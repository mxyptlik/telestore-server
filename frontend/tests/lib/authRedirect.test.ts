// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import { safeAuthNext } from '@/lib/authRedirect';

describe('Post-auth navigation', () => {
  it('returns to the owner console or a file query after sign in', () => {
    expect(safeAuthNext('?next=%2Fowner%2F%3Ftab%3Dusers')).toBe('/owner/?tab=users');
    expect(safeAuthNext('?next=%2Ffiles%2Fuploaded%2F%3Ffolder%3Dabc')).toBe('/files/uploaded/?folder=abc');
  });
  it.each(['https://evil.test', '//evil.test', '/\\evil.test', '/owner/../../auth/logout/', '/api-key/delete/', '/auth/login/', '/%2f%2fevil.test', '/owner/\n//evil.test'])('rejects unsafe or non-page targets: %s', next => {
    expect(safeAuthNext(`?next=${encodeURIComponent(next)}`)).toBe('/files/uploaded/');
  });
});
