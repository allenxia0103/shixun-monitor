from __future__ import annotations

import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.conf import settings
from django.utils import timezone

from core.maintenance import compute_recording_stats, compute_storage_stats
from core.models import Device, EdgeNode, Event

_SCOPE_EVENT_TYPES = {
    "traffic": ("plate", "speed", "parking", "flow"),
    "environment": ("fire", "smoke", "temperature"),
    "personnel": ("face", "entry", "exit", "fall", "crowd", "intrusion"),
}

_FIXED_DEVICE_SCOPE = {
    "CAM-002": "traffic",
    "CAM-003": "environment",
    "CAM-004": "personnel",
}

_SCOPE_LABEL = {
    "traffic": "车辆测试",
    "environment": "环境测试",
    "personnel": "人员测试",
    "general": "综合监控",
}


def _clamp_int(value, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = int(default)
    return max(int(minimum), min(int(maximum), parsed))


def _recording_stats_days() -> int:
    return _clamp_int(
        getattr(settings, "AI_PROXY_RECORDING_STATS_DAYS", 7),
        7,
        1,
        90,
    )


def _quota_mock_fallback_enabled() -> bool:
    return bool(getattr(settings, "AI_PROXY_MOCK_FALLBACK_ON_QUOTA", True))


def _serialize_device(device: Device | None) -> dict | None:
    if not device:
        return None
    return {
        "id": device.id,
        "device_id": device.device_id,
        "name": device.name,
        "status": device.status,
        "ip_address": device.ip_address,
        "stream_url": device.stream_url,
        "region": getattr(device.region, "name", ""),
        "police_type": getattr(device.police_type, "name", ""),
        "last_seen": device.last_seen,
    }


def _serialize_edge_node(node: EdgeNode | None) -> dict | None:
    if not node:
        return None
    return {
        "id": node.id,
        "node_id": node.node_id,
        "name": node.name,
        "host": node.host,
        "ip_address": node.ip_address,
        "version": node.version,
        "runtime": node.runtime,
        "status": node.status,
        "capabilities": node.capabilities if isinstance(node.capabilities, list) else [],
        "last_seen": node.last_seen,
    }


def _serialize_event(event: Event) -> dict:
    extra = event.extra if isinstance(event.extra, dict) else {}
    return {
        "id": event.id,
        "device_id": event.device.device_id,
        "device_name": event.device.name,
        "event_type": event.event_type,
        "level": event.level,
        "confidence": float(event.confidence) if event.confidence is not None else None,
        "object_label": event.object_label,
        "behavior_label": event.behavior_label,
        "occurred_at": event.occurred_at,
        "acknowledged": event.acknowledged,
        "is_false_alarm": event.is_false_alarm,
        "snapshot_url": event.snapshot_url,
        "extra": {
            key: extra.get(key)
            for key in (
                "identity_id",
                "track_id",
                "fused_score",
                "quality_issue_count",
                "temporal_anomaly",
                "evidence_chain",
            )
            if key in extra
        },
    }


def _event_level_label(level) -> str:
    try:
        level_num = int(level)
    except (TypeError, ValueError):
        level_num = 0
    return {1: "一般", 2: "重要", 3: "紧急"}.get(level_num, "未知")


def _event_type_label(event_type: str) -> str:
    return {
        "crowd": "人员聚集",
        "intrusion": "区域入侵",
        "plate": "车牌识别",
        "speed": "速度检测",
        "flow": "流量统计",
        "parking": "违停检测",
        "fire": "火灾检测",
        "smoke": "烟雾检测",
        "temperature": "温度异常",
        "face": "人脸识别",
        "entry": "入场统计",
        "exit": "离场统计",
        "fall": "人员摔倒",
        "other": "其他事件",
    }.get(str(event_type or "").strip(), str(event_type or "未知事件"))


def _infer_device_scope(device: Device, event_qs) -> str:
    device_key = str(getattr(device, "device_id", "") or "").strip().upper()
    if device_key in _FIXED_DEVICE_SCOPE:
        return _FIXED_DEVICE_SCOPE[device_key]

    name = str(getattr(device, "name", "") or "").strip()
    if any(token in name for token in ("车辆", "车流", "车牌")):
        return "traffic"
    if any(token in name for token in ("环境", "烟雾", "火情")):
        return "environment"
    if any(token in name for token in ("人员", "人脸", "摔倒")):
        return "personnel"

    scope_counts = {
        scope: event_qs.filter(event_type__in=types).count()
        for scope, types in _SCOPE_EVENT_TYPES.items()
    }
    top_scope = max(scope_counts, key=scope_counts.get) if scope_counts else "general"
    return top_scope if int(scope_counts.get(top_scope) or 0) > 0 else "general"


def _count_since(event_qs, *, event_types: tuple[str, ...], since) -> int:
    return event_qs.filter(event_type__in=event_types, occurred_at__gte=since).count()


def _extract_recent_extra_int(event_qs, *, event_types: tuple[str, ...], keys: tuple[str, ...]) -> int | None:
    rows = list(event_qs.filter(event_type__in=event_types).order_by("-occurred_at", "-id")[:12])
    for item in rows:
        extra = item.extra if isinstance(item.extra, dict) else {}
        for key in keys:
            raw = extra.get(key)
            try:
                value = int(float(raw))
            except (TypeError, ValueError):
                continue
            if value >= 0:
                return value
    return None


def _build_device_alert_brief(device: Device | None, event_qs) -> dict | None:
    if not device:
        return None

    now = timezone.now()
    since_24h = now - timezone.timedelta(hours=24)
    since_1h = now - timezone.timedelta(hours=1)
    scope = _infer_device_scope(device, event_qs)
    scope_label = _SCOPE_LABEL.get(scope, _SCOPE_LABEL["general"])

    latest = event_qs.order_by("-occurred_at", "-id").first()
    payload: dict[str, object] = {
        "device_id": device.device_id,
        "device_name": device.name,
        "scope": scope,
        "scope_label": scope_label,
        "has_recent_alert": bool(latest),
        "latest_event_type": str(getattr(latest, "event_type", "") or ""),
        "latest_event_type_label": _event_type_label(getattr(latest, "event_type", "")),
        "latest_level": int(getattr(latest, "level", 0) or 0) if latest else 0,
        "latest_level_label": _event_level_label(getattr(latest, "level", 0)),
        "latest_occurred_at": getattr(latest, "occurred_at", None),
        "latest_object_label": str(getattr(latest, "object_label", "") or ""),
    }

    triggered_stats: dict[str, int] = {}
    if scope == "traffic":
        plate_24h = _count_since(event_qs, event_types=("plate",), since=since_24h)
        speed_24h = _count_since(event_qs, event_types=("speed",), since=since_24h)
        parking_24h = _count_since(event_qs, event_types=("parking",), since=since_24h)
        flow_24h = _count_since(event_qs, event_types=("flow",), since=since_24h)
        flow_1h = _count_since(event_qs, event_types=("flow",), since=since_1h)
        triggered_stats = {
            "车牌识别": int(plate_24h),
            "速度检测": int(speed_24h),
            "违停检测": int(parking_24h),
            "流量统计": int(flow_24h),
        }
        payload.update(
            {
                "flow_last_hour": int(flow_1h),
                "flow_last_24h": int(flow_24h),
            }
        )
    elif scope == "environment":
        fire_24h = _count_since(event_qs, event_types=("fire",), since=since_24h)
        smoke_24h = _count_since(event_qs, event_types=("smoke",), since=since_24h)
        temp_24h = _count_since(event_qs, event_types=("temperature",), since=since_24h)
        triggered_stats = {
            "火灾检测": int(fire_24h),
            "烟雾检测": int(smoke_24h),
            "温度异常": int(temp_24h),
        }
        payload.update({"smoke_last_24h": int(smoke_24h)})
    elif scope == "personnel":
        entry_24h = _count_since(event_qs, event_types=("entry",), since=since_24h)
        exit_24h = _count_since(event_qs, event_types=("exit",), since=since_24h)
        face_24h = _count_since(event_qs, event_types=("face",), since=since_24h)
        fall_24h = _count_since(event_qs, event_types=("fall",), since=since_24h)
        crowd_24h = _count_since(event_qs, event_types=("crowd",), since=since_24h)
        intrusion_24h = _count_since(event_qs, event_types=("intrusion",), since=since_24h)
        current_people = _extract_recent_extra_int(
            event_qs,
            event_types=_SCOPE_EVENT_TYPES["personnel"],
            keys=("person_count", "current_count", "total_count"),
        )
        if current_people is None:
            current_people = max(0, int(entry_24h) - int(exit_24h))
        triggered_stats = {
            "入场统计": int(entry_24h),
            "离场统计": int(exit_24h),
            "人脸识别": int(face_24h),
            "人员摔倒": int(fall_24h),
            "人员聚集": int(crowd_24h),
            "区域入侵": int(intrusion_24h),
        }
        payload.update(
            {
                "current_people": int(current_people),
                "fall_last_24h": int(fall_24h),
                "has_fall_warning": bool(fall_24h > 0),
            }
        )
    else:
        recent_types = list(
            event_qs.filter(occurred_at__gte=since_24h)
            .values_list("event_type", flat=True)
            .order_by("-occurred_at")[:8]
        )
        for et in recent_types:
            key = _event_type_label(et)
            triggered_stats[key] = int(triggered_stats.get(key) or 0) + 1

    payload["triggered_stats"] = triggered_stats
    payload["triggered_labels"] = [
        key for key, value in triggered_stats.items() if int(value or 0) > 0
    ]
    return payload


def build_context_snapshot(
    *,
    device_id: str = "",
    node_id: str = "",
    event_type: str = "",
    event_limit: int = 5,
) -> dict:
    event_limit = _clamp_int(event_limit, 5, 1, 20)
    device = (
        Device.objects.select_related("region", "police_type")
        .filter(device_id=str(device_id or "").strip())
        .first()
        if str(device_id or "").strip()
        else None
    )
    node = (
        EdgeNode.objects.filter(node_id=str(node_id or "").strip()).first()
        if str(node_id or "").strip()
        else None
    )

    recent_qs = Event.objects.select_related("device").order_by("-occurred_at", "-id")
    if device:
        recent_qs = recent_qs.filter(device=device)
    if event_type:
        recent_qs = recent_qs.filter(event_type=str(event_type).strip())
    recent_events = [_serialize_event(item) for item in recent_qs[:event_limit]]

    event_qs = Event.objects.all()
    if device:
        event_qs = event_qs.filter(device=device)

    summary = {
        "total_events": event_qs.count(),
        "unresolved_events": event_qs.filter(
            acknowledged=False,
            is_false_alarm=False,
        ).count(),
        "critical_events": event_qs.filter(level=3).count(),
        "recent_event_types": sorted(
            {
                item["event_type"]
                for item in recent_events
                if str(item.get("event_type") or "").strip()
            }
        ),
        "generated_at": timezone.now(),
    }

    return {
        "summary": summary,
        "device": _serialize_device(device),
        "edge_node": _serialize_edge_node(node),
        "recent_events": recent_events,
        "storage": compute_storage_stats(),
        "recordings": compute_recording_stats(_recording_stats_days()),
    }


def run_action(action: str, payload: dict) -> dict:
    action_name = str(action or "").strip().lower()
    device_id = str(payload.get("device_id") or "").strip()
    node_id = str(payload.get("node_id") or "").strip()
    event_type = str(payload.get("event_type") or "").strip()
    limit = _clamp_int(payload.get("limit"), 5, 1, 20)

    if action_name == "get_device_status":
        device = (
            Device.objects.select_related("region", "police_type")
            .filter(device_id=device_id)
            .first()
            if device_id
            else None
        )
        node = EdgeNode.objects.filter(node_id=node_id).first() if node_id else None
        return {
            "device": _serialize_device(device),
            "edge_node": _serialize_edge_node(node),
        }

    if action_name == "get_recent_events":
        context = build_context_snapshot(
            device_id=device_id,
            node_id=node_id,
            event_type=event_type,
            event_limit=limit,
        )
        return {
            "summary": context["summary"],
            "recent_events": context["recent_events"],
        }

    if action_name == "get_storage_stats":
        return {
            "storage": compute_storage_stats(),
            "recordings": compute_recording_stats(_recording_stats_days()),
        }

    if action_name == "get_edge_status":
        node = EdgeNode.objects.filter(node_id=node_id).first() if node_id else None
        return {"edge_node": _serialize_edge_node(node)}

    raise ValueError("invalid_action")


def _openai_settings() -> tuple[str, str, str, int]:
    api_key = str(getattr(settings, "AI_PROXY_OPENAI_API_KEY", "") or "").strip()
    base_url = str(
        getattr(settings, "AI_PROXY_OPENAI_BASE_URL", "https://api.openai.com/v1") or ""
    ).strip()
    model = str(getattr(settings, "AI_PROXY_OPENAI_MODEL", "gpt-4.1-mini") or "").strip()
    timeout_seconds = _clamp_int(
        getattr(settings, "AI_PROXY_OPENAI_TIMEOUT_SECONDS", 20),
        20,
        5,
        120,
    )
    return api_key, base_url.rstrip("/"), model, timeout_seconds


def _system_prompt() -> str:
    configured = str(getattr(settings, "AI_PROXY_SYSTEM_PROMPT", "") or "").strip()
    if configured:
        return configured
    return (
        "你是视频监控管理系统的后端智能助手。"
        "请使用简体中文，优先基于提供的上下文回答。"
        "如果上下文信息不足，请明确说明“当前上下文不足”，不要编造。"
        "回答保持简洁，涉及设备、事件、时间和状态时尽量直接引用已有字段。"
    )


def _compact_context_for_prompt(context: dict) -> dict:
    if not isinstance(context, dict):
        return {}

    summary = context.get("summary") if isinstance(context.get("summary"), dict) else {}
    device = context.get("device") if isinstance(context.get("device"), dict) else None
    edge_node = context.get("edge_node") if isinstance(context.get("edge_node"), dict) else None
    storage = context.get("storage") if isinstance(context.get("storage"), dict) else {}
    recordings = context.get("recordings") if isinstance(context.get("recordings"), dict) else {}

    compact_events = []
    recent_events = context.get("recent_events") if isinstance(context.get("recent_events"), list) else []
    for event in recent_events:
        if not isinstance(event, dict):
            continue
        compact_events.append(
            {
                "id": event.get("id"),
                "device_id": event.get("device_id"),
                "device_name": event.get("device_name"),
                "event_type": event.get("event_type"),
                "level": event.get("level"),
                "confidence": event.get("confidence"),
                "object_label": event.get("object_label"),
                "behavior_label": event.get("behavior_label"),
                "occurred_at": event.get("occurred_at"),
                "acknowledged": event.get("acknowledged"),
                "is_false_alarm": event.get("is_false_alarm"),
            }
        )

    compact = {
        "summary": {
            "total_events": summary.get("total_events"),
            "unresolved_events": summary.get("unresolved_events"),
            "critical_events": summary.get("critical_events"),
            "recent_event_types": summary.get("recent_event_types"),
            "generated_at": summary.get("generated_at"),
        },
        "device": device,
        "edge_node": edge_node,
        "recent_events": compact_events,
        "storage": {
            "storage_total_gb": storage.get("storage_total_gb"),
            "storage_used_gb": storage.get("storage_used_gb"),
            "storage_free_gb": storage.get("storage_free_gb"),
            "storage_usage_percent": storage.get("storage_usage_percent"),
            "media_used_mb": storage.get("media_used_mb"),
        },
        "recordings": {
            "days": recordings.get("days"),
            "video_total": recordings.get("video_total"),
            "snapshot_total": recordings.get("snapshot_total"),
        },
    }
    return compact


def _build_chat_messages(
    message: str,
    context: dict,
    action_result: dict | None = None,
) -> list[dict]:
    context_blob = json.dumps(
        _compact_context_for_prompt(context),
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    user_parts = [
        f"用户问题：{str(message or '').strip()}",
        f"系统上下文(JSON)：{context_blob}",
    ]
    if action_result is not None:
        user_parts.append(
            "动作执行结果(JSON)："
            + json.dumps(action_result, ensure_ascii=False, sort_keys=True, default=str)
        )
    return [
        {"role": "system", "content": _system_prompt()},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]


def _extract_chat_text(payload: dict) -> str:
    choices = payload.get("choices")
    if isinstance(choices, list) and choices:
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        if isinstance(message, dict):
            content = message.get("content")
            if isinstance(content, str) and content.strip():
                return content.strip()
            if isinstance(content, list):
                parts: list[str] = []
                for item in content:
                    if isinstance(item, dict):
                        text = item.get("text") or item.get("content")
                        if isinstance(text, str) and text.strip():
                            parts.append(text.strip())
                if parts:
                    return "\n".join(parts).strip()
    return ""


def _extract_openai_error(detail: dict) -> dict:
    if not isinstance(detail, dict):
        return {}
    error = detail.get("error")
    return error if isinstance(error, dict) else {}


def is_quota_error_detail(detail: dict) -> bool:
    if not _quota_mock_fallback_enabled():
        return False
    error = _extract_openai_error(detail)
    code = str(error.get("code") or "").strip().lower()
    err_type = str(error.get("type") or "").strip().lower()
    message = str(error.get("message") or "").strip().lower()
    return (
        code == "insufficient_quota"
        or err_type == "insufficient_quota"
        or "insufficient_quota" in message
        or "exceeded your current quota" in message
    )


def build_mock_reply(
    *,
    message: str,
    context: dict,
    action_result: dict | None = None,
    reason: str = "mock_fallback",
) -> tuple[str, dict]:
    text = str(message or "").strip()
    if ("只回复" in text or "只返回" in text or "仅回复" in text) and "连接成功" in text:
        reply = "连接成功"
    else:
        summary = context.get("summary") if isinstance(context, dict) else {}
        device = context.get("device") if isinstance(context, dict) else {}
        edge_node = context.get("edge_node") if isinstance(context, dict) else {}
        recent_events = context.get("recent_events") if isinstance(context, dict) else []

        parts = ["当前处于模拟回复模式（OpenAI 配额不足，已切换为后端本地降级回复）。"]

        if isinstance(device, dict) and device:
            device_name = str(device.get("name") or device.get("device_id") or "未知设备")
            device_status = str(device.get("status") or "unknown")
            parts.append(f"设备：{device_name}，状态：{device_status}。")

        if isinstance(edge_node, dict) and edge_node:
            node_name = str(edge_node.get("name") or edge_node.get("node_id") or "未知边缘节点")
            node_status = str(edge_node.get("status") or "unknown")
            parts.append(f"边缘节点：{node_name}，状态：{node_status}。")

        if isinstance(summary, dict) and summary:
            total = summary.get("total_events")
            unresolved = summary.get("unresolved_events")
            critical = summary.get("critical_events")
            parts.append(
                f"事件概览：总数 {total}，未处理 {unresolved}，高等级 {critical}。"
            )

        if isinstance(recent_events, list) and recent_events:
            latest = recent_events[0]
            if isinstance(latest, dict):
                parts.append(
                    "最近事件："
                    f"{latest.get('event_type') or 'unknown'} / "
                    f"设备 {latest.get('device_name') or latest.get('device_id') or 'unknown'} / "
                    f"等级 {latest.get('level')}。"
                )

        if action_result is not None:
            parts.append("已附带动作执行结果，可继续根据当前上下文发出查询或控制请求。")

        reply = "".join(parts)

    return reply, {
        "provider": "mock",
        "model": "quota-fallback",
        "usage": {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        },
        "fallback_reason": reason,
    }


def proxy_chat_completion(
    *,
    message: str,
    context: dict,
    action_result: dict | None = None,
) -> tuple[str, dict]:
    api_key, base_url, model, timeout_seconds = _openai_settings()
    if not api_key:
        raise RuntimeError("missing_openai_api_key")

    payload = {
        "model": model,
        "messages": _build_chat_messages(message, context, action_result=action_result),
        "temperature": 0.2,
        "max_tokens": _clamp_int(
            getattr(settings, "AI_PROXY_OPENAI_MAX_TOKENS", 256),
            256,
            32,
            2048,
        ),
    }
    body = json.dumps(payload).encode("utf-8")
    request = Request(
        url=f"{base_url}/chat/completions",
        data=body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urlopen(request, timeout=timeout_seconds) as response:
        raw = response.read().decode("utf-8")
    parsed = json.loads(raw)
    reply = _extract_chat_text(parsed)
    if not reply:
        raise RuntimeError("empty_openai_reply")
    usage = parsed.get("usage") if isinstance(parsed.get("usage"), dict) else {}
    return reply, {
        "provider": "openai",
        "model": parsed.get("model") or model,
        "usage": {
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "total_tokens": usage.get("total_tokens"),
        },
    }


__all__ = [
    "HTTPError",
    "URLError",
    "build_context_snapshot",
    "build_mock_reply",
    "is_quota_error_detail",
    "proxy_chat_completion",
    "run_action",
]
