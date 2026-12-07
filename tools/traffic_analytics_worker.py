"""
Traffic analytics worker - vehicle flow, speed, and parking detection (CPU-friendly).

Requirements (install on your PC):
  pip install ultralytics opencv-python requests numpy

Notes:
  - Uses a general YOLO model for vehicle detection (car/bus/truck/etc).
  - Speed is estimated by time between two virtual lines.
  - Parking is detected by dwell time inside configured zones.
  - Reports events to Django /api/event/ with extra metadata.
"""
from __future__ import annotations

import base64
import json
import os
import time
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Tuple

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


# ======================
# Config (edit here / env)
# ======================
API_URL = os.getenv("TRAFFIC_API_URL", "http://127.0.0.1:8000/api/event/")
INGEST_TOKEN = (
    os.getenv("EVENT_INGEST_TOKEN")
    or os.getenv("INGEST_API_TOKEN")
    or os.getenv("INGEST_TOKEN")
    or ""
).strip()
PROFILE_TASK = "traffic"
PROFILE_MODEL_PATH = get_profile_value(PROFILE_TASK, "model_path", "models/yolov8n.pt")
MODEL_PATH = os.getenv("TRAFFIC_MODEL_PATH", PROFILE_MODEL_PATH)
PROFILE_FALLBACK = get_profile_value(PROFILE_TASK, "model_fallback", "models/yolov8n.pt")
MODEL_FALLBACKS = [
    os.getenv("TRAFFIC_MODEL_FALLBACK", "").strip() or PROFILE_FALLBACK,
]
PROCESS_EVERY_SECONDS = float(os.getenv("TRAFFIC_PROCESS_EVERY", "1.0"))
PROFILE_CONF = get_profile_value(PROFILE_TASK, "conf", 0.35)
CONF_THRES = _as_float(os.getenv("TRAFFIC_CONF"), PROFILE_CONF)
PROFILE_MAX_DET = get_profile_value(PROFILE_TASK, "max_det", 25)
MAX_DET = _as_int(os.getenv("TRAFFIC_MAX_DET"), PROFILE_MAX_DET)
PROFILE_IMGSZ = get_profile_value(PROFILE_TASK, "imgsz", 640)
IMG_SIZE = _as_int(os.getenv("TRAFFIC_IMGSZ"), PROFILE_IMGSZ)
PROFILE_ENHANCE = bool(get_profile_value(PROFILE_TASK, "enhance", True))
IMAGE_ENHANCE = _as_bool(os.getenv("TRAFFIC_IMAGE_ENHANCE"), PROFILE_ENHANCE)
IMAGE_PIPELINE = os.getenv("TRAFFIC_IMAGE_PIPELINE", "gamma,clahe,denoise,sharpen")
_PIPELINE_STEPS = {s.strip().lower() for s in IMAGE_PIPELINE.split(",") if s.strip()}
ENHANCE_AUTO_GAMMA = "gamma" in _PIPELINE_STEPS
ENHANCE_CLAHE = "clahe" in _PIPELINE_STEPS
ENHANCE_DENOISE = "denoise" in _PIPELINE_STEPS
ENHANCE_SHARPEN = "sharpen" in _PIPELINE_STEPS
MODEL_PROFILE_NAME = (os.getenv("MODEL_PROFILE", "") or "").strip() or "default"

# Lines are normalized (0-1). Format: "x1,y1,x2,y2"
FLOW_LINE = os.getenv("FLOW_LINE", "0.1,0.6,0.9,0.6")
SPEED_LINE_A = os.getenv("SPEED_LINE_A", "0.2,0.45,0.8,0.45")
SPEED_LINE_B = os.getenv("SPEED_LINE_B", "0.2,0.65,0.8,0.65")
SPEED_DISTANCE_M = float(os.getenv("SPEED_DISTANCE_M", "8.0"))
SPEED_LIMIT_KMH = float(os.getenv("SPEED_LIMIT_KMH", "60"))
SPEED_COOLDOWN_SECONDS = float(os.getenv("SPEED_COOLDOWN", "8"))
SPEED_MAX_SECONDS = float(os.getenv("SPEED_MAX_SECONDS", "10"))

# Parking zones: "x1,y1,x2,y2; x1,y1,x2,y2"
PARKING_ZONES = os.getenv("PARKING_ZONES", "0.3,0.3,0.7,0.7")
PARKING_SECONDS = float(os.getenv("PARKING_SECONDS", "180"))
PARKING_MOVE_PX = float(os.getenv("PARKING_MOVE_PX", "8"))
PARKING_COOLDOWN_SECONDS = float(os.getenv("PARKING_COOLDOWN", "60"))

TRACK_IOU = float(os.getenv("TRACK_IOU", "0.3"))
TRACK_MAX_MISSES = int(os.getenv("TRACK_MAX_MISSES", "5"))
TRACKER_BACKEND = (os.getenv("TRAFFIC_TRACKER_BACKEND", "botsort") or "botsort").strip().lower()
if TRACKER_BACKEND not in {"simple_iou", "bytetrack", "botsort"}:
    TRACKER_BACKEND = "botsort"
