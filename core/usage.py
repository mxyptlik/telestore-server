"""Personal storage inventory, distinct from platform request telemetry."""
from datetime import timedelta, timezone as dt_timezone

from django.contrib.auth.decorators import login_required
from django.db.models import Count, Sum, Q
from django.db.models.functions import TruncDate
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_GET

from .models import StoredFile


@login_required
@require_GET
def storage_usage(request):
    now = timezone.now().astimezone(dt_timezone.utc)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = midnight - timedelta(days=29)
    files = StoredFile.objects.filter(uploader=request.user)
    summary = files.aggregate(
        file_count=Count('id'), used_bytes=Sum('size_bytes'),
        added_today=Count('id', filter=Q(created_at__gte=midnight)),
        added_week=Count('id', filter=Q(created_at__gte=now - timedelta(days=7))),
        added_month=Count('id', filter=Q(created_at__gte=now - timedelta(days=30))),
    )
    summary['used_bytes'] = summary['used_bytes'] or 0
    from files.quota import quota_bytes, stored_bytes
    quota = quota_bytes()
    if quota:
        # Only when a quota is configured. Quota usage includes the recycle
        # bin, which still holds restorable bytes.
        summary['quota_bytes'] = quota
        summary['quota_used_bytes'] = stored_bytes(request.user)
    counts = dict(files.filter(created_at__gte=start)
        .annotate(day=TruncDate('created_at', tzinfo=dt_timezone.utc))
        .values('day').annotate(count=Count('id')).values_list('day', 'count'))
    daily = [{'date': (start + timedelta(days=i)).date().isoformat(),
              'count': counts.get((start + timedelta(days=i)).date(), 0)} for i in range(30)]
    types = list(files.values('mime_type').annotate(count=Count('id'))
                 .order_by('-count', 'mime_type')[:5])
    distribution = [{'label': item['mime_type'] or 'Unknown', 'count': item['count']} for item in types]
    other = summary['file_count'] - sum(item['count'] for item in distribution)
    if other:
        distribution.append({'label': 'Other', 'count': other})
    recent = [{'file_id': f.file_id, 'name': f.display_name or f.original_filename,
               'size_bytes': f.size_bytes, 'created_at': f.created_at.isoformat(),
               'source': f.api_key.name if f.api_key else None}
              for f in files.select_related('api_key').order_by('-created_at', '-pk')[:10]]
    response = JsonResponse({'summary': summary, 'daily': daily, 'file_types': distribution, 'recent': recent})
    response['Cache-Control'] = 'private, no-store'
    return response
