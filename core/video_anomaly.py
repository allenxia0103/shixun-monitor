from __future__ import annotations

import math
import time
from collections import deque
from io import BytesIO

from django.conf import settings
from PIL import Image

try:
    import cv2
except Exception:  # pragma: no cover
    cv2 = None

try:
    import numpy as np
except Exception:  # pragma: no cover
    np = None

_FRAME_WIDTH = 64
_FRAME_HEIGHT = 48
_BLOCK_SIZE = 8

_CACHE: dict[str, dict[str, object]] = {}


def _setting_float(name: str, default: float) -> float:
    try:
        return float(getattr(settings, name, default))
    except (TypeError, ValueError):
        return float(default)


def _setting_int(name: str, default: int) -> int:
    try:
        return int(getattr(settings, name, default))
    except (TypeError, ValueError):
        return int(default)


def _setting_str(name: str, default: str) -> str:
    return str(getattr(settings, name, default) or default).strip()


def _resolve_flow_backend() -> str:
    configured = _setting_str("TEMPORAL_FLOW_BACKEND", "lite").lower()
    if configured not in {"lite", "farneback", "auto"}:
        configured = "lite"
    if configured == "auto":
        configured = "farneback" if cv2 is not None and np is not None else "lite"
    if configured == "farneback" and (cv2 is None or np is None):
        return "lite"
    return configured


def _frame_signature(image_bytes: bytes) -> bytes | None:
    try:
        image = Image.open(BytesIO(image_bytes)).convert("L")
        image = image.resize((_FRAME_WIDTH, _FRAME_HEIGHT))
        return image.tobytes()
    except Exception:
        return None


def _mean_abs_diff(a: bytes, b: bytes) -> float:
    mv_a = memoryview(a)
    mv_b = memoryview(b)
    length = min(len(mv_a), len(mv_b))
    if length <= 0:
        return 0.0
    total = 0
    for idx in range(length):
        total += abs(int(mv_a[idx]) - int(mv_b[idx]))
    return total / float(length * 255.0)


def _prediction_error(curr: bytes, last: bytes, prev: bytes) -> float:
    mv_curr = memoryview(curr)
    mv_last = memoryview(last)
    mv_prev = memoryview(prev)
    length = min(len(mv_curr), len(mv_last), len(mv_prev))
    if length <= 0:
        return 0.0
    total = 0
    for idx in range(length):
        pred = int(mv_last[idx]) + (int(mv_last[idx]) - int(mv_prev[idx]))
        if pred < 0:
            pred = 0
        elif pred > 255:
            pred = 255
        total += abs(int(mv_curr[idx]) - pred)
    return total / float(length * 255.0)


def _block_motion(curr: bytes, prev: bytes) -> list[float]:
    mv_curr = memoryview(curr)
    mv_prev = memoryview(prev)
    out: list[float] = []
    for by in range(0, _FRAME_HEIGHT, _BLOCK_SIZE):
        ey = min(_FRAME_HEIGHT, by + _BLOCK_SIZE)
        for bx in range(0, _FRAME_WIDTH, _BLOCK_SIZE):
            ex = min(_FRAME_WIDTH, bx + _BLOCK_SIZE)
            total = 0
            count = 0
            for y in range(by, ey):
                base = y * _FRAME_WIDTH
                for x in range(bx, ex):
                    idx = base + x
                    if idx >= len(mv_curr) or idx >= len(mv_prev):
                        continue
                    total += abs(int(mv_curr[idx]) - int(mv_prev[idx]))
                    count += 1
            if count <= 0:
                out.append(0.0)
            else:
                out.append(total / float(count * 255.0))
    return out


def _signature_to_gray_mat(signature: bytes):
    if np is None:
        return None
    expected = _FRAME_WIDTH * _FRAME_HEIGHT
    if len(signature) < expected:
        return None
    try:
        arr = np.frombuffer(signature, dtype=np.uint8, count=expected)
        return arr.reshape((_FRAME_HEIGHT, _FRAME_WIDTH))
    except Exception:
        return None


