export type ValidationErrors = Record<string, string | string[] | undefined>;

export type SessionUser = {
  email?: string;
  name?: string;
  full_name?: string;
  is_superuser?: boolean;
};

export type SessionResponse = {
  authenticated: boolean;
  user: SessionUser | null;
  upload_max_file_bytes?: number;
  upload_dedup_check?: boolean;
  upload_split?: { enabled: boolean; part_size: number; part_window: number; quota_bytes: number | null };
  preferences?: {
    theme: 'light' | 'dark' | 'system';
    reduced_motion: boolean;
    email_notifications: boolean;
  };
};

export type ApiKeyId = string | number;

export type ApiKeyRecord = {
  id: ApiKeyId;
  name: string;
  created_at: string;
  last_used: string | null;
  masked_key: string;
  prefix?: string;
  last_four?: string;
};

export type ApiKeysResponse = {
  api_keys: ApiKeyRecord[];
};

export type GenerateApiKeyResponse = {
  id?: ApiKeyId;
  name: string;
  created_at: string;
  key: string;
  masked_key?: string;
  prefix?: string;
  last_four?: string;
};

export type UploadResponse = {
  status: 'success' | 'pending' | 'processing' | 'failed';
  operation_id?: string;
  phase?:
    | 'receiving'
    | 'validating'
    | 'queued'
    | 'transferring'
    | 'confirming'
    | 'reconciling'
    | 'retry_wait'
    | 'review_required'
    | 'failed'
    | 'completed';
  state_version?: number;
  reason_code?: string | null;
  phase_started_at?: string | null;
  next_eligible_at?: string | null;
  requires_review?: boolean;
  retry_allowed?: boolean;
  next_poll_after_seconds?: number;
  task_id?: string;
  upload_id?: number;
  message?: string;
  error?: string;
  is_stuck?: boolean;
  stuck_reason?: string;
  stuck_detail?: string;
  celery_status?: string;
  celery_error?: string;
  fallback_mode?: string;
  file_id?: string;
  view_url?: string;
  download_url?: string;
  upload_method?: string;
  original_filename?: string;
  mime_type?: string;
  size_bytes?: number;
  created_at?: string;
  api_key_masked?: string;
  api_key_name?: string;
  is_public?: boolean;
  public_expires_at?: string | null;
  share_view_url?: string | null;
  share_download_url?: string | null;
};

export type ShareResponse = {
  status: 'success';
  file_id: string;
  is_public: boolean;
  public_expires_at: string | null;
  share_view_url: string | null;
  share_download_url: string | null;
};

export type UploadedFileItem = {
  file_id: string;
  original_filename: string;
  mime_type: string;
  size_bytes: number;
  created_at: string;
  upload_method?: string;
  api_key_masked?: string;
  api_key_name?: string;
  view_url: string;
  download_url: string;
  is_public: boolean;
  public_expires_at: string | null;
  share_view_url: string | null;
  share_download_url: string | null;
};

export type UploadedFilesResponse = {
  files: UploadedFileItem[];
};

export type SettingsProfile = {
  full_name: string;
  email: string;
};

export type SettingsPreferences = {
  theme: 'light' | 'dark' | 'system';
  email_notifications: boolean;
  reduced_motion: boolean;
};

export type SettingsSession = {
  session_key: string;
  is_current: boolean;
  expires_at: string;
  label: string;
};

export type SettingsPayload = {
  profile: SettingsProfile;
  preferences: SettingsPreferences;
  sessions: SettingsSession[];
  login_history: Array<unknown>;
};
