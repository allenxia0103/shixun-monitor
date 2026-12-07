"""Shared helpers for model loading."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Dict, Iterable, List, Optional


def resolve_model_path(
    primary: str,
    fallbacks: Optional[Iterable[str]] = None,
    *,
    allow_basename_download: bool = True,
) -> List[str]:
    """Return a list of candidate model paths to try in order.

    - Prefer existing files.
    - If missing and allow_basename_download=True, fall back to basename so
      Ultralytics can auto-download (e.g., models/yolo11n.pt -> yolo11n.pt).
    """
    candidates: List[str] = []
    if primary:
        candidates.append(primary)
    if fallbacks:
        candidates.extend([c for c in fallbacks if c])

    resolved: List[str] = []
    for cand in candidates:
        if os.path.exists(cand):
            resolved.append(cand)
            continue
        if allow_basename_download and os.path.sep in cand:
            base = os.path.basename(cand)
            if base:
                resolved.append(base)
            else:
                resolved.append(cand)
        else:
            resolved.append(cand)
    return resolved


def _profile_file_path(custom_path: Optional[str] = None) -> Path:
    path = custom_path or os.getenv("MODEL_PROFILE_FILE", "models/model_profiles.json")
    return Path(path)


def load_model_profiles(path: Optional[str] = None) -> Dict[str, object]:
    """Load model profile config (JSON). Returns empty dict if missing/invalid."""
    profile_path = _profile_file_path(path)
    if not profile_path.exists():
        return {}
    try:
        with profile_path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except Exception:
        return {}
    return {}


def get_profile_settings(task: str, *, profile_name: Optional[str] = None) -> Dict[str, object]:
    """Return task-specific settings for the active model profile."""
    name = (profile_name or os.getenv("MODEL_PROFILE", "")).strip()
    if not name:
        return {}
    profiles = load_model_profiles()
    profile = profiles.get(name)
    if not isinstance(profile, dict):
        return {}
    settings = profile.get(task, {})
    if isinstance(settings, dict):
        return settings
    return {}


def get_profile_value(task: str, key: str, default: object = None) -> object:
    settings = get_profile_settings(task)
    if not settings:
        return default
    return settings.get(key, default)