def _farneback_motion(curr: bytes, prev: bytes) -> list[float] | None:
    if cv2 is None or np is None:
        return None

    curr_mat = _signature_to_gray_mat(curr)
    prev_mat = _signature_to_gray_mat(prev)
    if curr_mat is None or prev_mat is None:
        return None

    pyr_scale = min(0.95, max(0.05, _setting_float("TEMPORAL_FARNEBACK_PYRSCALE", 0.5)))
    levels = max(1, _setting_int("TEMPORAL_FARNEBACK_LEVELS", 3))
    winsize = max(3, _setting_int("TEMPORAL_FARNEBACK_WINSIZE", 15))
    iterations = max(1, _setting_int("TEMPORAL_FARNEBACK_ITERATIONS", 3))
    poly_n = max(5, _setting_int("TEMPORAL_FARNEBACK_POLY_N", 5))
    if poly_n % 2 == 0:
        poly_n += 1
    poly_sigma = max(0.5, _setting_float("TEMPORAL_FARNEBACK_POLY_SIGMA", 1.2))
    flags = max(0, _setting_int("TEMPORAL_FARNEBACK_FLAGS", 0))
    flow_mag_ref = max(0.2, _setting_float("TEMPORAL_FLOW_MAG_REF", 2.5))

    try:
        flow = cv2.calcOpticalFlowFarneback(
            prev_mat,
            curr_mat,
            None,
            pyr_scale,
            levels,
            winsize,
            iterations,
            poly_n,
            poly_sigma,
            flags,
        )
        mag = np.sqrt(flow[..., 0] * flow[..., 0] + flow[..., 1] * flow[..., 1])
    except Exception:
        return None

    out: list[float] = []
    for by in range(0, _FRAME_HEIGHT, _BLOCK_SIZE):
        ey = min(_FRAME_HEIGHT, by + _BLOCK_SIZE)
        for bx in range(0, _FRAME_WIDTH, _BLOCK_SIZE):
            ex = min(_FRAME_WIDTH, bx + _BLOCK_SIZE)
            block = mag[by:ey, bx:ex]
            if block.size <= 0:
                out.append(0.0)
                continue
            score = float(block.mean()) / flow_mag_ref
            if score < 0.0:
                score = 0.0
            elif score > 1.0:
                score = 1.0
            out.append(score)
    return out


def _motion_vector(curr: bytes, prev: bytes, backend: str) -> tuple[list[float], str]:
    desired = str(backend or "lite").strip().lower()
    if desired == "farneback":
        motion = _farneback_motion(curr, prev)
        if isinstance(motion, list) and motion:
            return motion, "farneback"
    return _block_motion(curr, prev), "lite"


def _vector_l1(a: list[float], b: list[float]) -> float:
    length = min(len(a), len(b))
    if length <= 0:
        return 0.0
    total = 0.0
    for idx in range(length):
        total += abs(float(a[idx]) - float(b[idx]))
    return total / float(length)


def _context_deviation(current: float, history: deque[float]) -> float:
    if not history:
        return 0.0
    mean_val = sum(history) / float(len(history))
    var = 0.0
    for item in history:
        var += (float(item) - mean_val) ** 2
    var = var / float(max(1, len(history)))
    std = max(1e-6, math.sqrt(var))
    z = (current - mean_val) / std
    if z <= 0:
        return 0.0
    return max(0.0, min(1.0, z / 3.0))


def _cleanup_cache(now_ts: float, ttl_seconds: float) -> None:
    if len(_CACHE) <= 128:
        return
    expired = []
    for device_id, row in _CACHE.items():
        last_ts = float(row.get("last_ts") or 0.0)
        if now_ts - last_ts > ttl_seconds:
            expired.append(device_id)
    for device_id in expired[:256]:
        _CACHE.pop(device_id, None)


