// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { apiRequest } from '@/lib/api';
import { directoryOf, ensureFolderTree, entriesFromDrop, entriesFromFileList } from '@/lib/folderUpload';

vi.mock('@/lib/api', () => ({ apiRequest: vi.fn() }));
afterEach(() => vi.resetAllMocks());

it('derives directories from relative paths', () => {
  expect(directoryOf('Trip/Day 1/b.jpg')).toBe('Trip/Day 1');
  expect(directoryOf('a.jpg')).toBe('');
  const file = new File(['x'], 'b.jpg');
  Object.defineProperty(file, 'webkitRelativePath', { value: 'Trip/b.jpg' });
  expect(entriesFromFileList([file, new File(['y'], 'c.txt')]).map(entry => entry.path)).toEqual(['Trip/b.jpg', 'c.txt']);
});

it('reuses existing folders, creates missing ones parents-first, and tolerates a concurrent create', async () => {
  const created: { name: string; parent_id: string | null }[] = [];
  let listed = 0;
  vi.mocked(apiRequest).mockImplementation(async (path: string, init?: RequestInit) => {
    if (path.startsWith('/files/folders/?')) {
      listed++;
      const folders = [{ id: 'trip', name: 'Trip', parent_id: 'root' }];
      if (listed > 1) folders.push({ id: 'raced', name: 'Night', parent_id: 'day1' });
      return { folders, next_cursor: null };
    }
    const body = JSON.parse(String(init!.body));
    created.push(body);
    if (body.name === 'Night') throw Object.assign(new Error('exists'), { status: 409 });
    return { folder: { id: body.name === 'Day 1' ? 'day1' : `id-${body.name}`, name: body.name, parent_id: body.parent_id } };
  });
  const tree = await ensureFolderTree(['Trip/a.jpg', 'Trip/Day 1/b.jpg', 'Trip/Day 1/Night/c.jpg', 'Other/d.txt', 'e.txt'], 'root');
  expect(created).toEqual([
    { name: 'Other', parent_id: 'root' },
    { name: 'Day 1', parent_id: 'trip' },
    { name: 'Night', parent_id: 'day1' },
  ]);
  expect(Object.fromEntries(tree)).toEqual({ '': 'root', Trip: 'trip', Other: 'id-Other', 'Trip/Day 1': 'day1', 'Trip/Day 1/Night': 'raced' });
});

it('walks dropped folders and returns null for plain files', async () => {
  const file = (name: string) => ({ isFile: true, isDirectory: false, name, file: (ok: (f: File) => void) => ok(new File([name], name)) });
  const dir = (name: string, children: unknown[]) => ({
    isFile: false, isDirectory: true, name,
    createReader: () => { let done = false; return { readEntries: (ok: (e: unknown[]) => void) => { ok(done ? [] : children); done = true; } }; },
  });
  const item = (entry: unknown) => ({ kind: 'file', webkitGetAsEntry: () => entry });
  const drop = { items: [item(dir('Trip', [file('a.jpg'), dir('Day 1', [file('b.jpg')])])), item(file('top.txt'))] } as unknown as DataTransfer;
  expect((await entriesFromDrop(drop))!.map(entry => entry.path)).toEqual(['Trip/a.jpg', 'Trip/Day 1/b.jpg', 'top.txt']);
  expect(await entriesFromDrop({ items: [item(file('x'))] } as unknown as DataTransfer)).toBeNull();
});
