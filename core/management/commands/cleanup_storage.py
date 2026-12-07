from django.core.management.base import BaseCommand

from core.maintenance import (
    cleanup_expired_recordings,
    cleanup_missing_recordings,
    cleanup_missing_snapshots,
    ensure_recording_copies,
)


class Command(BaseCommand):
    help = "Cleanup expired recordings and remove missing snapshot/recording rows."

    def handle(self, *args, **options):
        removed_expired = cleanup_expired_recordings()
        removed_missing_recordings = cleanup_missing_recordings()
        removed_missing_snapshots = cleanup_missing_snapshots()
        repaired_copies = ensure_recording_copies()

        self.stdout.write(
            self.style.SUCCESS(
                "Cleanup done: expired recordings %s, missing recordings %s, missing snapshots %s, repaired copies %s"
                % (
                    removed_expired,
                    removed_missing_recordings,
                    removed_missing_snapshots,
                    repaired_copies,
                )
            )
        )
