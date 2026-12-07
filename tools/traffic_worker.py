"""
Traffic worker - plate recognition (CPU-friendly).

Requirements (install on your PC):
  pip install ultralytics opencv-python requests numpy paddleocr

Notes:
  - You need a license-plate detection model (YOLO) weight file.
    Set PLATE_MODEL_PATH to your .pt path (e.g. models/plate.pt).
  - This worker pulls MJPEG stream from ESP32-CAM and reports to Django /api/event/.
"""
from __future__ import annotations

import base64
import io
import os
import re
import sys
import time
from collections import Counter, deque
from dataclasses import dataclass
from typing import Dict, Iterable, Optional, Tuple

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
    from paddleocr import PaddleOCR
except Exception:  # pragma: no cover
    PaddleOCR = None

try:
    import easyocr
except Exception:  # pragma: no cover
    easyocr = None

try:
    from cnocr import CnOcr
except Exception:  # pragma: no cover
    CnOcr = None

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


def _parse_int_set(value: str, default: set[int]) -> set[int]:
    raw = str(value or "").strip()
    if not raw:
        return set(default)
    vals: set[int] = set()
    for part in re.split(r"[,\s;|]+", raw):
        token = part.strip()
        if not token:
            continue
        try:
            vals.add(int(token))
        except ValueError:
            continue
    return vals or set(default)


def _normalize_capture_url(value: str, fallback: str = "") -> str:
    url = str(value or "").strip()
    if not url:
        return str(fallback or "").strip()
    # Recover malformed values like "http://:9100/capture".
    if "://:" in url:
        url = url.replace("://:", "://127.0.0.1:", 1)
    return url


# ======================
# Config (edit here)
# ======================
DEVICE_ID = os.getenv("TRAFFIC_DEVICE_ID", os.getenv("DEVICE_ID", "CAM-001"))
ESP32_CAM_IP = os.getenv("ESP32_CAM_IP", "172.22.14.90")
STREAM_URL = os.getenv("TRAFFIC_STREAM_URL", f"http://{ESP32_CAM_IP}:81/stream")
# Input mode:
# - capture: poll /capture snapshots (lower edge-device pressure)
# - stream: read continuous MJPEG /stream frames (smoother)
_TRAFFIC_INPUT_MODE_RAW = (os.getenv("TRAFFIC_INPUT_MODE") or "").strip().lower()
if _TRAFFIC_INPUT_MODE_RAW in {"capture", "snapshot"}:
    USE_CAPTURE = True
elif _TRAFFIC_INPUT_MODE_RAW in {"stream", "mjpeg"}:
    USE_CAPTURE = False
else:
    # Backward-compatible fallback when TRAFFIC_INPUT_MODE is not set.
    USE_CAPTURE = _as_bool(os.getenv("TRAFFIC_USE_CAPTURE"), True)
TRAFFIC_INPUT_MODE = "capture" if USE_CAPTURE else "stream"
CAPTURE_URL = os.getenv("TRAFFIC_CAPTURE_URL") or os.getenv(
    "CAPTURE_URL", STREAM_URL.replace("/stream", "/capture")
)
CAPTURE_URL = _normalize_capture_url(CAPTURE_URL, STREAM_URL.replace("/stream", "/capture"))
API_URL = "http://127.0.0.1:8000/api/event/"
INGEST_TOKEN = (
    os.getenv("EVENT_INGEST_TOKEN")
    or os.getenv("INGEST_API_TOKEN")
    or os.getenv("INGEST_TOKEN")
    or ""
).strip()

# Path to license plate detection model (YOLO .pt)
PROFILE_TASK = "plate"
PROFILE_PLATE_PATH = get_profile_value(PROFILE_TASK, "model_path", "models/plate.pt")
PLATE_MODEL_PATH = os.getenv("PLATE_MODEL_PATH", PROFILE_PLATE_PATH)
PROFILE_PLATE_FALLBACK = get_profile_value(PROFILE_TASK, "model_fallback", "models/plate.pt")
PLATE_MODEL_FALLBACKS = [
    os.getenv("PLATE_MODEL_FALLBACK", "").strip() or PROFILE_PLATE_FALLBACK,
]

# Process settings
PROCESS_EVERY_SECONDS = max(
    0.1,
    min(30.0, _as_float(os.getenv("TRAFFIC_PROCESS_EVERY"), 2.0)),
)  # analyze frame interval
STREAM_RECONNECT_SECONDS = max(
    0.2,
    min(30.0, _as_float(os.getenv("TRAFFIC_STREAM_RECONNECT_SECONDS"), 2.0)),
)
PROFILE_PLATE_CONF = get_profile_value(PROFILE_TASK, "conf", 0.35)
PLATE_CONF = _as_float(os.getenv("PLATE_CONF"), PROFILE_PLATE_CONF)  # YOLO conf threshold
PROFILE_PLATE_IMGSZ = get_profile_value(PROFILE_TASK, "imgsz", 640)
PLATE_IMGSZ = _as_int(os.getenv("PLATE_IMGSZ"), PROFILE_PLATE_IMGSZ)
PROFILE_ENHANCE = bool(get_profile_value(PROFILE_TASK, "enhance", True))
IMAGE_ENHANCE = _as_bool(os.getenv("PLATE_IMAGE_ENHANCE"), PROFILE_ENHANCE)
IMAGE_PIPELINE = os.getenv("PLATE_IMAGE_PIPELINE", "gamma,clahe,denoise,sharpen")
_PIPELINE_STEPS = {s.strip().lower() for s in IMAGE_PIPELINE.split(",") if s.strip()}
ENHANCE_AUTO_GAMMA = "gamma" in _PIPELINE_STEPS
ENHANCE_CLAHE = "clahe" in _PIPELINE_STEPS
ENHANCE_DENOISE = "denoise" in _PIPELINE_STEPS
ENHANCE_SHARPEN = "sharpen" in _PIPELINE_STEPS
MODEL_PROFILE_NAME = (os.getenv("MODEL_PROFILE", "") or "").strip() or "default"
OCR_CONF = _as_float(os.getenv("PLATE_OCR_CONF"), 0.55)  # OCR confidence threshold
OCR_RECALIBRATE_ENABLED = _as_bool(os.getenv("PLATE_OCR_RECALIBRATE_ENABLED"), True)
OCR_RECAL_W_OCR = max(0.0, min(1.0, _as_float(os.getenv("PLATE_OCR_RECAL_W_OCR"), 0.70)))
OCR_RECAL_W_DET = max(0.0, min(1.0, _as_float(os.getenv("PLATE_OCR_RECAL_W_DET"), 0.20)))
OCR_RECAL_W_ASSOC = max(0.0, min(1.0, _as_float(os.getenv("PLATE_OCR_RECAL_W_ASSOC"), 0.05)))
OCR_RECAL_W_QUALITY = max(0.0, min(1.0, _as_float(os.getenv("PLATE_OCR_RECAL_W_QUALITY"), 0.05)))
OCR_RECAL_MIN_QUALITY = max(
    0.0,
    min(1.0, _as_float(os.getenv("PLATE_OCR_RECAL_MIN_QUALITY"), 0.18)),
)
PLATE_COOLDOWN_SECONDS = _as_float(os.getenv("PLATE_COOLDOWN"), 60.0)  # avoid duplicate reports of same plate
OCR_BACKEND = os.getenv("OCR_BACKEND", "ensemble")  # ensemble | easyocr | cnocr | paddle
DEBUG_EVERY_FRAMES = 10          # log every N processed frames
DEBUG_OCR = True                # log OCR results when plates found
DEBUG_SAVE_CROPS = True         # save plate crops for inspection
DEBUG_CROP_DIR = "media/plate_debug"
VOTE_WINDOW = max(3, _as_int(os.getenv("PLATE_VOTE_WINDOW"), 12))  # recent vote window
VOTE_MIN_COUNT = max(1, _as_int(os.getenv("PLATE_VOTE_MIN_COUNT"), 3))  # min votes to report
PLATE_ENABLE_VOTE = _as_bool(os.getenv("PLATE_ENABLE_VOTE"), False)
PLATE_MODE = os.getenv("PLATE_MODE", "mixed").lower()  # cn | mixed | global
if PLATE_MODE not in ("cn", "mixed", "global"):
    PLATE_MODE = "mixed"
_default_min_len = 7 if PLATE_MODE == "cn" else 4
_default_max_len = 8 if PLATE_MODE == "cn" else 10
try:
    MIN_PLATE_LEN = int(os.getenv("PLATE_MIN_LEN", str(_default_min_len)))
except (TypeError, ValueError):
    MIN_PLATE_LEN = _default_min_len
try:
    MAX_PLATE_LEN = int(os.getenv("PLATE_MAX_LEN", str(_default_max_len)))
except (TypeError, ValueError):
    MAX_PLATE_LEN = _default_max_len
