import { useEffect, useRef, useState } from 'react';
import { operations } from '../api/operations';
import type { OpsParkedPart, OpsPartCommand } from '../api/operations';
import { formatBytes } from '../lib/format';

const reasons: Record<string, string> = {
  telegram_flood_wait: 'Telegram asked to slow down',
  telegram_send_failed: 'Telegram did not accept the part',
  telegram_outcome_unknown: 'Telegram did not confirm the part',
  telegram_size_mismatch: 'Telegram stored the wrong size'
};

function partLabel(part: OpsParkedPart) {
  return `Part ${part.part_number} of ${part.part_count}`;
}

export default function OwnerPartRetryPanel({ refreshToken, onQueued }: { refreshToken: number; onQueued: () => void }) {
  const [parts, setParts] = useState<OpsParkedPart[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState('');
  const [selected, setSelected] = useState<OpsParkedPart | null>(null);
  const [reason, setReason] = useState('');
  const [preview, setPreview] = useState<OpsPartCommand | null>(null);
  const [commandError, setCommandError] = useState('');
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const dialog = useRef<HTMLDialogElement>(null);
  const idempotencyKey = useRef('');

  useEffect(() => {
    const controller = new AbortController();
    setError('');
    setLoaded(false);
    operations.parkedParts(controller.signal).then((value) => setParts(value.results)).catch(() => {
      if (!controller.signal.aborted) setError('Could not load failed file parts.');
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
      const next = await operations.partRetryPreview(selected, reason.trim());
      idempotencyKey.current = crypto.randomUUID();
      setPreview(next.command);
    } catch (failure) {
      setCommandError(failure instanceof Error ? failure.message : 'Could not preview retry.');
    } finally { setBusy(false); }
  }

  async function execute() {
    if (!preview || !selected) return;
    setBusy(true);
    setCommandError('');
    try {
      await operations.partRetryExecute(preview.id, idempotencyKey.current);
      setMessage(`${partLabel(selected)} queued for retry.`);
      setSelected(null);
      onQueued();
    } catch (failure) {
      setCommandError(failure instanceof Error ? failure.message : 'Could not queue retry.');
    } finally { setBusy(false); }
  }

  return <section className="owner-panel"><div className="owner-section-title"><h2>Failed file parts</h2><span>Latest 25</span></div>
    {message && <p role="status">{message}</p>}
    {error ? <p role="alert">{error}</p> : !loaded ? <p>Loading file parts…</p> : parts.length === 0 ? <p>No failed file parts.</p> :
      <div className="owner-table-wrap"><table><thead><tr><th>File</th><th>Size</th><th>Attempts</th><th>Problem</th><th>Retry</th></tr></thead><tbody>
        {parts.map((part) => <tr key={part.id}><td><strong>{part.filename}</strong><small>{partLabel(part)}</small></td><td>{formatBytes(part.size_bytes)}</td>
          <td>{part.attempts}</td><td>{reasons[part.reason_code] ?? 'Transfer failed'}</td>
          <td>{part.retry_available ? <button aria-label={`Review retry: ${part.filename}, ${partLabel(part)}`} onClick={() => { setSelected(part); setReason(''); setPreview(null); setCommandError(''); }}>Review retry</button> : <span>{part.retry_blocker}</span>}</td></tr>)}
      </tbody></table></div>}
    <dialog ref={dialog} className="owner-retry-dialog" aria-labelledby="part-retry-title" onCancel={(event) => { if (busy) event.preventDefault(); else setSelected(null); }}>
      <h2 id="part-retry-title">Retry file part</h2><p>{selected && `${selected.filename} · ${partLabel(selected)}`}</p>
      {commandError && <p role="alert">{commandError}</p>}
      {preview ? <><p>Send this part again. Parts already stored are kept.</p><dl><dt>Reason</dt><dd>{preview.reason}</dd></dl>
        <div className="owner-dialog-actions"><button disabled={busy} onClick={() => setSelected(null)}>Cancel</button>
          <button disabled={busy} onClick={execute}>{busy ? 'Queueing…' : 'Confirm retry'}</button></div></> :
        <form onSubmit={(event) => { event.preventDefault(); void review(); }}><label htmlFor="part-retry-reason">Reason for retry</label>
          <textarea autoFocus id="part-retry-reason" minLength={5} maxLength={200} required value={reason} onChange={(event) => setReason(event.target.value)} />
          <div className="owner-dialog-actions"><button type="button" disabled={busy} onClick={() => setSelected(null)}>Cancel</button>
            <button type="submit" disabled={busy || reason.trim().length < 5}>{busy ? 'Checking…' : 'Review retry'}</button></div></form>}
    </dialog>
  </section>;
}
