from django.contrib.auth.decorators import login_required
from django.http import JsonResponse, HttpResponse
from django.views.decorators.http import require_http_methods
from datetime import timedelta
from django.db.models import Sum, Count, Q
from django.db.models.functions import TruncDate
from .models import APIKey, StoredFile
from django.utils import timezone
from django.core.cache import cache
import os
from django.conf import settings




@login_required
def dashboard_home_json(request):
    """JSON data for dashboard home, matching template context."""
    files_qs = StoredFile.objects.filter(uploader=request.user).order_by('-created_at')
    total_files = files_qs.count()
    total_storage = files_qs.aggregate(total=Sum('size_bytes')).get('total') or 0

    storage_limit = 2 * 1024 * 1024 * 1024
    storage_percentage = min((total_storage / storage_limit) * 100 if storage_limit else 0, 100)

    now = timezone.now()
    monthly_upload_count = files_qs.filter(
        created_at__year=now.year,
        created_at__month=now.month,
    ).count()

    recent_files = []
    for f in files_qs[:10]:
        recent_files.append({
            'original_filename': f.original_filename,
            'size_bytes': f.size_bytes,
            'created_at': f.created_at.isoformat(),
            'mime_type': f.mime_type,
            'view_url': f.view_url(request),
            'download_url': f.download_url(request),
        })

    return JsonResponse({
        'total_files': total_files,
        'total_storage': total_storage,
        'storage_percentage': round(storage_percentage, 1),
        'monthly_upload_count': monthly_upload_count,
        'account_status': 'Active',
        'recent_files': recent_files,
    })
    
@login_required
def api_key_page_json(request):
    """JSON data for API keys page."""
    api_keys = APIKey.objects.filter(user=request.user).order_by('-created_at')
    payload = []
    for key in api_keys:
        payload.append({
            'id': key.id,
            'name': key.name,
            'created_at': key.created_at.isoformat(),
            'last_used': key.last_used.isoformat() if key.last_used else None,
            'masked_key': key.masked_key(),
            'prefix': key.prefix,
            'last_four': key.last_four,
        })

    return JsonResponse({'api_keys': payload})


@login_required
def client_library_docs_json(request):
    """Minimal docs endpoint; frontend renders static docs content."""
    return JsonResponse({'status': 'success'})