REQUIRE_ALPHA = _as_bool(os.getenv("PLATE_REQUIRE_ALPHA"), PLATE_MODE == "global")
REQUIRE_DIGIT = _as_bool(os.getenv("PLATE_REQUIRE_DIGIT"), False)
MIN_ALPHA_COUNT = max(0, _as_int(os.getenv("PLATE_MIN_ALPHA_COUNT"), 0))
MIN_DIGIT_COUNT = max(0, _as_int(os.getenv("PLATE_MIN_DIGIT_COUNT"), 0))
PLATE_REGION_HINT_RAW = os.getenv("PLATE_REGION_HINT", "")
PLATE_CN_TAIL_REQUIRE_ALPHA = _as_bool(os.getenv("PLATE_CN_TAIL_REQUIRE_ALPHA"), False)
PLATE_CN_TAIL_MIN_DIGITS = max(0, _as_int(os.getenv("PLATE_CN_TAIL_MIN_DIGITS"), 1))
PLATE_CANDIDATE_TAILS_RAW = os.getenv("PLATE_CANDIDATE_TAILS", "")
PLATE_DEMO_FORCE_CANDIDATE = _as_bool(os.getenv("PLATE_DEMO_FORCE_CANDIDATE"), False)
PLATE_CORRECTION_MAP_RAW = os.getenv("PLATE_CORRECTION_MAP", "")
PLATE_FORCE_REGION_HINT = _as_bool(os.getenv("PLATE_FORCE_REGION_HINT"), True)
PLATE_STABLE_MIN_COUNT = max(1, _as_int(os.getenv("PLATE_STABLE_MIN_COUNT"), 2))
PLATE_TEXT_CONFIRM_WINDOW = max(1.0, _as_float(os.getenv("PLATE_TEXT_CONFIRM_WINDOW"), 8.0))
PLATE_TEXT_CONFIRM_COUNT = max(1, _as_int(os.getenv("PLATE_TEXT_CONFIRM_COUNT"), 2))
PLATE_REGION_LOCK = _as_bool(os.getenv("PLATE_REGION_LOCK"), False)
PLATE_REGION_LOCK_STRICT = _as_bool(os.getenv("PLATE_REGION_LOCK_STRICT"), False)
PLATE_REGION_ALIAS_LEADS_RAW = os.getenv("PLATE_REGION_ALIAS_LEADS", "")
ALLOWLIST_FULL = (
    "ABCDEFGHJKLNPQRSTUVWXYZ0123456789"
    "\u4eac\u6caa\u6d59\u82cf\u7ca4\u9c81\u664b\u5180\u8c6b\u5ddd\u6e1d"
    "\u8fbd\u5409\u9ed1\u7696\u9102\u6e58\u8d63\u95fd\u9655\u7518\u5b81"
    "\u9752\u743c\u8d35\u4e91\u6842\u8499\u85cf\u65b0\u6d25"
)
ALLOWLIST_PROVINCE = (
    "\u4eac\u6caa\u6d59\u82cf\u7ca4\u9c81\u664b\u5180\u8c6b\u5ddd\u6e1d"
    "\u8fbd\u5409\u9ed1\u7696\u9102\u6e58\u8d63\u95fd\u9655\u7518\u5b81"
    "\u9752\u743c\u8d35\u4e91\u6842\u8499\u85cf\u65b0\u6d25"
)
ALLOWLIST_LETTER = "ABCDEFGHJKLNPQRSTUVWXYZ"
ALLOWLIST_TAIL = "ABCDEFGHJKLNPQRSTUVWXYZ0123456789"
PLATE_ALLOWLIST = os.getenv("PLATE_ALLOWLIST", "")
if PLATE_ALLOWLIST:
    ALLOWLIST_FULL = PLATE_ALLOWLIST

WORKER_CONFIG_URL = os.getenv(
    "TRAFFIC_WORKER_CONFIG_URL",
    "http://127.0.0.1:8000/api/worker-config/?scope=traffic",
)
WORKER_CONFIG_EVERY = _as_float(os.getenv("TRAFFIC_CONFIG_EVERY"), 10.0)
WORKER_CONFIG_TIMEOUT = _as_float(os.getenv("TRAFFIC_CONFIG_TIMEOUT"), 5.0)
WORKER_CONFIG_ENABLED = _as_bool(os.getenv("TRAFFIC_CONFIG_ENABLED"), True)

# plate box filter
PLATE_MIN_WIDTH = 60
PLATE_MIN_HEIGHT = 18
PLATE_ASPECT_MIN = 2.0
PLATE_ASPECT_MAX = 7.0
PLATE_PAD_RATIO = 0.12
PLATE_MIN_AREA = _as_int(os.getenv("PLATE_MIN_AREA"), 1600)
PLATE_TOPK = max(1, _as_int(os.getenv("PLATE_TOPK"), 3))
PLATE_MIN_Y_RATIO = _as_float(os.getenv("PLATE_MIN_Y_RATIO"), 0.35)
PLATE_REQUIRE_VEHICLE_ASSOC = _as_bool(os.getenv("PLATE_REQUIRE_VEHICLE_ASSOC"), True)
PLATE_VEHICLE_MODEL_PATH = os.getenv("PLATE_VEHICLE_MODEL_PATH", "models/yolov8n.pt")
PLATE_VEHICLE_MODEL_FALLBACKS = [os.getenv("PLATE_VEHICLE_MODEL_FALLBACK", "").strip()]
PLATE_VEHICLE_CONF = max(0.01, min(0.99, _as_float(os.getenv("PLATE_VEHICLE_CONF"), 0.22)))
PLATE_VEHICLE_IMGSZ = max(320, min(1600, _as_int(os.getenv("PLATE_VEHICLE_IMGSZ"), 960)))
PLATE_VEHICLE_CLASSES = _parse_int_set(
    os.getenv("PLATE_VEHICLE_CLASSES", "2,3,5,7"),
    {2, 3, 5, 7},
)
PLATE_VEHICLE_PAD_RATIO = max(0.0, min(0.4, _as_float(os.getenv("PLATE_VEHICLE_PAD_RATIO"), 0.10)))
PLATE_ASSOC_MIN_REL_Y = max(0.05, min(0.95, _as_float(os.getenv("PLATE_ASSOC_MIN_REL_Y"), 0.35)))
PLATE_ASSOC_MAX_REL_Y = max(0.30, min(1.20, _as_float(os.getenv("PLATE_ASSOC_MAX_REL_Y"), 1.05)))
PLATE_ASSOC_MIN_AREA_RATIO = max(0.0002, min(0.10, _as_float(os.getenv("PLATE_ASSOC_MIN_AREA_RATIO"), 0.0012)))
PLATE_ASSOC_MAX_AREA_RATIO = max(0.02, min(0.80, _as_float(os.getenv("PLATE_ASSOC_MAX_AREA_RATIO"), 0.20)))

# ======================

ACTIVE_MODEL_SOURCE = ""
ACTIVE_VEHICLE_MODEL_SOURCE = ""
_LAST_CONFIG_FETCH = 0.0


@dataclass
class PlateResult:
    text: str
    conf: float
    box: Tuple[int, int, int, int]


def _log(msg: str) -> None:
    print(time.strftime("[%H:%M:%S] "), msg)


def _maybe_refresh_worker_config(now: float) -> None:
    global PROCESS_EVERY_SECONDS
    global PLATE_CONF
    global PLATE_IMGSZ
    global OCR_CONF
    global OCR_RECALIBRATE_ENABLED
    global OCR_RECAL_W_OCR
    global OCR_RECAL_W_DET
    global OCR_RECAL_W_ASSOC
    global OCR_RECAL_W_QUALITY
    global OCR_RECAL_MIN_QUALITY
    global PLATE_COOLDOWN_SECONDS
    global IMAGE_ENHANCE
    global _LAST_CONFIG_FETCH
    if not WORKER_CONFIG_ENABLED or not WORKER_CONFIG_URL:
        return
    if now - _LAST_CONFIG_FETCH < WORKER_CONFIG_EVERY:
        return
    _LAST_CONFIG_FETCH = now

    try:
        resp = requests.get(
            WORKER_CONFIG_URL,
            timeout=WORKER_CONFIG_TIMEOUT,
            headers={"Connection": "close"},
        )
        if resp.status_code != 200:
            return
        data = resp.json() if resp.content else {}
    except Exception:
        return

    payload = {}
    if isinstance(data, dict):
        payload = data.get("resolved") or data.get("payload") or {}
    if not isinstance(payload, dict):
        return

    changed = []
    new_process = _as_float(payload.get("process_every_seconds"), PROCESS_EVERY_SECONDS)
    if new_process != PROCESS_EVERY_SECONDS:
        PROCESS_EVERY_SECONDS = max(0.1, min(30.0, new_process))
        changed.append(f"process={PROCESS_EVERY_SECONDS:.2f}s")

    new_plate_conf = _as_float(payload.get("plate_conf"), PLATE_CONF)
    if new_plate_conf != PLATE_CONF:
        PLATE_CONF = max(0.01, min(0.99, new_plate_conf))
        changed.append(f"plate_conf={PLATE_CONF:.2f}")

    new_plate_imgsz = _as_int(payload.get("plate_imgsz"), PLATE_IMGSZ)
    if new_plate_imgsz != PLATE_IMGSZ:
        PLATE_IMGSZ = max(320, min(1600, new_plate_imgsz))
        changed.append(f"plate_imgsz={PLATE_IMGSZ}")

    new_ocr_conf = _as_float(payload.get("ocr_conf"), OCR_CONF)
    if new_ocr_conf != OCR_CONF:
        OCR_CONF = max(0.01, min(1.0, new_ocr_conf))
        changed.append(f"ocr_conf={OCR_CONF:.2f}")

    new_recal = _as_bool(payload.get("ocr_recalibrate_enabled"), OCR_RECALIBRATE_ENABLED)
    if new_recal != OCR_RECALIBRATE_ENABLED:
        OCR_RECALIBRATE_ENABLED = new_recal
        changed.append(f"ocr_recal={OCR_RECALIBRATE_ENABLED}")

    new_w_ocr = _as_float(payload.get("ocr_recal_w_ocr"), OCR_RECAL_W_OCR)
    if new_w_ocr != OCR_RECAL_W_OCR:
        OCR_RECAL_W_OCR = max(0.0, min(1.0, new_w_ocr))
        changed.append(f"ocr_w={OCR_RECAL_W_OCR:.2f}")

    new_w_det = _as_float(payload.get("ocr_recal_w_det"), OCR_RECAL_W_DET)
    if new_w_det != OCR_RECAL_W_DET:
        OCR_RECAL_W_DET = max(0.0, min(1.0, new_w_det))
        changed.append(f"det_w={OCR_RECAL_W_DET:.2f}")

    new_w_assoc = _as_float(payload.get("ocr_recal_w_assoc"), OCR_RECAL_W_ASSOC)
    if new_w_assoc != OCR_RECAL_W_ASSOC:
        OCR_RECAL_W_ASSOC = max(0.0, min(1.0, new_w_assoc))
        changed.append(f"assoc_w={OCR_RECAL_W_ASSOC:.2f}")

    new_w_quality = _as_float(payload.get("ocr_recal_w_quality"), OCR_RECAL_W_QUALITY)
    if new_w_quality != OCR_RECAL_W_QUALITY:
        OCR_RECAL_W_QUALITY = max(0.0, min(1.0, new_w_quality))
        changed.append(f"quality_w={OCR_RECAL_W_QUALITY:.2f}")

    new_min_quality = _as_float(payload.get("ocr_recal_min_quality"), OCR_RECAL_MIN_QUALITY)
    if new_min_quality != OCR_RECAL_MIN_QUALITY:
        OCR_RECAL_MIN_QUALITY = max(0.0, min(1.0, new_min_quality))
        changed.append(f"ocr_min_q={OCR_RECAL_MIN_QUALITY:.2f}")

    new_cooldown = _as_float(payload.get("plate_cooldown_seconds"), PLATE_COOLDOWN_SECONDS)
    if new_cooldown != PLATE_COOLDOWN_SECONDS:
        PLATE_COOLDOWN_SECONDS = max(1.0, min(600.0, new_cooldown))
        changed.append(f"plate_cd={PLATE_COOLDOWN_SECONDS:.0f}s")

    new_enhance = _as_bool(payload.get("image_enhance"), IMAGE_ENHANCE)
    if new_enhance != IMAGE_ENHANCE:
        IMAGE_ENHANCE = new_enhance
        changed.append(f"enhance={IMAGE_ENHANCE}")

    if changed:
        _log("Worker config updated: " + ", ".join(changed))


