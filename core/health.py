from django.db import DatabaseError
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from core.models import User


@never_cache
@require_safe
def liveness(request):
    return JsonResponse({'status': 'alive'})


@never_cache
@require_safe
def readiness(request):
    try:
        # The user table must be readable even when onboarding is closed and it is empty.
        User.objects.exists()
    except DatabaseError:
        return JsonResponse({'status': 'unavailable'}, status=503)
    return JsonResponse({'status': 'ready'})
