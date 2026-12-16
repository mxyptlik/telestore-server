import { useEffect, useRef, useState } from 'react';
import { Download, Link2, LockKeyhole, Star, Trash2, X, Copy, File, Image, FileText, Film, Music, Archive } from 'lucide-react';
import { apiRequest } from '../lib/api';
import { formatBytes, formatDate } from '../lib/format';
import { useToast } from '../lib/auth';
import type { ShareResponse } from '../lib/types';
import { updateFile } from '../api/library';
import type { LibraryFile, LibraryFolder } from '../api/library';
import ReplicaStatus from './ReplicaStatus';

export function FileTypeIcon({ mime }: { mime: string }) {
  const Icon = mime.startsWith('image/') ? Image : mime.startsWith('video/') ? Film : mime.startsWith('audio/') ? Music : mime.includes('pdf') || mime.startsWith('text/') ? FileText : /zip|compressed|tar/.test(mime) ? Archive : File;
  return <Icon aria-hidden="true" strokeWidth={1.4} />;
}
function safeFileUrl(url: string | null | undefined): string | undefined {
  if (!url) return undefined;
  try { const parsed = new URL(url, window.location.origin); return ['http:', 'https:'].includes(parsed.protocol) && parsed.origin === window.location.origin ? parsed.href : undefined; }
  catch { return undefined; }
}

