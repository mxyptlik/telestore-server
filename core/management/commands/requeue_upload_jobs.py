from django.core.management.base import BaseCommand

from core.models import UploadJob
from core.staging import StagingError
from files.views import retained_staging_exists, retry_upload_job


class Command(BaseCommand):
    help = "Retry failed jobs with retained staging; never redispatch active work."

    def add_arguments(self, parser):
        parser.add_argument(
            "--status",
            action="append",
            choices=[UploadJob.STATUS_PENDING, UploadJob.STATUS_FAILED],
            help="Status to requeue. May be provided multiple times. Defaults to pending and failed.",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=50,
            help="Maximum number of jobs to requeue.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Show matching jobs without dispatching them.",
        )

    def handle(self, *args, **options):
        statuses = options["status"] or [UploadJob.STATUS_FAILED]
        limit = options["limit"]
        dry_run = options["dry_run"]

        queryset = (
            UploadJob.objects.filter(status__in=statuses, stored_file__isnull=True)
            .select_related("user", "api_key", "channel")
            .order_by("created_at")
        )

        scanned = 0
        requeued = 0
        skipped = 0
        failed = 0

        for upload_job in queryset[:limit]:
            scanned += 1
            try:
                retained = retained_staging_exists(upload_job)
            except StagingError:
                failed += 1
                self.stdout.write(self.style.ERROR(f"Unable to verify staged content for job {upload_job.id}"))
                continue
            if not retained:
                skipped += 1
                self.stdout.write(
                    self.style.WARNING(
                        f"Skipping job {upload_job.id}: staged file is missing ({upload_job.staged_path})"
                    )
                )
                continue

            if dry_run:
                self.stdout.write(
                    f"Would requeue job {upload_job.id}: {upload_job.original_filename} "
                    f"({upload_job.status}, {upload_job.size_bytes} bytes)"
                )
                continue

            try:
                task = retry_upload_job(upload_job)
                requeued += 1
                self.stdout.write(
                    self.style.SUCCESS(f"Requeued job {upload_job.id} as task {task.id}")
                )
            except ValueError:
                skipped += 1
                self.stdout.write(f"Skipping active or completed job {upload_job.id}")
            except Exception:
                failed += 1
                self.stdout.write(
                    self.style.ERROR(f"Failed to requeue job {upload_job.id}")
                )

        self.stdout.write(
            f"Scanned={scanned} requeued={requeued} skipped={skipped} failed={failed} dry_run={dry_run}"
        )
