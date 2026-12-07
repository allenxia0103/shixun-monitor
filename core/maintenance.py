import os
import re
import shutil
from datetime import datetime, timedelta, timezone as dt_timezone
from pathlib import Path
from urllib.parse import urlparse

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from core.models import Device, Event, Recording


def media_path_from_url(url: str) -> str | None:
    if not url:
        return None
    try:
        if url.startswith("http"):
            url = urlparse(url).path
        media_url = settings.MEDIA_URL.rstrip("/")
        if url.startswith(media_url):
            rel = url[len(media_url):].lstrip("/")
            return os.path.join(settings.MEDIA_ROOT, rel.replace("/", os.sep))
    except Exception:
        return None
    return None


def _to_media_url(abs_path: str) -> str:
    rel = os.path.relpath(abs_path, settings.MEDIA_ROOT).replace("\\", "/")
    return f"{settings.MEDIA_URL.rstrip('/')}/{rel}"


def _copy_policy_name() -> str:
    raw = str(
        getattr(
            settings,
            "RECORDING_COPY_POLICY",
            os.getenv("RECORDING_COPY_POLICY", "urgent_only"),
        )
    ).strip().lower()
    if raw in {"none", "off", "disabled", "0", "false"}:
        return "none"
    if raw in {"all", "all_levels"}:
        return "all"
    if raw in {"key", "key_levels", "important_up"}:
        return "key_levels"
    return "urgent_only"


def is_copy_required(level: int) -> bool:
    policy = _copy_policy_name()
    if policy == "none":
        return False
    if policy == "all":
        return level in {1, 2, 3}
    if policy == "key_levels":
        return level >= 2
    return level >= 3


def recording_abs_path(recording: Recording) -> str | None:
    if not recording or not recording.file_path:
        return None
    if recording.file_path.startswith("/") or recording.file_path.startswith("http"):
        return media_path_from_url(recording.file_path)
    if recording.device and recording.device.device_id:
        return os.path.join(
            settings.MEDIA_ROOT,
            "recordings",
            recording.device.device_id,
            recording.file_path,
        )
    return None


def recording_copy_abs_path(recording: Recording) -> str | None:
    primary_abs = recording_abs_path(recording)
    if not primary_abs:
        return None
    try:
        rel = os.path.relpath(primary_abs, settings.MEDIA_ROOT).replace("\\", "/")
    except Exception:
        return None
    prefix = "recordings/"
    if not rel.startswith(prefix):
        return None
    copy_rel = f"recordings_backup/{rel[len(prefix):]}"
    return os.path.join(settings.MEDIA_ROOT, copy_rel.replace("/", os.sep))


def recording_copy_url(recording: Recording) -> str | None:
    copy_abs = recording_copy_abs_path(recording)
    if not copy_abs:
        return None
    try:
        return _to_media_url(copy_abs)
    except Exception:
        return None


def ensure_recording_copy(recording: Recording) -> bool:
    if not recording or not is_copy_required(int(recording.level or 1)):
        return False
    primary_abs = recording_abs_path(recording)
    copy_abs = recording_copy_abs_path(recording)
    if not primary_abs or not copy_abs:
        return False
    if not os.path.exists(primary_abs):
        return False
    if os.path.exists(copy_abs):
        return False
    try:
        os.makedirs(os.path.dirname(copy_abs), exist_ok=True)
        shutil.copy2(primary_abs, copy_abs)
        return True
    except Exception:
        return False


def delete_recording_copy(recording: Recording) -> bool:
    copy_abs = recording_copy_abs_path(recording)
    if not copy_abs or not os.path.exists(copy_abs):
        return False
    try:
        os.remove(copy_abs)
        return True
    except OSError:
        return False


def ensure_recording_copies(limit: int = 200) -> int:
    try:
        qs = Recording.objects.select_related("device").order_by("-start_time")[:limit]
        repaired = 0
        for rec in qs:
            if ensure_recording_copy(rec):
                repaired += 1
        return repaired
    except Exception:
        return 0


