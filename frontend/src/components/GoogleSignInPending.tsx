export default function GoogleSignInPending() {
  return <div className="auth-google-pending">
    <div className="auth-divider" aria-hidden="true"><span>or</span></div>
    <button type="button" className="auth-google-placeholder" disabled aria-label="Continue with Google — coming soon">
      <span aria-hidden="true" className="auth-google-letter">G</span>
      <span>Continue with Google</span><small>Coming soon</small>
    </button>
  </div>;
}
