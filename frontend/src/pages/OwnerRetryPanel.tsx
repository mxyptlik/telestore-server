import { useEffect, useRef, useState } from 'react';
import { operations } from '../api/operations';
import type { OpsCommand, OpsFailedJob } from '../api/operations';
import { formatBytes } from '../lib/format';

export default function OwnerRetryPanel({ refreshToken, onQueued }: { refreshToken: number; onQueued: () => void }) {
  const [jobs, setJobs] = useState<OpsFailedJob[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState('');
  const [selected, setSelected] = useState<OpsFailedJob | null>(null);
  const [reason, setReason] = useState('');
  const [preview, setPreview] = useState<OpsCommand | null>(null);
  const [commandError, setCommandError] = useState('');
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const dialog = useRef<HTMLDialogElement>(null);
  const idempotencyKey = useRef('');

  useEffect(() => {
    const controller = new AbortController();
    setError('');
    setLoaded(false);
    operations.failedUploads(controller.signal).then((value) => setJobs(value.results)).catch(() => {
      if (!controller.signal.aborted) setError('Could not load failed uploads.');
    }).finally(() => { if (!controller.signal.aborted) setLoaded(true); });
    return () => controller.abort();
  }, [refreshToken]);

  useEffect(() => {
    if (selected && !dialog.current?.open) dialog.current?.showModal();
    else if (!selected && dialog.current?.open) dialog.current.close();
  }, [selected]);

  async function review() {
    if (!selected) return;
    setBusy(true);
    setCommandError('');
    try {
      const next = await operations.retryPreview(selected, reason.trim());
      idempotencyKey.current = crypto.randomUUID();
      setPreview(next.command);
    } catch (failure) {
      setCommandError(failure instanceof Error ? failure.message : 'Could not preview retry.');
    } finally { setBusy(false); }
  }

  async function execute() {
    if (!preview) return;
    setBusy(true);
    setCommandError('');
    try {
      await operations.retryExecute(preview.id, idempotencyKey.current);
      setMessage('Retry queued.');
      setSelected(null);
      onQueued();
    } catch (failure) {
      setCommandError(failure instanceof Error ? failure.message : 'Could not queue retry.');
    } finally { setBusy(false); }
  }

  return <section className="owner-panel"><div className="owner-section-title"><h2>Failed uploads</h2><span>Latest 25</span></div>
    {message && <p role="status">{message}</p>}
    {error ? <p role="alert">{error}</p> : !loaded ? <p>Loading uploads…</p> : jobs.length === 0 ? <p>No failed uploads.</p> :
      <div className="owner-table-wrap"><table><thead><tr><th>File</th><th>Size</th><th>Retry</th></tr></thead><tbody>
        {jobs.map((job) => <tr key={job.id}><td><strong>{job.filename}</strong><small>Upload #{job.id}</small></td><td>{formatBytes(job.size_bytes)}</td>
          <td>{job.retry_available ? <button onClick={() => { setSelected(job); setReason(''); setPreview(null); setCommandError(''); }}>Review retry</button> : <span>{job.retry_blocker}</span>}</td></tr>)}
      </tbody></table></div>}
    <dialog ref={dialog} className="owner-retry-dialog" aria-labelledby="retry-title" onCancel={(event) => { if (busy) event.preventDefault(); else setSelected(null); }}>
      <h2 id="retry-title">Retry upload</h2><p>{selected?.filename}</p>
      {commandError && <p role="alert">{commandError}</p>}
      {preview ? <><p>Queue one new attempt for upload #{preview.job_id}.</p><dl><dt>Reason</dt><dd>{preview.reason}</dd></dl>
        <div className="owner-dialog-actions"><button disabled={busy} onClick={() => setSelected(null)}>Cancel</button>
          <button disabled={busy} onClick={execute}>{busy ? 'Queueing…' : 'Confirm retry'}</button></div></> :
        <form onSubmit={(event) => { event.preventDefault(); void review(); }}><label htmlFor="retry-reason">Reason for retry</label>
          <textarea autoFocus id="retry-reason" minLength={5} maxLength={200} required value={reason} onChange={(event) => setReason(event.target.value)} />
          <div className="owner-dialog-actions"><button type="button" disabled={busy} onClick={() => setSelected(null)}>Cancel</button>
            <button type="submit" disabled={busy || reason.trim().length < 5}>{busy ? 'Checking…' : 'Review retry'}</button></div></form>}
    </dialog>
  </section>;
}
