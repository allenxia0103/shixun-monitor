"""
Personnel worker - face events, entry/exit counting, and fall detection (CPU-friendly).

Requirements (install on your PC):
  pip install ultralytics opencv-python requests numpy

Optional (for real face recognition):
  pip install face_recognition

Notes:
  - Uses a general YOLO model for person detection.
  - Face recognition is optional; if unavailable, falls back to face detection only.
  - Entry/exit uses a virtual line crossing.
  - Fall detection is heuristic based on person box aspect ratio.
"""
from __future__ import annotations

import base64
import json
import os
import time
import shutil
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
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
    # Recover malformed values like "http://:9102/capture".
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

try:
    import face_recognition
except Exception:  # pragma: no cover
    face_recognition = None


# ======================
# Config (edit here / env)
# ======================
API_URL = os.getenv("PERSONNEL_API_URL", "http://127.0.0.1:8000/api/event/")
INGEST_TOKEN = (
    os.getenv("EVENT_INGEST_TOKEN")
    or os.getenv("INGEST_API_TOKEN")
    or os.getenv("INGEST_TOKEN")
    or ""
).strip()
PROFILE_TASK = "personnel"
PROFILE_MODEL_PATH = get_profile_value(PROFILE_TASK, "model_path", "models/yolov8n.pt")
MODEL_PATH = os.getenv("PERSONNEL_MODEL_PATH", PROFILE_MODEL_PATH)
PROFILE_FALLBACK = get_profile_value(PROFILE_TASK, "model_fallback", "models/yolov8n.pt")
MODEL_FALLBACKS = [
    os.getenv("PERSONNEL_MODEL_FALLBACK", "").strip() or PROFILE_FALLBACK,
]
_PERSONNEL_INPUT_MODE_RAW = (os.getenv("PERSONNEL_INPUT_MODE") or "").strip().lower()
if _PERSONNEL_INPUT_MODE_RAW in {"capture", "snapshot"}:
    USE_CAPTURE_INPUT = True
elif _PERSONNEL_INPUT_MODE_RAW in {"stream", "mjpeg"}:
    USE_CAPTURE_INPUT = False
else:
    USE_CAPTURE_INPUT = _as_bool(os.getenv("PERSONNEL_USE_CAPTURE"), False)
PERSONNEL_INPUT_MODE = "capture" if USE_CAPTURE_INPUT else "stream"

_DEFAULT_PROCESS_EVERY = "0.10" if not USE_CAPTURE_INPUT else "0.60"
PROCESS_EVERY_SECONDS = max(0.03, min(30.0, float(os.getenv("PERSONNEL_PROCESS_EVERY", _DEFAULT_PROCESS_EVERY))))
LOCAL_VIDEO_PROCESS_EVERY_SECONDS = max(
    0.03,
    min(1.0, _as_float(os.getenv("PERSONNEL_LOCAL_VIDEO_PROCESS_EVERY"), 0.05)),
)
PERSONNEL_STREAM_RECONNECT_SECONDS = max(
    0.2,
    min(30.0, _as_float(os.getenv("PERSONNEL_STREAM_RECONNECT_SECONDS"), 2.0)),
)
PROFILE_CONF = get_profile_value(PROFILE_TASK, "conf", 0.35)
CONF_THRES = _as_float(os.getenv("PERSONNEL_CONF"), PROFILE_CONF)
PROFILE_MAX_DET = get_profile_value(PROFILE_TASK, "max_det", 20)
MAX_DET = _as_int(os.getenv("PERSONNEL_MAX_DET"), PROFILE_MAX_DET)
PROFILE_IMGSZ = get_profile_value(PROFILE_TASK, "imgsz", 640)
IMG_SIZE = _as_int(os.getenv("PERSONNEL_IMGSZ"), PROFILE_IMGSZ)
PROFILE_ENHANCE = bool(get_profile_value(PROFILE_TASK, "enhance", True))
IMAGE_ENHANCE = _as_bool(os.getenv("PERSONNEL_IMAGE_ENHANCE"), PROFILE_ENHANCE)
IMAGE_PIPELINE = os.getenv("PERSONNEL_IMAGE_PIPELINE", "gamma,clahe,denoise,sharpen")
_PIPELINE_STEPS = {s.strip().lower() for s in IMAGE_PIPELINE.split(",") if s.strip()}
ENHANCE_AUTO_GAMMA = "gamma" in _PIPELINE_STEPS
ENHANCE_CLAHE = "clahe" in _PIPELINE_STEPS
ENHANCE_DENOISE = "denoise" in _PIPELINE_STEPS
ENHANCE_SHARPEN = "sharpen" in _PIPELINE_STEPS
MODEL_PROFILE_NAME = (os.getenv("MODEL_PROFILE", "") or "").strip() or "default"

FALL_MODE = os.getenv("FALL_MODE", "heuristic").strip().lower()
if FALL_MODE not in ("heuristic", "pose"):
    FALL_MODE = "heuristic"

PROFILE_POSE_TASK = "pose"
PROFILE_POSE_PATH = get_profile_value(PROFILE_POSE_TASK, "model_path", "models/yolov8n-pose.pt")
POSE_MODEL_PATH = os.getenv("POSE_MODEL_PATH", PROFILE_POSE_PATH)
PROFILE_POSE_FALLBACK = get_profile_value(PROFILE_POSE_TASK, "model_fallback", "models/yolov8n-pose.pt")
POSE_MODEL_FALLBACKS = [
    os.getenv("POSE_MODEL_FALLBACK", "").strip() or PROFILE_POSE_FALLBACK,
]
PROFILE_POSE_CONF = get_profile_value(PROFILE_POSE_TASK, "conf", 0.35)
POSE_CONF = _as_float(os.getenv("POSE_CONF"), PROFILE_POSE_CONF)
PROFILE_POSE_MAX_DET = get_profile_value(PROFILE_POSE_TASK, "max_det", 20)
POSE_MAX_DET = _as_int(os.getenv("POSE_MAX_DET"), PROFILE_POSE_MAX_DET)
PROFILE_POSE_IMGSZ = get_profile_value(PROFILE_POSE_TASK, "imgsz", 640)
POSE_IMGSZ = _as_int(os.getenv("POSE_IMGSZ"), PROFILE_POSE_IMGSZ)
POSE_MIN_KPTS = _as_int(os.getenv("POSE_MIN_KPTS"), 5)

ENTRY_LINE = os.getenv("ENTRY_LINE", "0.5,0.1,0.5,0.9")
ENTRY_SIDE = os.getenv("ENTRY_SIDE", "positive")  # positive | negative
ENTRY_COOLDOWN_SECONDS = float(os.getenv("ENTRY_COOLDOWN", "2"))
INTRUSION_ENABLED = _as_bool(os.getenv("PERSONNEL_INTRUSION_ENABLED"), True)
INTRUSION_POLYGON = os.getenv("PERSONNEL_INTRUSION_POLYGON", "").strip()
INTRUSION_DWELL_FRAMES = _as_int(os.getenv("PERSONNEL_INTRUSION_DWELL_FRAMES"), 6)
INTRUSION_COOLDOWN_SECONDS = _as_float(
    os.getenv("PERSONNEL_INTRUSION_COOLDOWN_SECONDS"), 20.0
)
INTRUSION_MIN_AREA = _as_int(os.getenv("PERSONNEL_INTRUSION_MIN_AREA"), 2500)

FALL_ASPECT_THRESHOLD = float(os.getenv("FALL_ASPECT", "1.2"))
FALL_FRAMES = int(os.getenv("FALL_FRAMES", "3"))
FALL_MIN_AREA = int(os.getenv("FALL_MIN_AREA", "2500"))
FALL_COOLDOWN_SECONDS = float(os.getenv("FALL_COOLDOWN", "30"))

FACE_ENABLED = os.getenv("FACE_ENABLED", "1") == "1"
FACE_FRAME_INTERVAL = float(os.getenv("FACE_FRAME_INTERVAL", "1.5"))
FACE_COOLDOWN_SECONDS = float(os.getenv("FACE_COOLDOWN", "8"))
FACE_DB_DIR = os.getenv("FACE_DB_DIR", "faces")
FACE_MATCH_THRESHOLD = float(os.getenv("FACE_MATCH_THRESHOLD", "0.55"))
FACE_CASCADE_PATH = os.getenv("FACE_CASCADE_PATH", "")

TRACK_IOU = float(os.getenv("PERSONNEL_TRACK_IOU", "0.3"))
TRACK_MAX_MISSES = int(os.getenv("PERSONNEL_TRACK_MAX_MISSES", "5"))
TRACK_MATCH_THRESHOLD = _as_float(os.getenv("PERSONNEL_TRACK_MATCH_THRESHOLD"), 0.32)

