from __future__ import annotations

import time
from io import BytesIO

from django.conf import settings
from PIL import Image

_CACHE: dict[str, dict[str, object]] = {}


def _image_signature(image_bytes: bytes) -> bytes | None:
    try:
        image = Image.open(BytesIO(image_bytes)).convert("L")
        image = image.resize((32, 24))
        return image.tobytes()
    except Exception:
        return None


def _motion_score(device_id: str, image_bytes: bytes) -> float | None:
    signature = _image_signature(image_bytes)
    if signature is None:
        return None

    now_ts = time.time()
    cache_seconds = int(getattr(settings, "BEHAVIOR_CACHE_SECONDS", 20))
    cached = _CACHE.get(device_id)
    _CACHE[device_id] = {"sig": signature, "ts": now_ts}

    if not cached:
        return None
    last_ts = cached.get("ts", 0)
    last_sig = cached.get("sig")
    if not isinstance(last_sig, (bytes, bytearray)):
        return None
    if now_ts - float(last_ts) > cache_seconds:
        return None

    total = 0
    mv_prev = memoryview(last_sig)
    mv_curr = memoryview(signature)
    length = min(len(mv_prev), len(mv_curr))
    for i in range(length):
        total += abs(mv_curr[i] - mv_prev[i])
    if length == 0:
        return None
    return total / length


def infer_behavior(
    image_bytes: bytes | None,
    object_label: str | None,
    detected_summary: dict | None,
    device_id: str,
    event_type: str | None = None,
):
    if not getattr(settings, "BEHAVIOR_ENABLED", True):
        return None
    if not image_bytes:
        return None

    score = _motion_score(device_id, image_bytes)
    if score is None:
        return None

    low = float(getattr(settings, "BEHAVIOR_DIFF_LOW", 4.0))
    mid = float(getattr(settings, "BEHAVIOR_DIFF_MID", 12.0))
    high = float(getattr(settings, "BEHAVIOR_DIFF_HIGH", 22.0))

    raw_label = None
    person_count = 0
    vehicle_count = 0
    if detected_summary:
        raw_label = detected_summary.get("raw_label")
        person_count = int(detected_summary.get("person_count") or 0)
        vehicle_count = int(detected_summary.get("vehicle_count") or 0)

    is_person = raw_label == "person" or (object_label in {"人员", "人", "person"})
    is_vehicle = raw_label in {"car", "bus", "truck", "motorcycle", "bicycle", "train"} or (
        object_label in {"汽车", "公交车", "卡车", "摩托车", "自行车", "火车"}
    )

    behavior = "静止"
    if is_person:
        if person_count >= 2 and score >= high:
            behavior = "打架斗殴"
        elif score >= high:
            behavior = "跑步"
        elif score >= mid:
            behavior = "散步"
        elif score >= low:
            behavior = "缓慢移动"
        else:
            behavior = "静止"
    elif is_vehicle:
        behavior = "行驶" if score >= mid else "静止"
    elif event_type == "intrusion" and score >= mid:
        behavior = "移动"

    confidence = min(1.0, score / max(high, 1))
    return {"behavior_label": behavior, "behavior_confidence": round(confidence, 3)}
