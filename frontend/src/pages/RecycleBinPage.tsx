import { useCallback, useEffect, useState } from 'react';
import DashboardLayout from '../components/DashboardLayout';
import ReplicaStatus from '../components/ReplicaStatus';
import { apiRequest } from '../lib/api';
import { formatBytes, formatDate } from '../lib/format';
import { FileText, FileImage, FileArchive, File, RotateCcw, RefreshCw, MoreVertical, Trash2, Search, FolderOpen } from 'lucide-react';
import './recycle-bin.css';

type DeletedFile = {
  file_id: string; original_filename: string; display_name?: string; size_bytes: number;
  recoverable_until: string; owner_can_restore: boolean; purged_at: string | null;
  retained_after_expiry: boolean;
  can_permanently_delete?: boolean;
};
const fileName = (file: DeletedFile) => file.display_name || file.original_filename;

type Page = { files: DeletedFile[]; next_cursor: number | null };

export default function RecycleBinPage() {
  const [files, setFiles] = useState<DeletedFile[]>([]);
  const [cursor, setCursor] = useState<number | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [query, setQuery] = useState('');
  const [notice, setNotice] = useState('');
  const load = useCallback(async (after?: number) => {
    setLoading(true);
    setError('');
    try {
      const page = await apiRequest<Page>(`/files/trash/${after === undefined ? '' : `?after=${after}`}`);
      setFiles(prev => after === undefined ? page.files : [...prev, ...page.files]);
      setCursor(page.next_cursor);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Unable to load recycle bin.');
    } finally {
      setLoading(false);
    }
  }, []);
  useEffect(() => { void load(); }, [load]);

  async function permanentlyDelete(file: DeletedFile) {
    if (!window.confirm(`Permanently delete "${fileName(file)}" and its tracked Telegram copies? This cannot be undone. Audit records and independent database archives remain.`)) return;
    setBusy(file.file_id);
    setError('');
    setNotice('');
    try {
      await apiRequest(`/files/purge/${encodeURIComponent(file.file_id)}/`, { method: 'DELETE' });
      setFiles(prev => prev.filter(item => item.file_id !== file.file_id));
      setNotice(`${fileName(file)} permanently deleted.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Deletion could not be confirmed. Retry or contact an administrator.');
    } finally { setBusy(null); }
  }

  async function restore(file: DeletedFile) {
    setBusy(file.file_id);
    setError('');
    try {
      await apiRequest(`/files/restore/${encodeURIComponent(file.file_id)}/`, { method: 'POST' });
      setFiles(prev => prev.filter(item => item.file_id !== file.file_id));
      setNotice(`${fileName(file)} restored privately.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Restoration failed.');
    } finally { setBusy(null); }
  }

  const visible = files.filter(file => fileName(file).toLowerCase().includes(query.toLowerCase()));
  return <DashboardLayout>
    <section className="recycle">
    <header className="recycle-header"><div><h1>Recycle Bin</h1><p>Deleted files and recovery</p></div>
      <button className="recycle-icon" type="button" aria-label="Refresh recycle bin" title="Refresh recycle bin" disabled={loading || busy !== null} onClick={() => void load()}><RefreshCw size={18} /></button>
    </header>
    <div className="recycle-toolbar"><span>{files.length}{cursor !== null ? '+' : ''} items</span>
      <label className="recycle-search"><Search size={17} /><input aria-label="Search loaded deleted files" placeholder="Search loaded files" value={query} onChange={event => setQuery(event.target.value)} /></label>
    </div>
    {error && <p className="recycle-error" role="alert">{error}</p>}
    {notice && <p className="recycle-notice" role="status">{notice}</p>}
    {loading && <p role="status">Loading deleted files...</p>}
    {!loading && !error && files.length === 0 && <div className="recycle-empty"><Trash2 size={60} strokeWidth={1.2} /><h2>Your recycle bin is empty</h2><p>No deleted files.</p><a href="/files/uploaded/"><FolderOpen size={17} /> Back to files</a></div>}
    {!loading && files.length > 0 && visible.length === 0 && <div className="recycle-empty"><Search size={36} /><h2>No matching files</h2><button onClick={() => setQuery('')}>Clear search</button></div>}
    <ul className="recycle-grid" aria-label="Deleted files">{visible.map(file => {
      const extension = fileName(file).split('.').pop()?.toLowerCase() || '';
      const kind = /^(png|jpg|jpeg|gif|webp|svg)$/.test(extension) ? 'image' : /^(zip|rar|7z|tar|gz)$/.test(extension) ? 'archive' : /^(pdf|txt|doc|docx|md)$/.test(extension) ? 'document' : 'other';
      const Icon = kind === 'image' ? FileImage : kind === 'archive' ? FileArchive : kind === 'document' ? FileText : File;
      return <li className="recycle-file" key={file.file_id}>
        <details className="recycle-menu"><summary aria-label={`Actions for ${fileName(file)}`} title="File actions"><MoreVertical size={19} /></summary>
          <div className="recycle-menu-content"><button disabled={!file.owner_can_restore || !!file.purged_at || busy !== null} onClick={() => void restore(file)}><RotateCcw size={16} /> Restore file</button>
            <button disabled={!file.can_permanently_delete || busy !== null} onClick={() => void permanentlyDelete(file)} title={file.can_permanently_delete ? 'Erase file contents permanently' : 'Recovery window or retention policy prevents permanent deletion'}><Trash2 size={16} /> Permanently delete</button>
            <p>{file.can_permanently_delete ? 'Cannot be undone. Audit records remain.' : 'Permanent deletion is blocked by the recovery window or retention policy.'}</p>
            <ReplicaStatus fileId={file.file_id} />
          </div>
        </details>
        <div className={`recycle-file-icon ${kind}`}><Icon size={66} strokeWidth={1.25} /><span>{extension.slice(0, 8) || 'FILE'}</span></div>
        <h2 title={fileName(file)}>{fileName(file)}</h2>
        <p className="recycle-size">{formatBytes(file.size_bytes)}</p>
        <p className="recycle-deadline">{file.purged_at ? 'Content erased' : file.owner_can_restore ? `Recover by ${formatDate(file.recoverable_until)}` : 'Administrator restore only'}</p>
        <button className="recycle-restore" disabled={!file.owner_can_restore || !!file.purged_at || busy !== null} onClick={() => void restore(file)}><RotateCcw size={15} />{busy === file.file_id ? 'Restoring...' : 'Restore'}</button>
      </li>;
    })}</ul>
    {cursor !== null && <button className="recycle-more" type="button" disabled={loading || busy !== null} onClick={() => void load(cursor)}>Load more</button>}
    </section>
  </DashboardLayout>;
}