def infer_temporal_anomaly(device_id: str, image_bytes: bytes) -> dict | None:
    if not device_id or not image_bytes:
        return None

    cache_seconds = max(1.0, _setting_float("BEHAVIOR_CACHE_SECONDS", 20.0))
    context_window = max(8, _setting_int("TEMPORAL_CONTEXT_WINDOW", 40))
    warmup_frames = max(2, _setting_int("TEMPORAL_WARMUP_FRAMES", 4))
    configured_backend = _resolve_flow_backend()

    weight_pred = max(0.0, _setting_float("TEMPORAL_WEIGHT_PRED", 0.5))
    weight_flow = max(0.0, _setting_float("TEMPORAL_WEIGHT_FLOW", 0.3))
    weight_ctx = max(0.0, _setting_float("TEMPORAL_WEIGHT_CONTEXT", 0.2))
    total_weight = max(1e-6, weight_pred + weight_flow + weight_ctx)
    weight_pred /= total_weight
    weight_flow /= total_weight
    weight_ctx /= total_weight

    signature = _frame_signature(image_bytes)
    if signature is None:
        return None

    now_ts = time.time()
    _cleanup_cache(now_ts, ttl_seconds=cache_seconds * 3.0)
    slot = _CACHE.get(device_id)
    if not slot:
        slot = {
            "last_sig": signature,
            "prev_sig": None,
            "last_flow": None,
            "history": deque(maxlen=context_window),
            "last_ts": now_ts,
        }
        _CACHE[device_id] = slot
        return None

    last_sig = slot.get("last_sig")
    prev_sig = slot.get("prev_sig")
    last_ts = float(slot.get("last_ts") or 0.0)
    history_obj = slot.get("history")
    if not isinstance(history_obj, deque):
        history_obj = deque(maxlen=context_window)
        slot["history"] = history_obj
    if history_obj.maxlen != context_window:
        history_obj = deque(history_obj, maxlen=context_window)
        slot["history"] = history_obj

    if not isinstance(last_sig, (bytes, bytearray)):
        slot["last_sig"] = signature
        slot["last_ts"] = now_ts
        return None

    if now_ts - last_ts > cache_seconds:
        history_obj.clear()
        slot["prev_sig"] = None
        slot["last_flow"] = None
        slot["last_sig"] = signature
        slot["last_ts"] = now_ts
        return None

    motion_score = _mean_abs_diff(signature, bytes(last_sig))
    context_score = _context_deviation(motion_score, history_obj)

    if isinstance(prev_sig, (bytes, bytearray)):
        pred_error = _prediction_error(signature, bytes(last_sig), bytes(prev_sig))
        flow_curr, active_backend = _motion_vector(signature, bytes(last_sig), configured_backend)
        flow_prev = slot.get("last_flow")
        if isinstance(flow_prev, list):
            flow_inconsistency = _vector_l1(flow_curr, flow_prev)
        else:
            flow_inconsistency = 0.0
    else:
        pred_error = motion_score
        flow_curr, active_backend = _motion_vector(signature, bytes(last_sig), configured_backend)
        flow_inconsistency = 0.0

    warmup = max(0.0, min(1.0, len(history_obj) / float(warmup_frames)))
    anomaly_score = (
        weight_pred * pred_error + weight_flow * flow_inconsistency + weight_ctx * context_score
    )
    anomaly_score = max(0.0, min(1.0, anomaly_score)) * warmup

    history_obj.append(motion_score)
    slot["prev_sig"] = bytes(last_sig)
    slot["last_sig"] = signature
    slot["last_flow"] = flow_curr
    slot["last_ts"] = now_ts

    model_name = "farneback_motion_context_v1" if active_backend == "farneback" else "lite_motion_context_v1"

    return {
        "model": model_name,
        "flow_backend": active_backend,
        "flow_backend_requested": configured_backend,
        "anomaly_score": round(float(anomaly_score), 4),
        "prediction_error": round(float(pred_error), 4),
        "flow_inconsistency": round(float(flow_inconsistency), 4),
        "context_deviation": round(float(context_score), 4),
        "motion_score": round(float(motion_score), 4),
        "history_frames": int(len(history_obj)),
        "warmup": round(float(warmup), 4),
    }
