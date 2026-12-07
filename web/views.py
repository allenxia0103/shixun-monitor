import hashlib
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import quote, urlparse
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model, login as auth_login, logout as auth_logout
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib.auth.password_validation import validate_password
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.urls import reverse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_POST

from core.maintenance import cleanup_missing_recordings, cleanup_missing_snapshots, media_path_from_url
from core.models import Device, EnvConfig, Event


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _normalize_stream_url(value: str, fallback: str = "") -> str:
    url = str(value or "").strip()
    if not url:
        return fallback
    # Repair broken values like "http://:9100/capture" -> "http://127.0.0.1:9100/capture".
    if "://:" in url:
        url = url.replace("://:", "://127.0.0.1:", 1)
    if url.startswith("/"):
        return url
    if "://" not in url:
        return url
    try:
        parsed = urlparse(url)
    except Exception:
        return fallback
    if parsed.scheme in {"http", "https"} and (not parsed.netloc or not parsed.hostname):
        return fallback
    return url


def _resolve_env_stream_url(*names: str) -> str:
    for name in names:
        value = _normalize_stream_url(os.getenv(name, ""))
        if value:
            return value
    return ""


def _stream_to_capture_url(value: str) -> str:
    url = _normalize_stream_url(value)
    if not url:
        return ""
    lowered = url.lower()
    if "/capture" in lowered:
        return url
    marker = "/stream"
    idx = lowered.find(marker)
    if idx >= 0:
        return f"{url[:idx]}/capture{url[idx + len(marker):]}"
    return url


def _resolve_device_stream_url(selected_device: str = "") -> str:
    device = None
    if selected_device:
        device = (
            Device.objects.filter(device_id=selected_device)
            .exclude(stream_url="")
            .order_by("id")
            .first()
        )
    if not device:
        device = Device.objects.exclude(stream_url="").order_by("id").first()
    return _normalize_stream_url(device.stream_url if device else "")


def _alerts_realtime_is_local_video_stream(url: str) -> bool:
    lowered = str(url or "").strip().lower()
    if not lowered:
        return False
    if "/test_videos/" in lowered or "\\test_videos\\" in lowered:
        return True
    if any(lowered.endswith(ext) for ext in _VIDEO_FILE_EXTENSIONS):
        return ("test_video" in lowered) or ("test-videos" in lowered) or ("test_videos" in lowered)
    return False


def _alerts_realtime_has_any_keyword(text: str, keywords) -> bool:
    haystack = str(text or "").lower()
    for key in keywords:
        needle = str(key or "").strip().lower()
        if needle and needle in haystack:
            return True
    return False


def _alerts_realtime_device_kind(name: str, stream_url: str) -> str:
    lowered_name = str(name or "").strip().lower()
    lowered_url = str(stream_url or "").strip().lower()
    text = f"{lowered_name} {lowered_url}"

    # Explicitly exclude runtime/drone synthetic sources from the realtime selector.
    if any(token in lowered_name for token in ("moduleruntime", "runtime", "drone", "无人机")):
        return ""

    is_local_video = _alerts_realtime_is_local_video_stream(lowered_url)
    if is_local_video:
        if _alerts_realtime_has_any_keyword(text, _TEST_VIDEO_KEYWORDS.get("traffic", ())):
            return "traffic"
        if _alerts_realtime_has_any_keyword(text, _TEST_VIDEO_KEYWORDS.get("environment", ())):
            return "environment"
        if _alerts_realtime_has_any_keyword(text, _TEST_VIDEO_KEYWORDS.get("personnel", ())):
            return "personnel"
        return ""

    if any(token in text for token in ("esp32", "实时画面", ":81/stream", ":81/capture")):
        return "esp32"
    if "/stream" in lowered_url and ("/live/" not in lowered_url) and ("drone" not in lowered_url):
        return "esp32"
    return ""


def _alerts_realtime_device_priority(kind: str, name: str, stream_url: str) -> int:
    lowered_name = str(name or "").strip().lower()
    lowered_url = str(stream_url or "").strip().lower()
    if kind == "esp32":
        if any(token in lowered_name for token in ("实时画面", "esp32")):
            return 3
        if (":81/stream" in lowered_url) or (":81/capture" in lowered_url) or ("esp32" in lowered_url):
            return 3
        return 1
    return 1


def _alerts_realtime_device_options() -> list[dict]:
    rows = list(
        Device.objects.exclude(stream_url="")
        .order_by("id")
        .values("device_id", "name", "stream_url")
    )
    slots: dict[str, dict | None] = {
        "traffic": None,
        "environment": None,
        "personnel": None,
        "esp32": None,
    }
    for row in rows:
        kind = _alerts_realtime_device_kind(row.get("name", ""), row.get("stream_url", ""))
        if not kind:
            continue
        current = slots.get(kind)
        if current is None:
            slots[kind] = row
            continue
        current_priority = _alerts_realtime_device_priority(
            kind,
            current.get("name", ""),
            current.get("stream_url", ""),
        )
        candidate_priority = _alerts_realtime_device_priority(
            kind,
            row.get("name", ""),
            row.get("stream_url", ""),
        )
        if candidate_priority > current_priority:
            slots[kind] = row

    ordered = [slots["traffic"], slots["environment"], slots["personnel"], slots["esp32"]]
    options = [
        {"device_id": item["device_id"], "name": item["name"]}
        for item in ordered
        if isinstance(item, dict)
    ]

    # Ensure page still works when no categorized source exists.
    if not options:
        fallback = (
            Device.objects.exclude(stream_url="")
            .order_by("id")
            .values("device_id", "name")
            .first()
        )
        if fallback:
            options = [fallback]
    return options


def _alerts_realtime_primary_device() -> dict | None:
    rows = list(
        Device.objects.exclude(stream_url="")
        .order_by("id")
        .values("device_id", "name", "stream_url")
    )
    if not rows:
        return None

    best_esp32 = None
    best_priority = -1
    fallback_categorized = None
    fallback_any = None

    for row in rows:
        if fallback_any is None:
            fallback_any = row

        name = str(row.get("name") or "")
        stream_url = str(row.get("stream_url") or "")
        kind = _alerts_realtime_device_kind(name, stream_url)

        if kind and fallback_categorized is None:
            fallback_categorized = row

        if kind != "esp32":
            continue

        priority = _alerts_realtime_device_priority("esp32", name, stream_url)
        if priority > best_priority:
            best_priority = priority
            best_esp32 = row

    return best_esp32 or fallback_categorized or fallback_any


_VIDEO_FILE_EXTENSIONS = {".mp4", ".webm", ".ogv", ".mov", ".m4v", ".avi"}
_VIDEO_EXTENSION_ORDER = {
    ".mp4": 0,
    ".webm": 1,
    ".ogv": 2,
    ".m4v": 3,
    ".mov": 4,
    ".avi": 5,
}
_TEST_VIDEO_KEYWORDS = {
    "traffic": ("车辆", "vehicle", "traffic", "car", "plate", "车流", "路口", "车"),
    "environment": ("environment", "fire", "smoke", "环境", "火", "烟"),
    "personnel": ("personnel", "face", "entry", "exit", "fall", "人员", "人脸", "摔倒"),
}
_TEST_VIDEO_PREFERRED_FILENAMES = {
    "traffic": "traffic_target.mp4",
    "environment": "environment_target.mp4",
    "personnel": "personnel_target.mp4",
}
_TRAFFIC_PAGE_FIXED_VIDEO_FILENAME = "车辆分析.mp4"
_ENV_PAGE_FIXED_VIDEO_FILENAME = "环境分析.mp4"
_PERSONNEL_PAGE_FIXED_VIDEO_FILENAME = "CAM-001_20260516_063051_ba40dd37.webm"
_TRAFFIC_PAGE_FIXED_VIDEO_DEVICE_ID = "CAM-002"
_ENV_PAGE_FIXED_VIDEO_DEVICE_ID = "CAM-003"
_PERSONNEL_PAGE_FIXED_VIDEO_DEVICE_ID = "CAM-004"

_WEB_MISSING_MEDIA_CLEANUP_INTERVAL_SECONDS = int(
    getattr(settings, "MISSING_MEDIA_CLEANUP_INTERVAL_SECONDS", 5) or 5
)
_WEB_MISSING_MEDIA_CLEANUP_LIMIT = int(
    getattr(settings, "MISSING_MEDIA_CLEANUP_LIMIT", 1200) or 1200
)


def _maybe_cleanup_missing_media(scope: str = "web") -> None:
    interval = max(0, int(_WEB_MISSING_MEDIA_CLEANUP_INTERVAL_SECONDS))
    cache_key = f"maintenance:{scope}:missing-media"
    if interval > 0 and not cache.add(cache_key, time.time(), interval):
        return
    limit = max(1, int(_WEB_MISSING_MEDIA_CLEANUP_LIMIT))
    cleanup_missing_recordings(limit=limit)
    cleanup_missing_snapshots(limit=limit)


def _event_snapshot_abs_path(event: Event) -> str:
    if not event:
        return ""
    if event.snapshot_file:
        try:
            path = str(event.snapshot_file.path or "").strip()
            if path:
                return path
        except Exception:
            pass
        try:
            rel_name = str(event.snapshot_file.name or "").strip().lstrip("/")
            if rel_name:
                return os.path.join(settings.MEDIA_ROOT, rel_name.replace("/", os.sep))
        except Exception:
            pass
    snapshot_url = str(event.snapshot_url or "").strip()
    if snapshot_url:
        return str(media_path_from_url(snapshot_url) or "")
    return ""


def _keep_existing_snapshot_events(events: list[Event], *, remove_missing: bool = True) -> list[Event]:
    visible = []
    stale_ids = []
    for event in events:
        abs_path = _event_snapshot_abs_path(event)
        if not abs_path:
            continue
        if os.path.exists(abs_path):
            visible.append(event)
            continue
        stale_ids.append(event.id)
    if remove_missing and stale_ids:
        Event.objects.filter(id__in=stale_ids).delete()
    return visible


def _build_page_range(page_obj, radius: int = 2) -> list[int]:
    if not page_obj:
        return []
    total_pages = int(getattr(page_obj.paginator, "num_pages", 0) or 0)
    if total_pages <= 0:
        return []
    current_page = int(getattr(page_obj, "number", 1) or 1)
    start = max(1, current_page - max(0, int(radius)))
    end = min(total_pages, current_page + max(0, int(radius)))
    return list(range(start, end + 1))


