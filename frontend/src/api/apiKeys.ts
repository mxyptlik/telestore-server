import { apiRequest } from '../lib/api';
import type { ApiKeyId, ApiKeyRecord, ApiKeysResponse, GenerateApiKeyResponse } from '../lib/types';

export async function fetchApiKeys(): Promise<ApiKeyRecord[]> {
  const payload = await apiRequest<ApiKeysResponse>('/api-keys/json/');
  return payload.api_keys || [];
}

export function generateApiKey(keyName: string): Promise<GenerateApiKeyResponse> {
  const body = new FormData();
  body.append('keyName', keyName);

  return apiRequest<GenerateApiKeyResponse>('/api-key/generate/', {
    method: 'POST',
    body,
    headers: {
      'X-Requested-With': 'XMLHttpRequest'
    }
  });
}

export function deleteApiKey(keyId: ApiKeyId): Promise<{ status: string }> {
  const body = new FormData();
  body.append('key_id', String(keyId));

  return apiRequest<{ status: string }>('/api-key/delete/', {
    method: 'POST',
    body,
    headers: {
      'X-Requested-With': 'XMLHttpRequest'
    }
  });
}
