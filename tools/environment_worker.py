"""
Environment worker - fire/smoke detection (CPU-friendly).

Requirements (install on your PC):
  pip install ultralytics opencv-python requests numpy

Notes:
  - You need a fire/smoke detection model (YOLO) weight file.
    Set FIRE_SMOKE_MODEL_PATH to your .pt path (e.g. models/fire_smoke.pt).
  - This worker pulls snapshots from ESP32-CAM and reports to Django /api/event/.
"""
from __future__ import annotations

import base64
import json
import os
import time
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse

try:
    import env_loader

    env_loader.load_env()
except Exception:
    pass

import requests

try:
    import cv2
    import numpy as np
except Exception as exc:  # pragma: no cover
    print("Missing OpenCV/numpy. Install: pip install opencv-python numpy")
    raise

try:
    from ultralytics import YOLO
except Exception:  # pragma: no cover
    YOLO = None

try:
    from sahi import AutoDetectionModel
    from sahi.predict import get_sliced_prediction
except Exception:  # pragma: no cover
    AutoDetectionModel = None
    get_sliced_prediction = None

try:
    import torch
except Exception:  # pragma: no cover
    torch = None

from image_pipeline import enhance_for_cnn
from model_utils import get_profile_value, resolve_model_path


def _as_float(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _as_int(value, default: int) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return int(default)


def _as_bool(value, default: bool) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _normalize_capture_url(value: str, fallback: str = "") -> str:
    url = str(value or "").strip()
    if not url:
        return str(fallback or "").strip()
    # Recover malformed values like "http://:9103/capture".
    if "://:" in url:
        url = url.replace("://:", "://127.0.0.1:", 1)
    return url


def _normalize_stream_url(value: str, fallback: str = "") -> str:
    url = str(value or "").strip()
    if not url:
        return str(fallback or "").strip()
    if "://:" in url:
        url = url.replace("://:", "://127.0.0.1:", 1)
    return url


def _capture_to_stream_url(value: str) -> str:
    raw = _normalize_stream_url(value)
    if not raw:
        return ""
    lowered = raw.lower()
    if "/stream" in lowered:
        return raw
    marker = "/capture"
    idx = lowered.find(marker)
    if idx >= 0:
        return f"{raw[:idx]}/stream{raw[idx + len(marker):]}"
    return raw


_LOCAL_VIDEO_EXTENSIONS = {".mp4", ".webm", ".ogv", ".mov", ".m4v", ".avi", ".mkv"}
_PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _local_video_path(value: str, fallback: str = "") -> str:
    raw = str(value or "").strip().strip('"').strip("'")
    if not raw:
        raw = str(fallback or "").strip().strip('"').strip("'")
    if not raw:
        return ""

    if raw.lower().startswith("file://"):
        try:
            parsed = urlparse(raw)
            raw = unquote(parsed.path or "")
        except Exception:
            raw = raw[7:]
        if raw.startswith("/") and len(raw) >= 3 and raw[2] == ":":
            raw = raw[1:]

    candidates: List[Path] = []
    maybe_path = Path(raw)
    if maybe_path.is_absolute():
        candidates.append(maybe_path)
    else:
        candidates.append((_PROJECT_ROOT / raw).resolve())
        media_rel = raw.lstrip("/\\")
        if media_rel.lower().startswith("media/"):
            candidates.append((_PROJECT_ROOT / media_rel).resolve())
        elif media_rel.lower().startswith("test_videos/"):
            candidates.append((_PROJECT_ROOT / "media" / media_rel).resolve())

    for path in candidates:
        try:
            if path.exists() and path.is_file() and path.suffix.lower() in _LOCAL_VIDEO_EXTENSIONS:
                return str(path)
        except Exception:
            continue
    return ""


# ======================
# Config (edit here)
# ======================
API_URL = os.getenv("ENV_API_URL", "http://127.0.0.1:8000/api/event/")
INGEST_TOKEN = (
    os.getenv("EVENT_INGEST_TOKEN")
    or os.getenv("INGEST_API_TOKEN")
    or os.getenv("INGEST_TOKEN")
    or ""
).strip()
PROFILE_TASK = "environment"
PROFILE_MODEL_PATH = get_profile_value(PROFILE_TASK, "model_path", "models/fire_smoke.pt")
FIRE_SMOKE_MODEL_PATH = os.getenv("FIRE_SMOKE_MODEL_PATH", PROFILE_MODEL_PATH)
PROFILE_FALLBACK = get_profile_value(PROFILE_TASK, "model_fallback", "models/fire_smoke.pt")
MODEL_FALLBACKS = [
    os.getenv("FIRE_SMOKE_MODEL_FALLBACK", "").strip() or PROFILE_FALLBACK,
]

# Input mode:
# - capture: poll /capture snapshots
# - stream: read continuous MJPEG /stream frames
_ENV_INPUT_MODE_RAW = (os.getenv("ENV_INPUT_MODE") or "").strip().lower()
if _ENV_INPUT_MODE_RAW in {"capture", "snapshot"}:
    USE_CAPTURE_INPUT = True
elif _ENV_INPUT_MODE_RAW in {"stream", "mjpeg"}:
    USE_CAPTURE_INPUT = False
else:
    USE_CAPTURE_INPUT = _as_bool(os.getenv("ENV_USE_CAPTURE"), False)
ENV_INPUT_MODE = "capture" if USE_CAPTURE_INPUT else "stream"

_DEFAULT_PROCESS_EVERY = "0.12" if not USE_CAPTURE_INPUT else "0.80"
PROCESS_EVERY_SECONDS = max(0.03, min(30.0, float(os.getenv("ENV_PROCESS_EVERY", _DEFAULT_PROCESS_EVERY))))
ENV_STREAM_RECONNECT_SECONDS = max(
    0.2,
    min(30.0, _as_float(os.getenv("ENV_STREAM_RECONNECT_SECONDS"), 2.0)),
)
PROFILE_FIRE_CONF = get_profile_value(PROFILE_TASK, "fire_conf", 0.6)
PROFILE_SMOKE_CONF = get_profile_value(PROFILE_TASK, "smoke_conf", 0.6)
FIRE_CONF = _as_float(os.getenv("FIRE_CONF"), PROFILE_FIRE_CONF)
SMOKE_CONF = _as_float(os.getenv("SMOKE_CONF"), PROFILE_SMOKE_CONF)
OVERLAY_FIRE_CONF = max(
    0.05,
    min(0.99, _as_float(os.getenv("ENV_OVERLAY_FIRE_CONF"), min(float(FIRE_CONF), 0.20))),
)
OVERLAY_SMOKE_CONF = max(
    0.05,
    min(0.99, _as_float(os.getenv("ENV_OVERLAY_SMOKE_CONF"), min(float(SMOKE_CONF), 0.20))),
)
PROFILE_IMGSZ = get_profile_value(PROFILE_TASK, "imgsz", 640)
ENV_IMGSZ = _as_int(os.getenv("ENV_IMGSZ"), PROFILE_IMGSZ)
OVERLAY_MIN_CONF = max(
    0.01,
    min(0.99, _as_float(os.getenv("ENV_OVERLAY_MIN_CONF"), 0.15)),
)
OVERLAY_FALLBACK_IMGSZ = max(
    int(ENV_IMGSZ),
    min(1600, _as_int(os.getenv("ENV_OVERLAY_FALLBACK_IMGSZ"), max(int(ENV_IMGSZ), 960))),
)
OVERLAY_RAW_FALLBACK = _as_bool(os.getenv("ENV_OVERLAY_RAW_FALLBACK"), True)
PROFILE_ENHANCE = bool(get_profile_value(PROFILE_TASK, "enhance", True))
IMAGE_ENHANCE = _as_bool(os.getenv("ENV_IMAGE_ENHANCE"), PROFILE_ENHANCE)
IMAGE_PIPELINE = os.getenv("ENV_IMAGE_PIPELINE", "gamma,clahe,denoise,sharpen")
_PIPELINE_STEPS = {s.strip().lower() for s in IMAGE_PIPELINE.split(",") if s.strip()}
ENHANCE_AUTO_GAMMA = "gamma" in _PIPELINE_STEPS
ENHANCE_CLAHE = "clahe" in _PIPELINE_STEPS
ENHANCE_DENOISE = "denoise" in _PIPELINE_STEPS
ENHANCE_SHARPEN = "sharpen" in _PIPELINE_STEPS
MODEL_PROFILE_NAME = (os.getenv("MODEL_PROFILE", "") or "").strip() or "default"
COOLDOWN_SECONDS = float(os.getenv("ENV_COOLDOWN", "30"))
DEBUG_EVERY_FRAMES = int(os.getenv("ENV_DEBUG_EVERY", "10"))
SAHI_ENABLED = _as_bool(os.getenv("ENV_SAHI_ENABLED"), True)
SAHI_SLICE_HEIGHT = max(160, min(1600, _as_int(os.getenv("ENV_SAHI_SLICE_HEIGHT"), 640)))
SAHI_SLICE_WIDTH = max(160, min(1600, _as_int(os.getenv("ENV_SAHI_SLICE_WIDTH"), 640)))
SAHI_OVERLAP_HEIGHT_RATIO = max(
    0.05,
    min(0.6, _as_float(os.getenv("ENV_SAHI_OVERLAP_HEIGHT_RATIO"), 0.25)),
)
SAHI_OVERLAP_WIDTH_RATIO = max(
    0.05,
    min(0.6, _as_float(os.getenv("ENV_SAHI_OVERLAP_WIDTH_RATIO"), 0.25)),
)

# Temperature placeholder (sensor will be connected later)
TEMP_THRESHOLD_C = float(os.getenv("TEMP_THRESHOLD_C", "55"))
TEMP_ENABLED = os.getenv("TEMP_ENABLED", "0") == "1"
TEMP_URL = os.getenv("TEMP_URL", "")
TEMP_COOLDOWN_SECONDS = float(os.getenv("TEMP_COOLDOWN", "60"))

# Dynamic config from backend (optional)
ENV_CONFIG_URL = os.getenv("ENV_CONFIG_URL", "http://127.0.0.1:8000/api/env-config/")
ENV_CONFIG_EVERY = float(os.getenv("ENV_CONFIG_EVERY", "10"))
ENV_CONFIG_TIMEOUT = float(os.getenv("ENV_CONFIG_TIMEOUT", "5"))
ENV_CONFIG_ENABLED = os.getenv("ENV_CONFIG_ENABLED", "1") == "1"

WORKER_CONFIG_URL = os.getenv(
    "ENV_WORKER_CONFIG_URL",
    "http://127.0.0.1:8000/api/worker-config/?scope=environment",
)
WORKER_CONFIG_EVERY = float(os.getenv("ENV_WORKER_CONFIG_EVERY", "10"))
WORKER_CONFIG_TIMEOUT = float(os.getenv("ENV_WORKER_CONFIG_TIMEOUT", "5"))
WORKER_CONFIG_ENABLED = os.getenv("ENV_WORKER_CONFIG_ENABLED", "1") == "1"

# Optional class label overrides (comma-separated)
FIRE_LABELS = [
    s.strip().lower()
    for s in os.getenv("FIRE_LABELS", "fire,flame,fireball,fire_smoke,火,火焰").split(",")
    if s.strip()
]
SMOKE_LABELS = [
    s.strip().lower()
    for s in os.getenv("SMOKE_LABELS", "smoke,fume,smog,烟,烟雾").split(",")
    if s.strip()
]
if "FIRE_LABELS" not in os.environ:
    FIRE_LABELS = [
        "fire",
        "flame",
        "fireball",
        "fire_smoke",
        "fire-smoke",
        "fire smoke",
        "fire&smoke",
        "fire0",
        "\u706b",
        "\u706b\u7130",
    ]
if "SMOKE_LABELS" not in os.environ:
    SMOKE_LABELS = [
        "smoke",
        "fume",
        "smog",
        "smoke_fire",
        "fire_smoke",
        "fire smoke",
        "smoke0",
        "\u70df",
        "\u70df\u96fe",
    ]
# Optional class id overrides (comma-separated, e.g. "0" or "0,1")
FIRE_CLASS_IDS = {
    int(x) for x in os.getenv("FIRE_CLASS_IDS", "").split(",") if x.strip().isdigit()
}
SMOKE_CLASS_IDS = {
    int(x) for x in os.getenv("SMOKE_CLASS_IDS", "").split(",") if x.strip().isdigit()
}

# Optional devices config file (JSON)
# Example content: [{"device_id":"CAM-001","capture_url":"http://172.22.14.90:81/capture"}]
DEVICES_FILE = os.getenv("ENV_DEVICES_FILE", "")

# Default single device (override by DEVICES_FILE or env vars)
DEFAULT_DEVICE_ID = os.getenv("ENV_DEVICE_ID", os.getenv("DEVICE_ID", "CAM-003"))
ESP32_CAM_IP = os.getenv("ESP32_CAM_IP", "172.22.14.90")
DEFAULT_CAPTURE_URL = os.getenv(
    "ENV_CAPTURE_URL", os.getenv("CAPTURE_URL", f"http://{ESP32_CAM_IP}:81/capture")
)
DEFAULT_CAPTURE_URL = _normalize_capture_url(
    DEFAULT_CAPTURE_URL, f"http://{ESP32_CAM_IP}:81/capture"
)
DEFAULT_STREAM_URL = _normalize_stream_url(
    os.getenv("ENV_STREAM_URL", os.getenv("STREAM_URL", _capture_to_stream_url(DEFAULT_CAPTURE_URL))),
    _capture_to_stream_url(DEFAULT_CAPTURE_URL),
)
ENV_DEVICE_SYNC_URL = os.getenv("ENV_DEVICE_SYNC_URL", "http://127.0.0.1:8000/api/devices/")
ENV_DEVICE_SYNC_EVERY = max(2.0, min(120.0, _as_float(os.getenv("ENV_DEVICE_SYNC_EVERY"), 5.0)))
ENV_DEVICE_SYNC_TIMEOUT = max(0.5, min(12.0, _as_float(os.getenv("ENV_DEVICE_SYNC_TIMEOUT"), 2.5)))
ENV_DEVICE_SYNC_ENABLED = _as_bool(os.getenv("ENV_DEVICE_SYNC_ENABLED"), True)
ENV_OVERLAY_ENABLED = _as_bool(os.getenv("ENV_OVERLAY_ENABLED"), True)
ENV_OVERLAY_HOST = str(os.getenv("ENV_OVERLAY_HOST", "127.0.0.1") or "127.0.0.1").strip() or "127.0.0.1"
ENV_OVERLAY_PORT = max(1, min(65535, _as_int(os.getenv("ENV_OVERLAY_PORT"), 9303)))
ENV_OVERLAY_JPEG_QUALITY = max(40, min(95, _as_int(os.getenv("ENV_OVERLAY_JPEG_QUALITY"), 82)))
ENV_OVERLAY_FPS = max(1.0, min(30.0, _as_float(os.getenv("ENV_OVERLAY_FPS"), 18.0)))

# ======================


@dataclass
class DeviceConfig:
    device_id: str
    capture_url: str
    stream_url: str = ""
    temp_url: str | None = None


@dataclass
class Detection:
    event_type: str
    label: str
    confidence: float
    class_id: int
    bbox: Tuple[int, int, int, int] | None = None


ACTIVE_MODEL_SOURCE = ""
_SAHI_MODEL = None
_SAHI_RUNTIME_WARNED = False
_SAHI_DISABLED_REASON = ""
_OVERLAY_LOCK = threading.Lock()
_LATEST_OVERLAY_JPG: Optional[bytes] = None
_LIVE_STATE: Dict[str, object] = {
    "updated_at": "",
    "fire_count": 0,
    "smoke_count": 0,
    "total_count": 0,
    "devices": {},
}
_LOCAL_VIDEO_LOCK = threading.Lock()
_LOCAL_VIDEO_CAPTURES: Dict[str, Dict[str, object]] = {}


def _log(msg: str) -> None:
    print(time.strftime("[%H:%M:%S] "), msg)


def _build_live_state_payload(selected_device: str = "") -> Dict[str, object]:
    with _OVERLAY_LOCK:
        data = {
            "updated_at": str(_LIVE_STATE.get("updated_at") or ""),
            "fire_count": int(_LIVE_STATE.get("fire_count") or 0),
            "smoke_count": int(_LIVE_STATE.get("smoke_count") or 0),
            "total_count": int(_LIVE_STATE.get("total_count") or 0),
            "devices": dict(_LIVE_STATE.get("devices") or {}),
        }

    device_id = str(selected_device or "").strip()
    if not device_id:
        return data

    devices = data.get("devices") or {}
    item = devices.get(device_id) if isinstance(devices, dict) else None
    if not isinstance(item, dict):
        return {
            "updated_at": data.get("updated_at") or "",
            "device_id": device_id,
            "fire_count": 0,
            "smoke_count": 0,
            "total_count": 0,
            "devices": devices,
        }
    return {
        "updated_at": data.get("updated_at") or "",
        "device_id": device_id,
        "fire_count": int(item.get("fire_count") or 0),
        "smoke_count": int(item.get("smoke_count") or 0),
        "total_count": int(item.get("total_count") or 0),
        "devices": devices,
    }


def _draw_env_overlay(
    image: "np.ndarray",
    detections: List["Detection"],
    device_id: str,
) -> Tuple["np.ndarray", int, int]:
    view = image.copy()
    fire_count = 0
    smoke_count = 0

    for det in detections:
        if not det.bbox:
            continue
        x1, y1, x2, y2 = det.bbox
        if det.event_type == "fire":
            color = (0, 0, 255)
            fire_count += 1
        elif det.event_type == "smoke":
            color = (0, 165, 255)
            smoke_count += 1
        else:
            color = (72, 220, 72)
        cv2.rectangle(view, (x1, y1), (x2, y2), color, 2, cv2.LINE_AA)
        label = f"{det.event_type} {det.confidence:.2f}"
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

    total_count = fire_count + smoke_count
    cv2.putText(
        view,
        f"{device_id} Fire:{fire_count} Smoke:{smoke_count} Total:{total_count}",
        (12, 24),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.65,
        (255, 255, 255),
        2,
        cv2.LINE_AA,
    )
    return view, fire_count, smoke_count


def _publish_env_overlay_state(
    device_id: str,
    encoded_jpg: Optional[bytes],
    *,
    fire_count: int,
    smoke_count: int,
    frame_size: Tuple[int, int],
) -> None:
    global _LATEST_OVERLAY_JPG
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())
    device_payload = {
        "device_id": device_id,
        "fire_count": int(max(0, fire_count)),
        "smoke_count": int(max(0, smoke_count)),
        "total_count": int(max(0, fire_count + smoke_count)),
        "frame_size": [int(frame_size[0]), int(frame_size[1])],
        "updated_at": now_iso,
    }
    with _OVERLAY_LOCK:
        if encoded_jpg:
            _LATEST_OVERLAY_JPG = encoded_jpg
        devices_payload = (
            dict(_LIVE_STATE.get("devices") or {})
            if isinstance(_LIVE_STATE.get("devices"), dict)
            else {}
        )
        devices_payload[device_id] = device_payload

        total_fire = 0
        total_smoke = 0
        for item in devices_payload.values():
            if not isinstance(item, dict):
                continue
            try:
                total_fire += max(0, int(item.get("fire_count") or 0))
                total_smoke += max(0, int(item.get("smoke_count") or 0))
            except (TypeError, ValueError):
                continue
        _LIVE_STATE.update(
            {
                "updated_at": now_iso,
                "fire_count": int(total_fire),
                "smoke_count": int(total_smoke),
                "total_count": int(total_fire + total_smoke),
                "devices": devices_payload,
            }
        )


