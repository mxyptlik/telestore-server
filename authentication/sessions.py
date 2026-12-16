from .models import AccountSession


def index_session(request, user, **kwargs):
    if request.session.session_key is None:
        request.session.save()
    AccountSession.objects.update_or_create(session_id=request.session.session_key, defaults={'user': user})