def cleanup_missing_recordings(limit: int = 200) -> int:
    """Remove Recording rows if files are missing."""
    try:
        qs = Recording.objects.select_related("device").order_by("-start_time")[:limit]
        removed = 0
        for rec in qs:
            primary_abs = recording_abs_path(rec)
            if not primary_abs:
                continue
            if os.path.exists(primary_abs):
                ensure_recording_copy(rec)
                continue
            copy_abs = recording_copy_abs_path(rec)
            if copy_abs and os.path.exists(copy_abs):
                try:
                    os.makedirs(os.path.dirname(primary_abs), exist_ok=True)
                    shutil.copy2(copy_abs, primary_abs)
                    continue
                except Exception:
                    pass
            rec.delete()
            removed += 1
        return removed
    except Exception:
        return 0


def cleanup_expired_recordings(limit: int = 200) -> int:
    """Remove expired recordings (files + rows)."""
    try:
        now_time = timezone.now()
        qs = (
            Recording.objects.select_related("device")
            .filter(expire_at__isnull=False, expire_at__lt=now_time)
            .order_by("expire_at")[:limit]
        )
        removed = 0
        for rec in qs:
            primary_abs = recording_abs_path(rec)
            if primary_abs and os.path.exists(primary_abs):
                try:
                    os.remove(primary_abs)
                except OSError:
                    pass
            delete_recording_copy(rec)
            rec.delete()
            removed += 1
        return removed
    except Exception:
        return 0


def cleanup_missing_snapshots(limit: int = 300) -> int:
    """Remove Event rows if snapshot/preview media files are missing."""
    try:
        qs = (
            Event.objects.filter(
                Q(snapshot_file__isnull=False)
                | (Q(snapshot_url__isnull=False) & ~Q(snapshot_url=""))
            )
            .order_by("-occurred_at")[: max(1, int(limit))]
        )
        removed = 0
        for event in qs:
            abs_path = None
            if event.snapshot_file:
                try:
                    abs_path = event.snapshot_file.path
                except Exception:
                    abs_path = None
                if not abs_path:
                    try:
                        rel_name = str(event.snapshot_file.name or "").strip().lstrip("/")
                        if rel_name:
                            abs_path = os.path.join(
                                settings.MEDIA_ROOT,
                                rel_name.replace("/", os.sep),
                            )
                    except Exception:
                        abs_path = None
            elif event.snapshot_url:
                abs_path = media_path_from_url(event.snapshot_url)
            if abs_path and not os.path.exists(abs_path):
                event.delete()
                removed += 1
        return removed
    except Exception:
        return 0


