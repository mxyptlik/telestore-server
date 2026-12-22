from django.shortcuts import redirect
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_http_methods
from django.contrib.sessions.models import Session
from django.utils import timezone
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from core.models import User, DiningRoom, DiningRoomMember, RoomProvision, TelegramChannel
from django.db import IntegrityError, transaction
from core.telegram_utils import create_telegram_channel, add_bots_to_channel
from core.staging import upload_file_limit
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token
from .passwords import validate_account_password
from .identity import accounts_for_email
from .sessions import index_session


def _email_is_valid(email):
    try:
        validate_email(email)
        # The email is also the login username; respect both model limits.
        return len(email) <= min(User._meta.get_field('email').max_length,
                                 User._meta.get_field('username').max_length)
    except ValidationError:
        return False


def _preferences(request):
    stored = request.session.get('preferences', {})
    if not isinstance(stored, dict):
        stored = {}
    theme = stored.get('theme', 'light')
    return {'theme': theme if theme in {'light', 'dark', 'system'} else 'light',
            'email_notifications': stored.get('email_notifications', True) is True,
            'reduced_motion': stored.get('reduced_motion', False) is True}

class RoomProvisionRequired(Exception):
    pass


@transaction.atomic
def assign_user_to_dining_room(user):
    """Reserve a seat while holding the selected room's row lock."""
    from core.backup import ensure_room_backup_destination

    membership = DiningRoomMember.objects.filter(user=user).select_related('dining_room').first()
    if membership:
        ensure_room_backup_destination(membership.dining_room)
        return membership.dining_room

    rooms = DiningRoom.objects.select_for_update().filter(
        current_channel__isnull=False,
    ).order_by('pk')
    for room in rooms:
        if not room.is_full():
            DiningRoomMember.objects.create(user=user, dining_room=room)
            ensure_room_backup_destination(room)
            return room
    raise RoomProvisionRequired


def _provision_room(*, resume_only=False):
    """Checkpoint each provider channel before attempting the next operation."""
    from core.backup import ensure_room_backup_destination

    provision = RoomProvision.objects.filter(active=True).first()
    if provision is None:
        if resume_only or any(not room.is_full() for room in DiningRoom.objects.filter(current_channel__isnull=False)):
            return
        provision, _ = RoomProvision.objects.get_or_create(active=True)
    for field, suffix in (('primary_channel', 'primary'), ('backup_channel', 'backup')):
        with transaction.atomic():
            draft = RoomProvision.objects.select_for_update().get(pk=provision.pk)
            if not draft.active:
                return
            if getattr(draft, f'{field}_id') is not None:
                continue
            name = f'TeleStore-{draft.pk.hex}-{suffix}'
            chat_id, invite = create_telegram_channel(name, reconcile=True)
            channel, _ = TelegramChannel.objects.get_or_create(
                chat_id=chat_id, defaults={'name': name, 'invite_link': invite},
            )
            add_bots_to_channel(chat_id)
            setattr(draft, field, channel)
            draft.save(update_fields=[field])

    with transaction.atomic():
        draft = RoomProvision.objects.select_for_update().get(pk=provision.pk)
        if not draft.active:
            return
        room = DiningRoom.objects.create(name=draft.primary_channel.name,
            current_channel=draft.primary_channel, backup_channel=draft.backup_channel)
        ensure_room_backup_destination(room)
        draft.active = False
        draft.save(update_fields=['active'])
        return room


def _create_account(*, full_name, email, password, subject=None):
    while True:
        try:
            with transaction.atomic():
                user = User.objects.create_user(
                    username=email, email=email, password=password,
                    full_name=full_name, google_subject=subject,
                )
                assign_user_to_dining_room(user)
                return user
        except RoomProvisionRequired:
            _provision_room()


def _create_user_with_dining_room(*, full_name, email, password):
    return _create_account(full_name=full_name, email=email, password=password)


def _create_google_user_with_dining_room(*, full_name, email, subject):
    return _create_account(full_name=full_name, email=email, password=None, subject=subject)


