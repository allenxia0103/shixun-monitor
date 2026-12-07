from __future__ import annotations

import math
import time
from io import BytesIO

from django.conf import settings
from PIL import Image

_FRAME_WIDTH = 64
_FRAME_HEIGHT = 48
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


def _open_rgb_and_gray(image_bytes: bytes) -> tuple[bytes, bytes] | None:
    try:
        image = Image.open(BytesIO(image_bytes))
        rgb = image.convert("RGB").resize((_FRAME_WIDTH, _FRAME_HEIGHT))
        gray = image.convert("L").resize((_FRAME_WIDTH, _FRAME_HEIGHT))
        return rgb.tobytes(), gray.tobytes()
    except Exception:
        return None


def _mean_and_std(sig: bytes) -> tuple[float, float]:
    length = len(sig)
    if length <= 0:
        return 0.0, 0.0
    mv = memoryview(sig)
    total = 0.0
    for idx in range(length):
        total += float(mv[idx])
    mean_val = total / float(length)
    var = 0.0
    for idx in range(length):
        diff = float(mv[idx]) - mean_val
        var += diff * diff
    std = math.sqrt(var / float(length))
    return mean_val, std


def _sharpness(gray_sig: bytes) -> float:
    mv = memoryview(gray_sig)
    total = 0.0
    count = 0
    for y in range(_FRAME_HEIGHT - 1):
        row = y * _FRAME_WIDTH
        row_next = (y + 1) * _FRAME_WIDTH
        for x in range(_FRAME_WIDTH - 1):
            idx = row + x
            right = idx + 1
            down = row_next + x
            total += abs(int(mv[idx]) - int(mv[right]))
            total += abs(int(mv[idx]) - int(mv[down]))
            count += 2
    if count <= 0:
        return 0.0
    return total / float(count)


def _noise(gray_sig: bytes) -> float:
    mv = memoryview(gray_sig)
    total = 0.0
    count = 0
    for y in range(1, _FRAME_HEIGHT - 1):
        row = y * _FRAME_WIDTH
        row_up = (y - 1) * _FRAME_WIDTH
        row_down = (y + 1) * _FRAME_WIDTH
        for x in range(1, _FRAME_WIDTH - 1):
            idx = row + x
            center = int(mv[idx])
            left = int(mv[idx - 1])
            right = int(mv[idx + 1])
            up = int(mv[row_up + x])
            down = int(mv[row_down + x])
            resid = abs((center * 4) - (left + right + up + down))
            total += resid / 4.0
            count += 1
    if count <= 0:
        return 0.0
    return total / float(count)