PROFILE_REID_ENABLED = bool(get_profile_value(PROFILE_TASK, "reid_enabled", True))
REID_ENABLED = _as_bool(os.getenv("PERSONNEL_REID_ENABLED"), PROFILE_REID_ENABLED)
PROFILE_REID_WEIGHT = _as_float(get_profile_value(PROFILE_TASK, "reid_weight", 0.4), 0.4)
REID_WEIGHT = _as_float(os.getenv("PERSONNEL_REID_WEIGHT"), PROFILE_REID_WEIGHT)

PROFILE_GAIT_ENABLED = bool(get_profile_value(PROFILE_TASK, "gait_enabled", True))
GAIT_ENABLED = _as_bool(os.getenv("PERSONNEL_GAIT_ENABLED"), PROFILE_GAIT_ENABLED)
PROFILE_GAIT_WINDOW = _as_int(get_profile_value(PROFILE_TASK, "gait_window_frames", 90), 90)
GAIT_WINDOW_FRAMES = _as_int(os.getenv("GAIT_WINDOW_FRAMES"), PROFILE_GAIT_WINDOW)
PROFILE_GAIT_MIN = _as_int(get_profile_value(PROFILE_TASK, "gait_min_frames", 24), 24)
GAIT_MIN_FRAMES = _as_int(os.getenv("GAIT_MIN_FRAMES"), PROFILE_GAIT_MIN)
PROFILE_GAIT_WEIGHT = _as_float(get_profile_value(PROFILE_TASK, "gait_weight", 0.35), 0.35)
GAIT_WEIGHT = _as_float(os.getenv("PERSONNEL_GAIT_WEIGHT"), PROFILE_GAIT_WEIGHT)

PROFILE_MOTION_WEIGHT = _as_float(get_profile_value(PROFILE_TASK, "motion_weight", 0.25), 0.25)
MOTION_WEIGHT = _as_float(os.getenv("PERSONNEL_MOTION_WEIGHT"), PROFILE_MOTION_WEIGHT)
PROFILE_FUSION_THRESHOLD = _as_float(get_profile_value(PROFILE_TASK, "fusion_threshold", 0.58), 0.58)
FUSION_THRESHOLD = _as_float(os.getenv("PERSONNEL_FUSION_THRESHOLD"), PROFILE_FUSION_THRESHOLD)

PROFILE_EMA_ALPHA = _as_float(get_profile_value(PROFILE_TASK, "appearance_ema_alpha", 0.3), 0.3)
APPEARANCE_EMA_ALPHA = _as_float(os.getenv("PERSONNEL_APPEARANCE_EMA_ALPHA"), PROFILE_EMA_ALPHA)
PROFILE_IDENTITY_TTL = _as_float(get_profile_value(PROFILE_TASK, "identity_ttl_seconds", 120.0), 120.0)
IDENTITY_TTL_SECONDS = _as_float(os.getenv("PERSONNEL_IDENTITY_TTL_SECONDS"), PROFILE_IDENTITY_TTL)

SEND_SNAPSHOT = os.getenv("PERSONNEL_SEND_SNAPSHOT", "1") == "1"

DEVICES_FILE = os.getenv("PERSONNEL_DEVICES_FILE", "")
DEFAULT_DEVICE_ID = os.getenv("PERSONNEL_DEVICE_ID", os.getenv("DEVICE_ID", "CAM-004"))
ESP32_CAM_IP = os.getenv("ESP32_CAM_IP", "172.22.14.90")
DEFAULT_CAPTURE_URL = os.getenv(
    "PERSONNEL_CAPTURE_URL", os.getenv("CAPTURE_URL", f"http://{ESP32_CAM_IP}:81/capture")
)
DEFAULT_CAPTURE_URL = _normalize_capture_url(
    DEFAULT_CAPTURE_URL, f"http://{ESP32_CAM_IP}:81/capture"
)
DEFAULT_STREAM_URL = _normalize_stream_url(
    os.getenv("PERSONNEL_STREAM_URL", os.getenv("STREAM_URL", _capture_to_stream_url(DEFAULT_CAPTURE_URL))),
    _capture_to_stream_url(DEFAULT_CAPTURE_URL),
)
DEVICE_SYNC_URL = os.getenv("PERSONNEL_DEVICE_SYNC_URL", "http://127.0.0.1:8000/api/devices/")
DEVICE_SYNC_EVERY = max(2.0, min(120.0, _as_float(os.getenv("PERSONNEL_DEVICE_SYNC_EVERY"), 5.0)))
DEVICE_SYNC_TIMEOUT = max(0.5, min(12.0, _as_float(os.getenv("PERSONNEL_DEVICE_SYNC_TIMEOUT"), 2.5)))
DEVICE_SYNC_ENABLED = _as_bool(os.getenv("PERSONNEL_DEVICE_SYNC_ENABLED"), True)

WORKER_CONFIG_URL = os.getenv(
    "PERSONNEL_WORKER_CONFIG_URL",
    "http://127.0.0.1:8000/api/worker-config/?scope=personnel",
)
WORKER_CONFIG_EVERY = _as_float(os.getenv("PERSONNEL_CONFIG_EVERY"), 10.0)
WORKER_CONFIG_TIMEOUT = _as_float(os.getenv("PERSONNEL_CONFIG_TIMEOUT"), 5.0)
WORKER_CONFIG_ENABLED = _as_bool(os.getenv("PERSONNEL_CONFIG_ENABLED"), True)

OVERLAY_ENABLED = _as_bool(os.getenv("PERSONNEL_OVERLAY_ENABLED"), True)
OVERLAY_HOST = str(os.getenv("PERSONNEL_OVERLAY_HOST", "127.0.0.1") or "127.0.0.1").strip() or "127.0.0.1"
OVERLAY_PORT = max(1, min(65535, _as_int(os.getenv("PERSONNEL_OVERLAY_PORT"), 9302)))
OVERLAY_JPEG_QUALITY = max(40, min(95, _as_int(os.getenv("PERSONNEL_OVERLAY_JPEG_QUALITY"), 82)))
OVERLAY_FPS = max(1.0, min(30.0, _as_float(os.getenv("PERSONNEL_OVERLAY_FPS"), 20.0)))

ACTIVE_MODEL_SOURCE = ""
ACTIVE_POSE_MODEL_SOURCE = ""
_LAST_CONFIG_FETCH = 0.0

_OVERLAY_LOCK = threading.Lock()
_LATEST_OVERLAY_JPG: Optional[bytes] = None
_LIVE_STATE: Dict[str, Any] = {
    "updated_at": "",
    "current_count": 0,
    "devices": {},
}
_LOCAL_VIDEO_LOCK = threading.Lock()
_LOCAL_VIDEO_CAPTURES: Dict[str, Dict[str, Any]] = {}


@dataclass
class DeviceConfig:
    device_id: str
    capture_url: str
    entry_line: Tuple[float, float, float, float]
    entry_side: str
    intrusion_polygon: List[Tuple[float, float]]
    stream_url: str = ""


@dataclass
class Detection:
    bbox: Tuple[int, int, int, int]
    conf: float
    label: str
    keypoints: Optional["np.ndarray"] = None
    appearance_embedding: Optional["np.ndarray"] = None


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _l2_normalize(vec: Optional["np.ndarray"]) -> Optional["np.ndarray"]:
    if vec is None:
        return None
    arr = np.asarray(vec, dtype=np.float32).reshape(-1)
    if arr.size == 0:
        return None
    norm = float(np.linalg.norm(arr))
    if norm <= 1e-8:
        return None
    return arr / norm


def _cosine_similarity(a: Optional["np.ndarray"], b: Optional["np.ndarray"]) -> float:
    na = _l2_normalize(a)
    nb = _l2_normalize(b)
    if na is None or nb is None:
        return 0.0
    if na.shape != nb.shape:
        size = min(len(na), len(nb))
        if size <= 0:
            return 0.0
        na = na[:size]
        nb = nb[:size]
    return float(np.dot(na, nb))


def _blend_vectors(
    old_vec: Optional["np.ndarray"], new_vec: Optional["np.ndarray"], alpha: float
) -> Optional["np.ndarray"]:
    if new_vec is None:
        return old_vec
    new_n = _l2_normalize(new_vec)
    if new_n is None:
        return old_vec
    if old_vec is None:
        return new_n
    old_n = _l2_normalize(old_vec)
    if old_n is None:
        return new_n
    size = min(len(old_n), len(new_n))
    if size <= 0:
        return old_n
    old_n = old_n[:size]
    new_n = new_n[:size]
    a = _clamp01(alpha)
    return _l2_normalize((1.0 - a) * old_n + a * new_n)


