from django.conf import settings
from django.core.cache import cache
from django.core.management.base import BaseCommand

from core.maintenance import (
    cleanup_expired_recordings,
    cleanup_missing_recordings,
    cleanup_missing_snapshots,
    compute_recording_stats,
    compute_storage_stats,
    ensure_recording_copies,
    sync_recordings_from_files,
)


def _setting_int(name: str, default: int) -> int:
    try:
        return int(getattr(settings, name, default))
    except (TypeError, ValueError):
        return default


class Command(BaseCommand):
    help = "Run maintenance tasks (cleanup, sync, stats cache warm)."

    def add_arguments(self, parser):
        parser.add_argument("--no-clean", action="store_true", help="Skip cleanup tasks.")
        parser.add_argument("--no-sync", action="store_true", help="Skip recording sync.")
        parser.add_argument("--no-cache", action="store_true", help="Skip cache warm.")
        parser.add_argument(
            "--stats-days",
            nargs="*",
            type=int,
            default=[7, 30],
            help="Days list for recording stats cache.",
        )
        parser.add_argument(
            "--cleanup-limit",
            type=int,
            default=None,
            help="Limit rows processed by cleanup tasks.",
        )
        parser.add_argument(
            "--sync-limit",
            type=int,
            default=None,
            help="Limit files processed by sync task.",
        )

    def handle(self, *args, **options):
        cleanup_limit = options["cleanup_limit"]
        sync_limit = options["sync_limit"]

        if not options["no_clean"]:
            removed_expired = cleanup_expired_recordings(limit=cleanup_limit or 200)
            removed_missing_recordings = cleanup_missing_recordings(limit=cleanup_limit or 200)
            removed_missing_snapshots = cleanup_missing_snapshots(limit=cleanup_limit or 300)
            repaired_copies = ensure_recording_copies(limit=cleanup_limit or 200)
            self.stdout.write(
                self.style.SUCCESS(
                    "Cleanup: expired=%s missing_recordings=%s missing_snapshots=%s repaired_copies=%s"
                    % (
                        removed_expired,
                        removed_missing_recordings,
                        removed_missing_snapshots,
                        repaired_copies,
                    )
                )
            )

        if not options["no_sync"]:
            sync_recordings_from_files(limit=sync_limit or 200)
            self.stdout.write(self.style.SUCCESS("Sync: recordings backfill done"))

        if not options["no_cache"]:
            stats_ttl = _setting_int("STATS_CACHE_SECONDS", 60)
            storage_ttl = _setting_int("STORAGE_CACHE_SECONDS", 60)
            cache.set("storage:stats", compute_storage_stats(), storage_ttl)

            days_list = options["stats_days"] or []
            for raw_days in days_list:
                try:
                    days = int(raw_days)
                except (TypeError, ValueError):
                    continue
                days = max(1, min(days, 30))
                cache.set(f"recording_stats:{days}", compute_recording_stats(days), stats_ttl)

            self.stdout.write(self.style.SUCCESS("Cache: storage and recording stats warmed"))
