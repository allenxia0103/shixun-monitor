"""Frame enhancement helpers for CNN-based detection pipelines."""
from __future__ import annotations

from typing import Dict, Tuple

import cv2
import numpy as np


def _safe_float(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _suggest_gamma(brightness: float) -> float:
    if brightness < 65:
        return 0.65
    if brightness < 90:
        return 0.8
    if brightness > 190:
        return 1.25
    if brightness > 160:
        return 1.12
    return 1.0


def _apply_gamma(bgr: np.ndarray, gamma: float) -> np.ndarray:
    if abs(gamma - 1.0) < 1e-3:
        return bgr
    inv = 1.0 / max(1e-4, gamma)
    table = np.array([(i / 255.0) ** inv * 255.0 for i in np.arange(256)]).astype("uint8")
    return cv2.LUT(bgr, table)


def _clahe_luma(bgr: np.ndarray, clip_limit: float = 2.0) -> np.ndarray:
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
    l, a, b = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=max(0.5, clip_limit), tileGridSize=(8, 8))
    l2 = clahe.apply(l)
    merged = cv2.merge((l2, a, b))
    return cv2.cvtColor(merged, cv2.COLOR_LAB2BGR)


def _unsharp_mask(bgr: np.ndarray, amount: float = 1.2, sigma: float = 1.2) -> np.ndarray:
    blur = cv2.GaussianBlur(bgr, (0, 0), sigmaX=max(0.1, sigma), sigmaY=max(0.1, sigma))
    return cv2.addWeighted(bgr, 1.0 + amount, blur, -amount, 0)


def frame_quality(frame_bgr: np.ndarray) -> Dict[str, float]:
    gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
    brightness = float(np.mean(gray))
    contrast = float(np.std(gray))
    sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    quality = (
        min(40.0, max(0.0, contrast * 0.7))
        + min(40.0, max(0.0, sharpness / 8.0))
        + min(20.0, max(0.0, 20.0 - abs(brightness - 125.0) * 0.16))
    )
    return {
        "brightness": round(brightness, 2),
        "contrast": round(contrast, 2),
        "sharpness": round(sharpness, 2),
        "quality": round(max(0.0, min(100.0, quality)), 2),
    }


def enhance_for_cnn(
    frame_bgr: np.ndarray,
    *,
    enabled: bool = True,
    auto_gamma: bool = True,
    clahe: bool = True,
    denoise: bool = True,
    sharpen: bool = True,
) -> Tuple[np.ndarray, Dict[str, float]]:
    if frame_bgr is None:
        return frame_bgr, {"brightness": 0.0, "contrast": 0.0, "sharpness": 0.0, "quality": 0.0}

    work = frame_bgr.copy()
    before = frame_quality(work)
    gamma_used = 1.0

    if enabled:
        if auto_gamma:
            gamma_used = _suggest_gamma(before["brightness"])
            work = _apply_gamma(work, gamma_used)
        if clahe:
            work = _clahe_luma(work)
        if denoise:
            work = cv2.bilateralFilter(work, d=5, sigmaColor=40, sigmaSpace=40)
        if sharpen:
            work = _unsharp_mask(work, amount=0.85, sigma=1.1)

    after = frame_quality(work)
    after["gamma"] = round(_safe_float(gamma_used, 1.0), 3)
    after["enabled"] = 1.0 if enabled else 0.0
    return work, after
