"""Session-authenticated organisation without changing SDK/provider identities."""
import json
import uuid
from functools import wraps

from django.core import signing
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q, Sum, Value
from django.db.models.functions import Coalesce, Lower, NullIf
from django.http import JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_http_methods

from core.models import Folder, StoredFile, User
from .views import build_file_payload


def session_api(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({'error': 'Sign in to continue.'}, status=401)
        try:
            response = view(request, *args, **kwargs)
        except (ValueError, ValidationError, TypeError):
            response = JsonResponse({'error': 'Invalid request.'}, status=400)
        response['Cache-Control'] = 'private, no-store'
        return response
    return wrapped


def body(request, allowed):
    try:
        data = json.loads(request.body)
    except (ValueError, UnicodeDecodeError):
        raise ValueError('Invalid JSON')
    if not isinstance(data, dict) or not data or set(data) - allowed:
        raise ValueError('Unexpected fields')
    return data


def name(value):
    if not isinstance(value, str):
        raise ValueError('Invalid name')
    value = value.strip()
    if not value or len(value) > 255 or value in {'.', '..'} or any(ord(c) < 32 or c in '/\\' for c in value):
        raise ValueError('Invalid name')
    return value


def owned_folder(owner, folder_id):
    if folder_id is None:
        return None
    return Folder.objects.get(owner=owner, pk=uuid.UUID(str(folder_id)))


def folder_payload(folder):
    return {'id': str(folder.pk), 'name': folder.name,
            'parent_id': str(folder.parent_id) if folder.parent_id else None,
            'file_count': getattr(folder, 'active_count', 0)}


def file_payload(file, request):
    return {**build_file_payload(file, request), 'original_filename': file.original_filename,
            'display_name': file.display_name or file.original_filename,
            'folder_id': str(file.folder_id) if file.folder_id else None,
            'starred': file.starred, 'mime_type': file.mime_type,
            'size_bytes': file.size_bytes, 'created_at': file.created_at.isoformat(),
            'updated_at': file.updated_at.isoformat(),
            'api_key_name': file.api_key.name if file.api_key else None}


def folder_page(rows, limit, cursor, salt):
    if cursor:
        try:
            last_name, last_id = signing.loads(cursor, salt=salt)
        except signing.BadSignature as exc:
            raise ValueError('Invalid folder cursor') from exc
        rows = rows.filter(Q(name__gt=last_name) | Q(name=last_name, pk__gt=last_id))
    rows = list(rows.annotate(active_count=Count('files', filter=Q(files__deleted_at__isnull=True))).order_by('name', 'pk')[:limit + 1])
    cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]
        cursor = signing.dumps([last.name, str(last.pk)], salt=salt)
    return rows[:limit], cursor


