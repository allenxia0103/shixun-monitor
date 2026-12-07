import base64
import hashlib
import hmac
import math
import random
import re

import csv

import json
import io

import os

import time
import threading
from pathlib import Path
from statistics import mean
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, quote, urlencode, urlparse
from urllib.request import Request, urlopen

from uuid import uuid4
from zoneinfo import ZoneInfo



from django.conf import settings

from django.core.cache import cache

from django.core.files.base import ContentFile

from django.http import HttpResponse, JsonResponse, StreamingHttpResponse

from django.db.models import Q, Count, Max, FloatField, F

from django.db.models.functions import TruncDate, Cast, TruncHour

from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required

from django.utils import timezone

from django.utils.dateparse import parse_date, parse_datetime

from django.views.decorators.csrf import csrf_exempt

try:
    import cv2
    import numpy as np
except Exception:  # pragma: no cover
    cv2 = None
    np = None

try:
    from ultralytics import YOLO
except Exception:  # pragma: no cover
    YOLO = None

try:
    from asgiref.sync import async_to_sync
    from channels.layers import get_channel_layer
except Exception:  # pragma: no cover
    async_to_sync = None

    def get_channel_layer():
        return None



from core.maintenance import (

    cleanup_expired_recordings,

    cleanup_missing_recordings,

    cleanup_missing_snapshots,

    compute_recording_stats,

    compute_storage_stats,
    delete_recording_copy,
    ensure_recording_copies,
    is_copy_required,

    media_path_from_url,
    recording_copy_abs_path,
    recording_copy_url,

    sync_recordings_from_files,

)

from core.models import (
    Device,
    DroneDevice,
    DroneTelemetry,
    IngestSecurityCheckLog,
    Event,
    PersonTrackFeature,
    Recording,
    Region,
    PoliceType,
    EnvConfig,
    WorkerConfig,
    EdgeNode,
    EdgeNodeAlert,
    TemperatureReading,
)

from .ai_proxy import (
    HTTPError as AIHTTPError,
    URLError as AIURLError,
    build_context_snapshot,
    build_mock_reply,
    is_quota_error_detail,
    proxy_chat_completion,
    run_action as run_ai_action,
)





def _level_to_archive_label(level: int) -> str:
    return {3: "urgent", 2: "important", 1: "normal"}.get(level, "normal")


def _level_dir_name(level: int) -> str:

    return {3: "urgent", 2: "important", 1: "normal"}.get(level, "normal")





_CACHE_MISS = object()

EVENT_SCOPE_TYPES = {
    "traffic": ["plate", "speed", "parking", "flow"],
    "environment": ["fire", "smoke", "temperature"],
    "personnel": ["face", "entry", "exit", "fall", "crowd", "intrusion"],
}





def _setting_int(name: str, default: int) -> int:

    try:

        return int(getattr(settings, name, default))

    except (TypeError, ValueError):

        return default





_STATS_CACHE_SECONDS = _setting_int("STATS_CACHE_SECONDS", 60)

_STORAGE_CACHE_SECONDS = _setting_int("STORAGE_CACHE_SECONDS", 60)

_MAINTENANCE_INTERVAL_SECONDS = _setting_int("MAINTENANCE_INTERVAL_SECONDS", 300)
_MISSING_MEDIA_CLEANUP_INTERVAL_SECONDS = _setting_int(
    "MISSING_MEDIA_CLEANUP_INTERVAL_SECONDS", 5
)
_MISSING_MEDIA_CLEANUP_LIMIT = _setting_int("MISSING_MEDIA_CLEANUP_LIMIT", 1200)





def _cache_get_or_set(key: str, ttl: int, factory):

    cached = cache.get(key, _CACHE_MISS)

    if cached is not _CACHE_MISS:

        return cached

    value = factory()

    cache.set(key, value, ttl)

    return value





def _env_config_defaults():
    def _to_float(value, default):
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    return {
        "fire_conf": _to_float(os.getenv("FIRE_CONF", "0.6"), 0.6),
        "smoke_conf": _to_float(os.getenv("SMOKE_CONF", "0.6"), 0.6),
        "temp_threshold_c": _to_float(os.getenv("TEMP_THRESHOLD_C", "55"), 55.0),
        "temp_enabled": os.getenv("TEMP_ENABLED", "0") == "1",
    }


def _get_env_config() -> EnvConfig:
    cfg = EnvConfig.objects.first()
    if cfg:
        return cfg
    return EnvConfig.objects.create(**_env_config_defaults())


def _clamp_float(value, min_v, max_v, default):
    try:
        val = float(value)
    except (TypeError, ValueError):
        return default
    return max(min_v, min(max_v, val))


def _to_int(value, default: int) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return int(default)


def _to_bool(value, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    return default


def _worker_config_defaults(scope: str) -> dict:
    if scope == "traffic":
        tracker_backend = ((os.getenv("TRAFFIC_TRACKER_BACKEND") or "botsort").strip().lower())
        if tracker_backend not in {"simple_iou", "bytetrack", "botsort"}:
            tracker_backend = "botsort"
        return {
            "process_every_seconds": _clamp_float(
                os.getenv("TRAFFIC_PROCESS_EVERY"), 0.1, 30.0, 1.0
            ),
            "plate_conf": _clamp_float(os.getenv("PLATE_CONF"), 0.01, 0.99, 0.35),
            "plate_imgsz": _to_int(os.getenv("PLATE_IMGSZ"), 640),
            "ocr_conf": _clamp_float(
                os.getenv("PLATE_OCR_CONF", os.getenv("OCR_CONF")), 0.01, 1.0, 0.55
            ),
            "ocr_recalibrate_enabled": _to_bool(
                os.getenv("PLATE_OCR_RECALIBRATE_ENABLED"), True
            ),
            "ocr_recal_w_ocr": _clamp_float(
                os.getenv("PLATE_OCR_RECAL_W_OCR"), 0.0, 1.0, 0.70
            ),
            "ocr_recal_w_det": _clamp_float(
                os.getenv("PLATE_OCR_RECAL_W_DET"), 0.0, 1.0, 0.20
            ),
            "ocr_recal_w_assoc": _clamp_float(
                os.getenv("PLATE_OCR_RECAL_W_ASSOC"), 0.0, 1.0, 0.05
            ),
            "ocr_recal_w_quality": _clamp_float(
                os.getenv("PLATE_OCR_RECAL_W_QUALITY"), 0.0, 1.0, 0.05
            ),
            "ocr_recal_min_quality": _clamp_float(
                os.getenv("PLATE_OCR_RECAL_MIN_QUALITY"), 0.0, 1.0, 0.18
            ),
            "plate_cooldown_seconds": _clamp_float(
                os.getenv("PLATE_COOLDOWN"), 1.0, 600.0, 60.0
            ),
            "traffic_conf": _clamp_float(os.getenv("TRAFFIC_CONF"), 0.01, 0.99, 0.35),
            "traffic_imgsz": _to_int(os.getenv("TRAFFIC_IMGSZ"), 640),
            "max_det": _to_int(os.getenv("TRAFFIC_MAX_DET"), 25),
            "speed_limit_kmh": _clamp_float(os.getenv("SPEED_LIMIT_KMH"), 1.0, 200.0, 60.0),
            "speed_distance_m": _clamp_float(os.getenv("SPEED_DISTANCE_M"), 0.5, 200.0, 8.0),
            "speed_cooldown_seconds": _clamp_float(
                os.getenv("SPEED_COOLDOWN"), 1.0, 600.0, 8.0
            ),
            "parking_seconds": _clamp_float(os.getenv("PARKING_SECONDS"), 3.0, 3600.0, 180.0),
            "parking_move_px": _clamp_float(os.getenv("PARKING_MOVE_PX"), 1.0, 200.0, 8.0),
            "parking_cooldown_seconds": _clamp_float(
                os.getenv("PARKING_COOLDOWN"), 1.0, 600.0, 60.0
            ),
            "track_iou": _clamp_float(os.getenv("TRACK_IOU"), 0.05, 0.95, 0.3),
            "track_max_misses": _to_int(os.getenv("TRACK_MAX_MISSES"), 5),
            "tracker_backend": tracker_backend,
            "track_persist_seconds": _clamp_float(
                os.getenv("TRAFFIC_TRACK_PERSIST_SECONDS"), 0.5, 30.0, 2.0
            ),
            "sahi_enabled": _to_bool(os.getenv("TRAFFIC_SAHI_ENABLED"), True),
            "sahi_slice_height": _to_int(os.getenv("TRAFFIC_SAHI_SLICE_HEIGHT"), 640),
            "sahi_slice_width": _to_int(os.getenv("TRAFFIC_SAHI_SLICE_WIDTH"), 640),
            "sahi_overlap_height_ratio": _clamp_float(
                os.getenv("TRAFFIC_SAHI_OVERLAP_HEIGHT_RATIO"), 0.05, 0.6, 0.25
            ),
            "sahi_overlap_width_ratio": _clamp_float(
                os.getenv("TRAFFIC_SAHI_OVERLAP_WIDTH_RATIO"), 0.05, 0.6, 0.25
            ),
            "image_enhance": _to_bool(os.getenv("TRAFFIC_IMAGE_ENHANCE"), True),
        }
    if scope == "environment":
        cfg = _get_env_config()
        return {
            "process_every_seconds": _clamp_float(os.getenv("ENV_PROCESS_EVERY"), 0.2, 30.0, 2.0),
            "fire_conf": float(cfg.fire_conf),
            "smoke_conf": float(cfg.smoke_conf),
            "temp_threshold_c": float(cfg.temp_threshold_c),
            "temp_enabled": bool(cfg.temp_enabled),
            "env_imgsz": _to_int(os.getenv("ENV_IMGSZ"), 640),
            "event_cooldown_seconds": _clamp_float(os.getenv("ENV_COOLDOWN"), 1.0, 600.0, 30.0),
            "temp_cooldown_seconds": _clamp_float(os.getenv("TEMP_COOLDOWN"), 1.0, 1800.0, 60.0),
            "sahi_enabled": _to_bool(os.getenv("ENV_SAHI_ENABLED"), True),
            "sahi_slice_height": _to_int(os.getenv("ENV_SAHI_SLICE_HEIGHT"), 640),
            "sahi_slice_width": _to_int(os.getenv("ENV_SAHI_SLICE_WIDTH"), 640),
            "sahi_overlap_height_ratio": _clamp_float(
                os.getenv("ENV_SAHI_OVERLAP_HEIGHT_RATIO"), 0.05, 0.6, 0.25
            ),
            "sahi_overlap_width_ratio": _clamp_float(
                os.getenv("ENV_SAHI_OVERLAP_WIDTH_RATIO"), 0.05, 0.6, 0.25
            ),
            "image_enhance": _to_bool(os.getenv("ENV_IMAGE_ENHANCE"), True),
        }
    if scope == "personnel":
        return {
            "process_every_seconds": _clamp_float(
                os.getenv("PERSONNEL_PROCESS_EVERY"), 0.1, 30.0, 0.12
            ),
            "personnel_conf": _clamp_float(os.getenv("PERSONNEL_CONF"), 0.01, 0.99, 0.35),
            "personnel_imgsz": _to_int(os.getenv("PERSONNEL_IMGSZ"), 640),
            "max_det": _to_int(os.getenv("PERSONNEL_MAX_DET"), 20),
            "entry_cooldown_seconds": _clamp_float(
                os.getenv("ENTRY_COOLDOWN"), 0.5, 120.0, 2.0
            ),
            "intrusion_enabled": _to_bool(os.getenv("PERSONNEL_INTRUSION_ENABLED"), True),
            "intrusion_dwell_frames": _to_int(os.getenv("PERSONNEL_INTRUSION_DWELL_FRAMES"), 6),
            "intrusion_cooldown_seconds": _clamp_float(
                os.getenv("PERSONNEL_INTRUSION_COOLDOWN_SECONDS"), 1.0, 600.0, 20.0
            ),
            "intrusion_min_area": _to_int(os.getenv("PERSONNEL_INTRUSION_MIN_AREA"), 2500),
            "fall_aspect_threshold": _clamp_float(
                os.getenv("FALL_ASPECT"), 0.6, 4.0, 1.2
            ),
            "fall_frames": _to_int(os.getenv("FALL_FRAMES"), 3),
            "fall_min_area": _to_int(os.getenv("FALL_MIN_AREA"), 2500),
            "fall_cooldown_seconds": _clamp_float(
                os.getenv("FALL_COOLDOWN"), 1.0, 600.0, 30.0
            ),
            "face_enabled": _to_bool(os.getenv("FACE_ENABLED"), True),
            "face_frame_interval": _clamp_float(
                os.getenv("FACE_FRAME_INTERVAL"), 0.2, 30.0, 1.5
            ),
            "face_cooldown_seconds": _clamp_float(
                os.getenv("FACE_COOLDOWN"), 1.0, 600.0, 8.0
            ),
            "track_iou": _clamp_float(os.getenv("PERSONNEL_TRACK_IOU"), 0.05, 0.95, 0.3),
            "track_max_misses": _to_int(os.getenv("PERSONNEL_TRACK_MAX_MISSES"), 5),
            "track_match_threshold": _clamp_float(
                os.getenv("PERSONNEL_TRACK_MATCH_THRESHOLD"), 0.05, 0.95, 0.32
            ),
            "reid_enabled": _to_bool(os.getenv("PERSONNEL_REID_ENABLED"), True),
            "reid_weight": _clamp_float(os.getenv("PERSONNEL_REID_WEIGHT"), 0.0, 1.0, 0.4),
            "gait_enabled": _to_bool(os.getenv("PERSONNEL_GAIT_ENABLED"), True),
            "gait_window_frames": _to_int(os.getenv("GAIT_WINDOW_FRAMES"), 90),
            "gait_min_frames": _to_int(os.getenv("GAIT_MIN_FRAMES"), 24),
            "gait_weight": _clamp_float(os.getenv("PERSONNEL_GAIT_WEIGHT"), 0.0, 1.0, 0.35),
            "motion_weight": _clamp_float(os.getenv("PERSONNEL_MOTION_WEIGHT"), 0.0, 1.0, 0.25),
            "fusion_threshold": _clamp_float(
                os.getenv("PERSONNEL_FUSION_THRESHOLD"), 0.1, 0.99, 0.58
            ),
            "appearance_ema_alpha": _clamp_float(
                os.getenv("PERSONNEL_APPEARANCE_EMA_ALPHA"), 0.01, 0.95, 0.3
            ),
            "identity_ttl_seconds": _clamp_float(
                os.getenv("PERSONNEL_IDENTITY_TTL_SECONDS"), 5.0, 3600.0, 120.0
            ),
            "image_enhance": _to_bool(os.getenv("PERSONNEL_IMAGE_ENHANCE"), True),
        }
    if scope == "platform":
        return {
            "arming_enabled": _to_bool(os.getenv("PLATFORM_ARMING_ENABLED"), True),
            "arming_start": (os.getenv("PLATFORM_ARMING_START") or "22:00").strip() or "22:00",
            "arming_end": (os.getenv("PLATFORM_ARMING_END") or "06:00").strip() or "06:00",
            "timezone": (os.getenv("PLATFORM_TIMEZONE") or "Asia/Shanghai").strip()
            or "Asia/Shanghai",
            "notify_enabled": _to_bool(os.getenv("PLATFORM_NOTIFY_ENABLED"), False),
            "notify_channels": ["webhook"],
            "notify_webhook_url": (os.getenv("PLATFORM_NOTIFY_WEBHOOK_URL") or "").strip(),
            "notify_events": ["fire", "smoke", "intrusion", "fall"],
            "notify_min_level": _to_int(os.getenv("PLATFORM_NOTIFY_MIN_LEVEL"), 2),
            "notify_cooldown_seconds": _clamp_float(
                os.getenv("PLATFORM_NOTIFY_COOLDOWN_SECONDS"), 0.0, 3600.0, 60.0
            ),
            "edge_heartbeat_timeout_seconds": _clamp_float(
                os.getenv("PLATFORM_EDGE_HEARTBEAT_TIMEOUT_SECONDS"), 10.0, 3600.0, 60.0
            ),
            "edge_offline_grace_seconds": _clamp_float(
                os.getenv("PLATFORM_EDGE_OFFLINE_GRACE_SECONDS"), 0.0, 3600.0, 30.0
            ),
            "edge_alert_cooldown_seconds": _clamp_float(
                os.getenv("PLATFORM_EDGE_ALERT_COOLDOWN_SECONDS"), 0.0, 3600.0, 120.0
            ),
            "stream_reconnect_max_retries": _to_int(
                os.getenv("PLATFORM_STREAM_RECONNECT_MAX_RETRIES"), 20
            ),
            "stream_reconnect_backoff_seconds": _clamp_float(
                os.getenv("PLATFORM_STREAM_RECONNECT_BACKOFF_SECONDS"), 0.1, 60.0, 2.0
            ),
            "module_runtime_alert_enabled": _to_bool(
                os.getenv("PLATFORM_MODULE_RUNTIME_ALERT_ENABLED"), True
            ),
            "module_runtime_alert_cooldown_seconds": _clamp_float(
                os.getenv("PLATFORM_MODULE_RUNTIME_ALERT_COOLDOWN_SECONDS"), 0.0, 3600.0, 300.0
            ),
            "module_runtime_emit_recovery": _to_bool(
                os.getenv("PLATFORM_MODULE_RUNTIME_EMIT_RECOVERY"), True
            ),
            "quality_alert_enabled": _to_bool(
                os.getenv("PLATFORM_QUALITY_ALERT_ENABLED"), True
            ),
            "quality_alert_min_issues": _to_int(
                os.getenv("PLATFORM_QUALITY_ALERT_MIN_ISSUES"), 1
            ),
            "quality_alert_cooldown_seconds": _clamp_float(
                os.getenv("PLATFORM_QUALITY_ALERT_COOLDOWN_SECONDS"), 10.0, 3600.0, 180.0
            ),
            "event_rule_enabled": _to_bool(
                os.getenv("PLATFORM_EVENT_RULE_ENABLED"), True
            ),
            "event_rule_suppress_enabled": _to_bool(
                os.getenv("PLATFORM_EVENT_RULE_SUPPRESS_ENABLED"), True
            ),
            "event_rule_window_seconds": _clamp_float(
                os.getenv("PLATFORM_EVENT_RULE_WINDOW_SECONDS"), 1.0, 3600.0, 60.0
            ),
            "event_rule_escalate_enabled": _to_bool(
                os.getenv("PLATFORM_EVENT_RULE_ESCALATE_ENABLED"), True
            ),
            "event_rule_escalate_threshold": _to_int(
                os.getenv("PLATFORM_EVENT_RULE_ESCALATE_THRESHOLD"), 3
            ),
            "event_rule_max_level": _to_int(
                os.getenv("PLATFORM_EVENT_RULE_MAX_LEVEL"), 3
            ),
            "event_rule_use_identity": _to_bool(
                os.getenv("PLATFORM_EVENT_RULE_USE_IDENTITY"), True
            ),
            "event_rule_event_types": ["fire", "smoke", "intrusion", "fall", "crowd", "other"],
        }
    return {}


def _is_hhmm(text: str) -> bool:
    value = str(text or "").strip()
    if len(value) != 5 or value[2] != ":":
        return False
    hh = value[:2]
    mm = value[3:]
    if not (hh.isdigit() and mm.isdigit()):
        return False
    h = int(hh)
    m = int(mm)
    return 0 <= h <= 23 and 0 <= m <= 59


def _list_from_value(value) -> list[str]:
    if isinstance(value, list):
        values = value
    elif isinstance(value, str):
        values = [item.strip() for item in value.split(",")]
    else:
        values = []
    dedup = []
    seen = set()
    for item in values:
        text = str(item or "").strip()
        if not text:
            continue
        if text in seen:
            continue
        seen.add(text)
        dedup.append(text)
    return dedup


def _sanitize_worker_payload(scope: str, payload: dict) -> dict:
    if not isinstance(payload, dict):
        return {}
    if scope == "traffic":
        out = dict(payload)
        defaults = _worker_config_defaults("traffic")
        if "tracker_backend" in out:
            backend = str(out.get("tracker_backend") or "").strip().lower()
            allowed = {"simple_iou", "bytetrack", "botsort"}
            out["tracker_backend"] = backend if backend in allowed else str(
                defaults.get("tracker_backend") or "botsort"
            )
        if "track_persist_seconds" in out:
            default_val = float(defaults.get("track_persist_seconds") or 2.0)
            out["track_persist_seconds"] = _clamp_float(
                out.get("track_persist_seconds"), 0.5, 30.0, default_val
            )
        if "sahi_enabled" in out:
            out["sahi_enabled"] = _to_bool(out.get("sahi_enabled"), bool(defaults.get("sahi_enabled")))
        if "sahi_slice_height" in out:
            out["sahi_slice_height"] = max(
                160,
                min(1600, _to_int(out.get("sahi_slice_height"), int(defaults.get("sahi_slice_height") or 640))),
            )
        if "sahi_slice_width" in out:
            out["sahi_slice_width"] = max(
                160,
                min(1600, _to_int(out.get("sahi_slice_width"), int(defaults.get("sahi_slice_width") or 640))),
            )
        if "sahi_overlap_height_ratio" in out:
            out["sahi_overlap_height_ratio"] = _clamp_float(
                out.get("sahi_overlap_height_ratio"),
                0.05,
                0.6,
                float(defaults.get("sahi_overlap_height_ratio") or 0.25),
            )
        if "sahi_overlap_width_ratio" in out:
            out["sahi_overlap_width_ratio"] = _clamp_float(
                out.get("sahi_overlap_width_ratio"),
                0.05,
                0.6,
                float(defaults.get("sahi_overlap_width_ratio") or 0.25),
            )
        if "ocr_recalibrate_enabled" in out:
            out["ocr_recalibrate_enabled"] = _to_bool(
                out.get("ocr_recalibrate_enabled"),
                bool(defaults.get("ocr_recalibrate_enabled")),
            )
        for key in {
            "ocr_recal_w_ocr",
            "ocr_recal_w_det",
            "ocr_recal_w_assoc",
            "ocr_recal_w_quality",
            "ocr_recal_min_quality",
        }:
            if key in out:
                out[key] = _clamp_float(
                    out.get(key),
                    0.0,
                    1.0,
                    float(defaults.get(key) or 0.0),
                )
        return out
    if scope == "environment":
        out = dict(payload)
        defaults = _worker_config_defaults("environment")
        if "sahi_enabled" in out:
            out["sahi_enabled"] = _to_bool(out.get("sahi_enabled"), bool(defaults.get("sahi_enabled")))
        if "sahi_slice_height" in out:
            out["sahi_slice_height"] = max(
                160,
                min(1600, _to_int(out.get("sahi_slice_height"), int(defaults.get("sahi_slice_height") or 640))),
            )
        if "sahi_slice_width" in out:
            out["sahi_slice_width"] = max(
                160,
                min(1600, _to_int(out.get("sahi_slice_width"), int(defaults.get("sahi_slice_width") or 640))),
            )
        if "sahi_overlap_height_ratio" in out:
            out["sahi_overlap_height_ratio"] = _clamp_float(
                out.get("sahi_overlap_height_ratio"),
                0.05,
                0.6,
                float(defaults.get("sahi_overlap_height_ratio") or 0.25),
            )
        if "sahi_overlap_width_ratio" in out:
            out["sahi_overlap_width_ratio"] = _clamp_float(
                out.get("sahi_overlap_width_ratio"),
                0.05,
                0.6,
                float(defaults.get("sahi_overlap_width_ratio") or 0.25),
            )
        return out
    if scope != "platform":
        return payload

    out = dict(payload)
    defaults = _worker_config_defaults("platform")

    for key in {
        "arming_enabled",
        "notify_enabled",
        "module_runtime_alert_enabled",
        "module_runtime_emit_recovery",
        "quality_alert_enabled",
        "event_rule_enabled",
        "event_rule_suppress_enabled",
        "event_rule_escalate_enabled",
        "event_rule_use_identity",
    }:
        if key in out:
            out[key] = _to_bool(out.get(key), bool(defaults.get(key)))

    for key in {
        "notify_min_level",
        "stream_reconnect_max_retries",
        "quality_alert_min_issues",
        "event_rule_escalate_threshold",
        "event_rule_max_level",
    }:
        if key in out:
            default_val = int(defaults.get(key) or 0)
            out[key] = _to_int(out.get(key), default_val)

    if "notify_min_level" in out:
        out["notify_min_level"] = max(1, min(int(out["notify_min_level"]), 3))
    if "stream_reconnect_max_retries" in out:
        out["stream_reconnect_max_retries"] = max(0, min(int(out["stream_reconnect_max_retries"]), 500))
    if "quality_alert_min_issues" in out:
        out["quality_alert_min_issues"] = max(1, min(int(out["quality_alert_min_issues"]), 10))
    if "event_rule_escalate_threshold" in out:
        out["event_rule_escalate_threshold"] = max(
            1, min(int(out["event_rule_escalate_threshold"]), 50)
        )
    if "event_rule_max_level" in out:
        out["event_rule_max_level"] = max(1, min(int(out["event_rule_max_level"]), 3))

    for key, bounds in {
        "notify_cooldown_seconds": (0.0, 3600.0),
        "edge_heartbeat_timeout_seconds": (10.0, 3600.0),
        "edge_offline_grace_seconds": (0.0, 3600.0),
        "edge_alert_cooldown_seconds": (0.0, 3600.0),
        "stream_reconnect_backoff_seconds": (0.1, 60.0),
        "module_runtime_alert_cooldown_seconds": (0.0, 3600.0),
        "quality_alert_cooldown_seconds": (10.0, 3600.0),
        "event_rule_window_seconds": (1.0, 3600.0),
    }.items():
        if key in out:
            default_val = float(defaults.get(key) or 0.0)
            out[key] = _clamp_float(out.get(key), bounds[0], bounds[1], default_val)

    if "arming_start" in out:
        candidate = str(out.get("arming_start") or "").strip()
        out["arming_start"] = candidate if _is_hhmm(candidate) else str(defaults.get("arming_start"))
    if "arming_end" in out:
        candidate = str(out.get("arming_end") or "").strip()
        out["arming_end"] = candidate if _is_hhmm(candidate) else str(defaults.get("arming_end"))

    if "timezone" in out:
        tz = str(out.get("timezone") or "").strip()
        out["timezone"] = tz[:64] if tz else str(defaults.get("timezone"))

    if "notify_webhook_url" in out:
        url = str(out.get("notify_webhook_url") or "").strip()
        out["notify_webhook_url"] = url[:1024]

    if "notify_channels" in out:
        parsed = _list_from_value(out.get("notify_channels"))
        allowed = {"webhook", "dingtalk", "feishu", "sms", "email", "internal_api"}
        out["notify_channels"] = [item for item in parsed if item in allowed] or list(
            defaults.get("notify_channels") or []
        )

    if "notify_events" in out:
        parsed = _list_from_value(out.get("notify_events"))
        allowed_events = {
            "plate",
            "speed",
            "parking",
            "flow",
            "fire",
            "smoke",
            "temperature",
            "face",
            "entry",
            "exit",
            "fall",
            "crowd",
            "intrusion",
            "other",
        }
        out["notify_events"] = [item for item in parsed if item in allowed_events] or list(
            defaults.get("notify_events") or []
        )
    if "event_rule_event_types" in out:
        parsed = _list_from_value(out.get("event_rule_event_types"))
        allowed_events = {
            "plate",
            "speed",
            "parking",
            "flow",
            "fire",
            "smoke",
            "temperature",
            "face",
            "entry",
            "exit",
            "fall",
            "crowd",
            "intrusion",
            "other",
        }
        out["event_rule_event_types"] = [item for item in parsed if item in allowed_events] or list(
            defaults.get("event_rule_event_types") or []
        )

    return out


def _serialize_worker_config(config: WorkerConfig) -> dict:
    payload = config.payload if isinstance(config.payload, dict) else {}
    resolved = _worker_config_defaults(config.scope)
    resolved.update(payload)
    return {
        "scope": config.scope,
        "payload": payload,
        "resolved": resolved,
        "updated_at": config.updated_at,
        "created_at": config.created_at,
    }


def _get_worker_config_record(scope: str) -> WorkerConfig:
    cfg, _ = WorkerConfig.objects.get_or_create(scope=scope, defaults={"payload": {}})
    return cfg


def _get_worker_resolved(scope: str) -> tuple[WorkerConfig, dict, dict]:
    cfg = _get_worker_config_record(scope)
    payload = cfg.payload if isinstance(cfg.payload, dict) else {}
    resolved = _worker_config_defaults(scope)
    resolved.update(payload)
    return cfg, payload, resolved


def _feedback_window_start(window_key: str) -> timezone.datetime:
    now = timezone.now()
    key = (window_key or "24h").strip().lower()
    mapping = {
        "1h": timezone.timedelta(hours=1),
        "6h": timezone.timedelta(hours=6),
        "24h": timezone.timedelta(hours=24),
        "48h": timezone.timedelta(hours=48),
        "72h": timezone.timedelta(hours=72),
        "7d": timezone.timedelta(days=7),
        "30d": timezone.timedelta(days=30),
    }
    return now - mapping.get(key, mapping["24h"])


def _feedback_target(event_type: str) -> tuple[str, str, float, float] | None:
    mapping = {
        "fire": ("environment", "fire_conf", 0.05, 0.99),
        "smoke": ("environment", "smoke_conf", 0.05, 0.99),
        "plate": ("traffic", "plate_conf", 0.01, 0.99),
        "speed": ("traffic", "traffic_conf", 0.01, 0.99),
        "parking": ("traffic", "traffic_conf", 0.01, 0.99),
        "flow": ("traffic", "traffic_conf", 0.01, 0.99),
        "face": ("personnel", "personnel_conf", 0.01, 0.99),
        "entry": ("personnel", "personnel_conf", 0.01, 0.99),
        "exit": ("personnel", "personnel_conf", 0.01, 0.99),
        "fall": ("personnel", "personnel_conf", 0.01, 0.99),
        "crowd": ("personnel", "personnel_conf", 0.01, 0.99),
        "intrusion": ("personnel", "personnel_conf", 0.01, 0.99),
    }
    return mapping.get(event_type)


def _build_feedback_items(
    *,
    scope: str,
    start_dt: timezone.datetime,
    end_dt: timezone.datetime,
    device_id: str = "",
    min_count: int = 8,
) -> tuple[list[dict], dict]:
    qs = Event.objects.filter(occurred_at__gte=start_dt, occurred_at__lte=end_dt)
    if scope in EVENT_SCOPE_TYPES:
        qs = qs.filter(event_type__in=EVENT_SCOPE_TYPES[scope])
    if device_id:
        qs = qs.filter(device__device_id=device_id)

    rows = list(
        qs.values("event_type")
        .annotate(
            total=Count("id"),
            handled=Count("id", filter=Q(acknowledged=True)),
            false_alarm=Count("id", filter=Q(is_false_alarm=True)),
        )
        .order_by("-total", "event_type")
    )
    if not rows:
        return [], {"total_events": 0, "handled_events": 0, "false_alarm_events": 0}

    event_types = [row["event_type"] for row in rows]
    conf_rows = (
        qs.filter(event_type__in=event_types)
        .exclude(confidence__isnull=True)
        .values("event_type", "confidence")
    )
    conf_bucket = {}
    for row in conf_rows:
        et = row.get("event_type")
        try:
            conf = float(row.get("confidence"))
        except (TypeError, ValueError):
            continue
        conf_bucket.setdefault(et, []).append(conf)

    env_cfg = _get_env_config()
    traffic_cfg, _, traffic_resolved = _get_worker_resolved("traffic")
    personnel_cfg, _, personnel_resolved = _get_worker_resolved("personnel")
    environment_cfg, _, environment_resolved = _get_worker_resolved("environment")
    _ = (traffic_cfg, personnel_cfg, environment_cfg)

    items = []
    total_events = 0
    total_handled = 0
    total_false = 0
    for row in rows:
        event_type = row["event_type"]
        total = int(row["total"] or 0)
        handled = int(row["handled"] or 0)
        false_alarm = int(row["false_alarm"] or 0)
        false_rate = (false_alarm * 100.0 / handled) if handled else 0.0
        conf_list = conf_bucket.get(event_type, [])
        avg_conf = float(mean(conf_list)) if conf_list else 0.0

        target = _feedback_target(event_type)
        recommendation = None
        if target and handled >= min_count:
            rec_scope, key, min_v, max_v = target
            if rec_scope == "environment":
                current_value = (
                    float(getattr(env_cfg, key))
                    if hasattr(env_cfg, key)
                    else float(environment_resolved.get(key, min_v))
                )
            elif rec_scope == "traffic":
                current_value = float(traffic_resolved.get(key, min_v))
            else:
                current_value = float(personnel_resolved.get(key, min_v))

            delta = 0.0
            reason = ""
            if false_rate >= 40.0:
                delta = 0.05
                reason = "false_alarm_rate_high"
            elif false_rate <= 10.0 and total >= max(min_count * 2, 16) and avg_conf >= 0.75:
                delta = -0.03
                reason = "false_alarm_rate_low_and_confident"

            if abs(delta) > 0:
                suggested = max(min_v, min(max_v, current_value + delta))
                if abs(suggested - current_value) >= 0.0001:
                    recommendation = {
                        "scope": rec_scope,
                        "key": key,
                        "current_value": round(current_value, 4),
                        "suggested_value": round(suggested, 4),
                        "delta": round(suggested - current_value, 4),
                        "reason": reason,
                    }

        items.append(
            {
                "event_type": event_type,
                "total": total,
                "handled": handled,
                "false_alarm": false_alarm,
                "false_alarm_rate_pct": round(false_rate, 2),
                "avg_confidence": round(avg_conf, 4),
                "recommendation": recommendation,
            }
        )
        total_events += total
        total_handled += handled
        total_false += false_alarm

    summary = {
        "total_events": total_events,
        "handled_events": total_handled,
        "false_alarm_events": total_false,
        "false_alarm_rate_pct": round(total_false * 100.0 / total_handled, 2)
        if total_handled
        else 0.0,
    }
    return items, summary


def _throttle(key: str, interval: int) -> bool:

    if interval <= 0:

        return True

    return cache.add(key, time.time(), interval)


def _is_admin(user) -> bool:
    return bool(user and user.is_authenticated and (user.is_staff or user.is_superuser))


def _require_authenticated(request):
    if request.user.is_authenticated:
        return None
    return JsonResponse({"error": "auth_required"}, status=401)


def _require_admin(request):
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error
    if _is_admin(request.user):
        return None
    return JsonResponse({"error": "forbidden"}, status=403)


def _split_tokens(raw_value) -> list[str]:
    raw = str(raw_value or "").strip()
    if not raw:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


def _ingest_tokens_for_channel(channel: str) -> list[str]:
    mapping = {
        "drone": ["DRONE_INGEST_TOKENS"],
        "edge": ["EDGE_INGEST_TOKENS"],
        "event": ["EVENT_INGEST_TOKENS"],
        "temperature": ["TEMP_INGEST_TOKENS"],
    }
    setting_names = mapping.get(str(channel or "").strip().lower(), []) + ["INGEST_API_TOKENS"]
    items = []
    seen = set()
    for name in setting_names:
        for token in _split_tokens(getattr(settings, name, "")):
            if token in seen:
                continue
            seen.add(token)
            items.append(token)
    return items


def _request_token_value(request) -> str:
    header_candidates = [
        request.headers.get("X-Drone-Token"),
        request.headers.get("X-Api-Token"),
        request.headers.get("Authorization"),
        request.META.get("HTTP_X_DRONE_TOKEN"),
        request.META.get("HTTP_X_API_TOKEN"),
        request.META.get("HTTP_AUTHORIZATION"),
    ]
    for raw in header_candidates:
        text = str(raw or "").strip()
        if not text:
            continue
        if text.lower().startswith("bearer "):
            return text[7:].strip()
        return text
    query_token = str(request.GET.get("token") or request.POST.get("token") or "").strip()
    return query_token


def _request_signature_params(request) -> tuple[str, str, str]:
    timestamp = str(
        request.headers.get("X-Api-Timestamp")
        or request.headers.get("X-Timestamp")
        or request.META.get("HTTP_X_API_TIMESTAMP")
        or request.META.get("HTTP_X_TIMESTAMP")
        or request.GET.get("timestamp")
        or request.POST.get("timestamp")
        or ""
    ).strip()
    nonce = str(
        request.headers.get("X-Api-Nonce")
        or request.headers.get("X-Nonce")
        or request.META.get("HTTP_X_API_NONCE")
        or request.META.get("HTTP_X_NONCE")
        or request.GET.get("nonce")
        or request.POST.get("nonce")
        or ""
    ).strip()
    signature = str(
        request.headers.get("X-Api-Signature")
        or request.headers.get("X-Signature")
        or request.META.get("HTTP_X_API_SIGNATURE")
        or request.META.get("HTTP_X_SIGNATURE")
        or request.GET.get("signature")
        or request.POST.get("signature")
        or ""
    ).strip()
    if signature.lower().startswith("sha256="):
        signature = signature.split("=", 1)[1].strip()
    return timestamp, nonce, signature


def _canonical_query_for_signature(request) -> str:
    query = str(request.META.get("QUERY_STRING") or "")
    if not query:
        return ""
    excluded = {
        "signature",
        "x_api_signature",
        "x-signature",
        "timestamp",
        "x_api_timestamp",
        "x-timestamp",
        "nonce",
        "x_api_nonce",
        "x-nonce",
        "token",
        "x_api_token",
        "x-drone-token",
    }
    pairs = parse_qsl(query, keep_blank_values=True)
    filtered = []
    for key, val in pairs:
        if str(key or "").strip().lower() in excluded:
            continue
        filtered.append((key, val))
    filtered.sort(key=lambda item: (str(item[0]), str(item[1])))
    return urlencode(filtered, doseq=True)


def _build_ingest_signature(
    *,
    secret: str,
    channel: str,
    token: str,
    timestamp: str,
    nonce: str,
    method: str,
    path: str,
    query: str,
    body_bytes: bytes,
) -> str:
    body_hash = hashlib.sha256(body_bytes or b"").hexdigest()
    signing_text = "\n".join(
        [
            str(channel or "").strip().lower(),
            str(token or "").strip(),
            str(timestamp or "").strip(),
            str(nonce or "").strip(),
            str(method or "").strip().upper(),
            str(path or "").strip(),
            str(query or "").strip(),
            body_hash,
        ]
    )
    return hmac.new(
        str(secret or "").encode("utf-8"),
        signing_text.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _canonical_query_for_export(request) -> str:
    return _canonicalize_query_text(str(request.META.get("QUERY_STRING") or ""))


def _canonicalize_query_text(query: str) -> str:
    raw = str(query or "").strip()
    if not raw:
        return ""
    excluded = {
        "evidence_signature",
        "x_evidence_signature",
    }
    pairs = parse_qsl(raw, keep_blank_values=True)
    filtered = []
    for key, val in pairs:
        if str(key or "").strip().lower() in excluded:
            continue
        filtered.append((key, val))
    filtered.sort(key=lambda item: (str(item[0]), str(item[1])))
    return urlencode(filtered, doseq=True)


def _export_signing_secret() -> str:
    explicit = str(getattr(settings, "EVIDENCE_EXPORT_SIGNING_SECRET", "") or "").strip()
    if explicit:
        return explicit
    return str(getattr(settings, "INGEST_SIGNING_SECRET", "") or "").strip()


def _build_export_signature(
    *,
    secret: str,
    file_sha256: str,
    chain_sha256: str,
    signed_at: str,
    row_count: int,
    query: str,
) -> str:
    signing_text = "\n".join(
        [
            str(file_sha256 or "").strip().lower(),
            str(chain_sha256 or "").strip().lower(),
            str(signed_at or "").strip(),
            str(max(0, int(row_count or 0))),
            str(query or "").strip(),
        ]
    )
    return hmac.new(
        str(secret or "").encode("utf-8"),
        signing_text.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _sha256_file(abs_path: str | None) -> str:
    path = str(abs_path or "").strip()
    if not path:
        return ""
    try:
        if not os.path.exists(path) or not os.path.isfile(path):
            return ""
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                if not block:
                    break
                digest.update(block)
        return digest.hexdigest()
    except Exception:
        return ""


def _stable_json_dumps(payload) -> str:
    try:
        return json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
    except Exception:
        try:
            return json.dumps({}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        except Exception:
            return "{}"


def _event_snapshot_abs_path(event: Event) -> str | None:
    if not event:
        return None
    if event.snapshot_file:
        try:
            return event.snapshot_file.path
        except Exception:
            pass
    if event.snapshot_url:
        return media_path_from_url(event.snapshot_url)
    return None


_EVENT_SNAPSHOT_ENV_TYPES = {
    str(item or "").strip().lower() for item in EVENT_SCOPE_TYPES.get("environment", [])
}
_EVENT_SNAPSHOT_PERSONNEL_TYPES = {
    str(item or "").strip().lower() for item in EVENT_SCOPE_TYPES.get("personnel", [])
}
_EVENT_SNAPSHOT_TRAFFIC_TYPES = {
    str(item or "").strip().lower() for item in EVENT_SCOPE_TYPES.get("traffic", [])
}


def _event_snapshot_scope(event_type: str) -> str:
    token = str(event_type or "").strip().lower()
    if token in _EVENT_SNAPSHOT_ENV_TYPES:
        return "environment"
    if token in _EVENT_SNAPSHOT_PERSONNEL_TYPES:
        return "personnel"
    if token in _EVENT_SNAPSHOT_TRAFFIC_TYPES:
        return "traffic"
    return ""


def _event_snapshot_kind_from_text(raw: str) -> str:
    text = str(raw or "").strip().lower()
    if not text:
        return ""
    compact = re.sub(r"[\s_\-]+", "", text)
    if any(token in compact for token in ("fire", "flame", "blaze", "火", "火焰", "火情")):
        return "fire"
    if any(token in compact for token in ("smoke", "fume", "smog", "烟", "烟雾")):
        return "smoke"
    if any(token in compact for token in ("person", "human", "pedestrian", "face", "人", "人员")):
        return "person"
    if any(
        token in compact
        for token in (
            "vehicle",
            "car",
            "bus",
            "truck",
            "motor",
            "bicycle",
            "bike",
            "plate",
            "车",
            "车辆",
            "车牌",
        )
    ):
        return "vehicle"
    return ""


def _event_snapshot_allowed_kinds(event_type: str) -> set[str]:
    token = str(event_type or "").strip().lower()
    scope = _event_snapshot_scope(token)
    if scope == "environment":
        if token == "fire":
            return {"fire"}
        if token == "smoke":
            return {"smoke"}
        return {"fire", "smoke"}
    if scope == "personnel":
        return {"person"}
    if scope == "traffic":
        return {"vehicle"}
    return set()


def _event_snapshot_normalize_xyxy(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    *,
    width: int,
    height: int,
) -> list[int] | None:
    if width <= 1 or height <= 1:
        return None
    coords = [float(x1), float(y1), float(x2), float(y2)]
    max_abs = max(abs(val) for val in coords)
    min_val = min(coords)
    if min_val >= -0.01 and max_abs <= 1.5:
        coords = [
            coords[0] * float(width),
            coords[1] * float(height),
            coords[2] * float(width),
            coords[3] * float(height),
        ]
    left = min(coords[0], coords[2])
    right = max(coords[0], coords[2])
    top = min(coords[1], coords[3])
    bottom = max(coords[1], coords[3])
    x1i = max(0, min(width - 1, int(round(left))))
    y1i = max(0, min(height - 1, int(round(top))))
    x2i = max(0, min(width - 1, int(round(right))))
    y2i = max(0, min(height - 1, int(round(bottom))))
    if x2i <= x1i or y2i <= y1i:
        return None
    return [x1i, y1i, x2i, y2i]


def _event_snapshot_extract_bbox(raw_bbox, *, width: int, height: int) -> list[int] | None:
    if isinstance(raw_bbox, (list, tuple)):
        if len(raw_bbox) >= 4 and not isinstance(raw_bbox[0], (list, tuple, dict)):
            vals = [_to_float_or_none(raw_bbox[i]) for i in range(4)]
            if None not in vals:
                return _event_snapshot_normalize_xyxy(
                    float(vals[0]),
                    float(vals[1]),
                    float(vals[2]),
                    float(vals[3]),
                    width=width,
                    height=height,
                )
        return None

    if not isinstance(raw_bbox, dict):
        return None

    nested = (
        raw_bbox.get("bbox"),
        raw_bbox.get("box"),
        raw_bbox.get("xyxy"),
        raw_bbox.get("rect"),
        raw_bbox.get("region"),
    )
    for item in nested:
        box = _event_snapshot_extract_bbox(item, width=width, height=height)
        if box is not None:
            return box

    x1 = _to_float_or_none(raw_bbox.get("x1"))
    y1 = _to_float_or_none(raw_bbox.get("y1"))
    x2 = _to_float_or_none(raw_bbox.get("x2"))
    y2 = _to_float_or_none(raw_bbox.get("y2"))
    if None not in {x1, y1, x2, y2}:
        return _event_snapshot_normalize_xyxy(
            float(x1),
            float(y1),
            float(x2),
            float(y2),
            width=width,
            height=height,
        )

    left = _to_float_or_none(raw_bbox.get("left"))
    top = _to_float_or_none(raw_bbox.get("top"))
    right = _to_float_or_none(raw_bbox.get("right"))
    bottom = _to_float_or_none(raw_bbox.get("bottom"))
    if None not in {left, top, right, bottom}:
        return _event_snapshot_normalize_xyxy(
            float(left),
            float(top),
            float(right),
            float(bottom),
            width=width,
            height=height,
        )

    x = _to_float_or_none(raw_bbox.get("x"))
    y = _to_float_or_none(raw_bbox.get("y"))
    w = _to_float_or_none(raw_bbox.get("w"))
    h = _to_float_or_none(raw_bbox.get("h"))
    if None not in {x, y, w, h}:
        return _event_snapshot_normalize_xyxy(
            float(x),
            float(y),
            float(x + w),
            float(y + h),
            width=width,
            height=height,
        )

    return None


def _event_snapshot_extract_boxes_from_extra(
    event: Event,
    frame_shape,
) -> list[dict]:
    if not isinstance(event.extra, dict):
        return []
    try:
        height, width = frame_shape[:2]
    except Exception:
        return []

    allowed = _event_snapshot_allowed_kinds(event.event_type)
    out: list[dict] = []

    def _append_box(candidate, *, label: str = "", kind: str = "", conf=None):
        bbox = _event_snapshot_extract_bbox(candidate, width=width, height=height)
        if bbox is None:
            return
        resolved_kind = str(kind or "").strip().lower()
        if not resolved_kind:
            resolved_kind = _event_snapshot_kind_from_text(label)
        if allowed and resolved_kind and resolved_kind not in allowed:
            return
        conf_val = _to_float_or_none(conf)
        out.append(
            {
                "bbox": bbox,
                "kind": resolved_kind,
                "label": str(label or "").strip(),
                "confidence": float(conf_val) if conf_val is not None else None,
            }
        )

    extra = event.extra
    for key in ("bbox", "box", "xyxy", "rect", "region"):
        if key in extra:
            _append_box(extra.get(key), label=str(event.object_label or event.event_type or ""))

    for list_key in ("detections", "objects", "boxes", "bboxes"):
        items = extra.get(list_key)
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, dict):
                _append_box(
                    item,
                    label=str(item.get("label") or item.get("raw_label") or item.get("event_type") or ""),
                    kind=str(item.get("kind") or item.get("event_type") or item.get("type") or ""),
                    conf=item.get("confidence", item.get("conf")),
                )
            elif isinstance(item, (list, tuple)):
                _append_box(item, label=str(event.object_label or event.event_type or ""))

    dedup: set[tuple[int, int, int, int, str]] = set()
    uniq: list[dict] = []
    for item in out:
        bbox = item.get("bbox") or [0, 0, 0, 0]
        key = (
            int(bbox[0]),
            int(bbox[1]),
            int(bbox[2]),
            int(bbox[3]),
            str(item.get("kind") or ""),
        )
        if key in dedup:
            continue
        dedup.add(key)
        uniq.append(item)
    return uniq


def _event_snapshot_detect_boxes(event: Event, frame) -> list[dict]:
    allowed = _event_snapshot_allowed_kinds(event.event_type)
    if not allowed:
        return []
    _, payload = _alerts_realtime_detect_frame(frame, device_id=str(event.device.device_id or ""), draw=False)
    detections = payload.get("detections") if isinstance(payload, dict) else None
    if not isinstance(detections, list):
        return []

    selected: list[dict] = []
    event_type = str(event.event_type or "").strip().lower()
    preferred_kind = ""
    if event_type == "fire":
        preferred_kind = "fire"
    elif event_type == "smoke":
        preferred_kind = "smoke"
    elif event_type in _EVENT_SNAPSHOT_PERSONNEL_TYPES:
        preferred_kind = "person"
    elif event_type in _EVENT_SNAPSHOT_TRAFFIC_TYPES:
        preferred_kind = "vehicle"

    candidates: list[dict] = []
    fallback: list[dict] = []
    for det in detections:
        if not isinstance(det, dict):
            continue
        kind = str(det.get("kind") or "").strip().lower()
        if kind not in allowed:
            continue
        fallback.append(det)
        if preferred_kind and kind == preferred_kind:
            candidates.append(det)

    if candidates:
        source = candidates
    elif fallback:
        source = fallback
    else:
        source = []

    for det in source:
        bbox = det.get("bbox")
        if not (isinstance(bbox, list) and len(bbox) == 4):
            continue
        conf = _to_float_or_none(det.get("confidence", det.get("conf")))
        selected.append(
            {
                "bbox": [int(bbox[0]), int(bbox[1]), int(bbox[2]), int(bbox[3])],
                "kind": str(det.get("kind") or "").strip().lower(),
                "label": str(det.get("label") or det.get("raw_label") or ""),
                "confidence": float(conf) if conf is not None else None,
            }
        )
    selected.sort(
        key=lambda row: float(row.get("confidence") if row.get("confidence") is not None else 0.0),
        reverse=True,
    )
    return selected[:8]


def _event_snapshot_read_frame(abs_path: str):
    if cv2 is None or np is None:
        return None
    try:
        with open(abs_path, "rb") as handle:
            raw = handle.read()
    except OSError:
        return None
    if not raw:
        return None
    try:
        buf = np.frombuffer(raw, dtype=np.uint8)
        return cv2.imdecode(buf, cv2.IMREAD_COLOR)
    except Exception:
        return None


def _event_snapshot_draw_boxes(frame, boxes: list[dict]):
    if cv2 is None or frame is None:
        return frame
    view = frame.copy()
    for item in boxes:
        bbox = item.get("bbox")
        if not (isinstance(bbox, list) and len(bbox) == 4):
            continue
        try:
            x1, y1, x2, y2 = [int(v) for v in bbox]
        except Exception:
            continue
        kind = str(item.get("kind") or "").strip().lower()
        color = _ALERTS_REALTIME_DRAW_COLOR.get(kind, (72, 220, 72))
        cv2.rectangle(view, (x1, y1), (x2, y2), color, 2, cv2.LINE_AA)
        label_text = str(item.get("label") or "")
        if not label_text:
            label_text = _ALERTS_REALTIME_LABEL_CN.get(kind, kind or "obj")
        conf = _to_float_or_none(item.get("confidence"))
        if conf is not None:
            label_text = f"{label_text} {conf:.2f}"
        y_text = y1 - 8 if y1 > 18 else y1 + 16
        cv2.putText(
            view,
            label_text,
            (max(4, x1), y_text),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.5,
            color,
            2,
            cv2.LINE_AA,
        )
    return view


def _recording_abs_path_from_value(file_path: str, *, device_id: str = "") -> str | None:
    raw = str(file_path or "").strip()
    if not raw:
        return None
    if raw.startswith("http") or raw.startswith("/"):
        return media_path_from_url(raw)
    if os.path.isabs(raw):
        return raw
    from_media_root = os.path.join(settings.MEDIA_ROOT, raw.replace("/", os.sep))
    if os.path.exists(from_media_root):
        return from_media_root
    if device_id:
        by_device = os.path.join(
            settings.MEDIA_ROOT,
            "recordings",
            str(device_id).strip(),
            raw.replace("/", os.sep),
        )
        if os.path.exists(by_device):
            return by_device
    return from_media_root


def _normalize_event_extra_for_evidence(extra) -> dict:
    if not isinstance(extra, dict):
        return {}
    payload = dict(extra)
    payload.pop("evidence_chain", None)
    payload.pop("platform_runtime", None)
    return payload


def _build_event_evidence_chain(
    event: Event,
    *,
    include_recordings: bool = False,
    recording_paths: list[str] | None = None,
    max_recordings: int = 8,
) -> dict:
    extra_payload = _normalize_event_extra_for_evidence(event.extra)
    confidence = None
    object_conf = None
    behavior_conf = None
    try:
        if event.confidence is not None:
            confidence = float(event.confidence)
    except Exception:
        confidence = None
    try:
        if event.object_confidence is not None:
            object_conf = float(event.object_confidence)
    except Exception:
        object_conf = None
    try:
        if event.behavior_confidence is not None:
            behavior_conf = float(event.behavior_confidence)
    except Exception:
        behavior_conf = None

    snapshot_url = str(event.snapshot_url or "").strip()
    if not snapshot_url and event.snapshot_file:
        try:
            snapshot_url = str(event.snapshot_file.url or "").strip()
        except Exception:
            snapshot_url = ""

    event_payload = {
        "event_id": int(event.id or 0),
        "device_id": str(event.device.device_id if event.device else "").strip(),
        "event_type": str(event.event_type or "").strip(),
        "level": int(event.level or 1),
        "occurred_at": event.occurred_at.isoformat() if event.occurred_at else "",
        "object_label": str(event.object_label or "").strip(),
        "behavior_label": str(event.behavior_label or "").strip(),
        "confidence": confidence,
        "object_confidence": object_conf,
        "behavior_confidence": behavior_conf,
        "snapshot_url": snapshot_url,
        "extra": extra_payload,
    }
    event_sha256 = hashlib.sha256(_stable_json_dumps(event_payload).encode("utf-8")).hexdigest()
    snapshot_sha256 = _sha256_file(_event_snapshot_abs_path(event))

    recording_inputs = []
    if isinstance(recording_paths, (list, tuple, set)):
        for item in recording_paths:
            text = str(item or "").strip()
            if text:
                recording_inputs.append(text)
    if include_recordings:
        try:
            for rec in event.recordings.all().order_by("id")[: max(1, int(max_recordings))]:
                text = str(getattr(rec, "file_path", "") or "").strip()
                if text:
                    recording_inputs.append(text)
        except Exception:
            pass

    recording_hashes = []
    seen_paths = set()
    device_id = str(event.device.device_id if event.device else "").strip()
    for raw_path in recording_inputs:
        if raw_path in seen_paths:
            continue
        seen_paths.add(raw_path)
        abs_path = _recording_abs_path_from_value(raw_path, device_id=device_id)
        digest = _sha256_file(abs_path)
        recording_hashes.append(
            {
                "file_path": raw_path,
                "sha256": digest,
            }
        )
        if len(recording_hashes) >= max(1, int(max_recordings)):
            break

    chain_inputs = [event_sha256]
    if snapshot_sha256:
        chain_inputs.append(snapshot_sha256)
    for row in recording_hashes:
        digest = str(row.get("sha256") or "").strip()
        if digest:
            chain_inputs.append(digest)
    chain_sha256 = hashlib.sha256("\n".join(chain_inputs).encode("utf-8")).hexdigest()

    return {
        "version": "v1",
        "algorithm": "sha256",
        "event_sha256": event_sha256,
        "snapshot_sha256": snapshot_sha256,
        "recording_sha256": recording_hashes,
        "chain_sha256": chain_sha256,
    }


def _upsert_event_evidence_chain(
    event: Event,
    *,
    include_recordings: bool = False,
    recording_paths: list[str] | None = None,
) -> dict:
    evidence_chain = _build_event_evidence_chain(
        event,
        include_recordings=include_recordings,
        recording_paths=recording_paths,
    )
    current_extra = event.extra if isinstance(event.extra, dict) else {}
    existing = current_extra.get("evidence_chain")
    if isinstance(existing, dict) and existing == evidence_chain:
        return evidence_chain
    merged_extra = dict(current_extra)
    merged_extra["evidence_chain"] = evidence_chain
    event.extra = merged_extra
    event.save(update_fields=["extra"])
    return evidence_chain


def _ingest_rate_limit_seconds(channel: str) -> int:
    key = str(channel or "").strip().upper()
    per_channel = _to_int(getattr(settings, f"INGEST_RATE_LIMIT_{key}_SECONDS", 0), 0)
    if per_channel > 0:
        return per_channel
    return _to_int(getattr(settings, "INGEST_RATE_LIMIT_SECONDS", 0), 0)


def _resolve_ingest_auth(
    request,
    channel: str,
    *,
    allow_session: bool = False,
    force_auth: bool = False,
):
    auth_mode = "none"
    token = _request_token_value(request)
    channel_name = str(channel or "").strip().lower() or "generic"
    allow_session_auth = allow_session and _to_bool(
        getattr(settings, "INGEST_ALLOW_SESSION_AUTH", True), True
    )

    if allow_session_auth and request.user.is_authenticated:
        auth_mode = "session"
    else:
        tokens = _ingest_tokens_for_channel(channel_name)
        require_auth = (
            bool(force_auth)
            or _to_bool(getattr(settings, "INGEST_REQUIRE_AUTH", False), False)
            or bool(tokens)
        )
        if tokens and token in tokens:
            auth_mode = "token"
        elif require_auth:
            detail = "missing_or_invalid_token"
            hint = "set X-Api-Token (or Authorization: Bearer <token>)"
            if channel_name == "drone":
                detail = "missing_or_invalid_drone_token"
                hint = "set X-Drone-Token (or Authorization: Bearer <token>)"
            return (
                JsonResponse(
                    {
                        "error": "auth_required",
                        "detail": detail,
                        "hint": hint,
                    },
                    status=401,
                ),
                {"auth_mode": "none", "channel": channel_name},
            )
        else:
            auth_mode = "anonymous"

    secret = str(getattr(settings, "INGEST_SIGNING_SECRET", "") or "").strip()
    require_signature = _to_bool(
        getattr(settings, "INGEST_REQUIRE_SIGNATURE", bool(secret)),
        bool(secret),
    )
    if require_signature and auth_mode != "session":
        if not secret:
            return (
                JsonResponse(
                    {
                        "error": "invalid_signature",
                        "detail": "missing_signing_secret",
                        "hint": "set INGEST_SIGNING_SECRET in environment",
                    },
                    status=500,
                ),
                {"auth_mode": auth_mode, "channel": channel_name},
            )

        timestamp, nonce, signature = _request_signature_params(request)
        if not timestamp or not nonce or not signature:
            return (
                JsonResponse(
                    {
                        "error": "invalid_signature",
                        "detail": "missing_signature_fields",
                        "hint": "set X-Api-Timestamp, X-Api-Nonce, X-Api-Signature",
                    },
                    status=401,
                ),
                {"auth_mode": auth_mode, "channel": channel_name},
            )

        try:
            ts = int(float(timestamp))
        except (TypeError, ValueError):
            return (
                JsonResponse(
                    {
                        "error": "invalid_signature",
                        "detail": "invalid_timestamp",
                    },
                    status=401,
                ),
                {"auth_mode": auth_mode, "channel": channel_name},
            )

        window_seconds = max(
            1,
            _to_int(getattr(settings, "INGEST_SIGNATURE_WINDOW_SECONDS", 300), 300),
        )
        skew = abs(int(time.time()) - ts)
        if skew > window_seconds:
            return (
                JsonResponse(
                    {
                        "error": "invalid_signature",
                        "detail": "timestamp_expired",
                        "skew_seconds": skew,
                        "window_seconds": window_seconds,
                    },
                    status=401,
                ),
                {"auth_mode": auth_mode, "channel": channel_name},
            )

        expected = _build_ingest_signature(
            secret=secret,
            channel=channel_name,
            token=token,
            timestamp=timestamp,
            nonce=nonce,
            method=request.method,
            path=request.path,
            query=_canonical_query_for_signature(request),
            body_bytes=request.body if request.method in {"POST", "PUT", "PATCH", "DELETE"} else b"",
        )
        if not hmac.compare_digest(str(signature).lower(), str(expected).lower()):
            return (
                JsonResponse(
                    {
                        "error": "invalid_signature",
                        "detail": "signature_mismatch",
                    },
                    status=401,
                ),
                {"auth_mode": auth_mode, "channel": channel_name},
            )

        nonce_ttl = max(
            window_seconds,
            _to_int(getattr(settings, "INGEST_NONCE_TTL_SECONDS", 600), 600),
        )
        nonce_key_source = f"{channel_name}|{token}|{nonce}"
        nonce_key = f"ingest:nonce:{hashlib.sha1(nonce_key_source.encode('utf-8')).hexdigest()}"
        if not cache.add(nonce_key, int(time.time()), nonce_ttl):
            return (
                JsonResponse(
                    {
                        "error": "replay_detected",
                        "detail": "nonce_already_used",
                    },
                    status=409,
                ),
                {"auth_mode": auth_mode, "channel": channel_name},
            )

    rate_limit_seconds = _ingest_rate_limit_seconds(channel_name)
    if rate_limit_seconds > 0:
        principal = token
        if not principal and auth_mode == "session":
            principal = f"user:{getattr(request.user, 'id', '')}"
        if not principal:
            principal = str(request.META.get("REMOTE_ADDR") or "anonymous")
        rate_key_source = f"{channel_name}|{principal}"
        rate_key = f"ingest:rate:{hashlib.sha1(rate_key_source.encode('utf-8')).hexdigest()}"
        if not _throttle(rate_key, int(rate_limit_seconds)):
            return (
                JsonResponse(
                    {
                        "error": "rate_limited",
                        "detail": "ingest_rate_limit_exceeded",
                        "retry_after_seconds": int(rate_limit_seconds),
                    },
                    status=429,
                ),
                {"auth_mode": auth_mode, "channel": channel_name},
            )

    return None, {"auth_mode": auth_mode, "channel": channel_name, "token_present": bool(token)}


def _resolve_drone_ingest_auth(request):
    auth_error, context = _resolve_ingest_auth(
        request,
        "drone",
        allow_session=True,
        force_auth=True,
    )
    return auth_error, str((context or {}).get("auth_mode") or "none")


def _mask_token_value(raw_value: str) -> str:
    token = str(raw_value or "").strip()
    if not token:
        return "--"
    if len(token) <= 8:
        return f"{token[:2]}***"
    return f"{token[:4]}...{token[-3:]}"


def _masked_token_samples(tokens: list[str], *, limit: int = 3) -> list[str]:
    items = []
    for token in (tokens or [])[: max(1, int(limit))]:
        items.append(_mask_token_value(token))
    return items


def _ingest_security_snapshot() -> dict:
    drone_tokens = _split_tokens(getattr(settings, "DRONE_INGEST_TOKENS", ""))
    edge_tokens = _split_tokens(getattr(settings, "EDGE_INGEST_TOKENS", ""))
    event_tokens = _split_tokens(getattr(settings, "EVENT_INGEST_TOKENS", ""))
    temperature_tokens = _split_tokens(getattr(settings, "TEMP_INGEST_TOKENS", ""))
    generic_tokens = _split_tokens(getattr(settings, "INGEST_API_TOKENS", ""))
    signing_secret = str(getattr(settings, "INGEST_SIGNING_SECRET", "") or "").strip()

    channels = {
        "drone": {"count": len(drone_tokens), "samples": _masked_token_samples(drone_tokens)},
        "edge": {"count": len(edge_tokens), "samples": _masked_token_samples(edge_tokens)},
        "event": {"count": len(event_tokens), "samples": _masked_token_samples(event_tokens)},
        "temperature": {
            "count": len(temperature_tokens),
            "samples": _masked_token_samples(temperature_tokens),
        },
        "generic": {"count": len(generic_tokens), "samples": _masked_token_samples(generic_tokens)},
    }
    total_tokens = sum(int((item or {}).get("count") or 0) for item in channels.values())

    return {
        "require_auth": _to_bool(getattr(settings, "INGEST_REQUIRE_AUTH", False), False),
        "allow_session_auth": _to_bool(getattr(settings, "INGEST_ALLOW_SESSION_AUTH", True), True),
        "require_signature": _to_bool(
            getattr(settings, "INGEST_REQUIRE_SIGNATURE", bool(signing_secret)),
            bool(signing_secret),
        ),
        "has_signing_secret": bool(signing_secret),
        "signing_secret_masked": _mask_key(signing_secret, head=3, tail=2) if signing_secret else "--",
        "signature_window_seconds": max(
            1,
            _to_int(getattr(settings, "INGEST_SIGNATURE_WINDOW_SECONDS", 300), 300),
        ),
        "nonce_ttl_seconds": max(
            1,
            _to_int(getattr(settings, "INGEST_NONCE_TTL_SECONDS", 600), 600),
        ),
        "rate_limit_seconds": max(
            0,
            _to_int(getattr(settings, "INGEST_RATE_LIMIT_SECONDS", 0), 0),
        ),
        "rate_limit_channels": {
            "drone": max(0, _to_int(getattr(settings, "INGEST_RATE_LIMIT_DRONE_SECONDS", 0), 0)),
            "edge": max(0, _to_int(getattr(settings, "INGEST_RATE_LIMIT_EDGE_SECONDS", 0), 0)),
            "event": max(0, _to_int(getattr(settings, "INGEST_RATE_LIMIT_EVENT_SECONDS", 0), 0)),
            "temperature": max(
                0,
                _to_int(getattr(settings, "INGEST_RATE_LIMIT_TEMPERATURE_SECONDS", 0), 0),
            ),
        },
        "token_channels": channels,
        "total_token_count": total_tokens,
    }


def _ingest_security_health(snapshot: dict) -> dict:
    checks = []

    def add(status: str, code: str, message: str, hint: str = ""):
        checks.append(
            {
                "status": status,
                "code": code,
                "message": message,
                "hint": hint,
            }
        )

    require_auth = bool(snapshot.get("require_auth"))
    allow_session = bool(snapshot.get("allow_session_auth"))
    require_signature = bool(snapshot.get("require_signature"))
    has_secret = bool(snapshot.get("has_signing_secret"))
    token_count = int(snapshot.get("total_token_count") or 0)
    signature_window = int(snapshot.get("signature_window_seconds") or 0)
    nonce_ttl = int(snapshot.get("nonce_ttl_seconds") or 0)
    global_rate_limit = int(snapshot.get("rate_limit_seconds") or 0)
    channel_rate = snapshot.get("rate_limit_channels") or {}
    has_channel_rate = any(int(channel_rate.get(name) or 0) > 0 for name in channel_rate)

    if require_auth:
        add("pass", "auth_required", "已启用 INGEST_REQUIRE_AUTH。")
    else:
        add("warn", "auth_optional", "未强制 INGEST_REQUIRE_AUTH，部分接口可能允许匿名上报。", "建议生产环境设置 INGEST_REQUIRE_AUTH=1。")

    if token_count > 0:
        add("pass", "token_present", f"已配置上报 token（共 {token_count} 个）。")
    elif require_auth:
        add("fail", "token_missing", "已强制鉴权但未配置 token。", "请至少配置 DRONE/EDGE/EVENT/TEMP/INGEST_API_TOKENS 之一。")
    else:
        add("warn", "token_missing_optional", "当前未配置 token。", "建议配置 token 以便后续切换为强制鉴权。")

    if require_signature:
        if has_secret:
            add("pass", "signature_enabled", "签名校验已启用且存在签名密钥。")
        else:
            add("fail", "signature_secret_missing", "签名校验已启用但缺少签名密钥。", "请设置 INGEST_SIGNING_SECRET。")
    else:
        add("warn", "signature_disabled", "签名校验未启用。", "建议生产环境设置 INGEST_REQUIRE_SIGNATURE=1。")

    if signature_window < 30:
        add("warn", "signature_window_small", f"签名时间窗偏小（{signature_window}s）。", "建议设置 60~300 秒。")
    else:
        add("pass", "signature_window_ok", f"签名时间窗为 {signature_window}s。")

    if nonce_ttl < signature_window:
        add("warn", "nonce_ttl_short", f"nonce TTL({nonce_ttl}s) 小于签名时间窗({signature_window}s)。", "建议 INGEST_NONCE_TTL_SECONDS >= INGEST_SIGNATURE_WINDOW_SECONDS。")
    else:
        add("pass", "nonce_ttl_ok", f"nonce TTL 为 {nonce_ttl}s。")

    if global_rate_limit > 0 or has_channel_rate:
        add("pass", "rate_limit_enabled", "已启用上报限流。")
    else:
        add("warn", "rate_limit_disabled", "未配置任何上报限流。", "建议设置 INGEST_RATE_LIMIT_SECONDS 或分通道限流。")

    if allow_session:
        add("warn", "session_bypass_on", "当前允许 Session 鉴权直通。", "建议边缘/设备上报接口关闭 INGEST_ALLOW_SESSION_AUTH。")
    else:
        add("pass", "session_bypass_off", "Session 鉴权旁路已关闭。")

    fail_count = sum(1 for item in checks if item.get("status") == "fail")
    warn_count = sum(1 for item in checks if item.get("status") == "warn")
    overall = "pass"
    if fail_count > 0:
        overall = "fail"
    elif warn_count > 0:
        overall = "warn"

    return {
        "overall": overall,
        "fail_count": fail_count,
        "warn_count": warn_count,
        "pass_count": sum(1 for item in checks if item.get("status") == "pass"),
        "checks": checks,
        "generated_at": timezone.now().isoformat(),
    }


def _request_client_ip(request) -> str:
    forwarded = str(request.META.get("HTTP_X_FORWARDED_FOR") or "").strip()
    if forwarded:
        return forwarded.split(",")[0].strip()
    real_ip = str(request.META.get("HTTP_X_REAL_IP") or "").strip()
    if real_ip:
        return real_ip
    return str(request.META.get("REMOTE_ADDR") or "").strip()


def _normalize_audit_source(value: str, *, default: str = "manual_console") -> str:
    source = re.sub(r"[^a-z0-9_-]+", "_", str(value or "").strip().lower())
    source = source.strip("_")
    if not source:
        source = default
    return source[:32]


def _serialize_ingest_security_log(log: IngestSecurityCheckLog, *, include_checks: bool = False) -> dict:
    payload = {
        "id": int(log.id),
        "overall": str(log.overall or "").lower(),
        "source": str(log.source or ""),
        "pass_count": int(log.pass_count or 0),
        "warn_count": int(log.warn_count or 0),
        "fail_count": int(log.fail_count or 0),
        "created_at": log.created_at.isoformat() if log.created_at else None,
        "triggered_by": (
            str(getattr(log.triggered_by, "username", "") or "")
            if getattr(log, "triggered_by_id", None)
            else ""
        ),
        "client_ip": str(log.client_ip or ""),
    }
    if include_checks:
        checks = log.checks if isinstance(log.checks, list) else []
        sanitized = []
        for item in checks:
            if not isinstance(item, dict):
                continue
            sanitized.append(
                {
                    "status": str(item.get("status") or "").lower(),
                    "code": str(item.get("code") or ""),
                    "message": str(item.get("message") or ""),
                    "hint": str(item.get("hint") or ""),
                }
            )
        payload["checks"] = sanitized
    return payload


def _create_ingest_security_log(*, request, snapshot: dict, health: dict, source: str):
    return IngestSecurityCheckLog.objects.create(
        triggered_by=request.user if request.user.is_authenticated else None,
        source=_normalize_audit_source(source, default="manual_console"),
        overall=str(health.get("overall") or "warn").lower(),
        pass_count=int(health.get("pass_count") or 0),
        warn_count=int(health.get("warn_count") or 0),
        fail_count=int(health.get("fail_count") or 0),
        snapshot=snapshot if isinstance(snapshot, dict) else {},
        checks=(health.get("checks") or []) if isinstance(health.get("checks"), list) else [],
        client_ip=_request_client_ip(request),
    )


def _user_can_manage_device(user, device) -> bool:
    if _is_admin(user):
        return True
    return bool(
        user.is_authenticated and device and device.created_by_id and device.created_by_id == user.id
    )


def _user_can_manage_event(user, event) -> bool:
    if _is_admin(user):
        return True
    device = getattr(event, "device", None)
    return _user_can_manage_device(user, device)


def _clamp_int(value, default: int, minimum: int, maximum: int) -> int:
    try:
        raw = int(value)
    except (TypeError, ValueError):
        raw = int(default)
    return max(minimum, min(maximum, raw))


def _amap_rest_key() -> str:
    web_key = str(getattr(settings, "AMAP_WEB_KEY", "") or "").strip()
    if web_key and web_key != "YOUR_AMAP_WEB_KEY":
        return web_key
    js_key = str(getattr(settings, "AMAP_KEY", "") or "").strip()
    if js_key and js_key != "YOUR_AMAP_KEY":
        return js_key
    return ""


def _mask_key(raw: str, *, head: int = 4, tail: int = 4) -> str:
    value = str(raw or "").strip()
    if not value or value.startswith("YOUR_"):
        return "--"
    if len(value) <= head + tail:
        return value
    return f"{value[:head]}...{value[-tail:]}"


def _extract_amap_error_code(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if ":" in text:
        text = text.split(":")[-1].strip()
    return text


def _amap_request_json(path: str, params: dict, timeout: float = 2.4):
    query = urlencode({k: v for k, v in (params or {}).items() if v is not None and v != ""})
    url = f"https://restapi.amap.com{path}"
    if query:
        url = f"{url}?{query}"
    req = Request(url, headers={"User-Agent": "camera2-gis-search/1.0"})
    with urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="ignore")
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {}


_AMAP_JS_PLUGIN_RE = re.compile(r"^AMap\.[A-Za-z0-9_]+$")
_AMAP_JS_CALLBACK_RE = re.compile(r"^[A-Za-z_$][0-9A-Za-z_$.]{0,127}$")


def _read_env_file_value(name: str) -> str:
    key = str(name or "").strip()
    if not key:
        return ""
    env_path = Path(getattr(settings, "BASE_DIR", ".")) / ".env"
    if not env_path.exists():
        return ""
    try:
        for line in env_path.read_text(encoding="utf-8").splitlines():
            text = str(line or "").strip()
            if not text or text.startswith("#") or "=" not in text:
                continue
            raw_key, raw_value = text.split("=", 1)
            if raw_key.strip().lstrip("\ufeff") != key:
                continue
            return raw_value.strip().strip("'").strip('"')
    except OSError:
        return ""
    return ""


def _amap_js_candidate_keys(request) -> list[str]:
    candidates: list[str] = []
    seen = set()

    def add(raw: str):
        value = str(raw or "").strip()
        if not value or value == "YOUR_AMAP_KEY":
            return
        if value in seen:
            return
        seen.add(value)
        candidates.append(value)

    # Prefer .env key first to avoid stale process-level env contamination.
    add(_read_env_file_value("AMAP_KEY"))
    add(str(getattr(settings, "AMAP_KEY", "") or "").strip())
    # Keep request key as a final fallback for compatibility/debug.
    add(str(request.GET.get("key") or "").strip())
    return candidates


def _amap_js_sdk_url(amap_js_key: str, version: str, plugin_raw: str = "", callback: str = "") -> str:
    params: dict[str, str] = {
        "v": str(version or "").strip() or "2.0",
        "key": amap_js_key,
    }

    plugin_tokens = []
    for token in str(plugin_raw or "").split(","):
        item = str(token or "").strip()
        if not item:
            continue
        if not _AMAP_JS_PLUGIN_RE.match(item):
            continue
        plugin_tokens.append(item)
        if len(plugin_tokens) >= 32:
            break
    if plugin_tokens:
        params["plugin"] = ",".join(plugin_tokens)

    cb = str(callback or "").strip()
    if cb and _AMAP_JS_CALLBACK_RE.match(cb):
        params["callback"] = cb

    query = urlencode(params)
    return f"https://webapi.amap.com/maps?{query}"


def amap_js_sdk_proxy(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    key_candidates = _amap_js_candidate_keys(request)
    if not key_candidates:
        return HttpResponse(
            b"console.error('[AMap Proxy] missing AMAP_KEY');",
            content_type="application/javascript; charset=utf-8",
            status=503,
        )

    requested_version = str(request.GET.get("v") or "").strip()
    version = requested_version if requested_version in {"2.0", "1.4.15"} else "2.0"
    plugin_raw = str(request.GET.get("plugin") or "").strip()
    callback = str(request.GET.get("callback") or "").strip()

    referer = f"{request.scheme}://{request.get_host()}/"
    last_error: str = ""
    for amap_js_key in key_candidates:
        upstream_url = _amap_js_sdk_url(
            amap_js_key=amap_js_key,
            version=version,
            plugin_raw=plugin_raw,
            callback=callback,
        )
        req = Request(
            upstream_url,
            headers={
                "User-Agent": "camera2-amap-sdk-proxy/1.0",
                "Connection": "close",
                "Referer": referer,
            },
        )
        try:
            with urlopen(req, timeout=8.0) as resp:
                content = resp.read() or b""
                upstream_type = str(resp.headers.get("Content-Type") or "").strip().lower()
        except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
            last_error = exc.__class__.__name__
            continue

        if "javascript" in upstream_type:
            response = HttpResponse(content, content_type="application/javascript; charset=utf-8")
            response["Cache-Control"] = "no-store, no-cache, must-revalidate"
            response["Pragma"] = "no-cache"
            return response

        raw_text = content.decode("utf-8", errors="ignore")
        payload = {}
        try:
            payload = json.loads(raw_text)
        except json.JSONDecodeError:
            payload = {}

        info = str(payload.get("info") or "").strip().upper()
        infocode = str(payload.get("infocode") or "").strip()
        status = str(payload.get("status") or "").strip()
        if info in {"USER_KEY_RECYCLED", "INVALID_USER_KEY", "USERKEY_PLAT_NOMATCH", "INVALID_USER_DOMAIN"}:
            last_error = f"{info}:{infocode or '-'}"
            continue
        if status == "1":
            # Defensive: if upstream reports success with non-js type, still return as JS text.
            response = HttpResponse(content, content_type="application/javascript; charset=utf-8")
            response["Cache-Control"] = "no-store, no-cache, must-revalidate"
            response["Pragma"] = "no-cache"
            return response

        last_error = f"{info or 'UNKNOWN'}:{infocode or '-'}"

    script = (
        "console.error('[AMap Proxy] all candidate keys failed', "
        + json.dumps(
            {
                "version": version,
                "plugin": plugin_raw,
                "last_error": last_error or "unknown",
                "candidate_count": len(key_candidates),
                "keys_masked": [_mask_key(item) for item in key_candidates],
            },
            ensure_ascii=False,
        )
        + ");"
    ).encode("utf-8")
    response = HttpResponse(script, content_type="application/javascript; charset=utf-8", status=502)
    response["Cache-Control"] = "no-store, no-cache, must-revalidate"
    response["Pragma"] = "no-cache"
    return response


def _datav_bound_json(adcode: str, timeout: float = 2.2):
    code = str(adcode or "").strip()
    if not code:
        return {}
    url = f"https://geo.datav.aliyun.com/areas_v3/bound/{code}.json"
    req = Request(url, headers={"User-Agent": "camera2-gis-search/1.0"})
    with urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="ignore")
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {}


def _fetch_public_ip(timeout: float = 2.2) -> str:
    req = Request("https://api.ipify.org?format=json", headers={"User-Agent": "camera2-gis-search/1.0"})
    with urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="ignore")
    payload = json.loads(raw)
    return str(payload.get("ip") or "").strip()


def _amap_diag_message(error_code: str, info: str, public_ip: str = "") -> str:
    code = str(error_code or "").strip().upper()
    base_map = {
        "INVALID_USER_IP": "当前服务器出口 IP 未在高德白名单中，请到控制台将当前公网 IP 加入 Web 服务 Key 白名单。",
        "10005": "当前服务器出口 IP 未在高德白名单中，请到控制台将当前公网 IP 加入 Web 服务 Key 白名单。",
        "USERKEY_PLAT_NOMATCH": "高德 Key 平台不匹配，请确认使用的是 Web 服务 Key。",
        "10001": "高德 Key 平台不匹配，请确认使用的是 Web 服务 Key。",
        "INVALID_USER_KEY": "高德 Key 无效，请检查 AMAP_WEB_KEY 是否正确。",
        "SERVICE_NOT_AVAILABLE": "当前 Key 未开通所需服务，请在高德控制台启用对应 Web API。",
        "DAILY_QUERY_OVER_LIMIT": "高德接口当日配额已用尽，请提升配额或更换 Key。",
        "USER_DAILY_QUERY_OVER_LIMIT": "高德接口当日配额已用尽，请提升配额或更换 Key。",
        "IP_QUERY_OVER_LIMIT": "当前服务器 IP 调用超限，请检查配额设置。",
        "INVALID_USER_SCODE": "高德安全签名校验失败，请检查签名配置。",
    }
    info_text = str(info or "").strip()
    message = base_map.get(code) or base_map.get(info_text.upper()) or ""
    if not message:
        if info_text:
            message = f"检索提示：{info_text}"
        else:
            message = "诊断完成"
    if public_ip and code in {"INVALID_USER_IP", "10005"}:
        message = f"{message} 当前出口 IP: {public_ip}"
    return message


def _parse_lnglat(raw):
    if not raw:
        return None
    if isinstance(raw, (list, tuple)) and len(raw) >= 2:
        try:
            lng = float(raw[0])
            lat = float(raw[1])
            return {"lng": lng, "lat": lat}
        except (TypeError, ValueError):
            return None
    if isinstance(raw, dict):
        try:
            lng = float(raw.get("lng"))
            lat = float(raw.get("lat"))
            return {"lng": lng, "lat": lat}
        except (TypeError, ValueError):
            return None
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.split(",")]
        if len(parts) < 2:
            return None
        try:
            lng = float(parts[0])
            lat = float(parts[1])
            return {"lng": lng, "lat": lat}
        except (TypeError, ValueError):
            return None
    return None


def _normalize_admin_meta_district(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if set(text) <= {"?", "？"}:
        return ""
    text = re.sub(r"[?？]{2,}", "", text).strip()
    if text in {"?", "--"}:
        return ""
    return text


def _normalize_admin_meta_address(raw: str, level: str = "") -> str:
    text = str(raw or "").strip()
    level_text = str(level or "").strip().lower()
    fallback = f"行政区({level_text or '--'})"

    if not text:
        return f"行政区({level_text})" if level_text else ""

    placeholder_match = re.fullmatch(r"[?？]{2,}\(([^)]*)\)", text)
    if placeholder_match:
        inside = str(placeholder_match.group(1) or "").strip().lower()
        return f"行政区({inside or level_text or '--'})"

    if re.search(r"[?？]{2,}", text) or set(text) <= {"?", "？"}:
        return fallback

    return text


def _build_location_item(
    name: str,
    district: str = "",
    address: str = "",
    location=None,
    source: str = "",
    adcode: str = "",
    level: str = "",
):
    item = {
        "name": str(name or "").strip(),
        "district": str(district or "").strip(),
        "address": str(address or "").strip(),
        "location": _parse_lnglat(location),
        "source": str(source or "").strip() or "amap",
    }
    adcode_text = str(adcode or "").strip()
    if adcode_text:
        item["adcode"] = adcode_text
    level_text = str(level or "").strip().lower()
    if level_text:
        item["level"] = level_text
    if not item["name"]:
        return None
    return item


def _merge_location_items(*groups, limit: int = 20):
    merged = []
    seen = set()
    for group in groups:
        if not group:
            continue
        for row in group:
            if not isinstance(row, dict):
                continue
            key = "|".join(
                [
                    str(row.get("name") or "").strip().lower(),
                    str(row.get("district") or "").strip().lower(),
                    str(row.get("address") or "").strip().lower(),
                ]
            )
            if not key or key in seen:
                continue
            seen.add(key)
            merged.append(row)
            if len(merged) >= limit:
                return merged
    return merged


def _normalize_search_token(raw: str) -> str:
    text = str(raw or "").strip().lower()
    for ch in (
        " ",
        "\t",
        "\r",
        "\n",
        "-",
        "_",
        "/",
        "\\",
        "|",
        "(",
        ")",
        "[",
        "]",
        "{",
        "}",
        ",",
        ".",
        ":",
        ";",
        "\u3001",
        "\uff0c",
        "\u3002",
        "\uff08",
        "\uff09",
        "\u00b7",
    ):
        text = text.replace(ch, "")
    return text


def _extract_search_fragments(raw: str) -> list:
    text = str(raw or "").strip().lower()
    if not text:
        return []
    text = re.sub(
        r"[，,。;；:：·?'\"“”‘’、/\\()（）【】\[\]{}<>]",
        " ",
        text,
    )
    text = re.sub(
        r"(特别行政区|自治区|自治州|地区|盟|省|市|区|县|旗|镇|乡|街道|社区|村|路|街|巷|大道|号|弄|栋|楼|单元|室|广场|大厦|中心|花园|小区)",
        " ",
        text,
    )
    parts = [str(item or "").strip() for item in text.split()]
    out = []
    seen = set()
    for part in parts:
        if not part or part.isdigit() or len(part) < 2:
            continue
        token = _normalize_search_token(part)
        if not token or token in seen:
            continue
        seen.add(token)
        out.append(token)
    return out[:12]


def _strip_admin_suffix(raw: str) -> str:
    text = _normalize_search_token(raw)
    if not text:
        return ""
    suffixes = (
        "\u7701",
        "\u5e02",
        "\u533a",
        "\u53bf",
        "\u5dde",
        "\u65d7",
        "\u76df",
        "\u9547",
        "\u4e61",
        "\u8857\u9053",
        "\u5730\u533a",
        "\u7279\u522b\u884c\u653f\u533a",
        "\u81ea\u6cbb\u533a",
        "\u81ea\u6cbb\u5dde",
    )
    changed = True
    while changed and text:
        changed = False
        for suffix in suffixes:
            if text.endswith(suffix) and len(text) > len(suffix):
                text = text[: -len(suffix)]
                changed = True
                break
    return text


def _offline_level_weight(level: str) -> int:
    return {
        "province": 56,
        "city": 48,
        "district": 40,
        "town": 22,
        "street": 20,
        "village": 12,
    }.get(str(level or "").strip().lower(), 16)


def _offline_row_score(token: str, row: dict, fragments: list | None = None) -> int:
    if not token:
        return -10_000
    name_token = str(row.get("_name_token") or "")
    district_token = str(row.get("_district_token") or "")
    address_token = str(row.get("_address_token") or "")
    merged = str(row.get("_token") or "")
    level = str(row.get("level") or "").strip().lower()
    adcode = str(row.get("adcode") or "").strip()

    score = 0
    if name_token == token:
        score += 320
    if district_token and f"{district_token}{name_token}" == token:
        score += 260
    if _strip_admin_suffix(name_token) and _strip_admin_suffix(name_token) == _strip_admin_suffix(token):
        score += 220
    if name_token.startswith(token):
        score += 180
    if token.startswith(name_token) and name_token:
        score += 120
    if token in name_token:
        score += 96
    if token in f"{district_token}{name_token}":
        score += 84
    if token in merged:
        score += 48
    if token in address_token and address_token:
        score += 20

    fragment_tokens = [str(item or "").strip() for item in (fragments or []) if str(item or "").strip()]
    if fragment_tokens:
        merged_text = f"{name_token}{district_token}{address_token}"
        fragment_hits = 0
        name_hits = 0
        for frag in fragment_tokens:
            if frag in merged_text:
                fragment_hits += 1
            if frag in name_token:
                name_hits += 1
        if fragment_hits:
            score += fragment_hits * 96
            score += name_hits * 42
        if len(fragment_tokens) >= 3:
            if fragment_hits == 0:
                score -= 260
            elif fragment_hits == 1:
                score -= 130
            elif fragment_hits == 2:
                score -= 40
        tail_token = fragment_tokens[-1] if fragment_tokens else ""
        if tail_token:
            if tail_token in f"{name_token}{address_token}":
                score += 136
            elif len(fragment_tokens) >= 3:
                score -= 180
        if level in {"province", "city"} and len(fragment_tokens) >= 3 and fragment_hits <= 1:
            score -= 220

    score += _offline_level_weight(level)

    name_len = len(name_token)
    token_len = len(token)
    if name_len > token_len:
        score -= min(40, (name_len - token_len) * 2)
    if token_len <= 2 and level in {"town", "street", "village"}:
        score -= 44
    if token_len <= 3 and level == "district":
        score -= 14
    if row.get("location"):
        score += 16
    if adcode and token_len <= 3:
        if len(adcode) <= 2:
            score += 18
        elif len(adcode) <= 4:
            score += 12
        elif len(adcode) <= 6:
            score += 8
    return score


def _offline_admin_search_rows():
    cache_key = "gis:offline_admin_search_rows:v2"
    cached = cache.get(cache_key)
    if isinstance(cached, list):
        return cached
    rows = _load_gis_admin_index()
    prepared = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        item = dict(row)
        item["_name_token"] = _normalize_search_token(item.get("name") or "")
        item["_district_token"] = _normalize_search_token(item.get("district") or "")
        item["_address_token"] = _normalize_search_token(item.get("address") or "")
        item["_token"] = f"{item.get('_name_token') or ''}{item.get('_district_token') or ''}{item.get('_address_token') or ''}"
        prepared.append(item)
    cache.set(cache_key, prepared, 3600)
    return prepared


def _search_offline_admin_index(keyword: str, *, page: int = 1, limit: int = 25):
    token = _normalize_search_token(keyword)
    if not token:
        return [], 0, False
    fragments = _extract_search_fragments(keyword)
    rows = _offline_admin_search_rows()
    if not rows:
        return [], 0, False
    matched = [row for row in rows if token in str(row.get("_token") or "")]
    if fragments:
        narrowed = []
        for row in matched:
            merged_text = f"{row.get('_name_token') or ''}{row.get('_district_token') or ''}{row.get('_address_token') or ''}"
            if any(frag in merged_text for frag in fragments):
                narrowed.append(row)
        if narrowed:
            matched = narrowed
    matched.sort(
        key=lambda row: (
            -_offline_row_score(token, row, fragments),
            len(str(row.get("name") or "")),
            len(str(row.get("adcode") or "")),
            str(row.get("name") or ""),
        )
    )
    total = len(matched)
    start = max(0, (int(page) - 1) * int(limit))
    end = start + int(limit)
    page_rows = []
    for row in matched[start:end]:
        item = dict(row)
        item.pop("_token", None)
        item.pop("_name_token", None)
        item.pop("_district_token", None)
        item.pop("_address_token", None)
        item["source"] = str(item.get("source") or "offline_admin")
        page_rows.append(item)
    has_more = end < total
    return page_rows, total, has_more


def _search_offline_admin_index_unordered(keyword: str, *, limit: int = 10):
    token = _normalize_search_token(keyword)
    if not token:
        return []
    fragments = _extract_search_fragments(keyword)
    rows = _offline_admin_search_rows()
    if not rows:
        return []

    scored = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name_token = str(row.get("_name_token") or "")
        district_token = str(row.get("_district_token") or "")
        address_token = str(row.get("_address_token") or "")
        merged_token = str(row.get("_token") or "")
        score = 0

        if name_token and name_token in token:
            score += 180
        if district_token and district_token in token:
            score += 130
        if name_token and district_token and name_token in token and district_token in token:
            score += 200
        if merged_token and token in merged_token:
            score += 90
        if merged_token and merged_token in token:
            score += 70
        if address_token and address_token in token:
            score += 20
        if fragments:
            merged_text = f"{name_token}{district_token}{address_token}"
            fragment_hits = sum(1 for frag in fragments if frag in merged_text)
            if fragment_hits <= 0:
                continue
            score += fragment_hits * 96
            if len(fragments) >= 3 and fragment_hits <= 1:
                score -= 140

        if score <= 0:
            continue

        score += _offline_level_weight(row.get("level"))
        score += max(0, 40 - min(40, abs(len(merged_token) - len(token))))
        scored.append((score, row))

    scored.sort(
        key=lambda pair: (
            -pair[0],
            len(str((pair[1] or {}).get("name") or "")),
            str((pair[1] or {}).get("name") or ""),
        )
    )

    out = []
    for _, row in scored[: max(1, int(limit))]:
        item = dict(row)
        item.pop("_token", None)
        item.pop("_name_token", None)
        item.pop("_district_token", None)
        item.pop("_address_token", None)
        item["source"] = str(item.get("source") or "offline_admin")
        out.append(item)
    return out


def _adcode_candidates(raw_adcode: str) -> list:
    digits = re.sub(r"\D+", "", str(raw_adcode or ""))
    if len(digits) < 2:
        return []
    candidates = []

    def push(value: str):
        text = str(value or "").strip()
        if text and text not in candidates:
            candidates.append(text)

    push(digits)
    if len(digits) >= 9:
        push(digits[:6])
    if len(digits) >= 6:
        push(digits[:6])
    if len(digits) >= 4:
        push(f"{digits[:4]}00")
    if len(digits) >= 2:
        push(f"{digits[:2]}0000")
    return candidates


def _extract_center_from_datav_payload(payload):
    if not isinstance(payload, dict):
        return None
    features = payload.get("features")
    if not isinstance(features, list) or not features:
        return None
    first = features[0] if isinstance(features[0], dict) else {}
    props = first.get("properties") if isinstance(first, dict) else {}
    if not isinstance(props, dict):
        props = {}
    center = _parse_lnglat(props.get("center")) or _parse_lnglat(props.get("centroid"))
    if not center:
        return None
    return {
        "lng": float(center["lng"]),
        "lat": float(center["lat"]),
        "name": str(props.get("name") or "").strip(),
        "adcode": str(props.get("adcode") or "").strip(),
        "level": str(props.get("level") or "").strip(),
        "source": "datav",
    }


def _normalize_boundary_ring(raw_ring, *, max_points: int = 260):
    if not isinstance(raw_ring, list):
        return []
    ring = []
    for point in raw_ring:
        if not isinstance(point, (list, tuple)) or len(point) < 2:
            continue
        try:
            lng = float(point[0])
            lat = float(point[1])
        except (TypeError, ValueError):
            continue
        if not (abs(lng) <= 180 and abs(lat) <= 90):
            continue
        ring.append([lng, lat])
    if len(ring) < 3:
        return []
    if max_points > 0 and len(ring) > max_points:
        step = max(1, int(len(ring) / max_points))
        sampled = ring[::step]
        if sampled[-1] != ring[-1]:
            sampled.append(ring[-1])
        ring = sampled
    if ring[0] != ring[-1]:
        ring.append(ring[0])
    return ring


def _extract_boundary_paths_from_datav_payload(
    payload, *, max_polygons: int = 4, max_rings: int = 8, max_points_per_ring: int = 160
):
    if not isinstance(payload, dict):
        return []
    features = payload.get("features")
    if not isinstance(features, list) or not features:
        return []

    paths = []
    for feature in features[: max_polygons]:
        if not isinstance(feature, dict):
            continue
        geometry = feature.get("geometry")
        if not isinstance(geometry, dict):
            continue
        geom_type = str(geometry.get("type") or "").strip()
        coordinates = geometry.get("coordinates")
        if geom_type == "Polygon":
            polygons = [coordinates] if isinstance(coordinates, list) else []
        elif geom_type == "MultiPolygon":
            polygons = coordinates if isinstance(coordinates, list) else []
        else:
            polygons = []
        for polygon in polygons:
            if not isinstance(polygon, list):
                continue
            for ring in polygon:
                normalized = _normalize_boundary_ring(
                    ring, max_points=max_points_per_ring
                )
                if not normalized:
                    continue
                paths.append(normalized)
                if len(paths) >= max_rings:
                    return paths
    return paths


def _resolve_center_by_datav_adcode(raw_adcode: str):
    for candidate in _adcode_candidates(raw_adcode):
        cache_key = f"gis:datav:center:{candidate}"
        cached = cache.get(cache_key, _CACHE_MISS)
        if cached is None:
            continue
        if cached is not _CACHE_MISS:
            return cached
        try:
            payload = _datav_bound_json(candidate)
        except (HTTPError, URLError, TimeoutError, OSError):
            cache.set(cache_key, None, 1800)
            continue
        center = _extract_center_from_datav_payload(payload)
        cache.set(cache_key, center, 86400 if center else 1800)
        if center:
            return center
    return None


def _resolve_boundary_by_datav_adcode(raw_adcode: str):
    for candidate in _adcode_candidates(raw_adcode):
        cache_key = f"gis:datav:boundary:{candidate}"
        cached = cache.get(cache_key, _CACHE_MISS)
        if cached is None:
            continue
        if cached is not _CACHE_MISS:
            return cached
        try:
            payload = _datav_bound_json(candidate)
        except (HTTPError, URLError, TimeoutError, OSError):
            cache.set(cache_key, None, 1800)
            continue
        center = _extract_center_from_datav_payload(payload)
        paths = _extract_boundary_paths_from_datav_payload(payload)
        if not paths:
            cache.set(cache_key, None, 1800)
            continue
        result = {
            "adcode": str((center or {}).get("adcode") or candidate),
            "level": str((center or {}).get("level") or "").strip(),
            "name": str((center or {}).get("name") or "").strip(),
            "paths": paths,
        }
        cache.set(cache_key, result, 86400)
        return result
    return None


def _gis_admin_index_file() -> Path:
    raw = str(getattr(settings, "GIS_ADMIN_INDEX_PATH", "") or "").strip()
    if raw:
        return Path(raw)
    return Path(settings.BASE_DIR) / "data" / "china_admin_index.json"


def _load_gis_admin_index() -> list:
    path = _gis_admin_index_file()
    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(payload, list):
        return []
    rows = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        level_text = str(item.get("level") or "").strip()
        row = _build_location_item(
            name=item.get("name"),
            district=_normalize_admin_meta_district(item.get("district")),
            address=_normalize_admin_meta_address(item.get("address"), level_text),
            location=item.get("location"),
            source=item.get("source") or "offline_admin",
        )
        if row:
            if item.get("adcode"):
                row["adcode"] = str(item.get("adcode"))
            if level_text:
                row["level"] = level_text
            rows.append(row)
    return rows


def _save_gis_admin_index(items: list) -> int:
    rows = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        row = _build_location_item(
            name=item.get("name"),
            district=item.get("district"),
            address=item.get("address"),
            location=item.get("location"),
            source=item.get("source") or "offline_admin",
        )
        if not row:
            continue
        if item.get("adcode"):
            row["adcode"] = str(item.get("adcode"))
        if item.get("level"):
            row["level"] = str(item.get("level"))
        rows.append(row)
    path = _gis_admin_index_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return len(rows)


def _flatten_district_tree(node, ancestors=None):
    rows = []
    if not isinstance(node, dict):
        return rows
    name = str(node.get("name") or "").strip()
    if not name:
        return rows
    trail = list(ancestors or [])
    district = "".join(trail)
    level = str(node.get("level") or "").strip() or "district"
    address = f"行政区({level})"
    row = _build_location_item(
        name=name,
        district=district,
        address=address,
        location=node.get("center"),
        source="offline_admin",
    )
    if row:
        if node.get("adcode"):
            row["adcode"] = str(node.get("adcode"))
        row["level"] = level
        rows.append(row)

    children = node.get("districtList")
    if isinstance(children, list):
        next_ancestors = trail + [name]
        for child in children:
            rows.extend(_flatten_district_tree(child, next_ancestors))
    return rows


def _build_gis_admin_index_from_amap():
    amap_key = _amap_rest_key()
    if not amap_key:
        return []
    try:
        payload = _amap_request_json(
            "/v3/config/district",
            {
                "key": amap_key,
                "keywords": "中国",
                "subdistrict": "3",
                "extensions": "base",
                "output": "json",
            },
            timeout=8.0,
        )
    except (HTTPError, URLError, TimeoutError, OSError):
        return []
    if str(payload.get("status")) != "1":
        return []
    districts = payload.get("districts") or []
    if not districts:
        return []
    root = districts[0]
    provinces = root.get("districtList") if isinstance(root, dict) else None
    if not isinstance(provinces, list):
        return []
    all_rows = []
    for province in provinces:
        all_rows.extend(_flatten_district_tree(province, []))
    return _merge_location_items(all_rows, limit=100000)


def _compute_device_status(device, *, now=None, timeout_seconds=None) -> str:
    if device is None:
        return "offline"
    fixed_status = _fixed_device_preset_status(device)
    if fixed_status:
        return fixed_status
    now = now or timezone.now()
    timeout = int(
        timeout_seconds
        if timeout_seconds is not None
        else getattr(settings, "HEARTBEAT_TIMEOUT_SECONDS", 30)
    )
    if device.status == "fault":
        return "fault"
    if not device.last_seen:
        return "offline"
    if (now - device.last_seen).total_seconds() > timeout:
        return "offline"
    return "online"


_FIXED_DEVICE_PRESET_IDS = ("CAM-001", "CAM-002", "CAM-003", "CAM-004")
_FIXED_DEVICE_PRESET_NAME_MAP = {
    "CAM-001": "实时画面",
    "CAM-002": "车辆测试",
    "CAM-003": "环境测试",
    "CAM-004": "人员测试",
}
_FIXED_DEVICE_PRESET_LOCAL_VIDEO_MAP = {
    "CAM-002": "车辆分析.mp4",
    "CAM-003": "环境分析.mp4",
    "CAM-004": "人员分析.mp4",
}
_FIXED_DEVICE_PRESET_REGION_CODE = "preset-pending-region"
_FIXED_DEVICE_PRESET_POLICE_CODE = "preset-pending-police"


def _fixed_device_preset_enabled() -> bool:
    if getattr(settings, "TESTING", False):
        return _to_bool(os.getenv("FIXED_DEVICE_PRESET_ENABLED_FOR_TESTS"), False)
    return _to_bool(os.getenv("FIXED_DEVICE_PRESET_ENABLED"), False)


def _fixed_device_preset_stream_url(device_id: str) -> str:
    device_key = str(device_id or "").strip().upper()
    if device_key == "CAM-001":
        explicit = str(os.getenv("FIXED_DEVICE_CAM001_STREAM_URL") or "").strip()
        if explicit:
            return explicit
        ip = str(os.getenv("ESP32_CAM_IP") or "").strip()
        if ip:
            return f"http://{ip}:81/stream"
        return ""
    file_name = _FIXED_DEVICE_PRESET_LOCAL_VIDEO_MAP.get(device_key)
    if not file_name:
        return ""
    return str((Path(settings.BASE_DIR) / "media" / "test_videos" / file_name).resolve())


def _fixed_device_preset_ip_address(stream_url: str) -> str | None:
    raw = str(stream_url or "").strip()
    if not raw or "://" not in raw:
        return None
    try:
        parsed = urlparse(raw)
    except Exception:
        return None
    host = str(parsed.hostname or "").strip()
    return host or None


def _fixed_device_preset_region() -> Region:
    region, _ = Region.objects.get_or_create(
        code=_FIXED_DEVICE_PRESET_REGION_CODE,
        defaults={"name": "待配置辖区"},
    )
    return region


def _fixed_device_preset_police_type() -> PoliceType:
    police_type, _ = PoliceType.objects.get_or_create(
        code=_FIXED_DEVICE_PRESET_POLICE_CODE,
        defaults={"name": "待配置警种"},
    )
    return police_type


def _fixed_device_preset_devices() -> list[Device]:
    if _fixed_device_preset_enabled():
        default_region = _fixed_device_preset_region()
        default_police = _fixed_device_preset_police_type()
        should_seed_missing = not Device.objects.exists()
        existing_fixed_map = {
            item.device_id: item
            for item in Device.objects.filter(device_id__in=_FIXED_DEVICE_PRESET_IDS)
        }

        for device_id in _FIXED_DEVICE_PRESET_IDS:
            desired_name = _FIXED_DEVICE_PRESET_NAME_MAP.get(device_id, device_id)
            desired_stream_url = _fixed_device_preset_stream_url(device_id)
            desired_ip = _fixed_device_preset_ip_address(desired_stream_url)
            desired_status = "offline" if device_id == "CAM-001" else "online"
            device = existing_fixed_map.get(device_id)
            if device is None:
                if not should_seed_missing:
                    continue
                device = Device.objects.create(
                    device_id=device_id,
                    name=desired_name,
                    region=default_region,
                    police_type=default_police,
                    status=desired_status,
                    stream_url=desired_stream_url,
                    ip_address=desired_ip,
                )
                existing_fixed_map[device_id] = device

            update_fields = []
            if device.name != desired_name:
                device.name = desired_name
                update_fields.append("name")
            if not device.region_id:
                device.region = default_region
                update_fields.append("region")
            if not device.police_type_id:
                device.police_type = default_police
                update_fields.append("police_type")
            if device_id == "CAM-001":
                if not str(device.stream_url or "").strip() and desired_stream_url:
                    device.stream_url = desired_stream_url
                    update_fields.append("stream_url")
                if not device.ip_address and desired_ip:
                    device.ip_address = desired_ip
                    update_fields.append("ip_address")
                if device.status == "online":
                    device.status = "offline"
                    update_fields.append("status")
            else:
                if not str(device.stream_url or "").strip() and desired_stream_url:
                    device.stream_url = desired_stream_url
                    update_fields.append("stream_url")
                if device.ip_address is not None:
                    device.ip_address = None
                    update_fields.append("ip_address")
                if device.status != "online":
                    device.status = "online"
                    update_fields.append("status")
            if update_fields:
                device.save(update_fields=update_fields)

    return list(Device.objects.select_related("region", "police_type"))


def _fixed_device_preset_probe_stream(
    stream_url: str,
    timeout_seconds: float = 2.5,
    grace_seconds: float = 25.0,
) -> bool:
    target_url = str(stream_url or "").strip()
    if not target_url:
        return False
    lowered = target_url.lower()
    if "/capture" not in lowered and "/stream" in lowered:
        marker_idx = lowered.find("/stream")
        target_url = f"{target_url[:marker_idx]}/capture{target_url[marker_idx + len('/stream'):]}"
    cache_key = f"fixed-device-probe:{hashlib.sha1(target_url.encode('utf-8')).hexdigest()}"
    sticky_key = f"{cache_key}:last_ok"
    cached = cache.get(cache_key)
    if cached is not None:
        return bool(cached)
    def _probe_once(url: str) -> bool:
        try:
            request = Request(
                url,
                headers={
                    "User-Agent": "camera2-fixed-device-probe/1.0",
                    "Cache-Control": "no-cache",
                },
            )
            with urlopen(request, timeout=max(0.4, float(timeout_seconds))) as response:
                status_code = int(getattr(response, "status", 200) or 200)
                return 200 <= status_code < 400
        except (HTTPError, URLError, TimeoutError, OSError, ValueError):
            return False

    ok = _probe_once(target_url)
    if not ok and "/capture" in str(target_url).lower():
        # ESP32 在高负载下 /capture 更容易超时；回退尝试 /stream 可减少误判离线。
        stream_fallback = str(target_url).replace("/capture", "/stream", 1)
        ok = _probe_once(stream_fallback)
    if ok:
        cache.set(cache_key, 1, 3)
        cache.set(sticky_key, float(time.time()), max(5, int(float(grace_seconds)) + 5))
        return True
    last_ok = cache.get(sticky_key)
    try:
        last_ok_ts = float(last_ok) if last_ok is not None else 0.0
    except (TypeError, ValueError):
        last_ok_ts = 0.0
    if last_ok_ts > 0 and (time.time() - last_ok_ts) <= max(1.0, float(grace_seconds)):
        cache.set(cache_key, 1, 3)
        return True
    cache.set(cache_key, 0, 3)
    return False


def _fixed_device_preset_status(device) -> str | None:
    if not _fixed_device_preset_enabled() or device is None:
        return None
    device_id = str(getattr(device, "device_id", "") or "").strip().upper()
    if device_id not in _FIXED_DEVICE_PRESET_IDS:
        return None
    if getattr(device, "status", "") == "fault":
        return "fault"
    if device_id == "CAM-001":
        stream_url = str(getattr(device, "stream_url", "") or "").strip() or _fixed_device_preset_stream_url(
            device_id
        )
        return "online" if _fixed_device_preset_probe_stream(stream_url) else "offline"
    return "online"


def _device_preview_url(stream_url: str) -> str:
    raw = str(stream_url or "").strip()
    if not raw:
        return ""
    if raw.startswith("/"):
        return raw
    if "://" in raw:
        return raw

    media_root = Path(settings.MEDIA_ROOT).resolve()
    media_url = str(getattr(settings, "MEDIA_URL", "/media/") or "/media/").rstrip("/") or "/media"
    try:
        rel_path = Path(raw).resolve().relative_to(media_root).as_posix()
        return f"{media_url}/{quote(rel_path, safe='/')}"
    except Exception:
        pass

    normalized = raw.replace("\\", "/")
    lowered = normalized.lower()
    media_idx = lowered.rfind("/media/")
    if media_idx >= 0:
        rel_path = normalized[media_idx + len("/media/") :].lstrip("/")
        return f"{media_url}/{quote(rel_path, safe='/')}"
    test_idx = lowered.rfind("/test_videos/")
    if test_idx >= 0:
        rel_path = normalized[test_idx + 1 :].lstrip("/")
        return f"{media_url}/{quote(rel_path, safe='/')}"
    if lowered.startswith("media/"):
        rel_path = normalized[len("media/") :].lstrip("/")
        return f"{media_url}/{quote(rel_path, safe='/')}"
    return ""


def _parse_range_value(value, *, end=False):
    if not value:
        return None
    dt = parse_datetime(value) or parse_date(value)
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


def _query_bool(value) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _query_float(value, *, lower=0.0, upper=1.0):
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = float(text)
    except (TypeError, ValueError):
        return None
    return max(lower, min(upper, parsed))


def _embedding_vector(value, *, max_dims: int = 256) -> list[float]:
    payload = value
    if isinstance(payload, str):
        text = payload.strip()
        if not text:
            return []
        try:
            payload = json.loads(text)
        except Exception:
            return []
    if not isinstance(payload, (list, tuple)):
        return []

    out: list[float] = []
    for item in payload:
        try:
            num = float(item)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(num):
            continue
        out.append(num)
        if len(out) >= max_dims:
            break
    return out


def _cosine_similarity(a: list[float], b: list[float]) -> float | None:
    length = min(len(a), len(b))
    if length <= 0:
        return None
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for idx in range(length):
        av = float(a[idx])
        bv = float(b[idx])
        dot += av * bv
        norm_a += av * av
        norm_b += bv * bv
    if norm_a <= 1e-8 or norm_b <= 1e-8:
        return None
    score = dot / (math.sqrt(norm_a) * math.sqrt(norm_b))
    if score < 0.0:
        score = 0.0
    elif score > 1.0:
        score = 1.0
    return score


def _extract_reid_embeddings(extra: dict) -> tuple[list[float], list[float], list[float]]:
    if not isinstance(extra, dict):
        return [], [], []
    appearance = (
        _embedding_vector(extra.get("appearance_embedding"))
        or _embedding_vector(extra.get("reid_embedding"))
        or _embedding_vector(extra.get("person_embedding"))
        or _embedding_vector(extra.get("embedding"))
    )
    gait = _embedding_vector(extra.get("gait_embedding")) or _embedding_vector(
        extra.get("gait_feature")
    )
    face = _embedding_vector(extra.get("face_embedding"))
    return appearance, gait, face


def _event_identity_payload(event: Event, extra: dict) -> tuple[str, str]:
    identity_id = str((extra or {}).get("identity_id") or "").strip()
    track_id = str((extra or {}).get("track_id") or "").strip()
    if not identity_id and track_id:
        identity_id = f"track-{track_id}"
    if not identity_id:
        fallback = str(getattr(event, "object_label", "") or "").strip()
        if fallback:
            identity_id = fallback
    return identity_id[:128], track_id[:64]


def _extract_quality_score(extra: dict) -> float | None:
    if not isinstance(extra, dict):
        return None
    raw = extra.get("vision_quality")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    if value > 1.0:
        value = value / 100.0
    return max(0.0, min(1.0, value))


def _upsert_person_track_feature(event: Event, *, source: str = "event_report") -> PersonTrackFeature | None:
    if not event or event.event_type not in EVENT_SCOPE_TYPES.get("personnel", []):
        return None
    extra = event.extra if isinstance(event.extra, dict) else {}
    identity_id, track_id = _event_identity_payload(event, extra)
    appearance_embedding, gait_embedding, face_embedding = _extract_reid_embeddings(extra)
    if (
        not identity_id
        and not track_id
        and not appearance_embedding
        and not gait_embedding
        and not face_embedding
    ):
        return None

    fused_score = _query_float(extra.get("fused_score"), lower=0.0, upper=1.0)
    quality_score = _extract_quality_score(extra)
    occurred_at = event.occurred_at or timezone.now()
    feature, _ = PersonTrackFeature.objects.get_or_create(
        event=event,
        defaults={
            "device": event.device,
            "occurred_at": occurred_at,
        },
    )
    feature.device = event.device
    feature.identity_id = identity_id
    feature.track_id = track_id
    feature.appearance_embedding = appearance_embedding
    feature.gait_embedding = gait_embedding
    feature.face_embedding = face_embedding
    feature.fused_score = fused_score
    feature.quality_score = quality_score
    feature.source = str(source or "event_report").strip()[:32] or "event_report"
    feature.extra = {
        "event_type": event.event_type,
        "event_level": int(event.level or 1),
        "object_label": str(event.object_label or ""),
    }
    feature.occurred_at = occurred_at
    feature.save()
    return feature


def _apply_event_query_filters(qs, request, *, allow_scope=False):
    device_id = (request.GET.get("device_id") or "").strip()
    event_type = (request.GET.get("event_type") or "").strip()
    scope = (request.GET.get("scope") or "").strip().lower()
    level = (request.GET.get("level") or "").strip()
    keyword = (request.GET.get("keyword") or "").strip()
    person_keyword = (request.GET.get("person_keyword") or "").strip()
    identity_keyword = (request.GET.get("identity_keyword") or "").strip()
    ids_raw = (request.GET.get("ids") or "").strip()
    has_snapshot = request.GET.get("has_snapshot")
    has_fusion = _query_bool(request.GET.get("has_fusion"))
    runtime_alert_only = _query_bool(request.GET.get("runtime_alert_only"))
    runtime_sahi_degraded = _query_bool(request.GET.get("runtime_sahi_degraded"))
    runtime_ocr_low_quality = _query_bool(request.GET.get("runtime_ocr_low_quality"))
    min_fused_score = _query_float(request.GET.get("min_fused_score"), lower=0.0, upper=1.0)
    start = request.GET.get("start")
    end = request.GET.get("end")

    if device_id:
        qs = qs.filter(device__device_id=device_id)

    if ids_raw:
        parsed_ids = []
        for part in ids_raw.split(","):
            text = part.strip()
            if not text:
                continue
            try:
                parsed_ids.append(int(text))
            except (TypeError, ValueError):
                continue
        if parsed_ids:
            qs = qs.filter(id__in=parsed_ids)
        else:
            qs = qs.none()

    if event_type:
        event_types = [item.strip() for item in str(event_type).split(",") if item.strip()]
        if len(event_types) == 1:
            qs = qs.filter(event_type=event_types[0])
        elif event_types:
            qs = qs.filter(event_type__in=event_types)
    elif allow_scope and scope in EVENT_SCOPE_TYPES:
        scope_types = EVENT_SCOPE_TYPES[scope]
        if runtime_alert_only:
            qs = qs.filter(
                Q(event_type__in=scope_types)
                | Q(extra__runtime_alert=True, extra__runtime_scope=scope)
            )
        else:
            qs = qs.filter(event_type__in=scope_types)

    if level:
        try:
            qs = qs.filter(level=int(level))
        except (TypeError, ValueError):
            pass

    if _query_bool(has_snapshot):
        qs = qs.filter(
            Q(snapshot_file__isnull=False)
            | (Q(snapshot_url__isnull=False) & ~Q(snapshot_url=""))
        )

    if keyword:
        qs = qs.filter(object_label__icontains=keyword)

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

    if runtime_alert_only:
        qs = qs.filter(extra__runtime_alert=True)

    if runtime_sahi_degraded:
        qs = qs.filter(
            (Q(extra__sahi_disabled_reason__isnull=False) & ~Q(extra__sahi_disabled_reason=""))
            | (
                Q(extra__runtime_snapshot__sahi_disabled_reason__isnull=False)
                & ~Q(extra__runtime_snapshot__sahi_disabled_reason="")
            )
        )

    if runtime_ocr_low_quality:
        qs = qs.annotate(
            _ocr_quality=Cast("extra__ocr_recalibration_quality", FloatField()),
            _ocr_min_quality=Cast("extra__ocr_recalibration_min_quality", FloatField()),
            _ocr_final=Cast("extra__ocr_conf_final", FloatField()),
            _ocr_gate=Cast("extra__ocr_conf_gate", FloatField()),
            _runtime_ocr_quality=Cast("extra__runtime_snapshot__ocr_recalibration_quality_last", FloatField()),
            _runtime_ocr_min_quality=Cast(
                "extra__runtime_snapshot__ocr_recalibration_min_quality_runtime", FloatField()
            ),
            _runtime_ocr_final=Cast("extra__runtime_snapshot__ocr_conf_final_last", FloatField()),
            _runtime_ocr_gate=Cast("extra__runtime_snapshot__ocr_conf_gate_runtime", FloatField()),
        ).filter(
            Q(_ocr_quality__isnull=False, _ocr_min_quality__isnull=False, _ocr_quality__lt=F("_ocr_min_quality"))
            | Q(
                _runtime_ocr_quality__isnull=False,
                _runtime_ocr_min_quality__isnull=False,
                _runtime_ocr_quality__lt=F("_runtime_ocr_min_quality"),
            )
            | Q(_ocr_final__isnull=False, _ocr_gate__isnull=False, _ocr_final__lt=F("_ocr_gate"))
            | Q(
                _runtime_ocr_final__isnull=False,
                _runtime_ocr_gate__isnull=False,
                _runtime_ocr_final__lt=F("_runtime_ocr_gate"),
            )
        )

    if min_fused_score is not None:
        qs = qs.filter(extra__fused_score__gte=min_fused_score)

    start_dt = _parse_range_value(start, end=False)
    end_dt = _parse_range_value(end, end=True)
    if start_dt:
        qs = qs.filter(occurred_at__gte=start_dt)
    if end_dt:
        qs = qs.filter(occurred_at__lte=end_dt)

    return qs


def _apply_event_query_ordering(qs, request):
    sort_by = (request.GET.get("sort_by") or "").strip().lower()
    sort_order = (request.GET.get("sort_order") or "").strip().lower()
    desc = sort_order != "asc"

    if sort_by == "fused_score":
        qs = qs.annotate(_fused_score_sort=Cast("extra__fused_score", FloatField()))
        if desc:
            return qs.order_by("-_fused_score_sort", "-occurred_at", "-id")
        return qs.order_by("_fused_score_sort", "-occurred_at", "-id")

    return qs.order_by("-occurred_at", "-id")


def devices(request):

    if request.method == "POST":

        if not request.user.is_authenticated:

            return JsonResponse({"error": "auth_required"}, status=401)

        payload = {}

        content_type = request.headers.get("Content-Type", "")

        if "application/json" in content_type and request.body:

            try:

                payload = json.loads(request.body.decode("utf-8"))

            except json.JSONDecodeError:

                return JsonResponse({"error": "invalid_json"}, status=400)

        else:

            payload = request.POST.dict()



        name = (payload.get("name") or "").strip()

        device_id = (payload.get("device_id") or "").strip()

        region_id = payload.get("region_id")

        police_type_id = payload.get("police_type_id")

        stream_url = (payload.get("stream_url") or "").strip()

        ip_address = (payload.get("ip_address") or "").strip() or None

        latitude = payload.get("latitude")

        longitude = payload.get("longitude")



        if not name or not device_id or not region_id or not police_type_id:

            return JsonResponse({"error": "missing_fields"}, status=400)



        if Device.objects.filter(device_id=device_id).exists():

            return JsonResponse({"error": "device_id_exists"}, status=400)



        try:

            region = Region.objects.get(id=int(region_id))

            police_type = PoliceType.objects.get(id=int(police_type_id))

        except (Region.DoesNotExist, PoliceType.DoesNotExist, ValueError, TypeError):

            return JsonResponse({"error": "invalid_region_or_police"}, status=400)



        try:

            latitude_val = float(latitude) if latitude not in (None, "", "null") else None

        except (TypeError, ValueError):

            latitude_val = None

        try:

            longitude_val = float(longitude) if longitude not in (None, "", "null") else None

        except (TypeError, ValueError):

            longitude_val = None



        device = Device.objects.create(

            name=name,

            device_id=device_id,

            region=region,

            police_type=police_type,

            stream_url=stream_url,

            ip_address=ip_address,

            latitude=latitude_val,

            longitude=longitude_val,

            status="offline",

            created_by=request.user,

        )



        return JsonResponse(

            {

                "ok": True,

                "id": device.id,

                "device_id": device.device_id,

                "name": device.name,

            }

        )



    timeout = getattr(settings, "HEARTBEAT_TIMEOUT_SECONDS", 30)

    now = timezone.now()



    user = request.user

    is_admin = user.is_authenticated and (user.is_staff or user.is_superuser)

    items = []
    fixed_preset_enabled = _fixed_device_preset_enabled()
    fixed_placeholder_region = _FIXED_DEVICE_PRESET_REGION_CODE if fixed_preset_enabled else ""
    fixed_placeholder_police = _FIXED_DEVICE_PRESET_POLICE_CODE if fixed_preset_enabled else ""

    for device in _fixed_device_preset_devices():
        computed_status = _compute_device_status(device, now=now, timeout_seconds=timeout)



        can_manage = is_admin or (

            user.is_authenticated and device.created_by_id and device.created_by_id == user.id

        )
        is_fixed_device = fixed_preset_enabled and str(device.device_id or "").strip().upper() in _FIXED_DEVICE_PRESET_IDS
        region_name = device.region.name if device.region else None
        police_type_name = device.police_type.name if device.police_type else None
        if device.region and str(device.region.code or "").strip().lower() == fixed_placeholder_region:
            region_name = None
        if device.police_type and str(device.police_type.code or "").strip().lower() == fixed_placeholder_police:
            police_type_name = None



        items.append(

            {

                "id": device.id,

                "name": device.name,

                "device_id": device.device_id,

                "status": computed_status,

                "status_raw": computed_status if is_fixed_device else device.status,

                "region_id": device.region_id,

                "police_type_id": device.police_type_id,

                "region__name": region_name,

                "police_type__name": police_type_name,

                "stream_url": device.stream_url,

                "preview_url": _device_preview_url(device.stream_url),

                "ip_address": device.ip_address,

                "latitude": device.latitude,

                "longitude": device.longitude,

                "last_seen": device.last_seen,

                "can_edit": can_manage,

                "can_delete": can_manage,

            }

        )



    return JsonResponse({"items": items, "fixed_preset_enabled": False})





def device_detail(request, device_id):

    if request.method == "DELETE":

        if not request.user.is_authenticated:

            return JsonResponse({"error": "auth_required"}, status=401)

        try:

            device = Device.objects.get(id=device_id)

        except Device.DoesNotExist:

            return JsonResponse({"error": "not_found"}, status=404)



        if not (request.user.is_staff or request.user.is_superuser or device.created_by_id == request.user.id):

            return JsonResponse({"error": "forbidden"}, status=403)

        device.delete()

        return JsonResponse({"ok": True})



    if request.method in {"PUT", "PATCH"}:

        if not request.user.is_authenticated:

            return JsonResponse({"error": "auth_required"}, status=401)

        payload = {}

        content_type = request.headers.get("Content-Type", "")

        if "application/json" in content_type and request.body:

            try:

                payload = json.loads(request.body.decode("utf-8"))

            except json.JSONDecodeError:

                return JsonResponse({"error": "invalid_json"}, status=400)

        else:

            payload = request.POST.dict()



        try:

            device = Device.objects.get(id=device_id)

        except Device.DoesNotExist:

            return JsonResponse({"error": "not_found"}, status=404)



        if not (request.user.is_staff or request.user.is_superuser or device.created_by_id == request.user.id):

            return JsonResponse({"error": "forbidden"}, status=403)



        name = (payload.get("name") or "").strip()

        new_device_id = (payload.get("device_id") or "").strip()

        region_id = payload.get("region_id")

        police_type_id = payload.get("police_type_id")

        stream_url = (payload.get("stream_url") or "").strip()

        ip_address = (payload.get("ip_address") or "").strip() or None

        latitude = payload.get("latitude")

        longitude = payload.get("longitude")

        status = (payload.get("status") or "").strip()



        if not name or not new_device_id or not region_id or not police_type_id:

            return JsonResponse({"error": "missing_fields"}, status=400)



        if (

            new_device_id

            and new_device_id != device.device_id

            and Device.objects.filter(device_id=new_device_id).exclude(id=device.id).exists()

        ):

            return JsonResponse({"error": "device_id_exists"}, status=400)



        try:

            region = Region.objects.get(id=int(region_id))

            police_type = PoliceType.objects.get(id=int(police_type_id))

        except (Region.DoesNotExist, PoliceType.DoesNotExist, ValueError, TypeError):

            return JsonResponse({"error": "invalid_region_or_police"}, status=400)



        try:

            latitude_val = float(latitude) if latitude not in (None, "", "null") else None

        except (TypeError, ValueError):

            latitude_val = None

        try:

            longitude_val = float(longitude) if longitude not in (None, "", "null") else None

        except (TypeError, ValueError):

            longitude_val = None



        device.name = name

        device.device_id = new_device_id

        device.region = region

        device.police_type = police_type

        device.stream_url = stream_url

        device.ip_address = ip_address

        device.latitude = latitude_val

        device.longitude = longitude_val

        if status in {"online", "offline", "fault"}:

            device.status = status



        device.save()

        return JsonResponse({"ok": True, "id": device.id})



    return JsonResponse({"error": "method_not_allowed"}, status=405)





def regions(request):

    if request.method == "POST":
        perm_error = _require_admin(request)
        if perm_error:
            return perm_error

        payload = {}

        content_type = request.headers.get("Content-Type", "")

        if "application/json" in content_type and request.body:

            try:

                payload = json.loads(request.body.decode("utf-8"))

            except json.JSONDecodeError:

                return JsonResponse({"error": "invalid_json"}, status=400)

        else:

            payload = request.POST.dict()



        name = (payload.get("name") or "").strip()

        code = (payload.get("code") or "").strip()

        if not name:

            return JsonResponse({"error": "name_required"}, status=400)



        if not code:

            code = f"R{uuid4().hex[:6]}"

        while Region.objects.filter(code=code).exists():

            code = f"R{uuid4().hex[:6]}"



        if Region.objects.filter(name=name).exists():

            return JsonResponse({"error": "name_exists"}, status=400)



        region = Region.objects.create(name=name, code=code)

        return JsonResponse({"ok": True, "id": region.id, "name": region.name, "code": region.code})



    data = list(Region.objects.values("id", "name", "code").order_by("name"))

    return JsonResponse({"items": data})





def police_types(request):

    if request.method == "POST":
        perm_error = _require_admin(request)
        if perm_error:
            return perm_error

        payload = {}

        content_type = request.headers.get("Content-Type", "")

        if "application/json" in content_type and request.body:

            try:

                payload = json.loads(request.body.decode("utf-8"))

            except json.JSONDecodeError:

                return JsonResponse({"error": "invalid_json"}, status=400)

        else:

            payload = request.POST.dict()



        name = (payload.get("name") or "").strip()

        code = (payload.get("code") or "").strip()

        if not name:

            return JsonResponse({"error": "name_required"}, status=400)



        if not code:

            code = f"P{uuid4().hex[:6]}"

        while PoliceType.objects.filter(code=code).exists():

            code = f"P{uuid4().hex[:6]}"



        if PoliceType.objects.filter(name=name).exists():

            return JsonResponse({"error": "name_exists"}, status=400)



        police = PoliceType.objects.create(name=name, code=code)

        return JsonResponse(

            {"ok": True, "id": police.id, "name": police.name, "code": police.code}

        )



    data = list(PoliceType.objects.values("id", "name", "code").order_by("name"))

    return JsonResponse({"items": data})





def env_config(request):
    cfg = _get_env_config()

    if request.method in {"POST", "PUT", "PATCH"}:
        perm_error = _require_admin(request)
        if perm_error:
            return perm_error

        payload = {}
        content_type = request.headers.get("Content-Type", "")
        if "application/json" in content_type and request.body:
            try:
                payload = json.loads(request.body.decode("utf-8"))
            except json.JSONDecodeError:
                return JsonResponse({"error": "invalid_json"}, status=400)
        else:
            payload = request.POST.dict()

        fire_conf = _clamp_float(payload.get("fire_conf"), 0.05, 0.99, cfg.fire_conf)
        smoke_conf = _clamp_float(payload.get("smoke_conf"), 0.05, 0.99, cfg.smoke_conf)
        temp_threshold = _clamp_float(
            payload.get("temp_threshold_c"), 1.0, 200.0, cfg.temp_threshold_c
        )
        temp_enabled = str(payload.get("temp_enabled", "")).lower() in {"1", "true", "yes", "on"}

        cfg.fire_conf = fire_conf
        cfg.smoke_conf = smoke_conf
        cfg.temp_threshold_c = temp_threshold
        cfg.temp_enabled = temp_enabled
        cfg.save(update_fields=["fire_conf", "smoke_conf", "temp_threshold_c", "temp_enabled", "updated_at"])

    return JsonResponse(
        {
            "fire_conf": cfg.fire_conf,
            "smoke_conf": cfg.smoke_conf,
            "temp_threshold_c": cfg.temp_threshold_c,
            "temp_enabled": cfg.temp_enabled,
            "updated_at": cfg.updated_at,
        }
    )


def worker_config(request):
    allowed_scopes = {item[0] for item in WorkerConfig.SCOPE_CHOICES}

    if request.method == "GET":
        scope = (request.GET.get("scope") or "").strip().lower()
        if scope:
            if scope not in allowed_scopes:
                return JsonResponse({"error": "invalid_scope"}, status=400)
            cfg, _ = WorkerConfig.objects.get_or_create(scope=scope, defaults={"payload": {}})
            return JsonResponse(_serialize_worker_config(cfg))

        items = []
        for item_scope, _ in WorkerConfig.SCOPE_CHOICES:
            cfg, _ = WorkerConfig.objects.get_or_create(scope=item_scope, defaults={"payload": {}})
            items.append(_serialize_worker_config(cfg))
        return JsonResponse({"items": items})

    if request.method not in {"POST", "PUT", "PATCH"}:
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    perm_error = _require_admin(request)
    if perm_error:
        return perm_error

    payload = {}
    content_type = request.headers.get("Content-Type", "")
    if "application/json" in content_type and request.body:
        try:
            payload = json.loads(request.body.decode("utf-8"))
        except json.JSONDecodeError:
            return JsonResponse({"error": "invalid_json"}, status=400)
    else:
        payload = request.POST.dict()

    scope = (payload.get("scope") or request.GET.get("scope") or "").strip().lower()
    if not scope or scope not in allowed_scopes:
        return JsonResponse({"error": "invalid_scope"}, status=400)

    incoming = payload.get("payload")
    if isinstance(incoming, str):
        try:
            incoming = json.loads(incoming)
        except Exception:
            return JsonResponse({"error": "invalid_payload"}, status=400)
    if incoming is None:
        incoming = {}
    if not isinstance(incoming, dict):
        return JsonResponse({"error": "invalid_payload"}, status=400)

    replace = _to_bool(payload.get("replace"), False)

    cfg, _ = WorkerConfig.objects.get_or_create(scope=scope, defaults={"payload": {}})
    current = cfg.payload if isinstance(cfg.payload, dict) else {}
    next_payload = incoming if replace else {**current, **incoming}
    next_payload = _sanitize_worker_payload(scope, next_payload)
    cfg.payload = next_payload
    cfg.save(update_fields=["payload", "updated_at"])
    return JsonResponse(_serialize_worker_config(cfg))


def ingest_security_health(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    perm_error = _require_admin(request)
    if perm_error:
        return perm_error

    snapshot = _ingest_security_snapshot()
    health = _ingest_security_health(snapshot)
    record = _to_bool(request.GET.get("record"), False)
    source = _normalize_audit_source(request.GET.get("source"), default="manual_console")
    audit_payload = None
    if record:
        audit = _create_ingest_security_log(
            request=request,
            snapshot=snapshot,
            health=health,
            source=source,
        )
        audit_payload = _serialize_ingest_security_log(audit)
    return JsonResponse(
        {
            "ok": health.get("overall") != "fail",
            "overall": health.get("overall"),
            "summary": {
                "pass_count": int(health.get("pass_count") or 0),
                "warn_count": int(health.get("warn_count") or 0),
                "fail_count": int(health.get("fail_count") or 0),
                "generated_at": health.get("generated_at"),
            },
            "snapshot": snapshot,
            "checks": health.get("checks") or [],
            "audit": audit_payload,
        }
    )


def ingest_security_health_history(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    perm_error = _require_admin(request)
    if perm_error:
        return perm_error

    limit = _clamp_int(request.GET.get("limit"), 20, 1, 50)
    offset = _clamp_int(request.GET.get("offset"), 0, 0, 100000)
    include_checks = _to_bool(request.GET.get("include_checks"), False)
    status_filter = str(request.GET.get("status") or "all").strip().lower()
    if status_filter not in {"all", "pass", "warn", "fail"}:
        return JsonResponse({"error": "invalid_status"}, status=400)

    queryset = IngestSecurityCheckLog.objects.select_related("triggered_by")
    if status_filter != "all":
        queryset = queryset.filter(overall=status_filter)
    queryset = queryset.order_by("-created_at", "-id")
    total = int(queryset.count())
    items = list(queryset[offset : offset + limit])
    next_offset = offset + len(items)
    has_more = next_offset < total

    return JsonResponse(
        {
            "items": [
                _serialize_ingest_security_log(item, include_checks=include_checks)
                for item in items
            ],
            "count": len(items),
            "total": total,
            "offset": offset,
            "limit": limit,
            "next_offset": next_offset,
            "has_more": has_more,
            "status": status_filter,
        }
    )


def feedback_stats(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    scope = (request.GET.get("scope") or "all").strip().lower()
    if scope not in {"all", *EVENT_SCOPE_TYPES.keys()}:
        return JsonResponse({"error": "invalid_scope"}, status=400)

    device_id = (request.GET.get("device_id") or "").strip()
    window = (request.GET.get("window") or "24h").strip().lower()
    start_dt = _parse_range_value(request.GET.get("start"), end=False) or _feedback_window_start(window)
    end_dt = _parse_range_value(request.GET.get("end"), end=True) or timezone.now()
    if end_dt < start_dt:
        return JsonResponse({"error": "invalid_range"}, status=400)

    min_count = _to_int(request.GET.get("min_count"), 8)
    min_count = max(1, min(min_count, 1000))

    items, summary = _build_feedback_items(
        scope=scope,
        start_dt=start_dt,
        end_dt=end_dt,
        device_id=device_id,
        min_count=min_count,
    )
    recommendation_count = sum(1 for row in items if row.get("recommendation"))
    return JsonResponse(
        {
            "scope": scope,
            "window": window,
            "start": start_dt,
            "end": end_dt,
            "device_id": device_id or None,
            "min_count": min_count,
            "summary": summary,
            "recommendation_count": recommendation_count,
            "items": items,
        }
    )


def worker_config_apply_feedback(request):
    if request.method not in {"POST", "PUT", "PATCH"}:
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    perm_error = _require_admin(request)
    if perm_error:
        return perm_error

    payload = {}
    content_type = request.headers.get("Content-Type", "")
    if "application/json" in content_type and request.body:
        try:
            payload = json.loads(request.body.decode("utf-8"))
        except json.JSONDecodeError:
            return JsonResponse({"error": "invalid_json"}, status=400)
    else:
        payload = request.POST.dict()

    scope = (payload.get("scope") or "all").strip().lower()
    if scope not in {"all", *EVENT_SCOPE_TYPES.keys()}:
        return JsonResponse({"error": "invalid_scope"}, status=400)

    device_id = (payload.get("device_id") or "").strip()
    window = (payload.get("window") or "24h").strip().lower()
    start_dt = _parse_range_value(payload.get("start"), end=False) or _feedback_window_start(window)
    end_dt = _parse_range_value(payload.get("end"), end=True) or timezone.now()
    if end_dt < start_dt:
        return JsonResponse({"error": "invalid_range"}, status=400)

    min_count = _to_int(payload.get("min_count"), 8)
    min_count = max(1, min(min_count, 1000))
    dry_run = _to_bool(payload.get("dry_run"), False)

    items, summary = _build_feedback_items(
        scope=scope,
        start_dt=start_dt,
        end_dt=end_dt,
        device_id=device_id,
        min_count=min_count,
    )

    env_cfg = _get_env_config()
    touched_scopes = {}
    applied = []
    skipped = []

    for row in items:
        rec = row.get("recommendation") or {}
        if not rec:
            continue
        rec_scope = rec["scope"]
        key = rec["key"]
        current_value = float(rec["current_value"])
        suggested_value = float(rec["suggested_value"])
        if abs(suggested_value - current_value) < 0.0001:
            continue

        if dry_run:
            applied.append(
                {
                    "event_type": row["event_type"],
                    "scope": rec_scope,
                    "key": key,
                    "old": current_value,
                    "new": suggested_value,
                    "reason": rec.get("reason") or "",
                    "dry_run": True,
                }
            )
            continue

        if rec_scope == "environment" and hasattr(env_cfg, key):
            old_val = float(getattr(env_cfg, key))
            setattr(env_cfg, key, suggested_value)
            applied.append(
                {
                    "event_type": row["event_type"],
                    "scope": rec_scope,
                    "key": key,
                    "old": round(old_val, 4),
                    "new": round(suggested_value, 4),
                    "reason": rec.get("reason") or "",
                    "source": "EnvConfig",
                }
            )
            # Keep environment scope payload consistent for observability.
            cfg = touched_scopes.get("environment") or _get_worker_config_record("environment")
            payload_dict = cfg.payload if isinstance(cfg.payload, dict) else {}
            payload_dict[key] = suggested_value
            cfg.payload = payload_dict
            touched_scopes["environment"] = cfg
        elif rec_scope in {"traffic", "personnel"}:
            cfg = touched_scopes.get(rec_scope) or _get_worker_config_record(rec_scope)
            payload_dict = cfg.payload if isinstance(cfg.payload, dict) else {}
            old_val = payload_dict.get(key, current_value)
            payload_dict[key] = suggested_value
            cfg.payload = payload_dict
            touched_scopes[rec_scope] = cfg
            applied.append(
                {
                    "event_type": row["event_type"],
                    "scope": rec_scope,
                    "key": key,
                    "old": round(float(old_val), 4),
                    "new": round(suggested_value, 4),
                    "reason": rec.get("reason") or "",
                    "source": "WorkerConfig",
                }
            )
        else:
            skipped.append(
                {
                    "event_type": row["event_type"],
                    "scope": rec_scope,
                    "key": key,
                    "reason": "target_not_supported",
                }
            )

    if not dry_run:
        if any(item.get("source") == "EnvConfig" for item in applied):
            env_cfg.save(update_fields=["fire_conf", "smoke_conf", "updated_at"])
        for cfg in touched_scopes.values():
            cfg.save(update_fields=["payload", "updated_at"])

    return JsonResponse(
        {
            "ok": True,
            "dry_run": dry_run,
            "scope": scope,
            "window": window,
            "start": start_dt,
            "end": end_dt,
            "device_id": device_id or None,
            "min_count": min_count,
            "summary": summary,
            "applied_count": len(applied),
            "skipped_count": len(skipped),
            "applied": applied,
            "skipped": skipped,
        }
    )


@csrf_exempt
def temperature_ingest(request):
    if request.method != "POST":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    auth_error, auth_ctx = _resolve_ingest_auth(
        request,
        "temperature",
        allow_session=True,
        force_auth=True,
    )
    if auth_error:
        return auth_error
    auth_mode = str((auth_ctx or {}).get("auth_mode") or "none")

    payload = {}
    content_type = request.headers.get("Content-Type", "")
    if "application/json" in content_type and request.body:
        try:
            payload = json.loads(request.body.decode("utf-8"))
        except json.JSONDecodeError:
            return JsonResponse({"error": "invalid_json"}, status=400)
    else:
        payload = request.POST.dict()

    device_id = str(payload.get("device_id") or "").strip()
    if not device_id:
        return JsonResponse({"error": "device_id_required"}, status=400)

    temp_raw = payload.get("temperature_c", payload.get("temperature"))
    try:
        temperature_c = float(temp_raw)
    except (TypeError, ValueError):
        return JsonResponse({"error": "temperature_required"}, status=400)

    source = str(payload.get("source") or "api").strip().lower()
    if source not in {"real", "mock", "api"}:
        source = "api"

    extra = payload.get("extra")
    if isinstance(extra, str):
        try:
            extra = json.loads(extra)
        except Exception:
            extra = {}
    if not isinstance(extra, dict):
        extra = {}

    report_event = _to_bool(payload.get("report_event"), True)
    snapshot_base64 = payload.get("snapshot_base64")

    device = Device.objects.filter(device_id=device_id).first()
    if not device:
        auto_create = settings.DEBUG or _to_bool(os.getenv("AUTO_CREATE_DEVICE"), False)
        if auto_create:
            region, _ = Region.objects.get_or_create(
                code="default",
                defaults={"name": "Default"},
            )
            police_type, _ = PoliceType.objects.get_or_create(
                code="default",
                defaults={"name": "Default"},
            )
            device = Device.objects.create(
                name=device_id,
                device_id=device_id,
                region=region,
                police_type=police_type,
                status="online",
            )

    reading = TemperatureReading.objects.create(
        device=device,
        camera_device_id=device_id,
        temperature_c=temperature_c,
        source=source,
        extra=extra or None,
    )

    cfg = _get_env_config()
    exceeded = bool(cfg.temp_enabled and temperature_c >= float(cfg.temp_threshold_c))
    event = None
    if exceeded and report_event and device:
        event_extra = {
            "temperature_c": round(temperature_c, 2),
            "threshold_c": float(cfg.temp_threshold_c),
            "reading_id": reading.id,
            "source": source,
        }
        event_extra.update(extra or {})
        event = Event.objects.create(
            device=device,
            event_type="temperature",
            level=_auto_level("temperature", 0.8),
            confidence=0.8,
            object_label=f"{temperature_c:.1f}C",
            object_confidence=0.8,
            extra=event_extra,
        )

        if snapshot_base64:
            try:
                raw = snapshot_base64
                if "," in raw:
                    raw = raw.split(",", 1)[1]
                image_data = base64.b64decode(raw)
                filename = f"{device.device_id}_{int(timezone.now().timestamp())}_temp.jpg"
                event.snapshot_file.save(filename, ContentFile(image_data), save=True)
                if not event.snapshot_url:
                    try:
                        event.snapshot_url = event.snapshot_file.url
                        event.save(update_fields=["snapshot_url"])
                    except Exception:
                        pass
            except Exception:
                pass

    return JsonResponse(
        {
            "ok": True,
            "reading_id": reading.id,
            "device_id": reading.camera_device_id,
            "temperature_c": reading.temperature_c,
            "source": reading.source,
            "created_at": reading.created_at,
            "threshold_c": cfg.temp_threshold_c,
            "temp_enabled": cfg.temp_enabled,
            "exceeded": exceeded,
            "event_id": event.id if event else None,
            "auth_mode": auth_mode,
        }
    )


def temperature_latest(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    device_id = (request.GET.get("device_id") or "").strip()
    try:
        limit = int(request.GET.get("limit") or 20)
    except (TypeError, ValueError):
        limit = 20
    limit = max(1, min(limit, 200))

    qs = (
        TemperatureReading.objects.select_related("device", "device__region", "device__police_type")
        .order_by("-created_at")
    )
    if device_id:
        rows = list(qs.filter(camera_device_id=device_id)[:limit])
    else:
        rows = []
        seen = set()
        for row in qs[: max(limit * 20, 200)]:
            if row.camera_device_id in seen:
                continue
            seen.add(row.camera_device_id)
            rows.append(row)
            if len(rows) >= limit:
                break

    items = []
    for row in rows:
        device = row.device
        items.append(
            {
                "id": row.id,
                "device_id": row.camera_device_id,
                "device_name": device.name if device else None,
                "region_name": device.region.name if device and device.region else None,
                "police_type_name": device.police_type.name if device and device.police_type else None,
                "temperature_c": row.temperature_c,
                "source": row.source,
                "extra": row.extra or {},
                "created_at": row.created_at,
            }
        )

    cfg = _get_env_config()
    return JsonResponse(
        {
            "items": items,
            "count": len(items),
            "device_id": device_id or None,
            "threshold_c": cfg.temp_threshold_c,
            "temp_enabled": cfg.temp_enabled,
        }
    )


def _payload_dict(request):
    content_type = request.headers.get("Content-Type", "")
    if "application/json" in content_type and request.body:
        try:
            data = json.loads(request.body.decode("utf-8"))
            if isinstance(data, dict):
                return data
            return {}
        except json.JSONDecodeError:
            return None
    return request.POST.dict()


def _to_float_or_none(value):
    if value in (None, "", "null"):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


DRONE_COMMAND_STATUS_TEXT = {
    "dispatched": "已下发",
    "running": "执行中",
    "success": "已完成",
    "failed": "失败",
}


def _drone_command_status_text(status: str) -> str:
    key = str(status or "").strip().lower()
    return DRONE_COMMAND_STATUS_TEXT.get(key, key or "--")


def _serialize_drone_command_state(extra_value):
    extra = extra_value if isinstance(extra_value, dict) else {}
    raw = extra.get("command_state")
    if not isinstance(raw, dict):
        return None
    status = str(raw.get("status") or "").strip().lower()
    if status not in DRONE_COMMAND_STATUS_TEXT:
        return None
    command_state = {
        "command_id": str(raw.get("command_id") or "").strip(),
        "command_type": str(raw.get("command_type") or "").strip() or "unknown",
        "status": status,
        "status_text": _drone_command_status_text(status),
        "message": str(raw.get("message") or "").strip()[:200],
        "issued_at": str(raw.get("issued_at") or "").strip(),
        "updated_at": str(raw.get("updated_at") or "").strip(),
        "updated_by": str(raw.get("updated_by") or "").strip(),
        "reason": str(raw.get("reason") or "").strip()[:120],
    }
    finished_at = str(raw.get("finished_at") or "").strip()
    if finished_at:
        command_state["finished_at"] = finished_at
    detail = raw.get("detail")
    if isinstance(detail, dict):
        command_state["detail"] = detail
    return command_state


def _normalize_drone_command_entry(raw):
    if not isinstance(raw, dict):
        return None
    status = str(raw.get("status") or "").strip().lower()
    if status not in DRONE_COMMAND_STATUS_TEXT:
        return None
    item = {
        "command_id": str(raw.get("command_id") or "").strip(),
        "command_type": str(raw.get("command_type") or "").strip() or "unknown",
        "status": status,
        "status_text": _drone_command_status_text(status),
        "message": str(raw.get("message") or "").strip()[:200],
        "issued_at": str(raw.get("issued_at") or "").strip(),
        "updated_at": str(raw.get("updated_at") or "").strip(),
        "updated_by": str(raw.get("updated_by") or "").strip(),
        "reason": str(raw.get("reason") or "").strip()[:120],
    }
    finished_at = str(raw.get("finished_at") or "").strip()
    if finished_at:
        item["finished_at"] = finished_at
    detail = raw.get("detail")
    if isinstance(detail, dict):
        item["detail"] = detail
    return item


def _serialize_drone_command_history(extra_value, limit: int = 20):
    extra = extra_value if isinstance(extra_value, dict) else {}
    raw_rows = extra.get("command_history")
    if not isinstance(raw_rows, list):
        return []
    out = []
    for row in raw_rows:
        item = _normalize_drone_command_entry(row)
        if item:
            out.append(item)
        if len(out) >= max(1, int(limit)):
            break
    return out


def _command_state_to_storage_item(state):
    item = _normalize_drone_command_entry(state) or {}
    item.pop("status_text", None)
    return item


def _upsert_drone_command_history(extra: dict, command_state, limit: int = 20):
    history = _serialize_drone_command_history(extra, limit=max(20, int(limit) * 3))
    command_id = str((command_state or {}).get("command_id") or "").strip()
    storage_item = _command_state_to_storage_item(command_state)
    if not storage_item:
        extra["command_history"] = [dict(row) for row in history[: max(1, int(limit))]]
        return
    replaced = False
    if command_id:
        for idx, row in enumerate(history):
            if str(row.get("command_id") or "").strip() == command_id:
                history[idx] = _normalize_drone_command_entry(storage_item)
                replaced = True
                break
    if not replaced:
        history.insert(0, _normalize_drone_command_entry(storage_item))
    compact = []
    seen_ids = set()
    for row in history:
        if not row:
            continue
        rid = str(row.get("command_id") or "").strip()
        if rid:
            if rid in seen_ids:
                continue
            seen_ids.add(rid)
        compact.append(_command_state_to_storage_item(row))
        if len(compact) >= max(1, int(limit)):
            break
    extra["command_history"] = compact


def _serialize_drone(drone: DroneDevice, latest: DroneTelemetry | None = None):
    latest_lat = float(latest.latitude) if latest and latest.latitude is not None else None
    latest_lng = float(latest.longitude) if latest and latest.longitude is not None else None
    home_lat = float(drone.home_latitude) if drone.home_latitude is not None else None
    home_lng = float(drone.home_longitude) if drone.home_longitude is not None else None
    extra = drone.extra if isinstance(drone.extra, dict) else {}
    return {
        "id": drone.id,
        "name": drone.name,
        "drone_id": drone.drone_id,
        "status": drone.status,
        "region_id": drone.region_id,
        "region__name": drone.region.name if drone.region else None,
        "stream_url": drone.stream_url,
        "pilot_name": drone.pilot_name,
        "battery_pct": drone.battery_pct,
        "last_seen": drone.last_seen.isoformat() if drone.last_seen else None,
        "home_latitude": home_lat,
        "home_longitude": home_lng,
        "latitude": latest_lat if latest_lat is not None else home_lat,
        "longitude": latest_lng if latest_lng is not None else home_lng,
        "latest_captured_at": latest.captured_at.isoformat() if latest and latest.captured_at else None,
        "command_state": _serialize_drone_command_state(extra),
        "command_history": _serialize_drone_command_history(extra, limit=20),
    }


def _serialize_drone_telemetry_row(row: DroneTelemetry):
    return {
        "id": row.id,
        "latitude": float(row.latitude),
        "longitude": float(row.longitude),
        "altitude_m": row.altitude_m,
        "speed_mps": row.speed_mps,
        "heading_deg": row.heading_deg,
        "battery_pct": row.battery_pct,
        "source": row.source,
        "captured_at": row.captured_at.isoformat() if row.captured_at else None,
    }


def _drone_manage_allowed(user, drone: DroneDevice) -> bool:
    return bool(_is_admin(user) or (user.is_authenticated and drone.created_by_id == user.id))


def _drone_extra_dict(drone: DroneDevice) -> dict:
    return dict(drone.extra) if isinstance(drone.extra, dict) else {}


def _drone_media_test_video_url(file_name: str) -> str:
    safe_name = str(file_name or "").strip()
    if not safe_name:
        return ""
    media_root = Path(getattr(settings, "MEDIA_ROOT", "") or "")
    if not media_root:
        media_root = Path(getattr(settings, "BASE_DIR", ".")) / "media"
    candidate = media_root / "test_videos" / safe_name
    if not candidate.exists():
        return ""
    return f"/media/test_videos/{quote(safe_name)}"


def _drone_local_fire_test_video_url() -> str:
    return _drone_media_test_video_url("无人机火焰测试视频.mp4")


DRONE_SCENARIO_STREAMS = {
    "fire": lambda: str(os.getenv("DRONE_SCENARIO_VIDEO_FIRE") or "").strip()
    or _drone_local_fire_test_video_url()
    or "https://videos.pexels.com/video-files/855196/855196-hd_1920_1080_25fps.mp4",
    "intrusion": lambda: str(os.getenv("DRONE_SCENARIO_VIDEO_INTRUSION") or "").strip()
    or "https://videos.pexels.com/video-files/4252060/4252060-hd_1920_1080_24fps.mp4",
    "traffic": lambda: str(os.getenv("DRONE_SCENARIO_VIDEO_TRAFFIC") or "").strip()
    or "https://videos.pexels.com/video-files/34740192/14726858_1080_1920_30fps.mp4",
}


DRONE_SCENARIO_META = {
    "fire": {
        "label": "火情演练",
        "event_type": "fire",
        "level": 3,
        "object_label": "drone_fire_demo",
        "device_name": "Drone Demo Fire Cam",
    },
    "intrusion": {
        "label": "入侵演练",
        "event_type": "intrusion",
        "level": 3,
        "object_label": "drone_intrusion_demo",
        "device_name": "Drone Demo Intrusion Cam",
    },
    "traffic": {
        "label": "交通演练",
        "event_type": "plate",
        "level": 2,
        "object_label": "drone_traffic_demo",
        "device_name": "Drone Demo Traffic Cam",
    },
}


DRONE_ALERT_EVENT_TYPES = {str(item[0]) for item in getattr(Event, "TYPE_CHOICES", [])}

DRONE_ALERT_KEYWORD_MAP = {
    "fire": {"fire", "flame", "blaze", "火", "火情"},
    "smoke": {"smoke", "fume", "烟", "烟雾"},
    "intrusion": {"intrusion", "person", "human", "trespass", "入侵", "闯入", "人员"},
    "plate": {"plate", "vehicle", "car", "truck", "交通", "车辆", "车牌"},
    "crowd": {"crowd", "people", "聚集", "人群"},
    "fall": {"fall", "摔倒", "跌倒"},
}


def _drone_alert_env_defaults() -> dict:
    return {
        "min_conf": _clamp_float(os.getenv("DRONE_ALERT_MIN_CONF"), 0.01, 0.99, 0.55),
        "min_hits": _clamp_int(os.getenv("DRONE_ALERT_MIN_HITS"), default=2, minimum=1, maximum=12),
        "hit_window_seconds": _clamp_float(
            os.getenv("DRONE_ALERT_HIT_WINDOW_SECONDS"), 1.0, 120.0, 8.0
        ),
        "cooldown_seconds": _clamp_float(
            os.getenv("DRONE_ALERT_COOLDOWN_SECONDS"), 1.0, 3600.0, 45.0
        ),
        "state_ttl_seconds": _clamp_float(
            os.getenv("DRONE_ALERT_STATE_TTL_SECONDS"), 60.0, 86400.0, 7200.0
        ),
        "max_emit_per_ingest": _clamp_int(
            os.getenv("DRONE_ALERT_MAX_EMIT_PER_INGEST"), default=2, minimum=1, maximum=20
        ),
    }


def _sanitize_drone_alert_config(raw: dict, defaults: dict | None = None) -> dict:
    base = dict(defaults or _drone_alert_env_defaults())
    source = raw if isinstance(raw, dict) else {}
    return {
        "min_conf": _clamp_float(source.get("min_conf"), 0.01, 0.99, float(base["min_conf"])),
        "min_hits": _clamp_int(source.get("min_hits"), int(base["min_hits"]), 1, 12),
        "hit_window_seconds": _clamp_float(
            source.get("hit_window_seconds"), 1.0, 120.0, float(base["hit_window_seconds"])
        ),
        "cooldown_seconds": _clamp_float(
            source.get("cooldown_seconds"), 1.0, 3600.0, float(base["cooldown_seconds"])
        ),
        "state_ttl_seconds": _clamp_float(
            source.get("state_ttl_seconds"), 60.0, 86400.0, float(base["state_ttl_seconds"])
        ),
        "max_emit_per_ingest": _clamp_int(
            source.get("max_emit_per_ingest"), int(base["max_emit_per_ingest"]), 1, 20
        ),
    }


def _drone_alert_config() -> dict:
    defaults = _drone_alert_env_defaults()
    cfg = WorkerConfig.objects.filter(scope="platform").only("payload").first()
    payload = cfg.payload if cfg and isinstance(cfg.payload, dict) else {}
    ui_raw = payload.get("drone_alert_config") if isinstance(payload.get("drone_alert_config"), dict) else {}
    return _sanitize_drone_alert_config(ui_raw, defaults=defaults)


def _drone_parse_datetime(value):
    text = str(value or "").strip()
    if not text:
        return None
    dt = parse_datetime(text)
    if not dt:
        return None
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt)
    return dt


def _save_event_snapshot_base64(event: Event, snapshot_base64) -> bool:
    raw = str(snapshot_base64 or "").strip()
    if not raw or not event:
        return False
    try:
        if "," in raw:
            raw = raw.split(",", 1)[1]
        image_data = base64.b64decode(raw)
        filename = f"{event.device.device_id}_{int(timezone.now().timestamp())}_{event.id}.jpg"
        event.snapshot_file.save(filename, ContentFile(image_data), save=True)
        if not event.snapshot_url:
            try:
                event.snapshot_url = event.snapshot_file.url
                event.save(update_fields=["snapshot_url"])
            except Exception:
                pass
        return True
    except Exception:
        return False


def _drone_guess_event_type(text: str) -> str:
    token = str(text or "").strip().lower()
    if not token:
        return "other"
    if token in DRONE_ALERT_EVENT_TYPES:
        return token
    for event_type, keywords in DRONE_ALERT_KEYWORD_MAP.items():
        if any(keyword in token for keyword in keywords):
            return event_type
    return "other"


def _drone_default_level(event_type: str) -> int:
    event_key = str(event_type or "").strip().lower()
    if event_key in {"fire", "smoke", "intrusion", "fall"}:
        return 3
    if event_key in {"plate", "speed", "parking", "flow", "crowd", "temperature", "face", "entry", "exit"}:
        return 2
    return 1


def _drone_normalize_bbox(raw):
    if isinstance(raw, (list, tuple)) and len(raw) >= 4:
        x1 = _to_float_or_none(raw[0])
        y1 = _to_float_or_none(raw[1])
        x2 = _to_float_or_none(raw[2])
        y2 = _to_float_or_none(raw[3])
        if None not in {x1, y1, x2, y2}:
            return {"x1": float(x1), "y1": float(y1), "x2": float(x2), "y2": float(y2)}
        return None
    if not isinstance(raw, dict):
        return None
    x = _to_float_or_none(raw.get("x"))
    y = _to_float_or_none(raw.get("y"))
    w = _to_float_or_none(raw.get("w"))
    h = _to_float_or_none(raw.get("h"))
    if None not in {x, y, w, h}:
        return {"x1": float(x), "y1": float(y), "x2": float(x + w), "y2": float(y + h)}
    x1 = _to_float_or_none(raw.get("x1"))
    y1 = _to_float_or_none(raw.get("y1"))
    x2 = _to_float_or_none(raw.get("x2"))
    y2 = _to_float_or_none(raw.get("y2"))
    if None not in {x1, y1, x2, y2}:
        return {"x1": float(x1), "y1": float(y1), "x2": float(x2), "y2": float(y2)}
    left = _to_float_or_none(raw.get("left"))
    top = _to_float_or_none(raw.get("top"))
    right = _to_float_or_none(raw.get("right"))
    bottom = _to_float_or_none(raw.get("bottom"))
    if None not in {left, top, right, bottom}:
        return {"x1": float(left), "y1": float(top), "x2": float(right), "y2": float(bottom)}
    return None


def _drone_normalize_detection_item(raw):
    if isinstance(raw, str):
        raw = {"label": raw, "confidence": 1.0}
    if not isinstance(raw, dict):
        return None
    confidence = _to_float_or_none(
        raw.get("confidence")
        if raw.get("confidence") is not None
        else raw.get("score")
        if raw.get("score") is not None
        else raw.get("prob")
    )
    if confidence is None:
        confidence = 0.0
    confidence = max(0.0, min(1.0, float(confidence)))

    event_type_raw = str(
        raw.get("event_type")
        or raw.get("event")
        or raw.get("type")
        or raw.get("class_name")
        or raw.get("label")
        or ""
    ).strip()
    event_type = _drone_guess_event_type(event_type_raw)
    if event_type not in DRONE_ALERT_EVENT_TYPES:
        event_type = "other"

    object_label = str(raw.get("object_label") or raw.get("label") or event_type).strip()[:64]
    if not object_label:
        object_label = event_type

    level_raw = raw.get("level")
    try:
        level = int(level_raw)
    except (TypeError, ValueError):
        level = _drone_default_level(event_type)
    if level not in {1, 2, 3}:
        level = _drone_default_level(event_type)

    return {
        "event_type": event_type,
        "level": level,
        "object_label": object_label,
        "confidence": confidence,
        "track_id": str(raw.get("track_id") or raw.get("id") or raw.get("target_id") or "").strip()[:64],
        "bbox": _drone_normalize_bbox(raw.get("bbox")),
        "raw_label": str(raw.get("label") or raw.get("class_name") or "").strip()[:64],
    }


def _drone_extract_detection_candidates(payload: dict) -> list[dict]:
    extra = payload.get("extra") if isinstance(payload.get("extra"), dict) else {}
    raw_rows = []
    for key in ("detections", "objects", "alerts"):
        rows = payload.get(key)
        if isinstance(rows, list):
            raw_rows.extend(rows)
        rows2 = extra.get(key)
        if isinstance(rows2, list):
            raw_rows.extend(rows2)

    if payload.get("event_type") or payload.get("event"):
        raw_rows.append(
            {
                "event_type": payload.get("event_type") or payload.get("event"),
                "confidence": payload.get("confidence"),
                "label": payload.get("object_label"),
                "track_id": payload.get("track_id"),
            }
        )
    if extra.get("event_type") or extra.get("event"):
        raw_rows.append(
            {
                "event_type": extra.get("event_type") or extra.get("event"),
                "confidence": extra.get("confidence"),
                "label": extra.get("object_label"),
                "track_id": extra.get("track_id"),
            }
        )

    dedupe = {}
    for raw in raw_rows[:80]:
        item = _drone_normalize_detection_item(raw)
        if not item:
            continue
        label_key = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(item.get("object_label") or "").lower())[:40]
        track_key = str(item.get("track_id") or "").strip().lower()
        key = f"{item.get('event_type')}|{track_key}|{label_key}"
        prev = dedupe.get(key)
        if (not prev) or (float(item.get("confidence") or 0.0) > float(prev.get("confidence") or 0.0)):
            dedupe[key] = item
    return list(dedupe.values())


def _drone_detection_state_key(item: dict) -> str:
    label_key = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(item.get("object_label") or "").lower())[:40]
    track_key = str(item.get("track_id") or "").strip().lower()
    return f"{item.get('event_type')}|{track_key}|{label_key}"


def _drone_alert_device(drone: DroneDevice, latest: DroneTelemetry | None = None):
    region, police = _drone_demo_region_and_police(drone)
    lat = None
    lng = None
    if latest and latest.latitude is not None and latest.longitude is not None:
        lat = float(latest.latitude)
        lng = float(latest.longitude)
    elif drone.home_latitude is not None and drone.home_longitude is not None:
        lat = float(drone.home_latitude)
        lng = float(drone.home_longitude)
    defaults = {
        "name": f"无人机视角-{drone.name}",
        "region": region,
        "police_type": police,
        "status": "online",
        "stream_url": str(drone.stream_url or "").strip(),
        "latitude": lat,
        "longitude": lng,
        "created_by": drone.created_by,
        "last_seen": latest.captured_at if latest and latest.captured_at else timezone.now(),
    }
    device, _ = Device.objects.update_or_create(
        device_id=f"DRN-AUTO-{drone.id:04d}",
        defaults=defaults,
    )
    return device


def _drone_auto_alert_from_telemetry(drone: DroneDevice, telemetry: DroneTelemetry, payload: dict) -> dict:
    config = _drone_alert_config()
    candidates = _drone_extract_detection_candidates(payload)
    now_dt = telemetry.captured_at or timezone.now()
    created_event_ids = []
    min_conf = float(config["min_conf"])
    min_hits_required = int(config["min_hits"])
    cooldown_seconds = float(config["cooldown_seconds"])
    max_emit_per_ingest = int(config["max_emit_per_ingest"])

    blocked_conf = 0
    passed_conf = 0
    blocked_hits = 0
    blocked_cooldown = 0
    blocked_capacity = 0
    max_hits_seen = 0
    next_emit_in_seconds = None

    if not candidates:
        return {
            "created": 0,
            "event_ids": [],
            "detections": 0,
            "summary": {
                "reason": "no_candidates",
                "min_conf": min_conf,
                "min_hits": min_hits_required,
                "cooldown_seconds": cooldown_seconds,
                "max_emit_per_ingest": max_emit_per_ingest,
                "candidates_total": 0,
                "candidates_pass_conf": 0,
                "blocked_conf": 0,
                "blocked_hits": 0,
                "blocked_cooldown": 0,
                "blocked_capacity": 0,
                "max_hits_seen": 0,
                "next_emit_in_seconds": 0.0,
            },
        }

    extra = _drone_extra_dict(drone)
    state = extra.get("auto_alert_state") if isinstance(extra.get("auto_alert_state"), dict) else {}
    records = state.get("records") if isinstance(state.get("records"), dict) else {}
    if not isinstance(records, dict):
        records = {}
    payload_extra = payload.get("extra") if isinstance(payload.get("extra"), dict) else {}
    snapshot_base64 = payload.get("snapshot_base64") or payload_extra.get("snapshot_base64")
    behavior_label_map = {
        "fire": "火情检测",
        "smoke": "烟雾检测",
        "intrusion": "区域入侵",
        "plate": "交通识别",
        "fall": "异常倒地",
    }

    active_keys = set()
    alert_device = None
    for item in candidates:
        confidence = float(item.get("confidence") or 0.0)
        if confidence < min_conf:
            blocked_conf += 1
            continue
        passed_conf += 1
        state_key = _drone_detection_state_key(item)
        active_keys.add(state_key)
        prev = records.get(state_key) if isinstance(records.get(state_key), dict) else {}
        prev_last_seen = _drone_parse_datetime(prev.get("last_seen"))
        prev_first_seen = _drone_parse_datetime(prev.get("first_seen"))
        prev_last_emit = _drone_parse_datetime(prev.get("last_emit"))
        prev_hits = int(prev.get("hits") or 0)

        if prev_last_seen and (now_dt - prev_last_seen).total_seconds() <= float(config["hit_window_seconds"]):
            hits = prev_hits + 1
            first_seen = prev_first_seen or now_dt
        else:
            hits = 1
            first_seen = now_dt

        max_hits_seen = max(max_hits_seen, hits)

        cooldown_remaining = 0.0
        can_emit = (not prev_last_emit) or (
            (now_dt - prev_last_emit).total_seconds() >= cooldown_seconds
        )
        if prev_last_emit and not can_emit:
            elapsed = (now_dt - prev_last_emit).total_seconds()
            cooldown_remaining = max(0.0, cooldown_seconds - max(0.0, elapsed))

        emitted = False
        if (
            hits >= min_hits_required
            and can_emit
            and len(created_event_ids) < max_emit_per_ingest
        ):
            if alert_device is None:
                alert_device = _drone_alert_device(drone, telemetry)
            event_type = str(item.get("event_type") or "other")
            object_label = str(item.get("object_label") or "")[:64]
            track_id = str(item.get("track_id") or "").strip()[:64]
            behavior_label = behavior_label_map.get(event_type, "无人机识别")
            identity_id = track_id or object_label or event_type
            event = Event.objects.create(
                device=alert_device,
                event_type=event_type,
                level=int(item.get("level") or 1),
                confidence=round(confidence, 3),
                object_label=object_label,
                object_confidence=round(confidence, 3),
                behavior_label=behavior_label,
                behavior_confidence=round(confidence, 3),
                extra={
                    "drone_auto_alert": True,
                    "drone_id": drone.drone_id,
                    "drone_name": drone.name,
                    "telemetry_id": telemetry.id,
                    "track_id": track_id,
                    "identity_id": identity_id,
                    "fused_score": round(confidence, 3),
                    "raw_label": item.get("raw_label") or "",
                    "bbox": item.get("bbox"),
                    "stability_hits": hits,
                    "stability_window_seconds": float(config["hit_window_seconds"]),
                    "cooldown_seconds": float(config["cooldown_seconds"]),
                },
            )
            Event.objects.filter(id=event.id).update(occurred_at=now_dt)
            _save_event_snapshot_base64(event, snapshot_base64)
            created_event_ids.append(event.id)
            emitted = True
        else:
            if hits < min_hits_required:
                blocked_hits += 1
            elif not can_emit:
                blocked_cooldown += 1
                if next_emit_in_seconds is None or cooldown_remaining < next_emit_in_seconds:
                    next_emit_in_seconds = cooldown_remaining
            elif len(created_event_ids) >= max_emit_per_ingest:
                blocked_capacity += 1

        records[state_key] = {
            "hits": 0 if emitted else hits,
            "first_seen": first_seen.isoformat() if first_seen else "",
            "last_seen": now_dt.isoformat(),
            "last_emit": now_dt.isoformat() if emitted else prev.get("last_emit"),
            "event_type": str(item.get("event_type") or "other"),
            "object_label": str(item.get("object_label") or "")[:64],
            "last_confidence": round(confidence, 4),
        }

    for key in list(records.keys()):
        row = records.get(key)
        if not isinstance(row, dict):
            records.pop(key, None)
            continue
        last_seen = _drone_parse_datetime(row.get("last_seen"))
        last_emit = _drone_parse_datetime(row.get("last_emit"))
        if not last_seen:
            records.pop(key, None)
            continue
        age = (now_dt - last_seen).total_seconds()
        if key not in active_keys and age > float(config["hit_window_seconds"]) * 2:
            row["hits"] = 0
        if age > float(config["state_ttl_seconds"]):
            if (not last_emit) or ((now_dt - last_emit).total_seconds() > float(config["state_ttl_seconds"])):
                records.pop(key, None)

    state["records"] = records
    state["updated_at"] = now_dt.isoformat()
    state["last_created_event_ids"] = created_event_ids[:20]
    extra["auto_alert_state"] = state
    drone.extra = extra
    drone.save(update_fields=["extra", "updated_at"])

    if created_event_ids:
        reason = "created"
    elif not candidates:
        reason = "no_candidates"
    elif passed_conf <= 0:
        reason = "below_confidence"
    elif blocked_hits > 0:
        reason = "need_more_hits"
    elif blocked_cooldown > 0:
        reason = "cooldown"
    elif blocked_capacity > 0:
        reason = "max_emit_limited"
    else:
        reason = "no_emit"

    return {
        "created": len(created_event_ids),
        "event_ids": created_event_ids,
        "detections": len(candidates),
        "summary": {
            "reason": reason,
            "min_conf": min_conf,
            "min_hits": min_hits_required,
            "cooldown_seconds": cooldown_seconds,
            "max_emit_per_ingest": max_emit_per_ingest,
            "candidates_total": len(candidates),
            "candidates_pass_conf": passed_conf,
            "blocked_conf": blocked_conf,
            "blocked_hits": blocked_hits,
            "blocked_cooldown": blocked_cooldown,
            "blocked_capacity": blocked_capacity,
            "max_hits_seen": max_hits_seen,
            "next_emit_in_seconds": round(float(next_emit_in_seconds or 0.0), 2),
        },
    }


def _drone_anchor_latlng(drone: DroneDevice) -> tuple[float, float]:
    latest = (
        DroneTelemetry.objects.filter(drone=drone)
        .order_by("-captured_at", "-id")
        .values("latitude", "longitude")
        .first()
    )
    base_lat = float(latest["latitude"]) if latest and latest.get("latitude") is not None else None
    base_lng = float(latest["longitude"]) if latest and latest.get("longitude") is not None else None
    if base_lat is None and drone.home_latitude is not None:
        base_lat = float(drone.home_latitude)
    if base_lng is None and drone.home_longitude is not None:
        base_lng = float(drone.home_longitude)
    if base_lat is None or base_lng is None:
        base_lat = 39.90923
        base_lng = 116.397428
    return float(base_lat), float(base_lng)


def _drone_demo_region_and_police(drone: DroneDevice):
    region = drone.region
    if not region:
        region = Region.objects.order_by("id").first()
    if not region:
        region, _ = Region.objects.get_or_create(code="R-DRONE-DEMO", defaults={"name": "无人机演练辖区"})

    police = PoliceType.objects.order_by("id").first()
    if not police:
        police, _ = PoliceType.objects.get_or_create(
            code="P-DRONE-DEMO",
            defaults={"name": "无人机演练警种"},
        )
    return region, police


def _sanitize_waypoints(raw, limit: int = 300):
    rows = raw if isinstance(raw, list) else []
    out = []
    for item in rows[: max(0, int(limit))]:
        if not isinstance(item, dict):
            continue
        lat = _to_float_or_none(item.get("latitude"))
        lng = _to_float_or_none(item.get("longitude"))
        if lat is None or lng is None:
            continue
        if abs(lat) > 90 or abs(lng) > 180:
            continue
        altitude = _to_float_or_none(item.get("altitude_m"))
        waypoint = {
            "latitude": round(float(lat), 7),
            "longitude": round(float(lng), 7),
        }
        if altitude is not None:
            waypoint["altitude_m"] = round(float(altitude), 2)
        out.append(waypoint)
    return out


def _sanitize_no_fly_zones(raw, zone_limit: int = 40, point_limit: int = 200):
    zones = raw if isinstance(raw, list) else []
    out = []
    for zone in zones[: max(0, int(zone_limit))]:
        if not isinstance(zone, dict):
            continue
        name = str(zone.get("name") or "").strip()[:64]
        points_raw = zone.get("points")
        points = _sanitize_waypoints(points_raw, limit=point_limit)
        if len(points) < 3:
            continue
        out.append(
            {
                "name": name or f"禁飞区{len(out) + 1}",
                "points": [{"latitude": p["latitude"], "longitude": p["longitude"]} for p in points],
            }
        )
    return out


def _serialize_drone_control(drone: DroneDevice):
    extra = _drone_extra_dict(drone)
    waypoints = _sanitize_waypoints(extra.get("mission_waypoints"), limit=600)
    no_fly_zones = _sanitize_no_fly_zones(extra.get("no_fly_zones"), zone_limit=80, point_limit=300)
    speed = _to_float_or_none(extra.get("mission_speed_mps"))
    if speed is not None:
        speed = round(max(0.1, min(60.0, float(speed))), 2)
    return {
        "drone_id": drone.drone_id,
        "mission": {
            "waypoints": waypoints,
            "speed_mps": speed,
        },
        "no_fly_zones": no_fly_zones,
        "rtl": {
            "last_rtl_at": extra.get("last_rtl_at"),
            "last_rtl_by": extra.get("last_rtl_by"),
            "last_rtl_reason": extra.get("last_rtl_reason"),
        },
        "command_state": _serialize_drone_command_state(extra),
        "command_history": _serialize_drone_command_history(extra, limit=20),
        "updated_at": extra.get("control_updated_at") or (drone.updated_at.isoformat() if drone.updated_at else None),
    }


def _drone_ws_group_name(drone: DroneDevice) -> str:
    return f"drone_telemetry_{drone.id}"


def _drone_live_payload(drone: DroneDevice, latest: DroneTelemetry | None = None):
    payload = {
        "drone_id": drone.drone_id,
        "drone": _serialize_drone(drone, latest),
        "latest": None,
        "server_time": timezone.now().isoformat(),
    }
    if latest:
        latest_payload = _serialize_drone_telemetry_row(latest)
        latest_payload["drone_id"] = drone.drone_id
        payload["latest"] = latest_payload
    return payload


def _broadcast_drone_telemetry(drone: DroneDevice, latest: DroneTelemetry | None = None):
    if async_to_sync is None:
        return
    channel_layer = get_channel_layer()
    if not channel_layer:
        return
    payload = _drone_live_payload(drone, latest)
    try:
        async_to_sync(channel_layer.group_send)(
            _drone_ws_group_name(drone),
            {
                "type": "drone.telemetry",
                "payload": payload,
            },
        )
    except Exception:
        return


def _broadcast_drone_state(drone: DroneDevice):
    latest = (
        DroneTelemetry.objects.filter(drone=drone).order_by("-captured_at", "-id").first()
    )
    _broadcast_drone_telemetry(drone, latest)


def drone_alert_config(request):
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    if request.method == "GET":
        return JsonResponse(
            {
                "ok": True,
                "config": _drone_alert_config(),
                "defaults": _drone_alert_env_defaults(),
                "can_save": bool(_is_admin(request.user)),
            }
        )

    if request.method not in {"POST", "PUT", "PATCH"}:
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    perm_error = _require_admin(request)
    if perm_error:
        return perm_error

    payload = _payload_dict(request)
    if payload is None:
        return JsonResponse({"error": "invalid_json"}, status=400)

    incoming = payload.get("config")
    if incoming is None:
        incoming = payload
    if not isinstance(incoming, dict):
        return JsonResponse({"error": "invalid_payload"}, status=400)

    defaults = _drone_alert_env_defaults()
    sanitized = _sanitize_drone_alert_config(incoming, defaults=defaults)
    cfg, _ = WorkerConfig.objects.get_or_create(scope="platform", defaults={"payload": {}})
    current = cfg.payload if isinstance(cfg.payload, dict) else {}
    next_payload = dict(current)
    next_payload["drone_alert_config"] = sanitized
    cfg.payload = _sanitize_worker_payload("platform", next_payload)
    cfg.save(update_fields=["payload", "updated_at"])
    return JsonResponse(
        {
            "ok": True,
            "config": _drone_alert_config(),
            "defaults": _drone_alert_env_defaults(),
            "can_save": bool(_is_admin(request.user)),
        }
    )


def drone_devices(request):
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    if request.method == "GET":
        drones = list(DroneDevice.objects.select_related("region").order_by("name", "id"))
        if not drones:
            return JsonResponse({"items": [], "count": 0})

        drone_ids = [item.id for item in drones]
        latest_map = {}
        latest_rows = DroneTelemetry.objects.filter(drone_id__in=drone_ids).order_by("drone_id", "-captured_at")
        for row in latest_rows:
            if row.drone_id not in latest_map:
                latest_map[row.drone_id] = row

        items = [_serialize_drone(item, latest_map.get(item.id)) for item in drones]
        return JsonResponse({"items": items, "count": len(items)})

    if request.method != "POST":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    payload = _payload_dict(request)
    if payload is None:
        return JsonResponse({"error": "invalid_json"}, status=400)

    name = str(payload.get("name") or "").strip()
    drone_id = str(payload.get("drone_id") or "").strip()
    if not name or not drone_id:
        return JsonResponse({"error": "missing_fields"}, status=400)
    if DroneDevice.objects.filter(drone_id=drone_id).exists():
        return JsonResponse({"error": "drone_id_exists"}, status=400)

    region = None
    region_id = payload.get("region_id")
    if region_id not in (None, "", "null"):
        try:
            region = Region.objects.get(id=int(region_id))
        except (TypeError, ValueError, Region.DoesNotExist):
            return JsonResponse({"error": "invalid_region"}, status=400)

    drone = DroneDevice.objects.create(
        name=name,
        drone_id=drone_id,
        status=str(payload.get("status") or "offline").strip().lower() or "offline",
        region=region,
        stream_url=str(payload.get("stream_url") or "").strip(),
        pilot_name=str(payload.get("pilot_name") or "").strip(),
        home_latitude=_to_float_or_none(payload.get("home_latitude")),
        home_longitude=_to_float_or_none(payload.get("home_longitude")),
        battery_pct=_to_float_or_none(payload.get("battery_pct")),
        created_by=request.user if request.user.is_authenticated else None,
        extra=payload.get("extra") if isinstance(payload.get("extra"), dict) else None,
    )
    return JsonResponse({"ok": True, "id": drone.id, "drone_id": drone.drone_id, "name": drone.name})


def drone_device_detail(request, drone_id: int):
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    try:
        drone = DroneDevice.objects.get(id=drone_id)
    except DroneDevice.DoesNotExist:
        return JsonResponse({"error": "not_found"}, status=404)

    if request.method == "GET":
        latest = (
            DroneTelemetry.objects.filter(drone=drone).order_by("-captured_at", "-id").first()
        )
        return JsonResponse({"item": _serialize_drone(drone, latest)})

    if request.method == "DELETE":
        if not (_is_admin(request.user) or drone.created_by_id == request.user.id):
            return JsonResponse({"error": "forbidden"}, status=403)
        drone.delete()
        return JsonResponse({"ok": True})

    if request.method not in {"PUT", "PATCH"}:
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    if not (_is_admin(request.user) or drone.created_by_id == request.user.id):
        return JsonResponse({"error": "forbidden"}, status=403)

    payload = _payload_dict(request)
    if payload is None:
        return JsonResponse({"error": "invalid_json"}, status=400)

    name = str(payload.get("name") or "").strip()
    new_drone_id = str(payload.get("drone_id") or "").strip()
    if not name or not new_drone_id:
        return JsonResponse({"error": "missing_fields"}, status=400)

    if DroneDevice.objects.filter(drone_id=new_drone_id).exclude(id=drone.id).exists():
        return JsonResponse({"error": "drone_id_exists"}, status=400)

    region = None
    region_id = payload.get("region_id")
    if region_id not in (None, "", "null"):
        try:
            region = Region.objects.get(id=int(region_id))
        except (TypeError, ValueError, Region.DoesNotExist):
            return JsonResponse({"error": "invalid_region"}, status=400)

    status = str(payload.get("status") or drone.status or "offline").strip().lower()
    if status not in {"online", "offline", "fault"}:
        status = "offline"

    drone.name = name
    drone.drone_id = new_drone_id
    drone.status = status
    drone.region = region
    drone.stream_url = str(payload.get("stream_url") or "").strip()
    drone.pilot_name = str(payload.get("pilot_name") or "").strip()
    drone.home_latitude = _to_float_or_none(payload.get("home_latitude"))
    drone.home_longitude = _to_float_or_none(payload.get("home_longitude"))
    drone.battery_pct = _to_float_or_none(payload.get("battery_pct"))
    if isinstance(payload.get("extra"), dict):
        drone.extra = payload.get("extra")
    drone.save()
    return JsonResponse({"ok": True, "item": _serialize_drone(drone)})


@csrf_exempt
def drone_telemetry_ingest(request):
    auth_error, auth_mode = _resolve_drone_ingest_auth(request)
    if auth_error:
        return auth_error

    if request.method != "POST":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    payload = _payload_dict(request)
    if payload is None:
        return JsonResponse({"error": "invalid_json"}, status=400)

    drone_id = str(payload.get("drone_id") or "").strip()
    if not drone_id:
        return JsonResponse({"error": "missing_drone_id"}, status=400)

    try:
        drone = DroneDevice.objects.get(drone_id=drone_id)
    except DroneDevice.DoesNotExist:
        return JsonResponse({"error": "drone_not_found"}, status=404)

    lat = _to_float_or_none(payload.get("latitude"))
    lng = _to_float_or_none(payload.get("longitude"))
    if lat is None or lng is None:
        return JsonResponse({"error": "missing_location"}, status=400)

    captured_at_raw = payload.get("captured_at")
    captured_at = parse_datetime(str(captured_at_raw or "").strip()) if captured_at_raw else None
    if captured_at and timezone.is_naive(captured_at):
        captured_at = timezone.make_aware(captured_at)
    now_dt = timezone.now()
    if not captured_at:
        captured_at = now_dt
    # Guard against client clock skew creating "future events" that do not appear
    # in default linked-alert windows.
    max_future_seconds = _clamp_float(
        getattr(settings, "DRONE_INGEST_MAX_FUTURE_SECONDS", 10),
        0.0,
        3600.0,
        10.0,
    )
    if captured_at > now_dt + timezone.timedelta(seconds=max_future_seconds):
        captured_at = now_dt

    telemetry = DroneTelemetry.objects.create(
        drone=drone,
        latitude=lat,
        longitude=lng,
        altitude_m=_to_float_or_none(payload.get("altitude_m")),
        speed_mps=_to_float_or_none(payload.get("speed_mps")),
        heading_deg=_to_float_or_none(payload.get("heading_deg")),
        battery_pct=_to_float_or_none(payload.get("battery_pct")),
        source=str(payload.get("source") or "sdk").strip().lower() or "sdk",
        extra=payload.get("extra") if isinstance(payload.get("extra"), dict) else None,
        captured_at=captured_at,
    )

    update_fields = ["last_seen", "status"]
    drone.last_seen = captured_at
    drone.status = "online"
    battery = _to_float_or_none(payload.get("battery_pct"))
    if battery is not None:
        drone.battery_pct = battery
        update_fields.append("battery_pct")
    drone.save(update_fields=update_fields)

    auto_alert_result = _drone_auto_alert_from_telemetry(drone, telemetry, payload)

    _broadcast_drone_telemetry(drone, telemetry)

    return JsonResponse(
        {
            "ok": True,
            "telemetry_id": telemetry.id,
            "drone_id": drone.drone_id,
            "captured_at": telemetry.captured_at.isoformat(),
            "auth_mode": auth_mode,
            "auto_alerts_created": int(auto_alert_result.get("created") or 0),
            "auto_alert_event_ids": auto_alert_result.get("event_ids") or [],
            "auto_alert_detections": int(auto_alert_result.get("detections") or 0),
            "auto_alert_summary": auto_alert_result.get("summary") or {},
        }
    )


def drone_telemetry_latest(request):
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    drone_id = str(request.GET.get("drone_id") or "").strip()
    if not drone_id:
        first = DroneDevice.objects.order_by("id").values_list("drone_id", flat=True).first()
        drone_id = str(first or "").strip()
    if not drone_id:
        return JsonResponse({"items": [], "count": 0, "drone_id": None})

    try:
        drone = DroneDevice.objects.select_related("region").get(drone_id=drone_id)
    except DroneDevice.DoesNotExist:
        return JsonResponse({"error": "drone_not_found"}, status=404)

    limit = _clamp_int(request.GET.get("limit"), default=120, minimum=1, maximum=1000)
    rows_desc = list(
        DroneTelemetry.objects.filter(drone=drone).order_by("-captured_at", "-id")[:limit]
    )
    rows = list(reversed(rows_desc))
    items = []
    for row in rows:
        item = _serialize_drone_telemetry_row(row)
        item["drone_id"] = drone.drone_id
        items.append(item)
    latest = rows_desc[0] if rows_desc else None
    return JsonResponse(
        {
            "drone": _serialize_drone(drone, latest),
            "items": items,
            "count": len(items),
            "drone_id": drone.drone_id,
        }
    )


def drone_telemetry_live(request):
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    drone_id = str(request.GET.get("drone_id") or "").strip()
    if not drone_id:
        first = DroneDevice.objects.order_by("id").values_list("drone_id", flat=True).first()
        drone_id = str(first or "").strip()
    if not drone_id:
        return JsonResponse({"error": "missing_drone_id"}, status=400)

    try:
        drone = DroneDevice.objects.select_related("region").get(drone_id=drone_id)
    except DroneDevice.DoesNotExist:
        return JsonResponse({"error": "drone_not_found"}, status=404)

    interval = _to_float_or_none(request.GET.get("interval"))
    if interval is None:
        interval = 2.0
    interval = max(0.5, min(5.0, float(interval)))
    once = _to_bool(request.GET.get("once"), False)

    def _build_payload():
        fresh_drone = (
            DroneDevice.objects.select_related("region").filter(pk=drone.pk).first() or drone
        )
        latest = (
            DroneTelemetry.objects.filter(drone=drone).order_by("-captured_at", "-id").first()
        )
        return _drone_live_payload(fresh_drone, latest)

    def _event_stream():
        last_signature = None
        sent_initial = False
        while True:
            payload = _build_payload()
            latest = payload.get("latest") or {}
            signature = f"{payload.get('drone', {}).get('status')}::{latest.get('id')}::{latest.get('captured_at')}"
            if (not sent_initial) or (signature != last_signature):
                sent_initial = True
                last_signature = signature
                data = json.dumps(payload, ensure_ascii=False)
                yield f"event: telemetry\ndata: {data}\n\n"
            else:
                yield "event: ping\ndata: {}\n\n"
            if once:
                break
            time.sleep(interval)

    response = StreamingHttpResponse(_event_stream(), content_type="text/event-stream; charset=utf-8")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    response["Connection"] = "keep-alive"
    return response


def _haversine_m(lat1, lon1, lat2, lon2):
    rad = math.pi / 180.0
    dlat = (lat2 - lat1) * rad
    dlon = (lon2 - lon1) * rad
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(lat1 * rad) * math.cos(lat2 * rad) * (math.sin(dlon / 2) ** 2)
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(max(1e-12, 1 - a)))
    return 6371000.0 * c


def drone_linked_alerts(request):
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    drone_id = str(request.GET.get("drone_id") or "").strip()
    if not drone_id:
        return JsonResponse({"error": "missing_drone_id"}, status=400)
    try:
        drone = DroneDevice.objects.select_related("region").get(drone_id=drone_id)
    except DroneDevice.DoesNotExist:
        return JsonResponse({"error": "drone_not_found"}, status=404)

    latest = (
        DroneTelemetry.objects.filter(drone=drone).order_by("-captured_at", "-id").first()
    )
    base_lat = float(latest.latitude) if latest and latest.latitude is not None else None
    base_lng = float(latest.longitude) if latest and latest.longitude is not None else None
    if base_lat is None and drone.home_latitude is not None:
        base_lat = float(drone.home_latitude)
    if base_lng is None and drone.home_longitude is not None:
        base_lng = float(drone.home_longitude)
    if base_lat is None or base_lng is None:
        return JsonResponse({"items": [], "count": 0, "message": "missing_drone_location"})

    limit = _clamp_int(request.GET.get("limit"), default=12, minimum=1, maximum=100)
    radius_m = max(100.0, min(10000.0, _to_float_or_none(request.GET.get("radius_m")) or 2500.0))
    now = timezone.now()
    start_dt = _parse_range_value(request.GET.get("start"), end=False) or (now - timezone.timedelta(hours=24))
    # Allow a small future skew tolerance so slightly skewed client clocks
    # don't hide newly created auto alerts.
    end_dt = _parse_range_value(request.GET.get("end"), end=True) or (
        now + timezone.timedelta(seconds=120)
    )

    qs = (
        Event.objects.select_related("device", "device__region")
        .filter(occurred_at__gte=start_dt, occurred_at__lte=end_dt)
        .exclude(device__latitude__isnull=True)
        .exclude(device__longitude__isnull=True)
        .order_by("-occurred_at")
    )
    scope = str(request.GET.get("scope") or "").strip().lower()
    if scope in EVENT_SCOPE_TYPES:
        qs = qs.filter(event_type__in=EVENT_SCOPE_TYPES[scope])

    items = []
    for event in qs[:1000]:
        d_lat = float(event.device.latitude)
        d_lng = float(event.device.longitude)
        distance_m = _haversine_m(base_lat, base_lng, d_lat, d_lng)
        if distance_m > radius_m:
            continue
        items.append(
            {
                "event_id": event.id,
                "event_type": event.event_type,
                "level": event.level,
                "occurred_at": event.occurred_at.isoformat() if event.occurred_at else "",
                "acknowledged": bool(event.acknowledged),
                "is_false_alarm": bool(event.is_false_alarm),
                "handled_at": event.handled_at.isoformat() if event.handled_at else "",
                "object_label": event.object_label or "",
                "device_id": event.device.device_id if event.device else "",
                "device_name": event.device.name if event.device else "",
                "device_latitude": d_lat,
                "device_longitude": d_lng,
                "region_name": event.device.region.name if event.device and event.device.region else "",
                "distance_m": round(distance_m, 1),
            }
        )
    # Stable multi-key sort (latest-first):
    # 1) occurred_at desc, 2) level desc, 3) distance asc
    # This keeps freshly generated alerts visible after cooldown ends.
    items.sort(key=lambda item: float(item.get("distance_m") or 999999))
    items.sort(key=lambda item: int(item.get("level") or 1), reverse=True)
    items.sort(key=lambda item: str(item.get("occurred_at") or ""), reverse=True)
    items = items[:limit]
    return JsonResponse(
        {
            "items": items,
            "count": len(items),
            "drone_id": drone.drone_id,
            "anchor": {"latitude": base_lat, "longitude": base_lng},
            "radius_m": radius_m,
            "window": {"start": start_dt.isoformat(), "end": end_dt.isoformat()},
        }
    )


def drone_control(request):
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    if request.method not in {"GET", "PUT", "PATCH", "POST"}:
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    payload = {}
    if request.method in {"PUT", "PATCH", "POST"}:
        payload = _payload_dict(request)
        if payload is None:
            return JsonResponse({"error": "invalid_json"}, status=400)
    drone_id = str(
        request.GET.get("drone_id")
        or payload.get("drone_id")
        or ""
    ).strip()
    if not drone_id:
        return JsonResponse({"error": "missing_drone_id"}, status=400)

    try:
        drone = DroneDevice.objects.get(drone_id=drone_id)
    except DroneDevice.DoesNotExist:
        return JsonResponse({"error": "drone_not_found"}, status=404)

    if request.method == "GET":
        return JsonResponse({"ok": True, "item": _serialize_drone_control(drone)})

    if not _drone_manage_allowed(request.user, drone):
        return JsonResponse({"error": "forbidden"}, status=403)

    extra = _drone_extra_dict(drone)
    changed = False

    if "mission" in payload and isinstance(payload.get("mission"), dict):
        mission = payload.get("mission") or {}
        waypoints = _sanitize_waypoints(mission.get("waypoints"), limit=1000)
        extra["mission_waypoints"] = waypoints
        speed = _to_float_or_none(mission.get("speed_mps"))
        if speed is None:
            extra.pop("mission_speed_mps", None)
        else:
            extra["mission_speed_mps"] = round(max(0.1, min(60.0, float(speed))), 2)
        changed = True

    if "no_fly_zones" in payload:
        zones = _sanitize_no_fly_zones(payload.get("no_fly_zones"), zone_limit=120, point_limit=500)
        extra["no_fly_zones"] = zones
        changed = True

    if _to_bool(payload.get("clear_mission"), False):
        extra["mission_waypoints"] = []
        extra.pop("mission_speed_mps", None)
        changed = True

    if _to_bool(payload.get("clear_no_fly"), False):
        extra["no_fly_zones"] = []
        changed = True

    if not changed:
        return JsonResponse({"ok": True, "item": _serialize_drone_control(drone), "changed": False})

    extra["control_updated_at"] = timezone.now().isoformat()
    drone.extra = extra
    drone.save(update_fields=["extra", "updated_at"])
    _broadcast_drone_state(drone)
    return JsonResponse({"ok": True, "item": _serialize_drone_control(drone), "changed": True})


def drone_command_rtl(request):
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    if request.method != "POST":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    payload = _payload_dict(request)
    if payload is None:
        return JsonResponse({"error": "invalid_json"}, status=400)

    drone_id = str(payload.get("drone_id") or "").strip()
    if not drone_id:
        return JsonResponse({"error": "missing_drone_id"}, status=400)
    try:
        drone = DroneDevice.objects.get(drone_id=drone_id)
    except DroneDevice.DoesNotExist:
        return JsonResponse({"error": "drone_not_found"}, status=404)

    if not _drone_manage_allowed(request.user, drone):
        return JsonResponse({"error": "forbidden"}, status=403)

    reason = str(payload.get("reason") or "manual").strip()[:120]
    now_iso = timezone.now().isoformat()
    extra = _drone_extra_dict(drone)
    command_id = str(uuid4())
    extra["command_state"] = {
        "command_id": command_id,
        "command_type": "rtl",
        "status": "dispatched",
        "message": "返航命令已下发",
        "issued_at": now_iso,
        "updated_at": now_iso,
        "updated_by": str(getattr(request.user, "username", "") or "unknown"),
        "reason": reason,
    }
    _upsert_drone_command_history(extra, extra.get("command_state"), limit=20)
    extra["last_rtl_at"] = now_iso
    extra["last_rtl_by"] = str(getattr(request.user, "username", "") or "unknown")
    extra["last_rtl_reason"] = reason
    extra["control_updated_at"] = now_iso
    drone.extra = extra
    drone.save(update_fields=["extra", "updated_at"])
    _broadcast_drone_state(drone)
    return JsonResponse(
        {
            "ok": True,
            "drone_id": drone.drone_id,
            "rtl": _serialize_drone_control(drone).get("rtl") or {},
            "command_state": _serialize_drone_control(drone).get("command_state"),
            "command_history": _serialize_drone_control(drone).get("command_history") or [],
        }
    )


@csrf_exempt
def drone_command_receipt(request):
    auth_error, auth_mode = _resolve_drone_ingest_auth(request)
    if auth_error:
        return auth_error

    if request.method != "POST":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    payload = _payload_dict(request)
    if payload is None:
        return JsonResponse({"error": "invalid_json"}, status=400)

    drone_id = str(payload.get("drone_id") or "").strip()
    if not drone_id:
        return JsonResponse({"error": "missing_drone_id"}, status=400)
    try:
        drone = DroneDevice.objects.get(drone_id=drone_id)
    except DroneDevice.DoesNotExist:
        return JsonResponse({"error": "drone_not_found"}, status=404)

    if auth_mode == "session" and not _drone_manage_allowed(request.user, drone):
        return JsonResponse({"error": "forbidden"}, status=403)

    status = str(payload.get("status") or "").strip().lower()
    if status not in DRONE_COMMAND_STATUS_TEXT:
        return JsonResponse(
            {
                "error": "invalid_status",
                "allowed": list(DRONE_COMMAND_STATUS_TEXT.keys()),
            },
            status=400,
        )

    extra = _drone_extra_dict(drone)
    current = _serialize_drone_command_state(extra) or {}
    current_command_id = str(current.get("command_id") or "").strip()
    command_id = str(payload.get("command_id") or "").strip()
    if command_id and current_command_id and command_id != current_command_id:
        return JsonResponse(
            {
                "error": "command_id_mismatch",
                "current_command_id": current_command_id,
            },
            status=409,
        )

    now_iso = timezone.now().isoformat()
    message = str(payload.get("message") or "").strip()[:200]
    reason = str(payload.get("reason") or current.get("reason") or "").strip()[:120]
    command_type = str(payload.get("command_type") or current.get("command_type") or "rtl").strip()
    resolved_command_id = command_id or current_command_id or str(uuid4())
    updated_by = (
        str(getattr(request.user, "username", "") or "").strip() if auth_mode == "session" else "device-token"
    ) or "unknown"

    next_state = {
        "command_id": resolved_command_id,
        "command_type": command_type or "unknown",
        "status": status,
        "message": message,
        "issued_at": str(current.get("issued_at") or now_iso),
        "updated_at": now_iso,
        "updated_by": updated_by,
        "reason": reason,
    }
    if status in {"success", "failed"}:
        next_state["finished_at"] = now_iso
    detail = payload.get("detail")
    if isinstance(detail, dict):
        next_state["detail"] = detail

    extra["command_state"] = next_state
    _upsert_drone_command_history(extra, next_state, limit=20)
    extra["control_updated_at"] = now_iso
    drone.extra = extra
    drone.save(update_fields=["extra", "updated_at"])
    _broadcast_drone_state(drone)
    return JsonResponse(
        {
            "ok": True,
            "drone_id": drone.drone_id,
            "auth_mode": auth_mode,
            "command_state": _serialize_drone_control(drone).get("command_state"),
            "command_history": _serialize_drone_control(drone).get("command_history") or [],
        }
    )


def drone_simulate(request):
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    if request.method != "POST":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    payload = _payload_dict(request)
    if payload is None:
        return JsonResponse({"error": "invalid_json"}, status=400)

    drone_id = str(payload.get("drone_id") or "").strip()
    if not drone_id:
        return JsonResponse({"error": "missing_drone_id"}, status=400)

    try:
        drone = DroneDevice.objects.get(drone_id=drone_id)
    except DroneDevice.DoesNotExist:
        return JsonResponse({"error": "drone_not_found"}, status=404)

    steps = _clamp_int(payload.get("steps"), default=24, minimum=3, maximum=480)
    radius_m = max(20.0, min(3000.0, _to_float_or_none(payload.get("radius_m")) or 220.0))
    step_seconds = max(1.0, min(20.0, _to_float_or_none(payload.get("step_seconds")) or 2.0))
    base_lat = _to_float_or_none(payload.get("base_latitude"))
    base_lng = _to_float_or_none(payload.get("base_longitude"))

    if base_lat is None or base_lng is None:
        latest = (
            DroneTelemetry.objects.filter(drone=drone)
            .order_by("-captured_at", "-id")
            .values("latitude", "longitude")
            .first()
        )
        if latest:
            base_lat = float(latest["latitude"])
            base_lng = float(latest["longitude"])

    if base_lat is None and drone.home_latitude is not None:
        base_lat = float(drone.home_latitude)
    if base_lng is None and drone.home_longitude is not None:
        base_lng = float(drone.home_longitude)

    if base_lat is None or base_lng is None:
        base_lat = 39.90923
        base_lng = 116.397428

    now = timezone.now()
    telemetry_rows = []
    for idx in range(steps):
        angle = ((idx % steps) / float(steps)) * 2.0 * math.pi
        jitter_m = random.uniform(-18.0, 18.0)
        current_radius_m = max(10.0, radius_m + jitter_m)
        lat_offset = (current_radius_m / 111000.0) * math.sin(angle)
        lng_scale = max(0.0001, math.cos(math.radians(base_lat)))
        lng_offset = (current_radius_m / (111000.0 * lng_scale)) * math.cos(angle)
        lat = base_lat + lat_offset
        lng = base_lng + lng_offset
        captured_at = now - timezone.timedelta(seconds=(steps - idx) * step_seconds)
        telemetry_rows.append(
            DroneTelemetry(
                drone=drone,
                latitude=lat,
                longitude=lng,
                altitude_m=40 + random.uniform(-8, 8),
                speed_mps=10 + random.uniform(-2.5, 2.5),
                heading_deg=(angle * 180 / math.pi) % 360,
                battery_pct=max(10.0, min(100.0, (drone.battery_pct or 72.0) - idx * 0.15)),
                source="mock",
                captured_at=captured_at,
            )
        )
    DroneTelemetry.objects.bulk_create(telemetry_rows, batch_size=200)

    latest_row = telemetry_rows[-1]
    drone.last_seen = latest_row.captured_at
    drone.status = "online"
    drone.battery_pct = latest_row.battery_pct
    if drone.home_latitude is None:
        drone.home_latitude = base_lat
    if drone.home_longitude is None:
        drone.home_longitude = base_lng
    drone.save(
        update_fields=[
            "last_seen",
            "status",
            "battery_pct",
            "home_latitude",
            "home_longitude",
            "updated_at",
        ]
    )
    latest_for_push = (
        DroneTelemetry.objects.filter(drone=drone).order_by("-captured_at", "-id").first()
        or latest_row
    )
    _broadcast_drone_telemetry(drone, latest_for_push)
    return JsonResponse(
        {
            "ok": True,
            "drone_id": drone.drone_id,
            "created": len(telemetry_rows),
            "latest": {
                "latitude": float(latest_row.latitude),
                "longitude": float(latest_row.longitude),
                "captured_at": latest_row.captured_at.isoformat(),
            },
        }
    )


def drone_demo_scenario(request):
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    if request.method != "POST":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    payload = _payload_dict(request)
    if payload is None:
        return JsonResponse({"error": "invalid_json"}, status=400)

    drone_id = str(payload.get("drone_id") or "").strip()
    if not drone_id:
        return JsonResponse({"error": "missing_drone_id"}, status=400)

    scenario = str(payload.get("scenario") or "").strip().lower()
    meta = DRONE_SCENARIO_META.get(scenario)
    if not meta:
        return JsonResponse(
            {
                "error": "invalid_scenario",
                "supported_scenarios": sorted(DRONE_SCENARIO_META.keys()),
            },
            status=400,
        )

    try:
        drone = DroneDevice.objects.select_related("region").get(drone_id=drone_id)
    except DroneDevice.DoesNotExist:
        return JsonResponse({"error": "drone_not_found"}, status=404)

    if not _drone_manage_allowed(request.user, drone):
        return JsonResponse({"error": "forbidden"}, status=403)

    stream_resolver = DRONE_SCENARIO_STREAMS.get(scenario)
    next_stream_url = stream_resolver() if callable(stream_resolver) else ""
    if not next_stream_url:
        next_stream_url = str(drone.stream_url or "").strip()

    base_lat, base_lng = _drone_anchor_latlng(drone)
    region, police = _drone_demo_region_and_police(drone)
    now = timezone.now()

    offsets = [
        (0.00000, 0.00000),
        (0.00055, -0.00045),
        (-0.00042, 0.00063),
    ]
    created_event_ids = []
    for idx, (lat_off, lng_off) in enumerate(offsets, start=1):
        device_id = f"DRN-SCN-{drone.id}-{scenario[:4].upper()}-{idx:02d}"
        device_name = f"{meta['device_name']}-{idx}"
        dev, _ = Device.objects.update_or_create(
            device_id=device_id,
            defaults={
                "name": device_name,
                "region": region,
                "police_type": police,
                "status": "online",
                "stream_url": next_stream_url,
                "latitude": round(base_lat + lat_off, 6),
                "longitude": round(base_lng + lng_off, 6),
                "created_by": request.user if request.user.is_authenticated else None,
                "last_seen": now,
            },
        )
        event = Event.objects.create(
            device=dev,
            event_type=meta["event_type"],
            level=int(meta["level"]),
            confidence=0.86,
            object_confidence=0.86,
            object_label=f"{meta['object_label']}_{idx}",
            behavior_label=meta["label"],
            behavior_confidence=0.86,
            extra={
                "drone_demo_scenario": True,
                "scenario": scenario,
                "drone_id": drone.drone_id,
                "identity_id": f"{meta['object_label']}_{idx}",
                "fused_score": 0.86,
            },
        )
        occurred_at = now - timezone.timedelta(seconds=(idx - 1) * 35)
        Event.objects.filter(id=event.id).update(occurred_at=occurred_at)
        if next_stream_url:
            try:
                from core.clipper import capture_snapshot_for_event

                if getattr(settings, "TESTING", False):
                    capture_snapshot_for_event(event.id, next_stream_url)
                else:
                    from threading import Thread

                    Thread(
                        target=capture_snapshot_for_event,
                        args=(event.id, next_stream_url),
                        daemon=True,
                    ).start()
            except Exception:
                pass
        created_event_ids.append(event.id)

    update_fields = ["updated_at"]
    if next_stream_url and next_stream_url != (drone.stream_url or ""):
        drone.stream_url = next_stream_url
        update_fields.append("stream_url")
    drone.status = "online"
    drone.last_seen = now
    update_fields.extend(["status", "last_seen"])
    if drone.home_latitude is None:
        drone.home_latitude = base_lat
        update_fields.append("home_latitude")
    if drone.home_longitude is None:
        drone.home_longitude = base_lng
        update_fields.append("home_longitude")
    drone.save(update_fields=sorted(set(update_fields)))

    latest = DroneTelemetry.objects.filter(drone=drone).order_by("-captured_at", "-id").first()
    return JsonResponse(
        {
            "ok": True,
            "drone_id": drone.drone_id,
            "scenario": scenario,
            "scenario_label": meta["label"],
            "stream_url": drone.stream_url,
            "created_events": len(created_event_ids),
            "event_ids": created_event_ids,
            "drone": _serialize_drone(drone, latest),
        }
    )


def gis_event_distribution(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    raw_query_pairs = parse_qsl(request.META.get("QUERY_STRING", ""), keep_blank_values=True)
    normalized_query = urlencode(sorted((str(k), str(v)) for k, v in raw_query_pairs if str(k)))
    cache_key = f"gis:event-distribution:v3:u{int(getattr(request.user, 'id', 0) or 0)}:{normalized_query}"
    cached_payload = cache.get(cache_key)
    if isinstance(cached_payload, dict):
        return JsonResponse(cached_payload)

    def _cached_ok(payload: dict):
        cache.set(cache_key, payload, 4)
        return JsonResponse(payload)

    now = timezone.now()
    scope = (request.GET.get("scope") or "all").strip().lower()
    if scope not in {"all", *EVENT_SCOPE_TYPES.keys()}:
        scope = "all"
    window_key = (request.GET.get("window") or "24h").strip().lower()
    window_map = {
        "1h": timezone.timedelta(hours=1),
        "6h": timezone.timedelta(hours=6),
        "24h": timezone.timedelta(hours=24),
        "7d": timezone.timedelta(days=7),
        "30d": timezone.timedelta(days=30),
    }
    delta = window_map.get(window_key, window_map["24h"])

    start_dt = _parse_range_value(request.GET.get("start"), end=False) or (now - delta)
    end_dt = _parse_range_value(request.GET.get("end"), end=True) or now
    if end_dt < start_dt:
        return JsonResponse({"error": "invalid_range"}, status=400)

    qs = Event.objects.filter(
        occurred_at__gte=start_dt,
        occurred_at__lte=end_dt,
    )
    if scope in EVENT_SCOPE_TYPES:
        qs = qs.filter(event_type__in=EVENT_SCOPE_TYPES[scope])

    event_type = (request.GET.get("event_type") or "").strip().lower()
    if event_type:
        qs = qs.filter(event_type=event_type)

    level = (request.GET.get("level") or "").strip()
    if level:
        try:
            level_int = int(level)
            if level_int in {1, 2, 3}:
                qs = qs.filter(level=level_int)
        except (TypeError, ValueError):
            pass

    region_id = (request.GET.get("region_id") or "").strip()
    if region_id:
        qs = qs.filter(device__region_id=region_id)
    police_type_id = (request.GET.get("police_type_id") or "").strip()
    if police_type_id:
        qs = qs.filter(device__police_type_id=police_type_id)
    status = (request.GET.get("status") or "").strip().lower()
    if status in {"online", "offline", "fault"}:
        candidate_device_ids = list(qs.values_list("device_id", flat=True).distinct())
        if not candidate_device_ids:
            return _cached_ok(
                {
                    "items": [],
                    "total_events": 0,
                    "window": window_key,
                    "scope": scope,
                    "start": start_dt,
                    "end": end_dt,
                }
            )
        timeout = getattr(settings, "HEARTBEAT_TIMEOUT_SECONDS", 30)
        status_map = {
            device.id: _compute_device_status(device, now=now, timeout_seconds=timeout)
            for device in Device.objects.filter(id__in=candidate_device_ids).only(
                "id",
                "status",
                "last_seen",
            )
        }
        matched_device_ids = [dev_id for dev_id, device_status in status_map.items() if device_status == status]
        if not matched_device_ids:
            return _cached_ok(
                {
                    "items": [],
                    "total_events": 0,
                    "window": window_key,
                    "scope": scope,
                    "start": start_dt,
                    "end": end_dt,
                }
            )
        qs = qs.filter(device_id__in=matched_device_ids)

    total_rows = list(
        qs.values("device_id").annotate(
            event_count=Count("id"),
            latest_event_at=Max("occurred_at"),
        )
    )
    device_pk_list = [row["device_id"] for row in total_rows if row.get("device_id")]
    if not device_pk_list:
        return _cached_ok(
            {
                "items": [],
                "total_events": 0,
                "window": window_key,
                "scope": scope,
                "start": start_dt,
                "end": end_dt,
            }
        )

    level_rows = list(
        qs.values("device_id", "level").annotate(total=Count("id"))
    )
    type_rows = list(
        qs.values("device_id", "event_type").annotate(total=Count("id"))
    )

    device_map = {
        d.id: d
        for d in Device.objects.select_related("region", "police_type").filter(id__in=device_pk_list)
    }

    stats = {}
    for row in total_rows:
        dev_id = row["device_id"]
        stats[dev_id] = {
            "event_count": int(row["event_count"] or 0),
            "latest_event_at": row.get("latest_event_at"),
            "normal_count": 0,
            "important_count": 0,
            "urgent_count": 0,
            "event_types": {},
        }

    for row in level_rows:
        dev_id = row["device_id"]
        info = stats.get(dev_id)
        if not info:
            continue
        total = int(row["total"] or 0)
        if row["level"] == 3:
            info["urgent_count"] = total
        elif row["level"] == 2:
            info["important_count"] = total
        else:
            info["normal_count"] = total

    for row in type_rows:
        dev_id = row["device_id"]
        info = stats.get(dev_id)
        if not info:
            continue
        et = str(row["event_type"] or "other")
        info["event_types"][et] = int(row["total"] or 0)

    timeout = getattr(settings, "HEARTBEAT_TIMEOUT_SECONDS", 30)
    items = []
    for dev_id, info in stats.items():
        device = device_map.get(dev_id)
        if not device:
            continue
        computed_status = _compute_device_status(device, now=now, timeout_seconds=timeout)
        event_types = info["event_types"]
        top_event_type = ""
        if event_types:
            top_event_type = sorted(
                event_types.items(),
                key=lambda pair: (pair[1], pair[0]),
                reverse=True,
            )[0][0]
        items.append(
            {
                "device_id": device.device_id,
                "device_name": device.name,
                "region_id": device.region_id,
                "region_name": device.region.name if device.region else None,
                "police_type_id": device.police_type_id,
                "police_type_name": device.police_type.name if device.police_type else None,
                "status": computed_status,
                "status_raw": device.status,
                "longitude": float(device.longitude) if device.longitude is not None else None,
                "latitude": float(device.latitude) if device.latitude is not None else None,
                "event_count": info["event_count"],
                "normal_count": info["normal_count"],
                "important_count": info["important_count"],
                "urgent_count": info["urgent_count"],
                "latest_event_at": info["latest_event_at"],
                "event_types": event_types,
                "top_event_type": top_event_type,
            }
        )

    items.sort(
        key=lambda item: (
            int(item["urgent_count"]),
            int(item["important_count"]),
            int(item["event_count"]),
            item.get("latest_event_at") or start_dt,
        ),
        reverse=True,
    )

    payload = {
        "items": items,
        "total_events": sum(item["event_count"] for item in items),
        "scope": scope,
        "window": window_key,
        "start": start_dt,
        "end": end_dt,
    }
    return _cached_ok(payload)


def gis_search_diagnose(request):
    started_at = time.perf_counter()
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    amap_js_key_raw = str(getattr(settings, "AMAP_KEY", "") or "").strip()
    amap_web_key_raw = str(getattr(settings, "AMAP_WEB_KEY", "") or "").strip()
    amap_key = _amap_rest_key()
    active_key_source = (
        "web"
        if amap_web_key_raw and amap_web_key_raw != "YOUR_AMAP_WEB_KEY"
        else "js"
    )

    public_ip = ""
    public_ip_error = ""
    try:
        public_ip = _fetch_public_ip(timeout=2.2)
    except (HTTPError, URLError, TimeoutError, OSError, json.JSONDecodeError, ValueError) as exc:
        public_ip_error = exc.__class__.__name__

    if not amap_key:
        return JsonResponse(
            {
                "ok": False,
                "active_key_source": active_key_source,
                "amap_js_key_masked": _mask_key(amap_js_key_raw),
                "amap_web_key_masked": _mask_key(amap_web_key_raw),
                "public_ip": public_ip,
                "public_ip_error": public_ip_error,
                "error_code": "amap_key_missing",
                "message": "未配置 AMAP_WEB_KEY（或 AMAP_KEY），请先配置后再诊断。",
                "latency_ms": int(max(0.0, (time.perf_counter() - started_at) * 1000)),
            }
        )

    probe_info = ""
    probe_code = ""
    probe_ok = False
    try:
        probe = _amap_request_json(
            "/v3/config/district",
            {
                "key": amap_key,
                "keywords": "中国",
                "subdistrict": "0",
                "extensions": "base",
                "output": "json",
            },
            timeout=3.0,
        )
        probe_ok = str(probe.get("status")) == "1"
        if not probe_ok:
            probe_info = str(probe.get("info") or "").strip()
            probe_code = _extract_amap_error_code(
                str(probe.get("infocode") or probe_info or "").strip()
            )
        else:
            probe_code = ""
            probe_info = "OK"
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        probe_info = f"probe_error:{exc.__class__.__name__}"
        probe_code = exc.__class__.__name__

    message = (
        "高德检索链路正常"
        if probe_ok
        else _amap_diag_message(
            error_code=probe_code or probe_info,
            info=probe_info,
            public_ip=public_ip,
        )
    )
    return JsonResponse(
        {
            "ok": bool(probe_ok),
            "active_key_source": active_key_source,
            "amap_js_key_masked": _mask_key(amap_js_key_raw),
            "amap_web_key_masked": _mask_key(amap_web_key_raw),
            "public_ip": public_ip,
            "public_ip_error": public_ip_error,
            "error_code": probe_code,
            "probe_info": probe_info,
            "message": message,
            "latency_ms": int(max(0.0, (time.perf_counter() - started_at) * 1000)),
        }
    )


def gis_location_search(request):
    started_at = time.perf_counter()

    amap_js_key_raw = str(getattr(settings, "AMAP_KEY", "") or "").strip()
    amap_web_key_raw = str(getattr(settings, "AMAP_WEB_KEY", "") or "").strip()
    active_key_source = (
        "web"
        if amap_web_key_raw and amap_web_key_raw != "YOUR_AMAP_WEB_KEY"
        else "js"
    )

    def build_debug(
        *,
        amap_key: str = "",
        error_code: str = "",
        error_info: str = "",
        warning_details=None,
        cached: bool = False,
    ):
        return {
            "provider": "amap_webservice",
            "active_key_source": active_key_source,
            "amap_js_key_masked": _mask_key(amap_js_key_raw),
            "amap_web_key_masked": _mask_key(amap_web_key_raw),
            "active_key_masked": _mask_key(amap_key),
            "last_error_code": str(error_code or "").strip(),
            "last_error_info": str(error_info or "").strip(),
            "warning_details": warning_details or [],
            "cached": bool(cached),
            "latency_ms": int(max(0.0, (time.perf_counter() - started_at) * 1000)),
        }

    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    keyword = (request.GET.get("q") or request.GET.get("keyword") or "").strip()
    if not keyword:
        return JsonResponse({"items": [], "query": ""})

    limit = _clamp_int(request.GET.get("limit"), default=25, minimum=1, maximum=50)
    page = _clamp_int(request.GET.get("page"), default=1, minimum=1, maximum=200)
    amap_key = _amap_rest_key()
    if not amap_key:
        return JsonResponse(
            {
                "items": [],
                "query": keyword,
                "provider": "amap_webservice",
                "error": "amap_key_missing",
                "message": "缺少高德检索 Key，请在 .env 配置 AMAP_WEB_KEY",
                "debug": build_debug(
                    amap_key="",
                    error_code="amap_key_missing",
                    error_info="missing_amap_key",
                    warning_details=[],
                    cached=False,
                ),
            }
        )

    cache_hash = hashlib.md5(f"{keyword}|{limit}|{page}".encode("utf-8")).hexdigest()
    cache_key = f"gis:location_search:{cache_hash}"
    cached_payload = cache.get(cache_key)
    if isinstance(cached_payload, dict):
        payload = dict(cached_payload)
        debug = dict(payload.get("debug") or {})
        debug["cached"] = True
        debug["latency_ms"] = int(max(0.0, (time.perf_counter() - started_at) * 1000))
        payload["debug"] = debug
        return JsonResponse(payload)

    tip_items = []
    poi_items = []
    district_items = []
    geocode_items = []
    warnings = []
    warning_details = []
    place_total_count = 0

    def add_warning(source: str, info: str, infocode: str = ""):
        clean_info = str(info or "").strip() or f"{source}_failed"
        clean_code = str(infocode or "").strip()
        warnings.append(clean_info)
        warning_details.append(
            {
                "source": str(source or "").strip(),
                "info": clean_info,
                "infocode": clean_code,
            }
        )

    if page == 1:
        try:
            tips_resp = _amap_request_json(
                "/v3/assistant/inputtips",
                {
                    "key": amap_key,
                    "keywords": keyword,
                    "city": "",
                    "citylimit": "false",
                    "datatype": "all",
                    "output": "json",
                },
            )
            if str(tips_resp.get("status")) == "1":
                for tip in tips_resp.get("tips") or []:
                    row = _build_location_item(
                        name=tip.get("name"),
                        district=tip.get("district"),
                        address=tip.get("address") or tip.get("typecode"),
                        location=tip.get("location"),
                        source="web_inputtips",
                        adcode=tip.get("adcode"),
                    )
                    if row:
                        tip_items.append(row)
            else:
                add_warning(
                    "inputtips",
                    str(tips_resp.get("info") or "inputtips_failed"),
                    str(tips_resp.get("infocode") or ""),
                )
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            add_warning("inputtips", f"inputtips_error:{exc.__class__.__name__}", exc.__class__.__name__)

    try:
        place_resp = _amap_request_json(
            "/v3/place/text",
            {
                "key": amap_key,
                "keywords": keyword,
                "city": "",
                "citylimit": "false",
                "offset": str(limit),
                "page": str(page),
                "extensions": "base",
                "output": "json",
            },
        )
        if str(place_resp.get("status")) == "1":
            try:
                place_total_count = int(place_resp.get("count") or 0)
            except (TypeError, ValueError):
                place_total_count = 0
            for poi in place_resp.get("pois") or []:
                row = _build_location_item(
                    name=poi.get("name"),
                    district="".join(
                        [
                            str(poi.get("pname") or ""),
                            str(poi.get("cityname") or ""),
                            str(poi.get("adname") or ""),
                        ]
                    ),
                    address=poi.get("address") or poi.get("type"),
                    location=poi.get("location"),
                    source="web_place_text",
                    adcode=poi.get("adcode"),
                )
                if row:
                    poi_items.append(row)
        else:
            add_warning(
                "place_text",
                str(place_resp.get("info") or "place_text_failed"),
                str(place_resp.get("infocode") or ""),
            )
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        add_warning("place_text", f"place_text_error:{exc.__class__.__name__}", exc.__class__.__name__)

    try:
        district_resp = _amap_request_json(
            "/v3/config/district",
            {
                "key": amap_key,
                "keywords": keyword,
                "subdistrict": "0",
                "extensions": "base",
                "output": "json",
            },
        )
        if str(district_resp.get("status")) == "1":
            for district in district_resp.get("districts") or []:
                row = _build_location_item(
                    name=district.get("name"),
                    district="".join(
                        [str(district.get("province") or ""), str(district.get("city") or "")]
                    ),
                    address=f"行政区({district.get('level') or '--'})",
                    location=district.get("center"),
                    source="web_district",
                    adcode=district.get("adcode"),
                    level=district.get("level"),
                )
                if row:
                    district_items.append(row)
        else:
            add_warning(
                "district",
                str(district_resp.get("info") or "district_failed"),
                str(district_resp.get("infocode") or ""),
            )
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        add_warning("district", f"district_error:{exc.__class__.__name__}", exc.__class__.__name__)

    try:
        geo_resp = _amap_request_json(
            "/v3/geocode/geo",
            {
                "key": amap_key,
                "address": keyword,
                "output": "json",
            },
        )
        if str(geo_resp.get("status")) == "1":
            for geo in geo_resp.get("geocodes") or []:
                row = _build_location_item(
                    name=keyword,
                    district=geo.get("formatted_address")
                    or "".join(
                        [
                            str(geo.get("province") or ""),
                            str(geo.get("city") or ""),
                            str(geo.get("district") or ""),
                        ]
                    ),
                    address="地理编码结果",
                    location=geo.get("location"),
                    source="web_geocode",
                    adcode=geo.get("adcode"),
                    level="address",
                )
                if row:
                    geocode_items.append(row)
        else:
            add_warning(
                "geocode",
                str(geo_resp.get("info") or "geocode_failed"),
                str(geo_resp.get("infocode") or ""),
            )
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        add_warning("geocode", f"geocode_error:{exc.__class__.__name__}", exc.__class__.__name__)

    if page > 1:
        district_items = []
        geocode_items = []
        merged_items = _merge_location_items(
            poi_items,
            district_items,
            geocode_items,
            limit=limit,
        )
    else:
        merged_items = _merge_location_items(
            tip_items,
            poi_items,
            district_items,
            geocode_items,
            limit=limit,
        )
    has_more = False
    if place_total_count > 0:
        has_more = page * limit < place_total_count
    elif page > 1:
        has_more = len(merged_items) >= limit

    last_error_code = ""
    last_error_info = ""
    if warning_details:
        first_warning = warning_details[0]
        last_error_code = _extract_amap_error_code(
            first_warning.get("infocode") or first_warning.get("info") or ""
        )
        last_error_info = str(first_warning.get("info") or "").strip()

    fallback_codes = {
        "10005",
        "INVALID_USER_IP",
        "USERKEY_PLAT_NOMATCH",
        "INVALID_USER_KEY",
        "SERVICE_NOT_AVAILABLE",
        "amap_key_missing",
    }
    if not merged_items and str(last_error_code or "").strip().upper() in fallback_codes:
        offline_items, offline_total, offline_has_more = _search_offline_admin_index(
            keyword,
            page=page,
            limit=limit,
        )
        if not offline_items:
            offline_items = _search_offline_admin_index_unordered(keyword, limit=limit)
            offline_total = len(offline_items)
            offline_has_more = False
        if offline_items:
            merged_items = offline_items
            has_more = bool(offline_has_more)

    payload = {
        "query": keyword,
        "provider": "amap_webservice",
        "page": page,
        "limit": limit,
        "has_more": bool(has_more),
        "items": merged_items,
        "debug": build_debug(
            amap_key=amap_key,
            error_code=last_error_code,
            error_info=last_error_info,
            warning_details=warning_details[:6],
            cached=False,
        ),
    }
    if merged_items and str(last_error_code or "").strip().upper() in fallback_codes:
        payload["provider"] = "amap_webservice+offline_admin"
        payload["fallback"] = "offline_admin_index"
    if warnings and not merged_items:
        payload["warnings"] = warnings[:5]
    cache.set(cache_key, payload, 300)
    return JsonResponse(payload)


def gis_location_center(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    adcode = str(request.GET.get("adcode") or "").strip()
    name = str(request.GET.get("name") or "").strip()
    district = str(request.GET.get("district") or "").strip()
    keyword = str(request.GET.get("q") or request.GET.get("keyword") or "").strip()
    phrase = str(request.GET.get("phrase") or "").strip()
    include_geometry = _query_bool(request.GET.get("geometry"))

    def _attach_geometry(data: dict, adcode_text: str):
        if not include_geometry:
            return data
        boundary = _resolve_boundary_by_datav_adcode(adcode_text)
        if boundary and boundary.get("paths"):
            data["boundary_paths"] = boundary.get("paths") or []
            data["boundary_adcode"] = str(boundary.get("adcode") or adcode_text)
        return data

    center = None
    if adcode:
        center = _resolve_center_by_datav_adcode(adcode)
        if center:
            payload = {
                "ok": True,
                "source": "datav_adcode",
                "location": {"lng": center["lng"], "lat": center["lat"]},
                "adcode": center.get("adcode") or adcode,
                "level": center.get("level") or "",
                "name": center.get("name") or name or keyword or "",
            }
            return JsonResponse(
                _attach_geometry(payload, str(payload.get("adcode") or adcode))
            )

    query_candidates = []
    for candidate in (
        phrase,
        keyword,
        "".join([district, name]),
        f"{district} {name}".strip(),
        name,
        district,
    ):
        text = str(candidate or "").strip()
        if text and text not in query_candidates:
            query_candidates.append(text)

    amap_key = _amap_rest_key()
    if amap_key and query_candidates:
        for candidate in query_candidates[:4]:
            try:
                geo_resp = _amap_request_json(
                    "/v3/geocode/geo",
                    {
                        "key": amap_key,
                        "address": candidate,
                        "output": "json",
                    },
                    timeout=2.8,
                )
            except (HTTPError, URLError, TimeoutError, OSError):
                continue
            if str(geo_resp.get("status")) != "1":
                continue
            geocodes = geo_resp.get("geocodes") or []
            if not geocodes:
                continue
            for geo_item in geocodes[:3]:
                parsed = _parse_lnglat((geo_item or {}).get("location"))
                if not parsed:
                    continue
                return JsonResponse(
                    {
                        "ok": True,
                        "source": "amap_geocode",
                        "location": {"lng": float(parsed["lng"]), "lat": float(parsed["lat"])},
                        "name": str((geo_item or {}).get("formatted_address") or candidate),
                        "adcode": str((geo_item or {}).get("adcode") or "").strip(),
                        "level": "address",
                    }
                )

    for candidate in query_candidates:
        rows, _, _ = _search_offline_admin_index(candidate, page=1, limit=10)
        if not rows:
            rows = _search_offline_admin_index_unordered(candidate, limit=10)
        for row in rows:
            row_adcode = str(row.get("adcode") or "").strip()
            if not row_adcode:
                continue
            resolved = _resolve_center_by_datav_adcode(row_adcode)
            if not resolved:
                continue
            payload = {
                "ok": True,
                "source": "datav_offline_index",
                "location": {"lng": resolved["lng"], "lat": resolved["lat"]},
                "adcode": resolved.get("adcode") or row_adcode,
                "level": resolved.get("level") or str(row.get("level") or ""),
                "name": resolved.get("name") or str(row.get("name") or candidate),
                "matched": str(row.get("name") or ""),
            }
            return JsonResponse(
                _attach_geometry(payload, str(payload.get("adcode") or row_adcode))
            )

    return JsonResponse(
        {
            "ok": False,
            "source": "none",
            "message": "未能解析该地点中心点，请尝试更上级行政区名称",
        }
    )


def gis_location_index(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    refresh = _query_bool(request.GET.get("refresh"))
    if refresh and not _is_admin(request.user):
        return JsonResponse({"error": "forbidden"}, status=403)

    cache_key = "gis:offline_admin_index:v2"
    if not refresh:
        cached = cache.get(cache_key)
        if isinstance(cached, dict):
            return JsonResponse(cached)

    items = _load_gis_admin_index()
    source = "file"
    if refresh or not items:
        built = _build_gis_admin_index_from_amap()
        if built:
            _save_gis_admin_index(built)
            items = built
            source = "amap_build"
        else:
            source = "file_empty"

    payload = {
        "items": items,
        "count": len(items),
        "source": source,
        "updated_at": timezone.now(),
    }
    cache.set(cache_key, payload, 3600)
    return JsonResponse(payload)


def users_api(request):

    if not request.user.is_authenticated or not (request.user.is_staff or request.user.is_superuser):

        return JsonResponse({"error": "forbidden"}, status=403)

    if request.method != "GET":

        return JsonResponse({"error": "method_not_allowed"}, status=405)



    User = get_user_model()

    data = list(

        User.objects.values(

            "id",

            "username",

            "is_active",

            "is_staff",

            "is_superuser",

        ).order_by("username")

    )

    return JsonResponse({"items": data})





def user_status(request, user_id):

    if not request.user.is_authenticated or not (request.user.is_staff or request.user.is_superuser):

        return JsonResponse({"error": "forbidden"}, status=403)

    if request.method != "POST":

        return JsonResponse({"error": "method_not_allowed"}, status=405)



    payload = {}

    content_type = request.headers.get("Content-Type", "")

    if "application/json" in content_type and request.body:

        try:

            payload = json.loads(request.body.decode("utf-8"))

        except json.JSONDecodeError:

            return JsonResponse({"error": "invalid_json"}, status=400)

    else:

        payload = request.POST.dict()



    User = get_user_model()

    try:

        target = User.objects.get(id=user_id)

    except User.DoesNotExist:

        return JsonResponse({"error": "not_found"}, status=404)



    if target.is_superuser:

        return JsonResponse({"error": "cannot_disable_superuser"}, status=400)

    if target.id == request.user.id:

        return JsonResponse({"error": "cannot_disable_self"}, status=400)



    action = (payload.get("action") or "disable").strip()

    if action == "disable":

        target.is_active = False

    elif action == "enable":

        target.is_active = True

    else:

        return JsonResponse({"error": "invalid_action"}, status=400)



    target.save(update_fields=["is_active"])

    return JsonResponse({"ok": True, "is_active": target.is_active})





def events(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    if _throttle(
        "maintenance:events:missing-media",
        _MISSING_MEDIA_CLEANUP_INTERVAL_SECONDS,
    ):
        cleanup_missing_recordings(limit=_MISSING_MEDIA_CLEANUP_LIMIT)
        cleanup_missing_snapshots(limit=_MISSING_MEDIA_CLEANUP_LIMIT)

    qs = Event.objects.select_related("device")
    qs = _apply_event_query_filters(qs, request, allow_scope=True)
    qs = _apply_event_query_ordering(qs, request)



    try:

        page_size = int(request.GET.get("page_size") or 200)

    except (TypeError, ValueError):

        page_size = 200

    page_size = max(1, min(page_size, 500))

    try:

        page = int(request.GET.get("page") or 1)

    except (TypeError, ValueError):

        page = 1

    page = max(1, page)

    total = qs.count()

    start_idx = (page - 1) * page_size

    end_idx = start_idx + page_size



    items = []

    for event in qs[start_idx:end_idx]:

        snapshot_url = event.snapshot_url

        if not snapshot_url and event.snapshot_file:

            try:

                snapshot_url = event.snapshot_file.url

            except Exception:

                snapshot_url = ""

        extra_payload = event.extra if isinstance(event.extra, dict) else {}
        merged_extra = dict(extra_payload)

        confidence_value = (
            event.object_confidence
            if event.object_confidence is not None
            else event.confidence
        )

        behavior_label = (
            event.behavior_label
            or extra_payload.get("behavior_label")
            or ""
        )
        if re.fullmatch(r"\?+", str(behavior_label).strip()):
            behavior_label = ""
        if not behavior_label:
            behavior_label = {
                "fire": "火情检测",
                "smoke": "烟雾检测",
                "intrusion": "区域入侵",
                "crowd": "人员聚集",
                "fall": "摔倒检测",
                "plate": "车牌识别",
                "parking": "违停检测",
                "speed": "超速检测",
            }.get(event.event_type, "")
            if extra_payload.get("runtime_alert") and not behavior_label:
                behavior_label = "运行态监测"

        if not merged_extra.get("identity_id") and event.object_label:
            merged_extra["identity_id"] = event.object_label

        if merged_extra.get("fused_score") is None and confidence_value is not None:
            try:
                merged_extra["fused_score"] = float(confidence_value)
            except (TypeError, ValueError):
                pass



        items.append(

            {

                "id": event.id,

                "event_type": event.event_type,

                "level": event.level,

                "acknowledged": event.acknowledged,

                "is_false_alarm": event.is_false_alarm,

                "handled_at": event.handled_at,

                "occurred_at": event.occurred_at,

                "device__name": event.device.name if event.device else None,

                "device__device_id": event.device.device_id if event.device else None,

                "snapshot_url": snapshot_url,

                "object_label": event.object_label,

                "confidence": event.confidence,

                "object_confidence": event.object_confidence,

                "behavior_label": behavior_label,

                "behavior_confidence": event.behavior_confidence,

                "extra": merged_extra,

            }

        )

    return JsonResponse({"items": items, "total": total, "page": page, "page_size": page_size})


def events_export(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    qs = Event.objects.select_related("device")
    qs = _apply_event_query_filters(qs, request, allow_scope=True)
    qs = _apply_event_query_ordering(qs, request)

    include_recording_hash = _query_bool(request.GET.get("include_recording_hash"))
    if "include_recording_hash" not in request.GET:
        include_recording_hash = _to_bool(
            getattr(settings, "EVIDENCE_EXPORT_INCLUDE_RECORDING_HASH", False),
            False,
        )
    if include_recording_hash:
        qs = qs.prefetch_related("recordings")

    # Keep export bounded for browser safety.
    try:
        limit = int(request.GET.get("limit") or 10000)
    except (TypeError, ValueError):
        limit = 10000
    limit = max(1, min(limit, 50000))
    rows = list(qs[:limit])

    buff = io.StringIO()
    writer = csv.writer(buff)
    writer.writerow(
        [
            "event_id",
            "occurred_at",
            "device_id",
            "device_name",
            "event_type",
            "level",
            "acknowledged",
            "is_false_alarm",
            "object_label",
            "object_confidence",
            "behavior_label",
            "behavior_confidence",
            "identity_id",
            "fused_score",
            "track_id",
            "snapshot_url",
            "evidence_event_sha256",
            "evidence_snapshot_sha256",
            "evidence_recording_sha256",
            "evidence_chain_sha256",
            "extra",
        ]
    )
    export_chain_inputs = []
    for event in rows:
        snapshot_url = event.snapshot_url
        if not snapshot_url and event.snapshot_file:
            try:
                snapshot_url = event.snapshot_file.url
            except Exception:
                snapshot_url = ""
        extra_payload = event.extra if isinstance(event.extra, dict) else {}
        evidence_chain = extra_payload.get("evidence_chain") if isinstance(extra_payload, dict) else None
        if not isinstance(evidence_chain, dict):
            evidence_chain = _build_event_evidence_chain(
                event,
                include_recordings=include_recording_hash,
            )
        elif include_recording_hash:
            evidence_chain = _build_event_evidence_chain(
                event,
                include_recordings=True,
            )
        evidence_event_sha256 = str(evidence_chain.get("event_sha256") or "").strip()
        evidence_snapshot_sha256 = str(evidence_chain.get("snapshot_sha256") or "").strip()
        recording_rows = evidence_chain.get("recording_sha256")
        recording_hashes = []
        if isinstance(recording_rows, list):
            for item in recording_rows:
                if isinstance(item, dict):
                    digest = str(item.get("sha256") or "").strip()
                    if digest:
                        recording_hashes.append(digest)
        evidence_recording_sha256 = "|".join(recording_hashes)
        evidence_chain_sha256 = str(evidence_chain.get("chain_sha256") or "").strip()
        if evidence_chain_sha256:
            export_chain_inputs.append(evidence_chain_sha256)
        writer.writerow(
            [
                event.id,
                timezone.localtime(event.occurred_at).strftime("%Y-%m-%d %H:%M:%S")
                if event.occurred_at
                else "",
                event.device.device_id if event.device else "",
                event.device.name if event.device else "",
                event.event_type,
                event.level,
                "1" if event.acknowledged else "0",
                "1" if event.is_false_alarm else "0",
                event.object_label or "",
                event.object_confidence if event.object_confidence is not None else "",
                event.behavior_label or "",
                event.behavior_confidence if event.behavior_confidence is not None else "",
                extra_payload.get("identity_id") or "",
                extra_payload.get("fused_score") if extra_payload.get("fused_score") is not None else "",
                extra_payload.get("track_id") if extra_payload.get("track_id") is not None else "",
                snapshot_url or "",
                evidence_event_sha256,
                evidence_snapshot_sha256,
                evidence_recording_sha256,
                evidence_chain_sha256,
                json.dumps(event.extra or {}, ensure_ascii=False),
            ]
        )
    csv_text = "\ufeff" + buff.getvalue()
    csv_bytes = csv_text.encode("utf-8")
    response = HttpResponse(csv_bytes, content_type="text/csv; charset=utf-8")
    ts = timezone.localtime().strftime("%Y%m%d_%H%M%S")
    response["Content-Disposition"] = f'attachment; filename="events_export_{ts}.csv"'

    row_count = len(rows)
    file_sha256 = hashlib.sha256(csv_bytes).hexdigest()
    chain_sha256 = hashlib.sha256("\n".join(export_chain_inputs).encode("utf-8")).hexdigest()
    signed_at = timezone.now().isoformat()
    canonical_query = _canonical_query_for_export(request)
    signing_secret = _export_signing_secret()
    signature = ""
    signature_alg = "none"
    if signing_secret:
        signature = _build_export_signature(
            secret=signing_secret,
            file_sha256=file_sha256,
            chain_sha256=chain_sha256,
            signed_at=signed_at,
            row_count=row_count,
            query=canonical_query,
        )
        signature_alg = "hmac-sha256"

    response["X-Evidence-Export-SHA256"] = file_sha256
    response["X-Evidence-Export-Chain-SHA256"] = chain_sha256
    response["X-Evidence-Export-Signed-At"] = signed_at
    response["X-Evidence-Export-Row-Count"] = str(row_count)
    response["X-Evidence-Export-Signature-Alg"] = signature_alg
    response["X-Evidence-Export-Signature"] = signature
    response["X-Evidence-Export-Signature-Enabled"] = "1" if signing_secret else "0"
    return response


def events_export_verify_signature(request):
    if request.method not in {"GET", "POST"}:
        return JsonResponse({"error": "method_not_allowed"}, status=405)
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    payload = {}
    content_type = request.headers.get("Content-Type", "")
    if request.method == "POST" and "application/json" in content_type:
        try:
            payload = json.loads(request.body.decode("utf-8"))
        except json.JSONDecodeError:
            return JsonResponse({"error": "invalid_json"}, status=400)
    elif request.method == "POST":
        payload = request.POST.dict()
    else:
        payload = request.GET.dict()

    file_sha256 = str(payload.get("file_sha256") or payload.get("sha256") or "").strip().lower()
    chain_sha256 = str(payload.get("chain_sha256") or "").strip().lower()
    signed_at = str(payload.get("signed_at") or "").strip()
    row_count_raw = payload.get("row_count")
    signature = str(payload.get("signature") or "").strip().lower()
    query = _canonicalize_query_text(str(payload.get("query") or "").strip())
    if signature.startswith("sha256="):
        signature = signature.split("=", 1)[1].strip().lower()

    try:
        row_count = max(0, int(row_count_raw))
    except (TypeError, ValueError):
        row_count = -1

    if not file_sha256 or len(file_sha256) != 64:
        return JsonResponse(
            {"error": "invalid_params", "detail": "file_sha256_required"},
            status=400,
        )
    if not chain_sha256 or len(chain_sha256) != 64:
        return JsonResponse(
            {"error": "invalid_params", "detail": "chain_sha256_required"},
            status=400,
        )
    if not signed_at:
        return JsonResponse(
            {"error": "invalid_params", "detail": "signed_at_required"},
            status=400,
        )
    if row_count < 0:
        return JsonResponse(
            {"error": "invalid_params", "detail": "row_count_required"},
            status=400,
        )
    if not signature:
        return JsonResponse(
            {"error": "invalid_params", "detail": "signature_required"},
            status=400,
        )

    secret = _export_signing_secret()
    if not secret:
        return JsonResponse(
            {
                "ok": False,
                "signature_enabled": False,
                "error": "signing_secret_missing",
            },
            status=400,
        )

    expected = _build_export_signature(
        secret=secret,
        file_sha256=file_sha256,
        chain_sha256=chain_sha256,
        signed_at=signed_at,
        row_count=row_count,
        query=query,
    )
    valid = hmac.compare_digest(signature, expected)
    return JsonResponse(
        {
            "ok": True,
            "signature_enabled": True,
            "valid": valid,
            "expected_signature": expected,
            "provided_signature": signature,
            "signature_alg": "hmac-sha256",
            "canonical_query": query,
            "row_count": row_count,
        }
    )


def _runtime_status_from_age(age_seconds, process_every_seconds: float) -> str:
    if age_seconds is None or age_seconds < 0:
        return "unknown"
    process = max(0.1, float(process_every_seconds or 1.0))
    fresh_threshold = max(20.0, min(180.0, process * 8.0))
    stale_threshold = max(fresh_threshold + 30.0, min(900.0, process * 60.0))
    if age_seconds <= fresh_threshold:
        return "online"
    if age_seconds <= stale_threshold:
        return "stale"
    return "offline"


def _traffic_runtime_snapshot(now: timezone.datetime) -> dict:
    _, _, resolved = _get_worker_resolved("traffic")
    tracker_configured = str(resolved.get("tracker_backend") or "botsort").strip().lower()
    if tracker_configured not in {"simple_iou", "bytetrack", "botsort"}:
        tracker_configured = "botsort"

    process_every = _clamp_float(resolved.get("process_every_seconds"), 0.1, 30.0, 1.0)
    persist_configured = _clamp_float(resolved.get("track_persist_seconds"), 0.5, 30.0, 2.0)
    sahi_enabled_configured = _to_bool(resolved.get("sahi_enabled"), True)
    sahi_slice_height_configured = max(160, min(1600, _to_int(resolved.get("sahi_slice_height"), 640)))
    sahi_slice_width_configured = max(160, min(1600, _to_int(resolved.get("sahi_slice_width"), 640)))
    sahi_ov_h_configured = _clamp_float(resolved.get("sahi_overlap_height_ratio"), 0.05, 0.6, 0.25)
    sahi_ov_w_configured = _clamp_float(resolved.get("sahi_overlap_width_ratio"), 0.05, 0.6, 0.25)
    ocr_gate_configured = _clamp_float(resolved.get("ocr_conf"), 0.01, 1.0, 0.55)
    ocr_recal_enabled_configured = _to_bool(resolved.get("ocr_recalibrate_enabled"), True)
    ocr_min_quality_configured = _clamp_float(resolved.get("ocr_recal_min_quality"), 0.0, 1.0, 0.18)

    analytics_event = (
        Event.objects.filter(event_type__in=["speed", "parking", "flow"])
        .order_by("-occurred_at", "-id")
        .first()
    )
    plate_event = Event.objects.filter(event_type="plate").order_by("-occurred_at", "-id").first()

    analytics_extra = analytics_event.extra if isinstance(getattr(analytics_event, "extra", None), dict) else {}
    plate_extra = plate_event.extra if isinstance(getattr(plate_event, "extra", None), dict) else {}

    tracker_runtime = str(analytics_extra.get("tracker_backend") or "").strip().lower()
    if tracker_runtime not in {"simple_iou", "bytetrack", "botsort"}:
        tracker_runtime = tracker_configured
        tracker_source = "config"
    else:
        tracker_source = "event"

    persist_raw = analytics_extra.get("track_persist_seconds")
    persist_runtime = _clamp_float(persist_raw, 0.5, 30.0, persist_configured)
    persist_source = "event" if persist_raw is not None else "config"

    sahi_enabled_raw = analytics_extra.get("sahi_enabled")
    sahi_enabled_runtime = _to_bool(sahi_enabled_raw, bool(sahi_enabled_configured))
    sahi_source = "event" if sahi_enabled_raw is not None else "config"

    sahi_h_raw = analytics_extra.get("sahi_slice_height")
    sahi_h_runtime = max(160, min(1600, _to_int(sahi_h_raw, int(sahi_slice_height_configured))))
    sahi_w_raw = analytics_extra.get("sahi_slice_width")
    sahi_w_runtime = max(160, min(1600, _to_int(sahi_w_raw, int(sahi_slice_width_configured))))
    sahi_ov_h_raw = analytics_extra.get("sahi_overlap_height_ratio")
    sahi_ov_h_runtime = _clamp_float(sahi_ov_h_raw, 0.05, 0.6, float(sahi_ov_h_configured))
    sahi_ov_w_raw = analytics_extra.get("sahi_overlap_width_ratio")
    sahi_ov_w_runtime = _clamp_float(sahi_ov_w_raw, 0.05, 0.6, float(sahi_ov_w_configured))
    sahi_disabled_reason = str(analytics_extra.get("sahi_disabled_reason") or "").strip()

    ocr_gate_raw = plate_extra.get("ocr_conf_gate")
    ocr_gate_runtime = _clamp_float(ocr_gate_raw, 0.01, 1.0, ocr_gate_configured)
    ocr_gate_source = "event" if ocr_gate_raw is not None else "config"
    ocr_recal_raw = plate_extra.get("ocr_recalibrate_enabled")
    if ocr_recal_raw is None:
        ocr_recal_raw = plate_extra.get("ocr_recalibration_enabled")
    ocr_recal_runtime = _to_bool(ocr_recal_raw, bool(ocr_recal_enabled_configured))
    ocr_recal_source = "event" if ocr_recal_raw is not None else "config"
    ocr_raw_last = _to_float_or_none(plate_extra.get("ocr_conf_raw"))
    ocr_cal_last = _to_float_or_none(plate_extra.get("ocr_conf_calibrated"))
    ocr_final_last = _to_float_or_none(plate_extra.get("ocr_conf_final"))
    ocr_quality_last = _to_float_or_none(plate_extra.get("ocr_recalibration_quality"))
    ocr_min_quality_raw = plate_extra.get("ocr_recalibration_min_quality")
    ocr_min_quality_runtime = _clamp_float(
        ocr_min_quality_raw, 0.0, 1.0, ocr_min_quality_configured
    )

    default_profile = (os.getenv("MODEL_PROFILE") or "").strip() or "default"
    traffic_model_runtime = os.path.basename(
        str(analytics_extra.get("cnn_model") or os.getenv("TRAFFIC_MODEL_PATH") or "models/yolov8n.pt")
    )
    traffic_profile_runtime = str(analytics_extra.get("cnn_profile") or default_profile)
    plate_model_runtime = os.path.basename(
        str(plate_extra.get("cnn_model") or os.getenv("PLATE_MODEL_PATH") or "models/plate.pt")
    )
    plate_profile_runtime = str(plate_extra.get("cnn_profile") or default_profile)

    latest_time = None
    for ev in (analytics_event, plate_event):
        if ev and ev.occurred_at and (latest_time is None or ev.occurred_at > latest_time):
            latest_time = ev.occurred_at

    age_seconds = None
    if latest_time:
        age_seconds = max(0, int((now - latest_time).total_seconds()))

    return {
        "runtime_status": _runtime_status_from_age(age_seconds, process_every),
        "last_event_at": latest_time.isoformat() if latest_time else "",
        "last_event_age_seconds": age_seconds,
        "tracker_backend_configured": tracker_configured,
        "tracker_backend_runtime": tracker_runtime,
        "tracker_backend_source": tracker_source,
        "track_persist_seconds_configured": round(float(persist_configured), 2),
        "track_persist_seconds_runtime": round(float(persist_runtime), 2),
        "track_persist_seconds_source": persist_source,
        "sahi_enabled_configured": bool(sahi_enabled_configured),
        "sahi_enabled_runtime": bool(sahi_enabled_runtime),
        "sahi_source": sahi_source,
        "sahi_slice_height_configured": int(sahi_slice_height_configured),
        "sahi_slice_width_configured": int(sahi_slice_width_configured),
        "sahi_slice_height_runtime": int(sahi_h_runtime),
        "sahi_slice_width_runtime": int(sahi_w_runtime),
        "sahi_overlap_height_ratio_configured": round(float(sahi_ov_h_configured), 3),
        "sahi_overlap_width_ratio_configured": round(float(sahi_ov_w_configured), 3),
        "sahi_overlap_height_ratio_runtime": round(float(sahi_ov_h_runtime), 3),
        "sahi_overlap_width_ratio_runtime": round(float(sahi_ov_w_runtime), 3),
        "sahi_disabled_reason": sahi_disabled_reason,
        "ocr_conf_gate_configured": round(float(ocr_gate_configured), 4),
        "ocr_conf_gate_runtime": round(float(ocr_gate_runtime), 4),
        "ocr_conf_gate_source": ocr_gate_source,
        "ocr_recalibrate_enabled_configured": bool(ocr_recal_enabled_configured),
        "ocr_recalibrate_enabled_runtime": bool(ocr_recal_runtime),
        "ocr_recalibrate_source": ocr_recal_source,
        "ocr_recalibration_min_quality_configured": round(float(ocr_min_quality_configured), 4),
        "ocr_recalibration_min_quality_runtime": round(float(ocr_min_quality_runtime), 4),
        "ocr_conf_raw_last": round(float(ocr_raw_last), 4) if ocr_raw_last is not None else None,
        "ocr_conf_calibrated_last": round(float(ocr_cal_last), 4) if ocr_cal_last is not None else None,
        "ocr_conf_final_last": round(float(ocr_final_last), 4) if ocr_final_last is not None else None,
        "ocr_recalibration_quality_last": round(float(ocr_quality_last), 4)
        if ocr_quality_last is not None
        else None,
        "traffic_model_runtime": traffic_model_runtime,
        "traffic_profile_runtime": traffic_profile_runtime,
        "plate_model_runtime": plate_model_runtime,
        "plate_profile_runtime": plate_profile_runtime,
        "analytics_event_id": analytics_event.id if analytics_event else None,
        "plate_event_id": plate_event.id if plate_event else None,
    }


def _environment_runtime_snapshot(now: timezone.datetime) -> dict:
    _, _, resolved = _get_worker_resolved("environment")
    process_every = _clamp_float(resolved.get("process_every_seconds"), 0.2, 30.0, 2.0)
    cfg_enhance = _to_bool(
        resolved.get("image_enhance"),
        _to_bool(os.getenv("ENV_IMAGE_ENHANCE"), True),
    )
    sahi_enabled_configured = _to_bool(resolved.get("sahi_enabled"), True)
    sahi_slice_height_configured = max(160, min(1600, _to_int(resolved.get("sahi_slice_height"), 640)))
    sahi_slice_width_configured = max(160, min(1600, _to_int(resolved.get("sahi_slice_width"), 640)))
    sahi_ov_h_configured = _clamp_float(resolved.get("sahi_overlap_height_ratio"), 0.05, 0.6, 0.25)
    sahi_ov_w_configured = _clamp_float(resolved.get("sahi_overlap_width_ratio"), 0.05, 0.6, 0.25)

    env_event = (
        Event.objects.filter(event_type__in=["fire", "smoke", "temperature"])
        .order_by("-occurred_at", "-id")
        .first()
    )
    extra = env_event.extra if isinstance(getattr(env_event, "extra", None), dict) else {}

    default_profile = (os.getenv("MODEL_PROFILE") or "").strip() or "default"
    cnn_model_runtime = os.path.basename(
        str(extra.get("cnn_model") or os.getenv("FIRE_SMOKE_MODEL_PATH") or "models/fire_smoke.pt")
    )
    cnn_profile_runtime = str(extra.get("cnn_profile") or default_profile)
    image_enhance_runtime = _to_bool(extra.get("image_enhance"), cfg_enhance)
    sahi_enabled_raw = extra.get("sahi_enabled")
    sahi_enabled_runtime = _to_bool(sahi_enabled_raw, bool(sahi_enabled_configured))
    sahi_source = "event" if sahi_enabled_raw is not None else "config"
    sahi_h_runtime = max(
        160,
        min(1600, _to_int(extra.get("sahi_slice_height"), int(sahi_slice_height_configured))),
    )
    sahi_w_runtime = max(
        160,
        min(1600, _to_int(extra.get("sahi_slice_width"), int(sahi_slice_width_configured))),
    )
    sahi_ov_h_runtime = _clamp_float(
        extra.get("sahi_overlap_height_ratio"), 0.05, 0.6, float(sahi_ov_h_configured)
    )
    sahi_ov_w_runtime = _clamp_float(
        extra.get("sahi_overlap_width_ratio"), 0.05, 0.6, float(sahi_ov_w_configured)
    )
    sahi_disabled_reason = str(extra.get("sahi_disabled_reason") or "").strip()

    quality_raw = extra.get("vision_quality")
    try:
        quality_last = round(float(quality_raw), 1) if quality_raw is not None else None
    except (TypeError, ValueError):
        quality_last = None

    age_seconds = None
    if env_event and env_event.occurred_at:
        age_seconds = max(0, int((now - env_event.occurred_at).total_seconds()))

    return {
        "runtime_status": _runtime_status_from_age(age_seconds, process_every),
        "last_event_at": env_event.occurred_at.isoformat() if env_event and env_event.occurred_at else "",
        "last_event_age_seconds": age_seconds,
        "cnn_model_runtime": cnn_model_runtime,
        "cnn_profile_runtime": cnn_profile_runtime,
        "image_enhance_configured": bool(cfg_enhance),
        "image_enhance_runtime": bool(image_enhance_runtime),
        "sahi_enabled_configured": bool(sahi_enabled_configured),
        "sahi_enabled_runtime": bool(sahi_enabled_runtime),
        "sahi_source": sahi_source,
        "sahi_slice_height_configured": int(sahi_slice_height_configured),
        "sahi_slice_width_configured": int(sahi_slice_width_configured),
        "sahi_slice_height_runtime": int(sahi_h_runtime),
        "sahi_slice_width_runtime": int(sahi_w_runtime),
        "sahi_overlap_height_ratio_configured": round(float(sahi_ov_h_configured), 3),
        "sahi_overlap_width_ratio_configured": round(float(sahi_ov_w_configured), 3),
        "sahi_overlap_height_ratio_runtime": round(float(sahi_ov_h_runtime), 3),
        "sahi_overlap_width_ratio_runtime": round(float(sahi_ov_w_runtime), 3),
        "sahi_disabled_reason": sahi_disabled_reason,
        "vision_quality_last": quality_last,
        "event_id": env_event.id if env_event else None,
    }


def _personnel_runtime_snapshot(now: timezone.datetime) -> dict:
    _, _, resolved = _get_worker_resolved("personnel")
    process_every = _clamp_float(resolved.get("process_every_seconds"), 0.1, 30.0, 0.12)

    cfg_reid = _to_bool(resolved.get("reid_enabled"), True)
    cfg_gait = _to_bool(resolved.get("gait_enabled"), True)
    cfg_fusion_threshold = _clamp_float(resolved.get("fusion_threshold"), 0.1, 0.99, 0.58)

    person_event = (
        Event.objects.filter(event_type__in=["face", "entry", "exit", "fall", "crowd", "intrusion"])
        .order_by("-occurred_at", "-id")
        .first()
    )
    extra = person_event.extra if isinstance(getattr(person_event, "extra", None), dict) else {}

    default_profile = (os.getenv("MODEL_PROFILE") or "").strip() or "default"
    cnn_model_runtime = os.path.basename(
        str(extra.get("cnn_model") or os.getenv("PERSONNEL_MODEL_PATH") or "models/yolov8n.pt")
    )
    pose_model_runtime = os.path.basename(
        str(extra.get("pose_model") or os.getenv("POSE_MODEL_PATH") or "models/yolov8n-pose.pt")
    )
    if pose_model_runtime in {"", "."}:
        pose_model_runtime = os.path.basename(os.getenv("POSE_MODEL_PATH") or "models/yolov8n-pose.pt")
    cnn_profile_runtime = str(extra.get("cnn_profile") or default_profile)
    reid_runtime = _to_bool(extra.get("reid_enabled"), cfg_reid)
    gait_runtime = _to_bool(extra.get("gait_enabled"), cfg_gait)

    quality_raw = extra.get("vision_quality")
    try:
        quality_last = round(float(quality_raw), 1) if quality_raw is not None else None
    except (TypeError, ValueError):
        quality_last = None

    age_seconds = None
    if person_event and person_event.occurred_at:
        age_seconds = max(0, int((now - person_event.occurred_at).total_seconds()))

    return {
        "runtime_status": _runtime_status_from_age(age_seconds, process_every),
        "last_event_at": person_event.occurred_at.isoformat()
        if person_event and person_event.occurred_at
        else "",
        "last_event_age_seconds": age_seconds,
        "cnn_model_runtime": cnn_model_runtime,
        "pose_model_runtime": pose_model_runtime,
        "cnn_profile_runtime": cnn_profile_runtime,
        "reid_enabled_configured": bool(cfg_reid),
        "gait_enabled_configured": bool(cfg_gait),
        "fusion_threshold_configured": round(float(cfg_fusion_threshold), 2),
        "reid_enabled_runtime": bool(reid_runtime),
        "gait_enabled_runtime": bool(gait_runtime),
        "vision_quality_last": quality_last,
        "event_id": person_event.id if person_event else None,
    }


def _all_module_runtime_snapshots(now: timezone.datetime) -> dict:
    return {
        "traffic": _traffic_runtime_snapshot(now),
        "environment": _environment_runtime_snapshot(now),
        "personnel": _personnel_runtime_snapshot(now),
    }


def _module_runtime_alert_config():
    _, _, platform_cfg = _get_worker_resolved("platform")
    enabled = _to_bool(platform_cfg.get("module_runtime_alert_enabled"), True)
    cooldown_seconds = _clamp_float(
        platform_cfg.get("module_runtime_alert_cooldown_seconds"), 0.0, 3600.0, 300.0
    )
    emit_recovery = _to_bool(platform_cfg.get("module_runtime_emit_recovery"), True)
    return enabled, cooldown_seconds, emit_recovery


def _module_runtime_alert_level(status: str) -> int:
    key = str(status or "").strip().lower()
    if key == "offline":
        return 3
    if key == "stale":
        return 2
    return 1


def _get_runtime_virtual_device() -> Device:
    region, _ = Region.objects.get_or_create(
        code="runtime",
        defaults={"name": "Runtime"},
    )
    police_type, _ = PoliceType.objects.get_or_create(
        code="runtime",
        defaults={"name": "Runtime"},
    )
    device, _ = Device.objects.get_or_create(
        device_id="SYS-RUNTIME-0001",
        defaults={
            "name": "ModuleRuntime",
            "region": region,
            "police_type": police_type,
            "status": "online",
            "stream_url": "",
            "ip_address": None,
        },
    )
    return device


def _emit_module_runtime_event(
    *,
    scope: str,
    status: str,
    from_status: str,
    snapshot: dict,
    source: str,
):
    device = _get_runtime_virtual_device()
    key_scope = str(scope or "").strip().lower() or "unknown"
    key_status = str(status or "").strip().lower() or "unknown"
    prev = str(from_status or "").strip().lower()
    recovered = key_status == "online" and prev in {"stale", "offline"}
    label = f"runtime:{key_scope}:recovered" if recovered else f"runtime:{key_scope}:{key_status}"
    level = _module_runtime_alert_level(key_status)
    extra = {
        "runtime_alert": True,
        "runtime_scope": key_scope,
        "runtime_status": key_status,
        "runtime_prev_status": prev,
        "runtime_source": source,
        "runtime_recovered": recovered,
        "runtime_snapshot": snapshot if isinstance(snapshot, dict) else {},
    }
    return Event.objects.create(
        device=device,
        event_type="other",
        level=level,
        object_label=label,
        confidence=None,
        extra=extra,
    )


def _emit_module_runtime_alerts(snapshots: dict, *, source: str = "runtime"):
    if not isinstance(snapshots, dict) or not snapshots:
        return []
    enabled, cooldown_seconds, emit_recovery = _module_runtime_alert_config()
    if not enabled:
        return []

    emitted = []
    cooldown_ttl = int(round(cooldown_seconds))
    for scope in ("traffic", "environment", "personnel"):
        snap = snapshots.get(scope)
        if not isinstance(snap, dict):
            continue
        status = str(snap.get("runtime_status") or "").strip().lower()
        if status not in {"online", "stale", "offline"}:
            continue

        last_key = f"module_runtime:last_status:{scope}"
        prev = str(cache.get(last_key) or "").strip().lower()
        if prev not in {"online", "stale", "offline"}:
            prev = ""

        should_emit = False
        if status in {"stale", "offline"}:
            if prev != status:
                should_emit = True
            else:
                dedupe_key = f"module_runtime:alert:{scope}:{status}"
                if cooldown_ttl <= 0:
                    should_emit = True
                elif cache.add(dedupe_key, int(time.time()), cooldown_ttl):
                    should_emit = True
        elif status == "online" and emit_recovery and prev in {"stale", "offline"}:
            dedupe_key = f"module_runtime:alert:{scope}:recovered"
            if cooldown_ttl <= 0:
                should_emit = True
            elif cache.add(dedupe_key, int(time.time()), cooldown_ttl):
                should_emit = True

        if should_emit:
            event = _emit_module_runtime_event(
                scope=scope,
                status=status,
                from_status=prev,
                snapshot=snap,
                source=source,
            )
            emitted.append(event)
            if cooldown_ttl > 0 and status in {"stale", "offline"}:
                cache.set(f"module_runtime:alert:{scope}:{status}", int(time.time()), cooldown_ttl)
            if cooldown_ttl > 0 and status == "online":
                cache.set(f"module_runtime:alert:{scope}:recovered", int(time.time()), cooldown_ttl)

        cache.set(last_key, status, timeout=86400)

    return emitted


def _quality_alert_config():
    _, _, platform_cfg = _get_worker_resolved("platform")
    enabled = _to_bool(platform_cfg.get("quality_alert_enabled"), True)
    min_issues = max(1, min(10, _to_int(platform_cfg.get("quality_alert_min_issues"), 1)))
    cooldown_seconds = _clamp_float(
        platform_cfg.get("quality_alert_cooldown_seconds"), 10.0, 3600.0, 180.0
    )
    return enabled, min_issues, cooldown_seconds


def _quality_issue_level(issue: str) -> int:
    key = str(issue or "").strip().lower()
    if key == "frame_freeze":
        return 3
    if key in {"blur", "brightness_low", "brightness_high", "contrast_low"}:
        return 2
    return 1


def _quality_issue_label(issue: str) -> str:
    return {
        "brightness_low": "画面过暗",
        "brightness_high": "画面过亮",
        "contrast_low": "对比度过低",
        "blur": "画面模糊",
        "noise_high": "噪声过高",
        "color_cast": "偏色异常",
        "frame_freeze": "画面冻结",
    }.get(str(issue or "").strip().lower(), str(issue or "quality_issue"))


def _emit_quality_issue_alerts(
    *,
    source_event: Event,
    device: Device,
    quality_info: dict,
    source: str = "event_report",
) -> list[Event]:
    if not isinstance(quality_info, dict):
        return []
    issues = quality_info.get("issues")
    if not isinstance(issues, list):
        return []
    dedup_issues = []
    seen = set()
    for item in issues:
        token = str(item or "").strip().lower()
        if not token or token in seen:
            continue
        seen.add(token)
        dedup_issues.append(token)
    if not dedup_issues:
        return []

    enabled, min_issues, cooldown_seconds = _quality_alert_config()
    if not enabled or len(dedup_issues) < min_issues:
        return []

    emitted: list[Event] = []
    cooldown_ttl = int(round(cooldown_seconds))
    for issue in dedup_issues:
        dedupe_key = f"quality_alert:{device.device_id}:{issue}"
        if cooldown_ttl > 0 and not cache.add(dedupe_key, int(time.time()), cooldown_ttl):
            continue
        label = f"quality:{device.device_id}:{issue}"
        extra = {
            "quality_alert": True,
            "quality_issue": issue,
            "quality_issue_label": _quality_issue_label(issue),
            "quality_source": source,
            "quality_source_event_id": source_event.id,
            "quality_metrics": {
                "quality": quality_info.get("quality"),
                "brightness": quality_info.get("brightness"),
                "contrast": quality_info.get("contrast"),
                "sharpness": quality_info.get("sharpness"),
                "noise": quality_info.get("noise"),
                "color_cast": quality_info.get("color_cast"),
                "freeze_similarity": quality_info.get("freeze_similarity"),
                "freeze_streak": quality_info.get("freeze_streak"),
            },
        }
        emitted.append(
            Event.objects.create(
                device=device,
                event_type="other",
                level=_quality_issue_level(issue),
                object_label=label,
                confidence=None,
                extra=extra,
            )
        )
    return emitted


@login_required
def traffic_stats(request):

    if request.method != "GET":

        return JsonResponse({"error": "method_not_allowed"}, status=405)


    now = timezone.now()
    today = timezone.localdate()
    yesterday = today - timezone.timedelta(days=1)

    plate_qs = Event.objects.filter(event_type="plate")
    speed_qs = Event.objects.filter(event_type="speed")
    flow_qs = Event.objects.filter(event_type="flow")
    parking_qs = Event.objects.filter(event_type="parking")

    plate_today_count = plate_qs.filter(occurred_at__date=today).count()
    plate_last_hour_count = plate_qs.filter(
        occurred_at__gte=now - timezone.timedelta(hours=1)
    ).count()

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

    flow_today_count = flow_qs.filter(occurred_at__date=today).count()
    flow_last_hour_count = flow_qs.filter(
        occurred_at__gte=now - timezone.timedelta(hours=1)
    ).count()

    current_hour = now.replace(minute=0, second=0, microsecond=0)
    flow_peak_window = "--"
    peak_count = -1
    for i in range(11, -1, -1):
        hour_start = current_hour - timezone.timedelta(hours=i)
        hour_end = hour_start + timezone.timedelta(hours=1)
        cnt = flow_qs.filter(occurred_at__gte=hour_start, occurred_at__lt=hour_end).count()
        if cnt > peak_count:
            peak_count = cnt
            flow_peak_window = f"{hour_start.strftime('%H:%M')}-{hour_end.strftime('%H:%M')}"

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
    donut_background = (
        f"conic-gradient(#22c55e 0 {normal_deg:.1f}deg, "
        f"#f97316 {normal_deg:.1f}deg {(normal_deg + parking_deg):.1f}deg, "
        f"#ff0000 {(normal_deg + parking_deg):.1f}deg 360deg)"
    )

    traffic_types = ["plate", "speed", "parking", "flow"]
    traffic_level_urgent = Event.objects.filter(event_type__in=traffic_types, level=3).count()
    traffic_level_major = Event.objects.filter(event_type__in=traffic_types, level=2).count()
    traffic_level_minor = Event.objects.filter(event_type__in=traffic_types, level=1).count()

    module_snapshots = _all_module_runtime_snapshots(now)
    _emit_module_runtime_alerts(module_snapshots, source="traffic_stats")
    traffic_runtime = module_snapshots.get("traffic", {})

    return JsonResponse(
        {
            "plate_today_count": plate_today_count,
            "plate_last_hour_count": plate_last_hour_count,
            "speed_today_avg": speed_today_avg,
            "speed_delta": speed_delta,
            "speed_trend": speed_trend,
            "speed_over_today_count": speed_over_today_count,
            "flow_today_count": flow_today_count,
            "flow_last_hour_count": flow_last_hour_count,
            "flow_peak_window": flow_peak_window,
            "parking_today_count": parking_today_count,
            "parking_last_hour_count": parking_last_hour_count,
            "traffic_normal_pct": normal_pct,
            "traffic_parking_pct": parking_pct,
            "traffic_over_pct": over_pct,
            "traffic_donut_background": donut_background,
            "traffic_level_urgent": traffic_level_urgent,
            "traffic_level_major": traffic_level_major,
            "traffic_level_minor": traffic_level_minor,
            "parking_threshold_seconds": int(os.getenv("PARKING_SECONDS", "180")),
            "speed_limit_kmh": float(os.getenv("SPEED_LIMIT_KMH", "60")),
            "flow_interval_seconds": float(os.getenv("TRAFFIC_PROCESS_EVERY", "1.0")),
            "runtime": traffic_runtime,
            "updated_at": now.isoformat(),
        }
    )


def _normalize_capture_like_url(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if "://:" in raw:
        raw = raw.replace("://:", "://127.0.0.1:", 1)
    lowered = raw.lower()
    if "/capture" not in lowered and "/stream" in lowered:
        raw = raw.replace("/stream", "/capture", 1)
    return raw


def _normalize_stream_url(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if "://:" in raw:
        raw = raw.replace("://:", "://127.0.0.1:", 1)
    if raw.startswith("/"):
        return raw
    if "://" not in raw:
        return raw
    try:
        parsed = urlparse(raw)
    except Exception:
        return ""
    if parsed.scheme in {"http", "https"} and (not parsed.netloc or not parsed.hostname):
        return ""
    return raw


def _use_test_video_mode() -> bool:
    return str(os.getenv("USE_TEST_VIDEO") or "").strip().lower() in {"1", "true", "yes", "on"}


def _overlay_base_url(
    *,
    env_url_key: str,
    env_host_key: str,
    env_port_key: str,
    default_port: int,
) -> str:
    raw = str(os.getenv(env_url_key) or "").strip()
    if not raw:
        host = str(os.getenv(env_host_key) or "127.0.0.1").strip() or "127.0.0.1"
        port = max(1, min(65535, _to_int(os.getenv(env_port_key), default_port)))
        raw = f"http://{host}:{port}"
    if "://:" in raw:
        raw = raw.replace("://:", "://127.0.0.1:", 1)
    raw = raw.rstrip("/")
    lowered = raw.lower()
    for suffix in ("/capture", "/stream", "/state"):
        if lowered.endswith(suffix):
            raw = raw[: -len(suffix)]
            break
    if "://" not in raw:
        raw = f"http://{raw.lstrip('/')}"
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return f"http://127.0.0.1:{default_port}"
    base_path = str(parsed.path or "").rstrip("/")
    return f"{parsed.scheme}://{parsed.netloc}{base_path}"


def _traffic_overlay_base_url() -> str:
    return _overlay_base_url(
        env_url_key="TRAFFIC_OVERLAY_URL",
        env_host_key="TRAFFIC_OVERLAY_HOST",
        env_port_key="TRAFFIC_OVERLAY_PORT",
        default_port=9200,
    )


def _environment_overlay_base_url() -> str:
    return _overlay_base_url(
        env_url_key="ENV_OVERLAY_URL",
        env_host_key="ENV_OVERLAY_HOST",
        env_port_key="ENV_OVERLAY_PORT",
        default_port=9303,
    )


def _traffic_overlay_url(path: str, device_id: str = "") -> str:
    clean_path = path if str(path or "").startswith("/") else f"/{path}"
    target = f"{_traffic_overlay_base_url()}{clean_path}"
    device = str(device_id or "").strip()
    if device:
        sep = "&" if "?" in target else "?"
        target = f"{target}{sep}device_id={quote(device)}"
    return target


def _environment_overlay_url(path: str, device_id: str = "") -> str:
    clean_path = path if str(path or "").startswith("/") else f"/{path}"
    target = f"{_environment_overlay_base_url()}{clean_path}"
    device = str(device_id or "").strip()
    if device:
        sep = "&" if "?" in target else "?"
        target = f"{target}{sep}device_id={quote(device)}"
    return target


def _traffic_capture_source_url(device_id: str = "") -> str:
    device = str(device_id or "").strip()
    prefer_env = _use_test_video_mode()
    if device and not prefer_env:
        row = Device.objects.filter(device_id=device).only("stream_url").first()
        if row and row.stream_url:
            normalized = _normalize_capture_like_url(str(row.stream_url))
            if normalized:
                return normalized
    for candidate in (
        os.getenv("TRAFFIC_CAPTURE_URL", ""),
        os.getenv("CAPTURE_URL", ""),
    ):
        normalized = _normalize_capture_like_url(candidate)
        if normalized:
            return normalized
    if prefer_env:
        return ""
    if device:
        row = Device.objects.filter(device_id=device).only("stream_url").first()
        if row and row.stream_url:
            normalized = _normalize_capture_like_url(str(row.stream_url))
            if normalized:
                return normalized
    return ""


def _traffic_stream_source_url(device_id: str = "") -> str:
    device = str(device_id or "").strip()
    prefer_env = _use_test_video_mode()
    if device and not prefer_env:
        row = Device.objects.filter(device_id=device).only("stream_url").first()
        if row and row.stream_url:
            normalized = _normalize_stream_url(str(row.stream_url))
            if normalized:
                return normalized
    for candidate in (
        os.getenv("TRAFFIC_STREAM_URL", ""),
        os.getenv("STREAM_URL", ""),
    ):
        normalized = _normalize_stream_url(candidate)
        if normalized:
            return normalized
    if prefer_env:
        return ""
    if device:
        row = Device.objects.filter(device_id=device).only("stream_url").first()
        if row and row.stream_url:
            normalized = _normalize_stream_url(str(row.stream_url))
            if normalized:
                return normalized
    return ""


def _environment_capture_source_url(device_id: str = "") -> str:
    device = str(device_id or "").strip()
    prefer_env = _use_test_video_mode()
    if device and not prefer_env:
        row = Device.objects.filter(device_id=device).only("stream_url").first()
        if row and row.stream_url:
            normalized = _normalize_capture_like_url(str(row.stream_url))
            if normalized:
                return normalized
    for candidate in (
        os.getenv("ENV_CAPTURE_URL", ""),
        os.getenv("ENV_STREAM_URL", ""),
        os.getenv("CAPTURE_URL", ""),
    ):
        normalized = _normalize_capture_like_url(candidate)
        if normalized:
            return normalized
    if prefer_env:
        return ""
    if device:
        row = Device.objects.filter(device_id=device).only("stream_url").first()
        if row and row.stream_url:
            normalized = _normalize_capture_like_url(str(row.stream_url))
            if normalized:
                return normalized
    return ""


def _environment_stream_source_url(device_id: str = "") -> str:
    device = str(device_id or "").strip()
    prefer_env = _use_test_video_mode()
    if device and not prefer_env:
        row = Device.objects.filter(device_id=device).only("stream_url").first()
        if row and row.stream_url:
            normalized = _normalize_stream_url(str(row.stream_url))
            if normalized:
                return normalized
    for candidate in (
        os.getenv("ENV_STREAM_URL", ""),
        os.getenv("STREAM_URL", ""),
    ):
        normalized = _normalize_stream_url(candidate)
        if normalized:
            return normalized
    if prefer_env:
        return ""
    if device:
        row = Device.objects.filter(device_id=device).only("stream_url").first()
        if row and row.stream_url:
            normalized = _normalize_stream_url(str(row.stream_url))
            if normalized:
                return normalized
    return ""


def _personnel_overlay_base_url() -> str:
    raw = str(os.getenv("PERSONNEL_OVERLAY_URL") or "").strip()
    if not raw:
        host = str(os.getenv("PERSONNEL_OVERLAY_HOST") or "127.0.0.1").strip() or "127.0.0.1"
        port = max(1, min(65535, _to_int(os.getenv("PERSONNEL_OVERLAY_PORT"), 9302)))
        raw = f"http://{host}:{port}"
    if "://:" in raw:
        raw = raw.replace("://:", "://127.0.0.1:", 1)
    raw = raw.rstrip("/")
    lowered = raw.lower()
    for suffix in ("/capture", "/stream", "/state"):
        if lowered.endswith(suffix):
            raw = raw[: -len(suffix)]
            break
    if "://" not in raw:
        raw = f"http://{raw.lstrip('/')}"
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return "http://127.0.0.1:9302"
    base_path = str(parsed.path or "").rstrip("/")
    return f"{parsed.scheme}://{parsed.netloc}{base_path}"


def _personnel_overlay_url(path: str, device_id: str = "") -> str:
    clean_path = path if str(path or "").startswith("/") else f"/{path}"
    target = f"{_personnel_overlay_base_url()}{clean_path}"
    device = str(device_id or "").strip()
    if device:
        sep = "&" if "?" in target else "?"
        target = f"{target}{sep}device_id={quote(device)}"
    return target


def _personnel_capture_source_url(device_id: str = "") -> str:
    device = str(device_id or "").strip()
    prefer_env = _use_test_video_mode()
    if device and not prefer_env:
        row = Device.objects.filter(device_id=device).only("stream_url").first()
        if row and row.stream_url:
            normalized = _normalize_capture_like_url(str(row.stream_url))
            if normalized:
                return normalized

    for candidate in (
        os.getenv("PERSONNEL_CAPTURE_URL", ""),
        os.getenv("PERSONNEL_STREAM_URL", ""),
        os.getenv("CAPTURE_URL", ""),
    ):
        normalized = _normalize_capture_like_url(candidate)
        if normalized:
            return normalized
    if prefer_env:
        return ""
    if device:
        row = Device.objects.filter(device_id=device).only("stream_url").first()
        if row and row.stream_url:
            normalized = _normalize_capture_like_url(str(row.stream_url))
            if normalized:
                return normalized
    return ""


def _personnel_stream_source_url(device_id: str = "") -> str:
    device = str(device_id or "").strip()
    prefer_env = _use_test_video_mode()
    if device and not prefer_env:
        row = Device.objects.filter(device_id=device).only("stream_url").first()
        if row and row.stream_url:
            normalized = _normalize_stream_url(str(row.stream_url))
            if normalized:
                return normalized
    for candidate in (
        os.getenv("PERSONNEL_STREAM_URL", ""),
        os.getenv("STREAM_URL", ""),
    ):
        normalized = _normalize_stream_url(candidate)
        if normalized:
            return normalized
    if prefer_env:
        return ""
    if device:
        row = Device.objects.filter(device_id=device).only("stream_url").first()
        if row and row.stream_url:
            normalized = _normalize_stream_url(str(row.stream_url))
            if normalized:
                return normalized
    return ""


_ALERTS_REALTIME_CACHE_PREFIX = "alerts_realtime:last:"
_ALERTS_REALTIME_MODEL_LOCK = threading.Lock()
_ALERTS_REALTIME_MODELS: dict[str, object | None] = {
    "general": None,
    "fire_smoke": None,
}
_ALERTS_REALTIME_MODEL_SOURCES: dict[str, str] = {
    "general": "",
    "fire_smoke": "",
}
_ALERTS_REALTIME_MODEL_LOAD_ERROR = ""
_ALERTS_REALTIME_MODEL_RETRY_AT = 0.0
_ALERTS_REALTIME_VEHICLE_LABELS = {
    "vehicle",
    "car",
    "bus",
    "truck",
    "motorcycle",
    "motorbike",
    "bicycle",
    "bike",
    "train",
}
_ALERTS_REALTIME_PERSON_LABELS = {"person", "human", "pedestrian"}
_ALERTS_REALTIME_FIRE_LABELS = {"fire", "flame", "blaze", "火", "火焰", "火情"}
_ALERTS_REALTIME_SMOKE_LABELS = {"smoke", "fume", "smog", "烟", "烟雾"}
_ALERTS_REALTIME_LABEL_CN = {
    "vehicle": "车辆",
    "person": "人员",
    "fire": "火焰",
    "smoke": "烟雾",
}
_ALERTS_REALTIME_DRAW_COLOR = {
    "vehicle": (0, 200, 255),
    "person": (72, 220, 72),
    "fire": (0, 0, 255),
    "smoke": (0, 165, 255),
}
_ALERTS_REALTIME_VIDEO_EXTENSIONS = {".mp4", ".webm", ".ogv", ".mov", ".m4v", ".avi"}
_ALERTS_REALTIME_VIDEO_LOCK = threading.Lock()
_ALERTS_REALTIME_VIDEO_PLAYERS: dict[str, dict[str, object]] = {}
_ALERTS_REALTIME_RECORDINGS_DIR = "realtime_recordings"
_ALERTS_REALTIME_RECORDINGS_PAGE_SIZE = 5
_ALERTS_REALTIME_RECORDING_CONTENT_TYPES = {
    "video/mp4",
    "video/webm",
    "video/ogg",
    "video/quicktime",
    "video/x-msvideo",
    "application/octet-stream",
}


def _alerts_realtime_cache_key(device_id: str = "") -> str:
    token = str(device_id or "").strip() or "__default__"
    return f"{_ALERTS_REALTIME_CACHE_PREFIX}{token}"


def _alerts_realtime_iter_model_candidates(*values: str):
    seen: set[str] = set()
    for value in values:
        raw = str(value or "").strip()
        if not raw or raw in seen:
            continue
        seen.add(raw)
        path = Path(raw)
        if not path.is_absolute():
            abs_path = (Path(settings.BASE_DIR) / raw).resolve()
            if abs_path.exists():
                resolved = str(abs_path)
                if resolved not in seen:
                    seen.add(resolved)
                    yield resolved
                continue
        yield raw


def _alerts_realtime_load_yolo(candidates) -> tuple[object | None, str, str]:
    if YOLO is None:
        return None, "", "yolo_missing"
    last_error = ""
    for candidate in candidates:
        try:
            model = YOLO(candidate)
            return model, str(candidate), ""
        except Exception as exc:
            last_error = f"{candidate}: {exc}"
    return None, "", last_error or "load_failed"


def _alerts_realtime_get_models() -> tuple[object | None, object | None, str]:
    global _ALERTS_REALTIME_MODEL_LOAD_ERROR
    global _ALERTS_REALTIME_MODEL_RETRY_AT
    now_ts = time.time()
    with _ALERTS_REALTIME_MODEL_LOCK:
        general_model = _ALERTS_REALTIME_MODELS.get("general")
        fire_smoke_model = _ALERTS_REALTIME_MODELS.get("fire_smoke")
        if general_model is not None and fire_smoke_model is not None:
            return general_model, fire_smoke_model, ""
        if now_ts < float(_ALERTS_REALTIME_MODEL_RETRY_AT or 0):
            return general_model, fire_smoke_model, _ALERTS_REALTIME_MODEL_LOAD_ERROR

        errors: list[str] = []
        if general_model is None:
            general_candidates = list(
                _alerts_realtime_iter_model_candidates(
                    os.getenv("ALERTS_REALTIME_GENERAL_MODEL_PATH", ""),
                    os.getenv("TRAFFIC_MODEL_PATH", ""),
                    os.getenv("PERSONNEL_MODEL_PATH", ""),
                    "models/yolov8n.pt",
                    "models/yolov8s.pt",
                    "yolo11s.pt",
                )
            )
            loaded_model, loaded_source, err = _alerts_realtime_load_yolo(general_candidates)
            if loaded_model is not None:
                _ALERTS_REALTIME_MODELS["general"] = loaded_model
                _ALERTS_REALTIME_MODEL_SOURCES["general"] = loaded_source
                general_model = loaded_model
            elif err:
                errors.append(f"general_model:{err}")

        if fire_smoke_model is None:
            fire_candidates = list(
                _alerts_realtime_iter_model_candidates(
                    os.getenv("ALERTS_REALTIME_FIRE_SMOKE_MODEL_PATH", ""),
                    os.getenv("FIRE_SMOKE_MODEL_PATH", ""),
                    "models/fire_smoke.pt",
                    "models/fire_smoke.yolov5.pt",
                )
            )
            loaded_model, loaded_source, err = _alerts_realtime_load_yolo(fire_candidates)
            if loaded_model is not None:
                _ALERTS_REALTIME_MODELS["fire_smoke"] = loaded_model
                _ALERTS_REALTIME_MODEL_SOURCES["fire_smoke"] = loaded_source
                fire_smoke_model = loaded_model
            elif err:
                errors.append(f"fire_smoke_model:{err}")

        if errors:
            _ALERTS_REALTIME_MODEL_LOAD_ERROR = " | ".join(errors)
            _ALERTS_REALTIME_MODEL_RETRY_AT = now_ts + 8.0
        else:
            _ALERTS_REALTIME_MODEL_LOAD_ERROR = ""
            _ALERTS_REALTIME_MODEL_RETRY_AT = 0.0

        return general_model, fire_smoke_model, _ALERTS_REALTIME_MODEL_LOAD_ERROR


def _alerts_realtime_capture_source_url(device_id: str = "") -> str:
    device = str(device_id or "").strip()
    if device:
        row = Device.objects.filter(device_id=device).only("stream_url").first()
        if row and row.stream_url:
            normalized = _normalize_stream_url(str(row.stream_url))
            if normalized:
                return normalized

    prefer_env = _use_test_video_mode()
    for candidate in (
        os.getenv("ALERTS_REALTIME_STREAM_URL", ""),
        os.getenv("ALERTS_REALTIME_CAPTURE_URL", ""),
        os.getenv("CAPTURE_URL", ""),
    ):
        normalized = _normalize_stream_url(candidate)
        if normalized:
            return normalized

    if prefer_env:
        return ""

    if device:
        row = Device.objects.filter(device_id=device).only("stream_url").first()
        if row and row.stream_url:
            normalized = _normalize_stream_url(str(row.stream_url))
            if normalized:
                return normalized
    return ""


def _alerts_realtime_capture_fallback_url(device_id: str = "", source_url: str = "") -> str:
    base = str(source_url or "").strip() or _alerts_realtime_capture_source_url(device_id)
    capture_like = _normalize_capture_like_url(base)
    if capture_like and capture_like != base:
        return capture_like

    for candidate in (
        os.getenv("ALERTS_REALTIME_CAPTURE_URL", ""),
        os.getenv("CAPTURE_URL", ""),
    ):
        normalized = _normalize_capture_like_url(candidate)
        if normalized and normalized != base:
            return normalized
    return ""


def _alerts_realtime_source_local_video_path(source_url: str) -> str:
    raw = str(source_url or "").strip()
    if not raw:
        return ""

    candidates: list[Path] = []
    lowered = raw.lower()
    media_prefix = str(settings.MEDIA_URL or "/media/").strip()
    if media_prefix and raw.startswith(media_prefix):
        rel = raw[len(media_prefix) :].lstrip("/\\")
        if rel:
            candidates.append((Path(settings.MEDIA_ROOT) / rel).resolve())
    if raw.startswith("/media/"):
        rel = raw[len("/media/") :].lstrip("/\\")
        if rel:
            candidates.append((Path(settings.MEDIA_ROOT) / rel).resolve())

    path_obj = Path(raw)
    if path_obj.is_absolute():
        candidates.append(path_obj)
    else:
        candidates.append((Path(settings.BASE_DIR) / raw).resolve())
        candidates.append((Path(settings.MEDIA_ROOT) / raw).resolve())

    for candidate in candidates:
        try:
            if candidate.exists() and candidate.is_file():
                if candidate.suffix.lower() in _ALERTS_REALTIME_VIDEO_EXTENSIONS:
                    return str(candidate)
        except Exception:
            continue
    return ""


def _alerts_realtime_is_video_source(source_url: str) -> bool:
    raw = str(source_url or "").strip()
    if not raw:
        return False
    local_video_path = _alerts_realtime_source_local_video_path(raw)
    if local_video_path:
        return True
    lowered = raw.lower()
    if any(
        lowered.startswith(prefix)
        for prefix in ("rtsp://", "rtmp://")
    ):
        return True
    if any(token in lowered for token in ("/stream", ".m3u8", ".flv", ".ts", ".mjpeg")):
        return True
    return any(lowered.endswith(ext) for ext in _ALERTS_REALTIME_VIDEO_EXTENSIONS)


def _alerts_realtime_capture_video_frame(device_id: str, source_url: str):
    if cv2 is None:
        return None
    key = str(device_id or "").strip() or "__default__"
    source_path = _alerts_realtime_source_local_video_path(source_url) or str(source_url or "").strip()
    if not source_path:
        return None

    now_ts = time.time()
    with _ALERTS_REALTIME_VIDEO_LOCK:
        stale_keys = []
        for cache_key, entry in _ALERTS_REALTIME_VIDEO_PLAYERS.items():
            last_used = float(entry.get("last_used_ts") or 0.0)
            if now_ts - last_used > 300.0:
                stale_keys.append(cache_key)
        for stale_key in stale_keys:
            entry = _ALERTS_REALTIME_VIDEO_PLAYERS.pop(stale_key, None)
            cap = entry.get("cap") if isinstance(entry, dict) else None
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass

        entry = _ALERTS_REALTIME_VIDEO_PLAYERS.get(key)
        cap = entry.get("cap") if isinstance(entry, dict) else None
        current_source = str(entry.get("source") or "") if isinstance(entry, dict) else ""
        if (
            cap is None
            or current_source != source_path
            or not bool(getattr(cap, "isOpened", lambda: False)())
        ):
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
            cap = cv2.VideoCapture(source_path)
            try:
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            except Exception:
                pass
            _ALERTS_REALTIME_VIDEO_PLAYERS[key] = {
                "source": source_path,
                "cap": cap,
                "last_used_ts": now_ts,
            }
        else:
            entry["last_used_ts"] = now_ts

        if cap is None or not bool(getattr(cap, "isOpened", lambda: False)()):
            return None

        ok, frame = cap.read()
        if not ok or frame is None:
            try:
                cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            except Exception:
                pass
            ok, frame = cap.read()
            if not ok or frame is None:
                try:
                    cap.release()
                except Exception:
                    pass
                cap = cv2.VideoCapture(source_path)
                try:
                    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                except Exception:
                    pass
                _ALERTS_REALTIME_VIDEO_PLAYERS[key] = {
                    "source": source_path,
                    "cap": cap,
                    "last_used_ts": time.time(),
                }
                ok, frame = cap.read()
                if not ok or frame is None:
                    return None

        state = _ALERTS_REALTIME_VIDEO_PLAYERS.get(key)
        if isinstance(state, dict):
            state["last_used_ts"] = time.time()
        return frame


def _alerts_realtime_capture_frame(device_id: str, source_url: str, fallback_url: str = ""):
    if cv2 is None or np is None:
        return None, "opencv_numpy_missing"
    target = str(source_url or "").strip()
    if not target:
        return None, "capture_url_missing"

    if _alerts_realtime_is_video_source(target):
        frame = _alerts_realtime_capture_video_frame(device_id, target)
        if frame is not None:
            return frame, ""
        fallback = str(fallback_url or "").strip()
        if fallback and fallback != target:
            try:
                content, _ = _http_fetch_bytes(fallback, timeout=3.0)
                if _looks_like_jpeg(content):
                    image = _alerts_realtime_decode_jpeg(content)
                    if image is not None:
                        return image, ""
            except (HTTPError, URLError, TimeoutError, OSError, ValueError):
                pass
        return None, "video_read_failed"

    try:
        content, _ = _http_fetch_bytes(target, timeout=3.0)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
        return None, f"capture_fetch_failed:{exc}"
    if not _looks_like_jpeg(content):
        return None, "capture_not_jpeg"
    frame = _alerts_realtime_decode_jpeg(content)
    if frame is None:
        return None, "capture_decode_failed"
    return frame, ""


def _alerts_realtime_decode_jpeg(content: bytes):
    if cv2 is None or np is None or not content:
        return None
    try:
        data = np.frombuffer(content, dtype=np.uint8)
        return cv2.imdecode(data, cv2.IMREAD_COLOR)
    except Exception:
        return None


def _alerts_realtime_limit_frame_size(frame):
    if cv2 is None or frame is None:
        return frame
    try:
        height, width = frame.shape[:2]
    except Exception:
        return frame
    if width <= 0 or height <= 0:
        return frame

    max_width = max(320, min(1920, _to_int(os.getenv("ALERTS_REALTIME_FRAME_MAX_WIDTH"), 960)))
    if width <= max_width:
        return frame

    scale = float(max_width) / float(width)
    target_height = max(2, int(round(float(height) * scale)))
    try:
        return cv2.resize(frame, (int(max_width), int(target_height)), interpolation=cv2.INTER_AREA)
    except Exception:
        return frame


def _alerts_realtime_norm_label(label: str) -> str:
    text = str(label or "").strip().lower()
    if not text:
        return ""
    compact = re.sub(r"[\s_\-]+", "", text)
    return compact


def _alerts_realtime_label_from_names(names, cls_id: int) -> str:
    if isinstance(names, dict):
        return str(names.get(cls_id, cls_id))
    if isinstance(names, (list, tuple)) and 0 <= cls_id < len(names):
        return str(names[cls_id])
    return str(cls_id)


def _alerts_realtime_parse_class_ids(env_key: str) -> set[int]:
    out: set[int] = set()
    raw = str(os.getenv(env_key) or "").strip()
    if not raw:
        return out
    for token in raw.split(","):
        text = token.strip()
        if not text:
            continue
        try:
            out.add(int(float(text)))
        except (TypeError, ValueError):
            continue
    return out


def _alerts_realtime_predict_boxes(
    model,
    frame,
    *,
    conf: float,
    imgsz: int,
    max_det: int,
) -> list[dict]:
    if model is None:
        return []
    try:
        results = model.predict(
            source=frame,
            conf=float(conf),
            imgsz=int(imgsz),
            max_det=int(max_det),
            verbose=False,
        )
    except Exception:
        return []
    if not results:
        return []
    result = results[0]
    boxes = getattr(result, "boxes", None)
    if boxes is None:
        return []
    try:
        cls_values = boxes.cls.tolist()
        conf_values = boxes.conf.tolist()
        xyxy_values = boxes.xyxy.tolist()
    except Exception:
        return []
    names = getattr(result, "names", {}) or {}
    h, w = frame.shape[:2]
    parsed = []
    total = min(len(xyxy_values), len(conf_values))
    for idx in range(total):
        try:
            cls_id = int(cls_values[idx]) if idx < len(cls_values) else -1
        except (TypeError, ValueError):
            cls_id = -1
        raw_label = _alerts_realtime_label_from_names(names, cls_id)
        try:
            x1, y1, x2, y2 = xyxy_values[idx]
        except Exception:
            continue
        try:
            conf_val = float(conf_values[idx])
        except (TypeError, ValueError):
            conf_val = 0.0
        x1 = max(0, min(w - 1, int(round(float(x1)))))
        y1 = max(0, min(h - 1, int(round(float(y1)))))
        x2 = max(0, min(w - 1, int(round(float(x2)))))
        y2 = max(0, min(h - 1, int(round(float(y2)))))
        if x2 <= x1 or y2 <= y1:
            continue
        parsed.append(
            {
                "cls_id": cls_id,
                "raw_label": str(raw_label),
                "conf": conf_val,
                "bbox": [x1, y1, x2, y2],
            }
        )
    return parsed


def _alerts_realtime_fire_smoke_kind(raw_label: str, cls_id: int) -> str:
    fire_ids = _alerts_realtime_parse_class_ids("ALERTS_REALTIME_FIRE_CLASS_IDS")
    smoke_ids = _alerts_realtime_parse_class_ids("ALERTS_REALTIME_SMOKE_CLASS_IDS")
    if not fire_ids:
        fire_ids = _alerts_realtime_parse_class_ids("FIRE_CLASS_IDS")
    if not smoke_ids:
        smoke_ids = _alerts_realtime_parse_class_ids("SMOKE_CLASS_IDS")
    if cls_id in fire_ids:
        return "fire"
    if cls_id in smoke_ids:
        return "smoke"

    normalized = _alerts_realtime_norm_label(raw_label)
    if not normalized:
        return ""
    if normalized in _ALERTS_REALTIME_FIRE_LABELS:
        return "fire"
    if normalized in _ALERTS_REALTIME_SMOKE_LABELS:
        return "smoke"
    if any(token in normalized for token in ("fire", "flame", "blaze")):
        return "fire"
    if any(token in normalized for token in ("smoke", "fume", "smog")):
        return "smoke"
    return ""


def _alerts_realtime_classify_general(raw_label: str) -> str:
    normalized = _alerts_realtime_norm_label(raw_label)
    if not normalized:
        return ""
    if normalized in _ALERTS_REALTIME_PERSON_LABELS or "person" in normalized:
        return "person"
    if normalized in _ALERTS_REALTIME_VEHICLE_LABELS:
        return "vehicle"
    if any(token in normalized for token in ("car", "bus", "truck", "motor", "bicycle", "bike", "train", "vehicle")):
        return "vehicle"
    return ""


def _alerts_realtime_build_payload(
    device_id: str,
    detections: list[dict],
    model_error: str = "",
    *,
    model_ready: bool = True,
) -> dict:
    vehicle_count = sum(1 for item in detections if item.get("kind") == "vehicle")
    person_count = sum(1 for item in detections if item.get("kind") == "person")
    fire_count = sum(1 for item in detections if item.get("kind") == "fire")
    smoke_count = sum(1 for item in detections if item.get("kind") == "smoke")
    fire_smoke_count = fire_count + smoke_count
    total_count = len(detections)
    serialized = []
    for item in detections[:80]:
        bbox = item.get("bbox") or [0, 0, 0, 0]
        serialized.append(
            {
                "kind": item.get("kind") or "",
                "label": _ALERTS_REALTIME_LABEL_CN.get(str(item.get("kind") or ""), str(item.get("kind") or "")),
                "raw_label": str(item.get("raw_label") or ""),
                "confidence": round(float(item.get("conf") or 0.0), 4),
                "bbox": [int(bbox[0]), int(bbox[1]), int(bbox[2]), int(bbox[3])],
            }
        )
    return {
        "updated_at": timezone.now().isoformat(),
        "device_id": str(device_id or "").strip(),
        "vehicle_count": vehicle_count,
        "person_count": person_count,
        "fire_count": fire_count,
        "smoke_count": smoke_count,
        "fire_smoke_count": fire_smoke_count,
        "total_count": total_count,
        "detections": serialized,
        "model_error": str(model_error or ""),
        "model_ready": bool(model_ready),
    }


def _alerts_realtime_store_payload(device_id: str, payload: dict) -> dict:
    data = dict(payload or {})
    data["updated_at"] = str(data.get("updated_at") or timezone.now().isoformat())
    data["device_id"] = str(device_id or "").strip()
    model_ready = bool(data.get("model_ready", True))
    data["ok"] = model_ready
    data["source"] = "realtime_yolo" if model_ready else "realtime_model_unavailable"
    cache.set(_alerts_realtime_cache_key(device_id), data, timeout=120)
    return data


def _alerts_realtime_cached_payload(device_id: str) -> dict:
    cached = cache.get(_alerts_realtime_cache_key(device_id))
    if isinstance(cached, dict):
        return dict(cached)
    return {}


def _alerts_realtime_payload_age_seconds(payload: dict) -> float | None:
    if not isinstance(payload, dict):
        return None
    raw_updated = str(payload.get("updated_at") or "").strip()
    if not raw_updated:
        return None
    parsed = parse_datetime(raw_updated)
    if parsed is None:
        return None
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, timezone.get_current_timezone())
    age = (timezone.now() - parsed).total_seconds()
    return max(0.0, float(age))


def _alerts_realtime_draw_overlay(frame, payload: dict, device_id: str = ""):
    if cv2 is None:
        return frame
    view = frame.copy()
    data = payload if isinstance(payload, dict) else {}
    detections = data.get("detections") if isinstance(data.get("detections"), list) else []

    for item in detections:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "")
        bbox = item.get("bbox")
        if not (isinstance(bbox, list) and len(bbox) == 4):
            continue
        try:
            x1, y1, x2, y2 = [int(v) for v in bbox]
        except Exception:
            continue
        color = _ALERTS_REALTIME_DRAW_COLOR.get(kind, (192, 192, 192))
        cv2.rectangle(view, (x1, y1), (x2, y2), color, 2, cv2.LINE_AA)
        confidence = float(item.get("confidence", item.get("conf", 0.0)) or 0.0)
        label_name = _ALERTS_REALTIME_LABEL_CN.get(kind, kind or "obj")
        label = f"{label_name} {confidence:.2f}"
        label_y = y1 - 8 if y1 > 18 else y1 + 16
        cv2.putText(
            view,
            label,
            (max(4, x1), label_y),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.5,
            color,
            2,
            cv2.LINE_AA,
        )

    header = (
        f"veh:{int(data.get('vehicle_count') or 0)} "
        f"person:{int(data.get('person_count') or 0)} "
        f"fire:{int(data.get('fire_count') or 0)} "
        f"smoke:{int(data.get('smoke_count') or 0)}"
    )
    device_text = str(device_id or data.get("device_id") or "").strip() or "default"
    cv2.putText(
        view,
        f"{device_text} {header}",
        (12, 26),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.65,
        (255, 255, 255),
        2,
        cv2.LINE_AA,
    )
    return view


def _alerts_realtime_detect_frame(frame, *, device_id: str = "", draw: bool = True) -> tuple[object, dict]:
    detections: list[dict] = []
    model_error = ""

    general_model, fire_smoke_model, load_error = _alerts_realtime_get_models()
    if load_error:
        model_error = load_error

    traffic_conf = _clamp_float(
        os.getenv("ALERTS_REALTIME_TRAFFIC_CONF"),
        0.01,
        0.99,
        _clamp_float(os.getenv("TRAFFIC_CONF"), 0.01, 0.99, 0.35),
    )
    fire_smoke_conf = _clamp_float(
        os.getenv("ALERTS_REALTIME_FIRE_SMOKE_CONF"),
        0.01,
        0.99,
        min(
            _clamp_float(os.getenv("FIRE_CONF"), 0.01, 0.99, 0.6),
            _clamp_float(os.getenv("SMOKE_CONF"), 0.01, 0.99, 0.6),
        ),
    )
    imgsz = max(320, min(1280, _to_int(os.getenv("ALERTS_REALTIME_IMGSZ"), 640)))
    max_det = max(5, min(200, _to_int(os.getenv("ALERTS_REALTIME_MAX_DET"), 80)))

    general_boxes = _alerts_realtime_predict_boxes(
        general_model,
        frame,
        conf=traffic_conf,
        imgsz=imgsz,
        max_det=max_det,
    )
    for item in general_boxes:
        kind = _alerts_realtime_classify_general(str(item.get("raw_label") or ""))
        if not kind:
            continue
        detections.append(
            {
                "kind": kind,
                "raw_label": str(item.get("raw_label") or ""),
                "conf": float(item.get("conf") or 0.0),
                "bbox": item.get("bbox") or [0, 0, 0, 0],
            }
        )

    fire_smoke_boxes = _alerts_realtime_predict_boxes(
        fire_smoke_model,
        frame,
        conf=fire_smoke_conf,
        imgsz=imgsz,
        max_det=max_det,
    )
    for item in fire_smoke_boxes:
        kind = _alerts_realtime_fire_smoke_kind(
            str(item.get("raw_label") or ""),
            int(item.get("cls_id") or -1),
        )
        if kind not in {"fire", "smoke"}:
            continue
        detections.append(
            {
                "kind": kind,
                "raw_label": str(item.get("raw_label") or ""),
                "conf": float(item.get("conf") or 0.0),
                "bbox": item.get("bbox") or [0, 0, 0, 0],
            }
        )

    detections.sort(key=lambda x: float(x.get("conf") or 0.0), reverse=True)
    model_ready = bool(general_model is not None or fire_smoke_model is not None)
    payload = _alerts_realtime_build_payload(
        device_id,
        detections,
        model_error=model_error,
        model_ready=model_ready,
    )

    if not draw or cv2 is None:
        return frame, payload

    view = _alerts_realtime_draw_overlay(frame, payload, device_id=device_id)
    return view, payload


def _alerts_realtime_refresh_once(device_id: str) -> tuple[dict, str]:
    source_url = _alerts_realtime_capture_source_url(device_id)
    if not source_url:
        return {}, "capture_url_missing"
    fallback_url = _alerts_realtime_capture_fallback_url(device_id, source_url)
    frame, frame_error = _alerts_realtime_capture_frame(device_id, source_url, fallback_url=fallback_url)
    if frame is None:
        return {}, str(frame_error or "capture_frame_failed")
    frame = _alerts_realtime_limit_frame_size(frame)
    _, payload = _alerts_realtime_detect_frame(frame, device_id=device_id, draw=False)
    if not bool(payload.get("model_ready", True)):
        return {}, str(payload.get("model_error") or "model_unavailable")
    payload["capture_url"] = source_url
    return _alerts_realtime_store_payload(device_id, payload), ""


def _alerts_realtime_stream_response(device_id: str):
    source_url = _alerts_realtime_capture_source_url(device_id)
    if not source_url:
        return HttpResponse(
            b"alerts_realtime_capture_unavailable",
            content_type="text/plain; charset=utf-8",
            status=503,
        )
    fallback_url = _alerts_realtime_capture_fallback_url(device_id, source_url)

    device_key = str(device_id or "").strip().upper()
    source_lower = str(source_url or "").strip().lower()
    is_esp32_source = (
        device_key == "CAM-001"
        or (":81/" in source_lower and ("/stream" in source_lower or "/capture" in source_lower))
    )

    # ESP32 资源有限，默认低帧率避免进入实时告警页后占满连接导致设备页离线。
    fps_default = 4.0 if is_esp32_source else 16.0
    fps = _overlay_stream_fps("ALERTS_REALTIME_FPS", fps_default)
    if is_esp32_source:
        fps = min(fps, 4.0)
    if cv2 is None or np is None:
        if _alerts_realtime_is_video_source(source_url):
            return HttpResponse(
                b"alerts_realtime_opencv_required_for_video_source",
                content_type="text/plain; charset=utf-8",
                status=503,
            )
        return _capture_poll_stream_response(source_url, fps=fps)

    jpeg_quality = max(
        40,
        min(95, _to_int(os.getenv("ALERTS_REALTIME_JPEG_QUALITY"), 68)),
    )
    interval = 1.0 / max(1.0, float(fps))
    detect_default = min(2.0 if is_esp32_source else 6.0, fps)
    detect_fps = _overlay_stream_fps("ALERTS_REALTIME_DETECT_FPS", detect_default)
    if is_esp32_source:
        detect_fps = min(detect_fps, 2.0)
    detect_interval = 1.0 / max(1.0, float(detect_fps))

    def _iter_stream():
        last_payload = _alerts_realtime_cached_payload(device_id)
        last_detect_ts = 0.0
        while True:
            begin_ts = time.time()
            try:
                frame, frame_error = _alerts_realtime_capture_frame(
                    device_id,
                    source_url,
                    fallback_url=fallback_url,
                )
                if frame is None:
                    raise ValueError(frame_error or "capture_frame_failed")
                frame = _alerts_realtime_limit_frame_size(frame)

                now_ts = time.time()
                need_detect = (now_ts - last_detect_ts >= detect_interval) or (not isinstance(last_payload, dict))
                if need_detect:
                    _, payload = _alerts_realtime_detect_frame(frame, device_id=device_id, draw=False)
                    payload["capture_url"] = source_url
                    last_payload = _alerts_realtime_store_payload(device_id, payload)
                    last_detect_ts = now_ts
                annotated = _alerts_realtime_draw_overlay(frame, last_payload, device_id=device_id)
                ok, encoded = cv2.imencode(
                    ".jpg",
                    annotated,
                    [int(cv2.IMWRITE_JPEG_QUALITY), int(jpeg_quality)],
                )
                if ok:
                    jpg = encoded.tobytes()
                    yield b"--frame\r\n"
                    yield b"Content-Type: image/jpeg\r\n"
                    yield f"Content-Length: {len(jpg)}\r\n\r\n".encode("utf-8")
                    yield jpg
                    yield b"\r\n"
            except GeneratorExit:
                return
            except Exception:
                pass

            elapsed = time.time() - begin_ts
            if elapsed < interval:
                time.sleep(interval - elapsed)

    response = StreamingHttpResponse(
        _iter_stream(),
        content_type="multipart/x-mixed-replace; boundary=frame",
    )
    response["Cache-Control"] = "no-store, no-cache, must-revalidate"
    response["Pragma"] = "no-cache"
    return response


def _alerts_realtime_safe_name(value: str, fallback: str = "unknown") -> str:
    cleaned = re.sub(r"[^0-9A-Za-z._-]+", "_", str(value or "").strip())
    cleaned = cleaned.strip("._-")
    return cleaned or fallback


def _alerts_realtime_recording_dir(device_id: str = "") -> Path:
    base_dir = Path(settings.MEDIA_ROOT) / _ALERTS_REALTIME_RECORDINGS_DIR
    safe_device = _alerts_realtime_safe_name(device_id, fallback="")
    if safe_device:
        return base_dir / safe_device
    return base_dir


def _alerts_realtime_media_url_from_rel_path(rel_path: str) -> str:
    rel = str(rel_path or "").strip().replace("\\", "/").lstrip("/")
    if not rel:
        return ""
    base = str(getattr(settings, "MEDIA_URL", "/media/") or "/media/").rstrip("/") or "/media"
    return f"{base}/{quote(rel, safe='/')}"


def _alerts_realtime_resolve_device(device_id: str = "") -> Device | None:
    scoped_id = str(device_id or "").strip()
    if scoped_id:
        found = Device.objects.filter(device_id=scoped_id).first()
        if found is not None:
            return found
    stream_first = Device.objects.exclude(stream_url="").order_by("id").first()
    if stream_first is not None:
        return stream_first
    return Device.objects.order_by("id").first()


def _alerts_realtime_parse_datetime_value(value) -> timezone.datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    dt = parse_datetime(raw)
    if dt is None:
        return None
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt)
    return dt


def _alerts_realtime_recording_item(rec: Recording) -> dict:
    file_path = str(rec.file_path or "").strip().replace("\\", "/")
    public_url = ""
    if file_path.startswith("http://") or file_path.startswith("https://"):
        public_url = file_path
    elif file_path.startswith("/"):
        public_url = file_path
    else:
        public_url = _alerts_realtime_media_url_from_rel_path(file_path)

    device_id = str(rec.device.device_id or "") if rec.device else ""
    abs_path = _recording_abs_path_from_value(file_path, device_id=device_id) or ""
    exists = bool(abs_path and os.path.exists(abs_path))
    size_bytes = 0
    if exists:
        try:
            size_bytes = int(os.path.getsize(abs_path))
        except OSError:
            size_bytes = 0

    duration_seconds = 0.0
    if rec.start_time and rec.end_time:
        duration_seconds = max(0.0, float((rec.end_time - rec.start_time).total_seconds()))

    current_tz = timezone.get_current_timezone()
    start_local = timezone.localtime(rec.start_time, current_tz) if rec.start_time else None
    end_local = timezone.localtime(rec.end_time, current_tz) if rec.end_time else None
    created_local = timezone.localtime(rec.created_at, current_tz) if rec.created_at else None

    return {
        "id": rec.id,
        "device_id": device_id,
        "device_name": str(rec.device.name or "") if rec.device else "",
        "file_name": Path(file_path).name,
        "file_path": file_path,
        "video_url": public_url,
        "download_url": public_url,
        "size_bytes": size_bytes,
        "duration_seconds": round(duration_seconds, 2),
        "start_time_local": start_local.strftime("%Y-%m-%d %H:%M:%S") if start_local else "",
        "end_time_local": end_local.strftime("%Y-%m-%d %H:%M:%S") if end_local else "",
        "created_at_local": created_local.strftime("%Y-%m-%d %H:%M:%S") if created_local else "",
        "exists": exists,
    }


def _alerts_realtime_source_stream_response(device_id: str):
    source_url = _alerts_realtime_capture_source_url(device_id)
    if not source_url:
        return HttpResponse(
            b"alerts_realtime_source_unavailable",
            content_type="text/plain; charset=utf-8",
            status=503,
        )

    fallback_url = _alerts_realtime_capture_fallback_url(device_id, source_url)
    source_lower = str(source_url or "").strip().lower()
    is_esp32_source = (
        str(device_id or "").strip().upper() == "CAM-001"
        or (":81/" in source_lower and ("/stream" in source_lower or "/capture" in source_lower))
    )

    fps_default = 5.0 if is_esp32_source else 16.0
    fps = _overlay_stream_fps("ALERTS_REALTIME_SOURCE_FPS", fps_default)
    if is_esp32_source:
        fps = min(fps, 5.0)

    is_http_source = source_lower.startswith("http://") or source_lower.startswith("https://")
    looks_like_stream = any(token in source_lower for token in ("/stream", ".m3u8", ".flv", ".mjpeg"))
    # ESP32 往往只能稳定承载极少并发连接，这里避免再开一条直通上游流。
    if is_http_source and looks_like_stream and not is_esp32_source:
        direct = _http_stream_proxy_response(
            source_url,
            timeout=4.0,
            return_none_on_error=True,
        )
        if direct is not None:
            return direct

    capture_source = (
        _normalize_capture_like_url(source_url)
        or str(fallback_url or "").strip()
        or str(source_url or "").strip()
    )

    if cv2 is None or np is None:
        return _capture_poll_stream_response(capture_source, fps=fps)

    jpeg_quality = max(
        45,
        min(95, _to_int(os.getenv("ALERTS_REALTIME_SOURCE_JPEG_QUALITY"), 72)),
    )
    interval = 1.0 / max(1.0, float(fps))

    def _iter_stream():
        while True:
            begin_ts = time.time()
            try:
                frame, frame_error = _alerts_realtime_capture_frame(
                    device_id,
                    source_url,
                    fallback_url=fallback_url,
                )
                if frame is None:
                    raise ValueError(frame_error or "capture_frame_failed")
                frame = _alerts_realtime_limit_frame_size(frame)
                ok, encoded = cv2.imencode(
                    ".jpg",
                    frame,
                    [int(cv2.IMWRITE_JPEG_QUALITY), int(jpeg_quality)],
                )
                if ok:
                    jpg = encoded.tobytes()
                    yield b"--frame\r\n"
                    yield b"Content-Type: image/jpeg\r\n"
                    yield f"Content-Length: {len(jpg)}\r\n\r\n".encode("utf-8")
                    yield jpg
                    yield b"\r\n"
            except GeneratorExit:
                return
            except Exception:
                pass

            elapsed = time.time() - begin_ts
            if elapsed < interval:
                time.sleep(interval - elapsed)

    response = StreamingHttpResponse(
        _iter_stream(),
        content_type="multipart/x-mixed-replace; boundary=frame",
    )
    response["Cache-Control"] = "no-store, no-cache, must-revalidate"
    response["Pragma"] = "no-cache"
    return response


def _http_fetch_bytes(url: str, timeout: float = 2.5) -> tuple[bytes, str]:
    req = Request(
        url,
        headers={
            "User-Agent": "camera2-personnel-proxy/1.0",
            "Connection": "close",
        },
    )
    with urlopen(req, timeout=max(0.2, float(timeout))) as resp:
        content = resp.read() or b""
        content_type = str(resp.headers.get("Content-Type") or "").strip()
    return content, content_type


def _http_stream_proxy_response(
    url: str,
    timeout: float = 4.0,
    *,
    return_none_on_error: bool = False,
):
    req = Request(
        url,
        headers={
            "User-Agent": "camera2-stream-proxy/1.0",
            "Connection": "close",
        },
    )
    try:
        upstream = urlopen(req, timeout=max(0.2, float(timeout)))
    except (HTTPError, URLError, TimeoutError, OSError, ValueError):
        if return_none_on_error:
            return None
        return HttpResponse(
            b"overlay_stream_unavailable",
            content_type="text/plain; charset=utf-8",
            status=503,
        )

    upstream_type = str(upstream.headers.get("Content-Type") or "").strip()
    content_type = upstream_type or "multipart/x-mixed-replace; boundary=frame"

    def _iter_stream():
        try:
            while True:
                chunk = upstream.read(16 * 1024)
                if not chunk:
                    break
                yield chunk
        except Exception:
            return
        finally:
            try:
                upstream.close()
            except Exception:
                pass

    response = StreamingHttpResponse(_iter_stream(), content_type=content_type)
    response["Cache-Control"] = "no-store, no-cache, must-revalidate"
    response["Pragma"] = "no-cache"
    return response


def _overlay_stream_fps(env_key: str, default: float = 20.0) -> float:
    try:
        value = float(os.getenv(env_key, str(default)))
    except (TypeError, ValueError):
        value = float(default)
    return max(1.0, min(30.0, value))


def _personnel_image_response(content: bytes, content_type: str = "") -> HttpResponse:
    ctype = str(content_type or "").strip().lower()
    if "image/" not in ctype:
        ctype = "image/jpeg"
    response = HttpResponse(content, content_type=ctype)
    response["Cache-Control"] = "no-store, no-cache, must-revalidate"
    response["Pragma"] = "no-cache"
    return response


def _looks_like_jpeg(content: bytes) -> bool:
    if not content:
        return False
    return bytes(content[:2]) == b"\xff\xd8"


def _capture_poll_stream_response(capture_url: str, fps: float = 20.0):
    target_url = str(capture_url or "").strip()
    if not target_url:
        return HttpResponse(
            b"overlay_stream_unavailable",
            content_type="text/plain; charset=utf-8",
            status=503,
        )

    interval = 1.0 / max(1.0, float(fps))

    def _iter_stream():
        while True:
            try:
                content, _ = _http_fetch_bytes(target_url, timeout=3.0)
                if _looks_like_jpeg(content):
                    yield b"--frame\r\n"
                    yield b"Content-Type: image/jpeg\r\n"
                    yield f"Content-Length: {len(content)}\r\n\r\n".encode("utf-8")
                    yield content
                    yield b"\r\n"
            except Exception:
                pass
            time.sleep(interval)

    response = StreamingHttpResponse(
        _iter_stream(),
        content_type="multipart/x-mixed-replace; boundary=frame",
    )
    response["Cache-Control"] = "no-store, no-cache, must-revalidate"
    response["Pragma"] = "no-cache"
    return response


def traffic_overlay_capture(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    device_id = str(request.GET.get("device_id") or "").strip()
    overlay_url = _traffic_overlay_url("/capture", device_id=device_id)
    try:
        content, content_type = _http_fetch_bytes(overlay_url, timeout=2.0)
        if _looks_like_jpeg(content):
            return _personnel_image_response(content, content_type)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError):
        pass

    fallback_url = _traffic_capture_source_url(device_id=device_id)
    if fallback_url:
        try:
            content, content_type = _http_fetch_bytes(fallback_url, timeout=3.0)
            if _looks_like_jpeg(content):
                return _personnel_image_response(content, content_type)
        except (HTTPError, URLError, TimeoutError, OSError, ValueError):
            pass

    return HttpResponse(
        b"traffic_capture_unavailable",
        content_type="text/plain; charset=utf-8",
        status=503,
    )


def traffic_overlay_stream(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    device_id = str(request.GET.get("device_id") or "").strip()
    overlay_url = _traffic_overlay_url("/stream", device_id=device_id)
    response = _http_stream_proxy_response(
        overlay_url,
        timeout=4.0,
        return_none_on_error=True,
    )
    if response is not None:
        return response

    source_stream = _traffic_stream_source_url(device_id=device_id)
    if source_stream and source_stream != overlay_url:
        source_response = _http_stream_proxy_response(
            source_stream,
            timeout=4.0,
            return_none_on_error=True,
        )
        if source_response is not None:
            return source_response

    fallback_capture = _traffic_overlay_url("/capture", device_id=device_id)
    capture_source = _traffic_capture_source_url(device_id=device_id)
    chosen_capture = fallback_capture
    try:
        sample, _ = _http_fetch_bytes(fallback_capture, timeout=1.5)
        if (not _looks_like_jpeg(sample)) and capture_source:
            chosen_capture = capture_source
    except (HTTPError, URLError, TimeoutError, OSError, ValueError):
        if capture_source:
            chosen_capture = capture_source
    return _capture_poll_stream_response(
        chosen_capture,
        fps=_overlay_stream_fps("TRAFFIC_OVERLAY_FPS", 20.0),
    )


def traffic_live(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    device_id = str(request.GET.get("device_id") or "").strip()
    cache_token = device_id or "__default__"
    cache_key = f"traffic_live:last:{cache_token}"

    def _safe_count(value) -> int | None:
        if value in (None, ""):
            return None
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            try:
                return max(0, int(float(value)))
            except (TypeError, ValueError):
                return None

    def _resolve_vehicle_count(payload: dict) -> int:
        if not isinstance(payload, dict):
            return 0
        nested = None
        if device_id:
            devices = payload.get("devices")
            if isinstance(devices, dict):
                item = devices.get(device_id)
                if isinstance(item, dict):
                    nested = item
        for obj in (nested, payload):
            if not isinstance(obj, dict):
                continue
            for key in ("vehicle_count", "current_count", "total_count", "count"):
                count = _safe_count(obj.get(key))
                if count is not None:
                    return count
        return 0

    overlay_url = _traffic_overlay_url("/state", device_id=device_id)
    try:
        content, _ = _http_fetch_bytes(overlay_url, timeout=2.0)
        payload = json.loads(content.decode("utf-8")) if content else {}
        if isinstance(payload, dict):
            data = dict(payload)
            current_count = _resolve_vehicle_count(data)
            cache.set(
                cache_key,
                {"current_count": current_count, "ts": time.time()},
                timeout=120,
            )
            data["ok"] = True
            data["source"] = "overlay"
            data["current_count"] = current_count
            if device_id and not data.get("device_id"):
                data["device_id"] = device_id
            return JsonResponse(data)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError):
        pass

    fallback_count = 0
    fallback_source = "fallback"
    stale_seconds = None
    cached = cache.get(cache_key)
    if isinstance(cached, dict):
        try:
            cached_count = max(0, int(cached.get("current_count", 0)))
        except (TypeError, ValueError):
            cached_count = 0
        try:
            cached_ts = float(cached.get("ts", 0))
        except (TypeError, ValueError):
            cached_ts = 0.0
        age = max(0.0, time.time() - cached_ts) if cached_ts > 0 else 1e9
        # Keep recent successful count for a short grace window to avoid UI flicker to zero.
        if age <= 5.0:
            fallback_count = cached_count
            fallback_source = "fallback_cache"
            stale_seconds = round(age, 2)

    return JsonResponse(
        {
            "ok": False,
            "source": fallback_source,
            "device_id": device_id,
            "current_count": fallback_count,
            "updated_at": timezone.now().isoformat(),
            "stale_seconds": stale_seconds,
            "error": "overlay_unavailable",
        }
    )


def environment_overlay_capture(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    device_id = str(request.GET.get("device_id") or "").strip()
    overlay_url = _environment_overlay_url("/capture", device_id=device_id)
    try:
        content, content_type = _http_fetch_bytes(overlay_url, timeout=2.0)
        if _looks_like_jpeg(content):
            return _personnel_image_response(content, content_type)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError):
        pass

    fallback_url = _environment_capture_source_url(device_id=device_id)
    if fallback_url:
        try:
            content, content_type = _http_fetch_bytes(fallback_url, timeout=3.0)
            if _looks_like_jpeg(content):
                return _personnel_image_response(content, content_type)
        except (HTTPError, URLError, TimeoutError, OSError, ValueError):
            pass

    return HttpResponse(
        b"environment_capture_unavailable",
        content_type="text/plain; charset=utf-8",
        status=503,
    )


def environment_overlay_stream(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    device_id = str(request.GET.get("device_id") or "").strip()
    overlay_url = _environment_overlay_url("/stream", device_id=device_id)
    response = _http_stream_proxy_response(
        overlay_url,
        timeout=4.0,
        return_none_on_error=True,
    )
    if response is not None:
        return response

    source_stream = _environment_stream_source_url(device_id=device_id)
    if source_stream and source_stream != overlay_url:
        source_response = _http_stream_proxy_response(
            source_stream,
            timeout=4.0,
            return_none_on_error=True,
        )
        if source_response is not None:
            return source_response

    fallback_capture = _environment_overlay_url("/capture", device_id=device_id)
    capture_source = _environment_capture_source_url(device_id=device_id)
    chosen_capture = fallback_capture
    try:
        sample, _ = _http_fetch_bytes(fallback_capture, timeout=1.5)
        if (not _looks_like_jpeg(sample)) and capture_source:
            chosen_capture = capture_source
    except (HTTPError, URLError, TimeoutError, OSError, ValueError):
        if capture_source:
            chosen_capture = capture_source
    return _capture_poll_stream_response(
        chosen_capture,
        fps=_overlay_stream_fps("ENV_OVERLAY_FPS", 20.0),
    )


def environment_live(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    device_id = str(request.GET.get("device_id") or "").strip()

    def _safe_count(value) -> int | None:
        if value in (None, ""):
            return None
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            try:
                return max(0, int(float(value)))
            except (TypeError, ValueError):
                return None

    def _resolve_counts(payload: dict) -> tuple[int, int, int]:
        if not isinstance(payload, dict):
            return 0, 0, 0
        nested = None
        if device_id:
            devices = payload.get("devices")
            if isinstance(devices, dict):
                item = devices.get(device_id)
                if isinstance(item, dict):
                    nested = item

        def _read(obj: dict, key: str) -> int | None:
            if not isinstance(obj, dict):
                return None
            return _safe_count(obj.get(key))

        fire_count = _read(nested, "fire_count")
        smoke_count = _read(nested, "smoke_count")
        total_count = _read(nested, "total_count")

        if fire_count is None:
            fire_count = _read(payload, "fire_count")
        if smoke_count is None:
            smoke_count = _read(payload, "smoke_count")
        if total_count is None:
            total_count = _read(payload, "total_count")
        if total_count is None:
            total_count = _read(payload, "current_count")

        fire_count = 0 if fire_count is None else fire_count
        smoke_count = 0 if smoke_count is None else smoke_count
        if total_count is None:
            total_count = max(0, fire_count + smoke_count)
        return total_count, fire_count, smoke_count

    overlay_url = _environment_overlay_url("/state", device_id=device_id)
    try:
        content, _ = _http_fetch_bytes(overlay_url, timeout=2.0)
        payload = json.loads(content.decode("utf-8")) if content else {}
        if isinstance(payload, dict):
            data = dict(payload)
            total_count, fire_count, smoke_count = _resolve_counts(data)
            data["ok"] = True
            data["source"] = "overlay"
            data["current_count"] = total_count
            data["total_count"] = total_count
            data["fire_count"] = fire_count
            data["smoke_count"] = smoke_count
            if device_id and not data.get("device_id"):
                data["device_id"] = device_id
            return JsonResponse(data)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError):
        pass

    return JsonResponse(
        {
            "ok": False,
            "source": "fallback",
            "device_id": device_id,
            "current_count": 0,
            "total_count": 0,
            "fire_count": 0,
            "smoke_count": 0,
            "updated_at": timezone.now().isoformat(),
            "error": "overlay_unavailable",
        }
    )


def personnel_overlay_capture(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    device_id = str(request.GET.get("device_id") or "").strip()
    overlay_url = _personnel_overlay_url("/capture", device_id=device_id)
    try:
        content, content_type = _http_fetch_bytes(overlay_url, timeout=2.0)
        if _looks_like_jpeg(content):
            return _personnel_image_response(content, content_type)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError):
        pass

    fallback_url = _personnel_capture_source_url(device_id=device_id)
    if fallback_url:
        try:
            content, content_type = _http_fetch_bytes(fallback_url, timeout=3.0)
            if _looks_like_jpeg(content):
                return _personnel_image_response(content, content_type)
        except (HTTPError, URLError, TimeoutError, OSError, ValueError):
            pass

    return HttpResponse(
        b"personnel_capture_unavailable",
        content_type="text/plain; charset=utf-8",
        status=503,
    )


def personnel_overlay_stream(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    device_id = str(request.GET.get("device_id") or "").strip()
    overlay_url = _personnel_overlay_url("/stream", device_id=device_id)
    response = _http_stream_proxy_response(
        overlay_url,
        timeout=4.0,
        return_none_on_error=True,
    )
    if response is not None:
        return response

    source_stream = _personnel_stream_source_url(device_id=device_id)
    if source_stream and source_stream != overlay_url:
        source_response = _http_stream_proxy_response(
            source_stream,
            timeout=4.0,
            return_none_on_error=True,
        )
        if source_response is not None:
            return source_response

    fallback_capture = _personnel_overlay_url("/capture", device_id=device_id)
    capture_source = _personnel_capture_source_url(device_id=device_id)
    chosen_capture = fallback_capture
    try:
        sample, _ = _http_fetch_bytes(fallback_capture, timeout=1.5)
        if (not _looks_like_jpeg(sample)) and capture_source:
            chosen_capture = capture_source
    except (HTTPError, URLError, TimeoutError, OSError, ValueError):
        if capture_source:
            chosen_capture = capture_source
    return _capture_poll_stream_response(
        chosen_capture,
        fps=_overlay_stream_fps("PERSONNEL_OVERLAY_FPS", 20.0),
    )


def personnel_live(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    device_id = str(request.GET.get("device_id") or "").strip()
    cache_token = device_id or "__default__"
    cache_key = f"personnel_live:last:{cache_token}"

    def _parse_live_count(data: dict) -> int:
        if not isinstance(data, dict):
            return 0
        nested = None
        if device_id:
            devices = data.get("devices")
            if isinstance(devices, dict):
                candidate = devices.get(device_id)
                if isinstance(candidate, dict):
                    nested = candidate

        def _read_count(obj: dict) -> int | None:
            if not isinstance(obj, dict):
                return None
            raw = None
            for key in ("current_count", "person_count", "total_count", "count"):
                value = obj.get(key)
                if value not in (None, ""):
                    raw = value
                    break
            if raw in (None, ""):
                return None
            try:
                return max(0, int(raw))
            except (TypeError, ValueError):
                try:
                    return max(0, int(float(raw)))
                except (TypeError, ValueError):
                    return None

        nested_count = _read_count(nested) if nested is not None else None
        if nested_count is not None:
            return nested_count
        top_count = _read_count(data)
        return top_count if top_count is not None else 0

    def _extra_person_count(extra: dict | None) -> int | None:
        if not isinstance(extra, dict):
            return None
        for key in ("person_count", "current_count", "total_count", "count"):
            value = extra.get(key)
            if value in (None, ""):
                continue
            try:
                return max(0, int(value))
            except (TypeError, ValueError):
                try:
                    return max(0, int(float(value)))
                except (TypeError, ValueError):
                    continue
        return None

    def _summary_counts(current_count: int) -> dict:
        summary_cache_key = f"personnel_live:summary:{cache_token}"
        cached_summary = cache.get(summary_cache_key)
        if isinstance(cached_summary, dict):
            base = dict(cached_summary)
        else:
            now_dt = timezone.now()
            today_local = timezone.localdate()
            hour_ago = now_dt - timezone.timedelta(hours=1)

            base_qs = Event.objects.filter(
                event_type__in=["face", "entry", "exit", "fall", "crowd", "intrusion"]
            )
            if device_id:
                base_qs = base_qs.filter(device__device_id=device_id)

            today_qs = base_qs.filter(occurred_at__date=today_local)
            last_hour_qs = base_qs.filter(occurred_at__gte=hour_ago)

            face_today = int(today_qs.filter(event_type="face").count())
            face_last_hour = int(last_hour_qs.filter(event_type="face").count())
            entry_today = int(today_qs.filter(event_type="entry").count())
            entry_last_hour = int(last_hour_qs.filter(event_type="entry").count())

            recent_extra_count = None
            recent_row = base_qs.order_by("-occurred_at").only("extra").first()
            if recent_row and isinstance(recent_row.extra, dict):
                recent_extra_count = _extra_person_count(recent_row.extra)
            recent_extra_count = int(recent_extra_count or 0)

            base = {
                "face_today_count": face_today,
                "face_last_hour_count": face_last_hour,
                "entry_today_count": entry_today,
                "entry_last_hour_count": entry_last_hour,
                "recent_extra_count": recent_extra_count,
            }
            cache.set(summary_cache_key, base, timeout=3)

        recognized_today = max(
            int(base.get("face_today_count") or 0),
            int(base.get("entry_today_count") or 0),
            int(base.get("recent_extra_count") or 0),
            int(current_count or 0),
        )
        recognized_last_hour = max(
            int(base.get("face_last_hour_count") or 0),
            int(base.get("entry_last_hour_count") or 0),
            int(base.get("recent_extra_count") or 0),
            int(current_count or 0),
        )
        base["recognized_today_count"] = int(recognized_today)
        base["recognized_last_hour_count"] = int(recognized_last_hour)
        return base

    overlay_url = _personnel_overlay_url("/state", device_id=device_id)
    try:
        content, _ = _http_fetch_bytes(overlay_url, timeout=2.0)
        payload = json.loads(content.decode("utf-8")) if content else {}
        if isinstance(payload, dict):
            data = dict(payload)
            current_count = _parse_live_count(data)
            summary = _summary_counts(current_count)
            cache.set(
                cache_key,
                {"current_count": current_count, "ts": time.time()},
                timeout=120,
            )
            data["ok"] = True
            data["source"] = "overlay"
            data["current_count"] = current_count
            data.update(summary)
            if device_id and not data.get("device_id"):
                data["device_id"] = device_id
            return JsonResponse(data)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError):
        pass

    fallback_count = 0
    fallback_source = "fallback"
    stale_seconds = None

    cached = cache.get(cache_key)
    if isinstance(cached, dict):
        try:
            cached_count = max(0, int(cached.get("current_count", 0)))
        except (TypeError, ValueError):
            cached_count = 0
        try:
            cached_ts = float(cached.get("ts", 0))
        except (TypeError, ValueError):
            cached_ts = 0.0
        age = max(0.0, time.time() - cached_ts) if cached_ts > 0 else 1e9
        if age <= 10.0:
            fallback_count = cached_count
            fallback_source = "fallback_cache"
            stale_seconds = round(age, 2)

    if fallback_source == "fallback":
        event_qs = Event.objects.filter(
            event_type__in=["face", "entry", "exit", "fall", "crowd", "intrusion"]
        )
        if device_id:
            event_qs = event_qs.filter(device__device_id=device_id)
        latest = event_qs.order_by("-occurred_at").only("extra").first()
        extra = latest.extra if latest and isinstance(latest.extra, dict) else {}
        recent_count = None
        for key in ("person_count", "current_count", "total_count", "count"):
            value = extra.get(key)
            if value in (None, ""):
                continue
            try:
                recent_count = max(0, int(value))
            except (TypeError, ValueError):
                try:
                    recent_count = max(0, int(float(value)))
                except (TypeError, ValueError):
                    recent_count = None
            if recent_count is not None:
                break
        if recent_count is not None:
            fallback_count = recent_count
            fallback_source = "fallback_recent_event"
        else:
            fallback_qs = Event.objects.filter(
                event_type__in=["entry", "exit"],
                occurred_at__date=timezone.localdate(),
            )
            if device_id:
                fallback_qs = fallback_qs.filter(device__device_id=device_id)
            fallback_entry = fallback_qs.filter(event_type="entry").count()
            fallback_exit = fallback_qs.filter(event_type="exit").count()
            fallback_count = max(0, int(fallback_entry - fallback_exit))
            fallback_source = "fallback_estimate"

    return JsonResponse(
        {
            "ok": False,
            "source": fallback_source,
            "device_id": device_id,
            "current_count": fallback_count,
            **_summary_counts(fallback_count),
            "updated_at": timezone.now().isoformat(),
            "stale_seconds": stale_seconds,
            "error": "overlay_unavailable",
        }
    )


def alerts_realtime_overlay_stream(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error
    device_id = str(request.GET.get("device_id") or "").strip()
    return _alerts_realtime_stream_response(device_id)


def alerts_realtime_source_stream(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error
    device_id = str(request.GET.get("device_id") or "").strip()
    return _alerts_realtime_source_stream_response(device_id)


def alerts_realtime_recordings(request):
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    if request.method == "GET":
        device_id = str(request.GET.get("device_id") or "").strip()
        try:
            page = int(request.GET.get("page") or 1)
        except (TypeError, ValueError):
            page = 1
        page = max(1, page)
        try:
            page_size = int(request.GET.get("page_size") or _ALERTS_REALTIME_RECORDINGS_PAGE_SIZE)
        except (TypeError, ValueError):
            page_size = _ALERTS_REALTIME_RECORDINGS_PAGE_SIZE
        page_size = max(1, min(page_size, 20))

        qs = Recording.objects.select_related("device").filter(
            file_path__startswith=f"{_ALERTS_REALTIME_RECORDINGS_DIR}/"
        )
        if device_id:
            qs = qs.filter(device__device_id=device_id)
        qs = qs.order_by("-start_time", "-id")

        total = qs.count()
        start_idx = (page - 1) * page_size
        end_idx = start_idx + page_size
        rows = list(qs[start_idx:end_idx])
        items = [_alerts_realtime_recording_item(row) for row in rows]
        total_pages = max(1, math.ceil(total / page_size)) if total > 0 else 1

        return JsonResponse(
            {
                "ok": True,
                "items": items,
                "page": page,
                "page_size": page_size,
                "total": total,
                "total_pages": total_pages,
                "has_prev": page > 1,
                "has_next": page < total_pages,
            }
        )

    if request.method != "POST":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    video_file = request.FILES.get("video")
    if not video_file:
        return JsonResponse({"error": "video_required"}, status=400)

    raw_device_id = str(
        request.POST.get("device_id") or request.GET.get("device_id") or ""
    ).strip()
    device = _alerts_realtime_resolve_device(raw_device_id)
    if device is None:
        return JsonResponse({"error": "device_not_found"}, status=400)

    raw_name = str(getattr(video_file, "name", "") or "").strip()
    suffix = Path(raw_name).suffix.lower()
    if suffix not in _ALERTS_REALTIME_VIDEO_EXTENSIONS:
        suffix = ".webm"
    content_type = str(getattr(video_file, "content_type", "") or "").strip().lower()
    if content_type and content_type not in _ALERTS_REALTIME_RECORDING_CONTENT_TYPES:
        if suffix not in _ALERTS_REALTIME_VIDEO_EXTENSIONS:
            return JsonResponse({"error": "invalid_video_type"}, status=400)

    safe_device = _alerts_realtime_safe_name(device.device_id, fallback="device")
    now = timezone.now()
    file_name = f"{safe_device}_{now.strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:8]}{suffix}"
    target_dir = _alerts_realtime_recording_dir(device.device_id)
    target_dir.mkdir(parents=True, exist_ok=True)
    abs_path = target_dir / file_name

    with open(abs_path, "wb") as fh:
        for chunk in video_file.chunks():
            fh.write(chunk)

    try:
        rel_path = abs_path.resolve().relative_to(Path(settings.MEDIA_ROOT).resolve()).as_posix()
    except Exception:
        rel_path = f"{_ALERTS_REALTIME_RECORDINGS_DIR}/{safe_device}/{file_name}"

    ended_at = _alerts_realtime_parse_datetime_value(request.POST.get("ended_at")) or timezone.now()
    started_at = _alerts_realtime_parse_datetime_value(request.POST.get("started_at"))

    duration_seconds = 0.0
    try:
        duration_seconds = max(0.0, float(request.POST.get("duration_seconds") or 0.0))
    except (TypeError, ValueError):
        duration_seconds = 0.0
    duration_seconds = min(duration_seconds, 6 * 60 * 60)

    if started_at is None:
        if duration_seconds > 0:
            started_at = ended_at - timezone.timedelta(seconds=duration_seconds)
        else:
            started_at = ended_at
    if ended_at < started_at:
        ended_at = started_at

    retention_days = _to_int(
        os.getenv("ALERTS_REALTIME_RECORDING_RETENTION_DAYS", "30"),
        30,
    )
    retention_days = max(1, min(365, retention_days))
    expire_at = ended_at + timezone.timedelta(days=retention_days)

    rec = Recording.objects.create(
        device=device,
        level=1,
        start_time=started_at,
        end_time=ended_at,
        file_path=rel_path,
        is_key=False,
        retention_days=retention_days,
        expire_at=expire_at,
    )

    return JsonResponse(
        {
            "ok": True,
            "item": _alerts_realtime_recording_item(rec),
        },
        status=201,
    )


def alerts_realtime_live(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    device_id = str(request.GET.get("device_id") or "").strip()
    max_age_seconds = _clamp_float(
        request.GET.get("max_age_seconds"),
        0.2,
        10.0,
        _clamp_float(os.getenv("ALERTS_REALTIME_MAX_AGE_SECONDS"), 0.2, 10.0, 2.0),
    )
    cached = _alerts_realtime_cached_payload(device_id)
    cached_age = _alerts_realtime_payload_age_seconds(cached)
    if cached and cached_age is not None and cached_age <= float(max_age_seconds):
        payload = dict(cached)
        payload_ok = bool(payload.get("ok", True))
        payload["ok"] = payload_ok
        payload["source"] = "realtime_cache" if payload_ok else "realtime_cache_error"
        payload["stale_seconds"] = round(float(cached_age), 2)
        return JsonResponse(payload)

    refreshed, refresh_error = _alerts_realtime_refresh_once(device_id)
    if refreshed:
        payload = dict(refreshed)
        age = _alerts_realtime_payload_age_seconds(payload) or 0.0
        payload_ok = bool(payload.get("ok", True))
        payload["ok"] = payload_ok
        payload["source"] = "realtime_refresh" if payload_ok else "realtime_refresh_error"
        payload["stale_seconds"] = round(float(age), 2)
        return JsonResponse(payload)

    if cached:
        payload = dict(cached)
        payload["ok"] = False
        payload["source"] = "realtime_cache_stale"
        payload["stale_seconds"] = round(float(cached_age or 0.0), 2)
        payload["error"] = refresh_error or "realtime_unavailable"
        return JsonResponse(payload)

    return JsonResponse(
        {
            "ok": False,
            "source": "realtime_fallback",
            "device_id": device_id,
            "vehicle_count": 0,
            "person_count": 0,
            "fire_count": 0,
            "smoke_count": 0,
            "fire_smoke_count": 0,
            "total_count": 0,
            "detections": [],
            "updated_at": timezone.now().isoformat(),
            "stale_seconds": None,
            "error": refresh_error or "realtime_unavailable",
        }
    )


@login_required
def module_runtime(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    scope = (request.GET.get("scope") or "").strip().lower()
    allowed = {"traffic", "environment", "personnel"}
    now = timezone.now()
    items = _all_module_runtime_snapshots(now)
    _emit_module_runtime_alerts(items, source="module_runtime")

    if not scope:
        return JsonResponse({"items": items, "updated_at": now.isoformat()})
    if scope not in allowed:
        return JsonResponse({"error": "invalid_scope"}, status=400)
    return JsonResponse(
        {
            "scope": scope,
            "runtime": items.get(scope, {}),
            "updated_at": now.isoformat(),
        }
    )


@login_required
def quality_runtime(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    window = (request.GET.get("window") or "24h").strip().lower()
    device_id = (request.GET.get("device_id") or "").strip()
    issue_only = _query_bool(request.GET.get("issue_only"))
    quality_alert_only = _query_bool(request.GET.get("quality_alert_only"))

    try:
        limit = int(request.GET.get("limit") or 100)
    except (TypeError, ValueError):
        limit = 100
    limit = max(1, min(limit, 500))

    payload = _build_quality_runtime_payload(
        window=window,
        device_id=device_id,
        issue_only=issue_only,
        quality_alert_only=quality_alert_only,
        limit=limit,
    )
    return JsonResponse(payload)


def _quality_runtime_trend_spec(window: str) -> tuple[str, int]:
    key = (window or "24h").strip().lower()
    hourly_mapping = {
        "1h": 1,
        "6h": 6,
        "24h": 24,
        "48h": 48,
        "72h": 72,
    }
    if key in hourly_mapping:
        return "hour", hourly_mapping[key]
    daily_mapping = {
        "7d": 7,
        "30d": 30,
    }
    return "day", daily_mapping.get(key, 7)


def _build_quality_runtime_trend_points(
    *,
    qs,
    window: str,
    now: timezone.datetime,
) -> tuple[str, list[dict]]:
    granularity, point_count = _quality_runtime_trend_spec(window)
    point_count = max(1, int(point_count))

    if granularity == "hour":
        end_bucket = timezone.localtime(now).replace(minute=0, second=0, microsecond=0)
        start_bucket = end_bucket - timezone.timedelta(hours=point_count - 1)
        agg_rows = list(
            qs.filter(occurred_at__gte=start_bucket, occurred_at__lte=now)
            .annotate(bucket=TruncHour("occurred_at"))
            .values("bucket")
            .annotate(
                total=Count("id"),
                alert_total=Count("id", filter=Q(extra__quality_alert=True)),
            )
            .order_by("bucket")
        )
        bucket_map = {}
        for row in agg_rows:
            raw_bucket = row.get("bucket")
            if not raw_bucket:
                continue
            bucket = raw_bucket
            if timezone.is_naive(bucket):
                bucket = timezone.make_aware(bucket, timezone.get_current_timezone())
            bucket = timezone.localtime(bucket).replace(minute=0, second=0, microsecond=0)
            bucket_map[bucket] = {
                "count": int(row.get("total") or 0),
                "quality_alert_count": int(row.get("alert_total") or 0),
            }

        show_date = point_count > 24
        points = []
        cursor = start_bucket
        while cursor <= end_bucket:
            item = bucket_map.get(cursor) or {}
            label = cursor.strftime("%m-%d %H:00" if show_date else "%H:00")
            points.append(
                {
                    "bucket_start": cursor.isoformat(),
                    "label": label,
                    "count": int(item.get("count") or 0),
                    "quality_alert_count": int(item.get("quality_alert_count") or 0),
                }
            )
            cursor += timezone.timedelta(hours=1)
        return granularity, points

    end_day = timezone.localtime(now).date()
    start_day = end_day - timezone.timedelta(days=point_count - 1)
    agg_rows = list(
        qs.filter(occurred_at__date__gte=start_day, occurred_at__date__lte=end_day)
        .annotate(bucket=TruncDate("occurred_at"))
        .values("bucket")
        .annotate(
            total=Count("id"),
            alert_total=Count("id", filter=Q(extra__quality_alert=True)),
        )
        .order_by("bucket")
    )
    bucket_map = {}
    for row in agg_rows:
        bucket = row.get("bucket")
        if not bucket:
            continue
        bucket_map[bucket] = {
            "count": int(row.get("total") or 0),
            "quality_alert_count": int(row.get("alert_total") or 0),
        }

    points = []
    cursor = start_day
    while cursor <= end_day:
        item = bucket_map.get(cursor) or {}
        points.append(
            {
                "bucket_start": cursor.isoformat(),
                "label": cursor.strftime("%m-%d"),
                "count": int(item.get("count") or 0),
                "quality_alert_count": int(item.get("quality_alert_count") or 0),
            }
        )
        cursor += timezone.timedelta(days=1)
    return granularity, points


def _build_quality_runtime_payload(
    *,
    window: str,
    device_id: str,
    issue_only: bool,
    quality_alert_only: bool,
    limit: int,
) -> dict:
    start_dt = _feedback_window_start(window)
    now = timezone.now()
    qs = Event.objects.select_related("device").filter(occurred_at__gte=start_dt, occurred_at__lte=now)
    qs = qs.filter(Q(extra__quality_issue_count__isnull=False) | Q(extra__quality_alert=True))
    if device_id:
        qs = qs.filter(device__device_id=device_id)
    if quality_alert_only:
        qs = qs.filter(extra__quality_alert=True)
    if issue_only:
        qs = qs.filter(Q(extra__quality_issue_count__gte=1) | Q(extra__quality_alert=True))

    trend_granularity, trend_points = _build_quality_runtime_trend_points(
        qs=qs,
        window=window,
        now=now,
    )

    rows = list(qs.order_by("-occurred_at", "-id")[: max(1, int(limit))])
    items = []
    issue_counter = {}
    quality_alert_total = 0

    for event in rows:
        extra = event.extra if isinstance(event.extra, dict) else {}
        issues = extra.get("quality_issues")
        if not isinstance(issues, list):
            issues = []
        if extra.get("quality_alert"):
            quality_alert_total += 1
            single_issue = str(extra.get("quality_issue") or "").strip().lower()
            if single_issue and single_issue not in issues:
                issues = [single_issue, *issues]
        dedup_issues = []
        seen = set()
        for item in issues:
            token = str(item or "").strip().lower()
            if not token or token in seen:
                continue
            seen.add(token)
            dedup_issues.append(token)
            issue_counter[token] = int(issue_counter.get(token) or 0) + 1

        issue_count = int(extra.get("quality_issue_count") or len(dedup_issues))
        items.append(
            {
                "event_id": event.id,
                "device_id": event.device.device_id,
                "event_type": event.event_type,
                "object_label": event.object_label,
                "occurred_at": event.occurred_at.isoformat() if event.occurred_at else "",
                "quality": extra.get("vision_quality"),
                "brightness": extra.get("vision_brightness"),
                "contrast": extra.get("vision_contrast"),
                "sharpness": extra.get("vision_sharpness"),
                "noise": extra.get("vision_noise"),
                "issues": dedup_issues,
                "issue_count": issue_count,
                "quality_alert": bool(extra.get("quality_alert")),
                "quality_issue": extra.get("quality_issue"),
            }
        )

    return {
        "items": items,
        "summary": {
            "total": len(items),
            "quality_alert_total": quality_alert_total,
            "issues": issue_counter,
        },
        "trend_granularity": trend_granularity,
        "trend_points": trend_points,
        "window": window,
        "device_id": device_id or None,
        "updated_at": now.isoformat(),
    }


@login_required
def quality_runtime_export(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    window = (request.GET.get("window") or "24h").strip().lower()
    device_id = (request.GET.get("device_id") or "").strip()
    issue_only = _query_bool(request.GET.get("issue_only"))
    quality_alert_only = _query_bool(request.GET.get("quality_alert_only"))
    try:
        limit = int(request.GET.get("limit") or 2000)
    except (TypeError, ValueError):
        limit = 2000
    limit = max(1, min(limit, 10000))

    payload = _build_quality_runtime_payload(
        window=window,
        device_id=device_id,
        issue_only=issue_only,
        quality_alert_only=quality_alert_only,
        limit=limit,
    )
    items = payload.get("items") or []

    buff = io.StringIO()
    writer = csv.writer(buff)
    writer.writerow(
        [
            "event_id",
            "device_id",
            "event_type",
            "object_label",
            "occurred_at",
            "quality",
            "brightness",
            "contrast",
            "sharpness",
            "noise",
            "issues",
            "issue_count",
            "quality_alert",
            "quality_issue",
        ]
    )
    for item in items:
        issues = item.get("issues")
        issues_text = ",".join(str(token).strip() for token in (issues or []) if str(token).strip())
        writer.writerow(
            [
                item.get("event_id"),
                item.get("device_id"),
                item.get("event_type"),
                item.get("object_label"),
                item.get("occurred_at"),
                item.get("quality"),
                item.get("brightness"),
                item.get("contrast"),
                item.get("sharpness"),
                item.get("noise"),
                issues_text,
                item.get("issue_count"),
                1 if item.get("quality_alert") else 0,
                item.get("quality_issue"),
            ]
        )

    ts = timezone.localtime().strftime("%Y%m%d_%H%M%S")
    filename = f"quality_runtime_{window}_{ts}.csv"
    response = HttpResponse(buff.getvalue(), content_type="text/csv; charset=utf-8-sig")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


@login_required
def personnel_reid_search(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    identity_id = str(request.GET.get("identity_id") or "").strip()
    device_id = str(request.GET.get("device_id") or "").strip()
    window = (request.GET.get("window") or "7d").strip().lower()
    include_same_device = _query_bool(request.GET.get("include_same_device"))
    min_score = _query_float(request.GET.get("min_score"), lower=0.0, upper=1.0)
    if min_score is None:
        min_score = 0.35
    try:
        limit = int(request.GET.get("limit") or 12)
    except (TypeError, ValueError):
        limit = 12
    limit = max(1, min(limit, 50))

    start_dt = _feedback_window_start(window)
    now = timezone.now()

    query_event_id = None
    query_device_id = ""
    query_track_id = ""
    query_appearance: list[float] = []
    query_gait: list[float] = []
    query_face: list[float] = []
    source_type = "identity"

    event_id_raw = str(request.GET.get("event_id") or "").strip()
    if event_id_raw:
        try:
            event_id = int(event_id_raw)
        except (TypeError, ValueError):
            return JsonResponse({"error": "invalid_event_id"}, status=400)
        event = Event.objects.select_related("device").filter(id=event_id).first()
        if not event:
            return JsonResponse({"error": "event_not_found"}, status=404)
        if not _user_can_manage_event(request.user, event):
            return JsonResponse({"error": "forbidden"}, status=403)

        source_type = "event"
        query_event_id = event.id
        query_device_id = event.device.device_id if event.device else ""
        event_extra = event.extra if isinstance(event.extra, dict) else {}
        event_identity_id, event_track_id = _event_identity_payload(event, event_extra)
        if not identity_id:
            identity_id = event_identity_id
        query_track_id = event_track_id
        query_appearance, query_gait, query_face = _extract_reid_embeddings(event_extra)
        if not (query_appearance or query_gait or query_face):
            feature = getattr(event, "track_feature", None)
            if feature:
                query_appearance = _embedding_vector(feature.appearance_embedding)
                query_gait = _embedding_vector(feature.gait_embedding)
                query_face = _embedding_vector(feature.face_embedding)
                if not identity_id:
                    identity_id = str(feature.identity_id or "").strip()
                if not query_track_id:
                    query_track_id = str(feature.track_id or "").strip()

    if not (query_appearance or query_gait or query_face):
        if not identity_id:
            return JsonResponse({"error": "identity_or_event_required"}, status=400)
        source_qs = PersonTrackFeature.objects.select_related("device").filter(
            identity_id=identity_id,
            occurred_at__gte=start_dt,
        )
        if not _is_admin(request.user):
            source_qs = source_qs.filter(device__created_by=request.user)
        source = source_qs.order_by("-occurred_at", "-id").first()
        if source:
            source_type = "feature"
            query_event_id = source.event_id
            query_device_id = source.device.device_id if source.device else ""
            query_track_id = str(source.track_id or "").strip()
            query_appearance = _embedding_vector(source.appearance_embedding)
            query_gait = _embedding_vector(source.gait_embedding)
            query_face = _embedding_vector(source.face_embedding)

    candidates_qs = PersonTrackFeature.objects.select_related("device", "event").filter(
        occurred_at__gte=start_dt,
        occurred_at__lte=now,
    )
    if not _is_admin(request.user):
        candidates_qs = candidates_qs.filter(device__created_by=request.user)
    if device_id:
        candidates_qs = candidates_qs.filter(device__device_id=device_id)
    if query_event_id:
        candidates_qs = candidates_qs.exclude(event_id=query_event_id)
    if query_device_id and not include_same_device:
        candidates_qs = candidates_qs.exclude(device__device_id=query_device_id)

    candidates = list(candidates_qs.order_by("-occurred_at", "-id")[:1500])
    has_query_embedding = bool(query_appearance or query_gait or query_face)
    if not has_query_embedding and not identity_id:
        return JsonResponse({"error": "embedding_not_found"}, status=404)

    def _weight(name: str, default: float) -> float:
        try:
            raw = float(getattr(settings, name, default))
        except (TypeError, ValueError):
            raw = float(default)
        return max(0.0, min(1.0, raw))

    weight_appearance = _weight("PERSONNEL_REID_WEIGHT_APPEARANCE", 0.55)
    weight_gait = _weight("PERSONNEL_REID_WEIGHT_GAIT", 0.30)
    weight_face = _weight("PERSONNEL_REID_WEIGHT_FACE", 0.15)

    scored_items = []
    for item in candidates:
        cand_identity_id = str(item.identity_id or "").strip()
        cand_appearance = _embedding_vector(item.appearance_embedding)
        cand_gait = _embedding_vector(item.gait_embedding)
        cand_face = _embedding_vector(item.face_embedding)

        appearance_score = _cosine_similarity(query_appearance, cand_appearance)
        gait_score = _cosine_similarity(query_gait, cand_gait)
        face_score = _cosine_similarity(query_face, cand_face)

        if has_query_embedding:
            weighted_sum = 0.0
            weighted_den = 0.0
            if appearance_score is not None and weight_appearance > 0:
                weighted_sum += appearance_score * weight_appearance
                weighted_den += weight_appearance
            if gait_score is not None and weight_gait > 0:
                weighted_sum += gait_score * weight_gait
                weighted_den += weight_gait
            if face_score is not None and weight_face > 0:
                weighted_sum += face_score * weight_face
                weighted_den += weight_face
            if weighted_den <= 0:
                continue
            score = weighted_sum / weighted_den
        else:
            if not identity_id or cand_identity_id != identity_id:
                continue
            score = 1.0

        if identity_id and cand_identity_id and cand_identity_id == identity_id:
            score = min(1.0, score + 0.05)
        if score < min_score:
            continue

        scored_items.append(
            {
                "feature_id": int(item.id),
                "event_id": int(item.event_id) if item.event_id else None,
                "device_id": str(item.device.device_id or "") if item.device else "",
                "device_name": str(item.device.name or "") if item.device else "",
                "identity_id": cand_identity_id,
                "track_id": str(item.track_id or ""),
                "occurred_at": item.occurred_at.isoformat() if item.occurred_at else "",
                "score": round(float(score), 4),
                "appearance_score": (
                    round(float(appearance_score), 4) if appearance_score is not None else None
                ),
                "gait_score": round(float(gait_score), 4) if gait_score is not None else None,
                "face_score": round(float(face_score), 4) if face_score is not None else None,
                "fused_score": (
                    round(float(item.fused_score), 4) if item.fused_score is not None else None
                ),
                "quality_score": (
                    round(float(item.quality_score), 4) if item.quality_score is not None else None
                ),
            }
        )

    scored_items.sort(
        key=lambda row: (
            float(row.get("score") or 0.0),
            str(row.get("occurred_at") or ""),
        ),
        reverse=True,
    )
    total_matched = len(scored_items)
    items = scored_items[:limit]

    return JsonResponse(
        {
            "ok": True,
            "query": {
                "source_type": source_type,
                "identity_id": identity_id or None,
                "event_id": query_event_id,
                "device_id": query_device_id or None,
                "track_id": query_track_id or None,
                "has_embedding": has_query_embedding,
                "window": window,
                "min_score": min_score,
            },
            "summary": {
                "scanned": len(candidates),
                "matched": total_matched,
                "returned": len(items),
            },
            "items": items,
            "updated_at": now.isoformat(),
        }
    )





def _get_storage_stats():

    return _cache_get_or_set("storage:stats", _STORAGE_CACHE_SECONDS, compute_storage_stats)





def recordings(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    if _throttle("maintenance:recordings", _MAINTENANCE_INTERVAL_SECONDS):

        cleanup_expired_recordings()

        cleanup_missing_recordings(limit=_MISSING_MEDIA_CLEANUP_LIMIT)
        cleanup_missing_snapshots(limit=_MISSING_MEDIA_CLEANUP_LIMIT)
        ensure_recording_copies()

        sync_recordings_from_files()

    qs = Recording.objects.select_related("device").order_by("-start_time")



    device_id = request.GET.get("device_id")

    level = request.GET.get("level")

    is_key = request.GET.get("is_key")

    file_type = request.GET.get("file_type")

    start = request.GET.get("start")

    end = request.GET.get("end")



    if device_id:

        qs = qs.filter(device__device_id=device_id)

    if level:

        try:

            level_val = int(level)

            qs = qs.filter(level=level_val)

        except ValueError:

            pass

    if is_key in {"1", "true", "yes"}:

        qs = qs.filter(is_key=True)

    if is_key in {"0", "false", "no"}:

        qs = qs.filter(is_key=False)

    if file_type in {"mp4", "jpg"}:

        qs = qs.filter(file_path__iendswith=f".{file_type}")

    if start:
        dt = _parse_range_value(start, end=False)
        if dt:
            qs = qs.filter(start_time__gte=dt)

    if end:
        dt = _parse_range_value(end, end=True)
        if dt:
            qs = qs.filter(end_time__lte=dt)



    try:

        page_size = int(request.GET.get("page_size") or 50)

    except (TypeError, ValueError):

        page_size = 50

    page_size = max(1, min(page_size, 200))

    try:

        page = int(request.GET.get("page") or 1)

    except (TypeError, ValueError):

        page = 1

    page = max(1, page)

    total_count = qs.count()

    start_idx = (page - 1) * page_size

    end_idx = start_idx + page_size



    key_count = qs.filter(is_key=True).count()

    storage_stats = _get_storage_stats()

    storage_total_gb = storage_stats["storage_total_gb"]

    storage_used_gb = storage_stats["storage_used_gb"]

    storage_free_gb = storage_stats["storage_free_gb"]

    storage_usage_percent = storage_stats["storage_usage_percent"]

    media_used_mb = storage_stats["media_used_mb"]

    data = []

    current_tz = timezone.get_current_timezone()
    copy_policy = str(
        getattr(settings, "RECORDING_COPY_POLICY", os.getenv("RECORDING_COPY_POLICY", "urgent_only"))
    ).strip().lower() or "urgent_only"

    for rec in qs[start_idx:end_idx]:

        start_local = timezone.localtime(rec.start_time, current_tz) if rec.start_time else None

        end_local = timezone.localtime(rec.end_time, current_tz) if rec.end_time else None
        copy_abs = recording_copy_abs_path(rec)
        copy_required = is_copy_required(int(rec.level or 1))
        copy_exists = bool(copy_abs and os.path.exists(copy_abs))
        copy_url = recording_copy_url(rec) if copy_abs else None

        data.append(

            {

                "id": rec.id,

                "level": rec.level,

                "archive_label": _level_to_archive_label(rec.level),

                "archive_dir": _level_dir_name(rec.level),

                "is_key": rec.is_key,

                "start_time": rec.start_time,

                "end_time": rec.end_time,

                "start_time_local": start_local.strftime("%Y-%m-%d %H:%M:%S")

                if start_local

                else None,

                "end_time_local": end_local.strftime("%Y-%m-%d %H:%M:%S") if end_local else None,

                "file_path": rec.file_path,

                "device__name": rec.device.name if rec.device else None,

                "device__device_id": rec.device.device_id if rec.device else None,

                "retention_days": rec.retention_days,

                "expire_at": rec.expire_at,

                "source_event_id": rec.source_event_id,
                "copy_required": copy_required,
                "copy_exists": copy_exists,
                "copy_file_path": copy_url or "",

            }

        )

    return JsonResponse(

        {

            "items": data,

            "total": total_count,

            "page": page,

            "page_size": page_size,

            "key_count": key_count,

            "storage_usage_percent": storage_usage_percent,

            "storage_total_gb": storage_total_gb,

            "storage_used_gb": storage_used_gb,

            "storage_free_gb": storage_free_gb,

            "media_used_mb": media_used_mb,

            "retention_policy": {"urgent": 180, "important": 90, "normal": 30},

            "cleanup_enabled": True,

            "copy_policy": copy_policy,

        }

    )





def storage_cleanup(request):

    if request.method not in ("POST", "DELETE"):

        return JsonResponse({"error": "method_not_allowed"}, status=405)
    perm_error = _require_admin(request)
    if perm_error:
        return perm_error



    removed_expired = cleanup_expired_recordings()

    removed_missing_recordings = cleanup_missing_recordings()

    removed_missing_snapshots = cleanup_missing_snapshots()
    repaired_copies = ensure_recording_copies()



    return JsonResponse(

        {

            "ok": True,

            "removed_expired": removed_expired,

            "removed_missing_recordings": removed_missing_recordings,

            "removed_missing_snapshots": removed_missing_snapshots,
            "repaired_copies": repaired_copies,

        }

    )





def recording_stats(request):

    try:

        days = int(request.GET.get("days") or 7)

    except (TypeError, ValueError):

        days = 7

    days = max(1, min(days, 30))

    cache_key = f"recording_stats:{days}"

    payload = _cache_get_or_set(

        cache_key,

        _STATS_CACHE_SECONDS,

        lambda: compute_recording_stats(days),

    )

    return JsonResponse(payload)





def recording_delete(request, recording_id):

    if request.method not in ("POST", "DELETE"):

        return JsonResponse({"error": "method_not_allowed"}, status=405)

    if not request.user.is_authenticated:

        return JsonResponse({"error": "auth_required"}, status=401)

    try:

        recording = Recording.objects.select_related("device").get(id=recording_id)

    except Recording.DoesNotExist:

        return JsonResponse({"error": "not_found"}, status=404)



    if not _user_can_manage_device(request.user, recording.device):

        return JsonResponse({"error": "forbidden"}, status=403)



    abs_path = None

    if recording.file_path:

        if recording.file_path.startswith("/") or recording.file_path.startswith("http"):

            abs_path = media_path_from_url(recording.file_path)

        elif recording.device and recording.device.device_id:

            abs_path = os.path.join(

                settings.MEDIA_ROOT,

                "recordings",

                recording.device.device_id,

                recording.file_path,

            )

    if abs_path and os.path.exists(abs_path):

        try:

            os.remove(abs_path)

        except OSError:

            pass

    delete_recording_copy(recording)



    recording.delete()

    return JsonResponse({"ok": True})


@csrf_exempt
def heartbeat(request):

    if request.method != "POST":

        return JsonResponse({"error": "method_not_allowed"}, status=405)

    auth_error, auth_ctx = _resolve_ingest_auth(
        request,
        "event",
        allow_session=False,
        force_auth=True,
    )
    if auth_error:
        return auth_error
    auth_mode = str((auth_ctx or {}).get("auth_mode") or "none")

    payload = {}
    content_type = request.headers.get("Content-Type", "")
    if "application/json" in content_type:
        try:
            payload = json.loads(request.body.decode("utf-8"))
        except json.JSONDecodeError:
            return JsonResponse({"error": "invalid_json"}, status=400)
    else:
        payload = request.POST.dict()



    device_id = payload.get("device_id")

    status = payload.get("status")



    if not device_id:

        return JsonResponse({"error": "device_id_required"}, status=400)



    try:

        device = Device.objects.get(device_id=device_id)

    except Device.DoesNotExist:
        auto_create = settings.DEBUG or str(os.getenv("AUTO_CREATE_DEVICE", "")).lower() in {
            "1",
            "true",
            "yes",
            "y",
        }
        if not auto_create:
            return JsonResponse({"error": "device_not_found"}, status=404)

        region, _ = Region.objects.get_or_create(
            code="default",
            defaults={"name": "姒涙顓婚崠鍝勭厵"},
        )
        police_type, _ = PoliceType.objects.get_or_create(
            code="default",
            defaults={"name": "姒涙顓荤拃锔绢潚"},
        )
        stream_url = (
            payload.get("stream_url")
            or payload.get("capture_url")
            or os.getenv("CAPTURE_URL", "")
        )
        device = Device.objects.create(
            name=payload.get("device_name") or payload.get("name") or device_id,
            device_id=device_id,
            region=region,
            police_type=police_type,
            status="online",
            stream_url=stream_url,
        )



    prev_status = device.status
    prev_last_seen = device.last_seen
    now_time = timezone.now()

    if status in {"online", "offline", "fault"}:

        device.status = status

    else:

        device.status = "online"



    device.last_seen = now_time

    device.save(update_fields=["status", "last_seen"])

    auto_enabled = getattr(settings, "HEARTBEAT_AUTO_EVENT", False)
    cooldown = int(getattr(settings, "HEARTBEAT_AUTO_EVENT_COOLDOWN_SECONDS", 120))
    timeout_seconds = int(getattr(settings, "HEARTBEAT_TIMEOUT_SECONDS", 30))
    if (
        auto_enabled
        and device.status == "online"
        and device.stream_url
    ):
        offline_gap = (
            prev_last_seen is None
            or (now_time - prev_last_seen).total_seconds() > timeout_seconds
        )
        status_changed = prev_status != "online"
        if offline_gap or status_changed:
            cache_key = f"heartbeat:auto_event:{device.device_id}"
            if cache.add(cache_key, now_time.timestamp(), cooldown):
                event = Event.objects.create(
                    device=device,
                    event_type="other",
                    level=1,
                    confidence=None,
                )
                try:
                    from core.clipper import (
                        capture_snapshot_for_event,
                        capture_clip_for_event,
                    )

                    clip_enabled = getattr(settings, "CLIP_ENABLED", False)
                    if clip_enabled:
                        if getattr(settings, "TESTING", False):
                            capture_clip_for_event(event.id, device.stream_url, event.level)
                        else:
                            from threading import Thread

                            Thread(
                                target=capture_clip_for_event,
                                args=(event.id, device.stream_url, event.level),
                                daemon=True,
                            ).start()
                    else:
                        if getattr(settings, "TESTING", False):
                            capture_snapshot_for_event(event.id, device.stream_url)
                        else:
                            from threading import Thread

                            Thread(
                                target=capture_snapshot_for_event,
                                args=(event.id, device.stream_url),
                                daemon=True,
                            ).start()
                except Exception:
                    pass



    return JsonResponse(

        {

            "ok": True,

            "device_id": device.device_id,

            "status": device.status,

            "last_seen": device.last_seen,
            "auth_mode": auth_mode,

        }

    )





def _read_api_payload(request):
    payload = {}
    if request.method == "POST":
        content_type = request.headers.get("Content-Type", "")
        if "application/json" in content_type and request.body:
            try:
                payload = json.loads(request.body.decode("utf-8"))
            except json.JSONDecodeError:
                return None, JsonResponse({"error": "invalid_json"}, status=400)
        else:
            payload = request.POST.dict()
    else:
        payload = request.GET.dict()

    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        return None, JsonResponse({"error": "invalid_payload"}, status=400)
    return payload, None


def _edge_normalize_status(value, default="online"):
    status = str(value or "").strip().lower()
    if status in {"online", "offline", "fault"}:
        return status
    return default


def _edge_normalize_capabilities(value):
    if isinstance(value, list):
        raw_items = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raw_items = []
        else:
            parsed = None
            if text.startswith("["):
                try:
                    parsed = json.loads(text)
                except Exception:
                    parsed = None
            if isinstance(parsed, list):
                raw_items = parsed
            else:
                raw_items = [item.strip() for item in text.split(",")]
    else:
        raw_items = []

    items = []
    seen = set()
    for item in raw_items:
        name = str(item or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        items.append(name[:64])
    return items


def _edge_normalize_extra(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            return None
    return None


def _edge_serialize(node: EdgeNode, *, computed_status=None):
    caps = node.capabilities if isinstance(node.capabilities, list) else []
    extra = node.extra if isinstance(node.extra, dict) else None
    status = computed_status or node.status
    return {
        "id": node.id,
        "node_id": node.node_id,
        "name": node.name,
        "host": node.host,
        "ip_address": node.ip_address,
        "version": node.version,
        "runtime": node.runtime,
        "status": status,
        "status_raw": node.status,
        "capabilities": caps,
        "extra": extra,
        "registered_at": node.registered_at,
        "last_seen": node.last_seen,
        "updated_at": node.updated_at,
    }


def _edge_compute_status(node: EdgeNode, *, now, heartbeat_timeout: float, offline_grace: float):
    if node.status == "fault":
        return "fault", None
    if not node.last_seen:
        return "offline", None
    age_seconds = max(0.0, (now - node.last_seen).total_seconds())
    if age_seconds <= heartbeat_timeout:
        return "online", age_seconds
    if age_seconds <= (heartbeat_timeout + offline_grace):
        return "stale", age_seconds
    return "offline", age_seconds


def _edge_platform_status_config():
    _, _, platform_cfg = _get_worker_resolved("platform")
    heartbeat_timeout = _clamp_float(
        platform_cfg.get("edge_heartbeat_timeout_seconds"), 10.0, 3600.0, 60.0
    )
    offline_grace = _clamp_float(
        platform_cfg.get("edge_offline_grace_seconds"), 0.0, 3600.0, 30.0
    )
    alert_cooldown = _clamp_float(
        platform_cfg.get("edge_alert_cooldown_seconds"), 0.0, 3600.0, 120.0
    )
    return heartbeat_timeout, offline_grace, alert_cooldown


def _edge_get_last_computed_status(node: EdgeNode):
    extra = node.extra if isinstance(node.extra, dict) else {}
    raw = str(extra.get("last_computed_status") or "").strip().lower()
    if raw in {"online", "stale", "offline", "fault"}:
        return raw
    return None


def _edge_set_last_computed_status(node: EdgeNode, status: str):
    extra = dict(node.extra) if isinstance(node.extra, dict) else {}
    if extra.get("last_computed_status") == status:
        return
    extra["last_computed_status"] = status
    node.extra = extra
    node.save(update_fields=["extra", "updated_at"])


def _edge_alert_profile(from_status: str, to_status: str):
    from_key = str(from_status or "").strip().lower()
    to_key = str(to_status or "").strip().lower()
    if to_key == "fault":
        return ("fault", 3, "状态异常")
    if to_key == "offline":
        return ("offline", 2, "离线")
    if to_key == "stale":
        return ("stale", 1, "心跳超时")
    if to_key == "online" and from_key in {"offline", "stale", "fault"}:
        return ("recovered", 1, "恢复在线")
    return None


def _edge_emit_status_alert(
    node: EdgeNode,
    *,
    from_status: str,
    to_status: str,
    source: str = "runtime",
    cooldown_seconds: float = 120.0,
):
    profile = _edge_alert_profile(from_status, to_status)
    if not profile:
        return None
    alert_type, level, text = profile
    dedupe_key = f"edge:alert:{node.node_id}:{alert_type}:{to_status}"
    if cooldown_seconds > 0 and not cache.add(dedupe_key, int(time.time()), int(round(cooldown_seconds))):
        return None
    title = node.name or node.node_id
    message = f"{title} {text}"
    return EdgeNodeAlert.objects.create(
        node=node,
        alert_type=alert_type,
        level=level,
        from_status=str(from_status or ""),
        to_status=str(to_status or ""),
        source=source,
        message=message,
    )


def _edge_touch_transition_alert(
    node: EdgeNode,
    *,
    from_status: str | None,
    to_status: str,
    source: str,
    cooldown_seconds: float,
):
    prev = str(from_status or "").strip().lower()
    curr = str(to_status or "").strip().lower()
    if not curr:
        return None
    alert = None
    if prev and prev != curr:
        alert = _edge_emit_status_alert(
            node,
            from_status=prev,
            to_status=curr,
            source=source,
            cooldown_seconds=cooldown_seconds,
        )
    _edge_set_last_computed_status(node, curr)
    return alert


def _serialize_edge_alert(alert: EdgeNodeAlert):
    node = alert.node
    return {
        "id": alert.id,
        "node_id": node.node_id if node else "",
        "node_name": node.name if node else "",
        "alert_type": alert.alert_type,
        "level": alert.level,
        "from_status": alert.from_status,
        "to_status": alert.to_status,
        "source": alert.source,
        "message": alert.message,
        "created_at": alert.created_at,
    }


def _edge_extract_node_id(payload):
    return str(payload.get("node_id") or payload.get("id") or "").strip()


@csrf_exempt
def edge_register(request):
    if request.method != "POST":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    auth_error, auth_ctx = _resolve_ingest_auth(
        request,
        "edge",
        allow_session=False,
        force_auth=True,
    )
    if auth_error:
        return auth_error
    auth_mode = str((auth_ctx or {}).get("auth_mode") or "none")

    payload, error = _read_api_payload(request)
    if error:
        return error

    node_id = _edge_extract_node_id(payload)
    if not node_id:
        return JsonResponse({"error": "node_id_required"}, status=400)

    heartbeat_timeout, offline_grace, alert_cooldown = _edge_platform_status_config()
    now_time = timezone.now()
    node, created = EdgeNode.objects.get_or_create(
        node_id=node_id,
        defaults={
            "name": str(payload.get("name") or payload.get("node_name") or node_id).strip(),
            "host": str(payload.get("host") or payload.get("hostname") or "").strip(),
            "ip_address": (str(payload.get("ip_address") or payload.get("ip") or "").strip() or None),
            "version": str(payload.get("version") or payload.get("agent_version") or "").strip(),
            "runtime": str(payload.get("runtime") or payload.get("platform") or "").strip(),
            "status": "online",
            "capabilities": _edge_normalize_capabilities(payload.get("capabilities")),
            "extra": _edge_normalize_extra(payload.get("extra")),
            "last_seen": now_time,
        },
    )
    prev_computed = _edge_get_last_computed_status(node)
    prev_status = str(node.status or "").strip().lower() or "offline"

    node.name = str(payload.get("name") or payload.get("node_name") or node.name or node_id).strip()
    node.host = str(payload.get("host") or payload.get("hostname") or node.host or "").strip()
    node.ip_address = str(payload.get("ip_address") or payload.get("ip") or node.ip_address or "").strip() or None
    node.version = str(payload.get("version") or payload.get("agent_version") or node.version or "").strip()
    node.runtime = str(payload.get("runtime") or payload.get("platform") or node.runtime or "").strip()
    node.status = _edge_normalize_status(payload.get("status"), "online")
    if "capabilities" in payload:
        node.capabilities = _edge_normalize_capabilities(payload.get("capabilities"))
    if "extra" in payload:
        node.extra = _edge_normalize_extra(payload.get("extra"))
    node.last_seen = now_time
    node.save()

    computed_status, _ = _edge_compute_status(
        node,
        now=now_time,
        heartbeat_timeout=heartbeat_timeout,
        offline_grace=offline_grace,
    )
    alert = _edge_touch_transition_alert(
        node,
        from_status=prev_computed or prev_status,
        to_status=computed_status,
        source="register",
        cooldown_seconds=alert_cooldown,
    )
    return JsonResponse(
        {
            "ok": True,
            "created": created,
            "status_transition_alerted": bool(alert),
            "alert": _serialize_edge_alert(alert) if alert else None,
            "auth_mode": auth_mode,
            **_edge_serialize(node, computed_status=computed_status),
        }
    )


@csrf_exempt
def edge_heartbeat(request):
    if request.method != "POST":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    auth_error, auth_ctx = _resolve_ingest_auth(
        request,
        "edge",
        allow_session=False,
        force_auth=True,
    )
    if auth_error:
        return auth_error
    auth_mode = str((auth_ctx or {}).get("auth_mode") or "none")

    payload, error = _read_api_payload(request)
    if error:
        return error

    node_id = _edge_extract_node_id(payload)
    if not node_id:
        return JsonResponse({"error": "node_id_required"}, status=400)

    heartbeat_timeout, offline_grace, alert_cooldown = _edge_platform_status_config()
    now_time = timezone.now()
    default_status = _edge_normalize_status(payload.get("status"), "online")
    node, created = EdgeNode.objects.get_or_create(
        node_id=node_id,
        defaults={
            "name": str(payload.get("name") or payload.get("node_name") or node_id).strip(),
            "host": str(payload.get("host") or payload.get("hostname") or "").strip(),
            "ip_address": (str(payload.get("ip_address") or payload.get("ip") or "").strip() or None),
            "version": str(payload.get("version") or payload.get("agent_version") or "").strip(),
            "runtime": str(payload.get("runtime") or payload.get("platform") or "").strip(),
            "status": default_status,
            "capabilities": _edge_normalize_capabilities(payload.get("capabilities")),
            "extra": _edge_normalize_extra(payload.get("extra")),
            "last_seen": now_time,
        },
    )
    prev_computed = _edge_get_last_computed_status(node)
    prev_status = str(node.status or "").strip().lower() or "offline"

    if not created:
        if "status" in payload:
            node.status = _edge_normalize_status(payload.get("status"), node.status or "online")
        elif node.status != "fault":
            node.status = "online"

        if "name" in payload or "node_name" in payload:
            node.name = str(payload.get("name") or payload.get("node_name") or "").strip()
        if "host" in payload or "hostname" in payload:
            node.host = str(payload.get("host") or payload.get("hostname") or "").strip()
        if "ip_address" in payload or "ip" in payload:
            node.ip_address = str(payload.get("ip_address") or payload.get("ip") or "").strip() or None
        if "version" in payload or "agent_version" in payload:
            node.version = str(payload.get("version") or payload.get("agent_version") or "").strip()
        if "runtime" in payload or "platform" in payload:
            node.runtime = str(payload.get("runtime") or payload.get("platform") or "").strip()
        if "capabilities" in payload:
            node.capabilities = _edge_normalize_capabilities(payload.get("capabilities"))
        if "extra" in payload:
            node.extra = _edge_normalize_extra(payload.get("extra"))
        node.last_seen = now_time
        node.save()
    else:
        node.save(update_fields=["updated_at"])

    computed_status, _ = _edge_compute_status(
        node,
        now=now_time,
        heartbeat_timeout=heartbeat_timeout,
        offline_grace=offline_grace,
    )
    alert = _edge_touch_transition_alert(
        node,
        from_status=prev_computed or prev_status,
        to_status=computed_status,
        source="heartbeat",
        cooldown_seconds=alert_cooldown,
    )
    return JsonResponse(
        {
            "ok": True,
            "created": created,
            "status_transition_alerted": bool(alert),
            "alert": _serialize_edge_alert(alert) if alert else None,
            "auth_mode": auth_mode,
            **_edge_serialize(node, computed_status=computed_status),
        }
    )


def edge_nodes(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    heartbeat_timeout, offline_grace, alert_cooldown = _edge_platform_status_config()
    now_time = timezone.now()

    items = []
    for node in EdgeNode.objects.order_by("node_id", "id"):
        prev_computed = _edge_get_last_computed_status(node)
        computed_status, age_seconds = _edge_compute_status(
            node,
            now=now_time,
            heartbeat_timeout=heartbeat_timeout,
            offline_grace=offline_grace,
        )
        _edge_touch_transition_alert(
            node,
            from_status=prev_computed or node.status,
            to_status=computed_status,
            source="sweep",
            cooldown_seconds=alert_cooldown,
        )
        item = _edge_serialize(node, computed_status=computed_status)
        item["heartbeat_age_seconds"] = round(age_seconds, 3) if age_seconds is not None else None
        items.append(item)

    return JsonResponse(
        {
            "items": items,
            "heartbeat_timeout_seconds": heartbeat_timeout,
            "offline_grace_seconds": offline_grace,
            "generated_at": now_time,
        }
    )


def edge_alerts(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    node_id = str(request.GET.get("node_id") or "").strip()
    try:
        limit = int(request.GET.get("limit") or 20)
    except (TypeError, ValueError):
        limit = 20
    limit = max(1, min(limit, 100))

    qs = EdgeNodeAlert.objects.select_related("node").order_by("-created_at", "-id")
    if node_id:
        qs = qs.filter(node__node_id=node_id)
    rows = list(qs[:limit])

    items = [_serialize_edge_alert(row) for row in rows]
    summary = {
        "fault": sum(1 for item in items if item.get("alert_type") == "fault"),
        "offline": sum(1 for item in items if item.get("alert_type") == "offline"),
        "stale": sum(1 for item in items if item.get("alert_type") == "stale"),
        "recovered": sum(1 for item in items if item.get("alert_type") == "recovered"),
    }
    return JsonResponse({"items": items, "summary": summary, "limit": limit, "node_id": node_id or None})


def _resolve_ai_proxy_auth(request):
    return _resolve_ingest_auth(
        request,
        "edge",
        allow_session=True,
        force_auth=True,
    )


def ai_context(request):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    auth_error, auth_ctx = _resolve_ai_proxy_auth(request)
    if auth_error:
        return auth_error

    event_limit = _to_int(
        request.GET.get("event_limit") or getattr(settings, "AI_PROXY_CONTEXT_EVENT_LIMIT", 5),
        getattr(settings, "AI_PROXY_CONTEXT_EVENT_LIMIT", 5),
    )
    context = build_context_snapshot(
        device_id=str(request.GET.get("device_id") or "").strip(),
        node_id=str(request.GET.get("node_id") or "").strip(),
        event_type=str(request.GET.get("event_type") or "").strip(),
        event_limit=event_limit,
    )
    return JsonResponse(
        {
            "ok": True,
            "auth_mode": str((auth_ctx or {}).get("auth_mode") or "none"),
            "context": context,
        }
    )


@csrf_exempt
def ai_action(request):
    if request.method != "POST":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    auth_error, auth_ctx = _resolve_ai_proxy_auth(request)
    if auth_error:
        return auth_error

    payload, error = _read_api_payload(request)
    if error:
        return error

    action = str(payload.get("action") or "").strip()
    if not action:
        return JsonResponse({"error": "action_required"}, status=400)

    try:
        result = run_ai_action(action, payload)
    except ValueError:
        return JsonResponse({"error": "invalid_action"}, status=400)

    return JsonResponse(
        {
            "ok": True,
            "action": action,
            "auth_mode": str((auth_ctx or {}).get("auth_mode") or "none"),
            "result": result,
        }
    )


@csrf_exempt
def ai_chat(request):
    if request.method != "POST":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    auth_error, auth_ctx = _resolve_ai_proxy_auth(request)
    if auth_error:
        return auth_error

    payload, error = _read_api_payload(request)
    if error:
        return error

    message = str(payload.get("message") or payload.get("prompt") or "").strip()
    if not message:
        return JsonResponse({"error": "message_required"}, status=400)

    resolved_device_id = _openai_compatible_device_id(payload, message)
    if resolved_device_id and not str(payload.get("device_id") or "").strip():
        payload = dict(payload)
        payload["device_id"] = resolved_device_id

    event_limit = _to_int(
        payload.get("event_limit") or getattr(settings, "AI_PROXY_CONTEXT_EVENT_LIMIT", 5),
        getattr(settings, "AI_PROXY_CONTEXT_EVENT_LIMIT", 5),
    )
    context = build_context_snapshot(
        device_id=str(payload.get("device_id") or "").strip(),
        node_id=str(payload.get("node_id") or "").strip(),
        event_type=str(payload.get("event_type") or "").strip(),
        event_limit=event_limit,
    )

    direct_reply = _openai_compatible_direct_reply(message, context)
    if direct_reply:
        direct_reply = _ai_enforce_triplet_reply(
            direct_reply,
            message=message,
            context=context,
        )
        return JsonResponse(
            {
                "ok": True,
                "reply": direct_reply,
                "session_id": str(payload.get("session_id") or uuid4()),
                "action_result": None,
                "context": context,
                "auth_mode": str((auth_ctx or {}).get("auth_mode") or "none"),
                "provider": "direct",
                "model": "camera-system-ai",
                "usage": {
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                },
            }
        )

    action_result = None
    action = str(payload.get("action") or "").strip()
    if action:
        try:
            action_result = run_ai_action(action, payload)
        except ValueError:
            return JsonResponse({"error": "invalid_action"}, status=400)

    try:
        reply, upstream = proxy_chat_completion(
            message=message,
            context=context,
            action_result=action_result,
        )
    except RuntimeError as exc:
        error_text = str(exc or "").strip().lower()
        if error_text == "missing_openai_api_key":
            return JsonResponse({"error": "openai_not_configured"}, status=503)
        return JsonResponse(
            {
                "error": "openai_runtime_error",
                "detail": str(exc),
            },
            status=502,
        )
    except AIHTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8")
        except Exception:
            body = ""
        detail = {}
        if body:
            try:
                detail = json.loads(body)
            except Exception:
                detail = {"raw": body[:500]}
        if is_quota_error_detail(detail):
            reply, upstream = build_mock_reply(
                message=message,
                context=context,
                action_result=action_result,
                reason="insufficient_quota",
            )
            reply = _ai_enforce_triplet_reply(reply, message=message, context=context)
            return JsonResponse(
                {
                    "ok": True,
                    "reply": reply,
                    "session_id": str(payload.get("session_id") or uuid4()),
                    "action_result": action_result,
                    "context": context,
                    "auth_mode": str((auth_ctx or {}).get("auth_mode") or "none"),
                    "provider": upstream.get("provider"),
                    "model": upstream.get("model"),
                    "usage": upstream.get("usage"),
                    "degraded": True,
                    "fallback_reason": upstream.get("fallback_reason"),
                }
            )
        return JsonResponse(
            {
                "error": "openai_http_error",
                "status_code": int(getattr(exc, "code", 502) or 502),
                "detail": detail,
            },
            status=502,
        )
    except AIURLError as exc:
        return JsonResponse(
            {
                "error": "openai_network_error",
                "detail": str(getattr(exc, "reason", exc)),
            },
            status=502,
        )

    reply = _ai_enforce_triplet_reply(reply, message=message, context=context)
    return JsonResponse(
        {
            "ok": True,
            "reply": reply,
            "session_id": str(payload.get("session_id") or uuid4()),
            "action_result": action_result,
            "context": context,
            "auth_mode": str((auth_ctx or {}).get("auth_mode") or "none"),
            "provider": upstream.get("provider"),
            "model": upstream.get("model"),
            "usage": upstream.get("usage"),
        }
    )


def _openai_compatible_content_text(content) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for item in content:
            if not isinstance(item, dict):
                continue
            text = item.get("text") or item.get("content")
            if isinstance(text, str) and text.strip():
                parts.append(text.strip())
        return "\n".join(parts).strip()
    return ""


def _openai_compatible_last_user_message(payload: dict) -> str:
    messages = payload.get("messages")
    if isinstance(messages, list):
        for item in reversed(messages):
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "").strip().lower()
            if role and role != "user":
                continue
            text = _openai_compatible_content_text(item.get("content"))
            if text:
                return text
    return str(payload.get("message") or payload.get("prompt") or "").strip()


def _openai_compatible_device_id(payload: dict, message: str) -> str:
    device_id = str(payload.get("device_id") or "").strip()
    if device_id:
        return device_id
    # Accept compact Chinese prompts like "CAM-003最近告警" (no whitespace)
    # and still avoid matching inside longer ASCII identifiers.
    match = re.search(r"(?<![A-Za-z0-9_-])CAM-[A-Za-z0-9_-]+", str(message or ""), re.IGNORECASE)
    return match.group(0).upper() if match else ""


def _openai_compatible_error(message: str, status: int, code: str):
    return JsonResponse(
        {
            "error": {
                "message": str(message or code),
                "type": "invalid_request_error",
                "code": str(code or "request_error"),
            }
        },
        status=status,
    )


def _openai_compatible_success(reply: str, *, model: str, usage: dict | None, stream: bool):
    response_id = f"chatcmpl-{uuid4().hex}"
    created = int(time.time())
    usage_payload = {
        "prompt_tokens": int((usage or {}).get("prompt_tokens") or 0),
        "completion_tokens": int((usage or {}).get("completion_tokens") or 0),
        "total_tokens": int((usage or {}).get("total_tokens") or 0),
    }
    model_name = str(model or "camera-system-ai")

    if stream:
        def generate():
            chunk = {
                "id": response_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model_name,
                "choices": [
                    {
                        "index": 0,
                        "delta": {"role": "assistant", "content": str(reply or "")},
                        "finish_reason": None,
                    }
                ],
            }
            done = {
                "id": response_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model_name,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
            yield "data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n"
            yield "data: " + json.dumps(done, ensure_ascii=False) + "\n\n"
            yield "data: [DONE]\n\n"

        return StreamingHttpResponse(generate(), content_type="text/event-stream")

    return JsonResponse(
        {
            "id": response_id,
            "object": "chat.completion",
            "created": created,
            "model": model_name,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": str(reply or "")},
                    "finish_reason": "stop",
                }
            ],
            "usage": usage_payload,
        }
    )


def _is_ai_connection_test(message: str) -> bool:
    text = str(message or "")
    return "连接成功" in text and ("只回复" in text or "仅回复" in text or "reply" in text.lower())


def _ai_event_type_label(event_type: str) -> str:
    return {
        "crowd": "人员聚集",
        "intrusion": "区域入侵",
        "plate": "车牌识别",
        "speed": "速度检测",
        "flow": "流量统计",
        "parking": "违停检测",
        "fire": "火灾检测",
        "smoke": "烟雾检测",
        "temperature": "温度异常",
        "face": "人脸识别",
        "entry": "入场统计",
        "exit": "离场统计",
        "fall": "人员摔倒",
        "other": "其他事件",
    }.get(str(event_type or "").strip(), str(event_type or "未知事件"))


def _ai_level_label(level) -> str:
    try:
        level_num = int(level)
    except (TypeError, ValueError):
        level_num = 0
    return {1: "一般", 2: "重要", 3: "紧急"}.get(level_num, "未知")


def _ai_time_label(value) -> str:
    if not value:
        return "时间未知"
    try:
        dt = timezone.localtime(value) if hasattr(value, "tzinfo") else parse_datetime(str(value))
        if dt:
            dt = timezone.localtime(dt) if getattr(dt, "tzinfo", None) else dt
            return dt.strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        pass
    return str(value)


_AI_SCOPE_BY_DEVICE_ID = {
    "CAM-002": "traffic",
    "CAM-003": "environment",
    "CAM-004": "personnel",
}

_AI_SCOPE_LABEL = {
    "traffic": "车辆测试",
    "environment": "环境测试",
    "personnel": "人员测试",
    "general": "综合监控",
}

_AI_SCOPE_EVENT_LABELS = {
    "traffic": [
        ("plate", "车牌识别"),
        ("speed", "速度检测"),
        ("parking", "违停检测"),
        ("flow", "流量统计"),
    ],
    "environment": [
        ("fire", "火灾检测"),
        ("smoke", "烟雾检测"),
        ("temperature", "温度异常"),
    ],
    "personnel": [
        ("entry", "入场统计"),
        ("exit", "离场统计"),
        ("face", "人脸识别"),
        ("fall", "人员摔倒"),
        ("crowd", "人员聚集"),
        ("intrusion", "区域入侵"),
    ],
}


def _ai_extract_device_id_from_text_or_context(message: str, context: dict) -> str:
    text = str(message or "")
    match = re.search(r"(?<![A-Za-z0-9_-])CAM-[A-Za-z0-9_-]+", text, re.IGNORECASE)
    if match:
        return str(match.group(0) or "").upper()
    device = context.get("device") if isinstance(context, dict) else None
    if isinstance(device, dict):
        return str(device.get("device_id") or "").strip().upper()
    return ""


def _ai_infer_scope_for_device(device: Device) -> str:
    device_id = str(getattr(device, "device_id", "") or "").strip().upper()
    if device_id in _AI_SCOPE_BY_DEVICE_ID:
        return _AI_SCOPE_BY_DEVICE_ID[device_id]

    name = str(getattr(device, "name", "") or "").strip()
    police = str(getattr(getattr(device, "police_type", None), "name", "") or "").strip()
    sample_text = f"{name} {police}"
    if any(token in sample_text for token in ("车辆", "车流", "车牌")):
        return "traffic"
    if any(token in sample_text for token in ("环境", "烟雾", "火灾")):
        return "environment"
    if any(token in sample_text for token in ("人员", "人脸", "摔倒")):
        return "personnel"
    return "general"


def _ai_recent_extra_int(event_qs, *, event_types: list[str], keys: tuple[str, ...]) -> int | None:
    rows = list(event_qs.filter(event_type__in=event_types).order_by("-occurred_at", "-id")[:16])
    for item in rows:
        extra = item.extra if isinstance(item.extra, dict) else {}
        for key in keys:
            raw = extra.get(key)
            try:
                value = int(float(raw))
            except (TypeError, ValueError):
                continue
            if value >= 0:
                return value
    return None


def _ai_triggered_stats_text(triggered_stats: dict[str, int]) -> str:
    parts = [f"{label}{int(count)}次" for label, count in triggered_stats.items() if int(count or 0) > 0]
    return "、".join(parts) if parts else "近24小时暂无触发统计"


def _ai_build_device_recent_alert_profile(device_id: str) -> dict | None:
    device_key = str(device_id or "").strip().upper()
    if not device_key:
        return None

    device = Device.objects.select_related("police_type").filter(device_id=device_key).first()
    if not device:
        return None

    event_qs = Event.objects.filter(device=device).order_by("-occurred_at", "-id")
    latest = event_qs.first()
    now = timezone.now()
    since_24h = now - timezone.timedelta(hours=24)
    since_1h = now - timezone.timedelta(hours=1)

    scope = _ai_infer_scope_for_device(device)
    scope_events = list(EVENT_SCOPE_TYPES.get(scope, []))
    stats_pairs = _AI_SCOPE_EVENT_LABELS.get(scope, [])
    triggered_stats = {
        label: int(
            event_qs.filter(event_type=event_type, occurred_at__gte=since_24h).count()
        )
        for event_type, label in stats_pairs
    }

    payload = {
        "device_id": device_key,
        "device_name": str(getattr(device, "name", "") or device_key),
        "scope": scope,
        "scope_label": _AI_SCOPE_LABEL.get(scope, _AI_SCOPE_LABEL["general"]),
        "has_recent_alert": bool(latest),
        "latest_occurred_at": getattr(latest, "occurred_at", None),
        "latest_level_label": _ai_level_label(getattr(latest, "level", None)) if latest else "暂无",
        "triggered_stats": triggered_stats,
        "triggered_stats_text": _ai_triggered_stats_text(triggered_stats),
    }

    if scope == "traffic":
        flow_last_1h = int(
            event_qs.filter(event_type="flow", occurred_at__gte=since_1h).count()
        )
        flow_from_extra = _ai_recent_extra_int(
            event_qs,
            event_types=["flow"],
            keys=("flow_count", "vehicle_count", "current_count", "total_count", "count"),
        )
        payload["flow_last_1h"] = int(flow_last_1h)
        payload["flow_current"] = int(flow_from_extra) if flow_from_extra is not None else int(flow_last_1h)
    elif scope == "environment":
        payload["smoke_last_24h"] = int(
            event_qs.filter(event_type="smoke", occurred_at__gte=since_24h).count()
        )
    elif scope == "personnel":
        entry_24h = int(event_qs.filter(event_type="entry", occurred_at__gte=since_24h).count())
        exit_24h = int(event_qs.filter(event_type="exit", occurred_at__gte=since_24h).count())
        fall_24h = int(event_qs.filter(event_type="fall", occurred_at__gte=since_24h).count())
        current_people = _ai_recent_extra_int(
            event_qs,
            event_types=scope_events,
            keys=("person_count", "current_count", "total_count"),
        )
        if current_people is None:
            current_people = max(0, entry_24h - exit_24h)
        payload["current_people"] = int(current_people)
        payload["fall_last_24h"] = int(fall_24h)
        payload["has_fall_warning"] = bool(fall_24h > 0)

    return payload


def _ai_scope_recent_alert_sentence(message: str, context: dict) -> str:
    device_id = _ai_extract_device_id_from_text_or_context(message, context)
    if not device_id:
        return ""
    profile = _ai_build_device_recent_alert_profile(device_id)
    if not profile:
        return f"{device_id} 不在当前设备列表中，无法查询最近告警。"

    scope = str(profile.get("scope") or "general")
    scope_label = str(profile.get("scope_label") or "综合监控")
    latest_time = _ai_time_label(profile.get("latest_occurred_at"))
    latest_level = str(profile.get("latest_level_label") or "暂无")
    triggered_text = str(profile.get("triggered_stats_text") or "近24小时暂无触发统计")
    device_name = str(profile.get("device_name") or device_id)

    if scope == "traffic":
        flow_current = int(profile.get("flow_current") or 0)
        flow_last_1h = int(profile.get("flow_last_1h") or 0)
        return (
            f"{device_id}（{device_name}）最近告警：适用于{scope_label}；"
            f"触发统计：{triggered_text}；告警等级：{latest_level}；"
            f"路口车流量：当前估计{flow_current}辆（近1小时事件{flow_last_1h}次）；"
            f"最近告警时间：{latest_time}。"
        )
    if scope == "environment":
        smoke_last_24h = int(profile.get("smoke_last_24h") or 0)
        return (
            f"{device_id}（{device_name}）最近告警：适用于{scope_label}；"
            f"触发统计：{triggered_text}；风险等级：{latest_level}；"
            f"烟雾检测：近24小时{smoke_last_24h}次；最近告警时间：{latest_time}。"
        )
    if scope == "personnel":
        current_people = int(profile.get("current_people") or 0)
        fall_last_24h = int(profile.get("fall_last_24h") or 0)
        has_fall_warning = bool(profile.get("has_fall_warning"))
        return (
            f"{device_id}（{device_name}）最近告警：适用于{scope_label}；"
            f"触发统计：{triggered_text}；告警等级：{latest_level}；"
            f"画面总人数：{current_people}人；摔倒警告：{'有' if has_fall_warning else '无'}"
            f"（近24小时{fall_last_24h}次）；最近告警时间：{latest_time}。"
        )
    return ""


def _ai_recent_event_sentence(context: dict, limit: int = 1) -> str:
    events = context.get("recent_events") if isinstance(context, dict) else []
    events = events if isinstance(events, list) else []
    if not events:
        device = context.get("device") if isinstance(context, dict) else None
        device_id = (device or {}).get("device_id") if isinstance(device, dict) else ""
        return f"{device_id or '当前系统'} 暂无最近告警记录。"

    lines = []
    for event in events[: max(1, limit)]:
        if not isinstance(event, dict):
            continue
        device_name = event.get("device_name") or event.get("device_id") or "未知设备"
        event_type = _ai_event_type_label(event.get("event_type"))
        level = _ai_level_label(event.get("level"))
        occurred_at = _ai_time_label(event.get("occurred_at"))
        label = str(event.get("object_label") or event.get("behavior_label") or "").strip()
        suffix = f"，目标 {label}" if label else ""
        lines.append(f"{occurred_at}，{device_name} 触发{event_type}，等级{level}{suffix}。")
    return "\n".join(lines) if lines else "当前暂无可用告警记录。"


def _ai_device_live_counts_sentence(message: str, context: dict) -> str:
    text = str(message or "")
    lower_text = text.lower()
    wants_live_status = any(
        token in text or token in lower_text
        for token in (
            "设备情况",
            "设备状态",
            "实时画面",
            "实时情况",
            "当前画面",
            "现场画面",
            "有多少人",
            "车辆数量",
            "烟火",
            "device status",
            "live status",
            "realtime",
            "person count",
            "vehicle count",
            "fire count",
            "smoke count",
        )
    )
    if not wants_live_status:
        return ""

    device_id = _ai_extract_device_id_from_text_or_context(text, context)
    if not device_id:
        return "请先提供设备ID，例如 CAM-001。"

    cached = _alerts_realtime_cached_payload(device_id)
    age_seconds = _alerts_realtime_payload_age_seconds(cached)
    max_age_seconds = _clamp_float(
        os.getenv("ALERTS_REALTIME_MAX_AGE_SECONDS"),
        0.2,
        10.0,
        2.0,
    )

    payload = dict(cached) if isinstance(cached, dict) else {}
    if not payload or age_seconds is None or age_seconds > float(max_age_seconds):
        refreshed, refresh_error = _alerts_realtime_refresh_once(device_id)
        if refreshed:
            payload = dict(refreshed)
            age_seconds = _alerts_realtime_payload_age_seconds(payload)
        elif payload:
            payload["error"] = refresh_error or "realtime_unavailable"
        else:
            return f"{device_id} 当前无法获取实时统计，请检查摄像头流或模型状态。"

    person_count = int(payload.get("person_count") or 0)
    vehicle_count = int(payload.get("vehicle_count") or 0)
    fire_count = int(payload.get("fire_count") or 0)
    smoke_count = int(payload.get("smoke_count") or 0)
    fire_smoke_total = int(payload.get("fire_smoke_count") or (fire_count + smoke_count))
    stale_text = "--" if age_seconds is None else f"{round(float(age_seconds), 2)}秒"
    updated_at = _ai_time_label(payload.get("updated_at"))

    parts = [
        f"{device_id} 实时画面统计：",
        (
            f"人数 {person_count} 人，车辆 {vehicle_count} 辆，烟火总数 {fire_smoke_total} 处"
            f"（火焰 {fire_count}、烟雾 {smoke_count}）。"
            f" [person_count={person_count}, vehicle_count={vehicle_count},"
            f" fire_count={fire_count}, smoke_count={smoke_count}]"
        ),
        f"数据更新时间 {updated_at}，数据时延约 {stale_text}。",
    ]
    error_text = str(payload.get("error") or "").strip()
    if error_text:
        parts.append(f"当前实时流状态提示：{error_text}。")
    return "".join(parts)


def _ai_has_triplet_sections(reply: str) -> bool:
    text = str(reply or "").strip()
    if not text:
        return False
    return all(token in text for token in ("结论", "证据", "建议"))


def _ai_format_triplet_reply(conclusion: str, evidence: str, advice: str) -> str:
    return (
        f"结论：{str(conclusion or '').strip()}\n\n"
        f"证据：{str(evidence or '').strip()}\n\n"
        f"建议：{str(advice or '').strip()}"
    )


def _ai_parse_triplet_sections(reply: str) -> tuple[str, str, str] | None:
    text = str(reply or "").strip()
    if not text:
        return None
    match = re.search(
        r"结论[:：]\s*(.*?)\s*证据[:：]\s*(.*?)\s*建议[:：]\s*(.*)$",
        text,
        flags=re.S,
    )
    if not match:
        return None
    conclusion = str(match.group(1) or "").strip()
    evidence = str(match.group(2) or "").strip()
    advice = str(match.group(3) or "").strip()
    if not (conclusion and evidence and advice):
        return None
    return conclusion, evidence, advice


def _ai_extract_conclusion(reply: str) -> str:
    text = str(reply or "").strip()
    if not text:
        return "当前暂无可用结果。"
    first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    if not first_line:
        return "当前暂无可用结果。"
    first_sentence = re.split(r"[。！？!?；;]", first_line, maxsplit=1)[0].strip()
    summary = first_sentence or first_line
    return summary[:120]


def _ai_default_advice(*, message: str, reply: str, context: dict) -> str:
    text = f"{message or ''} {reply or ''}"
    if "紧急" in text or "等级3" in text:
        return "建议立即核查告警来源并优先处置高风险事件。"
    if "存储" in text:
        storage = context.get("storage") if isinstance(context, dict) else {}
        try:
            usage = float((storage or {}).get("storage_usage_percent"))
        except (TypeError, ValueError):
            usage = -1.0
        if usage >= 85:
            return "建议尽快清理过期录像并检查存储扩容计划。"
        if usage >= 70:
            return "建议持续关注存储趋势并预留清理窗口。"
        return "建议保持当前清理策略并定期巡检存储健康。"
    if "边缘节点" in text or "node" in text.lower():
        return "建议补充节点ID、时间范围或事件类型后继续查询。"
    if "告警" in text:
        return "建议结合告警时间与设备画面进行复核，必要时进入告警页面处置。"
    return "建议补充设备ID与时间范围以获得更精确结果。"


def _ai_enforce_triplet_reply(reply: str, *, message: str = "", context: dict | None = None) -> str:
    text = str(reply or "").strip()
    if not text:
        return _ai_format_triplet_reply(
            "当前暂无可用结果。",
            "当前响应为空。",
            "请稍后重试。",
        )
    if _ai_has_triplet_sections(text):
        parsed = _ai_parse_triplet_sections(text)
        if parsed:
            return _ai_format_triplet_reply(parsed[0], parsed[1], parsed[2])
        # If parsing failed but sections exist, still return original to avoid losing content.
        return text
    if _is_ai_connection_test(message):
        return text
    evidence = text.replace("\n", "；")
    return _ai_format_triplet_reply(
        _ai_extract_conclusion(text),
        evidence,
        _ai_default_advice(message=message, reply=text, context=context or {}),
    )


def _openai_compatible_direct_reply(message: str, context: dict) -> str:
    text = str(message or "").strip()
    if not text:
        return ""

    live_counts_reply = _ai_device_live_counts_sentence(text, context)
    if live_counts_reply:
        return live_counts_reply

    if "最近" in text and "告警" in text:
        scoped_reply = _ai_scope_recent_alert_sentence(text, context)
        if scoped_reply:
            return scoped_reply
        limit = 3 if any(key in text for key in ("3条", "三条", "列出")) else 1
        return _ai_recent_event_sentence(context, limit=limit)

    if "紧急" in text and "告警" in text:
        summary = context.get("summary") if isinstance(context, dict) else {}
        count = int((summary or {}).get("critical_events") or 0)
        if count <= 0:
            return "当前上下文中没有紧急告警。"
        return f"当前上下文中有 {count} 条紧急告警，建议进入告警管理页面优先核查。"

    if "存储" in text:
        storage = context.get("storage") if isinstance(context, dict) else {}
        recordings = context.get("recordings") if isinstance(context, dict) else {}
        if isinstance(storage, dict) and storage:
            return (
                "当前存储占用 "
                f"{storage.get('storage_usage_percent', '--')}%，"
                f"已用 {storage.get('storage_used_gb', '--')} GB，"
                f"剩余 {storage.get('storage_free_gb', '--')} GB；"
                f"近 {recordings.get('days', '--')} 天录像 {recordings.get('video_total', 0)} 个，"
                f"截图 {recordings.get('snapshot_total', 0)} 张。"
            )
    return ""


@csrf_exempt
def ai_openai_chat_completions(request):
    if request.method != "POST":
        return _openai_compatible_error("method_not_allowed", 405, "method_not_allowed")

    auth_error, _auth_ctx = _resolve_ai_proxy_auth(request)
    if auth_error:
        return auth_error

    payload, error = _read_api_payload(request)
    if error:
        return error

    message = _openai_compatible_last_user_message(payload)
    if not message:
        return _openai_compatible_error("message_required", 400, "message_required")

    stream = _to_bool(payload.get("stream"), False)
    requested_model = str(payload.get("model") or "camera-system-ai").strip()
    if _is_ai_connection_test(message):
        return _openai_compatible_success(
            "连接成功",
            model=requested_model,
            usage={"prompt_tokens": 0, "completion_tokens": 2, "total_tokens": 2},
            stream=stream,
        )

    event_limit = _to_int(
        payload.get("event_limit") or getattr(settings, "AI_PROXY_CONTEXT_EVENT_LIMIT", 5),
        getattr(settings, "AI_PROXY_CONTEXT_EVENT_LIMIT", 5),
    )
    context = build_context_snapshot(
        device_id=_openai_compatible_device_id(payload, message),
        node_id=str(payload.get("node_id") or "").strip(),
        event_type=str(payload.get("event_type") or "").strip(),
        event_limit=event_limit,
    )

    direct_reply = _openai_compatible_direct_reply(message, context)
    if direct_reply:
        direct_reply = _ai_enforce_triplet_reply(
            direct_reply,
            message=message,
            context=context,
        )
        return _openai_compatible_success(
            direct_reply,
            model=requested_model,
            usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            stream=stream,
        )

    action_result = None
    action = str(payload.get("action") or "").strip()
    if action:
        try:
            action_result = run_ai_action(action, payload)
        except ValueError:
            return _openai_compatible_error("invalid_action", 400, "invalid_action")

    try:
        reply, upstream = proxy_chat_completion(
            message=message,
            context=context,
            action_result=action_result,
        )
    except RuntimeError as exc:
        error_text = str(exc or "").strip().lower()
        if error_text == "missing_openai_api_key":
            return _openai_compatible_error("openai_not_configured", 503, "openai_not_configured")
        return _openai_compatible_error(str(exc), 502, "openai_runtime_error")
    except AIHTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8")
        except Exception:
            body = ""
        detail = {}
        if body:
            try:
                detail = json.loads(body)
            except Exception:
                detail = {"raw": body[:500]}
        if is_quota_error_detail(detail):
            reply, upstream = build_mock_reply(
                message=message,
                context=context,
                action_result=action_result,
                reason="insufficient_quota",
            )
        else:
            return _openai_compatible_error(
                json.dumps(detail, ensure_ascii=False) if detail else "openai_http_error",
                502,
                "openai_http_error",
            )
    except AIURLError as exc:
        return _openai_compatible_error(
            str(getattr(exc, "reason", exc)),
            502,
            "openai_network_error",
        )

    reply = _ai_enforce_triplet_reply(reply, message=message, context=context)
    return _openai_compatible_success(
        reply,
        model=requested_model or str(upstream.get("model") or "camera-system-ai"),
        usage=upstream.get("usage") if isinstance(upstream, dict) else {},
        stream=stream,
    )


@csrf_exempt

def _auto_level(event_type: str, confidence: float | None) -> int:

    """Auto-assign level when device does not provide one."""

    base = {
        "intrusion": 3,
        "crowd": 2,
        "plate": 1,
        "speed": 2,
        "parking": 2,
        "flow": 1,
        "fire": 3,
        "smoke": 2,
        "temperature": 2,
        "fall": 3,
        "face": 1,
        "entry": 1,
        "exit": 1,
        "other": 1,
    }.get(event_type, 1)

    if confidence is None:

        return base

    if confidence >= 0.85:

        return min(3, base + 1)

    if confidence <= 0.35:

        return max(1, base - 1)

    return base




def _normalize_event_type(event_type: str, object_label: str | None, behavior_label: str | None) -> str:

    text = " ".join([
        str(event_type or ""),
        str(object_label or ""),
        str(behavior_label or ""),
    ]).lower()

    def has_any(keys: list[str]) -> bool:
        return any(key in text for key in keys)

    if has_any(["fire", "flame", "??", "??", "??"]):
        return "fire"
    if has_any(["smoke", "??", "??", "?"]):
        return "smoke"
    if has_any(["temperature", "temp", "??", "??", "??", "?"]):
        return "temperature"
    if has_any(["fall", "??", "??", "??"]):
        return "fall"
    if has_any(["face", "??"]):
        return "face"
    if has_any(["entry", "enter", "??", "??", "??"]):
        return "entry"
    if has_any(["exit", "leave", "??", "??", "??"]):
        return "exit"
    if has_any(["plate", "license", "??"]):
        return "plate"
    if has_any(["speed", "overspeed"]):
        return "speed"
    if has_any(["parking", "park"]):
        return "parking"
    if has_any(["flow", "traffic", "count"]):
        return "flow"
    if has_any(["crowd", "??"]):
        return "crowd"
    if has_any(["intrusion", "??", "??"]):
        return "intrusion"
    return "other"


def _hhmm_to_minutes(value: str) -> int:
    if not _is_hhmm(value):
        return 0
    return int(value[:2]) * 60 + int(value[3:])


def _platform_localtime(dt, tz_name: str):
    dt = dt or timezone.now()
    tz_text = str(tz_name or "").strip()
    if tz_text:
        try:
            return timezone.localtime(dt, ZoneInfo(tz_text))
        except Exception:
            pass
    return timezone.localtime(dt)


def _is_in_arming_window(*, dt, enabled: bool, start: str, end: str, tz_name: str) -> bool:
    if not enabled:
        return True
    if not (_is_hhmm(start) and _is_hhmm(end)):
        return True
    now_local = _platform_localtime(dt, tz_name)
    now_minutes = now_local.hour * 60 + now_local.minute
    start_minutes = _hhmm_to_minutes(start)
    end_minutes = _hhmm_to_minutes(end)
    if start_minutes == end_minutes:
        return True
    if start_minutes < end_minutes:
        return start_minutes <= now_minutes < end_minutes
    return now_minutes >= start_minutes or now_minutes < end_minutes


def _post_webhook(url: str, payload: dict, timeout_seconds: float = 5.0) -> tuple[bool, int, str]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = Request(
        url=url,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=max(0.5, float(timeout_seconds or 5.0))) as resp:
            code = int(getattr(resp, "status", 0) or resp.getcode() or 0)
            return (200 <= code < 300), code, ""
    except HTTPError as exc:
        code = int(getattr(exc, "code", 0) or 0)
        return False, code, f"http_{code}" if code else "http_error"
    except URLError as exc:
        reason = str(getattr(exc, "reason", "url_error") or "url_error")
        return False, 0, reason[:200]
    except Exception as exc:
        return False, 0, exc.__class__.__name__


def _event_rule_config() -> dict:
    _, _, platform_cfg = _get_worker_resolved("platform")
    event_types = _list_from_value(platform_cfg.get("event_rule_event_types"))
    return {
        "enabled": _to_bool(platform_cfg.get("event_rule_enabled"), True),
        "suppress_enabled": _to_bool(platform_cfg.get("event_rule_suppress_enabled"), True),
        "window_seconds": _clamp_float(
            platform_cfg.get("event_rule_window_seconds"), 1.0, 3600.0, 60.0
        ),
        "escalate_enabled": _to_bool(platform_cfg.get("event_rule_escalate_enabled"), True),
        "escalate_threshold": max(
            1, min(50, _to_int(platform_cfg.get("event_rule_escalate_threshold"), 3))
        ),
        "max_level": max(1, min(3, _to_int(platform_cfg.get("event_rule_max_level"), 3))),
        "use_identity": _to_bool(platform_cfg.get("event_rule_use_identity"), True),
        "event_types": event_types,
    }


def _event_rule_match_token(event: Event, *, use_identity: bool) -> str:
    extra = event.extra if isinstance(event.extra, dict) else {}
    identity_id, track_id = _event_identity_payload(event, extra)
    if use_identity:
        token = identity_id or track_id
    else:
        token = ""
    if not token:
        token = str(event.object_label or "").strip()
    if not token:
        token = "_"
    return token[:128]


def _event_rule_cache_key(event: Event, match_token: str) -> tuple[str, str]:
    source = f"{event.device.device_id}|{event.event_type}|{match_token}"
    digest = hashlib.md5(source.encode("utf-8")).hexdigest()[:16]
    return f"event_rule:{event.device.device_id}:{event.event_type}:{digest}", digest


def _apply_event_rule_engine(event: Event) -> dict:
    cfg = _event_rule_config()
    runtime = {
        "enabled": bool(cfg["enabled"]),
        "suppressed": False,
        "suppress_enabled": bool(cfg["suppress_enabled"]),
        "window_seconds": float(cfg["window_seconds"]),
        "repeat_count": 1,
        "anchor_event_id": int(event.id),
        "escalated": False,
        "escalated_level": None,
        "reason": "",
    }
    if not cfg["enabled"]:
        runtime["reason"] = "disabled"
        return runtime

    event_types = cfg.get("event_types") or []
    if event_types and event.event_type not in event_types:
        runtime["reason"] = "event_type_filtered"
        return runtime

    token = _event_rule_match_token(event, use_identity=bool(cfg["use_identity"]))
    cache_key, token_hash = _event_rule_cache_key(event, token)
    state = cache.get(cache_key)
    if not isinstance(state, dict):
        state = {}

    now_ts = time.time()
    window_seconds = float(cfg["window_seconds"])
    within_window = False
    try:
        last_ts = float(state.get("last_ts") or 0.0)
        within_window = last_ts > 0 and (now_ts - last_ts) <= window_seconds
    except (TypeError, ValueError):
        within_window = False

    repeat_count = int(state.get("repeat_count") or 0)
    anchor_event_id = int(state.get("anchor_event_id") or 0) or int(event.id)
    base_level = int(state.get("base_level") or event.level or 1)
    escalated = False
    escalated_level = None

    if within_window:
        repeat_count += 1
        runtime["suppressed"] = bool(cfg["suppress_enabled"])
        anchor = Event.objects.filter(id=anchor_event_id).first()
        if not anchor:
            anchor = event
            anchor_event_id = int(event.id)
            base_level = int(event.level or 1)

        if bool(cfg["escalate_enabled"]) and repeat_count >= int(cfg["escalate_threshold"]):
            steps = repeat_count // max(1, int(cfg["escalate_threshold"]))
            target_level = min(int(cfg["max_level"]), max(int(anchor.level or 1), base_level + steps))
            if target_level > int(anchor.level or 1):
                anchor_extra = anchor.extra if isinstance(anchor.extra, dict) else {}
                anchor_rule = anchor_extra.get("rule_engine")
                if not isinstance(anchor_rule, dict):
                    anchor_rule = {}
                anchor_rule.update(
                    {
                        "escalated": True,
                        "escalated_level": int(target_level),
                        "repeat_count": int(repeat_count),
                        "anchor_event_id": int(anchor_event_id),
                        "token_hash": token_hash,
                        "updated_at": timezone.now().isoformat(),
                    }
                )
                anchor_extra["rule_engine"] = anchor_rule
                anchor.level = int(target_level)
                anchor.extra = anchor_extra
                anchor.save(update_fields=["level", "extra"])
                escalated = True
            escalated_level = int(anchor.level or target_level)
        runtime["reason"] = "within_window"
    else:
        repeat_count = 1
        anchor_event_id = int(event.id)
        base_level = int(event.level or 1)
        runtime["reason"] = "first_in_window"

    ttl = max(2, int(round(window_seconds)))
    cache.set(
        cache_key,
        {
            "anchor_event_id": int(anchor_event_id),
            "last_event_id": int(event.id),
            "last_ts": float(now_ts),
            "repeat_count": int(repeat_count),
            "base_level": int(base_level),
        },
        ttl,
    )

    runtime.update(
        {
            "repeat_count": int(repeat_count),
            "anchor_event_id": int(anchor_event_id),
            "escalated": bool(escalated),
            "escalated_level": int(escalated_level) if escalated_level is not None else None,
            "token_hash": token_hash,
        }
    )

    extra = event.extra if isinstance(event.extra, dict) else {}
    rule_extra = extra.get("rule_engine")
    if not isinstance(rule_extra, dict):
        rule_extra = {}
    rule_extra.update(
        {
            "enabled": True,
            "suppressed": bool(runtime["suppressed"]),
            "suppress_enabled": bool(cfg["suppress_enabled"]),
            "window_seconds": float(window_seconds),
            "repeat_count": int(repeat_count),
            "anchor_event_id": int(anchor_event_id),
            "escalated": bool(escalated),
            "escalated_level": int(escalated_level) if escalated_level is not None else None,
            "token_hash": token_hash,
            "reason": str(runtime["reason"] or ""),
            "updated_at": timezone.now().isoformat(),
        }
    )
    extra["rule_engine"] = rule_extra
    event.extra = extra
    event.save(update_fields=["extra"])
    return runtime


def _apply_platform_runtime(event: Event, device: Device) -> dict:
    _, _, platform_cfg = _get_worker_resolved("platform")
    start = str(platform_cfg.get("arming_start") or "22:00")
    end = str(platform_cfg.get("arming_end") or "06:00")
    tz_name = str(platform_cfg.get("timezone") or "Asia/Shanghai")
    arming_enabled = _to_bool(platform_cfg.get("arming_enabled"), True)
    armed_now = _is_in_arming_window(
        dt=event.occurred_at,
        enabled=arming_enabled,
        start=start,
        end=end,
        tz_name=tz_name,
    )

    channels = _list_from_value(platform_cfg.get("notify_channels"))
    events_whitelist = set(_list_from_value(platform_cfg.get("notify_events")))
    webhook_url = str(platform_cfg.get("notify_webhook_url") or "").strip()
    notify_enabled = _to_bool(platform_cfg.get("notify_enabled"), False)
    notify_min_level = max(1, min(3, _to_int(platform_cfg.get("notify_min_level"), 2)))
    cooldown_seconds = _clamp_float(platform_cfg.get("notify_cooldown_seconds"), 0.0, 3600.0, 60.0)

    runtime = {
        "arming_enabled": arming_enabled,
        "armed_now": bool(armed_now),
        "arming_start": start,
        "arming_end": end,
        "timezone": tz_name,
        "notify_enabled": notify_enabled,
        "notify_channel": "webhook",
        "notify_status": "skipped",
        "notify_reason": "",
        "notify_http_status": 0,
        "notify_cooldown_seconds": cooldown_seconds,
    }

    should_notify = True
    if not notify_enabled:
        should_notify = False
        runtime["notify_reason"] = "notify_disabled"
    elif not armed_now:
        should_notify = False
        runtime["notify_reason"] = "unarmed_window"
    elif "webhook" not in channels:
        should_notify = False
        runtime["notify_reason"] = "webhook_channel_disabled"
    elif not webhook_url:
        should_notify = False
        runtime["notify_reason"] = "webhook_url_missing"
    elif event.level < notify_min_level:
        should_notify = False
        runtime["notify_reason"] = "level_below_threshold"
    elif events_whitelist and event.event_type not in events_whitelist:
        should_notify = False
        runtime["notify_reason"] = "event_filtered"

    if should_notify and cooldown_seconds > 0:
        cooldown_key = (
            f"platform:notify:webhook:{device.device_id}:{event.event_type}:{event.level}"
        )
        if not cache.add(cooldown_key, int(time.time()), int(round(cooldown_seconds))):
            runtime["notify_status"] = "throttled"
            runtime["notify_reason"] = "cooldown"
            should_notify = False

    if should_notify:
        snapshot = event.snapshot_url
        if not snapshot and event.snapshot_file:
            try:
                snapshot = event.snapshot_file.url
            except Exception:
                snapshot = ""
        body = {
            "event_id": event.id,
            "device_id": device.device_id,
            "device_name": device.name,
            "event_type": event.event_type,
            "level": event.level,
            "occurred_at": event.occurred_at.isoformat() if event.occurred_at else "",
            "object_label": event.object_label or "",
            "behavior_label": event.behavior_label or "",
            "snapshot_url": snapshot or "",
            "extra": event.extra if isinstance(event.extra, dict) else {},
        }
        ok, code, reason = _post_webhook(webhook_url, body, timeout_seconds=5.0)
        runtime["notify_http_status"] = int(code or 0)
        if ok:
            runtime["notify_status"] = "sent"
            runtime["notify_reason"] = ""
        else:
            runtime["notify_status"] = "failed"
            runtime["notify_reason"] = reason or "unknown_error"

    merged_extra = event.extra if isinstance(event.extra, dict) else {}
    merged_extra = {**merged_extra, "platform_runtime": runtime}
    event.extra = merged_extra
    event.save(update_fields=["extra"])
    return runtime


@csrf_exempt
def event_report(request):
    if request.method != "POST":

        return JsonResponse({"error": "method_not_allowed"}, status=405)

    auth_error, auth_ctx = _resolve_ingest_auth(
        request,
        "event",
        allow_session=False,
        force_auth=True,
    )
    if auth_error:
        return auth_error
    auth_mode = str((auth_ctx or {}).get("auth_mode") or "none")



    payload = {}
    content_type = request.headers.get("Content-Type", "")
    if "application/json" in content_type:
        try:
            payload = json.loads(request.body.decode("utf-8"))
        except json.JSONDecodeError:
            return JsonResponse({"error": "invalid_json"}, status=400)
    else:
        payload = request.POST.dict()



    device_id = payload.get("device_id")

    raw_event_type = payload.get("event_type", "other")
    event_type = raw_event_type

    level_raw = payload.get("level")

    confidence_raw = payload.get("confidence")

    snapshot_url = payload.get("snapshot_url", "")

    snapshot_base64 = payload.get("snapshot_base64")

    clip_url = payload.get("clip_url")

    object_label = payload.get("object_label") or payload.get("object")

    object_confidence_raw = payload.get("object_confidence")

    extra = payload.get("extra")
    if isinstance(extra, str):
        try:
            extra = json.loads(extra)
        except Exception:
            extra = None
    if extra is not None and not isinstance(extra, dict):
        extra = None



    if not device_id:

        return JsonResponse({"error": "device_id_required"}, status=400)



    try:

        device = Device.objects.get(device_id=device_id)

    except Device.DoesNotExist:
        if os.getenv("AUTO_CREATE_DEVICE", "0") == "1":
            region, _ = Region.objects.get_or_create(
                code="DEFAULT",
                defaults={"name": "Default"},
            )
            police_type, _ = PoliceType.objects.get_or_create(
                code="DEFAULT",
                defaults={"name": "Default"},
            )
            device = Device.objects.create(
                device_id=device_id,
                name=device_id,
                region=region,
                police_type=police_type,
                status="online",
                ip_address=payload.get("ip_address") or None,
                stream_url=payload.get("stream_url", ""),
            )
        else:
            return JsonResponse({"error": "device_not_found"}, status=404)



    valid_types = {choice[0] for choice in Event.TYPE_CHOICES}

    if event_type not in valid_types:

        event_type = "other"



    confidence = None

    if confidence_raw not in (None, ""):

        try:

            confidence = float(confidence_raw)

        except (TypeError, ValueError):

            confidence = None



    level_from_payload = level_raw not in (None, "")
    if not level_from_payload:

        level = _auto_level(event_type, confidence)

    else:

        try:

            level = int(level_raw)

        except (TypeError, ValueError):

            level = _auto_level(event_type, confidence)

        if level not in {1, 2, 3}:

            level = _auto_level(event_type, confidence)



    event = Event.objects.create(

        device=device,

        event_type=event_type,

        level=level,

        confidence=confidence,

        snapshot_url=snapshot_url,

    )

    if extra:
        event.extra = extra
        event.save(update_fields=["extra"])



    image_data = None

    if snapshot_base64:

        try:

            raw = snapshot_base64

            if "," in raw:

                raw = raw.split(",", 1)[1]

            image_data = base64.b64decode(raw)

            filename = f"{device.device_id}_{int(timezone.now().timestamp())}.jpg"

            event.snapshot_file.save(filename, ContentFile(image_data), save=True)

            if not event.snapshot_url:

                try:

                    event.snapshot_url = event.snapshot_file.url

                    event.save(update_fields=["snapshot_url"])

                except Exception:

                    pass

        except Exception:

            image_data = None



    object_confidence = None

    if object_confidence_raw not in (None, ""):

        try:

            object_confidence = float(object_confidence_raw)

        except (TypeError, ValueError):

            object_confidence = None



    detected_summary = None

    if image_data:

        try:

            from core.detector import detect_objects_summary



            detected_summary = detect_objects_summary(image_data)

            if detected_summary:

                if not object_label:

                    object_label = detected_summary.get("label") or object_label

                if object_confidence is None:

                    object_confidence = detected_summary.get("confidence")

        except Exception:

            detected_summary = None



    if object_label:

        object_label_text = str(object_label)
        if event.event_type == "plate":
            plate_text = object_label_text.strip().upper()
            plate_text = re.sub(r"[^0-9A-Z\u4e00-\u9fff]", "", plate_text)
            # Keep plate text from worker to avoid ingest-time mutation causing
            # mismatch between list text and snapshot annotation.
            object_label_text = plate_text or object_label_text

        event.object_label = object_label_text

        event.object_confidence = object_confidence

        event.save(update_fields=["object_label", "object_confidence"])

    if image_data:

        try:

            from core.behavior import infer_behavior



            behavior = infer_behavior(

                image_data,

                event.object_label,

                detected_summary,

                device.device_id,

                event.event_type,

            )

            if behavior:

                event.behavior_label = behavior.get("behavior_label") or ""

                event.behavior_confidence = behavior.get("behavior_confidence")

                event.save(update_fields=["behavior_label", "behavior_confidence"])

        except Exception:

            pass

    if image_data:
        merged_extra = event.extra if isinstance(event.extra, dict) else {}
        extra_changed = False
        quality_info = None

        try:
            from core.video_quality import assess_frame_quality

            quality_info = assess_frame_quality(device.device_id, image_data)
            if isinstance(quality_info, dict):
                if merged_extra.get("vision_quality") is None and quality_info.get("quality") is not None:
                    merged_extra["vision_quality"] = quality_info.get("quality")
                    extra_changed = True
                if (
                    merged_extra.get("vision_brightness") is None
                    and quality_info.get("brightness") is not None
                ):
                    merged_extra["vision_brightness"] = quality_info.get("brightness")
                    extra_changed = True
                if (
                    merged_extra.get("vision_sharpness") is None
                    and quality_info.get("sharpness") is not None
                ):
                    merged_extra["vision_sharpness"] = quality_info.get("sharpness")
                    extra_changed = True
                if (
                    merged_extra.get("vision_contrast") is None
                    and quality_info.get("contrast") is not None
                ):
                    merged_extra["vision_contrast"] = quality_info.get("contrast")
                    extra_changed = True
                if merged_extra.get("vision_noise") is None and quality_info.get("noise") is not None:
                    merged_extra["vision_noise"] = quality_info.get("noise")
                    extra_changed = True
                if (
                    merged_extra.get("vision_color_cast") is None
                    and quality_info.get("color_cast") is not None
                ):
                    merged_extra["vision_color_cast"] = quality_info.get("color_cast")
                    extra_changed = True
                if (
                    merged_extra.get("vision_freeze_streak") is None
                    and quality_info.get("freeze_streak") is not None
                ):
                    merged_extra["vision_freeze_streak"] = quality_info.get("freeze_streak")
                    extra_changed = True
                merged_extra["quality_issues"] = quality_info.get("issues") or []
                merged_extra["quality_issue_count"] = len(merged_extra.get("quality_issues") or [])
                merged_extra["quality_metrics"] = {
                    "model": quality_info.get("model"),
                    "freeze_similarity": quality_info.get("freeze_similarity"),
                }
                extra_changed = True
        except Exception:
            pass

        emitted_quality_alerts = []
        if isinstance(quality_info, dict):
            try:
                emitted_quality_alerts = _emit_quality_issue_alerts(
                    source_event=event,
                    device=device,
                    quality_info=quality_info,
                    source="event_report",
                )
            except Exception:
                emitted_quality_alerts = []
            if emitted_quality_alerts:
                merged_extra["quality_alert_emitted_count"] = int(len(emitted_quality_alerts))
                merged_extra["quality_alert_event_ids"] = [item.id for item in emitted_quality_alerts]
                extra_changed = True

        try:
            from core.video_anomaly import infer_temporal_anomaly

            temporal_info = infer_temporal_anomaly(device.device_id, image_data)
            if isinstance(temporal_info, dict):
                merged_extra["temporal_anomaly"] = temporal_info
                if merged_extra.get("temporal_anomaly_score") is None:
                    merged_extra["temporal_anomaly_score"] = temporal_info.get("anomaly_score")
                if merged_extra.get("fused_score") is None and temporal_info.get("anomaly_score") is not None:
                    merged_extra["fused_score"] = temporal_info.get("anomaly_score")
                extra_changed = True
        except Exception:
            pass

        if extra_changed:
            event.extra = merged_extra
            event.save(update_fields=["extra"])

    normalized_type = _normalize_event_type(
        raw_event_type, event.object_label, event.behavior_label
    )
    if normalized_type in valid_types and normalized_type != event.event_type:
        event.event_type = normalized_type
        if not level_from_payload:
            event.level = _auto_level(normalized_type, confidence)
        event.save(update_fields=["event_type", "level"])

    rule_runtime = {}
    try:
        rule_runtime = _apply_event_rule_engine(event)
    except Exception:
        rule_runtime = {}

    if (
        isinstance(rule_runtime, dict)
        and bool(rule_runtime.get("suppressed"))
        and int(rule_runtime.get("anchor_event_id") or 0) != int(event.id)
    ):
        anchor_event_id = int(rule_runtime.get("anchor_event_id") or 0)
        suppressed_event_id = int(event.id)
        if event.snapshot_file:
            try:
                event.snapshot_file.delete(save=False)
            except Exception:
                pass
        try:
            event.delete()
        except Exception:
            pass
        return JsonResponse(
            {
                "ok": True,
                "event_id": anchor_event_id,
                "suppressed": True,
                "suppressed_event_id": suppressed_event_id,
                "device_id": device.device_id,
                "event_type": normalized_type if normalized_type in valid_types else event.event_type,
                "rule_engine": rule_runtime,
                "auth_mode": auth_mode,
            }
        )

    try:
        _upsert_person_track_feature(event, source="event_report")
    except Exception:
        pass

    retention_map = {3: 180, 2: 90, 1: 30}

    retention_days = retention_map.get(level, 30)

    now_time = timezone.now()
    evidence_recording_paths: list[str] = []



    clip_enabled = getattr(settings, "CLIP_ENABLED", False)

    if clip_enabled and device.stream_url:

        try:
            from core.clipper import capture_clip_for_event

            if getattr(settings, "TESTING", False):
                capture_clip_for_event(event.id, device.stream_url, level)
            else:
                from threading import Thread

                Thread(

                    target=capture_clip_for_event,

                    args=(event.id, device.stream_url, level),

                    daemon=True,

                ).start()

        except Exception:

            pass

    else:

        clip_start = payload.get("clip_start") or payload.get("start_time")

        clip_end = payload.get("clip_end") or payload.get("end_time")

        start_time = parse_datetime(clip_start) if clip_start else None

        end_time = parse_datetime(clip_end) if clip_end else None

        if start_time is None:

            start_time = now_time - timezone.timedelta(seconds=5)

        if end_time is None:

            end_time = now_time + timezone.timedelta(seconds=10)



        file_path = ""

        if clip_url:

            file_path = clip_url

        elif event.snapshot_url:

            file_path = event.snapshot_url

        elif event.snapshot_file:

            try:

                file_path = event.snapshot_file.url

            except Exception:

                file_path = ""



        if file_path:

            Recording.objects.create(

                device=device,

                source_event=event,

                level=level,

                start_time=start_time,

                end_time=end_time,

                file_path=file_path,

                is_key=level >= 2,

                retention_days=retention_days,

                expire_at=now_time + timezone.timedelta(days=retention_days),

            )
            evidence_recording_paths.append(str(file_path))


    try:
        _apply_platform_runtime(event, device)
    except Exception:
        pass

    try:
        _upsert_event_evidence_chain(
            event,
            include_recordings=False,
            recording_paths=evidence_recording_paths,
        )
    except Exception:
        pass



    return JsonResponse(

        {

            "ok": True,

            "event_id": event.id,

            "device_id": device.device_id,

            "event_type": event.event_type,

            "level": event.level,

            "occurred_at": event.occurred_at,

            "object_label": event.object_label,

            "object_confidence": event.object_confidence,

            "behavior_label": event.behavior_label,

            "behavior_confidence": event.behavior_confidence,
            "extra": event.extra,
            "suppressed": False,
            "rule_engine": rule_runtime,
            "auth_mode": auth_mode,

        }

    )





def event_snapshot_annotated(request, event_id):
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed"}, status=405)
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error

    try:
        event = Event.objects.select_related("device").get(id=event_id)
    except Event.DoesNotExist:
        return JsonResponse({"error": "event_not_found"}, status=404)

    if not _user_can_manage_event(request.user, event):
        return JsonResponse({"error": "forbidden"}, status=403)

    snapshot_path = _event_snapshot_abs_path(event)
    if not snapshot_path or not os.path.exists(snapshot_path):
        return JsonResponse({"error": "snapshot_not_found"}, status=404)

    try:
        mtime = int(os.path.getmtime(snapshot_path))
        fsize = int(os.path.getsize(snapshot_path))
    except OSError:
        mtime = 0
        fsize = 0

    cache_key = f"event_snapshot_annotated:v1:{int(event.id)}:{mtime}:{fsize}"
    cached = cache.get(cache_key)
    if isinstance(cached, bytes) and _looks_like_jpeg(cached):
        return _personnel_image_response(cached, "image/jpeg")

    if cv2 is None or np is None:
        try:
            with open(snapshot_path, "rb") as handle:
                raw_content = handle.read()
            return _personnel_image_response(raw_content, "image/jpeg")
        except OSError:
            return JsonResponse({"error": "snapshot_read_failed"}, status=500)

    frame = _event_snapshot_read_frame(snapshot_path)
    if frame is None:
        try:
            with open(snapshot_path, "rb") as handle:
                raw_content = handle.read()
            return _personnel_image_response(raw_content, "image/jpeg")
        except OSError:
            return JsonResponse({"error": "snapshot_decode_failed"}, status=500)

    boxes = _event_snapshot_extract_boxes_from_extra(event, frame.shape)
    if not boxes:
        boxes = _event_snapshot_detect_boxes(event, frame)

    annotated = _event_snapshot_draw_boxes(frame, boxes) if boxes else frame
    jpeg_quality = max(
        45,
        min(95, _to_int(os.getenv("EVENT_SNAPSHOT_ANNOTATED_JPEG_QUALITY"), 85)),
    )
    try:
        ok, encoded = cv2.imencode(
            ".jpg",
            annotated,
            [int(cv2.IMWRITE_JPEG_QUALITY), int(jpeg_quality)],
        )
    except Exception:
        ok = False
        encoded = None

    if not ok or encoded is None:
        try:
            with open(snapshot_path, "rb") as handle:
                raw_content = handle.read()
            return _personnel_image_response(raw_content, "image/jpeg")
        except OSError:
            return JsonResponse({"error": "snapshot_encode_failed"}, status=500)

    content = encoded.tobytes()
    cache.set(cache_key, content, timeout=600)
    response = _personnel_image_response(content, "image/jpeg")
    response["X-Event-Id"] = str(event.id)
    response["X-Event-Type"] = str(event.event_type or "")
    response["X-Event-Boxes"] = str(len(boxes))
    return response


def event_resolve(request, event_id):

    if request.method != "POST":

        return JsonResponse({"error": "method_not_allowed"}, status=405)
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error



    payload = {}
    content_type = request.headers.get("Content-Type", "")
    if "application/json" in content_type:
        try:
            payload = json.loads(request.body.decode("utf-8"))
        except json.JSONDecodeError:
            return JsonResponse({"error": "invalid_json"}, status=400)
    else:
        payload = request.POST.dict()



    action = (payload.get("action") or "confirm").lower()

    try:

        event = Event.objects.select_related("device").get(id=event_id)

    except Event.DoesNotExist:

        return JsonResponse({"error": "event_not_found"}, status=404)
    if not _user_can_manage_event(request.user, event):
        return JsonResponse({"error": "forbidden"}, status=403)



    if action in {"false", "false_alarm", "misreport"}:

        event.is_false_alarm = True

        event.acknowledged = True

    elif action in {"confirm", "ack", "confirmed"}:

        event.is_false_alarm = False

        event.acknowledged = True

    else:

        return JsonResponse({"error": "invalid_action"}, status=400)



    event.handled_at = timezone.now()

    event.save(update_fields=["acknowledged", "is_false_alarm", "handled_at"])



    return JsonResponse(

        {

            "ok": True,

            "event_id": event.id,

            "acknowledged": event.acknowledged,

            "is_false_alarm": event.is_false_alarm,

            "handled_at": event.handled_at,

        }

    )





def event_batch(request):

    if request.method not in ("POST", "DELETE"):

        return JsonResponse({"error": "method_not_allowed"}, status=405)
    auth_error = _require_authenticated(request)
    if auth_error:
        return auth_error



    payload = {}

    content_type = request.headers.get("Content-Type", "")

    if "application/json" in content_type and request.body:

        try:

            payload = json.loads(request.body.decode("utf-8"))

        except json.JSONDecodeError:

            return JsonResponse({"error": "invalid_json"}, status=400)

    else:

        payload = request.POST.dict()



    action = str(payload.get("action") or "delete").strip().lower()

    raw_ids = payload.get("ids") or payload.get("id") or payload.get("event_id")

    if isinstance(raw_ids, list):

        ids = raw_ids

    elif isinstance(raw_ids, str):

        ids = [item for item in raw_ids.split(",") if item.strip()]

    else:

        ids = []



    try:

        ids = [int(value) for value in ids]

    except (TypeError, ValueError):

        ids = []



    if not ids:

        return JsonResponse({"error": "ids_required"}, status=400)

    action_map = {
        "delete": "delete",
        "confirm": "confirm",
        "ack": "confirm",
        "confirmed": "confirm",
        "false": "false_alarm",
        "false_alarm": "false_alarm",
        "misreport": "false_alarm",
    }
    normalized_action = action_map.get(action)
    if not normalized_action:
        return JsonResponse({"error": "invalid_action"}, status=400)



    events = list(Event.objects.select_related("device").filter(id__in=ids))
    if not _is_admin(request.user):
        for event in events:
            if not _user_can_manage_event(request.user, event):
                return JsonResponse({"error": "forbidden"}, status=403)

    if normalized_action == "delete":
        deleted = 0
        for event in events:
            if event.snapshot_file:
                try:
                    event.snapshot_file.delete(save=False)
                except Exception:
                    pass
            event.delete()
            deleted += 1
        return JsonResponse({"ok": True, "action": "delete", "deleted": deleted})

    now_dt = timezone.now()
    mark_false = normalized_action == "false_alarm"
    for event in events:
        event.acknowledged = True
        event.is_false_alarm = mark_false
        event.handled_at = now_dt
    if events:
        Event.objects.bulk_update(events, ["acknowledged", "is_false_alarm", "handled_at"])
    return JsonResponse(
        {
            "ok": True,
            "action": normalized_action,
            "updated": len(events),
            "ids": [event.id for event in events],
        }
    )



