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

type SignupFormData = {
  name: string;
  email: string;
  password: string;
  confirm_password: string;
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

export default function SignupPage() {
  const [formData, setFormData] = useState<SignupFormData>({
    name: '',
    email: '',
    password: '',
    confirm_password: ''
  });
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
    const buttonContainer = document.getElementById('google-signin-button-signup');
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
            addToast('Google sign-up failed. Missing credential.', 'error');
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
              addToast('Unable to complete Google sign-up right now.', 'error');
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
      body.append('name', formData.name);
      body.append('email', formData.email);
      body.append('password', formData.password);
      body.append('confirm_password', formData.confirm_password);

      await apiRequest('/auth/signup/json/', {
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
        addToast('Unable to create account right now.', 'error');
      }
    } finally {
      submittingRef.current = false;
      setSubmitting(false);
    }
  }

  return (
    <main className="auth-page auth-rebuild" id="main-content">
      <div className="auth-glow"></div>

      <div className="auth-grid">
        <aside className="auth-side animate" aria-label="Welcome to TeleStore">
          <Brand className="auth-logo" />
          <h1 className="auth-side-title">A home for your files.</h1>
          <p className="auth-side-copy">Upload, organize, share. All in one place.</p>
        </aside>

        <div className="auth-card auth-card-wide animate">
          <h2 className="auth-title">Create an account</h2>
          <p className="auth-subtitle">TeleStore stores your uploaded files in Telegram channels.</p>

          <form className="auth-form" onSubmit={onSubmit} noValidate>
            {readGlobalError(errors) && (
              <div className="field-error" role="alert">{readGlobalError(errors)}</div>
            )}

            {readFieldError(errors, 'credential') && (
              <div className="field-error" role="alert">{readFieldError(errors, 'credential')}</div>
            )}

            <div className="form-group">
              <label className="form-label" htmlFor="name">Full Name</label>
              <input
                className="form-input"
                disabled={submitting}
                id="name"
                aria-invalid={Boolean(readFieldError(errors, 'name'))}
                aria-errormessage={readFieldError(errors, 'name') ? 'name-error' : undefined}
                type="text"
                name="name"
                placeholder="Alice Smith"
                value={formData.name}
                required
                autoComplete="name"
                onChange={(event) => setFormData((prev) => ({ ...prev, name: event.target.value }))}
              />
              {readFieldError(errors, 'name') && (
                <div className="field-error" id="name-error" role="alert">{readFieldError(errors, 'name')}</div>
              )}
            </div>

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

            <div className="form-row">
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
                  placeholder="Choose a password"
                  aria-describedby="signup-password-hint"
                  required
                  autoComplete="new-password"
                  value={formData.password}
                  onChange={(event) => setFormData((prev) => ({ ...prev, password: event.target.value }))}
                />
                {readFieldError(errors, 'password') && (
                  <div className="field-error" id="password-error" role="alert">{readFieldError(errors, 'password')}</div>
                )}
              </div>

              <div className="form-group">
                <label className="form-label" htmlFor="confirm_password">Confirm Password</label>
                <input
                  className="form-input"
                disabled={submitting}
                  id="confirm_password"
                aria-invalid={Boolean(readFieldError(errors, 'confirm_password'))}
                aria-errormessage={readFieldError(errors, 'confirm_password') ? 'confirm_password-error' : undefined}
                  type="password"
                  name="confirm_password"
                  placeholder="Repeat password"
                  required
                  autoComplete="new-password"
                  value={formData.confirm_password}
                  onChange={(event) => setFormData((prev) => ({ ...prev, confirm_password: event.target.value }))}
                />
                {readFieldError(errors, 'confirm_password') && (
                  <div className="field-error" id="confirm_password-error" role="alert">{readFieldError(errors, 'confirm_password')}</div>
                )}
              </div>
            </div>

            <p id="signup-password-hint" className="auth-password-hint">12+ characters, upper/lowercase, a number and a symbol.</p>
            <button type="submit" className="auth-submit" disabled={submitting}>
              {submitting ? 'Creating account…' : 'Create account'}
            </button>

            {import.meta.env.VITE_GOOGLE_CLIENT_ID ? <>
            <div className="auth-divider" aria-hidden="true">
              <span>or</span>
            </div>
            <div className="auth-google-wrap">
              <div id="google-signin-button-signup" className="google-signin-button"></div>
              {!googleReady && import.meta.env.VITE_GOOGLE_CLIENT_ID && (
                <p className="auth-google-loading">Loading Google sign-up...</p>
              )}
            </div>
            </> : <GoogleSignInPending />}
          </form>

          <div className="auth-footer">
            Already have an account? <a href={`/auth/login/?next=${encodeURIComponent(destination)}`}>Sign in</a>
          </div>
        </div>
      </div>
    </main>
  );
}