@session_api
@require_http_methods(['GET'])
def library(request):
    query = request.GET.get('q', '').strip()
    view = request.GET.get('view', 'all')
    sort = request.GET.get('sort', 'modified')
    kind = request.GET.get('kind', '')
    folder_scope = request.GET.get('folder', '')
    limit = int(request.GET.get('limit', 50))
    if len(query) > 255 or view not in {'all', 'recent', 'shared', 'starred'} or sort not in {'modified', 'name'} or not 1 <= limit <= 100:
        raise ValueError('Invalid filters')
    if kind not in {'', 'all', 'image', 'video', 'audio', 'document', 'archive', 'other'}:
        raise ValueError('Invalid kind')
    current = None
    if folder_scope and folder_scope != 'root':
        try:
            current = owned_folder(request.user, folder_scope)
        except Folder.DoesNotExist:
            return JsonResponse({'error': 'Folder not found.'}, status=404)
    scope = [request.user.pk, query, view, sort, kind, folder_scope, limit]
    cursor = request.GET.get('cursor', '')
    if len(cursor) > 8192:
        raise ValueError('Invalid cursor')
    snapshot = timezone.now()
    after = None
    if cursor:
        try:
            state = signing.loads(cursor, salt='file-library-v1', max_age=3600)
            if state['scope'] != scope:
                raise ValueError('Cursor scope mismatch')
            snapshot = parse_datetime(state['snapshot'])
            after = state['after']
            if snapshot is None or not isinstance(after, list) or len(after) != 2:
                raise ValueError('Invalid cursor')
        except (signing.BadSignature, KeyError):
            raise ValueError('Invalid cursor')
    files = StoredFile.objects.filter(uploader=request.user, created_at__lte=snapshot)
    summary = StoredFile.objects.filter(uploader=request.user).aggregate(file_count=Count('id'), used_bytes=Coalesce(Sum('size_bytes'), 0))
    if folder_scope:
        files = files.filter(folder=current)
    if query:
        files = files.filter(Q(display_name__icontains=query) | Q(original_filename__icontains=query))
    if view == 'starred':
        files = files.filter(starred=True)
    if view == 'shared':
        files = files.filter(is_public=True).filter(Q(public_expires_at__isnull=True) | Q(public_expires_at__gt=timezone.now()))
    kinds = {'image': Q(mime_type__startswith='image/'), 'video': Q(mime_type__startswith='video/'),
             'audio': Q(mime_type__startswith='audio/'),
             'document': Q(mime_type='application/pdf') | Q(mime_type__startswith='text/') | Q(mime_type__icontains='document') | Q(mime_type__icontains='sheet') | Q(mime_type__icontains='presentation'),
             'archive': Q(mime_type__in=['application/zip', 'application/x-7z-compressed', 'application/x-rar-compressed', 'application/gzip', 'application/x-tar'])}
    if kind in kinds:
        files = files.filter(kinds[kind])
    elif kind == 'other':
        known = Q()
        for condition in kinds.values():
            known |= condition
        files = files.exclude(known)
    if sort == 'name':
        files = files.annotate(sort_name=Lower(Coalesce(NullIf('display_name', Value('')), F('original_filename'))))
        if after:
            files = files.filter(Q(sort_name__gt=after[0]) | Q(sort_name=after[0], pk__gt=after[1]))
        files = files.order_by('sort_name', 'pk')
    else:
        if after:
            timestamp = parse_datetime(after[0])
            if timestamp is None:
                raise ValueError('Invalid cursor timestamp')
            files = files.filter(Q(updated_at__lt=timestamp) | Q(updated_at=timestamp, pk__lt=after[1]))
        files = files.order_by('-updated_at', '-pk')
    page = list(files.select_related('api_key')[:limit + 1])
    has_more = len(page) > limit
    page = page[:limit]
    next_cursor = None
    if has_more:
        last = page[-1]
        next_cursor = signing.dumps({'scope': scope, 'snapshot': snapshot.isoformat(),
            'after': [last.sort_name if sort == 'name' else last.updated_at.isoformat(), last.pk]}, salt='file-library-v1', compress=True)
    folders = Folder.objects.filter(owner=request.user, parent=current).annotate(active_count=Count('files', filter=Q(files__deleted_at__isnull=True))).order_by('name', 'pk')
    if query:
        folders = folders.filter(name__icontains=query)
    if view != 'all':
        folders = folders.none()
    folder_rows, folder_cursor = folder_page(folders, 1000, request.GET.get('folders_cursor'), 'folder-library')
    breadcrumbs = []
    node = current
    seen = set()
    while node is not None:
        if node.pk in seen or len(seen) >= 100:
            raise ValueError('Invalid folder hierarchy')
        seen.add(node.pk)
        breadcrumbs.insert(0, folder_payload(node))
        node = Folder.objects.filter(owner=request.user, pk=node.parent_id).first() if node.parent_id else None
    return JsonResponse({'files': [file_payload(f, request) for f in page],
        'folders': [folder_payload(f) for f in folder_rows], 'folders_next_cursor': folder_cursor, 'current_folder': folder_payload(current) if current else None,
        'breadcrumbs': breadcrumbs, 'next_cursor': next_cursor, 'has_more': has_more,
        'storage_summary': summary})