TRACK_PERSIST_SECONDS = float(os.getenv("TRAFFIC_TRACK_PERSIST_SECONDS", "2.0"))
SAHI_ENABLED = _as_bool(os.getenv("TRAFFIC_SAHI_ENABLED"), True)
SAHI_SLICE_HEIGHT = max(160, min(1600, _as_int(os.getenv("TRAFFIC_SAHI_SLICE_HEIGHT"), 640)))
SAHI_SLICE_WIDTH = max(160, min(1600, _as_int(os.getenv("TRAFFIC_SAHI_SLICE_WIDTH"), 640)))
SAHI_OVERLAP_HEIGHT_RATIO = max(
    0.05,
    min(0.6, _as_float(os.getenv("TRAFFIC_SAHI_OVERLAP_HEIGHT_RATIO"), 0.25)),
)
SAHI_OVERLAP_WIDTH_RATIO = max(
    0.05,
    min(0.6, _as_float(os.getenv("TRAFFIC_SAHI_OVERLAP_WIDTH_RATIO"), 0.25)),
)

SEND_SNAPSHOT = os.getenv("TRAFFIC_SEND_SNAPSHOT", "1") == "1"

# Optional devices config file (JSON)
# Example:
# [
#   {"device_id": "CAM-001", "capture_url": "http://172.22.14.90:81/capture",
#    "flow_line": [0.1,0.6,0.9,0.6],
#    "speed_line_a": [0.2,0.45,0.8,0.45],
#    "speed_line_b": [0.2,0.65,0.8,0.65],
#    "speed_distance_m": 8.0,
#    "speed_limit_kmh": 60,
#    "parking_zones": [[0.3,0.3,0.7,0.7]]}
# ]
DEVICES_FILE = os.getenv("TRAFFIC_DEVICES_FILE", "")

# Default single device (override by DEVICES_FILE or env vars)
DEFAULT_DEVICE_ID = os.getenv("TRAFFIC_DEVICE_ID", os.getenv("DEVICE_ID", "CAM-001"))
ESP32_CAM_IP = os.getenv("ESP32_CAM_IP", "172.22.14.90")
DEFAULT_CAPTURE_URL = os.getenv(
    "TRAFFIC_CAPTURE_URL", os.getenv("CAPTURE_URL", f"http://{ESP32_CAM_IP}:81/capture")
)

WORKER_CONFIG_URL = os.getenv(
    "TRAFFIC_WORKER_CONFIG_URL",
    "http://127.0.0.1:8000/api/worker-config/?scope=traffic",
)
WORKER_CONFIG_EVERY = _as_float(os.getenv("TRAFFIC_CONFIG_EVERY"), 10.0)
WORKER_CONFIG_TIMEOUT = _as_float(os.getenv("TRAFFIC_CONFIG_TIMEOUT"), 5.0)
WORKER_CONFIG_ENABLED = _as_bool(os.getenv("TRAFFIC_CONFIG_ENABLED"), True)


VEHICLE_LABELS = {
    "car",
    "bus",
    "truck",
    "motorcycle",
    "bicycle",
    "train",
}

ACTIVE_MODEL_SOURCE = ""
_LAST_CONFIG_FETCH = 0.0
_TRACK_RUNTIME_WARNED = False
_SAHI_RUNTIME_WARNED = False
_SAHI_DISABLED_REASON = ""
_SAHI_MODEL = None

TRACKER_CONFIG_FILES = {
    "bytetrack": "bytetrack.yaml",
    "botsort": "botsort.yaml",
}


@dataclass
class DeviceConfig:
    device_id: str
    capture_url: str
    flow_line: Tuple[float, float, float, float]
    speed_line_a: Tuple[float, float, float, float]
    speed_line_b: Tuple[float, float, float, float]
    speed_distance_m: float
    speed_limit_kmh: float
    parking_zones: List[Tuple[float, float, float, float]]


@dataclass
class Detection:
    bbox: Tuple[int, int, int, int]
    conf: float
    label: str
    track_id: Optional[int] = None


class Track:
    def __init__(self, track_id: int, det: Detection, ts: float) -> None:
        self.id = track_id
        self.bbox = det.bbox
        self.conf = det.conf
        self.label = det.label
        self.prev_ts: Optional[float] = None
        self.last_ts = ts
        self.prev_center: Optional[Tuple[int, int]] = None
        self.center = _center(det.bbox)
        self.misses = 0

        self.flow_side: Optional[int] = None
        self.flow_last_report = 0.0

        self.speed_side_a: Optional[int] = None
        self.speed_side_b: Optional[int] = None
        self.speed_time_a: Optional[float] = None
        self.speed_time_b: Optional[float] = None
        self.speed_last_report = 0.0

        self.last_move_ts = ts
        self.parking_last_report = 0.0

    def update(self, det: Detection, ts: float, move_threshold_px: float) -> None:
        self.misses = 0
        self.prev_ts = self.last_ts
        self.prev_center = self.center
        self.bbox = det.bbox
        self.conf = det.conf
        self.label = det.label
        self.center = _center(det.bbox)
        if self.prev_center:
            dx = self.center[0] - self.prev_center[0]
            dy = self.center[1] - self.prev_center[1]
            if (dx * dx + dy * dy) ** 0.5 >= move_threshold_px:
                self.last_move_ts = ts
        self.last_ts = ts