def _extract_appearance_embedding(
    image: "np.ndarray", bbox: Tuple[int, int, int, int]
) -> Optional["np.ndarray"]:
    if image is None or image.size == 0:
        return None
    h, w = image.shape[:2]
    x1, y1, x2, y2 = bbox
    x1 = max(0, min(w - 1, x1))
    y1 = max(0, min(h - 1, y1))
    x2 = max(0, min(w, x2))
    y2 = max(0, min(h, y2))
    if x2 - x1 < 8 or y2 - y1 < 16:
        return None

    crop = image[y1:y2, x1:x2]
    if crop.size == 0:
        return None

    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    hist_h = cv2.calcHist([hsv], [0], None, [12], [0, 180]).reshape(-1)
    hist_s = cv2.calcHist([hsv], [1], None, [8], [0, 256]).reshape(-1)
    hist_v = cv2.calcHist([hsv], [2], None, [8], [0, 256]).reshape(-1)

    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    gray = cv2.resize(gray, (32, 64), interpolation=cv2.INTER_LINEAR)
    grad_x = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    grad_y = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    mag = cv2.magnitude(grad_x, grad_y)
    mag_max = float(mag.max()) if mag.size else 0.0
    if mag_max <= 1e-6:
        mag_hist = np.zeros(12, dtype=np.float32)
    else:
        mag_hist = np.histogram(mag, bins=12, range=(0.0, mag_max))[0].astype(np.float32)

    vec = np.concatenate(
        [
            hist_h.astype(np.float32),
            hist_s.astype(np.float32),
            hist_v.astype(np.float32),
            mag_hist,
        ]
    )
    return _l2_normalize(vec)


def _point_distance(a: Tuple[int, int], b: Tuple[int, int]) -> float:
    dx = float(a[0] - b[0])
    dy = float(a[1] - b[1])
    return float((dx * dx + dy * dy) ** 0.5)


class Track:
    def __init__(self, track_id: int, det: Detection, ts: float) -> None:
        self.id = track_id
        self.bbox = det.bbox
        self.conf = det.conf
        self.label = det.label
        self.keypoints = det.keypoints
        self.last_ts = ts
        self.prev_center: Optional[Tuple[int, int]] = None
        self.center = _center(det.bbox)
        self.misses = 0
        self.appearance_embedding = _l2_normalize(det.appearance_embedding)
        self.motion_sim = 0.0
        self.appearance_sim = 0.0
        self.gait_sim = 0.0
        self.fused_score = 0.0
        self.score_breakdown: Dict[str, float] = {}
        self.track_score = 0.0
        self.identity_id = ""
        self.last_stride = 0.0
        self.gait_ratios: List[float] = []
        self.gait_strides: List[float] = []
        self.gait_vector: Optional["np.ndarray"] = None
        self.entry_last_report = 0.0
        self.intrusion_frames = 0
        self.intrusion_last_report = 0.0
        self.fall_frames = 0
        self.fall_last_report = 0.0

    def update(self, det: Detection, ts: float) -> None:
        self.misses = 0
        self.prev_center = self.center
        self.bbox = det.bbox
        self.conf = det.conf
        self.label = det.label
        self.keypoints = det.keypoints
        self.center = _center(det.bbox)
        if self.prev_center is not None:
            box_h = max(1.0, float(self.bbox[3] - self.bbox[1]))
            self.last_stride = _point_distance(self.prev_center, self.center) / box_h
        self.appearance_embedding = _blend_vectors(
            self.appearance_embedding, det.appearance_embedding, APPEARANCE_EMA_ALPHA
        )
        self.last_ts = ts


class SimpleTracker:
    def __init__(self, iou_thresh: float, max_misses: int, match_thresh: float) -> None:
        self.iou_thresh = iou_thresh
        self.max_misses = max_misses
        self.match_thresh = max(0.05, min(0.95, float(match_thresh)))
        self.tracks: Dict[int, Track] = {}
        self.next_id = 1

    def _association_score(self, track: Track, det: Detection) -> Tuple[float, float, float, float]:
        iou_val = _iou(track.bbox, det.bbox)
        motion_score = _clamp01(iou_val)

        app_score = 0.0
        has_app = (
            REID_ENABLED
            and track.appearance_embedding is not None
            and det.appearance_embedding is not None
        )
        if has_app:
            app_score = _clamp01((_cosine_similarity(track.appearance_embedding, det.appearance_embedding) + 1.0) / 2.0)

        w_motion = max(0.0, MOTION_WEIGHT)
        w_app = max(0.0, REID_WEIGHT if has_app else 0.0)
        if w_motion + w_app <= 0.0:
            score = motion_score
        else:
            score = (w_motion * motion_score + w_app * app_score) / (w_motion + w_app)
        return score, motion_score, app_score, iou_val

    def update(self, detections: List[Detection], ts: float) -> List[Track]:
        used = set()
        tracks = list(self.tracks.values())
        for track in tracks:
            best_idx = -1
            best_iou = 0.0
            best_score = 0.0
            best_motion = 0.0
            best_app = 0.0
            for idx, det in enumerate(detections):
                if idx in used:
                    continue
                score, motion_score, app_score, iou_val = self._association_score(track, det)
                if score > best_score:
                    best_score = score
                    best_motion = motion_score
                    best_app = app_score
                    best_idx = idx
                    best_iou = iou_val

            can_assign = (
                best_idx >= 0
                and best_score >= self.match_thresh
                and (best_iou >= min(self.iou_thresh, 0.15) or best_app >= 0.75)
            )
            if can_assign:
                track.update(detections[best_idx], ts)
                used.add(best_idx)
                track.track_score = best_score
                track.motion_sim = best_motion
                track.appearance_sim = best_app
            else:
                track.misses += 1
                track.track_score = 0.0
                track.motion_sim = 0.0
                track.appearance_sim = 0.0

        for idx, det in enumerate(detections):
            if idx in used:
                continue
            track = Track(self.next_id, det, ts)
            self.tracks[self.next_id] = track
            self.next_id += 1

        to_del = [tid for tid, tr in self.tracks.items() if tr.misses > self.max_misses]
        for tid in to_del:
            self.tracks.pop(tid, None)
        return list(self.tracks.values())


@dataclass
class IdentityProfile:
    identity_id: str
    appearance_embedding: Optional["np.ndarray"]
    gait_vector: Optional["np.ndarray"]
    last_seen: float
    seen_count: int = 0


