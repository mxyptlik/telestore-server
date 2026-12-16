# Password recovery

The sign-in screen links to `/auth/forgot-password/`. Users request an email, open its single-use link, choose a new password and sign in normally. Existing browser sessions expire through Django’s password authentication hash; recovery does not sign the user in automatically.

## Deployment

Set `PASSWORD_RESET_ORIGIN=https://your-telestore.example` to the trusted public frontend origin, without a path. Links never use the incoming Host header. HTTP is accepted only for localhost/loopback development. Configure Django `EMAIL_BACKEND`, `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS` and `DEFAULT_FROM_EMAIL` for real delivery. Never use the console email backend in a public deployment: its output contains recovery links. Set `PASSWORD_RESET_TIMEOUT=3600` (seconds). Unconfigured origin returns a service-unavailable message and sends nothing.

Use a shared Django cache (Redis or Memcached) across web workers. Request limits are 20 per IP and 3 per email in 15 minutes; address-limited requests keep the same neutral success response. Confirmation is limited to 30 attempts per IP per 15 minutes. An edge IP limit is also useful when the reverse proxy makes all requests share an address. Forwarded IP headers are not trusted by this module.

The response does not reveal whether an address exists. Inactive and Google-only accounts do not receive password resets. Delivery failures are logged without recipient, token or body. The email result remains neutral; configure and monitor delivery at deployment. Active email/password accounts can recover their password, including owners.

## Backend contract

`POST /auth/password-reset/request/`: form or JSON `email`. Returns a neutral `message`; malformed email 400, IP throttle 429, missing trusted origin 503.

`POST /auth/password-reset/confirm/`: form or JSON `uid`, `token`, `password`, `password_confirm`. Returns `message`; invalid, expired, inactive or previously used token 400; configured Django password validation applies. Changing the password invalidates the token. Both endpoints require CSRF for browser POSTs, set no-store response headers and have no authenticated permission catalogue.

Tests: `python -m pytest -q tests/authentication/test_password_reset.py` with `DJANGO_SETTINGS_MODULE=TeleStore.settings_test`.