class SimpleTracker:
    def __init__(self, iou_thresh: float, max_misses: int) -> None:
        self.iou_thresh = iou_thresh
        self.max_misses = max_misses
        self.tracks: Dict[int, Track] = {}
        self.next_id = 1

    def update(self, detections: List[Detection], ts: float, move_threshold_px: float) -> List[Track]:
        used = set()
        tracks = list(self.tracks.values())
        for track in tracks:
            best_idx = -1
            best_iou = 0.0
            for idx, det in enumerate(detections):
                if idx in used:
                    continue
                iou_val = _iou(track.bbox, det.bbox)
                if iou_val > best_iou:
                    best_iou = iou_val
                    best_idx = idx
            if best_idx >= 0 and best_iou >= self.iou_thresh:
                track.update(detections[best_idx], ts, move_threshold_px)
                used.add(best_idx)
            else:
                track.misses += 1

        for idx, det in enumerate(detections):
            if idx in used:
                continue
            track = Track(self.next_id, det, ts)
            self.tracks[self.next_id] = track
            self.next_id += 1

        # prune lost tracks
        to_del = [tid for tid, tr in self.tracks.items() if tr.misses > self.max_misses]
        for tid in to_del:
            self.tracks.pop(tid, None)

        return list(self.tracks.values())


class ExternalIdTracker:
    """Track state manager for detector outputs that already contain track ids."""

    def __init__(self, persist_seconds: float, iou_thresh: float, max_misses: int) -> None:
        self.persist_seconds = max(0.5, float(persist_seconds))
        self.tracks: Dict[int, Track] = {}
        # Fallback path when external tracker ids are unavailable at runtime.
        self.simple_fallback = SimpleTracker(iou_thresh, max_misses)

    def update(self, detections: List[Detection], ts: float, move_threshold_px: float) -> List[Track]:
        use_fallback = any(det.track_id is None for det in detections)
        if use_fallback:
            return self.simple_fallback.update(detections, ts, move_threshold_px)

        seen: set[int] = set()
        for det in detections:
            if det.track_id is None:
                continue
            tid = int(det.track_id)
            track = self.tracks.get(tid)
            if track is None:
                track = Track(tid, det, ts)
                self.tracks[tid] = track
            else:
                track.update(det, ts, move_threshold_px)
            seen.add(tid)

        to_del = []
        for tid, tr in self.tracks.items():
            if tid in seen:
                continue
            tr.misses += 1
            if ts - tr.last_ts > self.persist_seconds:
                to_del.append(tid)
        for tid in to_del:
            self.tracks.pop(tid, None)

        if self.tracks:
            # External ids are stable again; reset fallback state to avoid stale tracks.
            self.simple_fallback.tracks.clear()
            self.simple_fallback.next_id = 1
        return list(self.tracks.values())


def _log(msg: str) -> None:
    print(time.strftime("[%H:%M:%S] "), msg)


def _build_tracker():
    if TRACKER_BACKEND == "simple_iou":
        return SimpleTracker(TRACK_IOU, TRACK_MAX_MISSES)
    return ExternalIdTracker(TRACK_PERSIST_SECONDS, TRACK_IOU, TRACK_MAX_MISSES)


def _track_runtime_warning_once(msg: str) -> None:
    global _TRACK_RUNTIME_WARNED
    if _TRACK_RUNTIME_WARNED:
        return
    _TRACK_RUNTIME_WARNED = True
    _log(msg)


def _reset_track_runtime_warning() -> None:
    global _TRACK_RUNTIME_WARNED
    _TRACK_RUNTIME_WARNED = False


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


