import { useEffect, useRef, useState } from 'react';
import { Check, ChevronDown, ChevronUp, Pause, Play, RotateCw, X } from 'lucide-react';
import {
  clearFinished,
  discardUnfinished,
  dismissTransfer,
  pauseAll,
  pauseTransfer,
  queueFiles,
  queueFolder,
  resumeAll,
  retryTransfer,
  summarize,
  useTransfers,
  type Transfer,
} from '../store/transferStore';
import { entriesFromFileList } from '../lib/folderUpload';
import { formatBytes, formatEta, formatSpeed } from '../lib/format';
import '../storage.css';

const STATE_LABELS: Record<Transfer['status'], string> = {
  queued: 'Queued',
  uploading: 'Uploading',
  processing: 'Uploaded',
  success: 'Done',
  failed: 'Failed',
  paused: 'Paused',
  review: 'Needs review',
};

function stateLabel(item: Transfer) {
  if (item.status === 'queued' && item.taskId) return 'Uploaded';
  return STATE_LABELS[item.status];
}

function detail(item: Transfer) {
  if (item.status === 'uploading') {
    const sent = item.sentBytes ?? (item.progress / 100) * item.size;
    return [`${formatBytes(Math.round(sent))} of ${formatBytes(item.size)}`, formatSpeed(item.speed), formatEta(item.eta)].filter(Boolean).join(' · ');
  }
  if (item.taskId && (item.status === 'processing' || item.status === 'queued')) return `${formatBytes(item.size)} · saving to storage…`;
  const label = stateLabel(item);
  return item.message && item.message !== label ? `${formatBytes(item.size)} · ${item.message}` : formatBytes(item.size);
}

function currentFolder() {
  if (!window.location.pathname.startsWith('/files/uploaded')) return null;
  const folder = new URLSearchParams(window.location.search).get('folder');
  return folder && folder !== 'root' ? folder : null;
}

