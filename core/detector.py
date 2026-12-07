import os
from io import BytesIO

from django.conf import settings
from PIL import Image

try:
    from ultralytics import YOLO
except Exception:  # pragma: no cover - optional dependency
    YOLO = None

_MODEL = None

# 常见类别中文映射（可按需扩展）
LABEL_MAP = {
    "person": "人员",
    "bicycle": "自行车",
    "motorcycle": "摩托车",
    "car": "汽车",
    "bus": "公交车",
    "truck": "卡车",
    "train": "火车",
    "backpack": "背包",
    "handbag": "手提包",
    "suitcase": "行李箱",
    "bottle": "瓶子",
    "cell phone": "手机",
    "laptop": "笔记本电脑",
    "tv": "电视",
    "chair": "椅子",
}

VEHICLE_LABELS = {
    "bicycle",
    "motorcycle",
    "car",
    "bus",
    "truck",
    "train",
}


def _get_model():
    global _MODEL
    if not getattr(settings, "DETECTION_ENABLED", False):
        return None
    if YOLO is None:
        return None
    if _MODEL is not None:
        return _MODEL

    model_path = getattr(settings, "DETECTION_MODEL_PATH", "")
    if not model_path or not os.path.exists(model_path):
        return None

    _MODEL = YOLO(model_path)
    return _MODEL


def _predict(image_bytes, max_det=8):
    model = _get_model()
    if model is None:
        return []

    try:
        image = Image.open(BytesIO(image_bytes)).convert("RGB")
    except Exception:
        return []

    device = getattr(settings, "DETECTION_DEVICE", "cpu")
    imgsz = int(getattr(settings, "DETECTION_IMG_SIZE", 640))
    conf = float(getattr(settings, "DETECTION_CONF", 0.25))

    try:
        results = model.predict(
            source=image,
            imgsz=imgsz,
            conf=conf,
            device=device,
            verbose=False,
            max_det=max_det,
        )
    except Exception:
        return []

    if not results:
        return []

    r = results[0]
    names = getattr(r, "names", None) or getattr(model, "names", {})
    boxes = getattr(r, "boxes", None)
    if boxes is None:
        return []

    detections = []
    for cls, conf_val in zip(boxes.cls.tolist(), boxes.conf.tolist()):
        label = names.get(int(cls), str(int(cls)))
        detections.append({"label": label, "confidence": float(conf_val)})
    return detections


def detect_objects_summary(image_bytes):
    detections = _predict(image_bytes, max_det=10)
    if not detections:
        return None

    primary = max(detections, key=lambda item: item.get("confidence", 0))
    raw_label = primary.get("label")
    label = LABEL_MAP.get(raw_label, raw_label or "未知")

    person_count = 0
    vehicle_count = 0
    for item in detections:
        raw = item.get("label")
        if raw == "person":
            person_count += 1
        if raw in VEHICLE_LABELS:
            vehicle_count += 1

    return {
        "label": label,
        "raw_label": raw_label,
        "confidence": primary.get("confidence"),
        "person_count": person_count,
        "vehicle_count": vehicle_count,
        "total": len(detections),
    }


def detect_primary_object(image_bytes):
    summary = detect_objects_summary(image_bytes)
    if not summary:
        return None
    return {
        "label": summary.get("label"),
        "raw_label": summary.get("raw_label"),
        "confidence": summary.get("confidence"),
    }