def _maybe_refresh_worker_config(now: float, devices: Optional[List[DeviceConfig]] = None) -> bool:
    global PROCESS_EVERY_SECONDS
    global CONF_THRES
    global IMG_SIZE
    global MAX_DET
    global SPEED_LIMIT_KMH
    global SPEED_DISTANCE_M
    global SPEED_COOLDOWN_SECONDS
    global PARKING_SECONDS
    global PARKING_MOVE_PX
    global PARKING_COOLDOWN_SECONDS
    global TRACK_IOU
    global TRACK_MAX_MISSES
    global TRACKER_BACKEND
    global TRACK_PERSIST_SECONDS
    global SAHI_ENABLED
    global SAHI_SLICE_HEIGHT
    global SAHI_SLICE_WIDTH
    global SAHI_OVERLAP_HEIGHT_RATIO
    global SAHI_OVERLAP_WIDTH_RATIO
    global IMAGE_ENHANCE
    global _LAST_CONFIG_FETCH

    if not WORKER_CONFIG_ENABLED or not WORKER_CONFIG_URL:
        return False
    if now - _LAST_CONFIG_FETCH < WORKER_CONFIG_EVERY:
        return False
    _LAST_CONFIG_FETCH = now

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
    tracker_changed = False
    sahi_changed = False

    new_process = _as_float(payload.get("process_every_seconds"), PROCESS_EVERY_SECONDS)
    if new_process != PROCESS_EVERY_SECONDS:
        PROCESS_EVERY_SECONDS = max(0.1, min(30.0, new_process))
        changed.append(f"process={PROCESS_EVERY_SECONDS:.2f}s")

    new_conf = _as_float(payload.get("traffic_conf"), CONF_THRES)
    if new_conf != CONF_THRES:
        CONF_THRES = max(0.01, min(0.99, new_conf))
        changed.append(f"conf={CONF_THRES:.2f}")

    new_imgsz = _as_int(payload.get("traffic_imgsz"), IMG_SIZE)
    if new_imgsz != IMG_SIZE:
        IMG_SIZE = max(320, min(1600, new_imgsz))
        changed.append(f"imgsz={IMG_SIZE}")

    new_max_det = _as_int(payload.get("max_det"), MAX_DET)
    if new_max_det != MAX_DET:
        MAX_DET = max(1, min(300, new_max_det))
        changed.append(f"max_det={MAX_DET}")

    new_speed_limit = _as_float(payload.get("speed_limit_kmh"), SPEED_LIMIT_KMH)
    if new_speed_limit != SPEED_LIMIT_KMH:
        SPEED_LIMIT_KMH = max(1.0, min(200.0, new_speed_limit))
        if devices:
            for dev in devices:
                dev.speed_limit_kmh = SPEED_LIMIT_KMH
        changed.append(f"speed_limit={SPEED_LIMIT_KMH:.1f}")

    new_speed_distance = _as_float(payload.get("speed_distance_m"), SPEED_DISTANCE_M)
    if new_speed_distance != SPEED_DISTANCE_M:
        SPEED_DISTANCE_M = max(0.5, min(200.0, new_speed_distance))
        if devices:
            for dev in devices:
                dev.speed_distance_m = SPEED_DISTANCE_M
        changed.append(f"speed_dist={SPEED_DISTANCE_M:.1f}")

    new_speed_cd = _as_float(payload.get("speed_cooldown_seconds"), SPEED_COOLDOWN_SECONDS)
    if new_speed_cd != SPEED_COOLDOWN_SECONDS:
        SPEED_COOLDOWN_SECONDS = max(1.0, min(600.0, new_speed_cd))
        changed.append(f"speed_cd={SPEED_COOLDOWN_SECONDS:.0f}s")

    new_parking = _as_float(payload.get("parking_seconds"), PARKING_SECONDS)
    if new_parking != PARKING_SECONDS:
        PARKING_SECONDS = max(3.0, min(3600.0, new_parking))
        changed.append(f"parking={PARKING_SECONDS:.0f}s")

    new_move = _as_float(payload.get("parking_move_px"), PARKING_MOVE_PX)
    if new_move != PARKING_MOVE_PX:
        PARKING_MOVE_PX = max(1.0, min(200.0, new_move))
        changed.append(f"move_px={PARKING_MOVE_PX:.1f}")

    new_parking_cd = _as_float(payload.get("parking_cooldown_seconds"), PARKING_COOLDOWN_SECONDS)
    if new_parking_cd != PARKING_COOLDOWN_SECONDS:
        PARKING_COOLDOWN_SECONDS = max(1.0, min(600.0, new_parking_cd))
        changed.append(f"parking_cd={PARKING_COOLDOWN_SECONDS:.0f}s")

    new_iou = _as_float(payload.get("track_iou"), TRACK_IOU)
    if new_iou != TRACK_IOU:
        TRACK_IOU = max(0.05, min(0.95, new_iou))
        tracker_changed = True
        changed.append(f"track_iou={TRACK_IOU:.2f}")

    new_misses = _as_int(payload.get("track_max_misses"), TRACK_MAX_MISSES)
    if new_misses != TRACK_MAX_MISSES:
        TRACK_MAX_MISSES = max(1, min(60, new_misses))
        tracker_changed = True
        changed.append(f"track_miss={TRACK_MAX_MISSES}")

    new_backend = str(payload.get("tracker_backend") or TRACKER_BACKEND).strip().lower()
    if new_backend not in {"simple_iou", "bytetrack", "botsort"}:
        new_backend = TRACKER_BACKEND
    if new_backend != TRACKER_BACKEND:
        TRACKER_BACKEND = new_backend
        tracker_changed = True
        changed.append(f"tracker={TRACKER_BACKEND}")

    new_persist = _as_float(payload.get("track_persist_seconds"), TRACK_PERSIST_SECONDS)
    if new_persist != TRACK_PERSIST_SECONDS:
        TRACK_PERSIST_SECONDS = max(0.5, min(30.0, new_persist))
        tracker_changed = True
        changed.append(f"track_persist={TRACK_PERSIST_SECONDS:.1f}s")

    new_sahi_enabled = _as_bool(payload.get("sahi_enabled"), SAHI_ENABLED)
    if new_sahi_enabled != SAHI_ENABLED:
        SAHI_ENABLED = new_sahi_enabled
        sahi_changed = True
        changed.append(f"sahi={SAHI_ENABLED}")

    new_slice_h = _as_int(payload.get("sahi_slice_height"), SAHI_SLICE_HEIGHT)
    if new_slice_h != SAHI_SLICE_HEIGHT:
        SAHI_SLICE_HEIGHT = max(160, min(1600, new_slice_h))
        sahi_changed = True
        changed.append(f"sahi_h={SAHI_SLICE_HEIGHT}")

    new_slice_w = _as_int(payload.get("sahi_slice_width"), SAHI_SLICE_WIDTH)
    if new_slice_w != SAHI_SLICE_WIDTH:
        SAHI_SLICE_WIDTH = max(160, min(1600, new_slice_w))
        sahi_changed = True
        changed.append(f"sahi_w={SAHI_SLICE_WIDTH}")

    new_ov_h = _as_float(payload.get("sahi_overlap_height_ratio"), SAHI_OVERLAP_HEIGHT_RATIO)
    if new_ov_h != SAHI_OVERLAP_HEIGHT_RATIO:
        SAHI_OVERLAP_HEIGHT_RATIO = max(0.05, min(0.6, new_ov_h))
        sahi_changed = True
        changed.append(f"sahi_ovh={SAHI_OVERLAP_HEIGHT_RATIO:.2f}")

    new_ov_w = _as_float(payload.get("sahi_overlap_width_ratio"), SAHI_OVERLAP_WIDTH_RATIO)
    if new_ov_w != SAHI_OVERLAP_WIDTH_RATIO:
        SAHI_OVERLAP_WIDTH_RATIO = max(0.05, min(0.6, new_ov_w))
        sahi_changed = True
        changed.append(f"sahi_ovw={SAHI_OVERLAP_WIDTH_RATIO:.2f}")

    new_enhance = _as_bool(payload.get("image_enhance"), IMAGE_ENHANCE)
    if new_enhance != IMAGE_ENHANCE:
        IMAGE_ENHANCE = new_enhance
        changed.append(f"enhance={IMAGE_ENHANCE}")

    if changed:
        _log("Worker config updated: " + ", ".join(changed))
    if tracker_changed:
        _reset_track_runtime_warning()
    if sahi_changed:
        _reset_sahi_runtime_warning()

    return tracker_changed or sahi_changed


