import { useState } from 'react';
import { apiRequest } from '../lib/api';

type Replica = { id: number; generation: number; status: string; verified_at: string | null; suppressed: boolean };

export default function ReplicaStatus({ fileId }: { fileId: string }) {
  const [replicas, setReplicas] = useState<Replica[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function load() {
    setBusy(true);
    setError('');
    try {
      const data = await apiRequest<{ replicas: Replica[] }>(`/files/replicas/${encodeURIComponent(fileId)}/`);
      setReplicas(data.replicas);
    } catch (e) { setError(e instanceof Error ? e.message : 'Unable to load copies.'); }
    finally { setBusy(false); }
  }
  async function remove(id: number) {
    if (!window.confirm('Remove this backup copy? Automatic backup will not recreate it. A verified surviving copy is required.')) return;
    setBusy(true);
    setError('');
    try {
      await apiRequest(`/files/replicas/${encodeURIComponent(fileId)}/${id}/`, { method: 'DELETE' });
      await load();
    } catch (e) { setError(e instanceof Error ? e.message : 'Unable to remove copy.'); }
    finally { setBusy(false); }
  }
  return <div>
    <button type="button" className="btn-ghost" disabled={busy} onClick={() => void load()}>Backup copies</button>
    {error && <p role="alert">{error}</p>}
    {replicas?.length === 0 && <p>No backup copies recorded.</p>}
    {replicas && replicas.length > 0 && <ul>{replicas.map(replica => <li key={replica.id}>
      Copy {replica.id} · Generation {replica.generation} · {replica.status}
      {' '}<button type="button" disabled={busy || replica.status === 'deleted' || replica.status === 'uncertain'}
        onClick={() => void remove(replica.id)}>Remove copy</button>
    </li>)}</ul>}
  </div>;
}
