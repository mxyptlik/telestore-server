"""Email password recovery. Links always use a configured, trusted frontend origin."""
import json
import logging
from ipaddress import ip_address
from urllib.parse import urlsplit

from django.conf import settings
from .passwords import validate_account_password
from .identity import accounts_for_email
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.db import transaction
from django.http import JsonResponse
from django.utils.crypto import salted_hmac
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from core.models import User

logger = logging.getLogger(__name__)
GENERIC_MESSAGE = 'If an account matches that email, you will receive a password reset link.'


def _data(request):
    if request.content_type == 'application/json':
        try:
            value = json.loads(request.body)
            return value if isinstance(value, dict) else {}
        except (ValueError, UnicodeDecodeError):
            return {}
    return request.POST


def _limited(kind, value, limit):
    # No email address or reset token is stored in cache keys. Use a shared cache
    # in deployments with multiple web workers. REMOTE_ADDR is intentionally not
    # replaced by an untrusted forwarded header.
    digest = salted_hmac('password-recovery', str(value)).hexdigest()
    key = f'password-recovery:{kind}:{digest}'
    if cache.add(key, 1, timeout=900):
        return False
    try:
        return cache.incr(key) > limit
    except ValueError:
        cache.add(key, 1, timeout=900)
        return False


def _client_address(request):
    peer = request.META.get('REMOTE_ADDR', '')
    if peer in settings.PASSWORD_RESET_TRUSTED_PROXIES:
        try:
            return str(ip_address(request.META.get('HTTP_X_REAL_IP', '')))
        except ValueError:
            pass
    return peer


def _origin():
    value = str(getattr(settings, 'PASSWORD_RESET_ORIGIN', '')).rstrip('/')
    try:
        parsed = urlsplit(value)
        parsed.port  # Validate a configured port before constructing email links.
    except ValueError:
        return None
    local_http = parsed.scheme == 'http' and parsed.hostname in {'localhost', '127.0.0.1', '::1'}
    if (parsed.scheme != 'https' and not local_http) or not parsed.hostname or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
        return None
    return value


@never_cache
@require_POST
def request_password_reset(request):
    if _limited('request-ip', _client_address(request), 20):
        return JsonResponse({'error': 'Too many requests. Try again in 15 minutes.'}, status=429)
    origin = _origin()
    if not origin:
        return JsonResponse({'error': 'Password recovery is unavailable. Please contact support.'}, status=503)
    email = str(_data(request).get('email', '')).strip().lower()
    try:
        validate_email(email)
    except ValidationError:
        return JsonResponse({'errors': {'email': 'Enter a valid email address.'}}, status=400)
    if len(email) > 254:
        return JsonResponse({'errors': {'email': 'Enter a valid email address.'}}, status=400)
    # The address limit returns the same response for existing and absent users.
    if not _limited('email', email, 3):
        matches = list(accounts_for_email(email).filter(is_active=True)[:2])
        for user in matches if len(matches) == 1 else ():
            if not user.has_usable_password():
                continue
            uid = urlsafe_base64_encode(force_bytes(user.pk))
            token = default_token_generator.make_token(user)
            link = f'{origin}/auth/reset-password/{uid}/{token}/'
            try:
                send_mail('Reset your TeleStore password',
                    f'To choose a new TeleStore password, open this link:\n\n{link}\n\n'
                    'If you did not request this, you can ignore this email.\n',
                    settings.DEFAULT_FROM_EMAIL, [user.email], fail_silently=False)
            except Exception:
                # Never log the email body, token or recipient. The public result
                # remains identical if delivery fails for an existing account.
                logger.error('Password recovery email delivery failed.')
    return JsonResponse({'message': GENERIC_MESSAGE})


@never_cache
@require_POST
def reset_password(request):
    if _limited('confirm-ip', _client_address(request), 30):
        return JsonResponse({'error': 'Too many requests. Try again in 15 minutes.'}, status=429)
    data = _data(request)
    uid, token = str(data.get('uid', '')), str(data.get('token', ''))
    if len(uid) > 128 or len(token) > 256:
        return JsonResponse({'error': 'This reset link is invalid or has expired.'}, status=400)
    try:
        user_id = force_str(urlsafe_base64_decode(uid))
        with transaction.atomic():
            user = User.objects.select_for_update().get(pk=user_id, is_active=True)
            if not user.has_usable_password() or not default_token_generator.check_token(user, token):
                raise ValueError
            password = str(data.get('password', ''))
            if len(password) > 4096:
                return JsonResponse({'errors': {'password': 'Use a password of at most 4096 characters.'}}, status=400)
            if password != str(data.get('password_confirm', '')):
                return JsonResponse({'errors': {'password_confirm': 'Passwords do not match.'}}, status=400)
            try:
                validate_account_password(password, user=user)
            except ValidationError as error:
                return JsonResponse({'errors': {'password': error.messages}}, status=400)
            user.set_password(password)
            user.save(update_fields=['password'])
    except (User.DoesNotExist, ValueError, TypeError, OverflowError, UnicodeDecodeError, ValidationError):
        return JsonResponse({'error': 'This reset link is invalid or has expired.'}, status=400)
    return JsonResponse({'message': 'Your password has been changed. Sign in with your new password.'})
