import { apiRequest } from '../lib/api';
import type {
  SessionResponse,
  SettingsPayload,
  SettingsPreferences,
  SettingsProfile,
  ValidationErrors
} from '../lib/types';

export function fetchSessionStatus(): Promise<SessionResponse> {
  return apiRequest<SessionResponse>('/auth/session/');
}

export function googleAuth(credential: string): Promise<{ status: string; errors?: ValidationErrors }> {
  const body = new FormData();
  body.append('credential', credential);

  return apiRequest<{ status: string; errors?: ValidationErrors }>('/auth/google/json/', {
    method: 'POST',
    body
  });
}

export function fetchSettings(): Promise<SettingsPayload> {
  return apiRequest<SettingsPayload>('/auth/settings/json/');
}

export function updateSettingsProfile(profile: SettingsProfile): Promise<{ profile: SettingsProfile }> {
  const body = new FormData();
  body.append('full_name', profile.full_name);
  body.append('email', profile.email);

  return apiRequest<{ profile: SettingsProfile }>('/auth/settings/profile/', {
    method: 'POST',
    body
  });
}

export function updateSettingsPassword(passwords: {
  current_password: string;
  new_password: string;
  confirm_password: string;
}): Promise<{ status: string; errors?: ValidationErrors }> {
  const body = new FormData();
  body.append('current_password', passwords.current_password);
  body.append('new_password', passwords.new_password);
  body.append('confirm_password', passwords.confirm_password);

  return apiRequest<{ status: string; errors?: ValidationErrors }>('/auth/settings/password/', {
    method: 'POST',
    body
  });
}

export function updateSettingsPreferences(
  preferences: SettingsPreferences
): Promise<{ preferences: SettingsPreferences }> {
  const body = new FormData();
  body.append('theme', preferences.theme);
  body.append('email_notifications', String(preferences.email_notifications));
  body.append('reduced_motion', String(preferences.reduced_motion));

  return apiRequest<{ preferences: SettingsPreferences }>('/auth/settings/preferences/', {
    method: 'POST',
    body
  });
}

export function revokeSession(sessionKey: string): Promise<{ status: string; revoked_count: number }> {
  const body = new FormData();
  body.append('session_key', sessionKey);

  return apiRequest<{ status: string; revoked_count: number }>('/auth/settings/sessions/revoke/', {
    method: 'POST',
    body
  });
}

export function revokeAllOtherSessions(): Promise<{ status: string; revoked_count: number }> {
  const body = new FormData();
  body.append('revoke_all', 'true');

  return apiRequest<{ status: string; revoked_count: number }>('/auth/settings/sessions/revoke/', {
    method: 'POST',
    body
  });
}
