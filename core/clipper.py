import os
import shutil
import subprocess
import time
import logging
from threading import Lock
from urllib.parse import unquote, urlparse

from django.conf import settings
from django.db import OperationalError, close_old_connections
from django.utils import timezone

from core.models import Event, Recording

_lock = Lock()
logger = logging.getLogger(__name__)


def _is_sqlite_locked_error(exc: Exception) -> bool:
    msg = str(exc or "").lower()
    return "database is locked" in msg or "database table is locked" in msg


def _db_retry(callable_obj, retries: int = 4, base_sleep: float = 0.08):
    last_error = None
    for attempt in range(max(1, retries)):
        try:
            close_old_connections()
            return callable_obj()
        except OperationalError as exc:
            last_error = exc
            if (not _is_sqlite_locked_error(exc)) or attempt >= retries - 1:
                raise
            time.sleep(min(base_sleep * (2 ** attempt), 1.5))
    if last_error:
        raise last_error
    return None


def _append_log_line(log_path: str, message: str) -> None:
    try:
        with open(log_path, "a", encoding="utf-8") as log_file:
            log_file.write(f"[{timezone.now():%Y-%m-%d %H:%M:%S}] {message}\n")
    except Exception:
        pass


def _handle_db_lock(exc: Exception, log_path: str, context: str) -> bool:
    if not _is_sqlite_locked_error(exc):
        return False
    _append_log_line(log_path, f"sqlite lock during {context}: {exc}")
    logger.warning("sqlite lock during %s: %s", context, exc)
    return True


def _level_to_label(level: int) -> str:
    return {3: "urgent", 2: "important", 1: "normal"}.get(level, "normal")


def _build_output_path(device_id: str, level: int) -> tuple[str, str]:
    level_label = _level_to_label(level)
    output_dir = os.path.join(settings.MEDIA_ROOT, "recordings", level_label, device_id)
    os.makedirs(output_dir, exist_ok=True)
    ts = timezone.now().strftime("%Y%m%d_%H%M%S")
    filename = f"{device_id}_{ts}.mp4"
    return output_dir, filename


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


def _copy_required(level: int) -> bool:
    policy = _copy_policy_name()
    if policy == "none":
        return False
    if policy == "all":
        return level in {1, 2, 3}
    if policy == "key_levels":
        return level >= 2
    return level >= 3


def _build_copy_path(primary_abs: str) -> str | None:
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


def _ensure_recording_copy(primary_abs: str, level: int, log_path: str) -> None:
    if not _copy_required(level):
        return
    if not primary_abs or not os.path.exists(primary_abs):
        return
    copy_abs = _build_copy_path(primary_abs)
    if not copy_abs or os.path.exists(copy_abs):
        return
    try:
        os.makedirs(os.path.dirname(copy_abs), exist_ok=True)
        shutil.copy2(primary_abs, copy_abs)
        if not _looks_like_mp4(copy_abs, min_size=10_000):
            os.remove(copy_abs)
    except Exception as exc:
        try:
            with open(log_path, "a", encoding="utf-8") as log_file:
                log_file.write(
                    f"[{timezone.now():%Y-%m-%d %H:%M:%S}] copy failed for {primary_abs}: {exc}\n"
                )
        except Exception:
            pass


def _build_snapshot_path(device_id: str) -> tuple[str, str]:
    output_dir = os.path.join(settings.MEDIA_ROOT, "snapshots")
    os.makedirs(output_dir, exist_ok=True)
    ts = timezone.now().strftime("%Y%m%d_%H%M%S")
    filename = f"{device_id}_{ts}.jpg"
    return output_dir, filename


def _to_media_url(abs_path: str) -> str:
    rel = os.path.relpath(abs_path, settings.MEDIA_ROOT).replace("\\", "/")
    return f"{settings.MEDIA_URL.rstrip('/')}/{rel}"


def _ffmpeg_input_args(stream_url: str) -> list[str]:
    """
    Build ffmpeg input arguments based on stream type.
    - RTSP: force TCP for better stability.
    - HTTP/HTTPS MJPEG endpoint: keep explicit mjpeg demuxer.
    - MP4/HLS/local file: let ffmpeg auto-detect input format.
    """
    raw = str(stream_url or "").strip()
    raw = _normalize_ffmpeg_input(raw)
    if not raw:
        return ["-i", raw]

    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    lower = raw.lower()

    if scheme == "rtsp":
        return ["-rtsp_transport", "tcp", "-i", raw]

    if scheme in {"http", "https"}:
        path = (parsed.path or "").lower()
        if path.endswith(".mjpg") or path.endswith(".mjpeg"):
            return ["-f", "mjpeg", "-i", raw]
        return ["-i", raw]

    return ["-i", raw]