class _OverlayHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        parsed = urlparse(self.path or "/")
        path = parsed.path or "/"
        query = parse_qs(parsed.query or "")
        selected_device = str((query.get("device_id") or [""])[0] or "").strip()

        if path.startswith("/capture"):
            with _OVERLAY_LOCK:
                jpg = _LATEST_OVERLAY_JPG
            if not jpg:
                self.send_response(503)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"overlay_not_ready")
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("Content-Length", str(len(jpg)))
            self.end_headers()
            self.wfile.write(jpg)
            return

        if path.startswith("/stream"):
            self.send_response(200)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Pragma", "no-cache")
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            try:
                while True:
                    with _OVERLAY_LOCK:
                        jpg = _LATEST_OVERLAY_JPG
                    if not jpg:
                        time.sleep(0.05)
                        continue
                    self.wfile.write(b"--frame\r\n")
                    self.wfile.write(b"Content-Type: image/jpeg\r\n")
                    self.wfile.write(f"Content-Length: {len(jpg)}\r\n\r\n".encode("utf-8"))
                    self.wfile.write(jpg)
                    self.wfile.write(b"\r\n")
                    time.sleep(1.0 / max(1.0, ENV_OVERLAY_FPS))
            except Exception:
                return

        if path.startswith("/state"):
            payload = _build_live_state_payload(selected_device)
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        if path.startswith("/health"):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
            return

        self.send_response(404)
        self.end_headers()

    def log_message(self, format, *args):  # noqa: A003
        return


