import { useEffect, useState } from 'react';
import DashboardLayout from '../components/DashboardLayout';
import { operations } from '../api/operations';
import type { OpsOverview, OpsServices, OpsUsers, OpsIncidents, OpsSeries, OpsMetric } from '../api/operations';
import type { ApiRequestError } from '../lib/api';
import { formatBytes } from '../lib/format';
import OwnerBackupPanel from './OwnerBackupPanel';
import './operations.css';
import OwnerRetryPanel from './OwnerRetryPanel';
import OwnerPartRetryPanel from './OwnerPartRetryPanel';

function displayMetric(metric?: OpsMetric) {
  if (!metric || metric.value === null) return '—';
  return metric.unit === 'bytes' ? formatBytes(metric.value) : `${metric.value.toLocaleString()}${metric.unit === 'milliseconds' ? ' ms' : ''}`;
}

function date(value: string | null) {
  return value ? new Date(value).toLocaleString() : 'Not collected';
}

export default function OperationsPage() {
  const [days, setDays] = useState(7);
  const [refresh, setRefresh] = useState(0);
  const [overview, setOverview] = useState<OpsOverview | null>(null);
  const [services, setServices] = useState<OpsServices | null>(null);
  const [incidents, setIncidents] = useState<OpsIncidents | null>(null);
  const [series, setSeries] = useState<OpsSeries | null>(null);
  const [users, setUsers] = useState<OpsUsers | null>(null);
  const [page, setPage] = useState(1);
  const [search, setSearch] = useState('');
  const [query, setQuery] = useState('');
  const [error, setError] = useState('');
  const [userError, setUserError] = useState('');
  const [loading, setLoading] = useState(true);
  const [usersLoading, setUsersLoading] = useState(true);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError('');
    Promise.all([operations.overview(days, controller.signal), operations.services(controller.signal),
      operations.incidents(controller.signal), operations.series(days, 'signups', controller.signal)])
      .then(([next, health, alerts, chart]) => { setOverview(next); setServices(health); setIncidents(alerts); setSeries(chart); })
      .catch((reason: ApiRequestError) => {
        if (controller.signal.aborted) return;
        setError(reason.status === 403 ? 'This page is reserved for the project owner.' :
          reason.status === 401 ? 'Sign in to view the owner console.' : 'Could not load platform data. Try again.');
      }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [days, refresh]);

  useEffect(() => {
    const controller = new AbortController();
    setUsersLoading(true);
    setUserError('');
    operations.users(page, query, controller.signal).then(setUsers).catch(() => {
      if (!controller.signal.aborted) setUserError('Could not load accounts.');
    }).finally(() => { if (!controller.signal.aborted) setUsersLoading(false); });
    return () => controller.abort();
  }, [page, query, refresh]);

  const cards = [
    ['customer_accounts', 'Customers'], ['signups', `New signups · ${days}d`],
    ['active_users_1d', 'Active · 24 hours'], ['active_users_7d', 'Active · 7 days'],
    ['active_users_30d', 'Active · 30 days'], ['stored_files', 'Stored files'],
    ['processed_files', `Files processed · ${days}d`], ['processed_bytes', `Bytes processed · ${days}d`]
  ];
  const maxSignups = Math.max(1, ...(series?.buckets.map((bucket) => bucket.value ?? 0) ?? []));

  return <DashboardLayout><div className="owner-console">
    <header className="owner-heading"><div><h1>Platform overview</h1>
      <p>Customers, storage and service health.</p></div>
      <div className="owner-tools"><label>Period <select value={days} onChange={(event) => setDays(Number(event.target.value))}>
        <option value={1}>24 hours</option><option value={7}>7 days</option><option value={30}>30 days</option><option value={90}>90 days</option>
      </select></label><button type="button" onClick={() => setRefresh((value) => value + 1)} disabled={loading}>Refresh</button></div>
    </header>
    {error ? <section role="alert" className="owner-panel owner-error"><h2>Console unavailable</h2><p>{error}</p>
      <button onClick={() => setRefresh((value) => value + 1)}>Try again</button></section> : <>
      <p className="owner-freshness" aria-live="polite">{loading ? 'Loading platform data…' : `Updated ${date(overview?.observed_at ?? null)}`}</p>
      <section className="owner-metrics" aria-label="Platform metrics" aria-busy={loading}>{cards.map(([key, label]) => {
        const item = overview?.metrics[key];
        return <article className="owner-metric" key={key}><h2>{label}</h2><strong>{loading ? '…' : displayMetric(item)}</strong>
          <small>{!loading && (!item || item.value === null) ? 'Not collected' : item?.status === 'partial' ? 'Since collection began' : 'Customer accounts only'}</small></article>;
      })}</section>
      <div className="owner-columns"><section className="owner-panel"><div className="owner-section-title"><h2>New signups</h2><span>UTC · daily</span></div>
        <div className="owner-chart" role="img" aria-label={`Daily new customer signups over ${days} days`}>
          {series?.buckets.map((bucket) => <div className="owner-bar-cell" key={bucket.date} title={`${bucket.date}: ${bucket.value ?? 'Not collected'}${bucket.partial ? ' (partial day)' : ''}`}>
            <span className="owner-bar" style={{ height: `${((bucket.value ?? 0) / maxSignups) * 100}%`, minHeight: bucket.value ? 3 : 0 }} />
          </div>)}
        </div><details className="owner-chart-data"><summary>View chart data</summary><ul>{series?.buckets.map((bucket) =>
          <li key={bucket.date}>{bucket.date}: {bucket.value ?? 'Not collected'}{bucket.partial ? ' · partial day' : ''}</li>)}</ul></details>
      </section><section className="owner-panel"><h2>Storage & uploads</h2><dl className="owner-totals">
        <div><dt>Stored files</dt><dd>{displayMetric(overview?.metrics.stored_files)}</dd></div>
        <div><dt>Stored bytes</dt><dd>{displayMetric(overview?.metrics.stored_bytes)}</dd></div>
        <div><dt>In trash</dt><dd>{displayMetric(overview?.metrics.trash_files)}</dd></div>
        <div><dt>Waiting</dt><dd>{overview?.jobs.pending ?? '—'}</dd></div><div><dt>Processing</dt><dd>{overview?.jobs.processing ?? '—'}</dd></div>
        <div><dt>Failed jobs</dt><dd>{overview?.jobs.failed ?? '—'}</dd></div></dl></section></div>

      <section className="owner-panel"><div className="owner-section-title"><h2>Services</h2><span>Current evidence</span></div>
        <div className="owner-services">{services?.services.map((service) => <article key={service.name}>
          <div><h3>{service.name}</h3><span className={`owner-status status-${service.status}`}>{service.status.replace(/_/g, ' ')}</span></div>
          <p>{service.detail}</p><small>{service.observed_at ? date(service.observed_at) : 'No observation'}</small>
        </article>)}</div></section>

      <section className="owner-panel"><div className="owner-section-title"><h2>Application traffic</h2><span>Last {days} days</span></div>
        <dl className="owner-traffic"><div><dt>Requests</dt><dd>{displayMetric(overview?.metrics.requests)}</dd></div>
          <div><dt>Server errors</dt><dd>{displayMetric(overview?.metrics.server_errors)}</dd></div>
          <div><dt>Mean response time</dt><dd>{displayMetric(overview?.metrics.mean_response_ms)}</dd></div></dl>
        <p className="owner-traffic-note">Response creation time; streaming delivery is measured separately when collection is available.</p>
      </section>

      <section className="owner-panel"><div className="owner-section-title"><h2>Downloads & delivery</h2><span>Last {days} days</span></div>
        <dl className="owner-traffic"><div><dt>Completed downloads</dt><dd>{displayMetric(overview?.metrics.downloads)}</dd></div>
          <div><dt>Server-emitted bytes</dt><dd>{displayMetric(overview?.metrics.server_yielded_bytes)}</dd></div>
          <div><dt>Completed ranges</dt><dd>{displayMetric(overview?.metrics.download_ranges_completed)}</dd></div>
          <div><dt>Aborted streams</dt><dd>{displayMetric(overview?.metrics.streams_aborted)}</dd></div>
          <div><dt>Failed streams</dt><dd>{displayMetric(overview?.metrics.streams_failed)}</dd></div></dl>
        <p className="owner-traffic-note">Completed downloads exclude inline views and range requests. Bytes include partial streams emitted by the application; they do not prove client receipt.</p>
      </section>

      <section className="owner-panel"><div className="owner-section-title"><h2>Accounts</h2><span>{users?.total ?? '—'} total · includes staff</span></div>
        <form className="owner-search" onSubmit={(event) => { event.preventDefault(); setPage(1); setQuery(search.trim()); }}>
          <label className="sr-only" htmlFor="owner-search">Search accounts</label><input id="owner-search" value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search name or email" maxLength={100} />
          <button type="submit">Search</button></form>
        {userError ? <p role="alert">{userError}</p> : <div className="owner-table-wrap" aria-busy={usersLoading}><table>
          <thead><tr><th>Account</th><th>Role</th><th>Joined</th><th>Last activity</th><th>Files</th><th>Storage</th></tr></thead>
          <tbody>{users?.results.map((account) => <tr key={account.id}><td><strong>{account.username}</strong><small>{account.email}</small>{!account.is_active && <small>Inactive</small>}</td>
            <td>{account.role}</td><td>{date(account.date_joined)}</td><td>{date(account.last_activity_at)}</td><td>{account.stored_files}</td><td>{formatBytes(account.stored_bytes)}</td></tr>)}</tbody>
        </table>{!usersLoading && users?.results.length === 0 && <p>No matching accounts.</p>}</div>}
        <div className="owner-pagination"><button disabled={page === 1 || usersLoading} onClick={() => setPage(page - 1)}>Previous</button><span>Page {page}</span>
          <button disabled={!users || page * users.page_size >= users.total || usersLoading} onClick={() => setPage(page + 1)}>Next</button></div>
      </section>

      <section className="owner-panel"><div className="owner-section-title"><h2>Open incidents</h2><span>{incidents?.results.length ?? '—'} shown</span></div>
        <p>Upload failures recorded by workers.</p>
        {incidents?.results.length === 0 ? <p>No open incidents recorded.</p> : <ul className="owner-incidents">{incidents?.results.map((incident) =>
          <li key={incident.id}><strong>{incident.code === 'upload.bot.failed' || incident.code === 'upload.user_session.failed' ? 'Upload failed' : incident.code}</strong><span className={`owner-status status-${incident.severity}`}>{incident.severity}</span>
            <span>{incident.occurrences} occurrences</span><time dateTime={incident.last_seen_at}>{date(incident.last_seen_at)}</time></li>)}</ul>}
      </section>
      <OwnerBackupPanel />
      <OwnerRetryPanel refreshToken={refresh} onQueued={() => setRefresh((value) => value + 1)} />
      <OwnerPartRetryPanel refreshToken={refresh} onQueued={() => setRefresh((value) => value + 1)} />
      <footer className="owner-coverage">Collection began {date(overview?.coverage_start ?? null)}. Live broker/provider probes and client-received egress are not collected yet.</footer>
    </>}
  </div></DashboardLayout>;
}