def sync_recordings_from_files(limit: int = 200) -> None:
    """Scan media/recordings for mp4 files and backfill Recording rows."""
    try:
        recordings_root = Path(settings.MEDIA_ROOT) / "recordings"
        if not recordings_root.exists():
            return

        files = sorted(
            recordings_root.rglob("*.mp4"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )[:limit]

        retention_map = {3: 180, 2: 90, 1: 30}
        default_level = 2
        duration = int(getattr(settings, "CLIP_DURATION_SECONDS", 5))

        for path in files:
            filename = path.name
            device_id = path.parent.name
            level_for_file = default_level
            for part in path.parts:
                if part == "urgent":
                    level_for_file = 3
                    break
                if part == "important":
                    level_for_file = 2
                    break
                if part == "normal":
                    level_for_file = 1
                    break
            device = Device.objects.filter(device_id=device_id).first()
            if not device:
                continue

            start_time = None
            parts = filename.split("_")
            if len(parts) >= 3:
                date_part = parts[1]
                time_part = parts[2].split(".")[0]
                try:
                    naive_time = datetime.strptime(date_part + time_part, "%Y%m%d%H%M%S")
                    # Filenames are generated from timezone.now() (UTC when USE_TZ=True).
                    start_time = timezone.make_aware(naive_time, dt_timezone.utc)
                except Exception:
                    start_time = None
            if start_time is None:
                start_time = timezone.now()

            end_time = start_time + timezone.timedelta(seconds=duration)
            rel = path.relative_to(settings.MEDIA_ROOT).as_posix()
            file_url = f"{settings.MEDIA_URL.rstrip('/')}/{rel}"

            existing = Recording.objects.filter(file_path__icontains=filename).first()
            if existing:
                ensure_recording_copy(existing)
                if existing.source_event_id is None and existing.start_time and start_time:
                    try:
                        delta = abs((existing.start_time - start_time).total_seconds())
                        if delta >= 3600:
                            existing.start_time = start_time
                            existing.end_time = end_time
                            existing.save(update_fields=["start_time", "end_time"])
                    except Exception:
                        pass
                continue

            created = Recording.objects.create(
                device=device,
                level=level_for_file,
                start_time=start_time,
                end_time=end_time,
                file_path=file_url,
                is_key=level_for_file >= 2,
                retention_days=retention_map.get(level_for_file, 30),
                expire_at=start_time
                + timezone.timedelta(days=retention_map.get(level_for_file, 30)),
            )
            ensure_recording_copy(created)
    except Exception:
        return


def compute_storage_stats():
    storage_total_gb = storage_used_gb = storage_free_gb = storage_usage_percent = 0
    media_used_mb = 0
    try:
        import shutil

        media_root = settings.MEDIA_ROOT
        total, used, free = shutil.disk_usage(media_root)
        storage_total_gb = round(total / (1024**3), 2)
        storage_used_gb = round(used / (1024**3), 2)
        storage_free_gb = round(free / (1024**3), 2)
        storage_usage_percent = round(used / total * 100, 1) if total else 0

        for root, _dirs, files in os.walk(media_root):
            for file in files:
                try:
                    media_used_mb += os.path.getsize(os.path.join(root, file))
                except OSError:
                    continue
        media_used_mb = round(media_used_mb / (1024**2), 2)
    except Exception:
        pass
    return {
        "storage_total_gb": storage_total_gb,
        "storage_used_gb": storage_used_gb,
        "storage_free_gb": storage_free_gb,
        "storage_usage_percent": storage_usage_percent,
        "media_used_mb": media_used_mb,
    }


def compute_recording_stats(days: int):
    today = timezone.localdate()
    start_date = today - timedelta(days=days - 1)

    day_index = {}
    for i in range(days):
        day = start_date + timedelta(days=i)
        key = day.strftime("%Y-%m-%d")
        day_index[key] = {"date": key, "video_count": 0, "snapshot_count": 0}

    tz = timezone.get_current_timezone()

    def _date_from_name(name: str):
        match = re.search(r"_(\d{8})_", name)
        if match:
            ymd = match.group(1)
            try:
                dt = datetime.strptime(ymd, "%Y%m%d")
                return dt.date()
            except ValueError:
                return None
        match = re.search(r"_(\d{10,13})", name)
        if match:
            ts = match.group(1)
            try:
                ts_val = int(ts)
                if len(ts) == 13:
                    ts_val = ts_val / 1000.0
                return datetime.fromtimestamp(ts_val, tz=tz).date()
            except Exception:
                return None
        return None

    def _scan_counts(root_dir: str, exts: tuple[str, ...], field: str):
        if not os.path.isdir(root_dir):
            return
        for current_root, _dirs, files in os.walk(root_dir):
            for name in files:
                lower = name.lower()
                if not any(lower.endswith(ext) for ext in exts):
                    continue
                day = _date_from_name(name)
                if not day:
                    try:
                        mtime = os.path.getmtime(os.path.join(current_root, name))
                        day = datetime.fromtimestamp(mtime, tz=tz).date()
                    except OSError:
                        continue
                if day < start_date or day > today:
                    continue
                key = day.strftime("%Y-%m-%d")
                if key in day_index:
                    day_index[key][field] += 1

    recordings_root = os.path.join(settings.MEDIA_ROOT, "recordings")
    snapshots_root = os.path.join(settings.MEDIA_ROOT, "snapshots")
    _scan_counts(recordings_root, (".mp4",), "video_count")
    _scan_counts(snapshots_root, (".jpg", ".jpeg", ".png"), "snapshot_count")

    items = []
    for i in range(days):
        day = start_date + timedelta(days=i)
        items.append(day_index[day.strftime("%Y-%m-%d")])

    video_total = sum(item["video_count"] for item in items)
    snapshot_total = sum(item["snapshot_count"] for item in items)

    return {
        "items": items,
        "days": days,
        "video_total": video_total,
        "snapshot_total": snapshot_total,
    }