class IdentityResolver:
    def __init__(self, ttl_seconds: float, ema_alpha: float, threshold: float) -> None:
        self.ttl_seconds = max(5.0, float(ttl_seconds))
        self.ema_alpha = _clamp01(ema_alpha)
        self.threshold = _clamp01(threshold)
        self._profiles: Dict[str, IdentityProfile] = {}
        self._next_identity = 1

    def _prune(self, now: float) -> None:
        expired = [
            pid
            for pid, profile in self._profiles.items()
            if now - profile.last_seen > self.ttl_seconds
        ]
        for pid in expired:
            self._profiles.pop(pid, None)

    def _score_profile(self, track: Track, profile: IdentityProfile) -> Tuple[float, Dict[str, float]]:
        motion_score = _clamp01(track.track_score if track.track_score > 0 else track.motion_sim)

        appearance_score = 0.0
        has_appearance = (
            REID_ENABLED
            and track.appearance_embedding is not None
            and profile.appearance_embedding is not None
        )
        if has_appearance:
            appearance_score = _clamp01(
                (_cosine_similarity(track.appearance_embedding, profile.appearance_embedding) + 1.0)
                / 2.0
            )

        gait_score = 0.0
        has_gait = (
            GAIT_ENABLED
            and len(track.gait_ratios) >= GAIT_MIN_FRAMES
            and track.gait_vector is not None
            and profile.gait_vector is not None
        )
        if has_gait:
            gait_score = _clamp01((_cosine_similarity(track.gait_vector, profile.gait_vector) + 1.0) / 2.0)

        w_motion = max(0.0, MOTION_WEIGHT)
        w_app = max(0.0, REID_WEIGHT if has_appearance else 0.0)
        w_gait = max(0.0, GAIT_WEIGHT if has_gait else 0.0)
        w_total = w_motion + w_app + w_gait
        fused = motion_score if w_total <= 0.0 else (
            w_motion * motion_score + w_app * appearance_score + w_gait * gait_score
        ) / w_total

        breakdown = {
            "motion_score": round(motion_score, 4),
            "appearance_score": round(appearance_score, 4),
            "gait_score": round(gait_score, 4),
            "motion_weight": round(w_motion, 4),
            "appearance_weight": round(w_app, 4),
            "gait_weight": round(w_gait, 4),
        }
        return _clamp01(fused), breakdown

    def resolve(self, track: Track, now: float) -> None:
        self._prune(now)

        best_profile: Optional[IdentityProfile] = None
        best_score = -1.0
        best_breakdown: Dict[str, float] = {}
        for profile in self._profiles.values():
            score, breakdown = self._score_profile(track, profile)
            if score > best_score:
                best_score = score
                best_profile = profile
                best_breakdown = breakdown

        if best_profile is not None and best_score >= self.threshold:
            profile = best_profile
            identity_id = profile.identity_id
            fused_score = best_score
        else:
            identity_id = f"PID-{self._next_identity:06d}"
            self._next_identity += 1
            profile = IdentityProfile(
                identity_id=identity_id,
                appearance_embedding=None,
                gait_vector=None,
                last_seen=now,
                seen_count=0,
            )
            self._profiles[identity_id] = profile
            fused_score = 0.0
            best_breakdown = {
                "motion_score": round(_clamp01(track.track_score), 4),
                "appearance_score": 0.0,
                "gait_score": 0.0,
                "motion_weight": round(max(0.0, MOTION_WEIGHT), 4),
                "appearance_weight": 0.0,
                "gait_weight": 0.0,
            }

        profile.appearance_embedding = _blend_vectors(
            profile.appearance_embedding, track.appearance_embedding, self.ema_alpha
        )
        if GAIT_ENABLED and track.gait_vector is not None and len(track.gait_ratios) >= GAIT_MIN_FRAMES:
            profile.gait_vector = _blend_vectors(profile.gait_vector, track.gait_vector, self.ema_alpha)
        profile.last_seen = now
        profile.seen_count += 1

        track.identity_id = identity_id
        track.fused_score = _clamp01(fused_score)
        track.appearance_sim = _clamp01(best_breakdown.get("appearance_score", track.appearance_sim))
        track.gait_sim = _clamp01(best_breakdown.get("gait_score", 0.0))
        track.motion_sim = _clamp01(best_breakdown.get("motion_score", track.motion_sim))
        track.score_breakdown = best_breakdown


def _log(msg: str) -> None:
    print(time.strftime("[%H:%M:%S] "), msg)


def _track_display_id(track: Track) -> str:
    identity = str(track.identity_id or "").strip()
    return identity or f"person#{track.id}"


def _draw_personnel_overlay(
    image: "np.ndarray",
    *,
    tracks: List[Track],
    intrusion_polygon: List[Tuple[int, int]],
    show_intrusion: bool,
    device_id: str,
) -> "np.ndarray":
    view = image.copy()

    if show_intrusion and len(intrusion_polygon) >= 3:
        pts = np.asarray(intrusion_polygon, dtype=np.int32).reshape((-1, 1, 2))
        cv2.polylines(view, [pts], isClosed=True, color=(0, 190, 255), thickness=2)

    for tr in tracks:
        bx1, by1, bx2, by2 = tr.bbox
        color = (72, 220, 72)
        if tr.fall_frames >= max(1, FALL_FRAMES - 1):
            color = (0, 0, 255)
        elif tr.intrusion_frames >= max(1, INTRUSION_DWELL_FRAMES - 1):
            color = (0, 165, 255)

        cv2.rectangle(view, (bx1, by1), (bx2, by2), color, 2, cv2.LINE_AA)
        label = f"{_track_display_id(tr)} {tr.conf:.2f}"
        label_y = by1 - 8 if by1 > 18 else by1 + 16
        cv2.putText(
            view,
            label,
            (max(4, bx1), label_y),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.5,
            color,
            2,
            cv2.LINE_AA,
        )

    total_count = len(tracks)
    cv2.putText(
        view,
        f"{device_id}  Total: {total_count}",
        (12, 24),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.7,
        (255, 255, 255),
        2,
        cv2.LINE_AA,
    )
    return view


def _publish_live_overlay(
    device_id: str,
    encoded_jpg: Optional[bytes],
    tracks: List[Track],
    frame_size: Tuple[int, int],
) -> None:
    global _LATEST_OVERLAY_JPG
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())
    ids = [_track_display_id(tr) for tr in tracks]
    device_payload = {
        "device_id": device_id,
        "current_count": len(tracks),
        "track_ids": ids,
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
        total_count = 0
        for item in devices_payload.values():
            if not isinstance(item, dict):
                continue
            try:
                total_count += max(0, int(item.get("current_count") or 0))
            except (TypeError, ValueError):
                continue
        _LIVE_STATE.update(
            {
                "updated_at": now_iso,
                "current_count": int(total_count),
                "devices": devices_payload,
            }
        )


def _build_live_state_payload(selected_device: str = "") -> Dict[str, Any]:
    with _OVERLAY_LOCK:
        data = {
            "updated_at": str(_LIVE_STATE.get("updated_at") or ""),
            "current_count": int(_LIVE_STATE.get("current_count") or 0),
            "devices": dict(_LIVE_STATE.get("devices") or {}),
        }
    device_id = str(selected_device or "").strip()
    if not device_id:
        return data
    devices = data.get("devices") or {}
    device_payload = devices.get(device_id) if isinstance(devices, dict) else None
    if not isinstance(device_payload, dict):
        return {
            "updated_at": data.get("updated_at") or "",
            "device_id": device_id,
            "current_count": 0,
            "devices": devices,
        }
    return {
        "updated_at": data.get("updated_at") or "",
        "device_id": device_id,
        "current_count": int(device_payload.get("current_count") or 0),
        "track_ids": list(device_payload.get("track_ids") or []),
        "frame_size": list(device_payload.get("frame_size") or []),
        "devices": devices,
    }


class _OverlayHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # pragma: no cover - IO wrapper
        parsed = urlparse(self.path or "/")
        path = parsed.path or "/"
        query = parse_qs(parsed.query or "")
        selected_device = str((query.get("device_id") or [""])[0] or "").strip()

        if path.startswith("/capture"):
            with _OVERLAY_LOCK:
                payload = _LATEST_OVERLAY_JPG
            if not payload:
                self.send_response(503)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"overlay_not_ready")
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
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
                    time.sleep(1.0 / max(1.0, OVERLAY_FPS))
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

        self.send_response(404)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"not_found")

    def log_message(self, format: str, *args: object) -> None:  # pragma: no cover - reduce stdout noise
        return


def _start_overlay_server() -> None:
    if not OVERLAY_ENABLED:
        _log("Overlay server disabled via PERSONNEL_OVERLAY_ENABLED=0")
        return

    def _serve() -> None:
        try:
            # Use threaded HTTP server so /stream does not block /state polling.
            server = ThreadingHTTPServer((OVERLAY_HOST, OVERLAY_PORT), _OverlayHandler)
        except OSError as exc:
            _log(f"Overlay server start failed: {exc}")
            return
        _log(f"Overlay capture: http://{OVERLAY_HOST}:{OVERLAY_PORT}/capture")
        _log(f"Overlay stream:  http://{OVERLAY_HOST}:{OVERLAY_PORT}/stream")
        _log(f"Overlay state:   http://{OVERLAY_HOST}:{OVERLAY_PORT}/state")
        try:
            server.serve_forever(poll_interval=0.5)
        except Exception as exc:  # pragma: no cover
            _log(f"Overlay server stopped: {exc}")
        finally:
            try:
                server.server_close()
            except Exception:
                pass

    threading.Thread(target=_serve, daemon=True, name="personnel-overlay-server").start()