def _start_overlay_server() -> None:
    if not ENV_OVERLAY_ENABLED:
        _log("Environment overlay disabled via ENV_OVERLAY_ENABLED=0")
        return

    def _serve() -> None:
        try:
            # Threaded server keeps /state responsive while one or more clients consume /stream.
            server = ThreadingHTTPServer((ENV_OVERLAY_HOST, ENV_OVERLAY_PORT), _OverlayHandler)
        except OSError as exc:
            _log(f"Environment overlay start failed: {exc}")
            return
        _log(f"Environment overlay capture: http://{ENV_OVERLAY_HOST}:{ENV_OVERLAY_PORT}/capture")
        _log(f"Environment overlay stream:  http://{ENV_OVERLAY_HOST}:{ENV_OVERLAY_PORT}/stream")
        _log(f"Environment overlay state:   http://{ENV_OVERLAY_HOST}:{ENV_OVERLAY_PORT}/state")
        try:
            server.serve_forever(poll_interval=0.5)
        except Exception as exc:
            _log(f"Environment overlay stopped: {exc}")
        finally:
            try:
                server.server_close()
            except Exception:
                pass

    threading.Thread(target=_serve, daemon=True, name="environment-overlay-server").start()


def _sahi_runtime_warning_once(msg: str) -> None:
    global _SAHI_RUNTIME_WARNED
    if _SAHI_RUNTIME_WARNED:
        return
    _SAHI_RUNTIME_WARNED = True
    _log(msg)