def _verify_google_credential(credential):
    allowed_client_ids = getattr(settings, 'GOOGLE_CLIENT_IDS', [])
    if not allowed_client_ids:
        raise ValueError('Google auth is not configured.')

    request_adapter = google_requests.Request()
    clock_skew_seconds = max(0, int(getattr(settings, 'GOOGLE_AUTH_CLOCK_SKEW_SECONDS', 10)))

    token_info = id_token.verify_oauth2_token(
        credential,
        request_adapter,
        clock_skew_in_seconds=clock_skew_seconds,
    )

    if token_info.get('aud') not in allowed_client_ids:
        raise ValueError('Google token audience is invalid.')

    if token_info.get('iss') not in ['accounts.google.com', 'https://accounts.google.com']:
        raise ValueError('Google token issuer is invalid.')

    if not token_info.get('email'):
        raise ValueError('Google account did not include an email address.')

    if not token_info.get('email_verified'):
        raise ValueError('Google email address is not verified.')

    return token_info

@ensure_csrf_cookie
@require_http_methods(["GET", "POST"])
def signup_view(request):
    """One React client; retain successful legacy form POST redirects."""
    if request.method == 'GET':
        from core.views import serve_react_app
        return serve_react_app(request)
    response = signup_json_view(request)
    return redirect('dashboard_home') if response.status_code == 200 else response


@ensure_csrf_cookie
@require_http_methods(["GET"])
def csrf_cookie_view(request):
    """Set and return CSRF token cookie for SPA clients."""
    return JsonResponse({'status': 'success'})


def _advertised_upload_limit(user):
    from files.parts import config as split_config
    limit = upload_file_limit()
    if split_config.split_enabled_for(user):
        limit = max(limit, split_config.max_file_bytes(user))
    return limit


def _split_capability(user):
    from files.parts import config as split_config
    from files.quota import quota_bytes
    return {'enabled': split_config.split_enabled_for(user), 'part_size': split_config.part_size(),
            'part_window': split_config.part_window(), 'quota_bytes': quota_bytes() or None}


@require_http_methods(["GET"])
def session_status_view(request):
    """Return current authenticated session state for SPA clients."""
    if request.user.is_authenticated:
        response = JsonResponse({
            'authenticated': True,
            'user': {
                'email': request.user.email,
                'full_name': request.user.full_name,
                'is_superuser': request.user.is_superuser,
            },
            'upload_max_file_bytes': _advertised_upload_limit(request.user),
            'upload_split': _split_capability(request.user),
            'upload_dedup_check': bool(getattr(settings, 'UPLOAD_DEDUP_CHECK_ENABLED', False)),
            'preferences': _preferences(request),
            })
    else:
        response = JsonResponse({'authenticated': False, 'user': None})
    response['Cache-Control'] = 'private, no-store'
    return response


@require_http_methods(["POST"])
def signup_json_view(request):
    """JSON variant of signup used by the React frontend."""
    errors = {}
    form_data = {
        'name': '',
        'email': '',
    }

    full_name = (request.POST.get('name') or '').strip()
    email = (request.POST.get('email') or '').strip()
    password = request.POST.get('password') or ''
    confirm_password = request.POST.get('confirm_password') or ''

    form_data['name'] = full_name
    form_data['email'] = email

    if not full_name:
        errors['name'] = 'Full name is required.'

    if not email:
        errors['email'] = 'Email address is required.'
    elif not _email_is_valid(email):
        errors['email'] = 'Enter a valid email address.'
    elif accounts_for_email(email).exists():
        errors['email'] = 'This email is already registered.'

    if not password:
        errors['password'] = 'Password is required.'
    else:
        try:
            validate_account_password(password, user=User(username=email, email=email))
        except ValidationError as exc:
            errors['password'] = ' '.join(exc.messages)

    if not confirm_password:
        errors['confirm_password'] = 'Please confirm your password.'
    elif password != confirm_password:
        errors['confirm_password'] = 'Passwords do not match.'

    if errors:
        return JsonResponse({'status': 'error', 'errors': errors, 'form_data': form_data}, status=400)

    try:
        user = _create_user_with_dining_room(
            full_name=full_name,
            email=email,
            password=password,
        )
        login(request, user)
        return JsonResponse({'status': 'success'})
    except Exception:
        return JsonResponse({
            'status': 'error',
            'errors': {'global': 'Unable to create your account right now. Please try again.'},
            'form_data': form_data,
        }, status=500)

