#!/usr/bin/env python
"""
Seed a full-feature drone test pack:
- one drone device with online video stream URL
- telemetry trail for map playback/live path
- mission/no-fly/control state and command history
- nearby camera devices + events for linked-alert testing

Usage:
  .\.venv-traffic\Scripts\python.exe scripts\setup_drone_full_test_pack.py
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path
from uuid import uuid4

import django


def _bootstrap() -> None:
    project_root = Path(__file__).resolve().parent.parent
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "monitoring.settings")
    django.setup()


def _to_iso(dt):
    return dt.isoformat() if dt else None


def _build_track(base_lat: float, base_lng: float, points: int, step_seconds: float, battery_start: float):
    from django.utils import timezone

    now = timezone.now()
    out = []
    point_count = max(8, int(points))
    step = max(0.5, float(step_seconds))
    for idx in range(point_count):
        t = idx / float(max(1, point_count - 1))
        angle = t * 2.0 * math.pi * 1.35
        lat = base_lat + 0.0032 * math.sin(angle) + 0.00055 * math.sin(angle * 4.1)
        lng = base_lng + 0.0040 * math.cos(angle) + 0.00065 * math.sin(angle * 3.2)
        altitude = 68.0 + 7.0 * math.sin(angle * 1.8)
        speed = 9.5 + 2.6 * math.cos(angle * 1.4)
        heading = (math.degrees(angle) + 95.0) % 360.0
        battery = max(18.0, min(100.0, float(battery_start) - idx * 0.12))
        captured_at = now - timezone.timedelta(seconds=(point_count - idx) * step)
        out.append(
            {
                "latitude": round(lat, 7),
                "longitude": round(lng, 7),
                "altitude_m": round(altitude, 2),
                "speed_mps": round(speed, 2),
                "heading_deg": round(heading, 2),
                "battery_pct": round(battery, 2),
                "captured_at": captured_at,
            }
        )
    return out


def _pick_owner(username: str):
    from django.contrib.auth import get_user_model

    user_model = get_user_model()
    if username:
        owner = user_model.objects.filter(username=username).first()
        if owner:
            return owner
    owner = user_model.objects.filter(is_superuser=True).order_by("id").first()
    if owner:
        return owner
    owner = user_model.objects.filter(is_staff=True).order_by("id").first()
    if owner:
        return owner
    return user_model.objects.order_by("id").first()


def seed_full_pack(args) -> dict:
    from django.utils import timezone

    from core.models import Device, DroneDevice, DroneTelemetry, Event, PoliceType, Region

    owner = _pick_owner(args.owner)
    region, _ = Region.objects.get_or_create(name=args.region_name, defaults={"code": args.region_code})
    if region.code != args.region_code:
        region.code = args.region_code
        region.save(update_fields=["code"])
    police, _ = PoliceType.objects.get_or_create(name=args.police_name, defaults={"code": args.police_code})
    if police.code != args.police_code:
        police.code = args.police_code
        police.save(update_fields=["code"])

    drone_defaults = {
        "name": args.drone_name,
        "status": "online",
        "region": region,
        "stream_url": args.stream_url.strip(),
        "pilot_name": args.pilot_name,
        "home_latitude": args.base_latitude,
        "home_longitude": args.base_longitude,
        "battery_pct": args.battery_start,
        "last_seen": timezone.now(),
        "created_by": owner,
    }
    drone, created = DroneDevice.objects.update_or_create(drone_id=args.drone_id, defaults=drone_defaults)

    if args.replace_telemetry:
        DroneTelemetry.objects.filter(drone=drone).delete()

    track = _build_track(
        base_lat=args.base_latitude,
        base_lng=args.base_longitude,
        points=args.telemetry_points,
        step_seconds=args.telemetry_step_seconds,
        battery_start=args.battery_start,
    )
    telemetry_rows = [
        DroneTelemetry(
            drone=drone,
            latitude=item["latitude"],
            longitude=item["longitude"],
            altitude_m=item["altitude_m"],
            speed_mps=item["speed_mps"],
            heading_deg=item["heading_deg"],
            battery_pct=item["battery_pct"],
            source="manual",
            captured_at=item["captured_at"],
            extra={"seed_pack": "full_drone_test"},
        )
        for item in track
    ]
    DroneTelemetry.objects.bulk_create(telemetry_rows, batch_size=200)

    now = timezone.now()
    cmd_1 = str(uuid4())
    cmd_2 = str(uuid4())
    cmd_3 = str(uuid4())
    t1 = now - timezone.timedelta(minutes=15)
    t2 = now - timezone.timedelta(minutes=8)
    t3 = now - timezone.timedelta(minutes=2)
    mission_waypoints = [
        {
            "latitude": track[5]["latitude"],
            "longitude": track[5]["longitude"],
            "altitude_m": 72.0,
        },
        {
            "latitude": track[len(track) // 2]["latitude"],
            "longitude": track[len(track) // 2]["longitude"],
            "altitude_m": 78.0,
        },
        {
            "latitude": track[-6]["latitude"],
            "longitude": track[-6]["longitude"],
            "altitude_m": 70.0,
        },
    ]
    no_fly_zone = [
        {
            "name": "School_NoFly_Demo",
            "points": [
                {"latitude": round(args.base_latitude + 0.0012, 7), "longitude": round(args.base_longitude + 0.0010, 7)},
                {"latitude": round(args.base_latitude + 0.0018, 7), "longitude": round(args.base_longitude + 0.0011, 7)},
                {"latitude": round(args.base_latitude + 0.0017, 7), "longitude": round(args.base_longitude + 0.0020, 7)},
                {"latitude": round(args.base_latitude + 0.0011, 7), "longitude": round(args.base_longitude + 0.0019, 7)},
            ],
        }
    ]

    extra = dict(drone.extra) if isinstance(drone.extra, dict) else {}
    extra.update(
        {
            "seed_pack": "full_drone_test",
            "mission_waypoints": mission_waypoints,
            "mission_speed_mps": 8.5,
            "no_fly_zones": no_fly_zone,
            "last_rtl_at": _to_iso(t3),
            "last_rtl_by": owner.username if owner else "admin",
            "last_rtl_reason": "demo-auto",
            "control_updated_at": _to_iso(now),
            "command_state": {
                "command_id": cmd_3,
                "command_type": "rtl",
                "status": "running",
                "message": "returning home",
                "issued_at": _to_iso(t3),
                "updated_at": _to_iso(now),
                "updated_by": "seed-script",
                "reason": "demo-auto",
            },
            "command_history": [
                {
                    "command_id": cmd_3,
                    "command_type": "rtl",
                    "status": "running",
                    "message": "returning home",
                    "issued_at": _to_iso(t3),
                    "updated_at": _to_iso(now),
                    "updated_by": "seed-script",
                    "reason": "demo-auto",
                },
                {
                    "command_id": cmd_2,
                    "command_type": "rtl",
                    "status": "success",
                    "message": "landed at home point",
                    "issued_at": _to_iso(t2),
                    "updated_at": _to_iso(t2 + timezone.timedelta(minutes=1)),
                    "finished_at": _to_iso(t2 + timezone.timedelta(minutes=1)),
                    "updated_by": "device-token",
                    "reason": "manual-test",
                },
                {
                    "command_id": cmd_1,
                    "command_type": "rtl",
                    "status": "failed",
                    "message": "wind too strong, retry required",
                    "issued_at": _to_iso(t1),
                    "updated_at": _to_iso(t1 + timezone.timedelta(seconds=40)),
                    "finished_at": _to_iso(t1 + timezone.timedelta(seconds=40)),
                    "updated_by": "device-token",
                    "reason": "safety-abort",
                },
            ],
        }
    )
    drone.extra = extra
    drone.last_seen = now
    drone.battery_pct = track[-1]["battery_pct"]
    drone.status = "online"
    drone.save(update_fields=["extra", "last_seen", "battery_pct", "status", "updated_at"])

    seed_prefix = f"{args.seed_device_prefix}-"
    seed_marker = {"seed_pack": "full_drone_test", "drone_id": args.drone_id}

    old_event_ids = []
    for row in Event.objects.filter(device__device_id__startswith=seed_prefix).select_related("device"):
        if isinstance(row.extra, dict) and row.extra.get("seed_pack") == "full_drone_test":
            old_event_ids.append(row.id)
    if old_event_ids:
        Event.objects.filter(id__in=old_event_ids).delete()

    event_specs = [
        {
            "idx": 1,
            "name": "DroneDemo-Cam-Perimeter",
            "event_type": "intrusion",
            "level": 3,
            "object_label": "perimeter_in",
            "lat": args.base_latitude + 0.0015,
            "lng": args.base_longitude - 0.0012,
            "minutes_ago": 4,
        },
        {
            "idx": 2,
            "name": "DroneDemo-Cam-Fire",
            "event_type": "fire",
            "level": 2,
            "object_label": "smoke_spot",
            "lat": args.base_latitude - 0.0010,
            "lng": args.base_longitude + 0.0016,
            "minutes_ago": 12,
        },
        {
            "idx": 3,
            "name": "DroneDemo-Cam-Traffic",
            "event_type": "plate",
            "level": 1,
            "object_label": "粤S12345",
            "lat": args.base_latitude + 0.0021,
            "lng": args.base_longitude + 0.0005,
            "minutes_ago": 18,
        },
    ]

    created_events = []
    for spec in event_specs:
        dev, _ = Device.objects.update_or_create(
            device_id=f"{seed_prefix}{spec['idx']:02d}",
            defaults={
                "name": spec["name"],
                "region": region,
                "police_type": police,
                "status": "online",
                "ip_address": None,
                "stream_url": "",
                "latitude": spec["lat"],
                "longitude": spec["lng"],
                "created_by": owner,
                "last_seen": now,
            },
        )
        event = Event.objects.create(
            device=dev,
            event_type=spec["event_type"],
            level=spec["level"],
            confidence=0.82,
            object_label=spec["object_label"],
            extra=dict(seed_marker),
        )
        event_time = now - timezone.timedelta(minutes=spec["minutes_ago"])
        Event.objects.filter(id=event.id).update(occurred_at=event_time)
        event.occurred_at = event_time
        created_events.append(event)

    out_dir = Path(args.track_output).parent
    out_dir.mkdir(parents=True, exist_ok=True)
    with Path(args.track_output).open("w", encoding="utf-8") as f:
        json.dump(
            {
                "drone_id": args.drone_id,
                "drone_name": args.drone_name,
                "stream_url": args.stream_url,
                "generated_at": _to_iso(now),
                "base": {"latitude": args.base_latitude, "longitude": args.base_longitude},
                "telemetry": [
                    {
                        "latitude": row["latitude"],
                        "longitude": row["longitude"],
                        "altitude_m": row["altitude_m"],
                        "speed_mps": row["speed_mps"],
                        "heading_deg": row["heading_deg"],
                        "battery_pct": row["battery_pct"],
                        "captured_at": _to_iso(row["captured_at"]),
                    }
                    for row in track
                ],
            },
            f,
            ensure_ascii=False,
            indent=2,
        )

    return {
        "created": created,
        "drone_id": drone.drone_id,
        "drone_name": drone.name,
        "owner": owner.username if owner else None,
        "region": region.name,
        "stream_url": drone.stream_url,
        "telemetry_points": len(track),
        "seed_events": len(created_events),
        "track_output": str(Path(args.track_output).resolve()),
    }


def parse_args():
    parser = argparse.ArgumentParser(description="Seed full-feature drone test pack")
    parser.add_argument("--drone-id", default="DRN-FULLTEST-001")
    parser.add_argument("--drone-name", default="Drone Full Test Pack")
    parser.add_argument(
        "--stream-url",
        default="https://cdn.free-stock.video/352025/ocean-drone-coast-aerial-sand-sea-beach-11849-full.mp4",
        help="Online drone video url for player test",
    )
    parser.add_argument("--owner", default="admin", help="owner username, fallback to first admin")
    parser.add_argument("--pilot-name", default="Demo Pilot")
    parser.add_argument("--region-name", default="Drone Demo Region")
    parser.add_argument("--region-code", default="R-DRONE-DEMO")
    parser.add_argument("--police-name", default="Drone Demo Police")
    parser.add_argument("--police-code", default="P-DRONE-DEMO")
    parser.add_argument("--base-latitude", type=float, default=23.024981)
    parser.add_argument("--base-longitude", type=float, default=113.751503)
    parser.add_argument("--battery-start", type=float, default=92.0)
    parser.add_argument("--telemetry-points", type=int, default=160)
    parser.add_argument("--telemetry-step-seconds", type=float, default=2.0)
    parser.add_argument(
        "--replace-telemetry",
        action="store_true",
        dest="replace_telemetry",
        help="delete old telemetry rows for this drone before seeding (default on)",
    )
    parser.add_argument(
        "--append-telemetry",
        action="store_false",
        dest="replace_telemetry",
        help="append telemetry without deleting existing rows",
    )
    parser.set_defaults(replace_telemetry=True)
    parser.add_argument("--seed-device-prefix", default="DRONE-DEMO-CAM")
    parser.add_argument("--track-output", default="data/drone/full_test_track.json")
    return parser.parse_args()


def main():
    _bootstrap()
    args = parse_args()
    summary = seed_full_pack(args)
    print("[drone-test-pack] done")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print("")
    print("Open: http://127.0.0.1:8000/drone/")
    print(f"Select drone_id: {summary['drone_id']}")
    print("Tip: click '刷新' or '模拟轨迹' to verify timeline/playback/linked alerts.")


if __name__ == "__main__":
    main()