def _ensure_dir(path: str) -> None:
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        pass


def _clean_plate(text: str) -> str:
    if not text:
        return ""
    text = text.upper()
    # Keep Chinese chars, letters, digits
    text = re.sub(r"[^0-9A-Z\u4e00-\u9fff]", "", text)
    return text


def _has_cn_char(text: str) -> bool:
    return re.search(r"[\u4e00-\u9fff]", text or "") is not None


def _starts_with_cn(text: str) -> bool:
    return re.match(r"^[\u4e00-\u9fff]", text or "") is not None


def _strip_cn(text: str) -> str:
    return re.sub(r"[\u4e00-\u9fff]", "", text or "")


def _region_hint_prefix() -> str:
    hint = _clean_plate(PLATE_REGION_HINT_RAW or "")
    if not hint:
        return ""
    if _starts_with_cn(hint) and len(hint) >= 2 and re.match(r"^[A-Z]$", hint[1]):
        return hint[:2]
    if _starts_with_cn(hint):
        return hint[:1]
    province_map = {
        "BJ": "\u4eac",  # 京
        "SH": "\u6caa",  # 沪
        "ZJ": "\u6d59",  # 浙
        "JS": "\u82cf",  # 苏
        "GD": "\u7ca4",  # 粤
        "SD": "\u9c81",  # 鲁
        "SX": "\u664b",  # 晋
        "HE": "\u5180",  # 冀
        "HA": "\u8c6b",  # 豫
        "SC": "\u5ddd",  # 川
        "CQ": "\u6e1d",  # 渝
        "LN": "\u8fbd",  # 辽
        "JL": "\u5409",  # 吉
        "HL": "\u9ed1",  # 黑
        "AH": "\u7696",  # 皖
        "HB": "\u9102",  # 鄂
        "HN": "\u6e58",  # 湘
        "JX": "\u8d63",  # 赣
        "FJ": "\u95fd",  # 闽
        "SN": "\u9655",  # 陕
        "GS": "\u7518",  # 甘
        "NX": "\u5b81",  # 宁
        "QH": "\u9752",  # 青
        "HI": "\u743c",  # 琼
        "GZ": "\u8d35",  # 贵
        "YN": "\u4e91",  # 云
        "GX": "\u6842",  # 桂
        "NM": "\u8499",  # 蒙
        "XZ": "\u85cf",  # 藏
        "XJ": "\u65b0",  # 新
        "TJ": "\u6d25",  # 津
    }
    if len(hint) >= 3:
        p = hint[:2]
        c = hint[2]
        if p in province_map and re.match(r"^[A-Z]$", c):
            return province_map[p] + c
    if len(hint) >= 2:
        p = hint[:2]
        if p in province_map:
            return province_map[p]
    return ""


def _apply_region_hint(text: str) -> str:
    clean = _clean_plate(text)
    if not clean or _starts_with_cn(clean):
        return clean
    hint = _region_hint_prefix()
    if not hint:
        return clean
    tail = _strip_cn(clean)
    if not tail:
        return clean
    # For 5-char tail, require at least one letter to reduce numeric-noise false positives.
    if len(hint) >= 2 and len(tail) >= 6:
        return hint[:2] + tail[-6:]
    if len(hint) >= 2 and len(tail) >= 5 and any(ch.isalpha() for ch in tail):
        return hint[:2] + tail[-5:]
    if len(hint) == 1 and len(tail) >= 6 and re.match(r"^[A-Z][A-Z0-9]{5}$", tail[-6:]):
        return hint + tail[-6:]
    return clean


def _force_region_hint(text: str) -> str:
    clean = _clean_plate(text)
    hint = _region_hint_prefix()
    if len(hint) < 2:
        return clean
    # If OCR already produced the exact province+city prefix, keep it.
    # This avoids duplicated city letter like "浙BBJD017".
    if _starts_with_cn(clean) and len(clean) >= 2 and clean[:2] == hint[:2]:
        return clean
    tail = _strip_cn(clean)
    if len(tail) >= 6:
        core = tail[-6:]
        if re.match(r"^[A-Z][A-Z0-9]{5}$", core) and core[0] == hint[1]:
            return hint[:2] + core[1:]
        return hint[:2] + core
    if len(tail) >= 5 and any(ch.isalpha() for ch in tail):
        return hint[:2] + tail[-5:]
    return clean


def _region_alias_leads() -> set[str]:
    values: set[str] = set()
    for raw in str(PLATE_REGION_ALIAS_LEADS_RAW or "").split(","):
        token = _clean_plate(raw).strip()
        if token and len(token) == 1 and re.match(r"^[A-Z0-9]$", token):
            values.add(token)
    return values


def _apply_region_lock(text: str) -> str:
    clean = _clean_plate(text)
    if not clean or not PLATE_REGION_LOCK:
        return clean
    hint = _region_hint_prefix()
    if len(hint) < 2:
        return clean

    # CN plate result: require/keep configured province prefix.
    if _starts_with_cn(clean):
        if clean[:2] == hint[:2]:
            return clean
        return "" if PLATE_REGION_LOCK_STRICT else clean

    # Mixed/global result: if second char matches configured city code,
    # project to canonical CN prefix (e.g. EB4293K -> 娴橞4293K).
    tail = _strip_cn(clean)
    if len(tail) >= 6:
        city = tail[1]
        if city == hint[1]:
            aliases = _region_alias_leads()
            lead = tail[0]
            if not aliases or lead in aliases:
                candidate = hint[:2] + tail[2:]
                if _is_valid_plate(candidate):
                    return candidate

    return "" if PLATE_REGION_LOCK_STRICT else clean


def _candidate_tails() -> list[str]:
    tails = []
    for raw in str(PLATE_CANDIDATE_TAILS_RAW or "").split(";"):
        t = _strip_cn(_clean_plate(raw))
        if len(t) >= 5 and re.match(r"^[A-Z0-9]+$", t):
            tails.append(t[-5:])
    # keep order, remove duplicates
    dedup = []
    seen = set()
    for t in tails:
        if t in seen:
            continue
        seen.add(t)
        dedup.append(t)
    return dedup


def _correction_map() -> dict[str, str]:
    mapping: dict[str, str] = {}
    for raw in str(PLATE_CORRECTION_MAP_RAW or "").split(";"):
        item = raw.strip()
        if not item or "=" not in item:
            continue
        src, dst = item.split("=", 1)
        src_key = _strip_cn(_clean_plate(src))
        dst_tail = _strip_cn(_clean_plate(dst))
        if not src_key or not dst_tail:
            continue
        mapping[src_key] = dst_tail[-5:] if len(dst_tail) >= 5 else dst_tail
    return mapping


def _levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        cur = [i]
        for j, cb in enumerate(b, start=1):
            ins = cur[j - 1] + 1
            dele = prev[j] + 1
            rep = prev[j - 1] + (0 if ca == cb else 1)
            cur.append(min(ins, dele, rep))
        prev = cur
    return prev[-1]


def _apply_candidate_tail_hint(text: str) -> str:
    clean = _clean_plate(text)
    if not clean:
        return clean
    candidates = _candidate_tails()
    if not candidates:
        return clean
    tail = _strip_cn(clean)
    if not tail:
        return clean
    probe = tail[-5:] if len(tail) >= 5 else tail
    best_tail = ""
    best_dist = 999
    for cand in candidates:
        d = _levenshtein(probe, cand)
        if d < best_dist:
            best_dist = d
            best_tail = cand
    if best_tail and best_dist <= 2:
        prefix = _region_hint_prefix()
        if len(prefix) >= 2:
            return prefix[:2] + best_tail
    return clean


def _force_candidate_tail(text: str) -> str:
    clean = _clean_plate(text)
    if not clean or not PLATE_DEMO_FORCE_CANDIDATE:
        return clean
    raw_tail = _strip_cn(clean)
    if raw_tail:
        corr = _correction_map().get(raw_tail)
        if corr:
            prefix = _region_hint_prefix()
            if len(prefix) >= 2:
                return prefix[:2] + corr
            return corr
    if _is_valid_plate(clean):
        return clean
    candidates = _candidate_tails()
    if not candidates:
        return clean
    tail = raw_tail
    if not tail:
        return clean
    probe = tail[-5:] if len(tail) >= 5 else tail
    best_tail = ""
    best_dist = 999
    for cand in candidates:
        d = _levenshtein(probe, cand)
        if d < best_dist:
            best_dist = d
            best_tail = cand
    if best_tail:
        prefix = _region_hint_prefix()
        if len(prefix) >= 2:
            return prefix[:2] + best_tail
    return clean


def _use_cn_rules(text: str) -> bool:
    if PLATE_MODE == "cn":
        return True
    if PLATE_MODE == "global":
        return False
    return _starts_with_cn(text)