@login_required
def analytics_page_json(request):
    """JSON data for analytics page, matching template context."""
    cache_key = f"analytics_page_json_v1:{request.user.id}"
    cached_payload = cache.get(cache_key)
    if cached_payload is not None:
        return JsonResponse(cached_payload)

    now = timezone.now()
    files_qs = StoredFile.objects.filter(uploader=request.user)
    week_start = now - timedelta(days=7)
    month_start = now - timedelta(days=30)

    aggregate_stats = files_qs.aggregate(
        calls_today=Count('id', filter=Q(created_at__date=now.date())),
        calls_week=Count('id', filter=Q(created_at__gte=week_start)),
        calls_month=Count('id', filter=Q(created_at__gte=month_start)),
        bandwidth_used=Sum('size_bytes'),
    )
    calls_today = aggregate_stats.get('calls_today') or 0
    calls_week = aggregate_stats.get('calls_week') or 0
    calls_month = aggregate_stats.get('calls_month') or 0
    bandwidth_used = aggregate_stats.get('bandwidth_used') or 0

    date_counts = {
        row['day']: row['total']
        for row in files_qs.filter(created_at__gte=now - timedelta(days=29))
        .annotate(day=TruncDate('created_at'))
        .values('day')
        .annotate(total=Count('id'))
        .order_by('day')
    }

    calls_over_time = []
    max_count = 0
    for offset in range(29, -1, -1):
        day = (now - timedelta(days=offset)).date()
        count = int(date_counts.get(day, 0))
        max_count = max(max_count, count)
        calls_over_time.append({
            'label': day.strftime('%b %d'),
            'count': count,
            'height': 0,
        })

    for point in calls_over_time:
        point['height'] = (point['count'] / max_count * 100) if max_count else 0

    mime_distribution_raw = list(
        files_qs.values('mime_type')
        .annotate(total=Count('id'))
        .order_by('-total')[:6]
    )
    dist_total = sum(item['total'] for item in mime_distribution_raw) or 1
    mime_distribution = [
        {
            'label': item['mime_type'] or 'unknown',
            'count': item['total'],
            'percentage': round(item['total'] / dist_total * 100, 1),
        }
        for item in mime_distribution_raw
    ]

    endpoint_stats = [
        {
            'endpoint': '/files/upload/',
            'method': 'POST',
            'count': calls_month,
            'avg_ms': 'N/A',
        },
    ]

    recent_logs = []
    recent_files_qs = files_qs.select_related('api_key').order_by('-created_at')[:15]
    for file_obj in recent_files_qs:
        recent_logs.append({
            'timestamp': file_obj.created_at.isoformat(),
            'endpoint': '/files/upload/',
            'method': 'POST',
            'status_code': 201,
            'response_time': 'N/A',
            'source': file_obj.api_key.name if (file_obj.api_key and file_obj.api_key.name) else ('API Key' if file_obj.api_key else 'Web Dashboard'),
        })

    payload = {
        'calls_today': calls_today,
        'calls_week': calls_week,
        'calls_month': calls_month,
        'bandwidth_used': bandwidth_used,
        'avg_response_time': 'N/A',
        'calls_over_time': calls_over_time,
        'calls_over_time_first_label': calls_over_time[0]['label'] if calls_over_time else '',
        'calls_over_time_last_label': calls_over_time[-1]['label'] if calls_over_time else '',
        'mime_distribution': mime_distribution,
        'endpoint_stats': endpoint_stats,
        'recent_logs': recent_logs,
    }
    # Keep short TTL so dashboard feels fresh while avoiding repeated expensive queries.
    cache.set(cache_key, payload, timeout=20)
    return JsonResponse(payload)

@login_required
def generate_api_key(request):
    """Generate a new API key for the user"""
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Only POST allowed'}, status=405)

    key_name = request.POST.get('keyName', 'Default')
    if len(key_name) > 100:
        return JsonResponse({'status': 'error', 'message': 'Key name must be 100 characters or fewer.'}, status=400)

    raw_key = APIKey.generate_key()
    api_key = APIKey(
        user=request.user,
        name=key_name
    )
    api_key.set_key(raw_key)
    api_key.save()

    return JsonResponse({
        'status': 'success',
        'id': api_key.id,
        'key': raw_key,
        'name': api_key.name,
        'created_at': api_key.created_at.isoformat(),
        'masked_key': api_key.masked_key(),
        'prefix': api_key.prefix,
        'last_four': api_key.last_four,
    })

@login_required
@require_http_methods(["POST", "DELETE"])
def delete_api_key(request):
    """Delete an API key"""
    if request.method == "DELETE":
        key_id = request.GET.get('id')
    else:
        key_id = request.POST.get('key_id')
    
    if not key_id:
        return JsonResponse({'status': 'error', 'message': 'No key ID provided'}, status=400)
    
    try:
        if isinstance(key_id, str) and not key_id.isdigit():
            return JsonResponse({'status': 'error', 'message': 'Invalid ID format'}, status=400)

        api_key = APIKey.objects.get(id=key_id, user=request.user)
        api_key.delete()
        
        return JsonResponse({'status': 'success', 'message': 'API key deleted successfully'})
    
    except APIKey.DoesNotExist:
        return JsonResponse({'status': 'error', 'message': 'API key not found'}, status=404)

def serve_react_app(request, *args, **kwargs):
    """Catch-all view to serve the React SPA index.html."""
    index_path = os.path.join(settings.BASE_DIR, 'frontend', 'dist', 'index.html')
    try:
        with open(index_path, 'r', encoding='utf-8') as f:
            return HttpResponse(f.read())
    except FileNotFoundError:
        return HttpResponse("React frontend build not found. Run 'npm run build' in the frontend directory.", status=501)