def _reset_sahi_runtime_warning() -> None:
    global _SAHI_RUNTIME_WARNED
    _SAHI_RUNTIME_WARNED = False


def _sahi_runtime_enabled() -> bool:
    return bool(SAHI_ENABLED and _SAHI_MODEL is not None)


_LAST_CONFIG_FETCH = 0.0
_LAST_WORKER_CONFIG_FETCH = 0.0


def _to_float(value, default):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_bool(value, default=False):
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


def _maybe_refresh_config(now: float) -> None:
    global FIRE_CONF, SMOKE_CONF, TEMP_THRESHOLD_C, TEMP_ENABLED, _LAST_CONFIG_FETCH
    if not ENV_CONFIG_ENABLED or not ENV_CONFIG_URL:
        return
    if now - _LAST_CONFIG_FETCH < ENV_CONFIG_EVERY:
        return
    _LAST_CONFIG_FETCH = now
    try:
        resp = requests.get(ENV_CONFIG_URL, timeout=ENV_CONFIG_TIMEOUT, headers={"Connection": "close"})
        if resp.status_code != 200:
            return
        data = resp.json() if resp.content else {}
    except Exception:
        return

    changed = []
    if "fire_conf" in data:
        new_val = _to_float(data.get("fire_conf"), FIRE_CONF)
        if new_val != FIRE_CONF:
            FIRE_CONF = new_val
            changed.append(f"FIRE_CONF={FIRE_CONF}")
    if "smoke_conf" in data:
        new_val = _to_float(data.get("smoke_conf"), SMOKE_CONF)
        if new_val != SMOKE_CONF:
            SMOKE_CONF = new_val
            changed.append(f"SMOKE_CONF={SMOKE_CONF}")
    if "temp_threshold_c" in data:
        new_val = _to_float(data.get("temp_threshold_c"), TEMP_THRESHOLD_C)
        if new_val != TEMP_THRESHOLD_C:
            TEMP_THRESHOLD_C = new_val
            changed.append(f"TEMP_THRESHOLD_C={TEMP_THRESHOLD_C}")
    if "temp_enabled" in data:
        new_val = _to_bool(data.get("temp_enabled"), TEMP_ENABLED)
        if new_val != TEMP_ENABLED:
            TEMP_ENABLED = new_val
            changed.append(f"TEMP_ENABLED={TEMP_ENABLED}")

    if changed:
        _log("Config updated: " + ", ".join(changed))


def _maybe_refresh_worker_config(now: float) -> bool:
    global PROCESS_EVERY_SECONDS
    global ENV_IMGSZ
    global COOLDOWN_SECONDS
    global TEMP_COOLDOWN_SECONDS
    global SAHI_ENABLED
    global SAHI_SLICE_HEIGHT
    global SAHI_SLICE_WIDTH
    global SAHI_OVERLAP_HEIGHT_RATIO
    global SAHI_OVERLAP_WIDTH_RATIO
    global IMAGE_ENHANCE
    global _LAST_WORKER_CONFIG_FETCH

    if not WORKER_CONFIG_ENABLED or not WORKER_CONFIG_URL:
        return False
    if now - _LAST_WORKER_CONFIG_FETCH < WORKER_CONFIG_EVERY:
        return False
    _LAST_WORKER_CONFIG_FETCH = now

    try:
        resp = requests.get(
            WORKER_CONFIG_URL,
            timeout=WORKER_CONFIG_TIMEOUT,
            headers={"Connection": "close"},
        )
        if resp.status_code != 200:
            return False
        data = resp.json() if resp.content else {}
    except Exception:
        return False

    payload = {}
    if isinstance(data, dict):
        payload = data.get("resolved") or data.get("payload") or {}
    if not isinstance(payload, dict):
        return False

    changed = []
    sahi_changed = False
    new_process = _to_float(payload.get("process_every_seconds"), PROCESS_EVERY_SECONDS)
    if new_process != PROCESS_EVERY_SECONDS:
        PROCESS_EVERY_SECONDS = max(0.03, min(30.0, new_process))
        changed.append(f"process={PROCESS_EVERY_SECONDS:.2f}s")

    new_imgsz = int(_to_float(payload.get("env_imgsz"), ENV_IMGSZ))
    if new_imgsz != ENV_IMGSZ:
        ENV_IMGSZ = max(320, min(1600, new_imgsz))
        changed.append(f"imgsz={ENV_IMGSZ}")

    new_event_cd = _to_float(payload.get("event_cooldown_seconds"), COOLDOWN_SECONDS)
    if new_event_cd != COOLDOWN_SECONDS:
        COOLDOWN_SECONDS = max(1.0, min(600.0, new_event_cd))
        changed.append(f"event_cd={COOLDOWN_SECONDS:.0f}s")

    new_temp_cd = _to_float(payload.get("temp_cooldown_seconds"), TEMP_COOLDOWN_SECONDS)
    if new_temp_cd != TEMP_COOLDOWN_SECONDS:
        TEMP_COOLDOWN_SECONDS = max(1.0, min(1800.0, new_temp_cd))
        changed.append(f"temp_cd={TEMP_COOLDOWN_SECONDS:.0f}s")

    new_enhance = _to_bool(payload.get("image_enhance"), IMAGE_ENHANCE)
    if new_enhance != IMAGE_ENHANCE:
        IMAGE_ENHANCE = new_enhance
        changed.append(f"enhance={IMAGE_ENHANCE}")

    new_sahi_enabled = _to_bool(payload.get("sahi_enabled"), SAHI_ENABLED)
    if new_sahi_enabled != SAHI_ENABLED:
        SAHI_ENABLED = new_sahi_enabled
        sahi_changed = True
        changed.append(f"sahi={SAHI_ENABLED}")

    new_slice_h = int(_to_float(payload.get("sahi_slice_height"), SAHI_SLICE_HEIGHT))
    if new_slice_h != SAHI_SLICE_HEIGHT:
        SAHI_SLICE_HEIGHT = max(160, min(1600, new_slice_h))
        sahi_changed = True
        changed.append(f"sahi_h={SAHI_SLICE_HEIGHT}")

    new_slice_w = int(_to_float(payload.get("sahi_slice_width"), SAHI_SLICE_WIDTH))
    if new_slice_w != SAHI_SLICE_WIDTH:
        SAHI_SLICE_WIDTH = max(160, min(1600, new_slice_w))
        sahi_changed = True
        changed.append(f"sahi_w={SAHI_SLICE_WIDTH}")

    new_ov_h = _to_float(payload.get("sahi_overlap_height_ratio"), SAHI_OVERLAP_HEIGHT_RATIO)
    if new_ov_h != SAHI_OVERLAP_HEIGHT_RATIO:
        SAHI_OVERLAP_HEIGHT_RATIO = max(0.05, min(0.6, new_ov_h))
        sahi_changed = True
        changed.append(f"sahi_ovh={SAHI_OVERLAP_HEIGHT_RATIO:.2f}")

    new_ov_w = _to_float(payload.get("sahi_overlap_width_ratio"), SAHI_OVERLAP_WIDTH_RATIO)
    if new_ov_w != SAHI_OVERLAP_WIDTH_RATIO:
        SAHI_OVERLAP_WIDTH_RATIO = max(0.05, min(0.6, new_ov_w))
        sahi_changed = True
        changed.append(f"sahi_ovw={SAHI_OVERLAP_WIDTH_RATIO:.2f}")

    if changed:
        _log("Worker config updated: " + ", ".join(changed))
    if sahi_changed:
        _reset_sahi_runtime_warning()
    return sahi_changed


