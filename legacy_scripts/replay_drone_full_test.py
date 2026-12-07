#!/usr/bin/env python
"""
Replay drone telemetry from a track json file into Django ingest API.

This script is useful for testing real-time updates in /drone page without a real UAV.
"""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


def _post_json(
    url: str,
    payload: dict,
    token: str = "",
    opener: urllib.request.OpenerDirector | None = None,
) -> tuple[int, dict]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "X-Requested-With": "drone-full-test-replay",
    }
    if token:
        headers["X-Drone-Token"] = token
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    opener = opener or urllib.request.build_opener()
    try:
        with opener.open(req, timeout=12) as resp:
            text = resp.read().decode("utf-8", errors="ignore")
            return resp.getcode(), json.loads(text or "{}")
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", errors="ignore")
        try:
            data = json.loads(text or "{}")
        except Exception:
            data = {"raw": text[:500]}
        return exc.code, data


def parse_args():
    parser = argparse.ArgumentParser(description="Replay full drone test telemetry")
    parser.add_argument("--api-base", default=os.getenv("DRONE_API_BASE", "http://127.0.0.1:8000"))
    parser.add_argument("--token", default=os.getenv("DRONE_REPLAY_TOKEN", ""))
    parser.add_argument("--username", default=os.getenv("DRONE_REPLAY_USER", ""))
    parser.add_argument("--password", default=os.getenv("DRONE_REPLAY_PASS", ""))
    parser.add_argument("--login-mode", default="admin", choices=["admin", "user"])
    parser.add_argument("--track-file", default="data/drone/full_test_track.json")
    parser.add_argument("--drone-id", default="")
    parser.add_argument("--interval", type=float, default=1.2, help="seconds between telemetry posts")
    parser.add_argument("--loop", action="store_true", help="loop forever")
    parser.add_argument(
        "--simulate-command-receipt",
        action="store_true",
        help="also send command receipt status running/success",
    )
    return parser.parse_args()


def _load_track(path: str) -> dict:
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"track file not found: {file_path}")
    with file_path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("track file format invalid")
    return data


def _build_session_opener(api_base: str, username: str, password: str, login_mode: str):
    if not username or not password:
        return None, None
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    login_url = f"{api_base.rstrip('/')}/login/"
    try:
        with opener.open(urllib.request.Request(login_url, method="GET"), timeout=12):
            pass
    except Exception as exc:
        return None, f"login page open failed: {exc}"

    csrf = ""
    for c in jar:
        if c.name == "csrftoken":
            csrf = c.value
            break

    form = urllib.parse.urlencode(
        {
            "username": username,
            "password": password,
            "login_mode": login_mode,
            "next": "/drone/",
            "csrfmiddlewaretoken": csrf,
        }
    ).encode("utf-8")
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Referer": login_url,
        "X-Requested-With": "drone-full-test-replay",
    }
    req = urllib.request.Request(login_url, data=form, headers=headers, method="POST")
    try:
        with opener.open(req, timeout=12) as resp:
            final_url = (getattr(resp, "url", "") or "").lower()
            if "/login" in final_url:
                return None, "login failed: still on /login/"
    except urllib.error.HTTPError as exc:
        return None, f"login failed: http {exc.code}"
    except Exception as exc:
        return None, f"login failed: {exc}"
    return opener, None


def main():
    args = parse_args()
    try:
        track = _load_track(args.track_file)
    except Exception as exc:
        print(f"[replay] failed to load track: {exc}", file=sys.stderr)
        return 1

    drone_id = args.drone_id.strip() or str(track.get("drone_id") or "").strip()
    points = track.get("telemetry") if isinstance(track.get("telemetry"), list) else []
    if not drone_id or not points:
        print("[replay] track file missing drone_id or telemetry list", file=sys.stderr)
        return 1

    ingest_url = f"{args.api_base.rstrip('/')}/api/drone/telemetry/ingest/"
    receipt_url = f"{args.api_base.rstrip('/')}/api/drone/command/receipt/"
    opener, login_error = _build_session_opener(
        api_base=args.api_base,
        username=args.username.strip(),
        password=args.password,
        login_mode=args.login_mode,
    )
    print(f"[replay] drone_id={drone_id} points={len(points)} interval={args.interval}s")
    if opener:
        print(f"[replay] using session auth: {args.username}")
    elif login_error:
        print(f"[replay] session auth unavailable: {login_error}")
    if args.token:
        print("[replay] using X-Drone-Token")
    elif not opener:
        print("[replay] token is empty, ingest may return 401 if session auth is required")

    cycle = 0
    while True:
        cycle += 1
        print(f"[replay] cycle={cycle}")
        for idx, item in enumerate(points):
            payload = {
                "drone_id": drone_id,
                "latitude": item.get("latitude"),
                "longitude": item.get("longitude"),
                "altitude_m": item.get("altitude_m"),
                "speed_mps": item.get("speed_mps"),
                "heading_deg": item.get("heading_deg"),
                "battery_pct": item.get("battery_pct"),
                "source": "sdk",
                "captured_at": item.get("captured_at"),
                "extra": {"replay": "full_test_track", "index": idx},
            }
            code, data = _post_json(ingest_url, payload, token=args.token, opener=opener)
            if code != 200:
                print(f"[replay] ingest failed code={code} detail={data}", file=sys.stderr)
                return 2

            if args.simulate_command_receipt and idx == max(2, len(points) // 5):
                code2, data2 = _post_json(
                    receipt_url,
                    {
                        "drone_id": drone_id,
                        "status": "running",
                        "command_type": "rtl",
                        "message": "replay-sim: returning home",
                        "reason": "replay-sim",
                    },
                    token=args.token,
                    opener=opener,
                )
                print(f"[replay] command running => code={code2}")
                if code2 != 200:
                    print(f"[replay] receipt running failed detail={data2}", file=sys.stderr)

            if args.simulate_command_receipt and idx == len(points) - 1:
                code3, data3 = _post_json(
                    receipt_url,
                    {
                        "drone_id": drone_id,
                        "status": "success",
                        "command_type": "rtl",
                        "message": "replay-sim: command completed",
                        "reason": "replay-sim",
                    },
                    token=args.token,
                    opener=opener,
                )
                print(f"[replay] command success => code={code3}")
                if code3 != 200:
                    print(f"[replay] receipt success failed detail={data3}", file=sys.stderr)

            time.sleep(max(0.2, args.interval))

        if not args.loop:
            break

    print("[replay] done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
