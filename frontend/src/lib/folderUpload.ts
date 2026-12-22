/**
 * Folder uploads: collect files with their relative paths (folder picker or
 * drag-and-drop) and recreate the folder tree with the existing folder APIs.
 */
import { apiRequest } from './api';
import type { LibraryFolder } from '../api/library';

export type FolderEntry = { file: File; path: string };

/** Directory part of a relative path ("Photos/2024/a.jpg" -> "Photos/2024"). */
export function directoryOf(path: string): string {
  const parts = path.split('/').filter(Boolean);
  parts.pop();
  return parts.join('/');
}

/** Files chosen with <input webkitdirectory> carry webkitRelativePath. */
export function entriesFromFileList(files: FileList | File[]): FolderEntry[] {
  return Array.from(files).map(file => ({
    file,
    path: (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name,
  }));
}

type FsEntry = {
  isFile: boolean;
  isDirectory: boolean;
  name: string;
  file?: (success: (file: File) => void, failure?: (error: unknown) => void) => void;
  createReader?: () => { readEntries: (success: (entries: FsEntry[]) => void, failure?: (error: unknown) => void) => void };
};

async function walk(entry: FsEntry, prefix: string, out: FolderEntry[]): Promise<void> {
  const path = prefix ? `${prefix}/${entry.name}` : entry.name;
  if (entry.isFile && entry.file) {
    const file = await new Promise<File>((resolve, reject) => entry.file!(resolve, reject));
    out.push({ file, path });
    return;
  }
  if (entry.isDirectory && entry.createReader) {
    const reader = entry.createReader();
    // readEntries returns batches; keep reading until it returns nothing.
    for (;;) {
      const batch = await new Promise<FsEntry[]>((resolve, reject) => reader.readEntries(resolve, reject));
      if (!batch.length) break;
      for (const child of batch) await walk(child, path, out);
    }
  }
}

/** Returns null when the drop contains no folders (plain files take the usual path). */
export async function entriesFromDrop(transfer: DataTransfer): Promise<FolderEntry[] | null> {
  const items = Array.from(transfer.items || []);
  const roots = items
    .map(item => (item.kind === 'file' && typeof item.webkitGetAsEntry === 'function' ? (item.webkitGetAsEntry() as unknown as FsEntry | null) : null))
    .filter((entry): entry is FsEntry => Boolean(entry));
  if (!roots.some(entry => entry.isDirectory)) return null;
  const out: FolderEntry[] = [];
  for (const root of roots) await walk(root, '', out);
  return out;
}

async function listFolders(): Promise<LibraryFolder[]> {
  const folders: LibraryFolder[] = [];
  let cursor: string | null | undefined = null;
  do {
    const params = new URLSearchParams({ limit: '1000' });
    if (cursor) params.set('cursor', cursor);
    const page: { folders: LibraryFolder[]; next_cursor?: string | null } = await apiRequest(`/files/folders/?${params}`);
    folders.push(...(page.folders || []));
    cursor = page.next_cursor;
  } while (cursor);
  return folders;
}

/**
 * Make sure every directory in `paths` exists under `rootId` (null = My files),
 * reusing folders that already exist. Returns directory path -> folder id.
 */
export async function ensureFolderTree(paths: string[], rootId: string | null): Promise<Map<string, string | null>> {
  const existing = await listFolders();
  const byParent = new Map<string, string>();
  for (const folder of existing) byParent.set(`${folder.parent_id ?? ''}\u0000${folder.name}`, folder.id);
  const resolved = new Map<string, string | null>([['', rootId]]);
  const directories = Array.from(new Set(paths.map(directoryOf).filter(Boolean)));
  // Parents first.
  const all = new Set<string>();
  for (const directory of directories) {
    const parts = directory.split('/');
    for (let depth = 1; depth <= parts.length; depth++) all.add(parts.slice(0, depth).join('/'));
  }
  for (const directory of Array.from(all).sort((a, b) => a.split('/').length - b.split('/').length || a.localeCompare(b))) {
    const parent = resolved.get(directoryOf(directory)) ?? null;
    const name = (directory.split('/').pop() as string).trim(); // the server trims names
    const key = `${parent ?? ''}\u0000${name}`;
    let id = byParent.get(key);
    if (!id) {
      try {
        const created = await apiRequest<{ folder: LibraryFolder }>('/files/folders/', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name, parent_id: parent }),
        });
        id = created.folder.id;
      } catch (error) {
        if ((error as { status?: number }).status !== 409) throw error;
        // Created concurrently (another tab); look it up again.
        const again = (await listFolders()).find(folder => (folder.parent_id ?? null) === parent && folder.name === name);
        if (!again) throw error;
        id = again.id;
      }
      byParent.set(key, id);
    }
    resolved.set(directory, id);
  }
  return resolved;
}
