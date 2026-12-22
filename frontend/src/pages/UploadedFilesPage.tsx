import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { Folder, FolderPlus, FolderUp, Upload, Search, Grid2X2, List, Star, MoreVertical, Trash2, RefreshCw, ChevronRight, X, SlidersHorizontal } from 'lucide-react';
import DashboardLayout from '../components/DashboardLayout';
import FileInspector, { FileTypeIcon } from '../components/FileInspector';
import { apiRequest } from '../lib/api';
import { useToast } from '../lib/auth';
import { formatBytes, formatDate } from '../lib/format';
import { createFolder, deleteFolder, fetchLibrary, updateFile, updateFolder } from '../api/library';
import type { LibraryFile, LibraryFolder, LibraryResponse } from '../api/library';
import { queueFiles, queueFolder, useTransfers } from '../store/transferStore';
import { entriesFromDrop } from '../lib/folderUpload';
import '../storage.css';

const viewNames: Record<string, string> = { all: 'My files', recent: 'Recent', shared: 'Shared links', starred: 'Starred' };
const blank: LibraryResponse = { files: [], folders: [], current_folder: null, breadcrumbs: [], next_cursor: null, has_more: false };

export default function UploadedFilesPage() {
  const [search, setSearch] = useSearchParams();
  const [page, setPage] = useState<LibraryResponse>(blank);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [layout, setLayout] = useState<'grid' | 'list'>('grid');
  const [selected, setSelected] = useState<LibraryFile | null>(null);
  const [checked, setChecked] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [folderName, setFolderName] = useState('');
  const [folderEdit, setFolderEdit] = useState<LibraryFolder | null>(null);
  const [folderError, setFolderError] = useState('');
  const [folderBusy, setFolderBusy] = useState(false);
  const folderDialog = useRef<HTMLDialogElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const { addToast } = useToast();
  const revision = useTransfers(state => state.revision);
  const query = search.get('q') || '';
  const view = Object.prototype.hasOwnProperty.call(viewNames, search.get('view') || '') ? search.get('view')! : 'all';
  const folder = search.get('folder') || '';
  const kind = search.get('kind') || '';
  const sort = search.get('sort') === 'name' ? 'name' : 'modified';
  const requestParams = new URLSearchParams({ q: query, view, kind, sort, limit: '48' });
  if (folder || (view === 'all' && !query)) requestParams.set('folder', folder || 'root');
  const queryKey = requestParams.toString();
  const generation = useRef(0);
  const reload = useCallback(() => setRefresh(value => value + 1), []);

  useEffect(() => {
    const controller = new AbortController();
    const id = ++generation.current;
    setLoading(true); setError(''); setPage(blank); setChecked(new Set()); setLoadingMore(false);
    const timer = window.setTimeout(() => {
      fetchLibrary(new URLSearchParams(queryKey), controller.signal)
        .then(data => { if (id === generation.current) setPage(data); })
        .catch(error => { if (!controller.signal.aborted && id === generation.current) setError(error instanceof Error ? error.message : 'Unable to load your files.'); })
        .finally(() => { if (!controller.signal.aborted && id === generation.current) setLoading(false); });
    }, query ? 250 : 0);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [queryKey, refresh, revision, query]);

  function changeQuery(key: string, value: string) {
    setSearch(previous => { const next = new URLSearchParams(previous); if (value) next.set(key, value); else next.delete(key); return next; }, { replace: key === 'q' });
  }
  function openFolder(id?: string) {
    setSearch(previous => { const next = new URLSearchParams(previous); if (id) next.set('folder', id); else next.delete('folder'); next.delete('q'); next.set('view', 'all'); return next; });
  }
  async function loadMore(collection: 'files' | 'folders' = 'files') {
    const folders = collection === 'folders';
    const cursor = folders ? page.folders_next_cursor : page.next_cursor;
    if (!cursor || loadingMore) return;
    const id = generation.current;
    setLoadingMore(true); setError('');
    const params = new URLSearchParams(queryKey);
    params.set(folders ? 'folders_cursor' : 'cursor', cursor);
    try {
      const next = await fetchLibrary(params);
      if (id !== generation.current) return;
      setPage(current => folders
        ? { ...current, folders_next_cursor: next.folders_next_cursor,
          folders: [...current.folders, ...next.folders.filter(folder => !current.folders.some(item => item.id === folder.id))] }
        : { ...current, next_cursor: next.next_cursor, has_more: next.has_more,
          files: [...current.files, ...next.files.filter(file => !current.files.some(item => item.file_id === file.file_id))] });
    }
    catch (error) { if (id === generation.current) setError(error instanceof Error ? error.message : 'Unable to load more files.'); }
    finally { if (id === generation.current) setLoadingMore(false); }
  }
  function upload(files: FileList | null) { if (files?.length) queueFiles(files, folder || null); }
  async function drop(transfer: DataTransfer) {
    const files = transfer.files;
    try {
      const entries = await entriesFromDrop(transfer);
      if (entries) await queueFolder(entries, folder || null);
      else upload(files);
    } catch (error) { addToast(error instanceof Error ? error.message : 'Unable to upload this folder.', 'error'); }
  }
  async function trash(file: LibraryFile) {
    await apiRequest(`/files/delete/${encodeURIComponent(file.file_id)}/session/`, { method: 'DELETE' });
    setPage(current => ({ ...current, files: current.files.filter(item => item.file_id !== file.file_id) }));
    setChecked(current => { const next = new Set(current); next.delete(file.file_id); return next; });
    addToast('Moved to trash.', 'success');
  }
  async function trashSelected() {
    if (!window.confirm(`Move ${checked.size} ${checked.size === 1 ? 'file' : 'files'} to trash? Shared links will stop working.`)) return;
    setBusy(true); setError('');
    const targets = page.files.filter(file => checked.has(file.file_id));
    let failed = 0;
    for (const file of targets) { try { await trash(file); } catch { failed++; } }
    if (failed) setError(`${failed} ${failed === 1 ? 'file could' : 'files could'} not be moved. Try again.`);
    setBusy(false);
  }
  async function star(file: LibraryFile) {
    setBusy(true);
    try { await updateFile(file.file_id, { starred: !file.starred }); reload(); }
    catch (error) { addToast(error instanceof Error ? error.message : 'Unable to update star.', 'error'); }
    finally { setBusy(false); }
  }
  function openFolderEditor(target: LibraryFolder | null) { setFolderEdit(target); setFolderName(target?.name || ''); setFolderError(''); folderDialog.current?.showModal(); }
  async function saveFolder() {
    if (!folderName.trim()) { setFolderError('Enter a folder name.'); return; }
    setFolderBusy(true); setFolderError('');
    try { if (folderEdit) await updateFolder(folderEdit.id, folderName.trim()); else await createFolder(folderName.trim(), folder || null); folderDialog.current?.close(); reload(); }
    catch (error) { setFolderError(error instanceof Error ? error.message : 'Unable to save folder.'); }
    finally { setFolderBusy(false); }
  }
  async function removeFolder(target: LibraryFolder) {
    if (!window.confirm(`Remove the folder “${target.name}”?`)) return;
    setBusy(true);
    try { await deleteFolder(target.id); reload(); }
    catch (error) { addToast(error instanceof Error ? error.message : 'Unable to remove folder.', 'error'); }
    finally { setBusy(false); }
  }
  function toggle(id: string) { setChecked(current => { const next = new Set(current); if (next.has(id)) next.delete(id); else next.add(id); return next; }); }
  const heading = page.current_folder?.name || viewNames[view];
  const emptySearch = Boolean(query || kind || view !== 'all');
  return <DashboardLayout>
    <section className={`storage-library${dragging ? ' storage-dragging' : ''}`} onDragOver={event => { if (event.dataTransfer.types.includes('Files')) { event.preventDefault(); setDragging(true); } }} onDragLeave={event => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false); }} onDrop={event => { event.preventDefault(); setDragging(false); void drop(event.dataTransfer); }}>
      <header className="storage-page-heading"><div><nav className="storage-breadcrumbs" aria-label="Folders"><button onClick={() => openFolder()}>My files</button>{page.breadcrumbs.map(item => <span key={item.id}><ChevronRight size={12} /><button onClick={() => openFolder(item.id)}>{item.name}</button></span>)}</nav><h1>{heading}</h1></div>
        <div className="storage-heading-actions"><button className="btn-ghost" onClick={() => openFolderEditor(null)}><FolderPlus size={16} />New folder</button><button className="btn-ghost" onClick={() => window.dispatchEvent(new CustomEvent('telestore:upload-folder'))}><FolderUp size={16} />Upload folder</button><button className="btn-primary" onClick={() => fileInput.current?.click()}><Upload size={16} />Upload files</button></div>
      </header>
      <input ref={fileInput} type="file" multiple hidden aria-label="Choose files to upload" onChange={event => { upload(event.target.files); event.target.value = ''; }} />
      <div className="storage-tabs" aria-label="File views">{Object.entries(viewNames).map(([value, name]) => <button key={value} className={view === value && !folder ? 'active' : ''} aria-pressed={view === value && !folder} onClick={() => { setSearch(previous => { const next = new URLSearchParams(previous); next.set('view', value); next.delete('folder'); return next; }); }}>{name}</button>)}</div>
      <div className="storage-toolbar"><label className="storage-search"><Search size={17} /><input aria-label="Search files" value={query} onChange={event => changeQuery('q', event.target.value)} placeholder="Search your files" />{query && <button aria-label="Clear search" onClick={() => changeQuery('q', '')}><X size={15} /></button>}</label>
        <div className="storage-filters"><SlidersHorizontal size={15} aria-hidden="true" /><select aria-label="File type" value={kind} onChange={event => changeQuery('kind', event.target.value)}><option value="">All types</option><option value="image">Images</option><option value="document">Documents</option><option value="video">Videos</option><option value="audio">Audio</option><option value="archive">Archives</option><option value="other">Other</option></select><select aria-label="Sort files" value={sort} onChange={event => changeQuery('sort', event.target.value)}><option value="modified">Last modified</option><option value="name">Name A–Z</option></select><button className="storage-icon-button" aria-label="Refresh files" disabled={loading} onClick={reload}><RefreshCw size={16} /></button><div className="storage-layout-toggle"><button aria-label="Grid view" aria-pressed={layout === 'grid'} onClick={() => setLayout('grid')}><Grid2X2 size={17} /></button><button aria-label="List view" aria-pressed={layout === 'list'} onClick={() => setLayout('list')}><List size={17} /></button></div></div>
      </div>
      {error && <div className="storage-error" role="alert">{error} <button className="btn-ghost" onClick={reload}>Try again</button></div>}
      {loading ? <div className="storage-loading" role="status" aria-label="Loading files"><div /><div /><div /><div /><span>Loading your files…</span></div> : <>
        {page.folders.length > 0 && <section className="storage-folders-section"><h2>Folders</h2><div className="storage-folders">{page.folders.map(item => <div className="storage-folder" key={item.id}><button className="storage-folder-open" onClick={() => openFolder(item.id)}><Folder size={35} strokeWidth={1.3} /><strong>{item.name}</strong><small>{item.file_count} {item.file_count === 1 ? 'file' : 'files'}</small></button><details className="storage-context-menu"><summary aria-label={`Actions for folder ${item.name}`}><MoreVertical size={18} /></summary><div><button onClick={() => openFolderEditor(item)}>Rename</button><button disabled={busy} onClick={() => void removeFolder(item)}>Remove folder</button></div></details></div>)}</div></section>}
        {checked.size > 0 && <div className="storage-selection"><strong>{checked.size} selected</strong><button disabled={busy} onClick={() => void trashSelected()}><Trash2 size={16} />Move to trash</button><button onClick={() => setChecked(new Set())}>Clear selection</button></div>}
        {(page.files.length > 0 || page.folders.length > 0) && <div className="storage-section-heading"><h2>Files</h2><span>{page.files.length}{page.has_more ? '+' : ''} {page.files.length === 1 && !page.has_more ? 'file' : 'files'}</span></div>}
        {page.files.length > 0 && <div className={`storage-file-collection storage-${layout}`}>
          {layout === 'list' && <div className="storage-list-heading"><span>Name</span><span>Size</span><span>Uploaded</span><span>Access</span><span /></div>}
          {page.files.map(file => <article key={file.file_id} className={`storage-file${checked.has(file.file_id) ? ' selected' : ''}`}>
            <div className={`storage-file-visual storage-kind-${file.mime_type.split('/')[0]}`}><button className="storage-file-open" aria-label={`Open details for ${file.display_name || file.original_filename}`} onClick={() => setSelected(file)}><FileTypeIcon mime={file.mime_type} /><span>{file.original_filename.split('.').pop()?.slice(0, 7).toUpperCase()}</span></button><label className="storage-select-file"><input type="checkbox" aria-label={`Select ${file.display_name || file.original_filename}`} checked={checked.has(file.file_id)} onChange={() => toggle(file.file_id)} /></label><button className={`storage-star${file.starred ? ' starred' : ''}`} aria-label={`${file.starred ? 'Unstar' : 'Star'} ${file.display_name || file.original_filename}`} aria-pressed={Boolean(file.starred)} disabled={busy} onClick={() => void star(file)}><Star size={16} fill={file.starred ? 'currentColor' : 'none'} /></button></div>
            <button className="storage-file-name" title={file.display_name || file.original_filename} onClick={() => setSelected(file)}>{file.display_name || file.original_filename}</button><span className="storage-file-size">{formatBytes(file.size_bytes)}</span><span className="storage-file-date">{formatDate(file.created_at)}</span><span className="storage-file-access">{file.is_public ? file.public_expires_at && Date.parse(file.public_expires_at) <= Date.now() ? 'Link expired' : 'Link shared' : 'Private'}</span><button className="storage-file-more storage-icon-button" aria-label={`Details and actions for ${file.display_name || file.original_filename}`} onClick={() => setSelected(file)}><MoreVertical size={18} /></button>
          </article>)}
        </div>}
        {!page.files.length && (!page.folders.length || emptySearch) && !error && <div className="storage-empty"><Folder size={56} strokeWidth={1.2} /><h2>{emptySearch ? 'No matching files' : folder ? 'This folder is empty' : 'A little space for everything'}</h2><p>{emptySearch ? 'Try another search or filter.' : 'Drop your files here, or upload from your device.'}</p>{emptySearch ? <button className="btn-ghost" onClick={() => setSearch(folder ? { folder } : {})}>Clear filters</button> : <span className="storage-empty-actions"><button className="btn-primary" onClick={() => fileInput.current?.click()}><Upload size={16} />Upload files</button><button className="btn-ghost" onClick={() => window.dispatchEvent(new CustomEvent('telestore:upload-folder'))}><FolderUp size={16} />Upload folder</button></span>}</div>}
        {page.folders_next_cursor && <button className="btn-ghost storage-load-more" disabled={loadingMore} onClick={() => void loadMore('folders')}>Load more folders</button>}
        {page.has_more && page.next_cursor && <button className="btn-ghost storage-load-more" disabled={loadingMore} onClick={() => void loadMore()}>{loadingMore ? 'Loading…' : 'Load more files'}</button>}
      </>}
      <footer className="storage-page-footer"><span>Drop files anywhere to upload</span><Link to="/files/trash/">Open recycle bin<ChevronRight size={13} /></Link></footer>
      {dragging && <div className="storage-drop-overlay"><Upload size={40} /><strong>Drop files to upload</strong></div>}
      {selected && <FileInspector key={selected.file_id} file={selected} onClose={() => setSelected(null)} onChanged={reload} onDelete={trash} />}
      <dialog className="storage-folder-dialog" ref={folderDialog} aria-labelledby="folder-dialog-title"><form onSubmit={event => { event.preventDefault(); void saveFolder(); }}><div className="storage-inspector-header"><h2 id="folder-dialog-title">{folderEdit ? 'Rename folder' : 'New folder'}</h2><button type="button" className="storage-icon-button" aria-label="Close folder dialog" onClick={() => folderDialog.current?.close()}><X size={20} /></button></div><label htmlFor="new-folder-name">Folder name</label><input id="new-folder-name" autoFocus maxLength={255} value={folderName} onChange={event => setFolderName(event.target.value)} disabled={folderBusy} />{folderError && <p role="alert" className="storage-error">{folderError}</p>}<div className="storage-detail-actions"><button type="button" className="btn-ghost" onClick={() => folderDialog.current?.close()}>Cancel</button><button className="btn-primary" disabled={folderBusy || !folderName.trim()}>{folderBusy ? 'Saving…' : folderEdit ? 'Save name' : 'Create folder'}</button></div></form></dialog>
    </section>
  </DashboardLayout>;
}