export default function UploadTray() {
  const transfers = useTransfers(state => state.transfers);
  const unfinished = useTransfers(state => state.unfinished);
  const [collapsed, setCollapsed] = useState(false);
  const [folderError, setFolderError] = useState('');
  const picker = useRef<HTMLInputElement>(null);
  const folderPicker = useRef<HTMLInputElement>(null);
  useEffect(() => {
    const open = () => picker.current?.click();
    const openFolder = () => folderPicker.current?.click();
    window.addEventListener('telestore:upload', open);
    window.addEventListener('telestore:upload-folder', openFolder);
    return () => {
      window.removeEventListener('telestore:upload', open);
      window.removeEventListener('telestore:upload-folder', openFolder);
    };
  }, []);
  useEffect(() => {
    // webkitdirectory is not in React's attribute types.
    folderPicker.current?.setAttribute('webkitdirectory', '');
    folderPicker.current?.setAttribute('directory', '');
  }, []);
  const summary = summarize(transfers);
  const { counts } = summary;
  const moving = counts.uploading + counts.queued + counts.processing;
  const saving = counts.processing + transfers.filter(item => item.status === 'queued' && item.taskId).length;
  const sendingCount = moving - saving;
  const announcement = [
    sendingCount ? `${sendingCount} uploading` : '',
    saving ? `${saving} saving to storage` : '',
    counts.success ? `${counts.success} done` : '',
    counts.failed ? `${counts.failed} failed` : '',
    counts.paused ? `${counts.paused} paused` : '',
  ]
    .filter(Boolean)
    .join(', ');
  const headline = sendingCount
    ? `Uploading ${sendingCount} ${sendingCount === 1 ? 'file' : 'files'} · ${summary.percent}%`
    : saving
      ? `Saving ${saving} ${saving === 1 ? 'file' : 'files'} to storage`
      : 'Your uploads';
  const rate = [formatSpeed(summary.speed), sendingCount ? formatEta(summary.eta) : ''].filter(Boolean).join(' · ');
  const show = transfers.length > 0 || unfinished.length > 0;

  return (
    <>
      <input
        ref={picker}
        type="file"
        hidden
        multiple
        aria-label="Upload files from your device"
        onChange={event => {
          if (event.target.files) queueFiles(event.target.files, currentFolder());
          event.target.value = '';
        }}
      />
      <input
        ref={folderPicker}
        type="file"
        hidden
        multiple
        aria-label="Upload a folder from your device"
        onChange={event => {
          const files = event.target.files ? Array.from(event.target.files) : [];
          event.target.value = '';
          setFolderError('');
          queueFolder(entriesFromFileList(files), currentFolder()).catch(error =>
            setFolderError(error instanceof Error ? error.message : 'Unable to create folders for this upload.')
          );
        }}
      />
      {show && (
        <section className="storage-upload-tray" aria-label="File uploads">
          <span className="sr-only" aria-live="polite">
            {announcement || 'No uploads in progress'}
          </span>
          <button className="storage-tray-header" onClick={() => setCollapsed(!collapsed)} aria-expanded={!collapsed}>
            <span className="storage-tray-title">
              <strong>{headline}</strong>
              {rate && <small>{rate}</small>}
            </span>
            {collapsed ? <ChevronUp size={18} /> : <ChevronDown size={18} />}
          </button>
          {!collapsed && (
            <>
              {sendingCount > 0 && <progress className="storage-tray-total" aria-label="Total upload progress" value={summary.percent} max={100} />}
              {(transfers.length > 0 || folderError) && (
                <div className="storage-tray-actions">
                  {moving > 0 && (
                    <button onClick={pauseAll}>
                      <Pause size={14} />
                      Pause all
                    </button>
                  )}
                  {counts.paused > 0 && (
                    <button onClick={resumeAll}>
                      <Play size={14} />
                      Resume all
                    </button>
                  )}
                  {counts.success > 0 && <button onClick={clearFinished}>Clear finished</button>}
                </div>
              )}
              {folderError && (
                <p className="storage-tray-note" role="alert">
                  {folderError}
                </p>
              )}
              {unfinished.length > 0 && (
                <div className="storage-tray-unfinished">
                  <p>
                    You have {unfinished.length} unfinished {unfinished.length === 1 ? 'upload' : 'uploads'}. Choose the same{' '}
                    {unfinished.length === 1 ? 'file' : 'files'} to continue where you left off.
                  </p>
                  <ul aria-label="Unfinished uploads">
                    {unfinished.map(item => (
                      <li key={item.upload_id}>
                        <span title={item.filename}>
                          {item.filename} · {formatBytes(item.received_bytes)} of {formatBytes(item.size_bytes)}
                        </span>
                        <button aria-label={`Discard unfinished upload ${item.filename}`} onClick={() => void discardUnfinished(item.upload_id).catch(() => undefined)}>
                          <X size={14} />
                        </button>
                      </li>
                    ))}
                  </ul>
                  <button className="storage-tray-choose" onClick={() => picker.current?.click()}>
                    Choose files to resume
                  </button>
                </div>
              )}
              <ul>
                {transfers.map(item => (
                  <li key={item.id}>
                    <div className="storage-transfer-name">
                      <span title={item.path || item.name}>{item.path || item.name}</span>
                      {item.status === 'success' && <Check size={16} aria-hidden="true" />}
                    </div>
                    <div className="storage-transfer-meta">
                      <span>
                        <strong className={`storage-transfer-state storage-state-${item.status}`}>{stateLabel(item)}</strong> · {detail(item)}
                      </span>
                      {['uploading', 'queued', 'processing'].includes(item.status) ? (
                        <button aria-label={`Pause ${item.name}`} onClick={() => pauseTransfer(item.id)}>
                          <Pause size={15} />
                        </button>
                      ) : (
                        <>
                          {item.status !== 'success' && (
                            <button aria-label={`${item.taskId ? 'Check status of' : item.status === 'paused' ? 'Resume' : 'Retry'} ${item.name}`} onClick={() => retryTransfer(item.id)}>
                              {item.status === 'paused' && !item.taskId ? <Play size={15} /> : <RotateCw size={15} />}
                            </button>
                          )}
                          <button aria-label={`Dismiss ${item.name}`} onClick={() => dismissTransfer(item.id)}>
                            <X size={15} />
                          </button>
                        </>
                      )}
                    </div>
                    <progress
                      aria-label={`${item.name}: ${item.status === 'processing' || item.taskId ? 'uploaded, saving to storage' : 'transfer progress'}`}
                      value={item.progress}
                      max={100}
                    />
                  </li>
                ))}
              </ul>
            </>
          )}
        </section>
      )}
    </>
  );
}
