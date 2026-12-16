import { useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import Brand from '../components/Brand';
import GoogleSignInPending from '../components/GoogleSignInPending';
import { safeAuthNext } from '../lib/authRedirect';
import './auth.css';
import { apiRequest } from '../lib/api';
import type { ApiRequestError } from '../lib/api';
import { googleAuth } from '../api/auth';
import { useAuth, useToast } from '../lib/auth';
import { applyAnimatedEntrance } from '../lib/ui';
import type { ValidationErrors } from '../lib/types';

type LoginFormData = {
  email: string;
  password: string;
};

function readFieldError(errors: ValidationErrors, key: string): string | null {
  const value = errors[key];
  if (Array.isArray(value)) {
    return value[0] ?? null;
  }
  return typeof value === 'string' ? value : null;
}

function readGlobalError(errors: ValidationErrors): string | null {
  return readFieldError(errors, 'global') ?? readFieldError(errors, '__all__');
}

export default function LoginPage() {
  const [formData, setFormData] = useState<LoginFormData>({ email: '', password: '' });
  const [errors, setErrors] = useState<ValidationErrors>({});
  const [submitting, setSubmitting] = useState(false);
  const navigate = useNavigate();
  const location = useLocation();
  const destination = safeAuthNext(location.search);
  const submittingRef = useRef(false);
  const { refreshSession } = useAuth();
  const { addToast } = useToast();
  const [googleReady, setGoogleReady] = useState(false);

  useEffect(() => {
    applyAnimatedEntrance();
  }, []);

  useEffect(() => {
    const clientId = import.meta.env.VITE_GOOGLE_CLIENT_ID;
    if (!clientId) {
      return;
    }

    let canceled = false;
    const buttonContainer = document.getElementById('google-signin-button-login');
    if (!buttonContainer) {
      return;
    }

    const bootstrapGoogle = () => {
      if (canceled || !window.google || !buttonContainer) {
        return;
      }

      window.google.accounts.id.initialize({
        client_id: clientId,
        callback: async (response: { credential?: string }) => {
          if (canceled) return;
          const credential = response.credential;
          if (!credential) {
            addToast('Google sign-in failed. Missing credential.', 'error');
            return;
          }

          if (submittingRef.current) return;
          submittingRef.current = true;
          setSubmitting(true);
          setErrors({});
          try {
            await googleAuth(credential);
            await refreshSession();
            navigate(destination, { replace: true });
          } catch (error: unknown) {
            const requestError = error as ApiRequestError;
            const payloadErrors = requestError.payload?.errors;
            if (payloadErrors) {
              setErrors(payloadErrors as ValidationErrors);
            } else {
              addToast('Unable to sign in with Google right now.', 'error');
            }
          } finally {
            submittingRef.current = false;
            setSubmitting(false);
          }
        },
        auto_select: false,
        cancel_on_tap_outside: true,
      });

      buttonContainer.innerHTML = '';
      window.google.accounts.id.renderButton(buttonContainer, {
        theme: 'outline',
        size: 'large',
        text: 'continue_with',
        shape: 'pill',
        logo_alignment: 'left',
        width: '320',
      });
      setGoogleReady(true);
    };

    const existingScript = document.querySelector<HTMLScriptElement>('script[data-google-identity="true"]');
    if (existingScript) {
      if (window.google) {
        bootstrapGoogle();
      } else {
        existingScript.addEventListener('load', bootstrapGoogle, { once: true });
      }
    } else {
      const script = document.createElement('script');
      script.src = 'https://accounts.google.com/gsi/client';
      script.async = true;
      script.defer = true;
      script.dataset.googleIdentity = 'true';
      script.addEventListener('load', bootstrapGoogle, { once: true });
      document.head.appendChild(script);
    }

    return () => {
      canceled = true;
    };
  }, [addToast, navigate, refreshSession, destination]);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submittingRef.current) return;
    submittingRef.current = true;
    setSubmitting(true);
    setErrors({});

    try {
      const body = new FormData();
      body.append('email', formData.email);
      body.append('password', formData.password);

      await apiRequest('/auth/login/json/', {
        method: 'POST',
        body
      });

      await refreshSession();
      navigate(destination, { replace: true });
    } catch (error: unknown) {
      const requestError = error as ApiRequestError;
      if (requestError.payload?.errors) {
        setErrors(requestError.payload.errors);
      } else {
        addToast('Unable to sign in right now.', 'error');
      }
    } finally {
      submittingRef.current = false;
      setSubmitting(false);
    }
  }

  return (
    <main className="auth-page auth-rebuild" id="main-content">
      <div className="auth-glow"></div>

      <div className="auth-grid auth-grid-login">
        <aside className="auth-side animate" aria-label="Sign in context">
          <Brand className="auth-logo" />
          <h1 className="auth-side-title">Your files are right here.</h1>
          <p className="auth-side-copy">Pick up where you left off.</p>
        </aside>

        <div className="auth-card auth-card-wide animate">
          <h2 className="auth-title">Welcome back</h2>
          <p className="auth-subtitle">
            {import.meta.env.VITE_GOOGLE_CLIENT_ID
              ? 'TeleStore stores your uploaded files in Telegram channels.'
              : 'Sign in to your account.'}
          </p>

          <form className="auth-form" onSubmit={onSubmit} noValidate>
            {readGlobalError(errors) && (
              <div className="field-error" role="alert">{readGlobalError(errors)}</div>
            )}

            {readFieldError(errors, 'credential') && (
              <div className="field-error" role="alert">{readFieldError(errors, 'credential')}</div>
            )}

            <div className="form-group">
              <label className="form-label" htmlFor="email">Email Address</label>
              <input
                className="form-input"
                disabled={submitting}
                id="email"
                aria-invalid={Boolean(readFieldError(errors, 'email'))}
                aria-errormessage={readFieldError(errors, 'email') ? 'email-error' : undefined}
                type="email"
                name="email"
                placeholder="you@example.com"
                value={formData.email}
                required
                autoComplete="email"
                onChange={(event) => setFormData((prev) => ({ ...prev, email: event.target.value }))}
              />
              {readFieldError(errors, 'email') && (
                <div className="field-error" id="email-error" role="alert">{readFieldError(errors, 'email')}</div>
              )}
            </div>

            <div className="form-group">
              <label className="form-label" htmlFor="password">Password</label>
              <input
                className="form-input"
                disabled={submitting}
                id="password"
                aria-invalid={Boolean(readFieldError(errors, 'password'))}
                aria-errormessage={readFieldError(errors, 'password') ? 'password-error' : undefined}
                type="password"
                name="password"
                placeholder="Your password"
                required
                autoComplete="current-password"
                value={formData.password}
                onChange={(event) => setFormData((prev) => ({ ...prev, password: event.target.value }))}
              />
              {readFieldError(errors, 'password') && (
                <div className="field-error" id="password-error" role="alert">{readFieldError(errors, 'password')}</div>
              )}
            </div>

            <a className="auth-recovery-link" href="/auth/forgot-password/">Forgot password?</a>
            <button type="submit" className="auth-submit" disabled={submitting}>
              {submitting ? 'Signing in…' : 'Sign in'}
            </button>

            {import.meta.env.VITE_GOOGLE_CLIENT_ID ? <>
            <div className="auth-divider" aria-hidden="true">
              <span>or</span>
            </div>
            <div className="auth-google-wrap">
              <div id="google-signin-button-login" className="google-signin-button"></div>
              {!googleReady && import.meta.env.VITE_GOOGLE_CLIENT_ID && (
                <p className="auth-google-loading">Loading Google sign-in...</p>
              )}
            </div>
            </> : <GoogleSignInPending />}
          </form>

          <div className="auth-footer">
            Need an account? <a href={`/auth/signup/?next=${encodeURIComponent(destination)}`}>Create an account</a>
          </div>
          <div className="auth-footer auth-footer-secondary">
            <a href="/docs/client-library/">SDK documentation</a>
          </div>
        </div>
      </div>
    </main>
  );
}