def _maybe_refresh_worker_config(now: float) -> bool:
    global PROCESS_EVERY_SECONDS
    global CONF_THRES
    global IMG_SIZE
    global MAX_DET
    global ENTRY_COOLDOWN_SECONDS
    global INTRUSION_ENABLED
    global INTRUSION_DWELL_FRAMES
    global INTRUSION_COOLDOWN_SECONDS
    global INTRUSION_MIN_AREA
    global FALL_ASPECT_THRESHOLD
    global FALL_FRAMES
    global FALL_MIN_AREA
    global FALL_COOLDOWN_SECONDS
    global FACE_ENABLED
    global FACE_FRAME_INTERVAL
    global FACE_COOLDOWN_SECONDS
    global TRACK_IOU
    global TRACK_MAX_MISSES
    global TRACK_MATCH_THRESHOLD
    global REID_ENABLED
    global REID_WEIGHT
    global GAIT_ENABLED
    global GAIT_WINDOW_FRAMES
    global GAIT_MIN_FRAMES
    global GAIT_WEIGHT
    global MOTION_WEIGHT
    global FUSION_THRESHOLD
    global APPEARANCE_EMA_ALPHA
    global IDENTITY_TTL_SECONDS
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

    new_process = _as_float(payload.get("process_every_seconds"), PROCESS_EVERY_SECONDS)
    if new_process != PROCESS_EVERY_SECONDS:
        PROCESS_EVERY_SECONDS = max(0.03, min(30.0, new_process))
        changed.append(f"process={PROCESS_EVERY_SECONDS:.2f}s")

    new_conf = _as_float(payload.get("personnel_conf"), CONF_THRES)
    if new_conf != CONF_THRES:
        CONF_THRES = max(0.01, min(0.99, new_conf))
        changed.append(f"conf={CONF_THRES:.2f}")

    new_imgsz = _as_int(payload.get("personnel_imgsz"), IMG_SIZE)
    if new_imgsz != IMG_SIZE:
        IMG_SIZE = max(320, min(1600, new_imgsz))
        changed.append(f"imgsz={IMG_SIZE}")

    new_max_det = _as_int(payload.get("max_det"), MAX_DET)
    if new_max_det != MAX_DET:
        MAX_DET = max(1, min(300, new_max_det))
        changed.append(f"max_det={MAX_DET}")

    new_entry_cd = _as_float(payload.get("entry_cooldown_seconds"), ENTRY_COOLDOWN_SECONDS)
    if new_entry_cd != ENTRY_COOLDOWN_SECONDS:
        ENTRY_COOLDOWN_SECONDS = max(0.5, min(120.0, new_entry_cd))
        changed.append(f"entry_cd={ENTRY_COOLDOWN_SECONDS:.1f}s")

    new_intrusion_enabled = _as_bool(payload.get("intrusion_enabled"), INTRUSION_ENABLED)
    if new_intrusion_enabled != INTRUSION_ENABLED:
        INTRUSION_ENABLED = new_intrusion_enabled
        changed.append(f"intrusion={INTRUSION_ENABLED}")

    new_intrusion_frames = _as_int(payload.get("intrusion_dwell_frames"), INTRUSION_DWELL_FRAMES)
    if new_intrusion_frames != INTRUSION_DWELL_FRAMES:
        INTRUSION_DWELL_FRAMES = max(1, min(180, new_intrusion_frames))
        changed.append(f"intru_frames={INTRUSION_DWELL_FRAMES}")

    new_intrusion_cd = _as_float(
        payload.get("intrusion_cooldown_seconds"), INTRUSION_COOLDOWN_SECONDS
    )
    if new_intrusion_cd != INTRUSION_COOLDOWN_SECONDS:
        INTRUSION_COOLDOWN_SECONDS = max(1.0, min(3600.0, new_intrusion_cd))
        changed.append(f"intru_cd={INTRUSION_COOLDOWN_SECONDS:.0f}s")

    new_intrusion_min_area = _as_int(payload.get("intrusion_min_area"), INTRUSION_MIN_AREA)
    if new_intrusion_min_area != INTRUSION_MIN_AREA:
        INTRUSION_MIN_AREA = max(100, min(1000000, new_intrusion_min_area))
        changed.append(f"intru_area={INTRUSION_MIN_AREA}")

    new_fall_aspect = _as_float(payload.get("fall_aspect_threshold"), FALL_ASPECT_THRESHOLD)
    if new_fall_aspect != FALL_ASPECT_THRESHOLD:
        FALL_ASPECT_THRESHOLD = max(0.6, min(4.0, new_fall_aspect))
        changed.append(f"fall_aspect={FALL_ASPECT_THRESHOLD:.2f}")

    new_fall_frames = _as_int(payload.get("fall_frames"), FALL_FRAMES)
    if new_fall_frames != FALL_FRAMES:
        FALL_FRAMES = max(1, min(20, new_fall_frames))
        changed.append(f"fall_frames={FALL_FRAMES}")

    new_min_area = _as_int(payload.get("fall_min_area"), FALL_MIN_AREA)
    if new_min_area != FALL_MIN_AREA:
        FALL_MIN_AREA = max(100, min(1000000, new_min_area))
        changed.append(f"fall_area={FALL_MIN_AREA}")

    new_fall_cd = _as_float(payload.get("fall_cooldown_seconds"), FALL_COOLDOWN_SECONDS)
    if new_fall_cd != FALL_COOLDOWN_SECONDS:
        FALL_COOLDOWN_SECONDS = max(1.0, min(600.0, new_fall_cd))
        changed.append(f"fall_cd={FALL_COOLDOWN_SECONDS:.0f}s")

    new_face_enabled = _as_bool(payload.get("face_enabled"), FACE_ENABLED)
    if new_face_enabled != FACE_ENABLED:
        FACE_ENABLED = new_face_enabled
        changed.append(f"face={FACE_ENABLED}")

    new_face_interval = _as_float(payload.get("face_frame_interval"), FACE_FRAME_INTERVAL)
    if new_face_interval != FACE_FRAME_INTERVAL:
        FACE_FRAME_INTERVAL = max(0.2, min(30.0, new_face_interval))
        changed.append(f"face_int={FACE_FRAME_INTERVAL:.1f}s")

    new_face_cd = _as_float(payload.get("face_cooldown_seconds"), FACE_COOLDOWN_SECONDS)
    if new_face_cd != FACE_COOLDOWN_SECONDS:
        FACE_COOLDOWN_SECONDS = max(1.0, min(600.0, new_face_cd))
        changed.append(f"face_cd={FACE_COOLDOWN_SECONDS:.0f}s")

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

    new_match_thresh = _as_float(payload.get("track_match_threshold"), TRACK_MATCH_THRESHOLD)
    if new_match_thresh != TRACK_MATCH_THRESHOLD:
        TRACK_MATCH_THRESHOLD = max(0.05, min(0.95, new_match_thresh))
        tracker_changed = True
        changed.append(f"track_match={TRACK_MATCH_THRESHOLD:.2f}")

    new_reid_enabled = _as_bool(payload.get("reid_enabled"), REID_ENABLED)
    if new_reid_enabled != REID_ENABLED:
        REID_ENABLED = new_reid_enabled
        tracker_changed = True
        changed.append(f"reid={REID_ENABLED}")

    new_reid_weight = _as_float(payload.get("reid_weight"), REID_WEIGHT)
    if new_reid_weight != REID_WEIGHT:
        REID_WEIGHT = max(0.0, min(1.0, new_reid_weight))
        tracker_changed = True
        changed.append(f"reid_w={REID_WEIGHT:.2f}")

    new_gait_enabled = _as_bool(payload.get("gait_enabled"), GAIT_ENABLED)
    if new_gait_enabled != GAIT_ENABLED:
        GAIT_ENABLED = new_gait_enabled
        tracker_changed = True
        changed.append(f"gait={GAIT_ENABLED}")

    new_gait_window = _as_int(payload.get("gait_window_frames"), GAIT_WINDOW_FRAMES)
    if new_gait_window != GAIT_WINDOW_FRAMES:
        GAIT_WINDOW_FRAMES = max(12, min(240, new_gait_window))
        tracker_changed = True
        changed.append(f"gait_win={GAIT_WINDOW_FRAMES}")

    new_gait_min = _as_int(payload.get("gait_min_frames"), GAIT_MIN_FRAMES)
    if new_gait_min != GAIT_MIN_FRAMES:
        GAIT_MIN_FRAMES = max(6, min(GAIT_WINDOW_FRAMES, new_gait_min))
        changed.append(f"gait_min={GAIT_MIN_FRAMES}")

    new_gait_weight = _as_float(payload.get("gait_weight"), GAIT_WEIGHT)
    if new_gait_weight != GAIT_WEIGHT:
        GAIT_WEIGHT = max(0.0, min(1.0, new_gait_weight))
        changed.append(f"gait_w={GAIT_WEIGHT:.2f}")

    new_motion_weight = _as_float(payload.get("motion_weight"), MOTION_WEIGHT)
    if new_motion_weight != MOTION_WEIGHT:
        MOTION_WEIGHT = max(0.0, min(1.0, new_motion_weight))
        changed.append(f"motion_w={MOTION_WEIGHT:.2f}")

    new_fusion_threshold = _as_float(payload.get("fusion_threshold"), FUSION_THRESHOLD)
    if new_fusion_threshold != FUSION_THRESHOLD:
        FUSION_THRESHOLD = max(0.1, min(0.99, new_fusion_threshold))
        changed.append(f"fusion_th={FUSION_THRESHOLD:.2f}")

    new_ema_alpha = _as_float(payload.get("appearance_ema_alpha"), APPEARANCE_EMA_ALPHA)
    if new_ema_alpha != APPEARANCE_EMA_ALPHA:
        APPEARANCE_EMA_ALPHA = max(0.01, min(0.95, new_ema_alpha))
        changed.append(f"ema={APPEARANCE_EMA_ALPHA:.2f}")

    new_identity_ttl = _as_float(payload.get("identity_ttl_seconds"), IDENTITY_TTL_SECONDS)
    if new_identity_ttl != IDENTITY_TTL_SECONDS:
        IDENTITY_TTL_SECONDS = max(5.0, min(3600.0, new_identity_ttl))
        changed.append(f"id_ttl={IDENTITY_TTL_SECONDS:.0f}s")

    new_enhance = _as_bool(payload.get("image_enhance"), IMAGE_ENHANCE)
    if new_enhance != IMAGE_ENHANCE:
        IMAGE_ENHANCE = new_enhance
        changed.append(f"enhance={IMAGE_ENHANCE}")

    if changed:
        _log("Worker config updated: " + ", ".join(changed))

    return tracker_changed


