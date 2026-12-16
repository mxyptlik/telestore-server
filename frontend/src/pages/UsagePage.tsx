import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import DashboardLayout from '../components/DashboardLayout';
import { apiRequest } from '../lib/api';
import { formatBytes, formatDate } from '../lib/format';
import './usage.css';

type Usage = {
  summary: { file_count: number; used_bytes: number; added_today: number; added_week: number; added_month: number };
  daily: Array<{ date: string; count: number }>;
  file_types: Array<{ label: string; count: number }>;
  recent: Array<{ file_id: string; name: string; size_bytes: number; created_at: string; source: string | null }>;
};

export default function UsagePage() {
  const usage = useQuery({ queryKey: ['personal-usage'], queryFn: () => apiRequest<Usage>('/dashboard/usage/json/') });
  const data = usage.data;
  const maximum = Math.max(1, ...(data?.daily.map(day => day.count) || []));
  return <DashboardLayout><section className="usage-page">
    <header><h1>Storage usage</h1><p>Your files, at a glance.</p></header>
    {usage.isPending && <p role="status">Loading usage…</p>}
    {usage.isError && <div role="alert"><p>Unable to load usage.</p><button className="ts-button" onClick={() => void usage.refetch()}>Try again</button></div>}
    {data && <>
      <div className="usage-stats">
        {[['Storage used', formatBytes(data.summary.used_bytes)], ['Files', data.summary.file_count], ['Added today', data.summary.added_today], ['Last 7 days', data.summary.added_week], ['Last 30 days', data.summary.added_month]].map(([label, value]) => <article key={label}><span>{label}</span><strong>{value}</strong></article>)}
      </div>
      <p className="usage-note">Based on files currently in your storage. Trash is excluded. Dates use UTC.</p>
      <div className="usage-panels">
        <article><h2>Files added · last 30 days</h2>
          <div className="usage-chart" role="img" aria-label={`Files added per day: ${data.daily.map(day => `${day.date}: ${day.count}`).join(', ')}`}>
            {data.daily.map(day => <div key={day.date} title={`${day.date}: ${day.count} files`}><span style={{ height: `${day.count / maximum * 100}%` }} /></div>)}
          </div><div className="usage-axis"><span>{data.daily[0]?.date}</span><span>{data.daily[data.daily.length - 1]?.date}</span></div>
        </article>
        <article><h2>File types</h2>{data.file_types.length ? <ul className="usage-types">{data.file_types.map(type => <li key={type.label}><span>{type.label}</span><strong>{type.count}</strong></li>)}</ul> : <p>No files yet.</p>}</article>
      </div>
      <article className="usage-recent"><h2>Recently added</h2>{data.recent.length ? <div className="usage-table"><table><thead><tr><th>File</th><th>Size</th><th>Added</th><th>API key</th></tr></thead><tbody>{data.recent.map(file => <tr key={file.file_id}><td><Link to={`/files/uploaded/?q=${encodeURIComponent(file.name)}`}>{file.name}</Link></td><td>{formatBytes(file.size_bytes)}</td><td>{formatDate(file.created_at)}</td><td>{file.source || '—'}</td></tr>)}</tbody></table></div> : <p>Upload your first file to get started.</p>}</article>
    </>}
  </section></DashboardLayout>;
}