def _normalize_ffmpeg_input(stream_url: str) -> str:
    """
    Normalize app-level media URLs to ffmpeg-readable inputs.
    Example:
    - /media/test_videos/a.mp4 -> <MEDIA_ROOT>/test_videos/a.mp4
    - media/test_videos/a.mp4 -> <MEDIA_ROOT>/test_videos/a.mp4
    """
    raw = str(stream_url or "").strip()
    if not raw:
        return raw

    media_url = str(getattr(settings, "MEDIA_URL", "/media/") or "/media/")
    if not media_url.startswith("/"):
        media_url = f"/{media_url}"
    if not media_url.endswith("/"):
        media_url = f"{media_url}/"

    if raw.startswith(media_url):
        rel = raw[len(media_url) :]
        rel = unquote(rel).lstrip("/")
        return os.path.join(settings.MEDIA_ROOT, rel.replace("/", os.sep))

    if raw.startswith("/media/"):
        rel = unquote(raw[len("/media/") :]).lstrip("/")
        return os.path.join(settings.MEDIA_ROOT, rel.replace("/", os.sep))

    if raw.startswith("media/"):
        rel = unquote(raw[len("media/") :]).lstrip("/")
        return os.path.join(settings.MEDIA_ROOT, rel.replace("/", os.sep))

    if raw.startswith("file://"):
        parsed = urlparse(raw)
        if parsed.path:
            return unquote(parsed.path)

    return raw


def _looks_like_mp4(path: str, min_size: int = 80_000) -> bool:
    """Basic validation: file exists, size ok, and moov atom present."""
    try:
        if not os.path.exists(path) or os.path.getsize(path) < min_size:
            return False
        with open(path, "rb") as handle:
            handle.seek(max(0, os.path.getsize(path) - 1024 * 1024))
            tail = handle.read(1024 * 1024)
            return b"moov" in tail
    except Exception:
        return False


def _looks_like_image(path: str, min_size: int = 2_000) -> bool:
    try:
        if not os.path.exists(path) or os.path.getsize(path) < min_size:
            return False
        with open(path, "rb") as handle:
            header = handle.read(10)
        return header.startswith(b"\xff\xd8\xff") or header.startswith(b"\x89PNG")
    except Exception:
        return False


def _snapshot_from_video(
    event: Event, video_path: str, ffmpeg: str, log_path: str
) -> None:
    if not event or not video_path or event.snapshot_url:
        return
    output_dir, filename = _build_snapshot_path(event.device.device_id)
    out_path = os.path.join(output_dir, filename)
    cmd = [
        ffmpeg,
        "-y",
        "-i",
        video_path,
        "-frames:v",
        "1",
        "-q:v",
        "2",
        "-an",
        out_path,
    ]
    try:
        result = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=20,
            check=False,
        )
    except Exception:
        return

    if result.returncode != 0 or not _looks_like_image(out_path):
        try:
            with open(log_path, "a", encoding="utf-8") as log_file:
                log_file.write(
                    f"[{timezone.now():%Y-%m-%d %H:%M:%S}] snapshot-from-video failed "
                    f"({result.returncode}) for {video_path}\n"
                )
                if result.stderr:
                    log_file.write(result.stderr.decode(errors="ignore"))
                    log_file.write("\n")
        except Exception:
            pass
        try:
            if os.path.exists(out_path):
                os.remove(out_path)
        except Exception:
            pass
        return

    file_url = _to_media_url(out_path)
    _db_retry(lambda: Event.objects.filter(id=event.id).update(snapshot_url=file_url))


