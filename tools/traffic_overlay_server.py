"""
Traffic overlay server - MJPEG stream with vehicle boxes and speed labels.

Usage:
  python tools/traffic_overlay_server.py

Env:
  CAPTURE_URL / TRAFFIC_OVERLAY_CAPTURE_URL: snapshot endpoint
  TRAFFIC_STREAM_URL / TRAFFIC_OVERLAY_STREAM_URL: MJPEG stream endpoint
  TRAFFIC_OVERLAY_INPUT_MODE: capture | stream | auto (default auto)
  TRAFFIC_OVERLAY_HOST / PORT: stream host/port (default 127.0.0.1:9200)
  TRAFFIC_OVERLAY_FPS: output FPS (default 18)
  TRAFFIC_OVERLAY_JPEG_QUALITY: JPEG quality (default 80)
  TRAFFIC_OVERLAY_SHOW_LINES: 1 to draw lines (default 0)
  TRAFFIC_OVERLAY_SHOW_ZONES: 1 to draw zones (default 0)

  TRAFFIC_MODEL_PATH: YOLO model path (default models/yolo11n.pt)
  TRAFFIC_CONF / TRAFFIC_MAX_DET: detection settings
  FLOW_LINE, SPEED_LINE_A, SPEED_LINE_B, SPEED_DISTANCE_M, SPEED_LIMIT_KMH
  PARKING_ZONES
  TRACK_IOU, TRACK_MAX_MISSES
"""
from __future__ import annotations

import time
import json
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import threading
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import unquote, urlparse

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


def _profile_default(task: str, key: str, default):
    value = get_profile_value(task, key, None)
    if value is None and task != "traffic":
        value = get_profile_value("traffic", key, None)
    return default if value is None else value