def _media_file_url(path: Path) -> str:
    media_root = Path(settings.MEDIA_ROOT)
    try:
        rel_path = path.resolve().relative_to(media_root.resolve())
    except Exception:
        return ""
    base = settings.MEDIA_URL.rstrip("/") or "/media"
    return f"{base}/{quote(rel_path.as_posix(), safe='/')}"


def _video_sort_key(path: Path):
    try:
        stat = path.stat()
        mtime = stat.st_mtime
    except OSError:
        mtime = 0
    return (
        -mtime,
        _VIDEO_EXTENSION_ORDER.get(path.suffix.lower(), 99),
        path.name.lower(),
    )


def _sorted_video_candidates(paths: list[Path]) -> list[Path]:
    return sorted(paths, key=_video_sort_key)


def _find_local_test_video_url(scope: str) -> str:
    media_dir = Path(settings.MEDIA_ROOT) / "test_videos"
    if not media_dir.exists():
        return ""

    preferred_name = _TEST_VIDEO_PREFERRED_FILENAMES.get(str(scope or "").strip().lower(), "")
    if preferred_name:
        preferred_path = media_dir / preferred_name
        if preferred_path.exists() and preferred_path.is_file():
            return _media_file_url(preferred_path)

    candidates = [
        path
        for path in media_dir.iterdir()
        if path.is_file() and path.suffix.lower() in _VIDEO_FILE_EXTENSIONS
    ]
    if not candidates:
        return ""

    keywords = _TEST_VIDEO_KEYWORDS.get(scope, ())
    matched = []
    for path in candidates:
        lowered_name = path.name.lower()
        for keyword_index, keyword in enumerate(keywords):
            if keyword in lowered_name:
                matched.append((keyword_index, path))
                break

    preferred = []
    if matched:
        matched.sort(key=lambda item: (item[0], *_video_sort_key(item[1])))
        preferred = [item[1] for item in matched]
    if not preferred:
        preferred = _sorted_video_candidates(candidates)
    if not preferred:
        return ""
    return _media_file_url(preferred[0])


def _fixed_page_video_abs_path(file_name: str) -> str:
    file_name = str(file_name or "").strip()
    if not file_name:
        return ""
    path = (Path(settings.MEDIA_ROOT) / "test_videos" / file_name).resolve()
    if not path.exists() or not path.is_file():
        return ""
    return str(path)


def _bind_fixed_video_device(abs_path: str, target_device_id: str) -> str:
    target_path = str(abs_path or "").strip()
    target_device_id = str(target_device_id or "").strip()
    if not target_device_id:
        return ""
    device = Device.objects.filter(device_id=target_device_id).first()
    if device is None:
        return ""
    current_stream_url = str(device.stream_url or "").strip()
    if target_path and not current_stream_url:
        device.stream_url = target_path
        device.save(update_fields=["stream_url"])
    return str(device.device_id or "").strip()


def _traffic_page_fixed_video_abs_path() -> str:
    return _fixed_page_video_abs_path(_TRAFFIC_PAGE_FIXED_VIDEO_FILENAME)


def _environment_page_fixed_video_abs_path() -> str:
    return _fixed_page_video_abs_path(_ENV_PAGE_FIXED_VIDEO_FILENAME)


def _personnel_page_fixed_video_abs_path() -> str:
    return _fixed_page_video_abs_path(_PERSONNEL_PAGE_FIXED_VIDEO_FILENAME)


def _traffic_page_bind_fixed_video_device(abs_path: str) -> str:
    return _bind_fixed_video_device(abs_path, _TRAFFIC_PAGE_FIXED_VIDEO_DEVICE_ID)


def _environment_page_bind_fixed_video_device(abs_path: str) -> str:
    return _bind_fixed_video_device(abs_path, _ENV_PAGE_FIXED_VIDEO_DEVICE_ID)


def _personnel_page_bind_fixed_video_device(abs_path: str) -> str:
    return _bind_fixed_video_device(abs_path, _PERSONNEL_PAGE_FIXED_VIDEO_DEVICE_ID)


def _day_boundary(date_text: str, *, end: bool = False):
    date_val = parse_date(date_text or "")
    if not date_val:
        return None
    base_time = timezone.datetime.max.time() if end else timezone.datetime.min.time()
    dt = timezone.datetime.combine(date_val, base_time)
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt)
    return dt


def _load_model_profiles() -> dict:
    profile_file = Path(settings.BASE_DIR) / "models" / "model_profiles.json"
    if not profile_file.exists():
        return {}
    try:
        data = json.loads(profile_file.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _profile_task(task: str) -> dict:
    profile_name = (os.getenv("MODEL_PROFILE", "") or "").strip()
    profiles = _load_model_profiles()
    profile_cfg = profiles.get(profile_name, {})
    if not isinstance(profile_cfg, dict):
        return {}
    task_cfg = profile_cfg.get(task, {})
    return task_cfg if isinstance(task_cfg, dict) else {}


def _model_meta(task: str, default_path: str, default_conf=None, default_imgsz=None) -> dict:
    task_cfg = _profile_task(task)
    profile_name = (os.getenv("MODEL_PROFILE", "") or "").strip() or "default"
    model_path = str(task_cfg.get("model_path") or default_path)
    conf = task_cfg.get("conf", default_conf)
    imgsz = task_cfg.get("imgsz", default_imgsz)
    return {
        "profile": profile_name,
        "model_path": model_path,
        "model_name": os.path.basename(model_path) if model_path else "--",
        "conf": conf,
        "imgsz": imgsz,
    }


def _mask_key(raw: str, *, head: int = 4, tail: int = 4) -> str:
    value = str(raw or "").strip()
    if not value or value.startswith("YOUR_"):
        return "--"
    if len(value) <= head + tail:
        return value
    return f"{value[:head]}...{value[-tail:]}"


def _plate_label_with_hint(value: str) -> str:
    text = str(value or "").strip().upper()
    if not text:
        return ""
    clean = re.sub(r"[^0-9A-Z\u4e00-\u9fff]", "", text)
    if not clean:
        return ""

    # Repair common duplicate city-code OCR artifact, e.g. 浙BBJD017 -> 浙BJD017.
    if (
        len(clean) >= 8
        and re.match(r"^[\u4e00-\u9fff][A-Z]", clean[:2])
        and clean[2] == clean[1]
    ):
        dedup = clean[:2] + clean[3:]
        if re.match(r"^[\u4e00-\u9fff][A-Z][A-Z0-9]{5,6}$", dedup):
            clean = dedup

    # Display CN plate with separator dot, e.g. 浙BJD017 -> 浙B·JD017.
    if re.match(r"^[\u4e00-\u9fff][A-Z][A-Z0-9]{5,6}$", clean):
        return f"{clean[:2]}·{clean[2:]}"
    return clean


def _safe_redirect_target(request, raw_value: str, fallback: str) -> str:
    target = str(raw_value or "").strip()
    if not target:
        return fallback
    if url_has_allowed_host_and_scheme(
        url=target,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return target
    return fallback


def home(request):
    return render(request, "home.html")


def login_view(request):
    if request.user.is_authenticated:
        return redirect("dashboard")

    error_message = ""
    default_next_url = reverse("devices")
    next_url = _safe_redirect_target(
        request,
        request.GET.get("next") or request.POST.get("next"),
        default_next_url,
    )

    if request.method == "POST":
        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "").strip()
        login_mode = request.POST.get("login_mode", "user")

        user = authenticate(request, username=username, password=password)
        if user is None:
            error_message = "账号或密码错误，请重试"
        elif not user.is_active:
            error_message = "账号已被禁用，请联系管理员"
        elif login_mode == "admin" and not (user.is_staff or user.is_superuser):
            error_message = "非管理员账号，请使用用户登录"
        elif login_mode == "user" and (user.is_staff or user.is_superuser):
            error_message = "管理员账号请使用管理员登录"
        else:
            auth_login(request, user)
            return redirect(next_url)

    return render(
        request,
        "login.html",
        {
            "error_message": error_message,
            "next": next_url,
        },
    )


def register_view(request):
    if request.user.is_authenticated:
        return redirect("dashboard")

    error_message = ""

    if request.method == "POST":
        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "").strip()
        confirm = request.POST.get("confirm_password", "").strip()

        if not username or not password or not confirm:
            error_message = "请完整填写注册信息"
        elif password != confirm:
            error_message = "两次输入的密码不一致"
        elif len(password) < 6:
            error_message = "密码长度至少 6 位"
        else:
            User = get_user_model()
            if User.objects.filter(username=username).exists():
                error_message = "用户名已存在，请更换"
            else:
                try:
                    validate_password(password)
                except ValidationError as exc:
                    error_message = "；".join(exc.messages)
                else:
                    user = User.objects.create_user(
                        username=username,
                        password=password,
                        is_staff=False,
                    )
                    user.is_active = True
                    user.save(update_fields=["is_active"])
                    auth_login(request, user)
                    return redirect("dashboard")

    return render(
        request,
        "register.html",
        {"error_message": error_message},
    )


@require_POST
def logout_view(request):
    auth_logout(request)
    return redirect("home")


@ensure_csrf_cookie
@login_required
def dashboard(request):
    return redirect("devices")


@ensure_csrf_cookie
@login_required
def devices(request):
    return render(request, "devices.html")