def _is_valid_plate(text: str) -> bool:
    if not text:
        return False
    text = _clean_plate(text)
    if _use_cn_rules(text):
        if len(text) < 7:
            return False
        # Basic China plate pattern: province + letter + 5~6 alnum
        pattern_7 = r"^[\u4e00-\u9fff][A-Z][A-Z0-9]{5}$"
        pattern_8 = r"^[\u4e00-\u9fff][A-Z][A-Z0-9]{6}$"
        valid = re.match(pattern_7, text) is not None or re.match(pattern_8, text) is not None
        if not valid:
            return False
        tail = text[2:]
        if PLATE_CN_TAIL_REQUIRE_ALPHA and not any(ch.isalpha() for ch in tail):
            return False
        if PLATE_CN_TAIL_MIN_DIGITS > 0:
            digit_count = sum(1 for ch in tail if ch.isdigit())
            if digit_count < PLATE_CN_TAIL_MIN_DIGITS:
                return False
        return True
    text = _strip_cn(text)
    if len(text) < MIN_PLATE_LEN or len(text) > MAX_PLATE_LEN:
        return False
    if re.match(r"^[A-Z0-9]+$", text) is None:
        return False
    alpha_count = sum(1 for ch in text if ch.isalpha())
    digit_count = sum(1 for ch in text if ch.isdigit())
    if REQUIRE_ALPHA and alpha_count <= 0:
        return False
    if REQUIRE_DIGIT and digit_count <= 0:
        return False
    if MIN_ALPHA_COUNT > 0 and alpha_count < MIN_ALPHA_COUNT:
        return False
    if MIN_DIGIT_COUNT > 0 and digit_count < MIN_DIGIT_COUNT:
        return False
    return True


def _score_plate(text: str) -> int:
    if not text:
        return 0
    text = _clean_plate(text)
    score = 0
    if _use_cn_rules(text):
        if len(text) in (7, 8):
            score += 2
        if re.match(r"^[\u4e00-\u9fff]$", text[:1]):
            score += 2
        if len(text) >= 2 and re.match(r"[A-Z]", text[1]):
            score += 1
        score += sum(1 for ch in text if re.match(r"[A-Z0-9\u4e00-\u9fff]", ch))
        if _is_valid_plate(text):
            score += 3
        return score

    text = _strip_cn(text)
    score += len(text)
    digits = sum(1 for ch in text if ch.isdigit())
    letters = sum(1 for ch in text if ch.isalpha())
    if digits:
        score += 1
    if letters:
        score += 1
    if _is_valid_plate(text):
        score += 2
    return score


def _normalize_plate(text: str) -> str:
    text = _clean_plate(text)
    if len(text) < 2:
        out = _force_candidate_tail(text)
        if PLATE_FORCE_REGION_HINT:
            forced = _force_region_hint(out)
            if _is_valid_plate(forced):
                return _apply_region_lock(forced)
        return _apply_region_lock(out)

    raw_tail = _strip_cn(text)
    raw_has_alpha = any(ch.isalpha() for ch in raw_tail)
    raw_digit_count = sum(1 for ch in raw_tail if ch.isdigit())

    if not _use_cn_rules(text):
        text = _strip_cn(text)
        if len(text) > MAX_PLATE_LEN:
            text = text[:MAX_PLATE_LEN]
        text = _apply_candidate_tail_hint(text)
        text = _force_candidate_tail(text)
        if PLATE_FORCE_REGION_HINT:
            forced = _force_region_hint(text)
            if _is_valid_plate(forced):
                return _apply_region_lock(forced)
        return _apply_region_lock(text)

    # For Chinese plates, if province/city prefix is missed by OCR, use optional hint.
    if not _starts_with_cn(text):
        # Reject pure numeric/noisy OCR to avoid forcing fake province prefixes.
        if not raw_has_alpha:
            return ""
        if PLATE_CN_TAIL_MIN_DIGITS > 0 and raw_digit_count < PLATE_CN_TAIL_MIN_DIGITS:
            return ""
        hinted = _apply_region_hint(text)
        if _is_valid_plate(hinted):
            return hinted
        text = hinted

    # enforce province + letter positions
    letter_map = {
        "0": "O",
        "1": "I",
        "2": "Z",
        "5": "S",
        "8": "B",
    }
    tail_map = {
        "O": "0",
        "Q": "0",
        "I": "1",
        "L": "1",
        "Z": "2",
        "S": "5",
        "B": "8",
        "G": "6",
        "T": "7",
    }

    prefix = text[:2]
    if len(prefix) >= 2:
        prefix = prefix[0] + letter_map.get(prefix[1], prefix[1])

    tail = text[2:]
    tail_mapped = "".join(tail_map.get(ch, ch) for ch in tail)

    # trim overly long results (prefer 7/8 length)
    candidate = prefix + tail_mapped
    if len(candidate) > 8:
        candidate = candidate[:2] + candidate[-6:]

    cands = [
        text,
        prefix + tail_mapped,
        candidate,
        _apply_region_hint(text),
        _apply_region_hint(prefix + tail_mapped),
        _apply_region_hint(candidate),
        _apply_candidate_tail_hint(text),
        _apply_candidate_tail_hint(prefix + tail_mapped),
        _apply_candidate_tail_hint(candidate),
    ]
    cands = [c for c in cands if c]
    best = max(cands, key=_score_plate) if cands else ""
    best = _apply_candidate_tail_hint(best)
    best = _force_candidate_tail(best)
    if PLATE_FORCE_REGION_HINT:
        # Don't force region hint when original OCR had no alphabetic tail.
        if _starts_with_cn(text) or raw_has_alpha:
            forced = _force_region_hint(best)
            if _is_valid_plate(forced):
                best = forced
    return _apply_region_lock(best)


def _vote_plate(recent: "deque[str]") -> Tuple[str, int]:
    if not recent or len(recent) < VOTE_MIN_COUNT:
        return "", 0
    lengths = Counter(len(t) for t in recent)
    target_len = lengths.most_common(1)[0][0]
    pool = [t for t in recent if len(t) == target_len]
    if len(pool) < VOTE_MIN_COUNT:
        return "", 0
    chars = []
    supports = []
    for idx in range(target_len):
        counts = Counter(t[idx] for t in pool)
        ch, cnt = counts.most_common(1)[0]
        chars.append(ch)
        supports.append(cnt)
    candidate = "".join(chars)
    support = min(supports) if supports else 0
    return candidate, support


def _plate_confirm_key(text: str) -> str:
    clean = _clean_plate(text)
    if not clean:
        return ""
    if _starts_with_cn(clean) and len(clean) >= 7:
        tail = clean[1:]  # drop province char to absorb province OCR jitter
    else:
        tail = _strip_cn(clean)
    if not tail:
        return ""
    # Normalize common OCR confusions before temporal confirmation.
    confusion = {
        "O": "0",
        "Q": "0",
        "I": "1",
        "L": "1",
        "S": "5",
        "B": "8",
        "G": "6",
        "T": "7",
    }
    tail_norm = "".join(confusion.get(ch, ch) for ch in tail)
    if len(tail_norm) >= 6:
        return tail_norm[1:]  # drop first latin char to absorb head jitter
    return tail_norm


def _plate_bucket_key(box: Tuple[int, int, int, int], width: int, height: int) -> str:
    x1, y1, x2, y2 = box
    cx = int((x1 + x2) / 2)
    cy = int((y1 + y2) / 2)
    gx_size = max(80, int(width / 12)) if width > 0 else 80
    gy_size = max(60, int(height / 8)) if height > 0 else 60
    gx = max(0, int(cx / gx_size))
    gy = max(0, int(cy / gy_size))
    return f"{gx}:{gy}"


def _fix_plate_direction(text: str) -> str:
    if not text:
        return text
    if _is_valid_plate(text):
        return text
    rev = text[::-1]
    if _is_valid_plate(rev):
        return rev
    return text

def _ocr_easy(reader, img, allowlist: str) -> Tuple[str, float]:
    try:
        results = reader.readtext(
            img,
            detail=1,
            allowlist=allowlist,
            paragraph=False,
            text_threshold=0.4,
            low_text=0.2,
            link_threshold=0.4,
            contrast_ths=0.2,
            adjust_contrast=0.7,
        )
    except Exception:
        return "", 0.0
    if not results:
        return "", 0.0
    try:
        results = sorted(results, key=lambda r: min(p[0] for p in r[0]) if r and r[0] else 0)
    except Exception:
        pass
    text = "".join([r[1] for r in results if len(r) >= 2])
    confs = [r[2] for r in results if len(r) >= 3]
    conf = float(sum(confs) / max(1, len(confs)))
    return text, conf