def _capture_to_stream_url(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    lowered = raw.lower()
    if "/stream" in lowered:
        return raw
    marker = "/capture"
    idx = lowered.find(marker)
    if idx >= 0:
        return f"{raw[:idx]}/stream{raw[idx + len(marker):]}"
    return ""


# ======================
# Config
# ======================
CAPTURE_URL = (
    os.getenv("TRAFFIC_OVERLAY_CAPTURE_URL")
    or os.getenv("TRAFFIC_CAPTURE_URL")
    or os.getenv("CAPTURE_URL", "http://127.0.0.1:9100/capture")
)
TRAFFIC_DEVICE_ID = os.getenv("TRAFFIC_DEVICE_ID", os.getenv("DEVICE_ID", "CAM-002"))
STREAM_URL = (
    os.getenv("TRAFFIC_OVERLAY_STREAM_URL")
    or os.getenv("TRAFFIC_STREAM_URL")
    or ""
).strip()
if not STREAM_URL:
    STREAM_URL = _capture_to_stream_url(CAPTURE_URL)
DEVICE_SYNC_URL = os.getenv("TRAFFIC_DEVICE_SYNC_URL", "http://127.0.0.1:8000/api/devices/")
DEVICE_SYNC_EVERY = max(2.0, min(120.0, _as_float(os.getenv("TRAFFIC_DEVICE_SYNC_EVERY"), 5.0)))
DEVICE_SYNC_TIMEOUT = max(0.5, min(12.0, _as_float(os.getenv("TRAFFIC_DEVICE_SYNC_TIMEOUT"), 2.5)))
DEVICE_SYNC_ENABLED = _as_bool(os.getenv("TRAFFIC_DEVICE_SYNC_ENABLED"), True)
_OVERLAY_INPUT_MODE_RAW = (os.getenv("TRAFFIC_OVERLAY_INPUT_MODE") or "auto").strip().lower()
if _OVERLAY_INPUT_MODE_RAW in {"capture", "snapshot"}:
    TRAFFIC_OVERLAY_INPUT_MODE = "capture"
elif _OVERLAY_INPUT_MODE_RAW in {"stream", "mjpeg"}:
    TRAFFIC_OVERLAY_INPUT_MODE = "stream"
else:
    TRAFFIC_OVERLAY_INPUT_MODE = "stream" if STREAM_URL else "capture"
PROFILE_TASK = "traffic_overlay"
PROFILE_MODEL_PATH = _profile_default(PROFILE_TASK, "model_path", "models/yolov8n.pt")
MODEL_PATH = os.getenv("TRAFFIC_MODEL_PATH", PROFILE_MODEL_PATH)
PROFILE_FALLBACK = _profile_default(PROFILE_TASK, "model_fallback", "models/yolov8n.pt")
MODEL_FALLBACKS = [
    os.getenv("TRAFFIC_MODEL_FALLBACK", "").strip() or PROFILE_FALLBACK,
]
PROFILE_CONF = _profile_default(PROFILE_TASK, "conf", 0.35)
CONF_THRES = _as_float(os.getenv("TRAFFIC_CONF"), PROFILE_CONF)
PROFILE_MAX_DET = _profile_default(PROFILE_TASK, "max_det", 25)
MAX_DET = _as_int(os.getenv("TRAFFIC_MAX_DET"), PROFILE_MAX_DET)
PROFILE_IMGSZ = _profile_default(PROFILE_TASK, "imgsz", 640)
IMG_SIZE = _as_int(
    os.getenv("TRAFFIC_OVERLAY_IMGSZ") or os.getenv("TRAFFIC_IMGSZ"),
    PROFILE_IMGSZ,
)
PROFILE_ENHANCE = bool(_profile_default(PROFILE_TASK, "enhance", True))
IMAGE_ENHANCE = _as_bool(os.getenv("TRAFFIC_IMAGE_ENHANCE"), PROFILE_ENHANCE)
IMAGE_PIPELINE = os.getenv("TRAFFIC_IMAGE_PIPELINE", "gamma,clahe,denoise,sharpen")
_PIPELINE_STEPS = {s.strip().lower() for s in IMAGE_PIPELINE.split(",") if s.strip()}
ENHANCE_AUTO_GAMMA = "gamma" in _PIPELINE_STEPS
ENHANCE_CLAHE = "clahe" in _PIPELINE_STEPS
ENHANCE_DENOISE = "denoise" in _PIPELINE_STEPS
ENHANCE_SHARPEN = "sharpen" in _PIPELINE_STEPS

FLOW_LINE = os.getenv("FLOW_LINE", "0.1,0.6,0.9,0.6")
SPEED_LINE_A = os.getenv("SPEED_LINE_A", "0.2,0.45,0.8,0.45")
SPEED_LINE_B = os.getenv("SPEED_LINE_B", "0.2,0.65,0.8,0.65")
SPEED_DISTANCE_M = float(os.getenv("SPEED_DISTANCE_M", "8.0"))
SPEED_LIMIT_KMH = float(os.getenv("SPEED_LIMIT_KMH", "60"))
SPEED_COOLDOWN_SECONDS = float(os.getenv("SPEED_COOLDOWN", "8"))
SPEED_MAX_SECONDS = float(os.getenv("SPEED_MAX_SECONDS", "10"))
SPEED_DISPLAY_SECONDS = float(os.getenv("SPEED_DISPLAY_SECONDS", "6"))

PARKING_ZONES = os.getenv("PARKING_ZONES", "0.3,0.3,0.7,0.7")

TRACK_IOU = float(os.getenv("TRACK_IOU", "0.3"))
TRACK_MAX_MISSES = int(os.getenv("TRACK_MAX_MISSES", "5"))

OVERLAY_HOST = os.getenv("TRAFFIC_OVERLAY_HOST", "127.0.0.1")
OVERLAY_PORT = int(os.getenv("TRAFFIC_OVERLAY_PORT", "9200"))
OVERLAY_FPS = float(os.getenv("TRAFFIC_OVERLAY_FPS", "18"))
OVERLAY_STREAM_RECONNECT_SECONDS = max(
    0.2,
    min(30.0, _as_float(os.getenv("TRAFFIC_OVERLAY_STREAM_RECONNECT_SECONDS"), 2.0)),
)
OVERLAY_JPEG_QUALITY = int(os.getenv("TRAFFIC_OVERLAY_JPEG_QUALITY", "80"))
SHOW_LINES = os.getenv("TRAFFIC_OVERLAY_SHOW_LINES", "0") == "1"
SHOW_ZONES = os.getenv("TRAFFIC_OVERLAY_SHOW_ZONES", "0") == "1"


VEHICLE_LABELS = {
    "car",
    "bus",
    "truck",
    "motorcycle",
    "bicycle",
    "train",
}

_LATEST_JPG: Optional[bytes] = None
_LATEST_STATE: Dict[str, object] = {
    "updated_at": "",
    "vehicle_count": 0,
    "track_ids": [],
    "input_mode": TRAFFIC_OVERLAY_INPUT_MODE,
    "capture_url": CAPTURE_URL,
    "stream_url": STREAM_URL,
}
_LOCK = threading.Lock()
_LOCAL_VIDEO_EXTENSIONS = {".mp4", ".webm", ".ogv", ".mov", ".m4v", ".avi", ".mkv"}
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_LOCAL_VIDEO_LOCK = threading.Lock()
_LOCAL_VIDEO_CAPTURES: Dict[str, Dict[str, object]] = {}


def _log(msg: str) -> None:
    print(time.strftime("[%H:%M:%S] "), msg)


def _local_video_path(value: str) -> str:
    raw = str(value or "").strip().strip('"').strip("'")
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
    path_obj = Path(raw)
    if path_obj.is_absolute():
        candidates.append(path_obj)
    else:
        candidates.append((_PROJECT_ROOT / raw).resolve())
        trimmed = raw.lstrip("/\\")
        if trimmed.lower().startswith("media/"):
            candidates.append((_PROJECT_ROOT / trimmed).resolve())
        elif trimmed.lower().startswith("test_videos/"):
            candidates.append((_PROJECT_ROOT / "media" / trimmed).resolve())

    for candidate in candidates:
        try:
            if candidate.exists() and candidate.is_file() and candidate.suffix.lower() in _LOCAL_VIDEO_EXTENSIONS:
                return str(candidate)
        except Exception:
            continue
    return ""


def _local_video_frame_jpeg(source_path: str) -> Optional[bytes]:
    path = str(source_path or "").strip()
    if not path:
        return None
    now_ts = time.time()
    with _LOCAL_VIDEO_LOCK:
        stale_sources = []
        for key, entry in _LOCAL_VIDEO_CAPTURES.items():
            try:
                last_used = float((entry or {}).get("last_used_ts") or 0.0)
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


def _sync_source_from_backend(current_capture: str, current_stream: str) -> tuple[bool, str, str]:
    if not DEVICE_SYNC_ENABLED or not DEVICE_SYNC_URL:
        return False, current_capture, current_stream
    device_key = str(TRAFFIC_DEVICE_ID or "").strip().upper()
    if not device_key:
        return False, current_capture, current_stream
    try:
        resp = requests.get(
            DEVICE_SYNC_URL,
            timeout=DEVICE_SYNC_TIMEOUT,
            headers={"Connection": "close", "X-Requested-With": "XMLHttpRequest"},
        )
        if resp.status_code != 200:
            return False, current_capture, current_stream
        payload = resp.json() if resp.content else {}
    except Exception:
        return False, current_capture, current_stream

    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return False, current_capture, current_stream

    target = None
    for row in items:
        if not isinstance(row, dict):
            continue
        row_key = str(row.get("device_id") or "").strip().upper()
        if row_key == device_key:
            target = row
            break
    if not isinstance(target, dict):
        return False, current_capture, current_stream

    raw_stream = str(target.get("stream_url") or "").strip()
    if not raw_stream:
        return False, current_capture, current_stream

    next_stream = raw_stream
    next_capture = _derive_capture_source(next_stream, current_capture)
    changed = (next_stream != current_stream) or (next_capture != current_capture)
    return changed, next_capture, next_stream


def _capture_frame(url: str) -> Optional[bytes]:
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
    local_path = _local_video_path(url)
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
                url,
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
                    frame = buf[start:end + 2]
                    buf = buf[end + 2:]
                    yield frame
        except Exception as exc:
            _log(f"Stream source disconnected: {exc}. Reconnecting...")
            time.sleep(OVERLAY_STREAM_RECONNECT_SECONDS)


def _decode_jpeg(jpg_bytes: bytes) -> Optional["np.ndarray"]:
    data = np.frombuffer(jpg_bytes, dtype=np.uint8)
    return cv2.imdecode(data, cv2.IMREAD_COLOR)


@dataclass
class Detection:
    bbox: Tuple[int, int, int, int]
    conf: float
    label: str


class Track:
    def __init__(self, track_id: int, det: Detection, ts: float) -> None:
        self.id = track_id
        self.bbox = det.bbox
        self.conf = det.conf
        self.label = det.label
        self.last_ts = ts
        self.prev_center: Optional[Tuple[int, int]] = None
        self.center = _center(det.bbox)
        self.misses = 0
        self.color_name: Optional[str] = None

        self.speed_side_a: Optional[int] = None
        self.speed_side_b: Optional[int] = None
        self.speed_time_a: Optional[float] = None
        self.speed_time_b: Optional[float] = None
        self.speed_last_report = 0.0
        self.last_speed_kmh: Optional[float] = None
        self.last_speed_ts = 0.0
        self.over_speed = False

    def update(self, det: Detection, ts: float) -> None:
        self.misses = 0
        self.prev_center = self.center
        self.bbox = det.bbox
        self.conf = det.conf
        self.label = det.label
        self.center = _center(det.bbox)
        self.last_ts = ts


class SimpleTracker:
    def __init__(self, iou_thresh: float, max_misses: int) -> None:
        self.iou_thresh = iou_thresh
        self.max_misses = max_misses
        self.tracks: Dict[int, Track] = {}
        self.next_id = 1

    def update(self, detections: List[Detection], ts: float) -> List[Track]:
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
                track.update(detections[best_idx], ts)
                used.add(best_idx)
            else:
                track.misses += 1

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


def _detect_vehicles(model: "YOLO", image: "np.ndarray") -> List[Detection]:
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
        if label not in VEHICLE_LABELS:
            continue
        x1, y1, x2, y2 = map(int, xyxy)
        output.append(Detection(bbox=(x1, y1, x2, y2), conf=float(conf), label=label))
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


def _estimate_color(frame: "np.ndarray", bbox: Tuple[int, int, int, int]) -> str:
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = bbox
    x1 = max(0, min(w - 1, x1))
    x2 = max(0, min(w, x2))
    y1 = max(0, min(h - 1, y1))
    y2 = max(0, min(h, y2))
    if x2 <= x1 or y2 <= y1:
        return "n/a"
    roi = frame[y1:y2, x1:x2]
    if roi.size == 0:
        return "n/a"
    roi = cv2.resize(roi, (40, 40))
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    mean_h = float(np.mean(hsv[:, :, 0]))
    mean_s = float(np.mean(hsv[:, :, 1]))
    mean_v = float(np.mean(hsv[:, :, 2]))

    if mean_v < 50:
        return "black"
    if mean_s < 25 and mean_v > 200:
        return "white"
    if mean_s < 25:
        return "gray"

    if mean_h < 10 or mean_h >= 170:
        return "red"
    if mean_h < 25:
        return "orange"
    if mean_h < 35:
        return "yellow"
    if mean_h < 85:
        return "green"
    if mean_h < 130:
        return "blue"
    if mean_h < 160:
        return "purple"
    return "other"


def _draw_overlay(
    frame: "np.ndarray",
    tracks: List[Track],
    speed_line_a: Tuple[int, int, int, int],
    speed_line_b: Tuple[int, int, int, int],
    flow_line: Tuple[int, int, int, int],
    parking_zones: List[Tuple[int, int, int, int]],
    now: float,
) -> None:
    if SHOW_LINES:
        cv2.line(frame, (flow_line[0], flow_line[1]), (flow_line[2], flow_line[3]), (255, 255, 0), 2)
        cv2.line(frame, (speed_line_a[0], speed_line_a[1]), (speed_line_a[2], speed_line_a[3]), (0, 255, 255), 2)
        cv2.line(frame, (speed_line_b[0], speed_line_b[1]), (speed_line_b[2], speed_line_b[3]), (0, 255, 255), 2)
    if SHOW_ZONES:
        for zone in parking_zones:
            cv2.rectangle(frame, (zone[0], zone[1]), (zone[2], zone[3]), (255, 0, 255), 2)

    for tr in tracks:
        x1, y1, x2, y2 = tr.bbox
        color = (0, 200, 0)
        if tr.over_speed and tr.last_speed_kmh is not None:
            color = (0, 0, 255)
        cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
        conf_text = f"{tr.conf:.2f}"
        color_text = tr.color_name or "n/a"
        label = f"{tr.label}#{tr.id} {conf_text} {color_text}"
        if tr.last_speed_kmh is not None and (now - tr.last_speed_ts) <= SPEED_DISPLAY_SECONDS:
            label = f"{label} {tr.last_speed_kmh:.1f}km/h"
            if tr.over_speed:
                label = f"{label} OVER"
        cv2.putText(
            frame,
            label,
            (x1, max(20, y1 - 8)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.5,
            color,
            2,
            cv2.LINE_AA,
        )
    cv2.putText(
        frame,
        f"Total vehicles: {len(tracks)}",
        (12, 24),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.7,
        (255, 255, 255),
        2,
        cv2.LINE_AA,
    )


def _frame_loop() -> None:
    global _LATEST_JPG
    global _LATEST_STATE
    if YOLO is None:
        _log("Ultralytics not installed. pip install ultralytics")
        return
    candidates = resolve_model_path(MODEL_PATH, MODEL_FALLBACKS, allow_basename_download=True)
    model = None
    active_model_source = ""
    for cand in candidates:
        if os.path.exists(cand):
            _log(f"Loading model: {cand}")
        else:
            _log(f"Loading model (auto-download if needed): {cand}")
        try:
            model = YOLO(cand)
            active_model_source = cand
            names = getattr(model, "names", None)
            if names:
                _log(f"Model classes: {names}")
            break
        except Exception as exc:  # pragma: no cover
            _log(f"Failed to load model {cand}: {exc}")
            model = None
    if model is None:
        _log("All model load attempts failed.")
        return
    tracker = SimpleTracker(TRACK_IOU, TRACK_MAX_MISSES)
    fallback_flow = _parse_line(FLOW_LINE, (0.1, 0.6, 0.9, 0.6))
    fallback_a = _parse_line(SPEED_LINE_A, (0.2, 0.45, 0.8, 0.45))
    fallback_b = _parse_line(SPEED_LINE_B, (0.2, 0.65, 0.8, 0.65))
    zones = _parse_zones(PARKING_ZONES)

    interval = 1.0 / max(1.0, OVERLAY_FPS)
    current_capture_url = str(CAPTURE_URL or "").strip()
    current_stream_url = str(STREAM_URL or "").strip()
    last_device_sync = 0.0
    use_stream_input = TRAFFIC_OVERLAY_INPUT_MODE == "stream" and bool(current_stream_url)
    if TRAFFIC_OVERLAY_INPUT_MODE == "stream" and (not current_stream_url):
        _log("TRAFFIC_OVERLAY_INPUT_MODE=stream but stream url is empty; fallback to capture.")
    stream_iter = _mjpeg_frames(current_stream_url) if use_stream_input else None
    _log(f"Overlay stream: http://{OVERLAY_HOST}:{OVERLAY_PORT}/stream")
    if use_stream_input:
        _log(f"Input mode=stream, stream source: {current_stream_url}")
    else:
        _log(f"Input mode=capture, capture source: {current_capture_url}")
    _log(
        f"Overlay model={os.path.basename(active_model_source or MODEL_PATH)}, "
        f"enhance={IMAGE_ENHANCE}, pipeline={IMAGE_PIPELINE}"
    )

    while True:
        loop_begin = time.time()
        now = loop_begin
        if now - last_device_sync >= DEVICE_SYNC_EVERY:
            changed, next_capture, next_stream = _sync_source_from_backend(
                current_capture_url,
                current_stream_url,
            )
            last_device_sync = now
            if changed:
                prev_stream = current_stream_url
                current_capture_url = str(next_capture or current_capture_url).strip()
                current_stream_url = str(next_stream or current_stream_url).strip()
                next_use_stream = TRAFFIC_OVERLAY_INPUT_MODE == "stream" and bool(current_stream_url)
                if next_use_stream:
                    stream_iter = _mjpeg_frames(current_stream_url)
                else:
                    stream_iter = None
                use_stream_input = next_use_stream
                mode_label = "stream" if use_stream_input else "capture"
                _log(
                    f"Traffic source synced ({mode_label}): "
                    f"stream={current_stream_url or '-'} "
                    f"capture={current_capture_url or '-'}"
                )
                if prev_stream != current_stream_url:
                    tracker = SimpleTracker(TRACK_IOU, TRACK_MAX_MISSES)

        if use_stream_input and stream_iter is not None:
            try:
                jpg = next(stream_iter)
            except Exception:
                jpg = None
        else:
            jpg = _capture_frame(current_capture_url)
        if not jpg:
            time.sleep(0.05 if use_stream_input else 0.2)
            continue
        img = _decode_jpeg(jpg)
        if img is None:
            continue

        model_img, _ = enhance_for_cnn(
            img,
            enabled=IMAGE_ENHANCE,
            auto_gamma=ENHANCE_AUTO_GAMMA,
            clahe=ENHANCE_CLAHE,
            denoise=ENHANCE_DENOISE,
            sharpen=ENHANCE_SHARPEN,
        )

        h, w = img.shape[:2]
        flow_line = _scale_line(fallback_flow, w, h)
        speed_line_a = _scale_line(fallback_a, w, h)
        speed_line_b = _scale_line(fallback_b, w, h)
        parking_zones = [_scale_zone(z, w, h) for z in zones]

        detections = _detect_vehicles(model, model_img)
        tracks = tracker.update(detections, now)
        visible_tracks = [tr for tr in tracks if int(getattr(tr, "misses", 0)) <= 0]

        for tr in tracks:
            if tr.prev_center is None:
                continue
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
                    speed_kmh = (SPEED_DISTANCE_M / dt) * 3.6
                    tr.last_speed_kmh = speed_kmh
                    tr.last_speed_ts = now
                    tr.over_speed = speed_kmh >= SPEED_LIMIT_KMH
                    tr.speed_last_report = now
                    tr.speed_time_a = None
                    tr.speed_time_b = None

            tr.color_name = _estimate_color(img, tr.bbox)

        _draw_overlay(
            img,
            visible_tracks,
            speed_line_a,
            speed_line_b,
            flow_line,
            parking_zones,
            now,
        )
        ok, encoded = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), OVERLAY_JPEG_QUALITY])
        if ok:
            with _LOCK:
                _LATEST_JPG = encoded.tobytes()
                _LATEST_STATE = {
                    "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now)),
                    "vehicle_count": int(len(visible_tracks)),
                    "track_ids": [int(tr.id) for tr in visible_tracks],
                    "input_mode": TRAFFIC_OVERLAY_INPUT_MODE,
                    "capture_url": current_capture_url,
                    "stream_url": current_stream_url,
                    "device_id": str(TRAFFIC_DEVICE_ID or "").strip(),
                }

        elapsed = time.time() - loop_begin
        if elapsed < interval:
            time.sleep(interval - elapsed)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path.startswith("/capture"):
            with _LOCK:
                jpg = _LATEST_JPG
            if not jpg:
                self.send_response(503)
                self.end_headers()
                self.wfile.write(b"no frame yet")
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(jpg)))
            self.end_headers()
            self.wfile.write(jpg)
            return

        if self.path.startswith("/stream"):
            self.send_response(200)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Pragma", "no-cache")
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            try:
                while True:
                    with _LOCK:
                        jpg = _LATEST_JPG
                    if not jpg:
                        time.sleep(0.1)
                        continue
                    self.wfile.write(b"--frame\r\n")
                    self.wfile.write(b"Content-Type: image/jpeg\r\n")
                    self.wfile.write(f"Content-Length: {len(jpg)}\r\n\r\n".encode("utf-8"))
                    self.wfile.write(jpg)
                    self.wfile.write(b"\r\n")
                    time.sleep(1.0 / max(1.0, OVERLAY_FPS))
            except Exception:
                return

        if self.path.startswith("/health"):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
            return

        if self.path.startswith("/state"):
            with _LOCK:
                payload = dict(_LATEST_STATE or {})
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
        self.end_headers()

    def log_message(self, format, *args):  # noqa: A003
        return


def main() -> None:
    t = threading.Thread(target=_frame_loop, daemon=True)
    t.start()
    # Use threaded HTTP server so /stream does not block /state polling requests.
    server = ThreadingHTTPServer((OVERLAY_HOST, OVERLAY_PORT), Handler)
    server.serve_forever()


if __name__ == "__main__":
    main()
