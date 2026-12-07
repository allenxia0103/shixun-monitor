import json

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer

from core.models import DroneDevice, DroneTelemetry


DRONE_COMMAND_STATUS_TEXT = {
    "dispatched": "已下发",
    "running": "执行中",
    "success": "已完成",
    "failed": "失败",
}


def _serialize_drone_command_state(extra_value):
    extra = extra_value if isinstance(extra_value, dict) else {}
    raw = extra.get("command_state")
    if not isinstance(raw, dict):
        return None
    status = str(raw.get("status") or "").strip().lower()
    if status not in DRONE_COMMAND_STATUS_TEXT:
        return None
    payload = {
        "command_id": str(raw.get("command_id") or "").strip(),
        "command_type": str(raw.get("command_type") or "").strip() or "unknown",
        "status": status,
        "status_text": DRONE_COMMAND_STATUS_TEXT.get(status, status),
        "message": str(raw.get("message") or "").strip()[:200],
        "issued_at": str(raw.get("issued_at") or "").strip(),
        "updated_at": str(raw.get("updated_at") or "").strip(),
        "updated_by": str(raw.get("updated_by") or "").strip(),
        "reason": str(raw.get("reason") or "").strip()[:120],
    }
    finished_at = str(raw.get("finished_at") or "").strip()
    if finished_at:
        payload["finished_at"] = finished_at
    detail = raw.get("detail")
    if isinstance(detail, dict):
        payload["detail"] = detail
    return payload


def _serialize_drone_command_history(extra_value, limit: int = 20):
    extra = extra_value if isinstance(extra_value, dict) else {}
    rows = extra.get("command_history")
    if not isinstance(rows, list):
        return []
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        status = str(row.get("status") or "").strip().lower()
        if status not in DRONE_COMMAND_STATUS_TEXT:
            continue
        item = {
            "command_id": str(row.get("command_id") or "").strip(),
            "command_type": str(row.get("command_type") or "").strip() or "unknown",
            "status": status,
            "status_text": DRONE_COMMAND_STATUS_TEXT.get(status, status),
            "message": str(row.get("message") or "").strip()[:200],
            "issued_at": str(row.get("issued_at") or "").strip(),
            "updated_at": str(row.get("updated_at") or "").strip(),
            "updated_by": str(row.get("updated_by") or "").strip(),
            "reason": str(row.get("reason") or "").strip()[:120],
        }
        finished_at = str(row.get("finished_at") or "").strip()
        if finished_at:
            item["finished_at"] = finished_at
        detail = row.get("detail")
        if isinstance(detail, dict):
            item["detail"] = detail
        out.append(item)
        if len(out) >= max(1, int(limit)):
            break
    return out


def _serialize_drone_payload(drone: DroneDevice, latest: DroneTelemetry | None):
    latest_lat = float(latest.latitude) if latest and latest.latitude is not None else None
    latest_lng = float(latest.longitude) if latest and latest.longitude is not None else None
    home_lat = float(drone.home_latitude) if drone.home_latitude is not None else None
    home_lng = float(drone.home_longitude) if drone.home_longitude is not None else None
    latest_payload = None
    if latest:
        latest_payload = {
            "id": latest.id,
            "drone_id": drone.drone_id,
            "latitude": latest_lat,
            "longitude": latest_lng,
            "altitude_m": latest.altitude_m,
            "speed_mps": latest.speed_mps,
            "heading_deg": latest.heading_deg,
            "battery_pct": latest.battery_pct,
            "source": latest.source,
            "captured_at": latest.captured_at.isoformat() if latest.captured_at else None,
        }

    return {
        "drone_id": drone.drone_id,
        "drone": {
            "id": drone.id,
            "name": drone.name,
            "drone_id": drone.drone_id,
            "status": drone.status,
            "region_id": drone.region_id,
            "region__name": drone.region.name if drone.region else None,
            "stream_url": drone.stream_url,
            "pilot_name": drone.pilot_name,
            "battery_pct": drone.battery_pct,
            "last_seen": drone.last_seen.isoformat() if drone.last_seen else None,
            "home_latitude": home_lat,
            "home_longitude": home_lng,
            "latitude": latest_lat if latest_lat is not None else home_lat,
            "longitude": latest_lng if latest_lng is not None else home_lng,
            "latest_captured_at": latest.captured_at.isoformat() if latest and latest.captured_at else None,
            "command_state": _serialize_drone_command_state(drone.extra),
            "command_history": _serialize_drone_command_history(drone.extra, limit=20),
        },
        "latest": latest_payload,
    }


class DroneTelemetryConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        user = self.scope.get("user")
        if not user or not user.is_authenticated:
            await self.close(code=4401)
            return

        self.drone_code = (self.scope.get("url_route", {}).get("kwargs", {}).get("drone_id") or "").strip()
        if not self.drone_code:
            await self.close(code=4400)
            return

        drone = await self._get_drone(self.drone_code)
        if not drone:
            await self.close(code=4404)
            return

        self.group_name = f"drone_telemetry_{drone.id}"
        await self.channel_layer.group_add(self.group_name, self.channel_name)
        await self.accept()

        payload = await self._build_payload(self.drone_code)
        await self.send(text_data=json.dumps({"type": "telemetry", "payload": payload}, ensure_ascii=False))

    async def disconnect(self, close_code):
        group_name = getattr(self, "group_name", "")
        if group_name:
            await self.channel_layer.group_discard(group_name, self.channel_name)

    async def receive(self, text_data=None, bytes_data=None):
        # keep websocket alive; no client command needed for now
        return

    async def drone_telemetry(self, event):
        payload = event.get("payload") or {}
        await self.send(text_data=json.dumps({"type": "telemetry", "payload": payload}, ensure_ascii=False))

    @database_sync_to_async
    def _get_drone(self, drone_code: str):
        return DroneDevice.objects.select_related("region").filter(drone_id=drone_code).first()

    @database_sync_to_async
    def _build_payload(self, drone_code: str):
        drone = DroneDevice.objects.select_related("region").filter(drone_id=drone_code).first()
        if not drone:
            return {"drone_id": drone_code, "drone": None, "latest": None}
        latest = (
            DroneTelemetry.objects.filter(drone=drone).order_by("-captured_at", "-id").first()
        )
        return _serialize_drone_payload(drone, latest)