def _refine_blue_plate(bgr: "np.ndarray") -> "np.ndarray":
    try:
        hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, (90, 50, 50), (140, 255, 255))
        kernel = np.ones((5, 5), np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            return bgr
        c = max(contours, key=cv2.contourArea)
        if cv2.contourArea(c) < 0.05 * bgr.shape[0] * bgr.shape[1]:
            return bgr
        rect = cv2.minAreaRect(c)
        box = cv2.boxPoints(rect)
        pts = box.astype("float32")

        # order points: tl, tr, br, bl
        s = pts.sum(axis=1)
        diff = np.diff(pts, axis=1)
        tl = pts[s.argmin()]
        br = pts[s.argmax()]
        tr = pts[diff.argmin()]
        bl = pts[diff.argmax()]
        rect_pts = np.array([tl, tr, br, bl], dtype="float32")

        widthA = np.linalg.norm(br - bl)
        widthB = np.linalg.norm(tr - tl)
        heightA = np.linalg.norm(tr - br)
        heightB = np.linalg.norm(tl - bl)
        maxW = int(max(widthA, widthB))
        maxH = int(max(heightA, heightB))
        if maxW < 20 or maxH < 10:
            return bgr

        dst = np.array([[0, 0], [maxW - 1, 0], [maxW - 1, maxH - 1], [0, maxH - 1]], dtype="float32")
        M = cv2.getPerspectiveTransform(rect_pts, dst)
        warp = cv2.warpPerspective(bgr, M, (maxW, maxH))
        if warp.shape[0] > warp.shape[1]:
            warp = cv2.rotate(warp, cv2.ROTATE_90_CLOCKWISE)
        return warp
    except Exception:
        return bgr

def _mjpeg_frames(url: str) -> Iterable[bytes]:
    """Yield JPEG frames from an MJPEG stream; auto-reconnect on disconnect."""
    session = requests.Session()
    while True:
        try:
            resp = session.get(url, stream=True, timeout=(5, 15))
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
            _log(f"Stream disconnected: {exc}. Reconnecting...")
            time.sleep(STREAM_RECONNECT_SECONDS)


def _capture_frame(url: str) -> Optional[bytes]:
    url = _normalize_capture_url(url, CAPTURE_URL)
    if not url:
        _log("Capture URL empty after normalization")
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


def _decode_jpeg(jpg_bytes: bytes) -> Optional["np.ndarray"]:
    data = np.frombuffer(jpg_bytes, dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    return img


def _load_plate_model() -> "YOLO | None":
    global ACTIVE_MODEL_SOURCE
    if YOLO is None:
        _log("Ultralytics YOLO not installed. pip install ultralytics")
        return None
    candidates = resolve_model_path(
        PLATE_MODEL_PATH,
        PLATE_MODEL_FALLBACKS,
        allow_basename_download=True,
    )
    last_exc: Exception | None = None
    for cand in candidates:
        if os.path.exists(cand):
            _log(f"Loading plate model: {cand}")
        else:
            _log(f"Loading plate model (auto-download if needed): {cand}")
        try:
            model = YOLO(cand)
            ACTIVE_MODEL_SOURCE = cand
            return model
        except Exception as exc:
            last_exc = exc
            _log(f"Failed to load plate model {cand}: {exc}")
    if last_exc:
        _log("All plate model load attempts failed.")
    return None


def _load_vehicle_model() -> "YOLO | None":
    global ACTIVE_VEHICLE_MODEL_SOURCE
    if not PLATE_REQUIRE_VEHICLE_ASSOC:
        return None
    if YOLO is None:
        _log("Ultralytics YOLO not installed. pip install ultralytics")
        return None
    candidates = resolve_model_path(
        PLATE_VEHICLE_MODEL_PATH,
        PLATE_VEHICLE_MODEL_FALLBACKS,
        allow_basename_download=True,
    )
    last_exc: Exception | None = None
    for cand in candidates:
        if os.path.exists(cand):
            _log(f"Loading vehicle model: {cand}")
        else:
            _log(f"Loading vehicle model (auto-download if needed): {cand}")
        try:
            model = YOLO(cand)
            ACTIVE_VEHICLE_MODEL_SOURCE = cand
            return model
        except Exception as exc:
            last_exc = exc
            _log(f"Failed to load vehicle model {cand}: {exc}")
    if last_exc:
        _log("All vehicle model load attempts failed.")
    return None


def _load_ocr():
    if OCR_BACKEND == "ensemble":
        easy = None
        cn = None
        if easyocr is not None:
            try:
                easy = easyocr.Reader(["ch_sim", "en"], gpu=False)
            except Exception as exc:
                _log(f"EasyOCR init failed: {exc}")
        else:
            _log("EasyOCR not installed. pip install easyocr")

        if CnOcr is not None:
            try:
                cn = CnOcr(det_model_name="naive_det")
            except Exception as exc:
                _log(f"CnOCR init failed: {exc}")
        else:
            _log("CnOCR not installed. pip install cnocr")

        if easy is None and cn is None:
            return None
        return {"easyocr": easy, "cnocr": cn}

    if OCR_BACKEND == "easyocr":
        if easyocr is None:
            _log("EasyOCR not installed. pip install easyocr")
            return None
        return easyocr.Reader(["ch_sim", "en"], gpu=False)

    if OCR_BACKEND == "cnocr":
        if CnOcr is None:
            _log("CnOCR not installed. pip install cnocr")
            return None
        try:
            return CnOcr(det_model_name="naive_det")
        except Exception:
            return CnOcr()

    if PaddleOCR is None:
        _log("PaddleOCR not installed. pip install paddleocr")
        return None
    # PaddleOCR 3.x uses use_textline_orientation instead of use_angle_cls
    try:
        return PaddleOCR(use_textline_orientation=False, lang="ch")
    except TypeError:
        return PaddleOCR(use_angle_cls=False, lang="ch")


def _detect_plates(model: "YOLO", image: "np.ndarray") -> Iterable[Tuple[int, int, int, int, float]]:
    results = model.predict(source=image, conf=PLATE_CONF, imgsz=PLATE_IMGSZ, verbose=False)
    if not results:
        return []
    r = results[0]
    boxes = getattr(r, "boxes", None)
    if boxes is None:
        return []
    h_img, w_img = image.shape[:2]
    output = []
    for xyxy, conf in zip(boxes.xyxy.tolist(), boxes.conf.tolist()):
        x1, y1, x2, y2 = map(int, xyxy)
        w = max(1, x2 - x1)
        h = max(1, y2 - y1)
        aspect = w / float(h)
        area = w * h
        if area < PLATE_MIN_AREA:
            continue
        if PLATE_MIN_Y_RATIO > 0 and y1 < int(h_img * PLATE_MIN_Y_RATIO):
            continue
        if w < PLATE_MIN_WIDTH or h < PLATE_MIN_HEIGHT:
            continue
        if aspect < PLATE_ASPECT_MIN or aspect > PLATE_ASPECT_MAX:
            continue
        score = float(conf) * (1.0 + min(area, 30000) / 30000.0)
        output.append((x1, y1, x2, y2, float(conf), score))
    output.sort(key=lambda item: item[5], reverse=True)
    return [(x1, y1, x2, y2, conf) for x1, y1, x2, y2, conf, _ in output[:PLATE_TOPK]]


def _detect_vehicle_boxes(model: "YOLO", image: "np.ndarray") -> list[Tuple[int, int, int, int, float, int]]:
    if model is None:
        return []
    class_ids = sorted(PLATE_VEHICLE_CLASSES) if PLATE_VEHICLE_CLASSES else None
    predict_kwargs = {
        "source": image,
        "conf": PLATE_VEHICLE_CONF,
        "imgsz": PLATE_VEHICLE_IMGSZ,
        "verbose": False,
    }
    if class_ids:
        predict_kwargs["classes"] = class_ids
    try:
        results = model.predict(**predict_kwargs)
    except Exception:
        predict_kwargs.pop("classes", None)
        try:
            results = model.predict(**predict_kwargs)
        except Exception:
            return []
    if not results:
        return []
    r = results[0]
    boxes = getattr(r, "boxes", None)
    if boxes is None:
        return []

    h_img, w_img = image.shape[:2]
    min_vehicle_area = max(800, int(0.0025 * w_img * h_img))
    out: list[Tuple[int, int, int, int, float, int]] = []
    xyxys = boxes.xyxy.tolist()
    confs = boxes.conf.tolist()
    clss = boxes.cls.tolist() if getattr(boxes, "cls", None) is not None else [0.0] * len(xyxys)
    for xyxy, conf, cls in zip(xyxys, confs, clss):
        cls_id = int(cls)
        if PLATE_VEHICLE_CLASSES and cls_id not in PLATE_VEHICLE_CLASSES:
            continue
        x1, y1, x2, y2 = map(int, xyxy)
        x1 = max(0, min(w_img - 1, x1))
        y1 = max(0, min(h_img - 1, y1))
        x2 = max(0, min(w_img - 1, x2))
        y2 = max(0, min(h_img - 1, y2))
        if x2 <= x1 or y2 <= y1:
            continue
        area = (x2 - x1) * (y2 - y1)
        if area < min_vehicle_area:
            continue
        out.append((x1, y1, x2, y2, float(conf), cls_id))
    return out


def _match_vehicle_for_plate(
    plate_box: Tuple[int, int, int, int],
    vehicle_boxes: Iterable[Tuple[int, int, int, int, float, int]],
    img_w: int,
    img_h: int,
) -> Tuple[Optional[Tuple[int, int, int, int]], float]:
    px1, py1, px2, py2 = [int(v) for v in plate_box]
    plate_w = max(1, px2 - px1)
    plate_h = max(1, py2 - py1)
    plate_area = float(plate_w * plate_h)
    pcx = (px1 + px2) / 2.0
    pcy = (py1 + py2) / 2.0
    best_box: Optional[Tuple[int, int, int, int]] = None
    best_score = -1.0

    for vx1, vy1, vx2, vy2, vconf, _cls in vehicle_boxes:
        vw = max(1, vx2 - vx1)
        vh = max(1, vy2 - vy1)
        pad_x = int(vw * PLATE_VEHICLE_PAD_RATIO)
        pad_y = int(vh * PLATE_VEHICLE_PAD_RATIO)
        ex1 = max(0, vx1 - pad_x)
        ey1 = max(0, vy1 - pad_y)
        ex2 = min(img_w - 1, vx2 + pad_x)
        ey2 = min(img_h - 1, vy2 + pad_y)

        if not (ex1 <= pcx <= ex2 and ey1 <= pcy <= ey2):
            continue

        rel_y = (pcy - vy1) / float(vh)
        if rel_y < PLATE_ASSOC_MIN_REL_Y or rel_y > PLATE_ASSOC_MAX_REL_Y:
            continue

        area_ratio = plate_area / float(vw * vh)
        if area_ratio < PLATE_ASSOC_MIN_AREA_RATIO or area_ratio > PLATE_ASSOC_MAX_AREA_RATIO:
            continue

        vcx = (vx1 + vx2) / 2.0
        vcy = (vy1 + vy2) / 2.0
        dist = ((pcx - vcx) ** 2 + (pcy - vcy) ** 2) ** 0.5
        diag = max(1.0, (vw * vw + vh * vh) ** 0.5)
        center_score = max(0.0, 1.0 - dist / diag)
        area_score = max(0.0, 1.0 - abs(area_ratio - 0.03) / 0.03)
        y_score = max(0.0, 1.0 - abs(rel_y - 0.78) / 0.42)
        score = float(vconf) * 1.2 + center_score + area_score + y_score
        if score > best_score:
            best_score = score
            best_box = (vx1, vy1, vx2, vy2)

    return best_box, max(0.0, best_score)


def _extract_best_text(result) -> Tuple[str, float]:
    best_text = ""
    best_conf = 0.0
    if not result:
        return best_text, best_conf
    # PaddleOCR 2.x style: [[(box, (text, conf)), ...]]
    if isinstance(result, list):
        for line in result:
            if isinstance(line, dict):
                txt = line.get("text") or line.get("rec_text") or ""
                conf = float(line.get("score", 0) or line.get("rec_score", 0) or 0)
                if conf > best_conf:
                    best_conf = conf
                    best_text = txt
            elif isinstance(line, list):
                for item in line:
                    try:
                        _, (txt, conf) = item
                        if conf > best_conf:
                            best_conf = conf
                            best_text = txt
                    except Exception:
                        continue
    return _clean_plate(best_text), float(best_conf)


def _easyocr_plate(reader, plate_img: "np.ndarray") -> Tuple[str, float]:
    if plate_img is None or plate_img.size == 0:
        return "", 0.0
    h, w = plate_img.shape[:2]
    if h > w:
        plate_img = cv2.rotate(plate_img, cv2.ROTATE_90_CLOCKWISE)

    bgr = _refine_blue_plate(plate_img)
    bgr = cv2.resize(bgr, None, fx=4.0, fy=4.0, interpolation=cv2.INTER_CUBIC)

    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    gray = cv2.bilateralFilter(gray, 9, 75, 75)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
    sharp = cv2.filter2D(bgr, -1, np.array([[0, -1, 0], [-1, 5, -1], [0, -1, 0]]))
    th = cv2.adaptiveThreshold(
        clahe, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 2
    )

    variants = [bgr, clahe, sharp, th]
    for rot in (cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_180, cv2.ROTATE_90_COUNTERCLOCKWISE):
        variants.append(cv2.rotate(bgr, rot))

    best_text = ""
    best_conf = 0.0
    best_valid = ""
    best_valid_conf = 0.0

    full_allowlist = ALLOWLIST_FULL if PLATE_MODE == "cn" else ALLOWLIST_TAIL

    for v in variants:
        for v2 in (v, cv2.flip(v, 1)):
            full_text, full_conf = _ocr_easy(reader, v2, full_allowlist)
            full_text = _fix_plate_direction(_clean_plate(full_text))

            candidates = [(full_text, full_conf)]
            # Province/city/tail split OCR is only useful for strict CN plate mode.
            if PLATE_MODE == "cn":
                vw = v2.shape[1]
                left_w = int(vw * 0.22)
                mid_w = int(vw * 0.18)
                left = v2[:, :left_w]
                mid = v2[:, left_w:left_w + mid_w]
                right = v2[:, left_w + mid_w:]

                left_text, left_conf = _ocr_easy(reader, left, ALLOWLIST_PROVINCE)
                mid_text, mid_conf = _ocr_easy(reader, mid, ALLOWLIST_LETTER)
                right_text, right_conf = _ocr_easy(reader, right, ALLOWLIST_TAIL)
                combined_text = _fix_plate_direction(_clean_plate(left_text + mid_text + right_text))
                confs = [float(left_conf or 0.0), float(mid_conf or 0.0), float(right_conf or 0.0)]
                if all(c > 0 for c in confs):
                    # Weighted by practical stability: tail > city code > province char.
                    combined_conf = float(confs[0] * 0.25 + confs[1] * 0.30 + confs[2] * 0.45)
                else:
                    combined_conf = 0.0
                candidates.append((combined_text, combined_conf))

            for text_val, conf in candidates:
                if conf > best_conf:
                    best_conf = conf
                    best_text = text_val
                if _is_valid_plate(text_val) and conf > best_valid_conf:
                    best_valid_conf = conf
                    best_valid = text_val

    if best_valid:
        return _clean_plate(best_valid), float(best_valid_conf)
    return _clean_plate(best_text), float(best_conf)


def _cnocr_single_line(ocr, img: "np.ndarray") -> Tuple[str, float]:
    try:
        result = ocr.ocr_for_single_line(img)
    except Exception:
        return "", 0.0
    if isinstance(result, dict):
        txt = str(result.get("text") or "")
        conf = _as_float(result.get("score"), 0.0)
        return _clean_plate(txt), float(conf)
    if isinstance(result, str):
        return _clean_plate(result), 0.0
    return "", 0.0


def _cnocr_plate(ocr, plate_img: "np.ndarray") -> Tuple[str, float]:
    if plate_img is None or plate_img.size == 0:
        return "", 0.0
    h, w = plate_img.shape[:2]
    if h > w:
        plate_img = cv2.rotate(plate_img, cv2.ROTATE_90_CLOCKWISE)

    bgr = _refine_blue_plate(plate_img)
    bgr = cv2.resize(bgr, None, fx=4.0, fy=4.0, interpolation=cv2.INTER_CUBIC)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
    sharp = cv2.filter2D(bgr, -1, np.array([[0, -1, 0], [-1, 5, -1], [0, -1, 0]]))
    th = cv2.adaptiveThreshold(
        clahe, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 2
    )
    variants = [bgr, gray, clahe, sharp, th]
    for rot in (cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_180, cv2.ROTATE_90_COUNTERCLOCKWISE):
        variants.append(cv2.rotate(bgr, rot))

    best_text = ""
    best_conf = 0.0
    best_valid = ""
    best_valid_conf = 0.0
    for v in variants:
        for v2 in (v, cv2.flip(v, 1)):
            text_val, conf = _cnocr_single_line(ocr, v2)
            text_val = _fix_plate_direction(_clean_plate(text_val))
            if conf > best_conf:
                best_conf = conf
                best_text = text_val
            if _is_valid_plate(text_val) and conf > best_valid_conf:
                best_valid_conf = conf
                best_valid = text_val
    if best_valid:
        return _clean_plate(best_valid), float(best_valid_conf)
    return _clean_plate(best_text), float(best_conf)


def _pick_ocr_candidate(candidates: list[Tuple[str, float]]) -> Tuple[str, float]:
    valid_candidates = [(str(t or ""), float(c or 0.0)) for t, c in candidates if str(t or "").strip()]
    if not valid_candidates:
        return "", 0.0

    def _rank(item: Tuple[str, float]) -> Tuple[int, int, float]:
        text_val = _clean_plate(item[0])
        conf_val = float(item[1] or 0.0)
        valid = 1 if _is_valid_plate(text_val) else 0
        score = _score_plate(text_val)
        return valid, score, conf_val

    best = max(valid_candidates, key=_rank)
    return _clean_plate(best[0]), float(best[1])


def _ocr_plate(ocr, plate_img: "np.ndarray") -> Tuple[str, float]:
    if plate_img is None or plate_img.size == 0:
        return "", 0.0
    if OCR_BACKEND == "ensemble":
        candidates: list[Tuple[str, float]] = []
        if isinstance(ocr, dict):
            easy = ocr.get("easyocr")
            cn = ocr.get("cnocr")
            if easy is not None:
                candidates.append(_easyocr_plate(easy, plate_img))
            if cn is not None:
                candidates.append(_cnocr_plate(cn, plate_img))
        return _pick_ocr_candidate(candidates)
    if OCR_BACKEND == "easyocr":
        return _easyocr_plate(ocr, plate_img)
    if OCR_BACKEND == "cnocr":
        return _cnocr_plate(ocr, plate_img)

    # PaddleOCR expects RGB
    rgb = cv2.cvtColor(plate_img, cv2.COLOR_BGR2RGB)
    result = None
    try:
        result = ocr.predict(rgb)
    except Exception:
        for call in (
            lambda: ocr.ocr(rgb),
            lambda: ocr.ocr(rgb, cls=False),
        ):
            try:
                result = call()
                break
            except Exception:
                continue
    if result is None:
        _log("PaddleOCR backend failed. Fallback to EasyOCR/CnOCR is recommended.")
        return "", 0.0
    return _extract_best_text(result)


def _annotate_plate_snapshot(
    snapshot_jpg: bytes,
    plate_box: Tuple[int, int, int, int],
    plate_text: str,
    vehicle_box: Optional[Tuple[int, int, int, int]] = None,
) -> Tuple[bytes, list[int], list[int]]:
    img = _decode_jpeg(snapshot_jpg)
    if img is None:
        box = [int(v) for v in plate_box]
        return snapshot_jpg, box, box

    h, w = img.shape[:2]
    x1, y1, x2, y2 = [int(v) for v in plate_box]
    x1 = max(0, min(w - 1, x1))
    x2 = max(0, min(w - 1, x2))
    y1 = max(0, min(h - 1, y1))
    y2 = max(0, min(h - 1, y2))
    if x2 <= x1 or y2 <= y1:
        box = [x1, y1, x2, y2]
        return snapshot_jpg, box, box

    if vehicle_box is not None:
        vx1, vy1, vx2, vy2 = [int(v) for v in vehicle_box]
        vx1 = max(0, min(w - 1, vx1))
        vx2 = max(0, min(w - 1, vx2))
        vy1 = max(0, min(h - 1, vy1))
        vy2 = max(0, min(h - 1, vy2))
        if vx2 <= vx1 or vy2 <= vy1:
            vehicle_box = None

    if vehicle_box is None:
        plate_w = max(1, x2 - x1)
        plate_h = max(1, y2 - y1)
        cx = int((x1 + x2) / 2)
        vehicle_w = int(max(plate_w * 4.2, 90))
        vehicle_h = int(max(plate_h * 7.5, 120))
        vx1 = max(0, cx - vehicle_w // 2)
        vx2 = min(w - 1, cx + vehicle_w // 2)
        vy2 = min(h - 1, y2 + int(plate_h * 1.2))
        vy1 = max(0, vy2 - vehicle_h)

    cv2.rectangle(img, (vx1, vy1), (vx2, vy2), (0, 0, 255), 2)
    cv2.rectangle(img, (x1, y1), (x2, y2), (0, 255, 255), 2)
    if plate_text:
        cv2.putText(
            img,
            str(plate_text),
            (vx1, max(20, vy1 - 8)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.7,
            (0, 0, 255),
            2,
            cv2.LINE_AA,
        )

    ok, encoded = cv2.imencode(".jpg", img)
    if not ok:
        return snapshot_jpg, [x1, y1, x2, y2], [vx1, vy1, vx2, vy2]
    return bytes(encoded), [x1, y1, x2, y2], [vx1, vy1, vx2, vy2]


def _coerce_box4(raw) -> Optional[Tuple[int, int, int, int]]:
    if (
        isinstance(raw, (list, tuple))
        and len(raw) == 4
        and all(isinstance(v, (int, float)) for v in raw)
    ):
        return tuple(int(v) for v in raw)  # type: ignore[return-value]
    return None


def _clip01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _plate_crop_quality(crop: "np.ndarray") -> float:
    if crop is None or crop.size == 0:
        return 0.0
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    blur_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    sharp_score = _clip01(blur_var / 120.0)
    brightness = float(gray.mean() / 255.0)
    bright_score = 1.0 - min(1.0, abs(brightness - 0.55) / 0.55)
    return _clip01(sharp_score * 0.75 + bright_score * 0.25)


def _calibrate_ocr_confidence(
    *,
    ocr_conf: float,
    plate_det_conf: float,
    assoc_score: float,
    quality_score: float,
) -> float:
    total_weight = OCR_RECAL_W_OCR + OCR_RECAL_W_DET + OCR_RECAL_W_ASSOC + OCR_RECAL_W_QUALITY
    if total_weight <= 1e-6:
        return _clip01(ocr_conf)
    calibrated = (
        OCR_RECAL_W_OCR * _clip01(ocr_conf)
        + OCR_RECAL_W_DET * _clip01(plate_det_conf)
        + OCR_RECAL_W_ASSOC * _clip01(assoc_score)
        + OCR_RECAL_W_QUALITY * _clip01(quality_score)
    ) / total_weight
    return _clip01(calibrated)


def _report_event(
    plate: PlateResult,
    snapshot_jpg: bytes,
    extra: Optional[Dict[str, object]] = None,
) -> None:
    if not plate.text:
        return
    payload_extra = {
        "cnn_model": os.path.basename(ACTIVE_MODEL_SOURCE or PLATE_MODEL_PATH),
        "cnn_profile": MODEL_PROFILE_NAME,
        "ocr_backend": OCR_BACKEND,
        "ocr_conf_gate": round(float(OCR_CONF), 4),
        "ocr_recalibrate_enabled": bool(OCR_RECALIBRATE_ENABLED),
        "image_enhance": IMAGE_ENHANCE,
    }
    if extra:
        payload_extra.update(extra)
    candidate_plate_box = plate.box
    raw_plate_box = payload_extra.get("plate_bbox") or payload_extra.get("bbox")
    parsed_plate_box = _coerce_box4(raw_plate_box)
    if parsed_plate_box is not None:
        candidate_plate_box = parsed_plate_box
    candidate_vehicle_box = _coerce_box4(payload_extra.get("vehicle_bbox"))
    annotated_jpg, plate_bbox, vehicle_bbox = _annotate_plate_snapshot(
        snapshot_jpg,
        candidate_plate_box,
        plate.text,
        vehicle_box=candidate_vehicle_box,
    )
    payload_extra["plate_bbox"] = plate_bbox
    payload_extra["vehicle_bbox"] = vehicle_bbox
    payload_extra["bbox"] = vehicle_bbox
    payload = {
        "device_id": DEVICE_ID,
        "event_type": "plate",
        "level": 2,
        "confidence": round(float(_clip01(plate.conf)), 3),
        "object_label": plate.text,
        "object_confidence": plate.conf,
        "snapshot_base64": base64.b64encode(annotated_jpg).decode("utf-8"),
        "extra": payload_extra,
    }
    headers = {"X-Api-Token": INGEST_TOKEN} if INGEST_TOKEN else None
    try:
        resp = requests.post(API_URL, json=payload, timeout=5, headers=headers)
        if resp.status_code >= 300:
            _log(f"Report failed: {resp.status_code} {resp.text[:200]}")
        else:
            _log(f"Plate reported: {plate.text} ({plate.conf:.2f})")
    except Exception as exc:
        _log(f"Report error: {exc}")


def main() -> None:
    model = _load_plate_model()
    vehicle_model = _load_vehicle_model()
    ocr = _load_ocr()
    if model is None or ocr is None:
        _log("Missing model or OCR. Exit.")
        sys.exit(1)
    use_vehicle_assoc = bool(PLATE_REQUIRE_VEHICLE_ASSOC and vehicle_model is not None)
    if PLATE_REQUIRE_VEHICLE_ASSOC and vehicle_model is None:
        _log("Vehicle association model unavailable, fallback to plate-only mode.")
    _log(
        f"Model profile={MODEL_PROFILE_NAME}, source={ACTIVE_MODEL_SOURCE or PLATE_MODEL_PATH}, "
        f"enhance={IMAGE_ENHANCE}, pipeline={IMAGE_PIPELINE}, ocr={OCR_BACKEND}, "
        f"ocr_recal={OCR_RECALIBRATE_ENABLED}, "
        f"vote={PLATE_ENABLE_VOTE}, stable_min={PLATE_STABLE_MIN_COUNT}, "
        f"confirm={PLATE_TEXT_CONFIRM_COUNT}/{PLATE_TEXT_CONFIRM_WINDOW:.0f}s, "
        f"cooldown={PLATE_COOLDOWN_SECONDS:.0f}s, region_lock={PLATE_REGION_LOCK}, "
        f"vehicle_assoc={use_vehicle_assoc}"
    )
    if USE_CAPTURE:
        _log(
            f"Input mode={TRAFFIC_INPUT_MODE}, capture_url={CAPTURE_URL}, "
            f"process_every={PROCESS_EVERY_SECONDS:.2f}s"
        )
    else:
        _log(
            f"Input mode={TRAFFIC_INPUT_MODE}, stream_url={STREAM_URL}, "
            f"process_every={PROCESS_EVERY_SECONDS:.2f}s"
        )
    if use_vehicle_assoc:
        _log(
            f"Vehicle model={os.path.basename(ACTIVE_VEHICLE_MODEL_SOURCE or PLATE_VEHICLE_MODEL_PATH)}, "
            f"conf={PLATE_VEHICLE_CONF:.2f}, imgsz={PLATE_VEHICLE_IMGSZ}, "
            f"classes={sorted(PLATE_VEHICLE_CLASSES)}"
        )

    last_seen: Dict[str, float] = {}
    last_seen_bucket: Dict[str, float] = {}
    last_seen_confirm: Dict[str, float] = {}
    recent_text_hits: Dict[str, deque[float]] = {}
    last_process = 0.0
    frame_count = 0
    recent_by_bucket: Dict[str, deque[str]] = {}
    if DEBUG_SAVE_CROPS:
        _ensure_dir(DEBUG_CROP_DIR)

    if USE_CAPTURE:
        _log(f"Using /capture mode: {CAPTURE_URL}")
        while True:
            now = time.time()
            _maybe_refresh_worker_config(now)
            if now - last_process < PROCESS_EVERY_SECONDS:
                time.sleep(0.2)
                continue
            last_process = now

            jpg = _capture_frame(CAPTURE_URL)
            if not jpg:
                _log("Capture failed, retrying...")
                time.sleep(1)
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
            }

            plates = _detect_plates(model, model_img)
            vehicle_boxes = (
                _detect_vehicle_boxes(vehicle_model, model_img) if use_vehicle_assoc and vehicle_model is not None else []
            )
            frame_count += 1
            if frame_count % DEBUG_EVERY_FRAMES == 0:
                if use_vehicle_assoc:
                    _log(
                        f"Processed frames: {frame_count}, plates: {len(plates)}, "
                        f"vehicles: {len(vehicle_boxes)}"
                    )
                else:
                    _log(f"Processed frames: {frame_count}, plates: {len(plates)}")
            if not plates:
                continue

            for x1, y1, x2, y2, conf in plates:
                vehicle_match: Optional[Tuple[int, int, int, int]] = None
                assoc_score = 0.0
                if use_vehicle_assoc:
                    vehicle_match, assoc_score = _match_vehicle_for_plate(
                        (x1, y1, x2, y2),
                        vehicle_boxes,
                        model_img.shape[1],
                        model_img.shape[0],
                    )
                    if vehicle_match is None:
                        continue
                # add padding to avoid cutting off characters
                w = max(1, x2 - x1)
                h = max(1, y2 - y1)
                pad = int(PLATE_PAD_RATIO * max(w, h))
                x1p = max(0, x1 - pad)
                y1p = max(0, y1 - pad)
                x2p = min(model_img.shape[1], x2 + pad)
                y2p = min(model_img.shape[0], y2 + pad)
                crop = model_img[y1p:y2p, x1p:x2p]
                if crop.shape[0] < PLATE_MIN_HEIGHT or crop.shape[1] < PLATE_MIN_WIDTH:
                    continue
                if DEBUG_SAVE_CROPS:
                    ts = int(time.time() * 1000)
                    cv2.imwrite(os.path.join(DEBUG_CROP_DIR, f"plate_{ts}.jpg"), crop)
                text, ocr_conf = _ocr_plate(ocr, crop)
                norm = _normalize_plate(text)
                crop_quality = _plate_crop_quality(crop)
                ocr_conf_cal = _calibrate_ocr_confidence(
                    ocr_conf=ocr_conf,
                    plate_det_conf=conf,
                    assoc_score=assoc_score if vehicle_match else 0.0,
                    quality_score=crop_quality,
                )
                conf_final = ocr_conf_cal if OCR_RECALIBRATE_ENABLED else _clip01(ocr_conf)
                min_quality_ok = (not OCR_RECALIBRATE_ENABLED) or (crop_quality >= OCR_RECAL_MIN_QUALITY)
                if DEBUG_OCR:
                    _log(
                        f"Plate box conf={conf:.2f} OCR='{text}' ({ocr_conf:.2f}) "
                        f"norm='{norm}' cal={ocr_conf_cal:.2f} q={crop_quality:.2f}"
                    )
                if not norm or not _is_valid_plate(norm):
                    continue
                if not min_quality_ok:
                    continue
                if conf_final < OCR_CONF:
                    continue

                bucket = _plate_bucket_key((x1, y1, x2, y2), model_img.shape[1], model_img.shape[0])
                if bucket not in recent_by_bucket:
                    recent_by_bucket[bucket] = deque(maxlen=VOTE_WINDOW)
                bucket_recent = recent_by_bucket[bucket]
                bucket_recent.append(norm)
                support_current = sum(1 for item in bucket_recent if item == norm)

                if PLATE_ENABLE_VOTE:
                    voted, support = _vote_plate(bucket_recent)
                    if voted and _is_valid_plate(voted):
                        vote_text = voted
                        vote_support = support
                    else:
                        vote_text, vote_support = Counter(bucket_recent).most_common(1)[0]
                    if vote_support < VOTE_MIN_COUNT:
                        continue
                else:
                    if support_current < PLATE_STABLE_MIN_COUNT:
                        continue
                    vote_text = norm
                    vote_support = support_current

                confirm_key = _plate_confirm_key(vote_text)
                if not confirm_key:
                    continue
                if confirm_key not in recent_text_hits:
                    recent_text_hits[confirm_key] = deque(maxlen=64)
                text_hits = recent_text_hits[confirm_key]
                text_hits.append(now)
                while text_hits and now - text_hits[0] > PLATE_TEXT_CONFIRM_WINDOW:
                    text_hits.popleft()
                confirm_count = len(text_hits)
                if confirm_count < PLATE_TEXT_CONFIRM_COUNT:
                    continue

                confirm_last_time = last_seen_confirm.get(confirm_key, 0)
                if now - confirm_last_time < PLATE_COOLDOWN_SECONDS:
                    continue
                last_time = last_seen.get(vote_text, 0)
                if now - last_time < PLATE_COOLDOWN_SECONDS:
                    continue
                bucket_key = f"{bucket}:{vote_text}"
                bucket_last_time = last_seen_bucket.get(bucket_key, 0)
                bucket_cd = min(25.0, max(6.0, PLATE_COOLDOWN_SECONDS / 3.0))
                if now - bucket_last_time < bucket_cd:
                    continue

                last_seen[vote_text] = now
                last_seen_bucket[bucket_key] = now
                last_seen_confirm[confirm_key] = now
                plate = PlateResult(text=vote_text, conf=conf_final, box=(x1, y1, x2, y2))
                _report_event(
                    plate,
                    jpg,
                    extra={
                        **vision_extra,
                        "bbox": list(vehicle_match) if vehicle_match else [x1, y1, x2, y2],
                        "plate_bbox": [x1, y1, x2, y2],
                        "vehicle_bbox": list(vehicle_match) if vehicle_match else None,
                        "vehicle_assoc": bool(vehicle_match),
                        "vehicle_assoc_score": round(float(assoc_score), 4) if vehicle_match else 0.0,
                        "plate_bucket": bucket,
                        "vote_support": vote_support,
                        "confirm_key": confirm_key,
                        "confirm_count": confirm_count,
                        "ocr_text_raw": text,
                        "ocr_text_norm": norm,
                        "plate_det_conf": round(float(conf), 4),
                        "ocr_conf_raw": round(float(_clip01(ocr_conf)), 4),
                        "ocr_conf_calibrated": round(float(ocr_conf_cal), 4),
                        "ocr_conf_final": round(float(conf_final), 4),
                        "ocr_recalibration_quality": round(float(crop_quality), 4),
                        "ocr_recalibration_enabled": bool(OCR_RECALIBRATE_ENABLED),
                        "ocr_recalibration_min_quality": round(float(OCR_RECAL_MIN_QUALITY), 4),
                    },
                )
    else:
        _log("Starting MJPEG stream reader...")
        for jpg in _mjpeg_frames(STREAM_URL):
            now = time.time()
            _maybe_refresh_worker_config(now)
            if now - last_process < PROCESS_EVERY_SECONDS:
                continue
            last_process = now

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
            }

            plates = _detect_plates(model, model_img)
            vehicle_boxes = (
                _detect_vehicle_boxes(vehicle_model, model_img) if use_vehicle_assoc and vehicle_model is not None else []
            )
            frame_count += 1
            if frame_count % DEBUG_EVERY_FRAMES == 0:
                if use_vehicle_assoc:
                    _log(
                        f"Processed frames: {frame_count}, plates: {len(plates)}, "
                        f"vehicles: {len(vehicle_boxes)}"
                    )
                else:
                    _log(f"Processed frames: {frame_count}, plates: {len(plates)}")
            if not plates:
                continue

            for x1, y1, x2, y2, conf in plates:
                vehicle_match: Optional[Tuple[int, int, int, int]] = None
                assoc_score = 0.0
                if use_vehicle_assoc:
                    vehicle_match, assoc_score = _match_vehicle_for_plate(
                        (x1, y1, x2, y2),
                        vehicle_boxes,
                        model_img.shape[1],
                        model_img.shape[0],
                    )
                    if vehicle_match is None:
                        continue
                w = max(1, x2 - x1)
                h = max(1, y2 - y1)
                pad = int(PLATE_PAD_RATIO * max(w, h))
                x1p = max(0, x1 - pad)
                y1p = max(0, y1 - pad)
                x2p = min(model_img.shape[1], x2 + pad)
                y2p = min(model_img.shape[0], y2 + pad)
                crop = model_img[y1p:y2p, x1p:x2p]
                if crop.shape[0] < PLATE_MIN_HEIGHT or crop.shape[1] < PLATE_MIN_WIDTH:
                    continue
                if DEBUG_SAVE_CROPS:
                    ts = int(time.time() * 1000)
                    cv2.imwrite(os.path.join(DEBUG_CROP_DIR, f"plate_{ts}.jpg"), crop)
                text, ocr_conf = _ocr_plate(ocr, crop)
                norm = _normalize_plate(text)
                crop_quality = _plate_crop_quality(crop)
                ocr_conf_cal = _calibrate_ocr_confidence(
                    ocr_conf=ocr_conf,
                    plate_det_conf=conf,
                    assoc_score=assoc_score if vehicle_match else 0.0,
                    quality_score=crop_quality,
                )
                conf_final = ocr_conf_cal if OCR_RECALIBRATE_ENABLED else _clip01(ocr_conf)
                min_quality_ok = (not OCR_RECALIBRATE_ENABLED) or (crop_quality >= OCR_RECAL_MIN_QUALITY)
                if DEBUG_OCR:
                    _log(
                        f"Plate box conf={conf:.2f} OCR='{text}' ({ocr_conf:.2f}) "
                        f"norm='{norm}' cal={ocr_conf_cal:.2f} q={crop_quality:.2f}"
                    )
                if not norm or not _is_valid_plate(norm):
                    continue
                if not min_quality_ok:
                    continue
                if conf_final < OCR_CONF:
                    continue

                bucket = _plate_bucket_key((x1, y1, x2, y2), model_img.shape[1], model_img.shape[0])
                if bucket not in recent_by_bucket:
                    recent_by_bucket[bucket] = deque(maxlen=VOTE_WINDOW)
                bucket_recent = recent_by_bucket[bucket]
                bucket_recent.append(norm)
                support_current = sum(1 for item in bucket_recent if item == norm)

                if PLATE_ENABLE_VOTE:
                    voted, support = _vote_plate(bucket_recent)
                    if voted and _is_valid_plate(voted):
                        vote_text = voted
                        vote_support = support
                    else:
                        vote_text, vote_support = Counter(bucket_recent).most_common(1)[0]
                    if vote_support < VOTE_MIN_COUNT:
                        continue
                else:
                    if support_current < PLATE_STABLE_MIN_COUNT:
                        continue
                    vote_text = norm
                    vote_support = support_current

                confirm_key = _plate_confirm_key(vote_text)
                if not confirm_key:
                    continue
                if confirm_key not in recent_text_hits:
                    recent_text_hits[confirm_key] = deque(maxlen=64)
                text_hits = recent_text_hits[confirm_key]
                text_hits.append(now)
                while text_hits and now - text_hits[0] > PLATE_TEXT_CONFIRM_WINDOW:
                    text_hits.popleft()
                confirm_count = len(text_hits)
                if confirm_count < PLATE_TEXT_CONFIRM_COUNT:
                    continue

                confirm_last_time = last_seen_confirm.get(confirm_key, 0)
                if now - confirm_last_time < PLATE_COOLDOWN_SECONDS:
                    continue
                last_time = last_seen.get(vote_text, 0)
                if now - last_time < PLATE_COOLDOWN_SECONDS:
                    continue
                bucket_key = f"{bucket}:{vote_text}"
                bucket_last_time = last_seen_bucket.get(bucket_key, 0)
                bucket_cd = min(25.0, max(6.0, PLATE_COOLDOWN_SECONDS / 3.0))
                if now - bucket_last_time < bucket_cd:
                    continue

                last_seen[vote_text] = now
                last_seen_bucket[bucket_key] = now
                last_seen_confirm[confirm_key] = now
                plate = PlateResult(text=vote_text, conf=conf_final, box=(x1, y1, x2, y2))
                _report_event(
                    plate,
                    jpg,
                    extra={
                        **vision_extra,
                        "bbox": list(vehicle_match) if vehicle_match else [x1, y1, x2, y2],
                        "plate_bbox": [x1, y1, x2, y2],
                        "vehicle_bbox": list(vehicle_match) if vehicle_match else None,
                        "vehicle_assoc": bool(vehicle_match),
                        "vehicle_assoc_score": round(float(assoc_score), 4) if vehicle_match else 0.0,
                        "plate_bucket": bucket,
                        "vote_support": vote_support,
                        "confirm_key": confirm_key,
                        "confirm_count": confirm_count,
                        "ocr_text_raw": text,
                        "ocr_text_norm": norm,
                        "plate_det_conf": round(float(conf), 4),
                        "ocr_conf_raw": round(float(_clip01(ocr_conf)), 4),
                        "ocr_conf_calibrated": round(float(ocr_conf_cal), 4),
                        "ocr_conf_final": round(float(conf_final), 4),
                        "ocr_recalibration_quality": round(float(crop_quality), 4),
                        "ocr_recalibration_enabled": bool(OCR_RECALIBRATE_ENABLED),
                        "ocr_recalibration_min_quality": round(float(OCR_RECAL_MIN_QUALITY), 4),
                    },
                )


if __name__ == "__main__":
    main()



