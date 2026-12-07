"""
Video capture server - serve /capture frames from a video file or URL.

Usage:
  python tools/video_capture_server.py

Env:
  TEST_VIDEO_URL: http/https video url (optional)
  TEST_VIDEO_FILE: local video path (optional, preferred if set)
  TEST_VIDEO_URLS: semicolon-separated URLs (optional)
  TEST_VIDEO_FILES: semicolon-separated local paths (optional)
  TEST_VIDEO_STREAM: 1 to stream URL directly (useful for .m3u8)
  TEST_VIDEO_FPS: override output fps (default: from video or 10)
  TEST_VIDEO_LOOP: 1 to loop (default 1)
  TEST_VIDEO_HOST: default 127.0.0.1
  TEST_VIDEO_PORT: default 9100
"""
from __future__ import annotations

import hashlib
import os
import shutil
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Optional

try:
    import env_loader

    env_loader.load_env()
except Exception:
    pass

try:
    import cv2
except Exception as exc:  # pragma: no cover
    print("Missing OpenCV. Install: pip install opencv-python")
    raise

_LATEST_JPG: Optional[bytes] = None
_LOCK = threading.Lock()


def _log(msg: str) -> None:
    print(time.strftime("[%H:%M:%S] "), msg)


def _download(url: str) -> str:
    target_dir = Path("media") / "test_videos"
    target_dir.mkdir(parents=True, exist_ok=True)
    clean_url = url.split("?", 1)[0]
    ext = os.path.splitext(clean_url)[1].lower()
    if ext not in {".mp4", ".webm", ".ogv", ".mov", ".m4v", ".avi"}:
        ext = ".mp4"
    name = hashlib.md5(url.encode("utf-8")).hexdigest() + ext
    target = target_dir / name
    if target.exists() and target.stat().st_size > 0:
        return str(target)
    _log(f"Downloading test video: {url}")
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/121.0.0.0 Safari/537.36"
                )
            },
        )
        with urllib.request.urlopen(req) as response, open(target, "wb") as f:
            shutil.copyfileobj(response, f)
    except Exception as exc:
        if target.exists():
            try:
                target.unlink()
            except Exception:
                pass
        raise RuntimeError(
            "Failed to download test video. "
            "Use TEST_VIDEO_FILES to point to local videos instead."
        ) from exc
    return str(target)


def _should_stream_url(url: str) -> bool:
    if os.getenv("TEST_VIDEO_STREAM", "0") == "1":
        return True
    lowered = url.lower().split("?", 1)[0]
    return lowered.endswith(".m3u8")


def _split_list(value: str) -> list[str]:
    return [v.strip() for v in value.split(";") if v.strip()]


def _get_sources() -> list[str]:
    files = _split_list(os.getenv("TEST_VIDEO_FILES", ""))
    if files:
        sources = [f for f in files if os.path.exists(f)]
        if sources:
            return sources

    urls = _split_list(os.getenv("TEST_VIDEO_URLS", ""))
    if urls:
        sources: list[str] = []
        for url in urls:
            if _should_stream_url(url):
                sources.append(url)
            else:
                sources.append(_download(url))
        return sources

    src = os.getenv("TEST_VIDEO_FILE") or ""
    if src and os.path.exists(src):
        return [src]

    url = os.getenv("TEST_VIDEO_URL") or ""
    if not url:
        raise RuntimeError("TEST_VIDEO_URL/FILE or TEST_VIDEO_URLS/FILES is required.")
    if _should_stream_url(url):
        return [url]
    return [_download(url)]


def _frame_loop(source_paths: list[str], fps_override: Optional[float], loop: bool) -> None:
    global _LATEST_JPG
    index = 0
    while True:
        if index >= len(source_paths):
            if loop:
                index = 0
            else:
                time.sleep(0.5)
                continue

        source_path = source_paths[index]
        cap = cv2.VideoCapture(source_path)
        if not cap.isOpened():
            _log(f"Failed to open video: {source_path}")
            index += 1
            continue

        fps = cap.get(cv2.CAP_PROP_FPS) or 0
        if fps_override:
            fps = fps_override
        if fps <= 0:
            fps = 10.0
        interval = 1.0 / fps

        _log(f"Video source: {source_path}")
        _log(f"Output FPS: {fps:.2f}")

        while True:
            ret, frame = cap.read()
            if not ret:
                break
            ok, jpg = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
            if ok:
                with _LOCK:
                    _LATEST_JPG = jpg.tobytes()
            time.sleep(interval)

        cap.release()
        index += 1


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path.startswith("/capture"):
            with _LOCK:
                jpg = _LATEST_JPG
            if not jpg:
                self.send_response(503)
                self.end_headers()
                self.wfile.write(b"no frame yet")
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(jpg)))
            self.end_headers()
            self.wfile.write(jpg)
            return

        if self.path.startswith("/health"):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
            return

        self.send_response(404)
        self.end_headers()

    def log_message(self, format, *args):  # noqa: A003
        return


def main() -> None:
    sources = _get_sources()
    host = os.getenv("TEST_VIDEO_HOST", "127.0.0.1")
    port = int(os.getenv("TEST_VIDEO_PORT", "9100"))
    fps_override = os.getenv("TEST_VIDEO_FPS")
    fps = float(fps_override) if fps_override else None
    loop = os.getenv("TEST_VIDEO_LOOP", "1") == "1"

    t = threading.Thread(target=_frame_loop, args=(sources, fps, loop), daemon=True)
    t.start()

    server = HTTPServer((host, port), Handler)
    _log(f"Test capture server: http://{host}:{port}/capture")
    server.serve_forever()


if __name__ == "__main__":
    main()