@ensure_csrf_cookie
@require_http_methods(["GET", "POST"])
def login_view(request):
    """One React client; retain successful legacy form POST redirects."""
    if request.method == 'GET':
        from core.views import serve_react_app
        return serve_react_app(request)
    response = login_json_view(request)
    return redirect('dashboard_home') if response.status_code == 200 else response


@require_http_methods(["POST"])
def login_json_view(request):
    """JSON variant of login used by the React frontend."""
    errors = {}

    email = (request.POST.get('email') or '').strip()
    password = request.POST.get('password') or ''

    if not email:
        errors['email'] = 'Email address is required.'
    if not password:
        errors['password'] = 'Password is required.'

    if errors:
        return JsonResponse({'status': 'error', 'errors': errors}, status=400)

    username = accounts_for_email(email).values_list('username', flat=True).first()
    user = authenticate(request, username=username or email, password=password)
    if user is not None:
        login(request, user)
        return JsonResponse({'status': 'success'})

    return JsonResponse({'status': 'error', 'errors': {'__all__': 'Invalid email or password.'}}, status=401)


@require_http_methods(["POST"])
def google_auth_json_view(request):
    credential = (request.POST.get('credential') or '').strip()
    if not credential:
        return JsonResponse({
            'status': 'error',
            'errors': {'credential': 'Google credential is required.'},
        }, status=400)

    try:
        token_info = _verify_google_credential(credential)
    except ValueError as exc:
        return JsonResponse({
            'status': 'error',
            'errors': {'credential': str(exc)},
        }, status=400)
    except Exception:
        return JsonResponse({
            'status': 'error',
            'errors': {'credential': 'Unable to verify Google sign-in token.'},
        }, status=401)

    email = token_info['email'].strip().lower()
    full_name = (token_info.get('name') or '').strip() or email.split('@')[0]

    subject = token_info.get('sub')
    if not subject:
        return JsonResponse({'status': 'error', 'errors': {'credential': 'Missing Google identity.'}}, status=400)
    user = User.objects.filter(google_subject=subject).first()
    if user is None and accounts_for_email(email).exists():
        return JsonResponse({'status': 'error', 'errors': {'credential':
            'An account already uses this email. Sign in with its existing method; automatic linking is disabled.'}}, status=409)
    if user is None:
        try:
            user = _create_google_user_with_dining_room(full_name=full_name, email=email, subject=subject)
        except Exception:
            return JsonResponse({
                'status': 'error',
                'errors': {
                    'global': 'Unable to finish account provisioning right now. Please try again.'
                },
            }, status=500)

    if not user.is_active:
        return JsonResponse({'status': 'error', 'errors': {'credential': 'Account is disabled.'}}, status=403)
    login(request, user)
    return JsonResponse({'status': 'success'})

@login_required
def logout_view(request):
    """Handle user logout"""
    logout(request)
    return redirect('login')


@login_required
@require_http_methods(["POST"])
def logout_json_view(request):
    """JSON variant of logout used by the React frontend."""
    logout(request)
    return JsonResponse({'status': 'success'})


def _build_user_sessions(user, current_session_key):
    sessions_payload = []
    for session in Session.objects.filter(accountsession__user=user, expire_date__gte=timezone.now()).order_by('-expire_date'):
        sessions_payload.append({
            'session_key': _session_identifier(session.session_key),
            'is_current': session.session_key == current_session_key,
            'expires_at': session.expire_date.isoformat(),
            'label': 'Current browser session' if session.session_key == current_session_key else 'Active session',
        })

    return sessions_payload


def _session_identifier(session_key):
    from django.utils.crypto import salted_hmac
    return salted_hmac('telestore.session-management', session_key).hexdigest()


@login_required
@require_http_methods(["GET"])
def settings_json_view(request):
    """Return account settings payload consumed by the React settings page."""
    preferences = _preferences(request)

    return JsonResponse({
        'profile': {
            'full_name': request.user.full_name or '',
            'email': request.user.email or '',
        },
        'preferences': preferences,
        'sessions': _build_user_sessions(request.user, request.session.session_key),
        'login_history': [],
    })


