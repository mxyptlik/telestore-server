"""HTTP handling of split receipts (chunk_mode='split').

Called from files/views.py; legacy sequential and parallel receipts never come
here. The protocol is the Stage 1 parallel protocol plus:

* the receipt advertises ``part_size``, ``part_window``, ``part_count`` and
  ``window_end`` (the first byte the server refuses right now);
* a chunk ending beyond ``window_end`` gets 429 ``part_window_full`` with
  Retry-After, and nothing is written (INV-PRT-006);
* completion answers 202 with ``status: finalizing``; the client polls the
  receipt until it is ``completed`` (with the file) or ``failed``.
"""
from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.utils import timezone

from core.models import ResumableUpload, StoredFilePart
from files import parallel_chunks
from files.upload_slots import chunk_slots

from . import config, pipeline

WINDOW_RETRY_SECONDS = 2


def payload(upload):
    ranges = parallel_chunks.normalize_ranges(upload.received_ranges)
    count = pipeline.upload_part_count(upload)
    parts = StoredFilePart.objects.filter(upload=upload)
    body = {
        'upload_id': str(upload.pk),
        'status': upload.status,
        'offset': parallel_chunks.contiguous_prefix(ranges),
        'size_bytes': upload.expected_size_bytes,
        'chunk_max_bytes': settings.UPLOAD_RESUMABLE_CHUNK_MAX_BYTES,
        'expires_at': upload.expires_at.isoformat(),
        'task_id': None,
        'job_id': None,
        'supports_parallel_chunks': True,
        'max_parallel_chunks': settings.UPLOAD_RESUMABLE_MAX_PARALLEL_CHUNKS,
        'chunk_mode': ResumableUpload.MODE_SPLIT,
        'received_ranges': ranges[:2048],
        'received_ranges_truncated': len(ranges) > 2048,
        'received_bytes': parallel_chunks.total_bytes(ranges),
        'part_size': upload.part_size,
        'part_window': upload.part_window,
        'part_count': count,
        'window_end': pipeline.window_end(upload) if upload.status == ResumableUpload.STATUS_RECEIVING
        else upload.expected_size_bytes,
        'parts_stored': parts.filter(state=StoredFilePart.STATE_STORED).count(),
        'parts_failed': pipeline.parked_parts(upload).count(),
    }
    if upload.expected_sha256:
        body['sha256'] = upload.expected_sha256
    if upload.error_code:
        body['error_code'] = upload.error_code
    if upload.status == ResumableUpload.STATUS_COMPLETED and upload.result_file_id:
        stored = upload.result_file
        body.update({'file_id': stored.file_id, 'filename': stored.display_name or stored.original_filename,
                     'mime_type': stored.mime_type, 'stored_size_bytes': stored.size_bytes,
                     'sha256': stored.content_sha256 or body.get('sha256', '')})
    return body


def _error(upload, code, message, status, **headers):
    response = JsonResponse({**payload(upload), 'error': message, 'code': code, 'status': 'error'}, status=status)
    response['Upload-Offset'] = str(parallel_chunks.contiguous_prefix(upload.received_ranges))
    for name, value in headers.items():
        response[name.replace('_', '-')] = value
    return response


def receipt_request(request, receipts, upload, api_key=None):
    """HEAD / GET / DELETE / PATCH on a split receipt."""
    if upload.status == ResumableUpload.STATUS_RECEIVING and upload.expires_at <= timezone.now():
        receipts.filter(pk=upload.pk, status=ResumableUpload.STATUS_RECEIVING).update(
            status=ResumableUpload.STATUS_EXPIRED, updated_at=timezone.now())
        pipeline.schedule_pump(upload.pk)
        upload.refresh_from_db()
    if request.method == 'HEAD':
        body = payload(upload)
        response = HttpResponse(status=204)
        response['Upload-Offset'] = str(body['offset'])
        response['Upload-Length'] = str(upload.expected_size_bytes)
        response['Upload-Status'] = upload.status
        response['Upload-Task-Id'] = ''
        response['Upload-Job-Id'] = ''
        response['Upload-Chunk-Max-Bytes'] = str(settings.UPLOAD_RESUMABLE_CHUNK_MAX_BYTES)
        response['Upload-Chunk-Mode'] = ResumableUpload.MODE_SPLIT
        response['Upload-Max-Parallel-Chunks'] = str(settings.UPLOAD_RESUMABLE_MAX_PARALLEL_CHUNKS)
        response['Upload-Received-Bytes'] = str(body['received_bytes'])
        response['Upload-Part-Size'] = str(upload.part_size)
        response['Upload-Part-Window'] = str(upload.part_window)
        response['Upload-Window-End'] = str(body['window_end'])
        if upload.expected_sha256:
            response['Upload-SHA256'] = upload.expected_sha256
        response['Cache-Control'] = 'private, no-store'
        return response
    if request.method == 'GET':
        response = JsonResponse(payload(upload))
        response['Cache-Control'] = 'private, no-store'
        return response
    if request.method == 'DELETE':
        return discard(receipts, upload)
    if upload.status == ResumableUpload.STATUS_EXPIRED:
        return JsonResponse({'error': 'Upload receipt has expired', 'status': 'error'}, status=410)
    if upload.status != ResumableUpload.STATUS_RECEIVING:
        return _error(upload, 'not_receiving', 'This upload is no longer receiving chunks', 409)
    if api_key is not None and request.content_type != 'application/offset+octet-stream':
        return JsonResponse({'error': 'Upload chunks must use application/offset+octet-stream.', 'status': 'error'},
                            status=415)
    try:
        offset = int(request.headers.get('Upload-Offset', ''))
    except ValueError:
        return JsonResponse({'error': 'Upload-Offset header is required', 'status': 'error'}, status=400)
    from files.views import user_chunks_busy
    with chunk_slots.hold(upload.user_id, settings.UPLOAD_USER_MAX_PARALLEL_CHUNKS) as admitted:
        if not admitted:
            return user_chunks_busy(upload)
        chunk = request.read(settings.UPLOAD_RESUMABLE_CHUNK_MAX_BYTES + 1)
        if not chunk or len(chunk) > settings.UPLOAD_RESUMABLE_CHUNK_MAX_BYTES:
            return JsonResponse({'error': 'Invalid or oversized upload chunk', 'status': 'error'}, status=400)
        return upload_chunk(receipts, upload, offset, chunk)


