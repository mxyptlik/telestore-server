"""Bound Django's disk-backed multipart parser by size and disk capacity."""

from os.path import dirname

from django.core.files.uploadhandler import StopUpload, TemporaryFileUploadHandler

from core.staging import StagingCapacityError, ensure_disk_capacity, raise_if_disk_full, upload_file_limit


class DiskCapacityUploadHandler(TemporaryFileUploadHandler):
    def handle_raw_input(self, input_data, META, content_length, boundary, encoding=None):
        self.byte_limit = getattr(self.request, 'upload_parse_limit_bytes', None)
        match = self.request.resolver_match
        if self.byte_limit is None and match and match.url_name in ('upload_file', 'upload_file_session'):
            self.byte_limit = upload_file_limit()
        self.received_bytes = 0

    def new_file(self, *args, **kwargs):
        try:
            super().new_file(*args, **kwargs)
        except OSError as exc:
            self._abort_for_capacity(exc)

    def receive_data_chunk(self, raw_data, start):
        self.received_bytes += len(raw_data)
        if self.byte_limit is not None and self.received_bytes > self.byte_limit:
            self.request.upload_size_limit_exceeded = True
            raise StopUpload(connection_reset=False)
        try:
            ensure_disk_capacity(dirname(self.file.temporary_file_path()), len(raw_data))
            return super().receive_data_chunk(raw_data, start)
        except (StagingCapacityError, OSError) as exc:
            self._abort_for_capacity(exc)

    def file_complete(self, file_size):
        try:
            return super().file_complete(file_size)
        except OSError as exc:
            self._abort_for_capacity(exc)

    def _abort_for_capacity(self, error):
        if isinstance(error, OSError):
            try:
                raise_if_disk_full(error)
            except StagingCapacityError:
                pass
            else:
                raise error
        self.request.upload_storage_full = True
        # Django abandons and closes the partial file, then drains the remaining request.
        raise StopUpload(connection_reset=False) from error
