// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { apiRequest } from '@/lib/api';

afterEach(() => vi.unstubAllGlobals());

it('rejects successful HTML returned for a JSON mutation', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('<html>Login</html>', { headers: { 'Content-Type': 'text/html' } })));
  await expect(apiRequest('/api-key/delete/', { method: 'POST' })).rejects.toThrow('JSON');
});