def _load_devices() -> List[DeviceConfig]:
    devices: List[DeviceConfig] = []
    if DEVICES_FILE and os.path.exists(DEVICES_FILE):
        try:
            with open(DEVICES_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            for item in data:
                if not item:
                    continue
                device_id = str(item.get("device_id") or "").strip()
                capture_url = _normalize_capture_url(
                    item.get("capture_url"),
                    DEFAULT_CAPTURE_URL,
                )
                if device_id and capture_url:
                    stream_url = _normalize_stream_url(
                        item.get("stream_url"),
                        _capture_to_stream_url(capture_url) or DEFAULT_STREAM_URL,
                    )
                    temp_url = str(item.get("temp_url") or item.get("temperature_url") or "").strip()
                    if not temp_url:
                        temp_url = TEMP_URL
                    devices.append(
                        DeviceConfig(
                            device_id=device_id,
                            capture_url=capture_url,
                            stream_url=stream_url,
                            temp_url=temp_url or None,
                        )
                    )
        except Exception as exc:
            _log(f"Failed to load devices file: {exc}")

    if not devices:
        devices.append(
            DeviceConfig(
                device_id=DEFAULT_DEVICE_ID,
                capture_url=DEFAULT_CAPTURE_URL,
                stream_url=DEFAULT_STREAM_URL,
                temp_url=TEMP_URL or None,
            )
        )
    return devices


def _derive_capture_source(stream_url: str, fallback_capture: str) -> str:
    stream = str(stream_url or "").strip()
    if not stream:
        return str(fallback_capture or "").strip()
    if _local_video_path(stream):
        return stream
    lowered = stream.lower()
    if "/capture" in lowered:
        return stream
    if "/stream" in lowered:
        return stream.replace("/stream", "/capture", 1)
    return str(fallback_capture or "").strip()


def _refresh_device_sources_from_backend(devices: List[DeviceConfig]) -> bool:
    if not ENV_DEVICE_SYNC_ENABLED or not ENV_DEVICE_SYNC_URL:
        return False
    try:
        resp = requests.get(
            ENV_DEVICE_SYNC_URL,
            timeout=ENV_DEVICE_SYNC_TIMEOUT,
            headers={"Connection": "close", "X-Requested-With": "XMLHttpRequest"},
        )
        if resp.status_code != 200:
            return False
        payload = resp.json() if resp.content else {}
    except Exception:
        return False

    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return False

    by_device_id: Dict[str, dict] = {}
    for row in items:
        if not isinstance(row, dict):
            continue
        key = str(row.get("device_id") or "").strip().upper()
        if key:
            by_device_id[key] = row

    changed = False
    for dev in devices:
        key = str(dev.device_id or "").strip().upper()
        if not key:
            continue
        row = by_device_id.get(key)
        if not isinstance(row, dict):
            continue

        raw_stream = str(row.get("stream_url") or "").strip()
        next_stream = _normalize_stream_url(raw_stream, dev.stream_url or DEFAULT_STREAM_URL)
        if next_stream and next_stream != dev.stream_url:
            dev.stream_url = next_stream
            changed = True

        next_capture = _derive_capture_source(dev.stream_url, dev.capture_url or DEFAULT_CAPTURE_URL)
        next_capture = _normalize_capture_url(next_capture, dev.capture_url or DEFAULT_CAPTURE_URL)
        if next_capture and next_capture != dev.capture_url:
            dev.capture_url = next_capture
            changed = True

    return changed


def _load_model() -> "YOLO | None":
    global ACTIVE_MODEL_SOURCE
    if YOLO is None:
        _log("Ultralytics YOLO not installed. pip install ultralytics")
        return None
    candidates = resolve_model_path(
        FIRE_SMOKE_MODEL_PATH,
        MODEL_FALLBACKS,
        allow_basename_download=True,
    )
    last_exc: Exception | None = None
    for cand in candidates:
        if os.path.exists(cand):
            _log(f"Loading model: {cand}")
        else:
            _log(f"Loading model (auto-download if needed): {cand}")
        try:
            model = YOLO(cand)
            ACTIVE_MODEL_SOURCE = cand
            names = getattr(model, "names", None)
            if names:
                _log(f"Model classes: {names}")
            return model
        except Exception as exc:
            last_exc = exc
            _log(f"YOLOv8 load failed for {cand}: {exc}")
            if torch is None:
                continue
            try:
                model = torch.hub.load(
                    "ultralytics/yolov5",
                    "custom",
                    path=cand,
                    force_reload=False,
                )
                ACTIVE_MODEL_SOURCE = cand
                names = getattr(model, "names", None)
                if names:
                    _log(f"YOLOv5 model classes: {names}")
                return model
            except Exception as exc2:
                last_exc = exc2
                _log(f"YOLOv5 load failed for {cand}: {exc2}")
    if last_exc:
        _log("All model load attempts failed.")
    return None


def _load_sahi_model() -> None:
    global _SAHI_MODEL
    global _SAHI_DISABLED_REASON

    _SAHI_MODEL = None
    _SAHI_DISABLED_REASON = ""

    if not SAHI_ENABLED:
        _SAHI_DISABLED_REASON = "disabled"
        return
    if AutoDetectionModel is None or get_sliced_prediction is None:
        _SAHI_DISABLED_REASON = "missing_dependency"
        _sahi_runtime_warning_once(
            "SAHI not installed. Install: pip install sahi. Fallback to full-frame detection."
        )
        return

    model_source = ACTIVE_MODEL_SOURCE or FIRE_SMOKE_MODEL_PATH
    if not model_source:
        _SAHI_DISABLED_REASON = "missing_model"
        return

    try:
        _SAHI_MODEL = AutoDetectionModel.from_pretrained(
            model_type="ultralytics",
            model_path=model_source,
            confidence_threshold=min(FIRE_CONF, SMOKE_CONF),
            device="cpu",
        )
        _SAHI_DISABLED_REASON = ""
    except Exception as exc:
        _SAHI_DISABLED_REASON = f"load_failed:{exc}"
        _sahi_runtime_warning_once(
            f"SAHI load failed ({exc}); fallback to full-frame detection."
        )
        _SAHI_MODEL = None


def _capture_frame(url: str) -> Optional[bytes]:
    url = _normalize_capture_url(url, DEFAULT_CAPTURE_URL)
    if not url:
        _log("Capture URL empty after normalization")
        return None
    local_path = _local_video_path(url)
    if local_path:
        payload = _local_video_frame_jpeg(local_path)
        if payload:
            return payload
        _log(f"Capture local video read failed: {local_path}")
        return None
    try:
        resp = requests.get(url, timeout=(5, 15), headers={"Connection": "close"})
        if resp.status_code != 200:
            _log(f"Capture HTTP {resp.status_code}")
            return None
        content = resp.content
        if not content:
            _log("Capture empty response")
            return None
        if content[:2] != b"\xff\xd8":
            _log(f"Capture not JPEG, head={content[:10]!r}")
            return None
        return content
    except Exception as exc:
        _log(f"Capture exception: {exc}")
        return None


def _mjpeg_frames(url: str) -> Iterable[bytes]:
    source = _normalize_stream_url(url, DEFAULT_STREAM_URL)
    if not source:
        return
    local_path = _local_video_path(source)
    if local_path:
        while True:
            payload = _local_video_frame_jpeg(local_path)
            if payload:
                yield payload
                continue
            time.sleep(0.05)
        return
    session = requests.Session()
    while True:
        try:
            resp = session.get(
                source,
                stream=True,
                timeout=(5, 15),
                headers={"Connection": "close"},
            )
            resp.raise_for_status()
            buf = b""
            for chunk in resp.iter_content(chunk_size=1024):
                if not chunk:
                    continue
                buf += chunk
                while True:
                    start = buf.find(b"\xff\xd8")
                    end = buf.find(b"\xff\xd9", start + 2)
                    if start == -1 or end == -1:
                        break
                    frame = buf[start : end + 2]
                    buf = buf[end + 2 :]
                    yield frame
        except Exception as exc:
            _log(f"Stream disconnected: {exc}. Reconnecting...")
            time.sleep(ENV_STREAM_RECONNECT_SECONDS)


def _decode_jpeg(jpg_bytes: bytes) -> Optional["np.ndarray"]:
    data = np.frombuffer(jpg_bytes, dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    return img


def _local_video_frame_jpeg(source_path: str) -> Optional[bytes]:
    path = str(source_path or "").strip()
    if not path:
        return None
    now_ts = time.time()

    with _LOCAL_VIDEO_LOCK:
        stale_sources = []
        for key, entry in _LOCAL_VIDEO_CAPTURES.items():
            try:
                last_used = float(entry.get("last_used_ts") or 0.0)
            except (TypeError, ValueError):
                last_used = 0.0
            if now_ts - last_used > 300.0:
                stale_sources.append(key)
        for key in stale_sources:
            entry = _LOCAL_VIDEO_CAPTURES.pop(key, None)
            cap = entry.get("cap") if isinstance(entry, dict) else None
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass

        entry = _LOCAL_VIDEO_CAPTURES.get(path)
        cap = entry.get("cap") if isinstance(entry, dict) else None
        if cap is None or not bool(getattr(cap, "isOpened", lambda: False)()):
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
            cap = cv2.VideoCapture(path)
            if not bool(getattr(cap, "isOpened", lambda: False)()):
                return None
            _LOCAL_VIDEO_CAPTURES[path] = {"cap": cap, "last_used_ts": now_ts}
        else:
            entry["last_used_ts"] = now_ts

        ok, frame = cap.read()
        if not ok or frame is None:
            try:
                cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            except Exception:
                pass
            ok, frame = cap.read()
        if not ok or frame is None:
            return None

        ok_jpg, encoded = cv2.imencode(
            ".jpg",
            frame,
            [int(cv2.IMWRITE_JPEG_QUALITY), ENV_OVERLAY_JPEG_QUALITY],
        )
        if not ok_jpg:
            return None

        state = _LOCAL_VIDEO_CAPTURES.get(path)
        if isinstance(state, dict):
            state["last_used_ts"] = time.time()
        return encoded.tobytes()


def _read_temperature(url: str) -> Optional[float]:
    if not url:
        return None
    try:
        resp = requests.get(url, timeout=5, headers={"Connection": "close"})
        if resp.status_code != 200:
            return None
        try:
            data = resp.json()
        except Exception:
            data = None
        if isinstance(data, dict):
            for key in ("temperature", "temp", "value", "celsius"):
                if key in data:
                    return float(data[key])
        text = resp.text.strip()
        if text:
            return float(text)
    except Exception:
        return None
    return None


def _map_label_to_event(label: str, class_id: int) -> Optional[str]:
    if not label:
        return None
    name = label.lower().strip()
    fire_hit = any(token and (name == token or token in name) for token in FIRE_LABELS)
    smoke_hit = any(token and (name == token or token in name) for token in SMOKE_LABELS)
    if class_id in FIRE_CLASS_IDS or fire_hit or str(class_id) in FIRE_LABELS:
        return "fire"
    if class_id in SMOKE_CLASS_IDS or smoke_hit or str(class_id) in SMOKE_LABELS:
        return "smoke"
    return None


def _extract_sahi_detections(
    prediction_result,
    *,
    fire_threshold: float,
    smoke_threshold: float,
) -> List[Detection]:
    output: List[Detection] = []
    object_predictions = getattr(prediction_result, "object_prediction_list", None) or []
    for obj in object_predictions:
        try:
            label = str(getattr(getattr(obj, "category", None), "name", "") or "").strip()
            cls_id = int(getattr(getattr(obj, "category", None), "id", -1))
            event_type = _map_label_to_event(label, cls_id)
            if not event_type:
                continue
            conf_val = float(getattr(getattr(obj, "score", None), "value", 0.0) or 0.0)
            if event_type == "fire" and conf_val < fire_threshold:
                continue
            if event_type == "smoke" and conf_val < smoke_threshold:
                continue
            bbox_obj = getattr(obj, "bbox", None)
            if bbox_obj is None:
                continue
            xyxy = bbox_obj.to_xyxy()
            if not xyxy or len(xyxy) != 4:
                continue
            x1, y1, x2, y2 = [int(v) for v in xyxy]
            output.append(
                Detection(
                    event_type=event_type,
                    label=label,
                    confidence=conf_val,
                    class_id=cls_id,
                    bbox=(x1, y1, x2, y2),
                )
            )
        except Exception:
            continue
    return output


def _detect(
    model: "YOLO",
    image: "np.ndarray",
    *,
    fire_threshold: float = OVERLAY_FIRE_CONF,
    smoke_threshold: float = OVERLAY_SMOKE_CONF,
    imgsz: Optional[int] = None,
) -> Iterable[Detection]:
    output: List[Detection] = []
    fire_threshold = max(0.01, min(0.99, float(fire_threshold)))
    smoke_threshold = max(0.01, min(0.99, float(smoke_threshold)))
    target_imgsz = max(320, min(1600, _as_int(imgsz, ENV_IMGSZ)))

    if _sahi_runtime_enabled() and get_sliced_prediction is not None:
        try:
            if hasattr(_SAHI_MODEL, "confidence_threshold"):
                try:
                    _SAHI_MODEL.confidence_threshold = float(min(fire_threshold, smoke_threshold))
                except Exception:
                    pass
            try:
                result = get_sliced_prediction(
                    image=image,
                    detection_model=_SAHI_MODEL,
                    slice_height=int(SAHI_SLICE_HEIGHT),
                    slice_width=int(SAHI_SLICE_WIDTH),
                    overlap_height_ratio=float(SAHI_OVERLAP_HEIGHT_RATIO),
                    overlap_width_ratio=float(SAHI_OVERLAP_WIDTH_RATIO),
                    perform_standard_pred=False,
                )
            except TypeError:
                result = get_sliced_prediction(
                    image=image,
                    detection_model=_SAHI_MODEL,
                    slice_height=int(SAHI_SLICE_HEIGHT),
                    slice_width=int(SAHI_SLICE_WIDTH),
                    overlap_height_ratio=float(SAHI_OVERLAP_HEIGHT_RATIO),
                    overlap_width_ratio=float(SAHI_OVERLAP_WIDTH_RATIO),
                )
            _reset_sahi_runtime_warning()
            return _extract_sahi_detections(
                result,
                fire_threshold=fire_threshold,
                smoke_threshold=smoke_threshold,
            )
        except Exception as exc:
            _sahi_runtime_warning_once(
                f"SAHI sliced detection failed ({exc}); fallback to full-frame detection."
            )

    # YOLOv8 path (ultralytics)
    if hasattr(model, "predict"):
        min_conf = min(fire_threshold, smoke_threshold)
        results = model.predict(source=image, conf=min_conf, imgsz=target_imgsz, verbose=False)
        if not results:
            return []
        r = results[0]
        boxes = getattr(r, "boxes", None)
        if boxes is None:
            return []
        names = getattr(r, "names", {}) or {}
        for cls_idx, conf, xyxy in zip(
            boxes.cls.tolist(), boxes.conf.tolist(), boxes.xyxy.tolist()
        ):
            cls_id = int(cls_idx)
            label = names.get(cls_id, str(cls_id))
            event_type = _map_label_to_event(label, cls_id)
            if not event_type:
                continue
            conf_val = float(conf)
            if event_type == "fire" and conf_val < fire_threshold:
                continue
            if event_type == "smoke" and conf_val < smoke_threshold:
                continue
            x1, y1, x2, y2 = map(int, xyxy)
            output.append(
                Detection(
                    event_type=event_type,
                    label=label,
                    confidence=conf_val,
                    class_id=cls_id,
                    bbox=(x1, y1, x2, y2),
                )
            )
        return output

    # YOLOv5 path (torch hub)
    try:
        results = model(image)
        names = getattr(results, "names", {}) or {}
        det = results.xyxy[0] if hasattr(results, "xyxy") else None
        if det is None:
            return []
        rows = det.cpu().numpy()
        for row in rows:
            if len(row) < 6:
                continue
            conf_val = float(row[4])
            cls_id = int(row[5])
            label = names.get(cls_id, str(cls_id))
            event_type = _map_label_to_event(label, cls_id)
            if not event_type:
                continue
            if event_type == "fire" and conf_val < fire_threshold:
                continue
            if event_type == "smoke" and conf_val < smoke_threshold:
                continue
            x1, y1, x2, y2 = map(int, row[:4])
            output.append(
                Detection(
                    event_type=event_type,
                    label=label,
                    confidence=conf_val,
                    class_id=cls_id,
                    bbox=(x1, y1, x2, y2),
                )
            )
    except Exception:
        return []
    return output


def _report_event(
    device_id: str, det: Detection, snapshot_jpg: bytes, extra: Optional[Dict[str, object]] = None
) -> None:
    payload = {
        "device_id": device_id,
        "event_type": det.event_type,
        "confidence": round(det.confidence, 3),
        "object_label": det.label,
        "object_confidence": round(det.confidence, 3),
        "snapshot_base64": base64.b64encode(snapshot_jpg).decode("utf-8"),
    }
    if extra:
        payload["extra"] = extra
    headers = {"X-Api-Token": INGEST_TOKEN} if INGEST_TOKEN else None
    try:
        resp = requests.post(API_URL, json=payload, timeout=5, headers=headers)
        if resp.status_code >= 300:
            _log(f"Report failed: {resp.status_code} {resp.text[:200]}")
        else:
            _log(f"{det.event_type} reported: {det.label} ({det.confidence:.2f})")
    except Exception as exc:
        _log(f"Report error: {exc}")


def _report_temp_event(
    device_id: str,
    temp_c: float,
    snapshot_jpg: Optional[bytes],
    extra: Optional[Dict[str, object]] = None,
) -> None:
    payload_extra: Dict[str, object] = {
        "temperature_c": round(temp_c, 2),
        "threshold_c": TEMP_THRESHOLD_C,
    }
    if extra:
        payload_extra.update(extra)
    payload = {
        "device_id": device_id,
        "event_type": "temperature",
        "confidence": 0.8,
        "object_label": f"{temp_c:.1f}C",
        "object_confidence": 0.8,
        "extra": payload_extra,
    }
    if snapshot_jpg:
        payload["snapshot_base64"] = base64.b64encode(snapshot_jpg).decode("utf-8")
    headers = {"X-Api-Token": INGEST_TOKEN} if INGEST_TOKEN else None
    try:
        resp = requests.post(API_URL, json=payload, timeout=5, headers=headers)
        if resp.status_code >= 300:
            _log(f"Temp report failed: {resp.status_code} {resp.text[:200]}")
        else:
            _log(f"temperature reported: {temp_c:.1f}C")
    except Exception as exc:
        _log(f"Temp report error: {exc}")


def main() -> None:
    model = _load_model()
    if model is None:
        _log("Missing model. Exit.")
        return
    _load_sahi_model()

    devices = _load_devices()
    _log("Devices: " + ", ".join([d.device_id for d in devices]))
    _log(
        f"Model profile={MODEL_PROFILE_NAME}, source={ACTIVE_MODEL_SOURCE or FIRE_SMOKE_MODEL_PATH}, "
        f"enhance={IMAGE_ENHANCE}, pipeline={IMAGE_PIPELINE}, sahi={_sahi_runtime_enabled()}"
    )
    if _sahi_runtime_enabled():
        _log(
            "SAHI sliced inference enabled: "
            f"{SAHI_SLICE_WIDTH}x{SAHI_SLICE_HEIGHT}, "
            f"overlap={SAHI_OVERLAP_WIDTH_RATIO:.2f}/{SAHI_OVERLAP_HEIGHT_RATIO:.2f}"
        )
    elif _SAHI_DISABLED_REASON:
        _log(f"SAHI disabled: {_SAHI_DISABLED_REASON}")
    _log(f"Temp threshold: {TEMP_THRESHOLD_C}°C (enabled={TEMP_ENABLED})")

    _log(f"Input mode={ENV_INPUT_MODE}, process_every={PROCESS_EVERY_SECONDS:.2f}s")
    _start_overlay_server()

    last_process: Dict[str, float] = {d.device_id: 0.0 for d in devices}
    last_report: Dict[Tuple[str, str], float] = {}
    frame_count: Dict[str, int] = {d.device_id: 0 for d in devices}
    last_temp_report: Dict[str, float] = {d.device_id: 0.0 for d in devices}
    stream_iters: Dict[str, Iterable[bytes]] = {}
    last_device_sync = 0.0

    while True:
        loop_now = time.time()
        if ENV_DEVICE_SYNC_ENABLED and (loop_now - last_device_sync >= ENV_DEVICE_SYNC_EVERY):
            if _refresh_device_sources_from_backend(devices):
                stream_iters = {}
                _log("Device stream sources synced from backend.")
            last_device_sync = loop_now
        now = time.time()
        if _maybe_refresh_worker_config(now):
            _load_sahi_model()
        _maybe_refresh_config(now)
        for dev in devices:
            if now - last_process[dev.device_id] < PROCESS_EVERY_SECONDS:
                continue
            last_process[dev.device_id] = now

            if USE_CAPTURE_INPUT:
                jpg = _capture_frame(dev.capture_url)
            else:
                stream_iter = stream_iters.get(dev.device_id)
                if stream_iter is None:
                    stream_source = _normalize_stream_url(
                        dev.stream_url,
                        _capture_to_stream_url(dev.capture_url) or DEFAULT_STREAM_URL,
                    )
                    if stream_source:
                        stream_iter = _mjpeg_frames(stream_source)
                        stream_iters[dev.device_id] = stream_iter
                    else:
                        stream_iter = None
                if stream_iter is not None:
                    try:
                        jpg = next(stream_iter)
                    except Exception:
                        jpg = None
                else:
                    jpg = _capture_frame(dev.capture_url)
            if not jpg:
                _log(f"[{dev.device_id}] Frame fetch failed, retrying...")
                continue

            img = _decode_jpeg(jpg)
            if img is None:
                continue

            model_img, quality = enhance_for_cnn(
                img,
                enabled=IMAGE_ENHANCE,
                auto_gamma=ENHANCE_AUTO_GAMMA,
                clahe=ENHANCE_CLAHE,
                denoise=ENHANCE_DENOISE,
                sharpen=ENHANCE_SHARPEN,
            )
            vision_extra = {
                "vision_quality": quality.get("quality"),
                "vision_brightness": quality.get("brightness"),
                "vision_sharpness": quality.get("sharpness"),
                "vision_gamma": quality.get("gamma"),
                "cnn_model": os.path.basename(ACTIVE_MODEL_SOURCE or FIRE_SMOKE_MODEL_PATH),
                "cnn_profile": MODEL_PROFILE_NAME,
                "image_enhance": IMAGE_ENHANCE,
                "sahi_enabled": _sahi_runtime_enabled(),
                "sahi_slice_height": int(SAHI_SLICE_HEIGHT),
                "sahi_slice_width": int(SAHI_SLICE_WIDTH),
                "sahi_overlap_height_ratio": round(float(SAHI_OVERLAP_HEIGHT_RATIO), 3),
                "sahi_overlap_width_ratio": round(float(SAHI_OVERLAP_WIDTH_RATIO), 3),
                "sahi_disabled_reason": _SAHI_DISABLED_REASON,
            }

            frame_count[dev.device_id] += 1
            if DEBUG_EVERY_FRAMES > 0 and frame_count[dev.device_id] % DEBUG_EVERY_FRAMES == 0:
                _log(f"[{dev.device_id}] Processed frames: {frame_count[dev.device_id]}")

            detections = list(
                _detect(
                    model,
                    model_img,
                    fire_threshold=OVERLAY_FIRE_CONF,
                    smoke_threshold=OVERLAY_SMOKE_CONF,
                    imgsz=ENV_IMGSZ,
                )
            )
            overlay_fallback_used = False
            if not detections:
                fallback_fire = min(float(OVERLAY_FIRE_CONF), float(OVERLAY_MIN_CONF))
                fallback_smoke = min(float(OVERLAY_SMOKE_CONF), float(OVERLAY_MIN_CONF))
                fallback_img = img if OVERLAY_RAW_FALLBACK else model_img
                detections = list(
                    _detect(
                        model,
                        fallback_img,
                        fire_threshold=fallback_fire,
                        smoke_threshold=fallback_smoke,
                        imgsz=OVERLAY_FALLBACK_IMGSZ,
                    )
                )
                overlay_fallback_used = bool(detections)

            if (
                overlay_fallback_used
                and DEBUG_EVERY_FRAMES > 0
                and frame_count[dev.device_id] % DEBUG_EVERY_FRAMES == 0
            ):
                _log(
                    f"[{dev.device_id}] Overlay fallback hit: "
                    f"imgsz={OVERLAY_FALLBACK_IMGSZ}, conf={min(OVERLAY_FIRE_CONF, OVERLAY_SMOKE_CONF):.2f}"
                    f"->{min(min(OVERLAY_FIRE_CONF, OVERLAY_SMOKE_CONF), OVERLAY_MIN_CONF):.2f}"
                )
            fire_count = sum(1 for item in detections if item.event_type == "fire")
            smoke_count = sum(1 for item in detections if item.event_type == "smoke")
            vision_extra["fire_count"] = int(fire_count)
            vision_extra["smoke_count"] = int(smoke_count)
            vision_extra["smoke_fire_total"] = int(fire_count + smoke_count)
            vision_extra["overlay_fallback_used"] = bool(overlay_fallback_used)
            for det in detections:
                if det.event_type == "fire" and float(det.confidence) < float(FIRE_CONF):
                    continue
                if det.event_type == "smoke" and float(det.confidence) < float(SMOKE_CONF):
                    continue
                key = (dev.device_id, det.event_type)
                last_t = last_report.get(key, 0)
                if now - last_t < COOLDOWN_SECONDS:
                    continue
                last_report[key] = now
                bbox_payload = None
                if det.bbox and len(det.bbox) == 4:
                    try:
                        bbox_payload = [int(det.bbox[0]), int(det.bbox[1]), int(det.bbox[2]), int(det.bbox[3])]
                    except Exception:
                        bbox_payload = None
                _report_event(
                    dev.device_id,
                    det,
                    jpg,
                    extra={
                        **vision_extra,
                        "class_id": det.class_id,
                        **({"bbox": bbox_payload} if bbox_payload is not None else {}),
                    },
                )

            if TEMP_ENABLED and dev.temp_url:
                temp_val = _read_temperature(dev.temp_url)
                if temp_val is not None and temp_val >= TEMP_THRESHOLD_C:
                    last_t = last_temp_report.get(dev.device_id, 0)
                    if now - last_t >= TEMP_COOLDOWN_SECONDS:
                        last_temp_report[dev.device_id] = now
                        _report_temp_event(dev.device_id, temp_val, jpg, extra=vision_extra)
            overlay_img, overlay_fire_count, overlay_smoke_count = _draw_env_overlay(
                img,
                detections,
                dev.device_id,
            )
            encoded = None
            try:
                ok, jpg_overlay = cv2.imencode(
                    ".jpg",
                    overlay_img,
                    [int(cv2.IMWRITE_JPEG_QUALITY), ENV_OVERLAY_JPEG_QUALITY],
                )
                if ok and jpg_overlay is not None:
                    encoded = jpg_overlay.tobytes()
            except Exception:
                encoded = None
            _publish_env_overlay_state(
                dev.device_id,
                encoded,
                fire_count=overlay_fire_count,
                smoke_count=overlay_smoke_count,
                frame_size=(img.shape[1], img.shape[0]),
            )
        time.sleep(0.1)


if __name__ == "__main__":
    main()