def _parse_line(value, fallback: Tuple[float, float, float, float]) -> Tuple[float, float, float, float]:
    if value is None:
        return fallback
    if isinstance(value, str):
        parts = [p.strip() for p in value.split(",") if p.strip()]
        if len(parts) == 4:
            return tuple(float(x) for x in parts)  # type: ignore[return-value]
    if isinstance(value, (list, tuple)):
        if len(value) == 4:
            return tuple(float(x) for x in value)  # type: ignore[return-value]
        if len(value) == 2 and all(isinstance(v, (list, tuple)) and len(v) == 2 for v in value):
            return (
                float(value[0][0]),
                float(value[0][1]),
                float(value[1][0]),
                float(value[1][1]),
            )
    return fallback


def _parse_zones(value) -> List[Tuple[float, float, float, float]]:
    zones: List[Tuple[float, float, float, float]] = []
    if not value:
        return zones
    if isinstance(value, str):
        for chunk in value.split(";"):
            parts = [p.strip() for p in chunk.split(",") if p.strip()]
            if len(parts) == 4:
                zones.append(tuple(float(x) for x in parts))  # type: ignore[arg-type]
        return zones
    if isinstance(value, (list, tuple)):
        for item in value:
            if isinstance(item, (list, tuple)) and len(item) == 4:
                zones.append(tuple(float(x) for x in item))  # type: ignore[arg-type]
    return zones


