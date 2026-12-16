import { useCallback, useEffect, useRef, useState } from 'react';
import type { FormEvent, MouseEvent } from 'react';
import DashboardLayout from '../components/DashboardLayout';
import { apiRequest } from '../lib/api';
import { formatDate, formatRelative } from '../lib/format';
import { applyAnimatedEntrance, setCopiedState } from '../lib/ui';
import { useToast } from '../lib/auth';
import type { ApiKeyId, ApiKeyRecord, ApiKeysResponse, GenerateApiKeyResponse } from '../lib/types';

export default function ApiKeysPage() {
  const [keys, setKeys] = useState<ApiKeyRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const [newKey, setNewKey] = useState('');
  const [keyName, setKeyName] = useState('');
  const [bannerVisible, setBannerVisible] = useState(false);
  const [deletingIds, setDeletingIds] = useState<ApiKeyId[]>([]);
  const [generating, setGenerating] = useState(false);
  const generatingRef = useRef(false);
  const revealedIdRef = useRef<ApiKeyId | null>(null);
  const { addToast } = useToast();

  const loadKeys = useCallback(async () => {
    setLoading(true);
    try {
      const payload = await apiRequest<ApiKeysResponse>('/api-keys/json/');
      setKeys(payload.api_keys || []);
      setLoadError(false);
    } catch {
      setLoadError(true);
    } finally {
      setLoading(false);
      window.setTimeout(() => applyAnimatedEntrance(), 0);
    }
  }, []);

  useEffect(() => {
    void loadKeys();
  }, [loadKeys]);

  function dismissKey() {
    setBannerVisible(false);
    setNewKey('');
    revealedIdRef.current = null;
  }

  async function onGenerate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (generatingRef.current) return;

    const normalizedName = keyName.trim();
    if (normalizedName.length > 100) {
      addToast('Key name must be 100 characters or fewer.', 'error');
      return;
    }
    if (normalizedName && !/^[A-Za-z0-9- ]+$/.test(normalizedName)) {
      addToast('Key name can only contain letters, numbers, spaces, and hyphens.', 'error');
      return;
    }

    const body = new FormData();
    body.append('keyName', normalizedName);
    generatingRef.current = true;
    setGenerating(true);
    dismissKey();

    try {
      const payload = await apiRequest<GenerateApiKeyResponse>('/api-key/generate/', {
        method: 'POST',
        body,
        headers: {
          'X-Requested-With': 'XMLHttpRequest',
        },
      });

      revealedIdRef.current = payload.id ?? null;
      setKeys((prev) => [
        {
          id: payload.id || `new-${Date.now()}`,
          name: payload.name,
          created_at: payload.created_at,
          last_used: null,
          masked_key: payload.masked_key || `sk-${'*'.repeat(24)}${payload.key.slice(-4)}`,
          prefix: payload.prefix,
          last_four: payload.last_four,
        },
        ...prev,
      ]);
      setNewKey(payload.key);
      setBannerVisible(true);
      setKeyName('');
      window.setTimeout(() => applyAnimatedEntrance(), 0);
    } catch {
      addToast('Unable to generate API key.', 'error');
    } finally {
      generatingRef.current = false;
      setGenerating(false);
    }
  }

  async function onDelete(keyId: ApiKeyId) {
    if (deletingIds.includes(keyId)) {
      return;
    }

    const confirmed = window.confirm('Delete this API key?');
    if (!confirmed) {
      return;
    }

    setDeletingIds((prev) => [...prev, keyId]);

    const body = new FormData();
    body.append('key_id', String(keyId));

    try {
      const result = await apiRequest<{ status: string }>('/api-key/delete/', {
        method: 'POST',
        body,
        headers: {
          'X-Requested-With': 'XMLHttpRequest',
        },
      });
      if (result?.status !== 'success') throw new Error('Key revocation was not confirmed.');
      setKeys((prev) => prev.filter((item) => item.id !== keyId));
      if (revealedIdRef.current === keyId) dismissKey();
    } catch {
      addToast('Unable to delete API key.', 'error');
    } finally {
      setDeletingIds((prev) => prev.filter((id) => id !== keyId));
    }
  }

  async function copyValue(event: MouseEvent<HTMLButtonElement>, value: string) {
    const button = event.currentTarget;
    try {
      await navigator.clipboard.writeText(value);
      setCopiedState(button, 'Copy');
    } catch {
      addToast('Unable to copy key to clipboard.', 'error');
    }
  }

  if (loading && keys.length === 0 && !loadError) {
    return (
      <DashboardLayout>
        <div className="page-skeleton" aria-busy="true" aria-live="polite">
          <div className="dash-header">
            <div className="skeleton-line skeleton-sm"></div>
            <div className="skeleton-line skeleton-xl"></div>
            <div className="skeleton-line skeleton-md"></div>
          </div>
          <div className="dash-divider"></div>
          <div className="skeleton-form-row">
            <div className="skeleton-line skeleton-input"></div>
            <div className="skeleton-line skeleton-button"></div>
          </div>
          <div className="keys-list">
            <div className="skeleton-card"></div>
            <div className="skeleton-card"></div>
            <div className="skeleton-card"></div>
          </div>
        </div>
      </DashboardLayout>
    );
  }

  return (
    <DashboardLayout>
      <div className="dash-header animate">
        <p className="dash-eyebrow">Authentication</p>
        <h1>API Keys</h1>
        <p>Connect your server application to TeleStore.</p>
      </div>
      <div className="dash-divider"></div>

      {bannerVisible && (
        <div
          className="key-banner animate"
          id="newKeyBanner"
          role="region"
          aria-label="New API key"
        >
          <div className="key-banner-label">
            <span className="pulse-dot"></span>
            Copy your key. It is shown only once.
          </div>
          <div className="key-banner-row">
            <span className="key-value" id="newKeyValue">
              {newKey}
            </span>
            <button className="copy-btn" onClick={(event) => copyValue(event, newKey)}>
              Copy
            </button>
            <button className="copy-btn" type="button" onClick={dismissKey}>
              Done
            </button>
          </div>
        </div>
      )}

      <form className="generate-form animate" onSubmit={onGenerate}>
        <label className="sr-only" htmlFor="keyNameInput">
          Key name
        </label>
        <input
          className="form-input"
          id="keyNameInput"
          type="text"
          name="keyName"
          placeholder="Key name (optional)"
          value={keyName}
          onChange={(event) => setKeyName(event.target.value)}
        />
        <button className="btn-primary" type="submit" disabled={generating}>
          {generating ? 'Creating…' : 'Create key'}
        </button>
      </form>
      <div className="generate-hint animate">Use keys in your server environment.</div>

      <div className="keys-list">
        {loadError && (
          <div className="empty-state" role="alert">
            <p>Unable to load API keys.</p>
            <button
              className="btn-secondary"
              type="button"
              disabled={loading}
              onClick={() => void loadKeys()}
            >
              {loading ? 'Loading…' : 'Retry'}
            </button>
          </div>
        )}
        {keys.length === 0 && !loadError && !loading ? (
          <div className="empty-state animate">
            <div className="empty-icon">⊞</div>
            <div className="empty-title">No API keys yet.</div>
            <div className="empty-desc">Generate your first key above.</div>
          </div>
        ) : null}

        {keys.map((key) => (
          <div
            className={`key-card animate${deletingIds.includes(key.id) ? ' removing' : ''}`}
            key={key.id}
          >
            <div className="key-card-top">
              <span className="key-name">{key.name || 'Unnamed Key'}</span>
              <span className="key-date">{formatDate(key.created_at)}</span>
            </div>
            <div className="key-card-mid">
              <span className="key-masked">{key.masked_key}</span>
            </div>
            <div className="key-card-bottom">
              <div className="key-meta">
                <span className={`key-meta-dot${key.last_used ? ' active' : ''}`}></span>
                {formatRelative(key.last_used)}
              </div>
              <button
                type="button"
                className="delete-btn"
                disabled={deletingIds.includes(key.id)}
                onClick={() => onDelete(key.id)}
              >
                {deletingIds.includes(key.id) ? 'Deleting...' : 'Delete'}
              </button>
            </div>
          </div>
        ))}
      </div>
    </DashboardLayout>
  );
}
