import json
import logging
import time
from django.db import DatabaseError
from django.db.models import F
from django.db.models.functions import Greatest
from django.utils import timezone
from core.models import APIKey, StoredFile, UploadJob
from .events import record_activity, record_file_completion, record_upload_completion
from .models import RequestMinute
from .streaming import instrument_stream

logger = logging.getLogger(__name__)
# View names, not paths: IDs, signed links and tokens cannot enter telemetry.
QUALIFYING = {'list_files', 'uploaded_files_page_json', 'file_library', 'file_metadata',
              'file_folders', 'file_folder_detail', 'view_file', 'download_file',
              'upload_file', 'upload_file_session', 'create_resumable_upload',
              'complete_resumable_upload', 'update_file_sharing', 'delete_file_api',
              'delete_file_session', 'file_restore', 'restore_file', 'file_trash'}
UPLOADS = {'upload_file', 'upload_file_session'}


class PlatformMetricsMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        start = time.monotonic()
        response = self.get_response(request)
        if not request.path.startswith(('/api/', '/files/', '/dashboard/', '/auth/')):
            return response
        match = getattr(request, 'resolver_match', None)
        route = (match.view_name if match else 'unmatched') or 'unmatched'
        account = request.user if request.user.is_authenticated else None
        source = 'web' if account else 'share'
        # Classification never persists the credential; authentication is only
        # attempted on responses which already passed the storage view's gate.
        if 200 <= response.status_code < 300 and request.headers.get('x-api-key'):
            try:
                key = APIKey.authenticate(request.headers.get('x-api-key'))
                if key:
                    account, source = key.user, 'sdk'
            except DatabaseError:
                source = None
        if (source is not None and request.method == 'GET' and response.streaming and
                response.status_code in (200, 206) and route in {'download_file', 'view_file'}):
            instrument_stream(response, source=source, mode='download' if route == 'download_file' else 'view')
        # Telemetry failure must not turn a successful storage action into 500.
        try:
            # Django names are application-authored, bounded low-cardinality labels.
            route = route[:100]
            elapsed = max(0, (time.monotonic() - start) * 1000)
            minute = timezone.now().replace(second=0, microsecond=0)
            bucket, _ = RequestMinute.objects.get_or_create(minute=minute, route=route,
                                                          status_family=response.status_code // 100)
            RequestMinute.objects.filter(pk=bucket.pk).update(
                count=F('count') + 1, total_ms=F('total_ms') + elapsed,
                max_ms=Greatest(F('max_ms'), elapsed))
            if route in QUALIFYING and 200 <= response.status_code < 300:
                if account:
                    record_activity(account, source)
                    if route in UPLOADS and not response.streaming and response.get('Content-Type', '').startswith('application/json'):
                        payload = json.loads(response.content)
                        if payload.get('status') == 'success' and payload.get('file_id'):
                            file = StoredFile.objects.filter(file_id=payload['file_id'], uploader=account).first()
                            if file:
                                job = UploadJob.objects.filter(stored_file=file).order_by('-created_at').first()
                                if job:
                                    record_upload_completion(job)
                                else:
                                    record_file_completion(file, source=source)
        except (DatabaseError, ValueError, TypeError):
            logger.warning('Platform telemetry write failed', exc_info=False)
        return response