@login_required
@require_http_methods(["POST"])
def settings_profile_update_view(request):
    """Update account profile details."""
    full_name = (request.POST.get('full_name') or '').strip()
    email = (request.POST.get('email') or '').strip().lower()
    errors = {}

    if not full_name:
        errors['full_name'] = 'Full name is required.'

    if not email:
        errors['email'] = 'Email address is required.'
    elif not _email_is_valid(email):
        errors['email'] = 'Enter a valid email address.'
    elif accounts_for_email(email).exclude(id=request.user.id).exists():
        errors['email'] = 'This email is already registered.'

    if errors:
        return JsonResponse({'status': 'error', 'errors': errors}, status=400)

    request.user.full_name = full_name
    request.user.email = email
    request.user.username = email
    try:
        with transaction.atomic():
            request.user.save(update_fields=['full_name', 'email', 'username'])
    except IntegrityError:
        return JsonResponse({'status': 'error', 'errors': {
            'email': 'This email is already registered.',
        }}, status=409)

    return JsonResponse({
        'status': 'success',
        'profile': {
            'full_name': request.user.full_name,
            'email': request.user.email,
        }
    })


@login_required
@require_http_methods(["POST"])
def settings_password_update_view(request):
    """Update account password while preserving active session."""
    current_password = request.POST.get('current_password') or ''
    new_password = request.POST.get('new_password') or ''
    confirm_password = request.POST.get('confirm_password') or ''
    errors = {}

    if not current_password:
        errors['current_password'] = 'Current password is required.'
    elif not request.user.check_password(current_password):
        errors['current_password'] = 'Current password is incorrect.'

    if not new_password:
        errors['new_password'] = 'New password is required.'
    else:
        try:
            validate_account_password(new_password, user=request.user)
        except ValidationError as exc:
            errors['new_password'] = ' '.join(exc.messages)

    if not confirm_password:
        errors['confirm_password'] = 'Please confirm your new password.'
    elif new_password != confirm_password:
        errors['confirm_password'] = 'Passwords do not match.'

    if errors:
        return JsonResponse({'status': 'error', 'errors': errors}, status=400)

    request.user.set_password(new_password)
    request.user.save(update_fields=['password'])
    update_session_auth_hash(request, request.user)
    index_session(request, request.user)

    return JsonResponse({'status': 'success'})


@login_required
@require_http_methods(["POST"])
def settings_preferences_update_view(request):
    """Persist simple user preferences in the authenticated session."""
    preferences = _preferences(request)
    errors = {}
    if 'theme' in request.POST:
        theme = request.POST['theme'].strip().lower()
        if theme not in {'light', 'dark', 'system'}:
            errors['theme'] = 'Choose light, dark or system.'
        else:
            preferences['theme'] = theme
    for field in ('email_notifications', 'reduced_motion'):
        if field in request.POST:
            value = request.POST[field].strip().lower()
            if value in {'true', '1', 'on', 'yes'}:
                preferences[field] = True
            elif value in {'false', '0', 'off', 'no', ''}:
                preferences[field] = False
            else:
                errors[field] = 'Choose true or false.'
    if errors:
        return JsonResponse({'status': 'error', 'errors': errors}, status=400)
    request.session['preferences'] = preferences
    request.session.modified = True

    return JsonResponse({
        'status': 'success',
        'preferences': request.session['preferences']
    })


@login_required
@require_http_methods(["POST"])
def settings_revoke_session_view(request):
    """Revoke one active session, or all non-current sessions."""
    revoke_all = (request.POST.get('revoke_all') or 'false').lower() == 'true'
    target_session_key = (request.POST.get('session_key') or '').strip()

    user_session_keys = {
        _session_identifier(session.session_key): session.session_key
        for session in Session.objects.filter(accountsession__user=request.user, expire_date__gte=timezone.now())
    }

    if revoke_all:
        deleted = 0
        for session_key in user_session_keys.values():
            if session_key == request.session.session_key:
                continue
            Session.objects.filter(session_key=session_key).delete()
            deleted += 1

        return JsonResponse({'status': 'success', 'revoked_count': deleted})

    if not target_session_key:
        return JsonResponse({'status': 'error', 'message': 'No session provided.'}, status=400)

    if target_session_key == _session_identifier(request.session.session_key):
        return JsonResponse({'status': 'error', 'message': 'Cannot revoke current session.'}, status=400)

    if target_session_key not in user_session_keys:
        return JsonResponse({'status': 'error', 'message': 'Session not found.'}, status=404)

    Session.objects.filter(session_key=user_session_keys[target_session_key]).delete()
    return JsonResponse({'status': 'success', 'revoked_count': 1})
    