def _load_devices() -> List[DeviceConfig]:
    devices: List[DeviceConfig] = []
    fallback_flow = _parse_line(FLOW_LINE, (0.1, 0.6, 0.9, 0.6))
    fallback_a = _parse_line(SPEED_LINE_A, (0.2, 0.45, 0.8, 0.45))
    fallback_b = _parse_line(SPEED_LINE_B, (0.2, 0.65, 0.8, 0.65))
    fallback_zones = _parse_zones(PARKING_ZONES)

    if DEVICES_FILE and os.path.exists(DEVICES_FILE):
        try:
            with open(DEVICES_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            for item in data or []:
                if not item:
                    continue
                device_id = str(item.get("device_id") or "").strip()
                capture_url = str(item.get("capture_url") or "").strip()
                if not device_id or not capture_url:
                    continue
                devices.append(
                    DeviceConfig(
                        device_id=device_id,
                        capture_url=capture_url,
                        flow_line=_parse_line(item.get("flow_line"), fallback_flow),
                        speed_line_a=_parse_line(item.get("speed_line_a"), fallback_a),
                        speed_line_b=_parse_line(item.get("speed_line_b"), fallback_b),
                        speed_distance_m=float(item.get("speed_distance_m") or SPEED_DISTANCE_M),
                        speed_limit_kmh=float(item.get("speed_limit_kmh") or SPEED_LIMIT_KMH),
                        parking_zones=_parse_zones(item.get("parking_zones")) or fallback_zones,
                    )
                )
        except Exception as exc:
            _log(f"Failed to load devices file: {exc}")

    if not devices:
        devices.append(
            DeviceConfig(
                device_id=DEFAULT_DEVICE_ID,
                capture_url=DEFAULT_CAPTURE_URL,
                flow_line=fallback_flow,
                speed_line_a=fallback_a,
                speed_line_b=fallback_b,
                speed_distance_m=SPEED_DISTANCE_M,
                speed_limit_kmh=SPEED_LIMIT_KMH,
                parking_zones=fallback_zones,
            )
        )
    return devices


def _load_model() -> "YOLO | None":
    global ACTIVE_MODEL_SOURCE
    if YOLO is None:
        _log("Ultralytics YOLO not installed. pip install ultralytics")
        return None
    candidates = resolve_model_path(MODEL_PATH, MODEL_FALLBACKS, allow_basename_download=True)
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
        except Exception as exc:  # pragma: no cover
            last_exc = exc
            _log(f"Failed to load model {cand}: {exc}")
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

    model_source = ACTIVE_MODEL_SOURCE or MODEL_PATH
    if not model_source:
        _SAHI_DISABLED_REASON = "missing_model"
        return

    try:
        _SAHI_MODEL = AutoDetectionModel.from_pretrained(
            model_type="ultralytics",
            model_path=model_source,
            confidence_threshold=CONF_THRES,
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


def _decode_jpeg(jpg_bytes: bytes) -> Optional["np.ndarray"]:
    data = np.frombuffer(jpg_bytes, dtype=np.uint8)
    return cv2.imdecode(data, cv2.IMREAD_COLOR)


def _as_list(value) -> List:
    if value is None:
        return []
    if hasattr(value, "tolist"):
        try:
            return list(value.tolist())
        except Exception:
            pass
    if isinstance(value, list):
        return value
    try:
        return list(value)
    except Exception:
        return []


def _resolve_label(names, cls_id: int) -> str:
    if isinstance(names, dict):
        return str(names.get(cls_id, cls_id))
    if isinstance(names, list) and 0 <= cls_id < len(names):
        return str(names[cls_id])
    return str(cls_id)


def _extract_vehicle_detections(result, with_track_id: bool) -> List[Detection]:
    boxes = getattr(result, "boxes", None)
    if boxes is None:
        return []
    names = getattr(result, "names", {}) or {}
    cls_vals = _as_list(getattr(boxes, "cls", None))
    conf_vals = _as_list(getattr(boxes, "conf", None))
    xyxy_vals = _as_list(getattr(boxes, "xyxy", None))
    id_vals = _as_list(getattr(boxes, "id", None)) if with_track_id else []
    count = min(len(cls_vals), len(conf_vals), len(xyxy_vals))

    output: List[Detection] = []
    for idx in range(count):
        try:
            cls_id = int(float(cls_vals[idx]))
        except (TypeError, ValueError):
            continue
        label = _resolve_label(names, cls_id)
        if label not in VEHICLE_LABELS:
            continue
        try:
            x1, y1, x2, y2 = map(int, xyxy_vals[idx])
        except Exception:
            continue
        track_id = None
        if with_track_id and idx < len(id_vals):
            try:
                raw_id = id_vals[idx]
                if raw_id is not None:
                    track_id = int(float(raw_id))
            except (TypeError, ValueError):
                track_id = None
        output.append(
            Detection(
                bbox=(x1, y1, x2, y2),
                conf=float(conf_vals[idx]),
                label=label,
                track_id=track_id,
            )
        )
    return output


def _extract_vehicle_detections_from_sahi(prediction_result) -> List[Detection]:
    output: List[Detection] = []
    object_predictions = getattr(prediction_result, "object_prediction_list", None) or []
    for obj in object_predictions:
        try:
            label = str(getattr(getattr(obj, "category", None), "name", "") or "").strip()
            if label not in VEHICLE_LABELS:
                continue
            score_val = getattr(getattr(obj, "score", None), "value", None)
            conf = float(score_val if score_val is not None else 0.0)
            bbox_obj = getattr(obj, "bbox", None)
            if bbox_obj is None:
                continue
            xyxy = bbox_obj.to_xyxy()
            if not xyxy or len(xyxy) != 4:
                continue
            x1, y1, x2, y2 = [int(v) for v in xyxy]
            output.append(
                Detection(
                    bbox=(x1, y1, x2, y2),
                    conf=conf,
                    label=label,
                    track_id=None,
                )
            )
        except Exception:
            continue
    return output


def _detect_vehicles_simple(model: "YOLO", image: "np.ndarray") -> List[Detection]:
    results = model.predict(
        source=image,
        conf=CONF_THRES,
        imgsz=IMG_SIZE,
        verbose=False,
        max_det=MAX_DET,
    )
    if not results:
        return []
    return _extract_vehicle_detections(results[0], with_track_id=False)


def _detect_vehicles_sahi(image: "np.ndarray") -> List[Detection]:
    if _SAHI_MODEL is None or get_sliced_prediction is None:
        return []

    # Keep SAHI threshold synced with runtime config.
    if hasattr(_SAHI_MODEL, "confidence_threshold"):
        try:
            _SAHI_MODEL.confidence_threshold = float(CONF_THRES)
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
    return _extract_vehicle_detections_from_sahi(result)


def _detect_vehicles_tracked(model: "YOLO", image: "np.ndarray") -> List[Detection]:
    tracker_cfg = TRACKER_CONFIG_FILES.get(TRACKER_BACKEND, "bytetrack.yaml")
    results = model.track(
        source=image,
        conf=CONF_THRES,
        imgsz=IMG_SIZE,
        verbose=False,
        max_det=MAX_DET,
        persist=True,
        tracker=tracker_cfg,
    )
    if not results:
        return []
    return _extract_vehicle_detections(results[0], with_track_id=True)


def _detect_vehicles(model: "YOLO", image: "np.ndarray") -> List[Detection]:
    if _sahi_runtime_enabled():
        try:
            detections = _detect_vehicles_sahi(image)
            _reset_sahi_runtime_warning()
            return detections
        except Exception as exc:
            _sahi_runtime_warning_once(
                f"SAHI sliced detection failed ({exc}); fallback to full-frame detection."
            )

    if TRACKER_BACKEND == "simple_iou":
        _reset_track_runtime_warning()
        return _detect_vehicles_simple(model, image)

    try:
        detections = _detect_vehicles_tracked(model, image)
        if detections and any(det.track_id is None for det in detections):
            _track_runtime_warning_once(
                f"Tracker backend '{TRACKER_BACKEND}' missing track IDs, fallback to IoU tracking."
            )
        else:
            _reset_track_runtime_warning()
        return detections
    except Exception as exc:
        _track_runtime_warning_once(
            f"Tracker backend '{TRACKER_BACKEND}' failed ({exc}); fallback to simple detection."
        )
        return _detect_vehicles_simple(model, image)


def _center(bbox: Tuple[int, int, int, int]) -> Tuple[int, int]:
    x1, y1, x2, y2 = bbox
    return (int((x1 + x2) / 2), int((y1 + y2) / 2))


def _iou(a: Tuple[int, int, int, int], b: Tuple[int, int, int, int]) -> float:
    xA = max(a[0], b[0])
    yA = max(a[1], b[1])
    xB = min(a[2], b[2])
    yB = min(a[3], b[3])
    inter_w = max(0, xB - xA)
    inter_h = max(0, yB - yA)
    inter = inter_w * inter_h
    if inter <= 0:
        return 0.0
    area_a = max(0, a[2] - a[0]) * max(0, a[3] - a[1])
    area_b = max(0, b[2] - b[0]) * max(0, b[3] - b[1])
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def _line_side(line: Tuple[int, int, int, int], pt: Tuple[int, int]) -> int:
    x1, y1, x2, y2 = line
    val = (x2 - x1) * (pt[1] - y1) - (y2 - y1) * (pt[0] - x1)
    if val > 0:
        return 1
    if val < 0:
        return -1
    return 0


def _line_crossed(line: Tuple[int, int, int, int], prev: Optional[Tuple[int, int]], cur: Tuple[int, int]) -> bool:
    if not prev:
        return False
    a = _line_side(line, prev)
    b = _line_side(line, cur)
    return a != 0 and b != 0 and a != b


def _scale_line(line: Tuple[float, float, float, float], w: int, h: int) -> Tuple[int, int, int, int]:
    x1, y1, x2, y2 = line
    if 0 <= x1 <= 1 and 0 <= x2 <= 1 and 0 <= y1 <= 1 and 0 <= y2 <= 1:
        return (int(x1 * w), int(y1 * h), int(x2 * w), int(y2 * h))
    return (int(x1), int(y1), int(x2), int(y2))


def _scale_zone(zone: Tuple[float, float, float, float], w: int, h: int) -> Tuple[int, int, int, int]:
    x1, y1, x2, y2 = zone
    if 0 <= x1 <= 1 and 0 <= x2 <= 1 and 0 <= y1 <= 1 and 0 <= y2 <= 1:
        return (int(x1 * w), int(y1 * h), int(x2 * w), int(y2 * h))
    return (int(x1), int(y1), int(x2), int(y2))


def _inside(zone: Tuple[int, int, int, int], pt: Tuple[int, int]) -> bool:
    x1, y1, x2, y2 = zone
    return x1 <= pt[0] <= x2 and y1 <= pt[1] <= y2


def _line_midpoint(line: Tuple[int, int, int, int]) -> Tuple[float, float]:
    x1, y1, x2, y2 = line
    return ((x1 + x2) / 2.0, (y1 + y2) / 2.0)


def _estimate_track_speed_kmh(
    track: Track,
    dev: DeviceConfig,
    speed_line_a: Tuple[int, int, int, int],
    speed_line_b: Tuple[int, int, int, int],
) -> Optional[float]:
    if not track.prev_center or track.prev_ts is None:
        return None
    dt = track.last_ts - track.prev_ts
    if dt <= 0:
        return None
    dx = float(track.center[0] - track.prev_center[0])
    dy = float(track.center[1] - track.prev_center[1])
    move_px = (dx * dx + dy * dy) ** 0.5
    if move_px <= 0.5:
        return None

    ax, ay = _line_midpoint(speed_line_a)
    bx, by = _line_midpoint(speed_line_b)
    ref_px = ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5
    if ref_px <= 1:
        return None
    meters_per_px = float(dev.speed_distance_m) / float(ref_px)
    speed_kmh = move_px / float(dt) * meters_per_px * 3.6
    if speed_kmh < 0.5:
        return None
    return round(min(speed_kmh, 180.0), 2)


def _report_event(
    device_id: str,
    event_type: str,
    label: str,
    conf: float,
    snapshot_jpg: Optional[bytes],
    extra: Optional[Dict[str, object]] = None,
    level: Optional[int] = None,
) -> None:
    payload: Dict[str, object] = {
        "device_id": device_id,
        "event_type": event_type,
        "confidence": round(conf, 3),
        "object_label": label,
        "object_confidence": round(conf, 3),
        "extra": extra or {},
    }
    if level is not None:
        payload["level"] = int(level)
    if SEND_SNAPSHOT and snapshot_jpg:
        payload["snapshot_base64"] = base64.b64encode(snapshot_jpg).decode("utf-8")
    headers = {"X-Api-Token": INGEST_TOKEN} if INGEST_TOKEN else None
    try:
        resp = requests.post(API_URL, json=payload, timeout=5, headers=headers)
        if resp.status_code >= 300:
            _log(f"{event_type} report failed: {resp.status_code} {resp.text[:200]}")
        else:
            _log(f"{event_type} reported: {label}")
    except Exception as exc:
        _log(f"{event_type} report error: {exc}")


def main() -> None:
    model = _load_model()
    if model is None:
        _log("Missing model. Exit.")
        return
    _load_sahi_model()

    devices = _load_devices()
    _log("Devices: " + ", ".join([d.device_id for d in devices]))
    _log(
        f"Model profile={MODEL_PROFILE_NAME}, source={ACTIVE_MODEL_SOURCE or MODEL_PATH}, "
        f"enhance={IMAGE_ENHANCE}, pipeline={IMAGE_PIPELINE}, "
        f"tracker={TRACKER_BACKEND}, track_persist={TRACK_PERSIST_SECONDS:.1f}s, "
        f"sahi={_sahi_runtime_enabled()}"
    )
    if _sahi_runtime_enabled():
        _log(
            "SAHI sliced inference enabled: "
            f"{SAHI_SLICE_WIDTH}x{SAHI_SLICE_HEIGHT}, "
            f"overlap={SAHI_OVERLAP_WIDTH_RATIO:.2f}/{SAHI_OVERLAP_HEIGHT_RATIO:.2f}"
        )
    elif _SAHI_DISABLED_REASON:
        _log(f"SAHI disabled: {_SAHI_DISABLED_REASON}")
    for dev in devices:
        _log(f"Capture URL [{dev.device_id}]: {dev.capture_url}")

    trackers = {d.device_id: _build_tracker() for d in devices}
    last_process: Dict[str, float] = {d.device_id: 0.0 for d in devices}

    while True:
        loop_now = time.time()
        if _maybe_refresh_worker_config(loop_now, devices):
            trackers = {d.device_id: _build_tracker() for d in devices}
            _load_sahi_model()
            _log(
                "Trackers reset for updated tracking parameters "
                f"(backend={TRACKER_BACKEND}, persist={TRACK_PERSIST_SECONDS:.1f}s, "
                f"sahi={_sahi_runtime_enabled()})."
            )

        for dev in devices:
            now = time.time()
            if now - last_process[dev.device_id] < PROCESS_EVERY_SECONDS:
                continue
            last_process[dev.device_id] = now

            jpg = _capture_frame(dev.capture_url)
            if not jpg:
                _log(f"[{dev.device_id}] Capture failed, retrying...")
                continue

            img = _decode_jpeg(jpg)
            if img is None:
                continue
            h, w = img.shape[:2]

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
                "cnn_model": os.path.basename(ACTIVE_MODEL_SOURCE or MODEL_PATH),
                "cnn_profile": MODEL_PROFILE_NAME,
                "image_enhance": IMAGE_ENHANCE,
                "tracker_backend": TRACKER_BACKEND,
                "track_persist_seconds": round(float(TRACK_PERSIST_SECONDS), 2),
                "sahi_enabled": _sahi_runtime_enabled(),
                "sahi_slice_height": int(SAHI_SLICE_HEIGHT),
                "sahi_slice_width": int(SAHI_SLICE_WIDTH),
                "sahi_overlap_height_ratio": round(float(SAHI_OVERLAP_HEIGHT_RATIO), 3),
                "sahi_overlap_width_ratio": round(float(SAHI_OVERLAP_WIDTH_RATIO), 3),
                "sahi_disabled_reason": _SAHI_DISABLED_REASON,
            }

            flow_line = _scale_line(dev.flow_line, w, h)
            speed_line_a = _scale_line(dev.speed_line_a, w, h)
            speed_line_b = _scale_line(dev.speed_line_b, w, h)
            parking_zones = [_scale_zone(z, w, h) for z in dev.parking_zones]

            detections = _detect_vehicles(model, model_img)
            track_list = trackers[dev.device_id].update(detections, now, PARKING_MOVE_PX)

            for tr in track_list:
                if tr.prev_center is None:
                    continue

                label_text = f"{tr.label}#{tr.id}"

                # Flow count
                if _line_crossed(flow_line, tr.prev_center, tr.center):
                    if now - tr.flow_last_report >= 1.0:
                        tr.flow_last_report = now
                        speed_est_kmh = _estimate_track_speed_kmh(
                            tr,
                            dev,
                            speed_line_a,
                            speed_line_b,
                        )
                        flow_extra = {
                            **vision_extra,
                            "track_id": tr.id,
                            "direction": "cross",
                        }
                        if speed_est_kmh is not None:
                            flow_extra["speed_kmh_est"] = speed_est_kmh
                        _report_event(
                            dev.device_id,
                            "flow",
                            label_text,
                            tr.conf,
                            jpg,
                            extra=flow_extra,
                        )

                # Speed estimation
                if _line_crossed(speed_line_a, tr.prev_center, tr.center):
                    tr.speed_time_a = now
                if _line_crossed(speed_line_b, tr.prev_center, tr.center):
                    tr.speed_time_b = now

                if (
                    tr.speed_time_a
                    and tr.speed_time_b
                    and now - tr.speed_last_report >= SPEED_COOLDOWN_SECONDS
                ):
                    dt = abs(tr.speed_time_b - tr.speed_time_a)
                    if 0.2 <= dt <= SPEED_MAX_SECONDS:
                        speed_kmh = (dev.speed_distance_m / dt) * 3.6
                        over = speed_kmh >= dev.speed_limit_kmh
                        tr.speed_last_report = now
                        tr.speed_time_a = None
                        tr.speed_time_b = None
                        snapshot = jpg if over else None
                        _report_event(
                            dev.device_id,
                            "speed",
                            label_text,
                            tr.conf,
                            snapshot,
                            extra={
                                **vision_extra,
                                "track_id": tr.id,
                                "speed_kmh": round(speed_kmh, 2),
                                "speed_limit_kmh": dev.speed_limit_kmh,
                                "over_speed": over,
                                "distance_m": dev.speed_distance_m,
                            },
                            level=3 if over else 1,
                        )

                # Parking detection
                in_zone = any(_inside(zone, tr.center) for zone in parking_zones)
                if in_zone:
                    if now - tr.last_move_ts >= PARKING_SECONDS:
                        if now - tr.parking_last_report >= PARKING_COOLDOWN_SECONDS:
                            tr.parking_last_report = now
                            _report_event(
                                dev.device_id,
                                "parking",
                                label_text,
                                tr.conf,
                                jpg,
                                extra={
                                    **vision_extra,
                                    "track_id": tr.id,
                                    "duration_s": int(now - tr.last_move_ts),
                                },
                            )

        time.sleep(0.05)


if __name__ == "__main__":
    main()
