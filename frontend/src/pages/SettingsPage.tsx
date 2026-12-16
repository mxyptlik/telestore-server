import { useCallback, useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { Check, Laptop, LogOut, RefreshCw } from 'lucide-react';
import DashboardLayout from '../components/DashboardLayout';
import { apiRequest } from '../lib/api';
import type { ApiRequestError } from '../lib/api';
import { useAuth, useToast } from '../lib/auth';
import { formatDate } from '../lib/format';
import { useUiStore } from '../store/uiStore';
import type { SettingsPayload, SettingsPreferences, SettingsProfile, SettingsSession, ValidationErrors } from '../lib/types';
import './settings.css';

type PasswordForm = { current_password: string; new_password: string; confirm_password: string };
const emptyPassword: PasswordForm = { current_password: '', new_password: '', confirm_password: '' };
function fieldError(errors: ValidationErrors, key: string): string | undefined {
  const value = errors[key]; return Array.isArray(value) ? value[0] : value;
}
function ErrorMessage({ id, value }: { id: string; value?: string }) { return value ? <span id={id} className="account-field-error" role="alert">{value}</span> : null; }

export default function SettingsPage() {
  const { addToast } = useToast();
  const { refreshSession } = useAuth();
  const applyTheme = useUiStore(state => state.setTheme);
  const applyReducedMotion = useUiStore(state => state.setReducedMotion);
  const [loading, setLoading] = useState(true);
  const [ready, setReady] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [reload, setReload] = useState(0);
  const [profile, setProfile] = useState<SettingsProfile>({ full_name: '', email: '' });
  const [preferences, setPreferences] = useState<SettingsPreferences>({ theme: 'light', email_notifications: true, reduced_motion: false });
  const [sessions, setSessions] = useState<SettingsSession[]>([]);
  const [password, setPassword] = useState<PasswordForm>(emptyPassword);
  const [profileErrors, setProfileErrors] = useState<ValidationErrors>({});
  const [passwordErrors, setPasswordErrors] = useState<ValidationErrors>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState<Record<string, boolean>>({});
  const [saved, setSaved] = useState<Record<string, boolean>>({});
  const busy = (section: string, value: boolean) => setSaving(current => ({ ...current, [section]: value }));
  const clearStatus = (section: string) => { setErrors(current => ({ ...current, [section]: '' })); setSaved(current => ({ ...current, [section]: false })); };
  const showError = (section: string, error: unknown) => setErrors(current => ({ ...current, [section]: error instanceof Error ? error.message : 'Something went wrong. Please try again.' }));
  const applyPreferences = useCallback((value: SettingsPreferences) => { setPreferences(value); applyTheme(value.theme); applyReducedMotion(value.reduced_motion); }, [applyTheme, applyReducedMotion]);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true); setLoadError('');
    apiRequest<SettingsPayload>('/auth/settings/json/', { signal: controller.signal }).then(payload => {
      setProfile(payload.profile); applyPreferences(payload.preferences); setSessions(payload.sessions || []); setReady(true);
    }).catch(error => { if (!controller.signal.aborted) setLoadError(error instanceof Error ? error.message : 'Unable to load account settings.'); }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [reload, applyPreferences]);

  async function saveProfile(event: FormEvent) {
    event.preventDefault(); busy('profile', true); clearStatus('profile'); setProfileErrors({});
    const body = new FormData(); body.append('full_name', profile.full_name); body.append('email', profile.email);
    try {
      const result = await apiRequest<{ profile: SettingsProfile }>('/auth/settings/profile/', { method: 'POST', body });
      setProfile(result.profile); setSaved(current => ({ ...current, profile: true })); addToast('Profile saved.', 'success');
      await refreshSession().catch(() => undefined);
    } catch (error) { const requestError = error as ApiRequestError; if (requestError.payload?.errors) setProfileErrors(requestError.payload.errors); else showError('profile', error); }
    finally { busy('profile', false); }
  }
  async function savePassword(event: FormEvent) {
    event.preventDefault(); busy('password', true); clearStatus('password'); setPasswordErrors({});
    if (password.new_password !== password.confirm_password) { setPasswordErrors({ confirm_password: 'Passwords do not match.' }); busy('password', false); return; }
    const body = new FormData(); Object.entries(password).forEach(([key, value]) => body.append(key, value));
    try { await apiRequest('/auth/settings/password/', { method: 'POST', body }); setPassword(emptyPassword); setSaved(current => ({ ...current, password: true })); addToast('Password updated.', 'success'); }
    catch (error) { const requestError = error as ApiRequestError; if (requestError.payload?.errors) setPasswordErrors(requestError.payload.errors); else showError('password', error); }
    finally { busy('password', false); }
  }
  async function savePreferences(event: FormEvent) {
    event.preventDefault(); busy('preferences', true); clearStatus('preferences');
    const body = new FormData(); Object.entries(preferences).forEach(([key, value]) => body.append(key, String(value)));
    try { const result = await apiRequest<{ preferences: SettingsPreferences }>('/auth/settings/preferences/', { method: 'POST', body }); applyPreferences(result.preferences); setSaved(current => ({ ...current, preferences: true })); addToast('Preferences saved.', 'success'); }
    catch (error) { showError('preferences', error); }
    finally { busy('preferences', false); }
  }
  async function revoke(sessionKey?: string) {
    if (!window.confirm(sessionKey ? 'Sign out this session?' : 'Sign out all other sessions?')) return;
    busy('sessions', true); clearStatus('sessions');
    const body = new FormData(); if (sessionKey) body.append('session_key', sessionKey); else body.append('revoke_all', 'true');
    try {
      await apiRequest('/auth/settings/sessions/revoke/', { method: 'POST', body });
      setSessions(current => current.filter(session => sessionKey ? session.session_key !== sessionKey : session.is_current));
      setSaved(current => ({ ...current, sessions: true })); addToast(sessionKey ? 'Session signed out.' : 'Other sessions signed out.', 'success');
    } catch (error) { showError('sessions', error); }
    finally { busy('sessions', false); }
  }
  const status = (section: string, text = 'Saved') => <>{errors[section] && <p role="alert" className="account-error">{errors[section]}</p>}{saved[section] && <span role="status" className="account-saved"><Check size={14} />{text}</span>}</>;
  return <DashboardLayout><section className="account-settings">
    <header className="account-heading"><div><h1>Settings</h1><p>Your account, your preferences.</p></div><button className="account-icon-button" aria-label="Reload settings" disabled={loading || Object.values(saving).some(Boolean)} onClick={() => setReload(value => value + 1)}><RefreshCw size={18} /></button></header>
    <nav className="account-nav" aria-label="Settings sections"><a href="#profile">Profile</a><a href="#security">Security</a><a href="#preferences">Preferences</a><a href="#sessions">Sessions</a></nav>
    {loading && <p className="account-loading" role="status">Loading settings…</p>}
    {loadError && <div className="account-error" role="alert">{loadError}<button className="btn-ghost" onClick={() => setReload(value => value + 1)}>Try again</button></div>}
    {ready && !loading && <div className="account-sections">
      <section className="account-section" id="profile" aria-labelledby="profile-title"><div className="account-section-description"><h2 id="profile-title">Profile</h2><p>How you appear in TeleStore.</p></div><form className="account-form" onSubmit={saveProfile}>
        <div className="account-two-fields"><div className="account-field"><label htmlFor="settings-name">Full name</label><input id="settings-name" autoComplete="name" maxLength={255} value={profile.full_name} disabled={saving.profile} onChange={event => { setProfile(current => ({ ...current, full_name: event.target.value })); clearStatus('profile'); }} aria-invalid={Boolean(fieldError(profileErrors, 'full_name'))} aria-describedby={fieldError(profileErrors, 'full_name') ? 'settings-name-error' : undefined} /><ErrorMessage id="settings-name-error" value={fieldError(profileErrors, 'full_name')} /></div>
        <div className="account-field"><label htmlFor="settings-email">Email address</label><input id="settings-email" type="email" autoComplete="email" required value={profile.email} disabled={saving.profile} onChange={event => { setProfile(current => ({ ...current, email: event.target.value })); clearStatus('profile'); }} aria-invalid={Boolean(fieldError(profileErrors, 'email'))} aria-describedby={fieldError(profileErrors, 'email') ? 'settings-email-error' : undefined} /><ErrorMessage id="settings-email-error" value={fieldError(profileErrors, 'email')} /></div></div>
        <div className="account-form-footer"><button className="btn-primary" disabled={saving.profile}>{saving.profile ? 'Saving…' : 'Save profile'}</button>{status('profile')}</div>
      </form></section>
      <section className="account-section" id="security" aria-labelledby="security-title"><div className="account-section-description"><h2 id="security-title">Security</h2><p>Keep your account secure.</p></div><form className="account-form" onSubmit={savePassword}>
        <div className="account-field"><label htmlFor="settings-current-password">Current password</label><input id="settings-current-password" type="password" autoComplete="current-password" required value={password.current_password} disabled={saving.password} onChange={event => { setPassword(current => ({ ...current, current_password: event.target.value })); clearStatus('password'); }} aria-invalid={Boolean(fieldError(passwordErrors, 'current_password'))} aria-describedby={fieldError(passwordErrors, 'current_password') ? 'current-password-error' : undefined} /><ErrorMessage id="current-password-error" value={fieldError(passwordErrors, 'current_password')} /></div>
        <div className="account-two-fields">{(['new_password', 'confirm_password'] as const).map(key => <div className="account-field" key={key}><label htmlFor={`settings-${key}`}>{key === 'new_password' ? 'New password' : 'Confirm new password'}</label><input id={`settings-${key}`} type="password" autoComplete="new-password" required value={password[key]} disabled={saving.password} onChange={event => { setPassword(current => ({ ...current, [key]: event.target.value })); clearStatus('password'); }} aria-invalid={Boolean(fieldError(passwordErrors, key))} aria-describedby={fieldError(passwordErrors, key) ? `${key}-error` : undefined} /><ErrorMessage id={`${key}-error`} value={fieldError(passwordErrors, key)} /></div>)}</div>
        <div className="account-form-footer"><button className="btn-primary" disabled={saving.password}>{saving.password ? 'Updating…' : 'Update password'}</button>{status('password', 'Password updated')}</div>
      </form></section>
      <section className="account-section" id="preferences" aria-labelledby="preferences-title"><div className="account-section-description"><h2 id="preferences-title">Preferences</h2><p>Make yourself at home.</p></div><form className="account-form" onSubmit={savePreferences}>
        <div className="account-preference"><div><label htmlFor="settings-theme">Appearance</label><p>Choose your preferred theme.</p></div><select id="settings-theme" value={preferences.theme} disabled={saving.preferences} onChange={event => { setPreferences(current => ({ ...current, theme: event.target.value as SettingsPreferences['theme'] })); clearStatus('preferences'); }}><option value="light">Light</option><option value="dark">Dark</option><option value="system">Use device setting</option></select></div>
        <label className="account-preference" htmlFor="settings-motion"><span><strong>Reduce motion</strong><span className="account-preference-help">Keep animations to a minimum.</span></span><input id="settings-motion" type="checkbox" role="switch" checked={preferences.reduced_motion} disabled={saving.preferences} onChange={event => { setPreferences(current => ({ ...current, reduced_motion: event.target.checked })); clearStatus('preferences'); }} /></label>
        <div className="account-form-footer"><button className="btn-primary" disabled={saving.preferences}>{saving.preferences ? 'Saving…' : 'Save preferences'}</button>{status('preferences')}</div>
      </form></section>
      <section className="account-section" id="sessions" aria-labelledby="sessions-title"><div className="account-section-description"><h2 id="sessions-title">Active sessions</h2><p>Where you're signed in.</p></div><div className="account-form"><div className="account-session-list">{sessions.length ? sessions.map(session => <div className="account-session" key={session.session_key}><span className="account-session-icon"><Laptop size={22} /></span><div><strong>{session.is_current ? 'This session' : session.label || 'Browser session'}</strong><p>Expires {formatDate(session.expires_at)}</p></div>{session.is_current ? <span className="account-current">Current</span> : <button className="account-icon-button" aria-label={`Sign out ${session.label || 'browser session'}`} disabled={saving.sessions} onClick={() => void revoke(session.session_key)}><LogOut size={17} /></button>}</div>) : <p className="account-muted">No sessions available.</p>}</div><div className="account-form-footer"><button className="btn-ghost" disabled={saving.sessions || !sessions.some(session => !session.is_current)} onClick={() => void revoke()}>{saving.sessions ? 'Signing out…' : 'Sign out other sessions'}</button>{status('sessions', 'Sessions updated')}</div></div></section>
    </div>}
  </section></DashboardLayout>;
}