@session_api
@require_http_methods(['GET', 'POST'])
def folders(request):
    if request.method == 'GET':
        limit = int(request.GET.get('limit', 1000))
        if not 1 <= limit <= 1000:
            raise ValueError('Invalid page size')
        rows = Folder.objects.filter(owner=request.user)
        rows, cursor = folder_page(rows, limit, request.GET.get('cursor'), 'folder-page')
        return JsonResponse({'folders': [folder_payload(f) for f in rows[:limit]], 'has_more': bool(cursor), 'next_cursor': cursor})
    data = body(request, {'name', 'parent_id'})
    try:
        with transaction.atomic():
            User.objects.select_for_update().get(pk=request.user.pk)
            parent = owned_folder(request.user, data.get('parent_id'))
            folder = Folder.objects.create(owner=request.user, name=name(data.get('name')), parent=parent)
    except Folder.DoesNotExist:
        return JsonResponse({'error': 'Folder not found.'}, status=404)
    except IntegrityError:
        return JsonResponse({'error': 'A folder with that name already exists.'}, status=409)
    return JsonResponse({'folder': folder_payload(folder)}, status=201)


@session_api
@require_http_methods(['PATCH', 'DELETE'])
def folder_detail(request, folder_id):
    try:
        with transaction.atomic():
            # Serialize hierarchy changes for one owner, including concurrent moves/deletes.
            User.objects.select_for_update().get(pk=request.user.pk)
            folder = Folder.objects.get(owner=request.user, pk=folder_id)
            if request.method == 'DELETE':
                # Retained trash files count as content, so restoring preserves location.
                if folder.children.exists() or StoredFile.all_objects.filter(folder=folder).exists():
                    return JsonResponse({'error': 'Move files and folders out before deleting this folder.'}, status=409)
                folder.delete()
                return JsonResponse({'deleted': True})
            data = body(request, {'name', 'parent_id'})
            if 'name' in data:
                folder.name = name(data['name'])
            if 'parent_id' in data:
                parent = owned_folder(request.user, data['parent_id'])
                node = parent
                seen = set()
                while node:
                    if node.pk == folder.pk or node.pk in seen or len(seen) >= 100:
                        return JsonResponse({'error': 'A folder cannot be moved into itself or a descendant.'}, status=409)
                    seen.add(node.pk)
                    node = owned_folder(request.user, node.parent_id) if node.parent_id else None
                folder.parent = parent
            folder.save()
    except Folder.DoesNotExist:
        return JsonResponse({'error': 'Folder not found.'}, status=404)
    except IntegrityError:
        return JsonResponse({'error': 'A folder with that name already exists.'}, status=409)
    return JsonResponse({'folder': folder_payload(folder)})


@session_api
@require_http_methods(['PATCH'])
def metadata(request, file_id):
    data = body(request, {'display_name', 'folder_id', 'starred'})
    try:
        with transaction.atomic():
            User.objects.select_for_update().get(pk=request.user.pk)
            file = StoredFile.objects.select_for_update(of=("self",)).select_related('api_key').get(uploader=request.user, file_id=file_id)
            if 'display_name' in data:
                file.display_name = name(data['display_name'])
            if 'folder_id' in data:
                file.folder = owned_folder(request.user, data['folder_id'])
            if 'starred' in data:
                if type(data['starred']) is not bool:
                    raise ValueError('Invalid starred value')
                file.starred = data['starred']
            file.save(update_fields=['display_name', 'folder', 'starred', 'updated_at'])
    except (StoredFile.DoesNotExist, Folder.DoesNotExist):
        return JsonResponse({'error': 'File or folder not found.'}, status=404)
    return JsonResponse({'file': file_payload(file, request)})