def capture_snapshot_for_event(event_id: int, stream_url: str) -> None:
    if not stream_url:
        return
    log_dir = os.path.join(settings.MEDIA_ROOT, "recordings")
    os.makedirs(log_dir, exist_ok=True)
    log_path = os.path.join(log_dir, "ffmpeg.log")
    try:
        # Serialize ffmpeg+sqlite writes to reduce lock contention on sqlite.
        with _lock:
            try:
                event = _db_retry(lambda: Event.objects.select_related("device").get(id=event_id))
            except Event.DoesNotExist:
                return
            except OperationalError as exc:
                if _handle_db_lock(exc, log_path, f"snapshot event fetch event_id={event_id}"):
                    return
                raise

            ffmpeg = getattr(settings, "FFMPEG_PATH", "ffmpeg")

            output_dir, filename = _build_snapshot_path(event.device.device_id)
            out_path = os.path.join(output_dir, filename)

            cmd = [ffmpeg, "-y", *_ffmpeg_input_args(stream_url), "-frames:v", "1", "-q:v", "2", "-an", out_path]

            try:
                result = subprocess.run(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    timeout=20,
                    check=False,
                )
            except Exception:
                return

            if result.returncode != 0 or not _looks_like_image(out_path):
                try:
                    with open(log_path, "a", encoding="utf-8") as log_file:
                        log_file.write(
                            f"[{timezone.now():%Y-%m-%d %H:%M:%S}] snapshot failed ({result.returncode}) "
                            f"for {stream_url}\n"
                        )
                        if result.stderr:
                            log_file.write(result.stderr.decode(errors="ignore"))
                            log_file.write("\n")
                except Exception:
                    pass
                try:
                    if os.path.exists(out_path):
                        os.remove(out_path)
                except Exception:
                    pass
                return

            file_url = _to_media_url(out_path)
            try:
                _db_retry(lambda: Event.objects.filter(id=event.id).update(snapshot_url=file_url))
            except OperationalError as exc:
                if _handle_db_lock(exc, log_path, f"snapshot event update event_id={event.id}"):
                    return
                raise
    finally:
        close_old_connections()


def capture_clip_for_event(event_id: int, stream_url: str, level: int) -> None:
    if not stream_url:
        return
    log_dir = os.path.join(settings.MEDIA_ROOT, "recordings")
    os.makedirs(log_dir, exist_ok=True)
    log_path = os.path.join(log_dir, "ffmpeg.log")
    try:
        event = _db_retry(lambda: Event.objects.select_related("device").get(id=event_id))
    except Event.DoesNotExist:
        return
    except OperationalError as exc:
        if _handle_db_lock(exc, log_path, f"clip event fetch event_id={event_id}"):
            return
        raise

    duration = int(getattr(settings, "CLIP_DURATION_SECONDS", 10))
    ffmpeg = getattr(settings, "FFMPEG_PATH", "ffmpeg")

    # Avoid overlapping heavy ffmpeg calls on low-resource machines
    with _lock:
        output_dir, filename = _build_output_path(event.device.device_id, level)
        out_path = os.path.join(output_dir, filename)

        cmd = [
            ffmpeg,
            "-y",
            *_ffmpeg_input_args(stream_url),
            "-t",
            str(duration),
            "-r",
            "10",
            "-an",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-profile:v",
            "baseline",
            "-level",
            "3.0",
            "-vf",
            "format=yuv420p",
            "-preset",
            "ultrafast",
            "-tune",
            "zerolatency",
            "-movflags",
            "+faststart",
            out_path,
        ]

        try:
            result = subprocess.run(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=max(duration * 6, duration + 30),
                check=False,
            )
        except Exception:
            return

        if result.returncode != 0 or not _looks_like_mp4(out_path):
            try:
                with open(log_path, "a", encoding="utf-8") as log_file:
                    log_file.write(
                        f"[{timezone.now():%Y-%m-%d %H:%M:%S}] ffmpeg failed ({result.returncode}) "
                        f"for {stream_url}\n"
                    )
                    if result.stderr:
                        log_file.write(result.stderr.decode(errors="ignore"))
                        log_file.write("\n")
            except Exception:
                pass
            try:
                if os.path.exists(out_path):
                    os.remove(out_path)
            except Exception:
                pass
            return

        _ensure_recording_copy(out_path, level, log_path)

    start_time = timezone.now()
    end_time = start_time + timezone.timedelta(seconds=duration)
    file_url = _to_media_url(out_path)

    retention_map = {3: 180, 2: 90, 1: 30}
    retention_days = retention_map.get(level, 30)

    try:
        try:
            _db_retry(
                lambda: Recording.objects.create(
                    device=event.device,
                    source_event=event,
                    level=level,
                    start_time=start_time,
                    end_time=end_time,
                    file_path=file_url,
                    is_key=level >= 2,
                    retention_days=retention_days,
                    expire_at=start_time + timezone.timedelta(days=retention_days),
                )
            )
        except OperationalError as exc:
            if _handle_db_lock(exc, log_path, f"clip recording create event_id={event.id}"):
                return
            raise

        try:
            _snapshot_from_video(event, out_path, ffmpeg, log_path)
        except OperationalError as exc:
            if _handle_db_lock(exc, log_path, f"clip snapshot update event_id={event.id}"):
                return
            raise
    finally:
        close_old_connections()