def _update_gait_signature(track: Track) -> None:
    x1, y1, x2, y2 = track.bbox
    box_h = max(1.0, float(y2 - y1))
    ratio = float(max(1, x2 - x1) / box_h)

    pose_ratio = _pose_ratio(track.keypoints)
    if pose_ratio is not None:
        ratio = float(pose_ratio)

    track.gait_ratios.append(ratio)
    if len(track.gait_ratios) > GAIT_WINDOW_FRAMES:
        track.gait_ratios.pop(0)

    if track.last_stride > 0:
        track.gait_strides.append(float(track.last_stride))
        if len(track.gait_strides) > GAIT_WINDOW_FRAMES:
            track.gait_strides.pop(0)

    if len(track.gait_ratios) < max(6, GAIT_MIN_FRAMES):
        track.gait_vector = None
        return

    ratios = np.asarray(track.gait_ratios, dtype=np.float32)
    strides = np.asarray(track.gait_strides, dtype=np.float32) if track.gait_strides else np.zeros(1, dtype=np.float32)

    ratio_q25 = float(np.percentile(ratios, 25))
    ratio_q75 = float(np.percentile(ratios, 75))
    stride_q25 = float(np.percentile(strides, 25))
    stride_q75 = float(np.percentile(strides, 75))
    feature = np.asarray(
        [
            float(ratios.mean()),
            float(ratios.std()),
            float(ratio_q75 - ratio_q25),
            float(strides.mean()),
            float(strides.std()),
            float(stride_q75 - stride_q25),
            float(len(track.gait_ratios)) / float(max(1, GAIT_WINDOW_FRAMES)),
        ],
        dtype=np.float32,
    )
    track.gait_vector = _l2_normalize(feature)


def _build_track_extra(track: Track) -> Dict[str, Any]:
    bbox_payload = []
    try:
        if track.bbox and len(track.bbox) == 4:
            bbox_payload = [
                int(track.bbox[0]),
                int(track.bbox[1]),
                int(track.bbox[2]),
                int(track.bbox[3]),
            ]
    except Exception:
        bbox_payload = []
    return {
        "track_id": track.id,
        "identity_id": track.identity_id or f"track-{track.id}",
        "motion_sim": round(float(track.motion_sim), 4),
        "appearance_sim": round(float(track.appearance_sim), 4),
        "gait_sim": round(float(track.gait_sim), 4),
        "fused_score": round(float(track.fused_score), 4),
        "gait_frames_collected": len(track.gait_ratios),
        "gait_window_frames": GAIT_WINDOW_FRAMES,
        "score_breakdown": track.score_breakdown or {},
        "bbox": bbox_payload,
    }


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


def _parse_polygon(
    value, fallback: Optional[List[Tuple[float, float]]] = None
) -> List[Tuple[float, float]]:
    points: List[Tuple[float, float]] = []
    if isinstance(value, str):
        chunks = [item.strip() for item in value.replace("|", ";").split(";") if item.strip()]
        for chunk in chunks:
            xy = [p.strip() for p in chunk.split(",") if p.strip()]
            if len(xy) != 2:
                continue
            try:
                points.append((float(xy[0]), float(xy[1])))
            except (TypeError, ValueError):
                continue
    elif isinstance(value, (list, tuple)):
        for item in value:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                continue
            try:
                points.append((float(item[0]), float(item[1])))
            except (TypeError, ValueError):
                continue
    if len(points) >= 3:
        return points
    return list(fallback or [])


def _scale_polygon(points: List[Tuple[float, float]], w: int, h: int) -> List[Tuple[int, int]]:
    if not points:
        return []
    is_norm = all(0.0 <= x <= 1.0 and 0.0 <= y <= 1.0 for x, y in points)
    scaled: List[Tuple[int, int]] = []
    for x, y in points:
        if is_norm:
            scaled.append((int(round(x * w)), int(round(y * h))))
        else:
            scaled.append((int(round(x)), int(round(y))))
    return scaled


def _point_in_polygon(point: Tuple[int, int], polygon: List[Tuple[int, int]]) -> bool:
    if len(polygon) < 3:
        return False
    x, y = point
    inside = False
    j = len(polygon) - 1
    for i in range(len(polygon)):
        xi, yi = polygon[i]
        xj, yj = polygon[j]
        if (yi > y) != (yj > y):
            denom = float((yj - yi) or 1)
            x_inter = (xj - xi) * (float(y - yi) / denom) + xi
            if x < x_inter:
                inside = not inside
        j = i
    return inside