def upload_chunk(receipts, upload, start, chunk):
    from files.views import _parallel_upload_chunk
    end = start + len(chunk)
    if 0 <= start and end <= upload.expected_size_bytes:
        if not parallel_chunks.covers(upload.received_ranges, start, end):
            limit = pipeline.window_end(upload)
            if end > limit:
                # INV-PRT-006: refuse instead of filling the disk.
                return _error(upload, 'part_window_full',
                              'The server is still storing earlier parts; retry this chunk shortly.', 429,
                              Retry_After=str(WINDOW_RETRY_SECONDS))
    response = _parallel_upload_chunk(
        receipts, upload, start, chunk,
        write=lambda current, offset, data: pipeline.write_chunk(current, offset, data),
        respond=payload)
    if response.status_code == 200:
        now = timezone.now()
        receipts.filter(pk=upload.pk, status=ResumableUpload.STATUS_RECEIVING).update(
            expires_at=now + timedelta(seconds=settings.UPLOAD_RESUMABLE_TTL_SECONDS))
        current = receipts.filter(pk=upload.pk).first()
        if current is not None and any(
                parallel_chunks.covers(current.received_ranges, span.offset, span.offset + span.size)
                for span in StoredFilePart.objects.filter(upload=upload, state=StoredFilePart.STATE_MISSING,
                                                          offset__lt=end, offset__gte=start - upload.part_size)):
            pipeline.schedule_pump(upload.pk)
    return response


def discard(receipts, upload):
    with transaction.atomic():
        upload = receipts.select_for_update().get(pk=upload.pk)
        if upload.status in (ResumableUpload.STATUS_COMPLETED, ResumableUpload.STATUS_FINALIZING):
            return _error(upload, 'not_receiving', 'This upload was already accepted and cannot be discarded.', 409)
        if upload.status == ResumableUpload.STATUS_RECEIVING:
            receipts.filter(pk=upload.pk).update(
                status=ResumableUpload.STATUS_EXPIRED, expires_at=min(upload.expires_at, timezone.now()),
                inflight_ranges=[], range_version=upload.range_version + 1, updated_at=timezone.now())
    pipeline.schedule_pump(upload.pk)
    return HttpResponse(status=204)


def complete(receipts, upload_id, client_digest=''):
    try:
        upload = receipts.get(pk=upload_id)
    except ResumableUpload.DoesNotExist:
        return JsonResponse({'error': 'Upload receipt not found', 'status': 'error'}, status=404)
    if upload.status == ResumableUpload.STATUS_RECEIVING and upload.expires_at <= timezone.now():
        return JsonResponse({'error': 'Upload receipt has expired', 'status': 'error'}, status=410)
    if upload.status == ResumableUpload.STATUS_EXPIRED:
        return JsonResponse({'error': 'Upload receipt has expired', 'status': 'error'}, status=410)
    if upload.status == ResumableUpload.STATUS_FAILED:
        return _error(upload, upload.error_code or 'upload_failed',
                      'This upload failed verification. Upload the file again.', 409)
    if upload.status == ResumableUpload.STATUS_RECEIVING:
        if parallel_chunks.missing_ranges(upload.received_ranges, upload.expected_size_bytes):
            return _error(upload, 'incomplete', 'Upload is incomplete or expired', 409)
        pipeline.request_finalize(upload.pk, client_digest if not upload.expected_sha256 else '')
    pipeline.schedule_pump(upload.pk)
    upload.refresh_from_db()
    return JsonResponse(payload(upload), status=202)


def split_requested(payload_in, user, expected_size) -> bool:
    """Split mode: the flag is on for this account, the client sends parallel
    chunks, and it asked for parts or the file is larger than one message."""
    if not isinstance(payload_in, dict) or payload_in.get('parallel') is not True:
        return False
    if not settings.UPLOAD_RESUMABLE_PARALLEL_ENABLED or not config.split_enabled_for(user):
        return False
    from core.staging import upload_file_limit
    return payload_in.get('split') is True or expected_size > upload_file_limit()


def size_rejection(user, size):
    limit = config.max_file_bytes(user)
    if size <= 0:
        return JsonResponse({'status': 'error', 'code': 'file_empty',
                             'error': 'Choose a file with at least one byte.'}, status=400)
    if size > limit:
        return JsonResponse({'status': 'error', 'code': 'file_size_limit',
                             'error': f'This deployment allows uploads of up to {limit:,} bytes.',
                             'max_file_bytes': limit}, status=400)
    return None
