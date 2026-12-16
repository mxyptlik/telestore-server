import { useEffect, useRef, useState } from 'react';
import { ChevronDown, ChevronUp, Pause, RotateCw, X, Check } from 'lucide-react';
import { dismissTransfer, pauseTransfer, queueFiles, retryTransfer, useTransfers } from '../store/transferStore';
import { formatBytes } from '../lib/format';
import '../storage.css';

export default function UploadTray() {
  const transfers = useTransfers(state => state.transfers);
  const [collapsed, setCollapsed] = useState(false);
  const picker = useRef<HTMLInputElement>(null);
  useEffect(() => {
    const open = () => picker.current?.click();
    window.addEventListener('telestore:upload', open);
    return () => window.removeEventListener('telestore:upload', open);
  }, []);
  const busy = transfers.filter(item => ['queued', 'uploading', 'processing'].includes(item.status)).length;
  return <><input ref={picker} type="file" hidden multiple aria-label="Upload files from your device" onChange={event => { const folder = window.location.pathname.startsWith('/files/uploaded') ? new URLSearchParams(window.location.search).get('folder') : null; if (event.target.files) queueFiles(event.target.files, folder && folder !== 'root' ? folder : null); event.target.value = ''; }} />{transfers.length > 0 && <section className="storage-upload-tray" aria-label="File uploads">
    <span className="sr-only" aria-live="polite">{busy ? `${busy} files uploading` : 'Upload checks complete'}</span>
    <button className="storage-tray-header" onClick={() => setCollapsed(!collapsed)} aria-expanded={!collapsed}>
      <strong>{busy ? `Uploading ${busy} ${busy === 1 ? 'file' : 'files'}` : 'Your uploads'}</strong>{collapsed ? <ChevronUp size={18} /> : <ChevronDown size={18} />}
    </button>
    {!collapsed && <ul>{transfers.map(item => <li key={item.id}>
      <div className="storage-transfer-name"><span title={item.name}>{item.name}</span>{item.status === 'success' && <Check size={16} />}</div>
      <div className="storage-transfer-meta"><span>{formatBytes(item.size)} · {item.message}</span>
        {['uploading', 'queued', 'processing'].includes(item.status) ? <button aria-label={`Pause ${item.name}`} onClick={() => pauseTransfer(item.id)}><Pause size={15} /></button> : <>
          {item.status !== 'success' && <button aria-label={`${item.taskId ? 'Check status of' : 'Resume'} ${item.name}`} onClick={() => retryTransfer(item.id)}><RotateCw size={15} /></button>}
          <button aria-label={`Dismiss ${item.name}`} onClick={() => dismissTransfer(item.id)}><X size={15} /></button>
        </>}
      </div>
      <progress aria-label={`${item.name}: ${item.status === 'processing' ? 'file received, finishing upload' : 'transfer progress'}`} value={item.progress} max={100} />
    </li>)}</ul>}
  </section>}</>;
}
