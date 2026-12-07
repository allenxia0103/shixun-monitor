from django.core.management.base import BaseCommand
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

from core.models import Event


def _parse_time(value: str, *, end: bool = False):
    text = str(value or "").strip()
    if not text:
        return None
    dt = parse_datetime(text) or parse_date(text)
    if not dt:
        return None
    if not isinstance(dt, timezone.datetime):
        dt = timezone.datetime.combine(
            dt,
            timezone.datetime.max.time() if end else timezone.datetime.min.time(),
        )
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt)
    return dt


class Command(BaseCommand):
    help = "Backfill evidence_chain for historical events."

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=0,
            help="Maximum events to process (0 means no limit).",
        )
        parser.add_argument(
            "--batch-size",
            type=int,
            default=200,
            help="Queryset iterator batch size.",
        )
        parser.add_argument(
            "--start",
            type=str,
            default="",
            help="Start datetime/date (inclusive), e.g. 2026-03-01 or 2026-03-01T00:00:00+08:00.",
        )
        parser.add_argument(
            "--end",
            type=str,
            default="",
            help="End datetime/date (inclusive), e.g. 2026-03-06.",
        )
        parser.add_argument(
            "--event-type",
            type=str,
            default="",
            help="Optional event_type filter.",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Rewrite evidence_chain even if already exists.",
        )
        parser.add_argument(
            "--include-recordings",
            action="store_true",
            help="Include recording digests in chain when source_event has recordings.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Only count candidates, do not write DB.",
        )

    def handle(self, *args, **options):
        # Lazy import avoids loading API layer at command discovery stage.
        from api.views import _upsert_event_evidence_chain

        limit = max(0, int(options.get("limit") or 0))
        batch_size = max(20, min(2000, int(options.get("batch_size") or 200)))
        include_recordings = bool(options.get("include_recordings"))
        force = bool(options.get("force"))
        dry_run = bool(options.get("dry_run"))
        event_type = str(options.get("event_type") or "").strip().lower()

        start_dt = _parse_time(options.get("start") or "", end=False)
        end_dt = _parse_time(options.get("end") or "", end=True)
        if (options.get("start") or "").strip() and not start_dt:
            self.stderr.write(self.style.ERROR("Invalid --start value"))
            return
        if (options.get("end") or "").strip() and not end_dt:
            self.stderr.write(self.style.ERROR("Invalid --end value"))
            return
        if start_dt and end_dt and end_dt < start_dt:
            self.stderr.write(self.style.ERROR("--end must be >= --start"))
            return

        qs = Event.objects.select_related("device").order_by("-occurred_at", "-id")
        if start_dt:
            qs = qs.filter(occurred_at__gte=start_dt)
        if end_dt:
            qs = qs.filter(occurred_at__lte=end_dt)
        if event_type:
            qs = qs.filter(event_type=event_type)
        if include_recordings:
            qs = qs.prefetch_related("recordings")
        if limit > 0:
            qs = qs[:limit]

        total = qs.count()
        scanned = 0
        updated = 0
        skipped = 0
        errors = 0
        missing = 0

        for event in qs.iterator(chunk_size=batch_size):
            scanned += 1
            extra = event.extra if isinstance(event.extra, dict) else {}
            existed = isinstance(extra.get("evidence_chain"), dict)
            if existed:
                if not force:
                    skipped += 1
                    continue
            else:
                missing += 1

            if dry_run:
                updated += 1
                continue

            try:
                _upsert_event_evidence_chain(
                    event,
                    include_recordings=include_recordings,
                )
                updated += 1
            except Exception:
                errors += 1

            if scanned % 500 == 0:
                self.stdout.write(
                    f"[progress] scanned={scanned} updated={updated} skipped={skipped} errors={errors}"
                )

        self.stdout.write(
            self.style.SUCCESS(
                "Backfill evidence_chain done: "
                f"total={total} scanned={scanned} updated={updated} skipped={skipped} "
                f"missing={missing} errors={errors} "
                f"(force={int(force)} include_recordings={int(include_recordings)} dry_run={int(dry_run)})"
            )
        )