export default function FileInspector({ file, onClose, onChanged, onDelete }: { file: LibraryFile; onClose: () => void; onChanged: () => void; onDelete: (file: LibraryFile) => Promise<void> }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [current, setCurrent] = useState(file);
  const [name, setName] = useState(file.display_name || file.original_filename);
  const [folder, setFolder] = useState(file.folder_id || '');
  const [folders, setFolders] = useState<LibraryFolder[]>([]);
  const [folderError, setFolderError] = useState('');
  const [folderCursor, setFolderCursor] = useState<string | null>(null);
  const [loadingFolders, setLoadingFolders] = useState(false);
  const [duration, setDuration] = useState('86400');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [brokenImage, setBrokenImage] = useState(false);
  const { addToast } = useToast();
  useEffect(() => {
    dialog.current?.showModal();
    const controller = new AbortController();
    apiRequest<{ folders: LibraryFolder[]; next_cursor?: string }>('/files/folders/?limit=100', { signal: controller.signal })
      .then(data => { setFolders(data.folders); setFolderCursor(data.next_cursor || null); })
      .catch(error => { if (!controller.signal.aborted) setFolderError(error instanceof Error ? error.message : 'Unable to load folders'); });
    return () => controller.abort();
  }, []);
  async function loadMoreFolders() {
    if (!folderCursor || loadingFolders) return;
    setLoadingFolders(true);
    setFolderError('');
    try {
      const page = await apiRequest<{ folders: LibraryFolder[]; next_cursor: string | null }>(
        `/files/folders/?limit=100&cursor=${encodeURIComponent(folderCursor)}`
      );
      setFolders(current => [...current, ...page.folders]);
      setFolderCursor(page.next_cursor);
    } catch {
      setFolderError('Could not load more folders.');
    } finally { setLoadingFolders(false); }
  }
  async function saveMetadata() {
    if (!name.trim()) { setError('Enter a file name.'); return; }
    setBusy(true); setError('');
    try {
      await updateFile(file.file_id, { display_name: name.trim(), folder_id: folder || null });
      setCurrent(item => ({ ...item, display_name: name.trim(), folder_id: folder || null }));
      onChanged(); addToast('File updated.', 'success');
    } catch (error) { setError(error instanceof Error ? error.message : 'Unable to update file.'); }
    finally { setBusy(false); }
  }
  async function share(isPublic: boolean) {
    setBusy(true); setError('');
    const body: Record<string, unknown> = { is_public: isPublic };
    if (isPublic && duration !== 'none') body.expires_in_seconds = Number(duration);
    try {
      const response = await apiRequest<ShareResponse>(`/files/share/${encodeURIComponent(file.file_id)}/`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      setCurrent(item => ({ ...item, ...response })); onChanged();
      addToast(isPublic ? 'Link sharing is on.' : 'Link sharing is off.', 'success');
    } catch (error) { setError(error instanceof Error ? error.message : 'Unable to update sharing.'); }
    finally { setBusy(false); }
  }
  async function copy(value: string) {
    try { await navigator.clipboard.writeText(value); addToast('Copied.', 'success'); }
    catch { setError('Unable to copy. Select the link to copy it manually.'); }
  }
  const viewUrl = safeFileUrl(current.view_url);
  const downloadUrl = safeFileUrl(current.download_url);
  const image = /^(image\/(png|jpeg|gif|webp|avif|bmp))$/i.test(current.mime_type);
  const publicLink = current.share_view_url || current.share_download_url;
  const linkExpired = Boolean(current.is_public && current.public_expires_at && Date.parse(current.public_expires_at) <= Date.now());
  function folderLabel(item: LibraryFolder) {
    const parts = [item.name]; const seen = new Set([item.id]); let parentId = item.parent_id;
    while (parentId && parts.length < 30 && !seen.has(parentId)) {
      seen.add(parentId); const parent = folders.find(folder => folder.id === parentId); if (!parent) break;
      parts.unshift(parent.name); parentId = parent.parent_id;
    }
    return parts.join(' / ');
  }
  return <dialog ref={dialog} className="storage-inspector" onClose={onClose} onCancel={onClose} aria-labelledby="file-inspector-title">
    <div className="storage-inspector-header"><h2 id="file-inspector-title">File details</h2><button className="storage-icon-button" aria-label="Close file details" onClick={() => dialog.current?.close()}><X size={20} /></button></div>
    <div className={`storage-detail-preview ${image ? 'storage-detail-image' : ''}`}>
      {image && viewUrl && !brokenImage ? <img src={viewUrl} alt={current.display_name || current.original_filename} onError={() => setBrokenImage(true)} /> : <FileTypeIcon mime={current.mime_type} />}
    </div>
    <h3 className="storage-detail-name">{current.display_name || current.original_filename}</h3>
    <p className="storage-muted">{formatBytes(current.size_bytes)} · {current.mime_type}</p>
    <div className="storage-detail-actions">{downloadUrl && <a className="btn-primary" href={downloadUrl}><Download size={16} />Download</a>}{viewUrl && <a className="btn-ghost" href={viewUrl} target="_blank" rel="noopener noreferrer">Open file</a>}</div>
    {error && <p className="storage-error" role="alert">{error}</p>}
    <form className="storage-detail-section" onSubmit={event => { event.preventDefault(); void saveMetadata(); }}>
      <h3>Organize</h3><label htmlFor="file-display-name">Name</label><input id="file-display-name" maxLength={255} value={name} onChange={event => setName(event.target.value)} disabled={busy} />
      <label htmlFor="file-folder">Folder</label><select id="file-folder" value={folder} onChange={event => setFolder(event.target.value)} disabled={busy || Boolean(folderError)}>
        <option value="">All files</option>
        {current.folder_id && !folders.some(item => item.id === current.folder_id) && <option value={current.folder_id}>Current folder</option>}
        {folders.map(item => <option value={item.id} key={item.id}>{folderLabel(item)}</option>)}
      </select>
      {folderError && <p role="status">Folders could not be loaded. Try reopening file details.</p>}
      {folderCursor && <button type="button" disabled={loadingFolders} onClick={() => void loadMoreFolders()}>Load more folders</button>}
      <button className="btn-ghost" disabled={busy || !name.trim()}>Save changes</button>
    </form>
    <section className="storage-detail-section"><h3>{current.is_public ? <Link2 size={16} /> : <LockKeyhole size={16} />} Link sharing</h3>
      <p className="storage-muted">{linkExpired ? 'This share link has expired.' : current.is_public ? current.public_expires_at ? `Anyone with the link · until ${formatDate(current.public_expires_at)}` : 'Anyone with the link' : 'Only you can access this file.'}</p>
      <label htmlFor="share-duration">Link expires in</label><select id="share-duration" value={duration} onChange={event => setDuration(event.target.value)} disabled={busy}><option value="3600">1 hour</option><option value="86400">24 hours</option><option value="604800">7 days</option><option value="none">No expiry</option></select>
      <div className="storage-detail-actions"><button className="btn-ghost" disabled={busy} onClick={() => void share(true)}>{linkExpired ? 'Renew link' : current.is_public ? 'Update link' : 'Create share link'}</button>{current.is_public && <button className="btn-ghost" disabled={busy} onClick={() => void share(false)}>Turn off</button>}</div>
      {current.is_public && !linkExpired && publicLink && <div className="storage-link-copy"><input aria-label="Public share link" value={publicLink} readOnly onFocus={event => event.currentTarget.select()} /><button className="storage-icon-button" aria-label="Copy public share link" onClick={() => void copy(publicLink)}><Copy size={17} /></button></div>}
    </section>
    <section className="storage-detail-section"><h3>Details</h3><dl><dt>Uploaded</dt><dd>{formatDate(current.created_at)}</dd><dt>Original name</dt><dd>{current.original_filename}</dd><dt>File ID</dt><dd className="storage-id">{current.file_id} <button className="storage-icon-button" aria-label="Copy file ID" onClick={() => void copy(current.file_id)}><Copy size={14} /></button></dd>{current.api_key_name && <><dt>Uploaded with</dt><dd>{current.api_key_name}</dd></>}</dl><ReplicaStatus fileId={current.file_id} /></section>
    <div className="storage-detail-footer"><button className="btn-ghost" disabled={busy} onClick={async () => { setBusy(true); try { await updateFile(file.file_id, { starred: !current.starred }); setCurrent(item => ({ ...item, starred: !item.starred })); onChanged(); } catch (error) { setError(error instanceof Error ? error.message : 'Unable to update star.'); } finally { setBusy(false); } }}><Star size={16} fill={current.starred ? 'currentColor' : 'none'} />{current.starred ? 'Unstar' : 'Star'}</button><button className="storage-danger" disabled={busy} onClick={async () => { if (!window.confirm('Move this file to trash? Shared links will stop working.')) return; setBusy(true); try { await onDelete(current); dialog.current?.close(); } catch (error) { setError(error instanceof Error ? error.message : 'Unable to move file to trash.'); } finally { setBusy(false); } }}><Trash2 size={16} />Move to trash</button></div>
  </dialog>;
}
