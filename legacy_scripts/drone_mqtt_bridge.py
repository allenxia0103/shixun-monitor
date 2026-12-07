#!/usr/bin/env python
"""
MQTT -> Django drone telemetry ingest bridge.

Usage example:
  python scripts/drone_mqtt_bridge.py ^
    --broker 127.0.0.1 --port 1883 ^
    --topic drone/+/telemetry ^
    --api-url http://127.0.0.1:8000/api/drone/telemetry/ingest/ ^
    --token your-token
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def _to_float_or_none(value: Any):
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _pick(payload: dict, *names: str):
    for name in names:
        if name in payload and payload.get(name) not in (None, ""):
            return payload.get(name)
    return None


def _http_post_json(url: str, body: dict, token: str = "", timeout: float = 4.0):
    headers = {
        "Content-Type": "application/json",
        "X-Requested-With": "drone-mqtt-bridge",
    }
    if token:
        headers["X-Drone-Token"] = token
    req = Request(url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"), headers=headers, method="POST")
    with urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="ignore")
        return resp.status, raw


def _build_ingest_payload(raw: dict, topic: str, topic_prefix: str, drone_id_field: str):
    drone_id = str(_pick(raw, drone_id_field, "drone_id", "device_id", "uav_id", "sn") or "").strip()
    if not drone_id and topic_prefix and topic.startswith(topic_prefix):
        # Example: topic_prefix="drone/" and topic="drone/DRN-001/telemetry"
        remain = topic[len(topic_prefix) :]
        drone_id = remain.split("/", 1)[0].strip()

    lat = _to_float_or_none(_pick(raw, "latitude", "lat", "gps_lat"))
    lng = _to_float_or_none(_pick(raw, "longitude", "lng", "lon", "gps_lng", "gps_lon"))

    payload = {
        "drone_id": drone_id,
        "latitude": lat,
        "longitude": lng,
        "altitude_m": _to_float_or_none(_pick(raw, "altitude_m", "altitude", "alt")),
        "speed_mps": _to_float_or_none(_pick(raw, "speed_mps", "speed", "velocity")),
        "heading_deg": _to_float_or_none(_pick(raw, "heading_deg", "heading", "yaw")),
        "battery_pct": _to_float_or_none(_pick(raw, "battery_pct", "battery", "battery_level")),
        "captured_at": _pick(raw, "captured_at", "timestamp", "ts"),
        "source": str(_pick(raw, "source") or "sdk").strip().lower() or "sdk",
        "extra": raw,
    }
    return payload


def _parse_args():
    parser = argparse.ArgumentParser(description="Drone MQTT telemetry bridge")
    parser.add_argument("--broker", default=os.getenv("MQTT_BROKER", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("MQTT_PORT", "1883")))
    parser.add_argument("--topic", default=os.getenv("MQTT_TOPIC", "drone/+/telemetry"))
    parser.add_argument("--qos", type=int, default=int(os.getenv("MQTT_QOS", "0")))
    parser.add_argument("--username", default=os.getenv("MQTT_USERNAME", ""))
    parser.add_argument("--password", default=os.getenv("MQTT_PASSWORD", ""))
    parser.add_argument("--client-id", default=os.getenv("MQTT_CLIENT_ID", "camera2-drone-bridge"))
    parser.add_argument("--tls", action="store_true", default=os.getenv("MQTT_TLS", "0") == "1")
    parser.add_argument(
        "--api-url",
        default=os.getenv("DRONE_INGEST_API", "http://127.0.0.1:8000/api/drone/telemetry/ingest/"),
    )
    parser.add_argument("--token", default=os.getenv("DRONE_INGEST_TOKEN", ""))
    parser.add_argument("--topic-prefix", default=os.getenv("DRONE_TOPIC_PREFIX", "drone/"))
    parser.add_argument("--drone-id-field", default=os.getenv("DRONE_ID_FIELD", "drone_id"))
    parser.add_argument("--http-timeout", type=float, default=float(os.getenv("DRONE_HTTP_TIMEOUT", "4")))
    return parser.parse_args()


def main():
    args = _parse_args()
    try:
        import paho.mqtt.client as mqtt
    except Exception:
        print("Missing dependency: paho-mqtt. Install with: pip install paho-mqtt", file=sys.stderr)
        return 2

    print(f"[bridge] mqtt broker={args.broker}:{args.port} topic={args.topic} qos={args.qos}")
    print(f"[bridge] api={args.api_url} token={'set' if args.token else 'not-set'}")

    client = mqtt.Client(client_id=args.client_id, clean_session=True)
    if args.username:
        client.username_pw_set(args.username, args.password or None)
    if args.tls:
        client.tls_set()

    def on_connect(cli, _userdata, _flags, rc):
        if rc == 0:
            print("[bridge] mqtt connected")
            cli.subscribe(args.topic, qos=args.qos)
            return
        print(f"[bridge] mqtt connect failed, rc={rc}", file=sys.stderr)

    def on_message(_cli, _userdata, msg):
        topic = msg.topic or ""
        raw_text = msg.payload.decode("utf-8", errors="ignore").strip()
        if not raw_text:
            return
        try:
            raw = json.loads(raw_text)
        except Exception:
            print(f"[bridge] skip non-json payload topic={topic}: {raw_text[:120]}", file=sys.stderr)
            return

        rows = raw if isinstance(raw, list) else [raw]
        for row in rows:
            if not isinstance(row, dict):
                continue
            payload = _build_ingest_payload(row, topic, args.topic_prefix, args.drone_id_field)
            if not payload.get("drone_id"):
                print(f"[bridge] skip: missing drone_id topic={topic}", file=sys.stderr)
                continue
            if payload.get("latitude") is None or payload.get("longitude") is None:
                print(
                    f"[bridge] skip: missing location drone={payload.get('drone_id')} topic={topic}",
                    file=sys.stderr,
                )
                continue
            try:
                status, body = _http_post_json(
                    args.api_url,
                    payload,
                    token=args.token,
                    timeout=max(1.0, float(args.http_timeout)),
                )
                if 200 <= status < 300:
                    print(
                        f"[bridge] ok drone={payload['drone_id']} lat={payload['latitude']:.6f} "
                        f"lng={payload['longitude']:.6f}"
                    )
                else:
                    print(
                        f"[bridge] http status={status} drone={payload['drone_id']} body={body[:200]}",
                        file=sys.stderr,
                    )
            except HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="ignore")
                print(
                    f"[bridge] http error={exc.code} drone={payload.get('drone_id')} detail={detail[:200]}",
                    file=sys.stderr,
                )
            except URLError as exc:
                print(
                    f"[bridge] network error drone={payload.get('drone_id')} reason={exc.reason}",
                    file=sys.stderr,
                )
            except Exception as exc:
                print(f"[bridge] unexpected error: {exc}", file=sys.stderr)

    client.on_connect = on_connect
    client.on_message = on_message

    while True:
        try:
            client.connect(args.broker, args.port, keepalive=60)
            client.loop_forever(retry_first_connection=True)
        except KeyboardInterrupt:
            print("\n[bridge] stopped by user")
            break
        except Exception as exc:
            print(f"[bridge] reconnect after error: {exc}", file=sys.stderr)
            time.sleep(2.0)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