def _color_cast(rgb_sig: bytes) -> float:
    mv = memoryview(rgb_sig)
    length = len(mv)
    if length <= 0:
        return 0.0
    px_count = max(1, length // 3)
    sum_r = 0.0
    sum_g = 0.0
    sum_b = 0.0
    for idx in range(0, length - 2, 3):
        sum_r += float(mv[idx])
        sum_g += float(mv[idx + 1])
        sum_b += float(mv[idx + 2])
    mean_r = sum_r / float(px_count)
    mean_g = sum_g / float(px_count)
    mean_b = sum_b / float(px_count)
    center = (mean_r + mean_g + mean_b) / 3.0
    return (abs(mean_r - center) + abs(mean_g - center) + abs(mean_b - center)) / 3.0


def _mean_abs_diff(a: bytes, b: bytes) -> float:
    mv_a = memoryview(a)
    mv_b = memoryview(b)
    length = min(len(mv_a), len(mv_b))
    if length <= 0:
        return 1.0
    total = 0
    for idx in range(length):
        total += abs(int(mv_a[idx]) - int(mv_b[idx]))
    return total / float(length * 255.0)


def _quality_score(
    brightness: float,
    contrast: float,
    sharpness: float,
    noise: float,
    color_cast: float,
) -> float:
    brightness_score = max(0.0, 100.0 - min(100.0, abs(brightness - 125.0) * 1.1))
    contrast_score = min(100.0, max(0.0, contrast * 3.2))
    sharpness_score = min(100.0, max(0.0, sharpness * 3.5))
    noise_penalty = min(45.0, max(0.0, (noise - 12.0) * 1.8))
    cast_penalty = min(30.0, max(0.0, (color_cast - 8.0) * 1.5))
    score = (
        brightness_score * 0.34
        + contrast_score * 0.24
        + sharpness_score * 0.32
        - noise_penalty * 0.07
        - cast_penalty * 0.03
    )
    return max(0.0, min(100.0, score))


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


def assess_frame_quality(device_id: str, image_bytes: bytes) -> dict | None:
    if not device_id or not image_bytes:
        return None

    decoded = _open_rgb_and_gray(image_bytes)
    if decoded is None:
        return None
    rgb_sig, gray_sig = decoded

    brightness, contrast = _mean_and_std(gray_sig)
    sharpness = _sharpness(gray_sig)
    noise = _noise(gray_sig)
    color_cast = _color_cast(rgb_sig)
    score = _quality_score(brightness, contrast, sharpness, noise, color_cast)

    freeze_similarity_threshold = _setting_float("VISION_FREEZE_SIMILARITY", 0.995)
    freeze_streak_threshold = max(1, _setting_int("VISION_FREEZE_STREAK", 3))
    cache_seconds = max(1.0, _setting_float("BEHAVIOR_CACHE_SECONDS", 20.0))

    now_ts = time.time()
    _cleanup_cache(now_ts, ttl_seconds=cache_seconds * 3.0)
    slot = _CACHE.get(device_id) or {}
    last_gray = slot.get("last_gray")
    last_ts = float(slot.get("last_ts") or 0.0)
    freeze_streak = int(slot.get("freeze_streak") or 0)
    freeze_similarity = 0.0
    if isinstance(last_gray, (bytes, bytearray)) and now_ts - last_ts <= cache_seconds:
        diff = _mean_abs_diff(gray_sig, bytes(last_gray))
        freeze_similarity = max(0.0, min(1.0, 1.0 - diff))
        if freeze_similarity >= freeze_similarity_threshold:
            freeze_streak += 1
        else:
            freeze_streak = 0
    else:
        freeze_streak = 0

    _CACHE[device_id] = {
        "last_gray": gray_sig,
        "last_ts": now_ts,
        "freeze_streak": freeze_streak,
    }

    brightness_low = _setting_float("VISION_BRIGHTNESS_LOW", 40.0)
    brightness_high = _setting_float("VISION_BRIGHTNESS_HIGH", 215.0)
    contrast_low = _setting_float("VISION_CONTRAST_LOW", 10.0)
    sharpness_low = _setting_float("VISION_SHARPNESS_LOW", 10.0)
    noise_high = _setting_float("VISION_NOISE_HIGH", 22.0)
    color_cast_high = _setting_float("VISION_COLOR_CAST_HIGH", 28.0)

    issues: list[str] = []
    if brightness < brightness_low:
        issues.append("brightness_low")
    if brightness > brightness_high:
        issues.append("brightness_high")
    if contrast < contrast_low:
        issues.append("contrast_low")
    if sharpness < sharpness_low:
        issues.append("blur")
    if noise > noise_high:
        issues.append("noise_high")
    if color_cast > color_cast_high:
        issues.append("color_cast")
    if freeze_streak >= freeze_streak_threshold:
        issues.append("frame_freeze")

    return {
        "model": "frame_quality_v2",
        "quality": round(float(score), 2),
        "brightness": round(float(brightness), 2),
        "contrast": round(float(contrast), 2),
        "sharpness": round(float(sharpness), 2),
        "noise": round(float(noise), 2),
        "color_cast": round(float(color_cast), 2),
        "freeze_similarity": round(float(freeze_similarity), 4),
        "freeze_streak": int(freeze_streak),
        "issues": issues,
    }