@ensure_csrf_cookie
@login_required
def alerts(request):
    _maybe_cleanup_missing_media("web:alerts")
    selected_device = (request.GET.get("device_id") or "").strip()
    selected_scope = (request.GET.get("scope") or "").strip().lower()
    selected_event = (request.GET.get("event_type") or "").strip()
    selected_level = (request.GET.get("level") or "").strip()
    keyword = (request.GET.get("keyword") or "").strip()
    person_keyword = (request.GET.get("person_keyword") or "").strip()
    identity_keyword = (request.GET.get("identity_keyword") or "").strip()
    min_fused_score_raw = (request.GET.get("min_fused_score") or "").strip()
    has_fusion = (request.GET.get("has_fusion") or "").strip().lower() in {"1", "true", "yes", "on"}
    runtime_alert_only = (request.GET.get("runtime_alert_only") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    runtime_sahi_degraded = (request.GET.get("runtime_sahi_degraded") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    runtime_ocr_low_quality = (request.GET.get("runtime_ocr_low_quality") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    has_snapshot = (request.GET.get("has_snapshot") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    sort_by = (request.GET.get("sort_by") or "").strip().lower()
    sort_order = (request.GET.get("sort_order") or "").strip().lower()
    export_range = (request.GET.get("export_range") or "").strip().lower()
    start_date = (request.GET.get("start") or "").strip()
    end_date = (request.GET.get("end") or "").strip()

    if min_fused_score_raw:
        try:
            min_fused_score_val = max(0.0, min(1.0, float(min_fused_score_raw)))
            min_fused_score_raw = f"{min_fused_score_val:.2f}"
        except (TypeError, ValueError):
            min_fused_score_raw = ""

    if selected_scope not in {"", "all", "traffic", "environment", "personnel"}:
        selected_scope = ""
    if sort_by not in {"", "occurred_at", "fused_score"}:
        sort_by = "occurred_at"
    if sort_order not in {"", "asc", "desc"}:
        sort_order = "desc"
    if export_range not in {"", "all", "page"}:
        export_range = "all"

    devices = list(Device.objects.order_by("name", "device_id").values("device_id", "name"))

    return render(
        request,
        "alerts.html",
        {
            "filter_devices": devices,
            "filter_device_id": selected_device,
            "filter_scope": selected_scope,
            "filter_event_type": selected_event,
            "filter_level": selected_level,
            "filter_keyword": keyword,
            "filter_person_keyword": person_keyword,
            "filter_identity_keyword": identity_keyword,
            "filter_min_fused_score": min_fused_score_raw,
            "filter_has_fusion": has_fusion,
            "filter_runtime_alert_only": runtime_alert_only,
            "filter_runtime_sahi_degraded": runtime_sahi_degraded,
            "filter_runtime_ocr_low_quality": runtime_ocr_low_quality,
            "filter_has_snapshot": has_snapshot,
            "filter_sort_by": sort_by or "occurred_at",
            "filter_sort_order": sort_order or "desc",
            "filter_export_range": export_range or "all",
            "filter_start": start_date,
            "filter_end": end_date,
        },
    )


@ensure_csrf_cookie
@login_required
def alerts_realtime(request):
    primary_device = _alerts_realtime_primary_device()
    active_device = str((primary_device or {}).get("device_id") or "")

    query_suffix = ""
    if active_device:
        query_suffix = "?" + urlencode({"device_id": active_device})

    stream_api = f"/api/alerts/realtime/overlay/stream/{query_suffix}"
    live_api = f"/api/alerts/realtime/live/{query_suffix}"
    source_stream_api = f"/api/alerts/realtime/source/stream/{query_suffix}"
    recordings_api = f"/api/alerts/realtime/recordings/{query_suffix}"

    device_name = str((primary_device or {}).get("name") or "ESP32")

    source_stream_url = _normalize_stream_url(str((primary_device or {}).get("stream_url") or ""))
    if not source_stream_url:
        source_stream_url = _resolve_env_stream_url(
            "ALERTS_REALTIME_STREAM_URL",
            "ALERTS_REALTIME_CAPTURE_URL",
            "CAPTURE_URL",
        )
    source_capture_url = _stream_to_capture_url(source_stream_url)

    return render(
        request,
        "alerts_realtime.html",
        {
            "filter_devices": ([{"device_id": active_device, "name": device_name}] if active_device else []),
            "filter_device_id": active_device,
            "alerts_realtime_stream_api": stream_api,
            "alerts_realtime_live_api": live_api,
            "alerts_realtime_source_stream_api": source_stream_api,
            "alerts_realtime_recordings_api": recordings_api,
            "alerts_realtime_device_name": device_name,
            "alerts_realtime_source_stream_url": source_stream_url,
            "alerts_realtime_source_capture_url": source_capture_url,
        },
    )


@ensure_csrf_cookie
@login_required
def traffic(request):
    _maybe_cleanup_missing_media("web:traffic")
    now = timezone.now()
    today = timezone.localdate()
    yesterday = today - timezone.timedelta(days=1)
    traffic_types = ["plate", "speed", "parking", "flow"]

    selected_device = (request.GET.get("device_id") or "").strip()
    selected_event = (request.GET.get("event_type") or "").strip()
    plate_keyword = (request.GET.get("plate_keyword") or "").strip()
    start_date = (request.GET.get("start") or "").strip()
    end_date = (request.GET.get("end") or "").strip()
    heatmap_window = (request.GET.get("heatmap_window") or "24h").strip()

    start_dt = _day_boundary(start_date)
    end_dt = _day_boundary(end_date, end=True)
    devices = list(Device.objects.order_by("name", "device_id").values("device_id", "name"))

    def _apply_base_filters(qs):
        if selected_device:
            qs = qs.filter(device__device_id=selected_device)
        if start_dt:
            qs = qs.filter(occurred_at__gte=start_dt)
        if end_dt:
            qs = qs.filter(occurred_at__lte=end_dt)
        return qs

    plate_qs = _apply_base_filters(
        Event.objects.select_related("device").filter(event_type="plate").order_by("-occurred_at")
    )
    speed_qs = _apply_base_filters(
        Event.objects.select_related("device").filter(event_type="speed").order_by("-occurred_at")
    )
    flow_qs = _apply_base_filters(
        Event.objects.select_related("device").filter(event_type="flow").order_by("-occurred_at")
    )
    parking_qs = _apply_base_filters(
        Event.objects.select_related("device").filter(event_type="parking").order_by("-occurred_at")
    )

    if plate_keyword:
        plate_qs = plate_qs.filter(object_label__icontains=plate_keyword)

    last_plate = plate_qs.first()
    plate_today_count = plate_qs.filter(occurred_at__date=today).count()
    plate_last_hour_count = plate_qs.filter(occurred_at__gte=now - timezone.timedelta(hours=1)).count()

    def _speed_values(events):
        values = []
        for item in events:
            extra = item.extra or {}
            for key in ("speed_kmh", "speed_kmh_est", "speed_est_kmh"):
                val = extra.get(key)
                try:
                    f = float(val)
                except (TypeError, ValueError):
                    continue
                if f <= 0:
                    continue
                values.append(f)
                break
        return values

    def _avg_speed(events, fallback_events=None):
        values = _speed_values(events)
        if not values and fallback_events is not None:
            values = _speed_values(fallback_events)
        if not values:
            return 0.0
        return round(sum(values) / len(values), 1)

    speed_today_events = list(speed_qs.filter(occurred_at__date=today)[:500])
    speed_yesterday_events = list(speed_qs.filter(occurred_at__date=yesterday)[:500])
    flow_today_events = list(flow_qs.filter(occurred_at__date=today)[:800])
    flow_yesterday_events = list(flow_qs.filter(occurred_at__date=yesterday)[:800])
    speed_today_avg = _avg_speed(speed_today_events, fallback_events=flow_today_events)
    speed_yesterday_avg = _avg_speed(speed_yesterday_events, fallback_events=flow_yesterday_events)
    speed_delta = round(speed_today_avg - speed_yesterday_avg, 1) if speed_yesterday_avg else speed_today_avg
    speed_trend = (
        int(round(speed_delta * 100 / speed_yesterday_avg, 0)) if speed_yesterday_avg else 0
    )
    speed_over_today_count = sum(
        1 for item in speed_today_events if (item.extra or {}).get("over_speed")
    )

    speed_recent_events = list(speed_qs[:80])
    speed_over_events = [item for item in speed_recent_events if (item.extra or {}).get("over_speed")]
    for item in speed_over_events:
        extra = item.extra or {}
        item.speed_value = extra.get("speed_kmh")
        item.speed_limit = extra.get("speed_limit_kmh")
        if not item.snapshot_url and item.snapshot_file:
            try:
                item.snapshot_url = item.snapshot_file.url
            except Exception:
                item.snapshot_url = ""

    flow_today_count = flow_qs.filter(occurred_at__date=today).count()
    flow_last_hour_count = flow_qs.filter(occurred_at__gte=now - timezone.timedelta(hours=1)).count()

    current_hour = now.replace(minute=0, second=0, microsecond=0)
    flow_peak_window = "--"
    peak_count = -1
    traffic_trend_points = []
    raw_flow_counts = []
    for i in range(11, -1, -1):
        hour_start = current_hour - timezone.timedelta(hours=i)
        hour_end = hour_start + timezone.timedelta(hours=1)
        cnt = flow_qs.filter(occurred_at__gte=hour_start, occurred_at__lt=hour_end).count()
        raw_flow_counts.append(cnt)
        traffic_trend_points.append({"label": hour_start.strftime("%H:%M"), "count": cnt})
        if cnt > peak_count:
            peak_count = cnt
            flow_peak_window = f"{hour_start.strftime('%H:%M')}-{hour_end.strftime('%H:%M')}"

    max_flow_count = max(raw_flow_counts) if raw_flow_counts else 0
    for point in traffic_trend_points:
        if max_flow_count <= 0:
            point["height"] = 10
        else:
            point["height"] = max(10, int(round(point["count"] * 100 / max_flow_count)))

    parking_today_count = parking_qs.filter(occurred_at__date=today).count()
    parking_last_hour_count = parking_qs.filter(
        occurred_at__gte=now - timezone.timedelta(hours=1)
    ).count()

    speed_today_count = len(speed_today_events)
    total_base = max(flow_today_count, speed_today_count, speed_over_today_count + parking_today_count, 1)
    parking_pct = int(round(parking_today_count * 100 / total_base))
    over_pct = int(round(speed_over_today_count * 100 / total_base))
    normal_pct = max(0, 100 - parking_pct - over_pct)
    normal_deg = normal_pct * 3.6
    parking_deg = parking_pct * 3.6
    donut_style = (
        "background: conic-gradient("
        f"#22c55e 0 {normal_deg:.1f}deg, "
        f"#f97316 {normal_deg:.1f}deg {(normal_deg + parking_deg):.1f}deg, "
        f"#ff0000 {(normal_deg + parking_deg):.1f}deg 360deg);"
    )

    traffic_level_urgent = _apply_base_filters(
        Event.objects.filter(event_type__in=traffic_types, level=3)
    ).count()
    traffic_level_major = _apply_base_filters(
        Event.objects.filter(event_type__in=traffic_types, level=2)
    ).count()
    traffic_level_minor = _apply_base_filters(
        Event.objects.filter(event_type__in=traffic_types, level=1)
    ).count()

    raw_recent_events = list(plate_qs[:120])
    recent_events = []
    seen_plate_keys: set[str] = set()

    def _plate_list_key(value: str) -> str:
        text = str(value or "").strip().upper()
        if not text:
            return ""
        text = re.sub(r"[^0-9A-Z\u4e00-\u9fff]", "", text)
        return text

    for item in raw_recent_events:
        plate_text = _plate_label_with_hint(item.object_label)
        plate_key = _plate_list_key(plate_text)
        if not plate_key:
            continue
        if plate_key in {"-", "—", "--"}:
            continue
        if plate_key in seen_plate_keys:
            continue
        seen_plate_keys.add(plate_key)
        item.object_label = plate_text
        if not item.snapshot_url and item.snapshot_file:
            try:
                item.snapshot_url = item.snapshot_file.url
            except Exception:
                item.snapshot_url = ""
        recent_events.append(item)
        if len(recent_events) >= 12:
            break

    table_qs = _apply_base_filters(
        Event.objects.select_related("device")
        .filter(event_type__in=traffic_types)
        .order_by("-occurred_at")
    )
    if selected_event and selected_event != "all" and selected_event in traffic_types:
        table_qs = table_qs.filter(event_type=selected_event)
    if plate_keyword:
        table_qs = table_qs.filter(object_label__icontains=plate_keyword)
    table_events = list(table_qs[:8])

    type_label_map = {
        "plate": "车牌识别",
        "speed": "超速检测",
        "parking": "违停告警",
        "flow": "流量统计",
    }
    for item in table_events:
        item.display_type = type_label_map.get(item.event_type, item.event_type)
        if item.event_type == "plate":
            item.object_label = _plate_label_with_hint(item.object_label)
        speed_val = None
        if item.event_type == "speed":
            extra = item.extra or {}
            speed_val = extra.get("speed_kmh")
        item.speed_value = speed_val

    flow_distribution_rows = (
        flow_qs.filter(occurred_at__gte=now - timezone.timedelta(hours=1))
        .values("device__name")
        .annotate(total=Count("id"))
        .order_by("-total", "device__name")[:8]
    )
    flow_distribution = []
    max_flow_recent = max([row["total"] for row in flow_distribution_rows], default=0)
    for row in flow_distribution_rows:
        count = row["total"]
        bar_width = 8 if max_flow_recent <= 0 else max(8, int(round(count * 100 / max_flow_recent)))
        flow_distribution.append(
            {
                "name": row["device__name"] or "未命名设备",
                "count": count,
                "bar_width": bar_width,
            }
        )

    window_map = {
        "1h": (timezone.timedelta(hours=1), "近1小时"),
        "6h": (timezone.timedelta(hours=6), "近6小时"),
        "24h": (timezone.timedelta(hours=24), "近24小时"),
        "7d": (timezone.timedelta(days=7), "近7天"),
    }
    heat_delta, heat_label = window_map.get(heatmap_window, window_map["24h"])
    heat_qs = parking_qs.filter(occurred_at__gte=now - heat_delta)

    heat_rows = (
        heat_qs.values(
            "device_id",
            "device__name",
            "device__latitude",
            "device__longitude",
        )
        .annotate(total=Count("id"))
        .order_by("-total")
    )

    lat_values = [row["device__latitude"] for row in heat_rows if row["device__latitude"] is not None]
    lon_values = [row["device__longitude"] for row in heat_rows if row["device__longitude"] is not None]
    min_lat = min(lat_values) if lat_values else None
    max_lat = max(lat_values) if lat_values else None
    min_lon = min(lon_values) if lon_values else None
    max_lon = max(lon_values) if lon_values else None

    traffic_heatmap_points = []
    for row in heat_rows:
        device_id = row["device_id"]
        device_name = row["device__name"] or "未命名设备"
        total = row["total"]
        lat = row["device__latitude"]
        lon = row["device__longitude"]

        if (
            lat is not None
            and lon is not None
            and min_lat is not None
            and max_lat is not None
            and min_lon is not None
            and max_lon is not None
            and max_lat != min_lat
            and max_lon != min_lon
        ):
            x = 10 + (float(lon) - float(min_lon)) / (float(max_lon) - float(min_lon)) * 80
            y = 10 + (float(max_lat) - float(lat)) / (float(max_lat) - float(min_lat)) * 80
        else:
            digest = hashlib.md5(str(device_id).encode("utf-8")).hexdigest()
            x = 10 + (int(digest[:8], 16) % 80)
            y = 12 + (int(digest[8:16], 16) % 76)

        level = "minor"
        if total >= 8:
            level = "urgent"
        elif total >= 4:
            level = "major"
        size = 14 + min(28, total * 3)

        traffic_heatmap_points.append(
            {
                "x": round(x, 2),
                "y": round(y, 2),
                "size": size,
                "level": level,
                "label": f"{device_name} - 违停 {total} 起（{heat_label}）",
            }
        )

    parking_threshold_seconds = int(os.getenv("PARKING_SECONDS", "180"))
    speed_limit_kmh = float(os.getenv("SPEED_LIMIT_KMH", "60"))
    flow_interval_seconds = float(os.getenv("TRAFFIC_PROCESS_EVERY", "1.0"))
    traffic_runtime_tracker = (os.getenv("TRAFFIC_TRACKER_BACKEND", "botsort") or "botsort").strip().lower()
    if traffic_runtime_tracker not in {"simple_iou", "bytetrack", "botsort"}:
        traffic_runtime_tracker = "botsort"
    try:
        traffic_runtime_persist = max(
            0.5, min(30.0, float(os.getenv("TRAFFIC_TRACK_PERSIST_SECONDS", "2.0")))
        )
    except (TypeError, ValueError):
        traffic_runtime_persist = 2.0
    force_test = request.GET.get("test") == "1"
    test_mode = force_test or _env_bool("USE_TEST_VIDEO")

    # Keep traffic overlay detection active by always consuming overlay stream
    # with a concrete device id (default CAM-002 when no manual filter is chosen).
    fixed_video_abs_path = _traffic_page_fixed_video_abs_path()
    fixed_video_device_id = _traffic_page_bind_fixed_video_device(fixed_video_abs_path)
    active_stream_device_id = selected_device or fixed_video_device_id

    query_suffix = ""
    if active_stream_device_id:
        query_suffix = "?" + urlencode({"device_id": active_stream_device_id})
    traffic_live_api = f"/api/traffic/live/{query_suffix}"
    traffic_overlay_stream_api = f"/api/traffic/overlay/stream/{query_suffix}"
    traffic_overlay_capture_api = f"/api/traffic/overlay/capture/{query_suffix}"
    traffic_source_stream_url = _resolve_device_stream_url(active_stream_device_id)
    if not traffic_source_stream_url:
        traffic_source_stream_url = _resolve_env_stream_url(
            "TRAFFIC_STREAM_URL", "STREAM_URL", "CAPTURE_URL"
        )

    # Keep source and statistics bound to the same overlay channel so bbox does not
    # disappear when the device stream URL is switched to another local video.
    traffic_overlay_url = traffic_overlay_stream_api
    traffic_capture_url = traffic_overlay_capture_api
    traffic_overlay_url = _normalize_stream_url(traffic_overlay_url)
    traffic_capture_url = _normalize_stream_url(traffic_capture_url)
    traffic_source_stream_url = _normalize_stream_url(traffic_source_stream_url)
    traffic_test_video_url = ""
    if test_mode:
        traffic_test_video_url = ""
    live_vehicle_count = 0

    traffic_model_meta = _model_meta("traffic", "models/yolov8n.pt", 0.35, 640)
    plate_model_meta = _model_meta("plate", "models/plate.pt", 0.35, 640)
    traffic_image_enhance = _env_bool("TRAFFIC_IMAGE_ENHANCE", True)
    traffic_image_pipeline = os.getenv(
        "TRAFFIC_IMAGE_PIPELINE", "gamma,clahe,denoise,sharpen"
    )

    return render(
        request,
        "traffic.html",
        {
            "last_plate": last_plate,
            "plate_today_count": plate_today_count,
            "plate_last_hour_count": plate_last_hour_count,
            "recent_plate_events": recent_events,
            "traffic_table_events": table_events,
            "speed_today_avg": speed_today_avg,
            "speed_delta": speed_delta,
            "speed_trend": speed_trend,
            "speed_over_today_count": speed_over_today_count,
            "speed_over_events": speed_over_events,
            "flow_today_count": flow_today_count,
            "flow_last_hour_count": flow_last_hour_count,
            "flow_peak_window": flow_peak_window,
            "parking_today_count": parking_today_count,
            "parking_last_hour_count": parking_last_hour_count,
            "traffic_normal_pct": normal_pct,
            "traffic_parking_pct": parking_pct,
            "traffic_over_pct": over_pct,
            "traffic_donut_style": donut_style,
            "traffic_level_urgent": traffic_level_urgent,
            "traffic_level_major": traffic_level_major,
            "traffic_level_minor": traffic_level_minor,
            "parking_threshold_seconds": parking_threshold_seconds,
            "speed_limit_kmh": speed_limit_kmh,
            "flow_interval_seconds": flow_interval_seconds,
            "traffic_runtime_tracker": traffic_runtime_tracker,
            "traffic_runtime_persist": f"{traffic_runtime_persist:.1f}",
            "traffic_overlay_url": traffic_overlay_url,
            "traffic_capture_url": traffic_capture_url,
            "traffic_source_stream_url": traffic_source_stream_url,
            "traffic_test_video_url": traffic_test_video_url,
            "traffic_live_api": traffic_live_api,
            "live_vehicle_count": live_vehicle_count,
            "traffic_trend_points": traffic_trend_points,
            "traffic_flow_distribution": flow_distribution,
            "traffic_heatmap_points": traffic_heatmap_points,
            "traffic_heatmap_window": heatmap_window,
            "traffic_heatmap_window_label": heat_label,
            "traffic_heatmap_total": heat_qs.count(),
            "traffic_heatmap_urgent": heat_qs.filter(level=3).count(),
            "traffic_heatmap_major": heat_qs.filter(level=2).count(),
            "traffic_heatmap_minor": heat_qs.filter(level=1).count(),
            "traffic_model_meta": traffic_model_meta,
            "plate_model_meta": plate_model_meta,
            "traffic_image_enhance": traffic_image_enhance,
            "traffic_image_pipeline": traffic_image_pipeline,
            "filter_devices": devices,
            "filter_device_id": selected_device,
            "filter_event_type": selected_event,
            "filter_plate_keyword": plate_keyword,
            "filter_start": start_date,
            "filter_end": end_date,
        },
    )


@ensure_csrf_cookie
@login_required
def environment(request):
    _maybe_cleanup_missing_media("web:environment")
    now = timezone.now()
    today = timezone.localdate()
    env_types = ["fire", "temperature", "smoke"]
    selected_device = (request.GET.get("device_id") or "").strip()
    selected_event = (request.GET.get("event_type") or "").strip()
    region_keyword = (request.GET.get("region_keyword") or "").strip()
    start_date = (request.GET.get("start") or "").strip()
    end_date = (request.GET.get("end") or "").strip()
    start_dt = _day_boundary(start_date)
    end_dt = _day_boundary(end_date, end=True)

    devices = list(Device.objects.order_by("name", "device_id").values("device_id", "name"))
    qs = Event.objects.select_related("device").filter(event_type__in=env_types)
    if selected_device:
        qs = qs.filter(device__device_id=selected_device)
    if selected_event and selected_event in env_types:
        qs = qs.filter(event_type=selected_event)
    if region_keyword:
        qs = qs.filter(device__region__name__icontains=region_keyword)
    if start_dt:
        qs = qs.filter(occurred_at__gte=start_dt)
    if end_dt:
        qs = qs.filter(occurred_at__lte=end_dt)
    qs = qs.order_by("-occurred_at")

    def _parse_float(value, default):
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    def _clamp(value, min_v, max_v):
        return max(min_v, min(max_v, value))

    def _env_defaults():
        return {
            "fire_conf": _parse_float(os.getenv("FIRE_CONF", "0.6"), 0.6),
            "smoke_conf": _parse_float(os.getenv("SMOKE_CONF", "0.6"), 0.6),
            "temp_threshold_c": _parse_float(os.getenv("TEMP_THRESHOLD_C", "55"), 55.0),
            "temp_enabled": os.getenv("TEMP_ENABLED", "0") == "1",
        }

    def _get_config():
        cfg = EnvConfig.objects.first()
        if cfg:
            return cfg
        defaults = _env_defaults()
        return EnvConfig.objects.create(**defaults)

    if request.method == "POST":
        if not (request.user.is_staff or request.user.is_superuser):
            query = {
                "forbidden": "1",
                "device_id": (request.POST.get("device_id") or "").strip(),
                "event_type": (request.POST.get("event_type") or "").strip(),
                "region_keyword": (request.POST.get("region_keyword") or "").strip(),
                "start": (request.POST.get("start") or "").strip(),
                "end": (request.POST.get("end") or "").strip(),
            }
            query = {k: v for k, v in query.items() if v}
            return redirect(f"{request.path}?{urlencode(query)}")
        cfg = _get_config()
        fire_conf = _parse_float(request.POST.get("fire_conf"), cfg.fire_conf)
        smoke_conf = _parse_float(request.POST.get("smoke_conf"), cfg.smoke_conf)
        temp_threshold = _parse_float(request.POST.get("temp_threshold_c"), cfg.temp_threshold_c)
        temp_enabled = request.POST.get("temp_enabled") in {"1", "on", "true", "True"}

        cfg.fire_conf = _clamp(fire_conf, 0.05, 0.99)
        cfg.smoke_conf = _clamp(smoke_conf, 0.05, 0.99)
        cfg.temp_threshold_c = _clamp(temp_threshold, 1.0, 200.0)
        cfg.temp_enabled = temp_enabled
        cfg.save(update_fields=["fire_conf", "smoke_conf", "temp_threshold_c", "temp_enabled", "updated_at"])
        query = {
            "saved": "1",
            "device_id": (request.POST.get("device_id") or "").strip(),
            "event_type": (request.POST.get("event_type") or "").strip(),
            "region_keyword": (request.POST.get("region_keyword") or "").strip(),
            "start": (request.POST.get("start") or "").strip(),
            "end": (request.POST.get("end") or "").strip(),
        }
        query = {k: v for k, v in query.items() if v}
        return redirect(f"{request.path}?{urlencode(query)}")

    cfg = _get_config()

    try:
        stream_page = int(request.GET.get("stream_page") or 1)
    except (TypeError, ValueError):
        stream_page = 1
    stream_page = max(1, stream_page)
    stream_page_size = 5

    snapshot_event_qs = qs.filter(
        Q(snapshot_file__isnull=False)
        | (Q(snapshot_url__isnull=False) & ~Q(snapshot_url=""))
    )
    stream_paginator = Paginator(snapshot_event_qs, stream_page_size)
    env_stream_page_obj = stream_paginator.get_page(stream_page)
    recent_events = _keep_existing_snapshot_events(list(env_stream_page_obj.object_list))

    table_candidates = list(snapshot_event_qs[:24])
    table_events = _keep_existing_snapshot_events(table_candidates)[:8]

    env_stream_query = request.GET.copy()
    if "stream_page" in env_stream_query:
        env_stream_query.pop("stream_page")
    env_stream_query = env_stream_query.urlencode()
    env_stream_page_range = _build_page_range(env_stream_page_obj, radius=2)

    def _extract_temp_value(event):
        extra = event.extra or {}
        temp_val = extra.get("temperature_c")
        threshold_val = extra.get("threshold_c")
        if temp_val is None and isinstance(event.object_label, str):
            text = event.object_label.strip().replace("℃", "").replace("C", "").replace("c", "")
            try:
                temp_val = float(text)
            except (TypeError, ValueError):
                temp_val = None
        try:
            temp_val = float(temp_val) if temp_val is not None else None
        except (TypeError, ValueError):
            temp_val = None
        try:
            threshold_val = float(threshold_val) if threshold_val is not None else None
        except (TypeError, ValueError):
            threshold_val = None
        return temp_val, threshold_val

    latest_temp = None
    latest_temp_time = None
    latest_temp_threshold = None

    today_qs = qs.filter(occurred_at__date=today)
    last_hour_qs = qs.filter(occurred_at__gte=now - timezone.timedelta(hours=1))
    prev_hour_start = now - timezone.timedelta(hours=2)
    prev_hour_end = now - timezone.timedelta(hours=1)
    prev_hour_qs = qs.filter(occurred_at__gte=prev_hour_start, occurred_at__lt=prev_hour_end)

    fire_today_count = today_qs.filter(event_type="fire").count()
    temp_today_count = today_qs.filter(event_type="temperature").count()
    smoke_today_count = today_qs.filter(event_type="smoke").count()

    fire_last_hour_count = last_hour_qs.filter(event_type="fire").count()
    temp_last_hour_count = last_hour_qs.filter(event_type="temperature").count()
    smoke_last_hour_count = last_hour_qs.filter(event_type="smoke").count()

    fire_prev_hour_count = prev_hour_qs.filter(event_type="fire").count()
    temp_prev_hour_count = prev_hour_qs.filter(event_type="temperature").count()
    smoke_prev_hour_count = prev_hour_qs.filter(event_type="smoke").count()

    def _trend(cur, prev):
        if prev <= 0:
            return 100 if cur > 0 else 0
        return int(round((cur - prev) * 100 / prev))

    fire_trend = _trend(fire_last_hour_count, fire_prev_hour_count)
    temp_trend = _trend(temp_last_hour_count, temp_prev_hour_count)
    smoke_trend = _trend(smoke_last_hour_count, smoke_prev_hour_count)

    level_urgent = qs.filter(level=3).count()
    level_major = qs.filter(level=2).count()
    level_minor = qs.filter(level=1).count()

    if level_urgent:
        risk_level = "高"
    elif level_major:
        risk_level = "中"
    else:
        risk_level = "低"

    env_total_today = today_qs.count()
    fire_pct = int(round((fire_today_count * 100 / env_total_today), 0)) if env_total_today else 0
    temp_pct = int(round((temp_today_count * 100 / env_total_today), 0)) if env_total_today else 0
    smoke_fire_count = smoke_today_count + fire_today_count
    smoke_fire_pct = (
        int(round((smoke_fire_count * 100 / env_total_today), 0)) if env_total_today else 0
    )
    safe_pct = max(0, 100 - temp_pct - smoke_fire_pct)
    abnormal_pct = 100 - safe_pct if env_total_today else 0

    safe_deg = int(round(safe_pct * 3.6))
    temp_deg = int(round(temp_pct * 3.6))
    temp_end = min(360, safe_deg + temp_deg)
    donut_style = (
        "conic-gradient(#22c55e 0 {safe}deg, #f97316 {safe}deg {temp_end}deg, "
        "#ff0000 {temp_end}deg 360deg)"
    ).format(safe=safe_deg, temp_end=temp_end)

    # 12-hour trend (hourly)
    current_hour = now.replace(minute=0, second=0, microsecond=0)
    trend_points = []
    raw_counts = []
    for i in range(11, -1, -1):
        hour_start = current_hour - timezone.timedelta(hours=i)
        hour_end = hour_start + timezone.timedelta(hours=1)
        cnt = qs.filter(occurred_at__gte=hour_start, occurred_at__lt=hour_end).count()
        raw_counts.append(cnt)
        trend_points.append(
            {
                "label": hour_start.strftime("%H:%M"),
                "count": cnt,
            }
        )

    max_count = max(raw_counts) if raw_counts else 0
    for point in trend_points:
        if max_count <= 0:
            point["height"] = 10
        else:
            point["height"] = max(10, int(round(point["count"] * 100 / max_count)))

    # device distribution (today)
    device_rows = (
        today_qs.values("device__name")
        .annotate(total=Count("id"))
        .order_by("-total", "device__name")[:8]
    )
    env_total = today_qs.count()
    device_stats = []
    for row in device_rows:
        ratio = int(round((row["total"] * 100 / env_total), 0)) if env_total else 0
        device_stats.append(
            {
                "name": row["device__name"] or "未命名设备",
                "count": row["total"],
                "ratio": ratio,
                "bar_width": max(8, ratio) if row["total"] > 0 else 4,
            }
        )

    # heatmap points by device/region with time window
    window_key = request.GET.get("heatmap_window", "24h")
    window_map = {
        "1h": (timezone.timedelta(hours=1), "近1小时"),
        "6h": (timezone.timedelta(hours=6), "近6小时"),
        "24h": (timezone.timedelta(hours=24), "近24小时"),
        "7d": (timezone.timedelta(days=7), "近7天"),
    }
    delta, window_label = window_map.get(window_key, window_map["24h"])
    window_start = now - delta
    heatmap_qs = qs.filter(occurred_at__gte=window_start)

    device_window_rows = (
        heatmap_qs.values(
            "device_id",
            "device__name",
            "device__region__name",
            "device__latitude",
            "device__longitude",
        )
        .annotate(total=Count("id"))
        .order_by("-total")
    )

    device_urgent = {
        row["device_id"]: row["total"]
        for row in heatmap_qs.filter(level=3).values("device_id").annotate(total=Count("id"))
    }
    device_major = {
        row["device_id"]: row["total"]
        for row in heatmap_qs.filter(level=2).values("device_id").annotate(total=Count("id"))
    }

    lat_values = [row["device__latitude"] for row in device_window_rows if row["device__latitude"]]
    lon_values = [row["device__longitude"] for row in device_window_rows if row["device__longitude"]]
    min_lat = min(lat_values) if lat_values else None
    max_lat = max(lat_values) if lat_values else None
    min_lon = min(lon_values) if lon_values else None
    max_lon = max(lon_values) if lon_values else None

    heatmap_points = []
    for row in device_window_rows:
        device_id = row["device_id"]
        device_name = row["device__name"] or "未命名设备"
        region_name = row["device__region__name"] or "未分区"
        total = row["total"]
        urgent = device_urgent.get(device_id, 0)
        major = device_major.get(device_id, 0)

        lat = row["device__latitude"]
        lon = row["device__longitude"]
        if lat is not None and lon is not None and min_lat is not None and max_lat is not None:
            if max_lat != min_lat and max_lon != min_lon:
                x = 10 + (float(lon) - float(min_lon)) / (float(max_lon) - float(min_lon)) * 80
                y = 10 + (float(max_lat) - float(lat)) / (float(max_lat) - float(min_lat)) * 80
            else:
                x, y = 50, 50
        else:
            key = f"{device_id}-{region_name}"
            digest = hashlib.md5(key.encode("utf-8")).hexdigest()
            x = 10 + (int(digest[:8], 16) % 80)
            y = 12 + (int(digest[8:16], 16) % 76)

        size = 16 + min(24, total * 2)
        if urgent > 0:
            level = "urgent"
        elif major > 0:
            level = "major"
        else:
            level = "minor"

        label = f"{device_name} - {region_name} - {total} 次（{window_label}）"

        heatmap_points.append(
            {
                "x": round(x, 2),
                "y": round(y, 2),
                "size": size,
                "level": level,
                "label": label,
            }
        )

    heatmap_total = heatmap_qs.count()
    heatmap_level_urgent = heatmap_qs.filter(level=3).count()
    heatmap_level_major = heatmap_qs.filter(level=2).count()
    heatmap_level_minor = heatmap_qs.filter(level=1).count()

    type_label_map = {
        "fire": "火灾检测",
        "temperature": "温度异常",
        "smoke": "烟雾检测",
    }
    level_label_map = {1: "一般", 2: "重要", 3: "紧急"}
    for item in recent_events + table_events:
        item.display_type = type_label_map.get(item.event_type, item.event_type)
        item.level_label = level_label_map.get(item.level, item.level)
        if not item.snapshot_url and item.snapshot_file:
            try:
                item.snapshot_url = item.snapshot_file.url
            except Exception:
                item.snapshot_url = ""
        temp_val, threshold_val = _extract_temp_value(item)
        if item.event_type == "temperature" and temp_val is not None:
            item.temp_display = f"{temp_val:.1f}℃"
        else:
            item.temp_display = None
        if latest_temp is None and item.event_type == "temperature" and temp_val is not None:
            latest_temp = round(temp_val, 1)
            latest_temp_time = item.occurred_at
            latest_temp_threshold = threshold_val

    if latest_temp_threshold is None:
        latest_temp_threshold = cfg.temp_threshold_c

    # Keep environment overlay detection active by always consuming overlay stream
    # with a concrete device id (default CAM-003 when no manual filter is chosen).
    fixed_video_abs_path = _environment_page_fixed_video_abs_path()
    fixed_video_device_id = _environment_page_bind_fixed_video_device(fixed_video_abs_path)
    active_stream_device_id = selected_device or fixed_video_device_id

    query_suffix = ""
    if active_stream_device_id:
        query_suffix = "?" + urlencode({"device_id": active_stream_device_id})
    env_live_api = f"/api/environment/live/{query_suffix}"
    env_overlay_stream_api = f"/api/environment/overlay/stream/{query_suffix}"
    env_overlay_capture_api = f"/api/environment/overlay/capture/{query_suffix}"
    env_source_stream_url = _resolve_device_stream_url(active_stream_device_id)
    if not env_source_stream_url:
        env_source_stream_url = _resolve_env_stream_url(
            "ENV_STREAM_URL", "STREAM_URL", "CAPTURE_URL"
        )

    # Keep environment stream on overlay channel so bbox rendering stays enabled.
    env_stream_url = env_overlay_stream_api
    env_stream_is_capture = False
    env_source_stream_url = _normalize_stream_url(env_source_stream_url)
    smoke_fire_live_count = 0
    fire_conf = cfg.fire_conf
    smoke_conf = cfg.smoke_conf
    temp_threshold_c = cfg.temp_threshold_c
    temp_enabled = cfg.temp_enabled

    config_saved = request.GET.get("saved") == "1"
    config_forbidden = request.GET.get("forbidden") == "1"
    env_model_meta = _model_meta("environment", "models/fire_smoke.pt", 0.6, 640)
    env_image_enhance = _env_bool("ENV_IMAGE_ENHANCE", True)
    env_image_pipeline = os.getenv("ENV_IMAGE_PIPELINE", "gamma,clahe,denoise,sharpen")

    quality_values = []
    for item in recent_events:
        extra = item.extra or {}
        try:
            quality_values.append(float(extra.get("vision_quality")))
        except (TypeError, ValueError):
            continue
    env_avg_vision_quality = (
        round(sum(quality_values) / len(quality_values), 1) if quality_values else None
    )

    return render(
        request,
        "environment.html",
        {
            "recent_events": recent_events,
            "table_events": table_events,
            "fire_today_count": fire_today_count,
            "fire_last_hour_count": fire_last_hour_count,
            "fire_trend": fire_trend,
            "temp_today_count": temp_today_count,
            "temp_last_hour_count": temp_last_hour_count,
            "temp_trend": temp_trend,
            "smoke_today_count": smoke_today_count,
            "smoke_last_hour_count": smoke_last_hour_count,
            "smoke_trend": smoke_trend,
            "level_urgent": level_urgent,
            "level_major": level_major,
            "level_minor": level_minor,
            "risk_level": risk_level,
            "safe_pct": safe_pct,
            "abnormal_pct": abnormal_pct,
            "temp_pct": temp_pct,
            "smoke_fire_pct": smoke_fire_pct,
            "donut_style": donut_style,
            "trend_points": trend_points,
            "device_stats": device_stats,
            "heatmap_points": heatmap_points,
            "heatmap_window": window_key,
            "heatmap_window_label": window_label,
            "heatmap_total": heatmap_total,
            "heatmap_level_urgent": heatmap_level_urgent,
            "heatmap_level_major": heatmap_level_major,
            "heatmap_level_minor": heatmap_level_minor,
            "env_stream_url": env_stream_url,
            "env_stream_is_capture": env_stream_is_capture,
            "env_overlay_stream_url": env_overlay_stream_api,
            "env_overlay_capture_url": env_overlay_capture_api,
            "env_source_stream_url": env_source_stream_url,
            "env_live_api": env_live_api,
            "smoke_fire_live_count": smoke_fire_live_count,
            "latest_temp": latest_temp,
            "latest_temp_time": latest_temp_time,
            "latest_temp_threshold": latest_temp_threshold,
            "fire_conf": fire_conf,
            "smoke_conf": smoke_conf,
            "temp_threshold_c": temp_threshold_c,
            "temp_enabled": temp_enabled,
            "config_saved": config_saved,
            "config_forbidden": config_forbidden,
            "env_model_meta": env_model_meta,
            "env_image_enhance": env_image_enhance,
            "env_image_pipeline": env_image_pipeline,
            "env_avg_vision_quality": env_avg_vision_quality,
            "env_stream_page_obj": env_stream_page_obj,
            "env_stream_page_range": env_stream_page_range,
            "env_stream_query": env_stream_query,
            "env_stream_total": stream_paginator.count,
            "filter_devices": devices,
            "filter_device_id": selected_device,
            "filter_event_type": selected_event,
            "filter_region_keyword": region_keyword,
            "filter_start": start_date,
            "filter_end": end_date,
        },
    )


@ensure_csrf_cookie
@login_required
def personnel(request):
    _maybe_cleanup_missing_media("web:personnel")
    now = timezone.now()
    today = timezone.localdate()
    person_types = ["face", "entry", "exit", "fall", "crowd", "intrusion"]
    selected_device = (request.GET.get("device_id") or "").strip()
    selected_event = (request.GET.get("event_type") or "").strip()
    person_keyword = (request.GET.get("person_keyword") or "").strip()
    identity_keyword = (request.GET.get("identity_keyword") or "").strip()
    min_fused_score_raw = (request.GET.get("min_fused_score") or "").strip()
    has_fusion = (request.GET.get("has_fusion") or "").strip().lower() in {"1", "true", "yes", "on"}
    start_date = (request.GET.get("start") or "").strip()
    end_date = (request.GET.get("end") or "").strip()
    heatmap_window = (request.GET.get("heatmap_window") or "24h").strip()

    min_fused_score = None
    if min_fused_score_raw:
        try:
            min_fused_score = max(0.0, min(1.0, float(min_fused_score_raw)))
            min_fused_score_raw = f"{min_fused_score:.2f}"
        except (TypeError, ValueError):
            min_fused_score = None
            min_fused_score_raw = ""

    start_dt = _day_boundary(start_date)
    end_dt = _day_boundary(end_date, end=True)
    devices = list(Device.objects.order_by("name", "device_id").values("device_id", "name"))

    qs = Event.objects.select_related("device").filter(event_type__in=person_types)
    if selected_device:
        qs = qs.filter(device__device_id=selected_device)
    if selected_event and selected_event in person_types:
        qs = qs.filter(event_type=selected_event)
    if start_dt:
        qs = qs.filter(occurred_at__gte=start_dt)
    if end_dt:
        qs = qs.filter(occurred_at__lte=end_dt)
    if person_keyword:
        qs = qs.filter(
            Q(object_label__icontains=person_keyword)
            | Q(behavior_label__icontains=person_keyword)
            | Q(extra__name__icontains=person_keyword)
            | Q(extra__identity_id__icontains=person_keyword)
        )
    if identity_keyword:
        qs = qs.filter(extra__identity_id__icontains=identity_keyword)
    if has_fusion:
        qs = qs.filter(extra__fused_score__isnull=False)
    if min_fused_score is not None:
        qs = qs.filter(extra__fused_score__gte=min_fused_score)
    qs = qs.order_by("-occurred_at")

    snapshot_event_qs = qs.filter(
        Q(snapshot_file__isnull=False)
        | (Q(snapshot_url__isnull=False) & ~Q(snapshot_url=""))
    )
    recent_events = _keep_existing_snapshot_events(list(snapshot_event_qs[:18]))[:12]
    table_events = _keep_existing_snapshot_events(list(snapshot_event_qs[:24]))[:8]

    today_qs = qs.filter(occurred_at__date=today)
    last_hour_qs = qs.filter(occurred_at__gte=now - timezone.timedelta(hours=1))
    prev_hour_start = now - timezone.timedelta(hours=2)
    prev_hour_end = now - timezone.timedelta(hours=1)
    prev_hour_qs = qs.filter(occurred_at__gte=prev_hour_start, occurred_at__lt=prev_hour_end)

    def _max_person_count(event_qs, limit: int = 240) -> int:
        max_count = 0
        rows = list(
            event_qs.select_related(None)
            .order_by("-occurred_at")
            .values_list("extra", flat=True)[: max(1, int(limit))]
        )
        for raw_extra in rows:
            extra = raw_extra if isinstance(raw_extra, dict) else {}
            for key in ("person_count", "current_count", "total_count", "count"):
                value = extra.get(key)
                if value in (None, ""):
                    continue
                try:
                    current = max(0, int(value))
                except (TypeError, ValueError):
                    try:
                        current = max(0, int(float(value)))
                    except (TypeError, ValueError):
                        continue
                if current > max_count:
                    max_count = current
                break
        return int(max_count)

    face_today_raw = int(today_qs.filter(event_type="face").count())
    entry_today_count = today_qs.filter(event_type="entry").count()
    exit_today_count = today_qs.filter(event_type="exit").count()
    fall_today_count = today_qs.filter(event_type="fall").count()

    face_last_hour_raw = int(last_hour_qs.filter(event_type="face").count())
    face_prev_hour_raw = int(prev_hour_qs.filter(event_type="face").count())
    entry_last_hour_count = int(last_hour_qs.filter(event_type="entry").count())
    entry_prev_hour_count = int(prev_hour_qs.filter(event_type="entry").count())

    today_peak_person_count = _max_person_count(today_qs)
    hour_peak_person_count = _max_person_count(last_hour_qs)
    prev_hour_peak_person_count = _max_person_count(prev_hour_qs)

    face_today_count = max(face_today_raw, int(entry_today_count), today_peak_person_count)
    face_last_hour_count = max(face_last_hour_raw, entry_last_hour_count, hour_peak_person_count)
    face_prev_hour_count = max(
        face_prev_hour_raw,
        entry_prev_hour_count,
        prev_hour_peak_person_count,
    )
    fall_last_hour_count = last_hour_qs.filter(event_type="fall").count()
    fall_prev_hour_count = prev_hour_qs.filter(event_type="fall").count()

    def _trend(cur, prev):
        if prev <= 0:
            return 100 if cur > 0 else 0
        return int(round((cur - prev) * 100 / prev))

    face_trend = _trend(face_last_hour_count, face_prev_hour_count)
    fall_trend = _trend(fall_last_hour_count, fall_prev_hour_count)

    level_urgent = qs.filter(level=3).count()
    level_major = qs.filter(level=2).count()
    level_minor = qs.filter(level=1).count()

    total_today = today_qs.count()
    abnormal_today = today_qs.filter(event_type__in=["fall", "crowd", "intrusion"]).count()
    fall_pct = int(round((fall_today_count * 100 / total_today), 0)) if total_today else 0
    abnormal_pct = int(round((abnormal_today * 100 / total_today), 0)) if total_today else 0
    normal_pct = max(0, 100 - abnormal_pct) if total_today else 100
    stay_abnormal_pct = max(0, abnormal_pct - fall_pct)
    normal_deg = normal_pct * 3.6
    fall_deg = fall_pct * 3.6
    personnel_donut_style = (
        "background: conic-gradient("
        f"#22c55e 0 {normal_deg:.1f}deg, "
        f"#f97316 {normal_deg:.1f}deg {(normal_deg + fall_deg):.1f}deg, "
        f"#ff0000 {(normal_deg + fall_deg):.1f}deg 360deg);"
    )

    live_person_count = 0

    current_hour = now.replace(minute=0, second=0, microsecond=0)
    entry_peak_window = "--"
    peak_count = -1
    personnel_trend_points = []
    trend_raw = []
    for i in range(11, -1, -1):
        hour_start = current_hour - timezone.timedelta(hours=i)
        hour_end = hour_start + timezone.timedelta(hours=1)
        in_cnt = qs.filter(
            event_type="entry", occurred_at__gte=hour_start, occurred_at__lt=hour_end
        ).count()
        out_cnt = qs.filter(
            event_type="exit", occurred_at__gte=hour_start, occurred_at__lt=hour_end
        ).count()
        total_cnt = in_cnt + out_cnt
        trend_raw.append(total_cnt)
        personnel_trend_points.append(
            {
                "label": hour_start.strftime("%H:%M"),
                "count": total_cnt,
                "entry": in_cnt,
                "exit": out_cnt,
            }
        )
        if total_cnt > peak_count:
            peak_count = total_cnt
            entry_peak_window = f"{hour_start.strftime('%H:%M')}-{hour_end.strftime('%H:%M')}"

    max_trend_count = max(trend_raw) if trend_raw else 0
    for point in personnel_trend_points:
        if max_trend_count <= 0:
            point["height"] = 10
        else:
            point["height"] = max(10, int(round(point["count"] * 100 / max_trend_count)))

    window_map = {
        "1h": (timezone.timedelta(hours=1), "近1小时"),
        "6h": (timezone.timedelta(hours=6), "近6小时"),
        "24h": (timezone.timedelta(hours=24), "近24小时"),
        "7d": (timezone.timedelta(days=7), "近7天"),
    }
    heat_delta, heat_label = window_map.get(heatmap_window, window_map["24h"])
    heat_qs = qs.filter(
        event_type__in=["fall", "crowd", "intrusion"], occurred_at__gte=now - heat_delta
    )
    heat_rows = (
        heat_qs.values("device_id", "device__name", "device__latitude", "device__longitude")
        .annotate(total=Count("id"))
        .order_by("-total")
    )

    lat_values = [row["device__latitude"] for row in heat_rows if row["device__latitude"] is not None]
    lon_values = [row["device__longitude"] for row in heat_rows if row["device__longitude"] is not None]
    min_lat = min(lat_values) if lat_values else None
    max_lat = max(lat_values) if lat_values else None
    min_lon = min(lon_values) if lon_values else None
    max_lon = max(lon_values) if lon_values else None

    personnel_heatmap_points = []
    for row in heat_rows:
        device_id = row["device_id"]
        device_name = row["device__name"] or "未命名设备"
        total = row["total"]
        lat = row["device__latitude"]
        lon = row["device__longitude"]

        if (
            lat is not None
            and lon is not None
            and min_lat is not None
            and max_lat is not None
            and min_lon is not None
            and max_lon is not None
            and max_lat != min_lat
            and max_lon != min_lon
        ):
            x = 10 + (float(lon) - float(min_lon)) / (float(max_lon) - float(min_lon)) * 80
            y = 10 + (float(max_lat) - float(lat)) / (float(max_lat) - float(min_lat)) * 80
        else:
            digest = hashlib.md5(str(device_id).encode("utf-8")).hexdigest()
            x = 10 + (int(digest[:8], 16) % 80)
            y = 12 + (int(digest[8:16], 16) % 76)

        level = "minor"
        if total >= 6:
            level = "urgent"
        elif total >= 3:
            level = "major"
        size = 14 + min(28, total * 3)

        personnel_heatmap_points.append(
            {
                "x": round(x, 2),
                "y": round(y, 2),
                "size": size,
                "level": level,
                "label": f"{device_name} - 风险 {total} 起（{heat_label}）",
            }
        )

    region_rows = (
        today_qs.values("device__region__name")
        .annotate(total=Count("id"))
        .order_by("-total", "device__region__name")[:8]
    )
    personnel_region_stats = []
    max_region_count = max([row["total"] for row in region_rows], default=0)
    for row in region_rows:
        count = row["total"]
        bar_width = 8 if max_region_count <= 0 else max(8, int(round(count * 100 / max_region_count)))
        personnel_region_stats.append(
            {
                "name": row["device__region__name"] or "未分区",
                "count": count,
                "bar_width": bar_width,
            }
        )

    type_label_map = {
        "face": "人脸识别",
        "entry": "进入",
        "exit": "离开",
        "fall": "摔倒告警",
        "crowd": "人员聚集",
        "intrusion": "区域入侵",
    }
    level_label_map = {1: "一般", 2: "重要", 3: "紧急"}
    for item in recent_events + table_events:
        extra = item.extra if isinstance(item.extra, dict) else {}
        item.display_type = type_label_map.get(item.event_type, item.event_type)
        item.level_label = level_label_map.get(item.level, item.level)
        item.person_display = (
            item.object_label
            or (extra.get("name") if isinstance(extra, dict) else "")
            or item.behavior_label
            or "—"
        )
        identity = str(extra.get("identity_id") or "").strip()
        track_id = extra.get("track_id")
        if not identity and track_id not in (None, ""):
            identity = f"track-{track_id}"
        item.identity_display = identity

        fused_score = None
        try:
            raw_fused = extra.get("fused_score")
            if raw_fused not in (None, ""):
                fused_score = max(0.0, min(1.0, float(raw_fused)))
        except (TypeError, ValueError):
            fused_score = None
        item.fusion_score = fused_score
        item.has_fusion_score = fused_score is not None
        item.fusion_score_pct = int(round((fused_score or 0.0) * 100))

        gait_frames_collected = 0
        gait_window_frames = 0
        try:
            gait_frames_collected = int(extra.get("gait_frames_collected") or 0)
        except (TypeError, ValueError):
            gait_frames_collected = 0
        try:
            gait_window_frames = int(extra.get("gait_window_frames") or 0)
        except (TypeError, ValueError):
            gait_window_frames = 0
        item.gait_frames_collected = gait_frames_collected
        item.gait_window_frames = gait_window_frames

        if not item.snapshot_url and item.snapshot_file:
            try:
                item.snapshot_url = item.snapshot_file.url
            except Exception:
                item.snapshot_url = ""

    fusion_score_values = [
        float(item.fusion_score)
        for item in recent_events
        if getattr(item, "has_fusion_score", False)
    ]
    personnel_fusion_avg_score = (
        round(sum(fusion_score_values) / len(fusion_score_values), 3)
        if fusion_score_values
        else None
    )
    personnel_fusion_cov_pct = (
        int(round(len(fusion_score_values) * 100 / len(recent_events)))
        if recent_events
        else 0
    )
    personnel_identity_count = sum(
        1 for item in recent_events if getattr(item, "identity_display", "")
    )

    force_test = request.GET.get("test") == "1"
    test_mode = force_test or _env_bool("USE_TEST_VIDEO")

    # Keep personnel overlay detection active by always consuming overlay stream with
    # a concrete device id (default CAM-004 when no manual filter is chosen).
    fixed_video_abs_path = _personnel_page_fixed_video_abs_path()
    fixed_video_device_id = _personnel_page_bind_fixed_video_device(fixed_video_abs_path)
    active_stream_device_id = selected_device or fixed_video_device_id

    query_suffix = ""
    if active_stream_device_id:
        query_suffix = "?" + urlencode({"device_id": active_stream_device_id})
    personnel_live_api = f"/api/personnel/live/{query_suffix}"
    personnel_overlay_stream_url = f"/api/personnel/overlay/stream/{query_suffix}"
    personnel_overlay_capture_url = f"/api/personnel/overlay/capture/{query_suffix}"
    if test_mode:
        # Use overlay server directly in test mode to reduce proxy overhead and improve smoothness.
        overlay_host = os.getenv("PERSONNEL_OVERLAY_HOST", "127.0.0.1")
        overlay_port = os.getenv("PERSONNEL_OVERLAY_PORT", "9302")
        personnel_stream_url = f"http://{overlay_host}:{overlay_port}/stream"
        if active_stream_device_id:
            personnel_stream_url = f"{personnel_stream_url}?device_id={quote(active_stream_device_id)}"
    else:
        personnel_stream_url = _resolve_device_stream_url(active_stream_device_id)
        if not personnel_stream_url:
            personnel_stream_url = _resolve_env_stream_url(
                "PERSONNEL_STREAM_URL", "PERSONNEL_CAPTURE_URL", "CAPTURE_URL"
            )
        if not personnel_stream_url:
            personnel_stream_url = personnel_overlay_stream_url

    # For fixed local video mode, keep fallback on overlay stream so bbox rendering stays enabled.
    if fixed_video_device_id and not selected_device:
        personnel_stream_url = personnel_overlay_stream_url

    personnel_stream_is_capture = (
        "/capture" in personnel_stream_url.lower() if personnel_stream_url else False
    )

    if active_stream_device_id:
        primary_device = Device.objects.filter(device_id=active_stream_device_id).first()
    else:
        primary_device = Device.objects.order_by("id").first()
    personnel_device_name = primary_device.name if primary_device else "camera01"

    personnel_model_meta = _model_meta("personnel", "models/yolov8n.pt", 0.35, 640)
    pose_model_meta = _model_meta("pose", "models/yolov8n-pose.pt", 0.35, 640)
    personnel_profile = _profile_task("personnel")
    personnel_image_enhance = _env_bool("PERSONNEL_IMAGE_ENHANCE", True)
    personnel_image_pipeline = os.getenv(
        "PERSONNEL_IMAGE_PIPELINE", "gamma,clahe,denoise,sharpen"
    )
    personnel_fall_mode = (os.getenv("FALL_MODE", "heuristic") or "heuristic").strip().lower()
    personnel_reid_enabled = bool(
        personnel_profile.get("reid_enabled", _env_bool("PERSONNEL_REID_ENABLED", True))
    )
    personnel_gait_enabled = bool(
        personnel_profile.get("gait_enabled", _env_bool("PERSONNEL_GAIT_ENABLED", True))
    )
    personnel_fusion_threshold = personnel_profile.get(
        "fusion_threshold", os.getenv("PERSONNEL_FUSION_THRESHOLD", "0.58")
    )
    try:
        personnel_fusion_threshold = float(personnel_fusion_threshold)
    except (TypeError, ValueError):
        personnel_fusion_threshold = 0.58

    return render(
        request,
        "personnel.html",
        {
            "recent_events": recent_events,
            "table_events": table_events,
            "face_today_count": face_today_count,
            "entry_today_count": entry_today_count,
            "exit_today_count": exit_today_count,
            "fall_today_count": fall_today_count,
            "face_last_hour_count": face_last_hour_count,
            "fall_last_hour_count": fall_last_hour_count,
            "face_trend": face_trend,
            "fall_trend": fall_trend,
            "entry_peak_window": entry_peak_window,
            "live_person_count": live_person_count,
            "level_urgent": level_urgent,
            "level_major": level_major,
            "level_minor": level_minor,
            "personnel_stream_url": personnel_stream_url,
            "personnel_stream_is_capture": personnel_stream_is_capture,
            "personnel_live_api": personnel_live_api,
            "personnel_overlay_stream_url": personnel_overlay_stream_url,
            "personnel_overlay_capture_url": personnel_overlay_capture_url,
            "personnel_device_name": personnel_device_name,
            "personnel_normal_pct": normal_pct,
            "personnel_fall_pct": fall_pct,
            "personnel_stay_abnormal_pct": stay_abnormal_pct,
            "personnel_abnormal_pct": abnormal_pct,
            "personnel_donut_style": personnel_donut_style,
            "personnel_trend_points": personnel_trend_points,
            "personnel_heatmap_points": personnel_heatmap_points,
            "personnel_heatmap_window": heatmap_window,
            "personnel_heatmap_window_label": heat_label,
            "personnel_heatmap_total": heat_qs.count(),
            "personnel_heatmap_urgent": heat_qs.filter(level=3).count(),
            "personnel_heatmap_major": heat_qs.filter(level=2).count(),
            "personnel_heatmap_minor": heat_qs.filter(level=1).count(),
            "personnel_region_stats": personnel_region_stats,
            "personnel_model_meta": personnel_model_meta,
            "pose_model_meta": pose_model_meta,
            "personnel_image_enhance": personnel_image_enhance,
            "personnel_image_pipeline": personnel_image_pipeline,
            "personnel_fall_mode": personnel_fall_mode,
            "personnel_reid_enabled": personnel_reid_enabled,
            "personnel_gait_enabled": personnel_gait_enabled,
            "personnel_fusion_threshold": personnel_fusion_threshold,
            "personnel_fusion_avg_score": personnel_fusion_avg_score,
            "personnel_fusion_cov_pct": personnel_fusion_cov_pct,
            "personnel_identity_count": personnel_identity_count,
            "filter_devices": devices,
            "filter_device_id": selected_device,
            "filter_event_type": selected_event,
            "filter_person_keyword": person_keyword,
            "filter_identity_keyword": identity_keyword,
            "filter_min_fused_score": min_fused_score_raw,
            "filter_has_fusion": has_fusion,
            "filter_start": start_date,
            "filter_end": end_date,
        },
    )




@ensure_csrf_cookie
@login_required
def storage(request):
    return render(request, "storage.html")


@ensure_csrf_cookie
@login_required
def gis(request):
    return render(
        request,
        "gis.html",
        {
            "amap_key": settings.AMAP_KEY,
            "amap_security_js_code": settings.AMAP_SECURITY_JS_CODE,
            "map_force_fallback": bool(getattr(settings, "MAP_FORCE_FALLBACK", False)),
            "amap_key_masked": _mask_key(settings.AMAP_KEY),
            "amap_web_key_masked": _mask_key(getattr(settings, "AMAP_WEB_KEY", "")),
        },
    )


@ensure_csrf_cookie
@login_required
def drone(request):
    return render(
        request,
        "drone.html",
        {
            "amap_key": settings.AMAP_KEY,
            "amap_security_js_code": settings.AMAP_SECURITY_JS_CODE,
            "map_force_fallback": bool(getattr(settings, "MAP_FORCE_FALLBACK", False)),
            "amap_key_masked": _mask_key(settings.AMAP_KEY),
        },
    )


@ensure_csrf_cookie
@login_required
@user_passes_test(lambda user: user.is_staff or user.is_superuser)
def users(request):
    return render(request, "users.html")


@ensure_csrf_cookie
@login_required
@user_passes_test(lambda user: user.is_staff or user.is_superuser)
def system_config(request):
    return render(request, "system_config.html")


@ensure_csrf_cookie
@login_required
def profile(request):
    error_message = ""
    success_message = ""

    if request.method == "POST":
        username = request.POST.get("username", "").strip()
        current_password = request.POST.get("current_password", "").strip()
        new_password = request.POST.get("new_password", "").strip()
        confirm_password = request.POST.get("confirm_password", "").strip()

        if not username:
            error_message = "账号不能为空"
        else:
            User = get_user_model()
            if User.objects.filter(username=username).exclude(id=request.user.id).exists():
                error_message = "账号已被使用，请更换"
            else:
                if new_password or confirm_password:
                    if not current_password:
                        error_message = "请输入当前密码"
                    elif not request.user.check_password(current_password):
                        error_message = "当前密码不正确"
                    elif new_password != confirm_password:
                        error_message = "两次输入的新密码不一致"
                    elif len(new_password) < 6:
                        error_message = "新密码长度至少 6 位"
                    else:
                        try:
                            validate_password(new_password, user=request.user)
                        except ValidationError as exc:
                            error_message = "；".join(exc.messages)
                        else:
                            request.user.username = username
                            request.user.set_password(new_password)
                            request.user.save(update_fields=["username", "password"])
                            from django.contrib.auth import update_session_auth_hash

                            update_session_auth_hash(request, request.user)
                            success_message = "账号与密码已更新"
                else:
                    request.user.username = username
                    request.user.save(update_fields=["username"])
                    success_message = "账号信息已更新"

    return render(
        request,
        "profile.html",
        {"error_message": error_message, "success_message": success_message},
    )
