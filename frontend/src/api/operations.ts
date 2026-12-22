import { apiRequest } from '../lib/api';

export type OpsMetric = { value: number | null; unit: string; status: string };
export type OpsMeta = { observed_at: string; coverage_start: string | null; interval: { from: string; to: string; days: number; timezone: string } };
export type OpsOverview = OpsMeta & { metrics: Record<string, OpsMetric>; jobs: Record<string, number> };
export type OpsService = { name: string; status: string; detail: string; observed_at: string | null };
export type OpsServices = OpsMeta & { services: OpsService[]; controls: unknown[] };
export type OpsAccount = { id: number; username: string; email: string; role: string; is_active: boolean; date_joined: string; last_activity_at: string | null; stored_files: number; stored_bytes: number };
export type OpsUsers = OpsMeta & { total: number; page: number; page_size: number; results: OpsAccount[] };
export type OpsIncident = { id: number; code: string; severity: string; occurrences: number; last_seen_at: string; delivered_at: string | null };
export type OpsIncidents = OpsMeta & { results: OpsIncident[] };
export type OpsSeries = OpsMeta & { metric: string; buckets: { date: string; value: number | null; status: string; partial: boolean }[] };
export type OpsFailedJob = { id: number; filename: string; size_bytes: number; phase: string; state_version: number; reason_code: string; retry_available: boolean; retry_blocker: string | null; updated_at: string };
export type OpsFailedUploads = OpsMeta & { results: OpsFailedJob[] };
export type OpsCommand = { id: string; job_id: number; expected_version: number; reason: string; status: string; expires_at: string; result: { dispatch?: string } };
export type OpsParkedPart = { id: number; upload_id: string; filename: string; part_number: number; part_count: number; size_bytes: number; attempts: number; reason_code: string; state_version: number; retry_available: boolean; retry_blocker: string | null; updated_at: string };
export type OpsParkedParts = OpsMeta & { results: OpsParkedPart[] };
export type OpsPartCommand = Omit<OpsCommand, 'job_id'> & { job_id: null; part_id: number; part_number: number };

export const operations = {
  overview: (days: number, signal?: AbortSignal) => apiRequest<OpsOverview>(`/api/v1/ops/analytics/overview/?days=${days}`, { signal }),
  services: (signal?: AbortSignal) => apiRequest<OpsServices>('/api/v1/ops/services/', { signal }),
  incidents: (signal?: AbortSignal) => apiRequest<OpsIncidents>('/api/v1/ops/incidents/', { signal }),
  users: (page: number, q: string, signal?: AbortSignal) => apiRequest<OpsUsers>(`/api/v1/ops/users/?page=${page}&q=${encodeURIComponent(q)}`, { signal }),
  series: (days: number, metric: string, signal?: AbortSignal) => apiRequest<OpsSeries>(`/api/v1/ops/analytics/timeseries/?days=${days}&metric=${encodeURIComponent(metric)}`, { signal }),
  failedUploads: (signal?: AbortSignal) => apiRequest<OpsFailedUploads>('/api/v1/ops/uploads/failed/', { signal }),
  retryPreview: (job: OpsFailedJob, reason: string) => apiRequest<{ command: OpsCommand; effect: string }>('/api/v1/ops/commands/retry/preview/', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ job_id: job.id, state_version: job.state_version, reason })
  }),
  retryExecute: (previewId: string, idempotencyKey: string) => apiRequest<{ command: OpsCommand }>('/api/v1/ops/commands/retry/execute/', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ preview_id: previewId, idempotency_key: idempotencyKey })
  }),
  parkedParts: (signal?: AbortSignal) => apiRequest<OpsParkedParts>('/api/v1/ops/uploads/parked-parts/', { signal }),
  partRetryPreview: (part: OpsParkedPart, reason: string) => apiRequest<{ command: OpsPartCommand; effect: string }>('/api/v1/ops/commands/retry-part/preview/', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ part_id: part.id, state_version: part.state_version, reason })
  }),
  partRetryExecute: (previewId: string, idempotencyKey: string) => apiRequest<{ command: OpsPartCommand }>('/api/v1/ops/commands/retry-part/execute/', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ preview_id: previewId, idempotency_key: idempotencyKey })
  })
};