def _load_devices() -> List[DeviceConfig]:
    devices: List[DeviceConfig] = []
    fallback_line = _parse_line(ENTRY_LINE, (0.5, 0.1, 0.5, 0.9))
    fallback_polygon = _parse_polygon(INTRUSION_POLYGON, [])

    if DEVICES_FILE and os.path.exists(DEVICES_FILE):
        try:
            with open(DEVICES_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            for item in data or []:
                if not item:
                    continue
                device_id = str(item.get("device_id") or "").strip()
                capture_url = _normalize_capture_url(
                    item.get("capture_url"),
                    DEFAULT_CAPTURE_URL,
                )
                if not device_id or not capture_url:
                    continue
                stream_url = _normalize_stream_url(
                    item.get("stream_url"),
                    _capture_to_stream_url(capture_url) or DEFAULT_STREAM_URL,
                )
                devices.append(
                    DeviceConfig(
                        device_id=device_id,
                        capture_url=capture_url,
                        entry_line=_parse_line(item.get("entry_line"), fallback_line),
                        entry_side=str(item.get("entry_side") or ENTRY_SIDE).lower(),
                        intrusion_polygon=_parse_polygon(
                            item.get("intrusion_polygon"), fallback_polygon
                        ),
                        stream_url=stream_url,
                    )
                )
        except Exception as exc:
            _log(f"Failed to load devices file: {exc}")

    if not devices:
        devices.append(
            DeviceConfig(
                device_id=DEFAULT_DEVICE_ID,
                capture_url=DEFAULT_CAPTURE_URL,
                entry_line=fallback_line,
                entry_side=ENTRY_SIDE.lower(),
                intrusion_polygon=list(fallback_polygon),
                stream_url=DEFAULT_STREAM_URL,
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
    if not DEVICE_SYNC_ENABLED or not DEVICE_SYNC_URL:
        return False
    try:
        resp = requests.get(
            DEVICE_SYNC_URL,
            timeout=DEVICE_SYNC_TIMEOUT,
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


def _load_pose_model() -> "YOLO | None":
    global ACTIVE_POSE_MODEL_SOURCE
    if YOLO is None:
        _log("Ultralytics YOLO not installed. pip install ultralytics")
        return None
    candidates = resolve_model_path(POSE_MODEL_PATH, POSE_MODEL_FALLBACKS, allow_basename_download=True)
    last_exc: Exception | None = None
    for cand in candidates:
        if os.path.exists(cand):
            _log(f"Loading pose model: {cand}")
        else:
            _log(f"Loading pose model (auto-download if needed): {cand}")
        try:
            model = YOLO(cand)
            ACTIVE_POSE_MODEL_SOURCE = cand
            names = getattr(model, "names", None)
            if names:
                _log(f"Pose model classes: {names}")
            return model
        except Exception as exc:  # pragma: no cover
            last_exc = exc
            _log(f"Failed to load pose model {cand}: {exc}")
    if last_exc:
        _log("All pose model load attempts failed.")
    return None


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

        ok_jpg, encoded = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), OVERLAY_JPEG_QUALITY])
        if not ok_jpg:
            return None

        state = _LOCAL_VIDEO_CAPTURES.get(path)
        if isinstance(state, dict):
            state["last_used_ts"] = time.time()
        return encoded.tobytes()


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
            time.sleep(PERSONNEL_STREAM_RECONNECT_SECONDS)


def _decode_jpeg(jpg_bytes: bytes) -> Optional["np.ndarray"]:
    data = np.frombuffer(jpg_bytes, dtype=np.uint8)
    return cv2.imdecode(data, cv2.IMREAD_COLOR)


def _detect_persons(model: "YOLO", image: "np.ndarray") -> List[Detection]:
    results = model.predict(
        source=image,
        conf=CONF_THRES,
        imgsz=IMG_SIZE,
        verbose=False,
        max_det=MAX_DET,
    )
    if not results:
        return []
    r = results[0]
    boxes = getattr(r, "boxes", None)
    if boxes is None:
        return []
    names = getattr(r, "names", {}) or {}
    output: List[Detection] = []
    for cls_idx, conf, xyxy in zip(boxes.cls.tolist(), boxes.conf.tolist(), boxes.xyxy.tolist()):
        cls_id = int(cls_idx)
        label = names.get(cls_id, str(cls_id))
        if label != "person":
            continue
        x1, y1, x2, y2 = map(int, xyxy)
        appearance = _extract_appearance_embedding(image, (x1, y1, x2, y2)) if REID_ENABLED else None
        output.append(
            Detection(
                bbox=(x1, y1, x2, y2),
                conf=float(conf),
                label=label,
                keypoints=None,
                appearance_embedding=appearance,
            )
        )
    return output


def _detect_persons_pose(model: "YOLO", image: "np.ndarray") -> List[Detection]:
    results = model.predict(
        source=image,
        conf=POSE_CONF,
        imgsz=POSE_IMGSZ,
        verbose=False,
        max_det=POSE_MAX_DET,
    )
    if not results:
        return []
    r = results[0]
    boxes = getattr(r, "boxes", None)
    if boxes is None:
        return []
    names = getattr(r, "names", {}) or {}
    keypoints = getattr(r, "keypoints", None)
    keypoints_xy = getattr(keypoints, "xy", None) if keypoints is not None else None
    output: List[Detection] = []
    for idx, (cls_idx, conf, xyxy) in enumerate(
        zip(boxes.cls.tolist(), boxes.conf.tolist(), boxes.xyxy.tolist())
    ):
        cls_id = int(cls_idx)
        label = names.get(cls_id, str(cls_id))
        if label != "person":
            continue
        x1, y1, x2, y2 = map(int, xyxy)
        kp = None
        if keypoints_xy is not None:
            try:
                kp = keypoints_xy[idx]
                if hasattr(kp, "cpu"):
                    kp = kp.cpu().numpy()
                else:
                    kp = np.asarray(kp)
            except Exception:
                kp = None
        appearance = _extract_appearance_embedding(image, (x1, y1, x2, y2)) if REID_ENABLED else None
        output.append(
            Detection(
                bbox=(x1, y1, x2, y2),
                conf=float(conf),
                label=label,
                keypoints=kp,
                appearance_embedding=appearance,
            )
        )
    return output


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


def _pose_ratio(keypoints: Optional["np.ndarray"]) -> Optional[float]:
    if keypoints is None:
        return None
    try:
        pts = np.asarray(keypoints, dtype=float)
        if pts.ndim != 2 or pts.shape[1] < 2:
            return None
        valid = pts[np.isfinite(pts).all(axis=1)]
        if valid.shape[0] < POSE_MIN_KPTS:
            return None
        x_min, y_min = valid.min(axis=0)[:2]
        x_max, y_max = valid.max(axis=0)[:2]
        w = max(1.0, float(x_max - x_min))
        h = max(1.0, float(y_max - y_min))
        return w / h if h > 0 else None
    except Exception:
        return None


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


def _report_event(
    device_id: str,
    event_type: str,
    label: str,
    conf: float,
    snapshot_jpg: Optional[bytes],
    extra: Optional[Dict[str, object]] = None,
) -> None:
    payload: Dict[str, object] = {
        "device_id": device_id,
        "event_type": event_type,
        "confidence": round(conf, 3),
        "object_label": label,
        "object_confidence": round(conf, 3),
        "extra": extra or {},
    }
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


def _load_face_db() -> Tuple[List[str], List["np.ndarray"]]:
    if face_recognition is None:
        return ([], [])
    if not os.path.isdir(FACE_DB_DIR):
        return ([], [])
    names: List[str] = []
    encs: List["np.ndarray"] = []
    for fname in os.listdir(FACE_DB_DIR):
        if not fname.lower().endswith((".jpg", ".jpeg", ".png")):
            continue
        path = os.path.join(FACE_DB_DIR, fname)
        name = os.path.splitext(fname)[0]
        try:
            image = face_recognition.load_image_file(path)
            enc = face_recognition.face_encodings(image)
            if enc:
                names.append(name)
                encs.append(enc[0])
        except Exception:
            continue
    return names, encs


def _match_face(encoding, names: List[str], encs: List["np.ndarray"]) -> str:
    if face_recognition is None or not names or not encs:
        return "unknown"
    dists = face_recognition.face_distance(encs, encoding)
    if len(dists) == 0:
        return "unknown"
    idx = int(dists.argmin())
    if dists[idx] <= FACE_MATCH_THRESHOLD:
        return names[idx]
    return "unknown"


def main() -> None:
    model = _load_model()
    if model is None:
        _log("Missing model. Exit.")
        return

    fall_mode = FALL_MODE
    pose_model = None
    if fall_mode == "pose":
        pose_model = _load_pose_model()
        if pose_model is None:
            _log("Pose model unavailable; falling back to heuristic fall detection.")
            fall_mode = "heuristic"

    devices = _load_devices()
    _log("Devices: " + ", ".join([d.device_id for d in devices]))
    _log(
        f"Model profile={MODEL_PROFILE_NAME}, source={ACTIVE_MODEL_SOURCE or MODEL_PATH}, "
        f"fall_mode={fall_mode}, enhance={IMAGE_ENHANCE}, pipeline={IMAGE_PIPELINE}, "
        f"reid={REID_ENABLED}, gait={GAIT_ENABLED}, fusion={FUSION_THRESHOLD:.2f}, "
        f"intrusion={INTRUSION_ENABLED}"
    )
    _log(f"Input mode={PERSONNEL_INPUT_MODE}, process_every={PROCESS_EVERY_SECONDS:.2f}s")

    trackers: Dict[str, SimpleTracker] = {
        d.device_id: SimpleTracker(TRACK_IOU, TRACK_MAX_MISSES, TRACK_MATCH_THRESHOLD)
        for d in devices
    }
    identity_resolver = IdentityResolver(
        ttl_seconds=IDENTITY_TTL_SECONDS,
        ema_alpha=APPEARANCE_EMA_ALPHA,
        threshold=FUSION_THRESHOLD,
    )
    last_process: Dict[str, float] = {d.device_id: 0.0 for d in devices}
    stream_iters: Dict[str, Iterable[bytes]] = {}
    last_device_sync = 0.0

    face_names, face_encs = _load_face_db()
    if FACE_ENABLED and face_recognition and face_names:
        _log(f"Loaded {len(face_names)} known faces from {FACE_DB_DIR}")

    last_face_check: Dict[str, float] = {d.device_id: 0.0 for d in devices}
    last_face_report: Dict[Tuple[str, str], float] = {}

    face_cascade = None
    if FACE_ENABLED:
        try:
            cascade_path = FACE_CASCADE_PATH.strip()
            if not cascade_path:
                fallback = os.path.join(os.path.dirname(__file__), "haarcascade_frontalface_default.xml")
                if os.path.exists(fallback):
                    cascade_path = fallback
                else:
                    cv_path = os.path.join(
                        cv2.data.haarcascades, "haarcascade_frontalface_default.xml"
                    )
                    if os.path.exists(cv_path):
                        try:
                            os.makedirs(os.path.dirname(fallback), exist_ok=True)
                            shutil.copyfile(cv_path, fallback)
                            cascade_path = fallback
                        except Exception:
                            cascade_path = cv_path
            if cascade_path:
                face_cascade = cv2.CascadeClassifier(cascade_path)
            if face_cascade.empty():
                face_cascade = None
        except Exception:
            face_cascade = None

    _start_overlay_server()

    while True:
        loop_now = time.time()
        if DEVICE_SYNC_ENABLED and (loop_now - last_device_sync >= DEVICE_SYNC_EVERY):
            if _refresh_device_sources_from_backend(devices):
                stream_iters = {}
                _log("Device stream sources synced from backend.")
            last_device_sync = loop_now
        if _maybe_refresh_worker_config(loop_now):
            trackers = {
                d.device_id: SimpleTracker(TRACK_IOU, TRACK_MAX_MISSES, TRACK_MATCH_THRESHOLD)
                for d in devices
            }
            identity_resolver = IdentityResolver(
                ttl_seconds=IDENTITY_TTL_SECONDS,
                ema_alpha=APPEARANCE_EMA_ALPHA,
                threshold=FUSION_THRESHOLD,
            )
            _log("Trackers reset for updated tracking parameters.")
        else:
            identity_resolver.ttl_seconds = max(5.0, float(IDENTITY_TTL_SECONDS))
            identity_resolver.ema_alpha = _clamp01(APPEARANCE_EMA_ALPHA)
            identity_resolver.threshold = _clamp01(FUSION_THRESHOLD)

        for dev in devices:
            now = time.time()
            effective_process_every = PROCESS_EVERY_SECONDS
            if _local_video_path(dev.capture_url) or _local_video_path(dev.stream_url):
                effective_process_every = min(
                    float(PROCESS_EVERY_SECONDS), float(LOCAL_VIDEO_PROCESS_EVERY_SECONDS)
                )
            if now - last_process[dev.device_id] < effective_process_every:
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
            h, w = img.shape[:2]

            model_img, quality = enhance_for_cnn(
                img,
                enabled=IMAGE_ENHANCE,
                auto_gamma=ENHANCE_AUTO_GAMMA,
                clahe=ENHANCE_CLAHE,
                denoise=ENHANCE_DENOISE,
                sharpen=ENHANCE_SHARPEN,
            )
            active_model_name = os.path.basename(ACTIVE_MODEL_SOURCE or MODEL_PATH)
            active_pose_model_name = os.path.basename(ACTIVE_POSE_MODEL_SOURCE or POSE_MODEL_PATH)
            vision_extra = {
                "vision_quality": quality.get("quality"),
                "vision_brightness": quality.get("brightness"),
                "vision_sharpness": quality.get("sharpness"),
                "vision_gamma": quality.get("gamma"),
                "cnn_model": active_model_name,
                "pose_model": active_pose_model_name if fall_mode == "pose" else "",
                "cnn_profile": MODEL_PROFILE_NAME,
                "fall_mode": fall_mode,
                "image_enhance": IMAGE_ENHANCE,
                "reid_enabled": REID_ENABLED,
                "gait_enabled": GAIT_ENABLED,
            }

            entry_line = _scale_line(dev.entry_line, w, h)
            intrusion_polygon = _scale_polygon(dev.intrusion_polygon, w, h)
            intrusion_active = INTRUSION_ENABLED and len(intrusion_polygon) >= 3

            if fall_mode == "pose" and pose_model is not None:
                detections = _detect_persons_pose(pose_model, model_img)
            else:
                detections = _detect_persons(model, model_img)
            track_list = trackers[dev.device_id].update(detections, now)
            visible_tracks = [tr for tr in track_list if int(getattr(tr, "misses", 0)) <= 0]
            vision_extra["person_count"] = len(visible_tracks)

            for tr in track_list:
                if GAIT_ENABLED:
                    _update_gait_signature(tr)
                identity_resolver.resolve(tr, now)
                track_extra = _build_track_extra(tr)

                # Entry / Exit
                if tr.prev_center is not None and _line_crossed(entry_line, tr.prev_center, tr.center):
                    if now - tr.entry_last_report >= ENTRY_COOLDOWN_SECONDS:
                        tr.entry_last_report = now
                        side = _line_side(entry_line, tr.center)
                        is_entry = (dev.entry_side == "positive" and side > 0) or (
                            dev.entry_side == "negative" and side < 0
                        )
                        event_type = "entry" if is_entry else "exit"
                        _report_event(
                            dev.device_id,
                            event_type,
                            _track_display_id(tr),
                            tr.conf,
                            jpg,
                            extra={**vision_extra, **track_extra, "direction": "cross"},
                        )

                # Intrusion detection (polygon dwell rule)
                x1, y1, x2, y2 = tr.bbox
                area = max(1, x2 - x1) * max(1, y2 - y1)
                if intrusion_active and area >= INTRUSION_MIN_AREA:
                    if _point_in_polygon(tr.center, intrusion_polygon):
                        tr.intrusion_frames += 1
                    else:
                        tr.intrusion_frames = 0
                else:
                    tr.intrusion_frames = 0

                if (
                    tr.intrusion_frames >= INTRUSION_DWELL_FRAMES
                    and now - tr.intrusion_last_report >= INTRUSION_COOLDOWN_SECONDS
                ):
                    tr.intrusion_last_report = now
                    _report_event(
                        dev.device_id,
                        "intrusion",
                        _track_display_id(tr),
                        tr.conf,
                        jpg,
                        extra={
                            **vision_extra,
                            **track_extra,
                            "rule": "polygon_dwell",
                            "dwell_frames": int(tr.intrusion_frames),
                            "intrusion_polygon": [[float(x), float(y)] for x, y in dev.intrusion_polygon],
                        },
                    )

                # Fall detection (heuristic)
                w_box = max(1, x2 - x1)
                h_box = max(1, y2 - y1)
                area = w_box * h_box
                ratio = w_box / float(h_box)
                pose_ratio = _pose_ratio(tr.keypoints) if fall_mode == "pose" else None
                if pose_ratio is not None:
                    ratio = pose_ratio
                if area >= FALL_MIN_AREA and ratio >= FALL_ASPECT_THRESHOLD:
                    tr.fall_frames += 1
                else:
                    tr.fall_frames = 0

                if (
                    tr.fall_frames >= FALL_FRAMES
                    and now - tr.fall_last_report >= FALL_COOLDOWN_SECONDS
                ):
                    tr.fall_last_report = now
                    _report_event(
                        dev.device_id,
                        "fall",
                        _track_display_id(tr),
                        tr.conf,
                        jpg,
                        extra={**vision_extra, **track_extra, "ratio": round(ratio, 2)},
                    )

            # Face detection/recognition (throttled)
            if FACE_ENABLED and face_cascade and now - last_face_check[dev.device_id] >= FACE_FRAME_INTERVAL:
                last_face_check[dev.device_id] = now
                gray = cv2.cvtColor(model_img, cv2.COLOR_BGR2GRAY)
                faces = face_cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=4)
                for (fx, fy, fw, fh) in faces:
                    label = "unknown"
                    if face_recognition is not None and face_names:
                        face_rgb = img[fy : fy + fh, fx : fx + fw][:, :, ::-1]
                        encs = face_recognition.face_encodings(face_rgb)
                        if encs:
                            label = _match_face(encs[0], face_names, face_encs)
                    key = (dev.device_id, label)
                    last = last_face_report.get(key, 0)
                    if now - last < FACE_COOLDOWN_SECONDS:
                        continue
                    last_face_report[key] = now
                    _report_event(
                        dev.device_id,
                        "face",
                        label,
                        0.7,
                        jpg,
                        extra={
                            **vision_extra,
                            "name": label,
                            "identity_id": label,
                            "bbox": [int(fx), int(fy), int(fx + fw), int(fy + fh)],
                        },
                    )

            overlay_img = _draw_personnel_overlay(
                img,
                tracks=visible_tracks,
                intrusion_polygon=intrusion_polygon,
                show_intrusion=intrusion_active,
                device_id=dev.device_id,
            )
            encoded = None
            try:
                ok, jpg_overlay = cv2.imencode(
                    ".jpg",
                    overlay_img,
                    [int(cv2.IMWRITE_JPEG_QUALITY), OVERLAY_JPEG_QUALITY],
                )
                if ok and jpg_overlay is not None:
                    encoded = jpg_overlay.tobytes()
            except Exception:
                encoded = None
            _publish_live_overlay(
                dev.device_id,
                encoded_jpg=encoded,
                tracks=visible_tracks,
                frame_size=(w, h),
            )

        time.sleep(0.05)


if __name__ == "__main__":
    main()
