import { useCallback, useEffect, useState } from 'react';
import { apiRequest } from '../lib/api';

type BackupRun = {
  id: string; created_at: string; finished_at: string | null; status: string;
  succeeded: number; failed: number; skipped: number; needs_attention: boolean;
};
type BackupHistory = { enabled: boolean; active: boolean; runs: BackupRun[] };

export default function OwnerBackupPanel() {
  const [history, setHistory] = useState<BackupHistory | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    try {
      const next = await apiRequest<BackupHistory>('/api/v1/ops/backups/', { signal });
      if (!signal?.aborted) setHistory(next);
    } catch {
      if (!signal?.aborted) setError('Could not load backup history.');
    } finally { if (!signal?.aborted) setLoading(false); }
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [load]);
  useEffect(() => {
    if (!history?.active) return;
    const timer = window.setInterval(() => { void load(); }, 10000);
    return () => window.clearInterval(timer);
  }, [history?.active, load]);

  async function start() {
    setBusy(true); setError(''); setMessage('');
    try {
      await apiRequest('/api/v1/ops/backups/', { method: 'POST' });
      setMessage('Backup queued.');
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Could not start backup.');
    } finally { await load(); setBusy(false); }
  }

  return <section className="owner-panel" aria-labelledby="owner-backups-title">
    <div className="owner-section-title"><h2 id="owner-backups-title">File backups</h2>
      <button type="button" disabled={loading || busy} onClick={() => { setError(''); void load(); }}>Refresh backups</button></div>
    <p>Keep additional copies of stored files.</p>
    {error && <p role="alert">{error}</p>}
    {message && <p role="status">{message}</p>}
    {history && <><button type="button" onClick={() => { void start(); }} disabled={busy || loading || !history.enabled || history.active}>
      {busy ? 'Starting…' : history.active ? 'Backup in progress' : 'Start backup'}</button>
      {!history.enabled && <p>Backups are disabled for this deployment.</p>}
      {history.runs.length ? <div className="owner-table-wrap"><table><thead><tr><th>Started</th><th>Status</th><th>Copied</th><th>Skipped</th><th>Failed</th></tr></thead>
        <tbody>{history.runs.map((run) => <tr key={run.id}><td>{new Date(run.created_at).toLocaleString()}</td>
          <td>{run.status === 'processing' ? 'Running' : run.status === 'pending' ? 'Queued' : run.status === 'success' ? 'Completed' : run.status === 'partial' ? 'Completed with errors' : run.status === 'disabled' ? 'Disabled' : 'Failed'}
            {run.needs_attention && <small>Needs review</small>}</td><td>{run.succeeded}</td><td>{run.skipped}</td><td>{run.failed}</td></tr>)}</tbody></table></div> : <p>No backups yet.</p>}
    </>}
    {!history && loading && <p role="status">Loading backups…</p>}
  </section>;
}
