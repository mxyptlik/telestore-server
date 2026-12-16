import { useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { useParams } from 'react-router-dom';
import Brand from '../components/Brand';
import { apiRequest } from '../lib/api';
import type { ApiRequestError } from '../lib/api';
import './auth.css';

export default function PasswordRecoveryPage({ reset = false }: { reset?: boolean }) {
  const { uid = '', token = '' } = useParams();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [confirmation, setConfirmation] = useState('');
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const pending = useRef(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending.current) return;
    if (reset && password !== confirmation) {
      setError('Passwords do not match.');
      return;
    }
    pending.current = true;
    setBusy(true);
    setError('');
    try {
      const body = new FormData();
      if (reset) {
        body.set('uid', uid); body.set('token', token);
        body.set('password', password); body.set('password_confirm', confirmation);
      } else body.set('email', email);
      const response = await apiRequest<{ message: string }>(
        reset ? '/auth/password-reset/confirm/' : '/auth/password-reset/request/',
        { method: 'POST', body });
      setMessage(response.message);
      setPassword(''); setConfirmation('');
    } catch (caught) {
      const failure = caught as ApiRequestError;
      const fields = failure.payload?.errors;
      const detail = fields ? Object.values(fields).flat().join(' ') : null;
      setError(detail || failure.payload?.error || 'Unable to complete this request. Try again.');
    } finally {
      pending.current = false; setBusy(false);
    }
  }

  return <main className="auth-page auth-rebuild" id="main-content">
    <div className="auth-glow" />
    <div className="auth-grid auth-grid-login">
      <aside className="auth-side" aria-label="Account recovery">
        <Brand className="auth-logo" />
        <h1 className="auth-side-title">Back to your files.</h1>
        <p className="auth-side-copy">A fresh start for your password.</p>
      </aside>
      <div className="auth-card auth-card-wide">
        <h2 className="auth-title">{reset ? 'Choose a new password' : 'Forgot your password?'}</h2>
        <p className="auth-subtitle">{reset ? 'Use a strong password you haven’t used before.' : 'We’ll email you a link to reset it.'}</p>
        {message ? <div role="status"><p>{message}</p></div> : <form className="auth-form" onSubmit={submit}>
          {error && <div className="field-error" role="alert">{error}</div>}
          {reset ? <>
            <div className="form-group"><label className="form-label" htmlFor="new-password">New password</label>
              <input className="form-input" id="new-password" type="password" autoComplete="new-password" required disabled={busy} value={password} onChange={event => setPassword(event.target.value)} /></div>
            <div className="form-group"><label className="form-label" htmlFor="confirm-password">Confirm new password</label>
              <input className="form-input" id="confirm-password" type="password" autoComplete="new-password" required disabled={busy} value={confirmation} onChange={event => setConfirmation(event.target.value)} /></div>
          </> : <div className="form-group"><label className="form-label" htmlFor="recovery-email">Email address</label>
            <input className="form-input" id="recovery-email" type="email" autoComplete="email" required disabled={busy} value={email} onChange={event => setEmail(event.target.value)} /></div>}
          <button className="auth-submit" type="submit" disabled={busy}>{busy ? 'Please wait…' : reset ? 'Save new password' : 'Send reset link'}</button>
          {reset && error && <a href="/auth/forgot-password/">Request a new reset link</a>}
        </form>}
        <div className="auth-footer"><a href="/auth/login/">Back to sign in</a></div>
      </div>
    </div>
  </main>;
}
