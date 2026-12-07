import base64
import csv
import hashlib
import hmac
import io
import json
import os
import shutil
import tempfile
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import HttpResponse
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from core.maintenance import ensure_recording_copies
from core.models import (
    Device,
    DroneDevice,
    DroneTelemetry,
    EdgeNode,
    EdgeNodeAlert,
    EnvConfig,
    Event,
    IngestSecurityCheckLog,
    PersonTrackFeature,
    PoliceType,
    Recording,
    Region,
    TemperatureReading,
    WorkerConfig,
)


class ApiP0Tests(TestCase):
    def setUp(self):
        self.media_root = Path(tempfile.mkdtemp(prefix="camera2_api_test_"))
        self.ingest_token = "api-p0-ingest-token"
        self.settings_override = override_settings(
            MEDIA_ROOT=str(self.media_root),
            MEDIA_URL="/media/",
            RECORDING_COPY_POLICY="urgent_only",
            INGEST_REQUIRE_AUTH=True,
            INGEST_ALLOW_SESSION_AUTH=True,
            INGEST_API_TOKENS=self.ingest_token,
        )
        self.settings_override.enable()

        user_model = get_user_model()
        self.admin = user_model.objects.create_user(
            username="admin_api", password="pass1234", is_staff=True
        )
        self.owner = user_model.objects.create_user(username="owner_api", password="pass1234")
        self.other = user_model.objects.create_user(username="other_api", password="pass1234")

        self.region = Region.objects.create(name="TestRegion", code="R-T")
        self.police = PoliceType.objects.create(name="TestPolice", code="P-T")

        self.owner_device = Device.objects.create(
            name="OwnerCam",
            device_id="CAM-OWNER",
            region=self.region,
            police_type=self.police,
            created_by=self.owner,
            stream_url="http://127.0.0.1/stream",
            latitude=39.90923,
            longitude=116.397428,
        )
        self.other_device = Device.objects.create(
            name="OtherCam",
            device_id="CAM-OTHER",
            region=self.region,
            police_type=self.police,
            created_by=self.other,
            stream_url="http://127.0.0.1/stream2",
            latitude=39.99,
            longitude=116.60,
        )

        self.owner_event = Event.objects.create(
            device=self.owner_device, event_type="plate", level=2, object_label="A12345"
        )
        self.other_event = Event.objects.create(
            device=self.other_device, event_type="fire", level=3, object_label="fire"
        )
        self.drone = DroneDevice.objects.create(
            name="TestDrone",
            drone_id="DRN-001",
            status="offline",
            region=self.region,
            stream_url="http://127.0.0.1:8090/live/drn001.m3u8",
            pilot_name="Pilot-A",
            created_by=self.owner,
        )

    def tearDown(self):
        self.settings_override.disable()
        shutil.rmtree(self.media_root, ignore_errors=True)

    def _build_ingest_signed_request(self, *, path, payload, channel, token, secret, nonce, timestamp):
        body_text = json.dumps(payload)
        body_hash = hashlib.sha256(body_text.encode("utf-8")).hexdigest()
        signing_text = "\n".join(
            [
                str(channel).strip().lower(),
                str(token).strip(),
                str(timestamp).strip(),
                str(nonce).strip(),
                "POST",
                str(path).strip(),
                "",
                body_hash,
            ]
        )
        signature = hmac.new(
            str(secret).encode("utf-8"),
            signing_text.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        headers = {
            "HTTP_X_API_TOKEN": token,
            "HTTP_X_API_TIMESTAMP": str(timestamp),
            "HTTP_X_API_NONCE": str(nonce),
            "HTTP_X_API_SIGNATURE": signature,
        }
        if channel == "drone":
            headers["HTTP_X_DRONE_TOKEN"] = token
        return body_text, headers

    def _ingest_headers(self, token: str | None = None):
        return {"HTTP_X_API_TOKEN": str(token or self.ingest_token)}

    def _snapshot_base64(self, color=(0, 0, 0), size=(96, 72)) -> str:
        from PIL import Image

        image = Image.new("RGB", size, color)
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG")
        return base64.b64encode(buffer.getvalue()).decode("utf-8")

    def test_regions_post_requires_admin(self):
        response = self.client.post("/api/regions/", {"name": "R1"})
        self.assertEqual(response.status_code, 401)

        self.client.force_login(self.owner)
        response = self.client.post("/api/regions/", {"name": "R2"})
        self.assertEqual(response.status_code, 403)

        self.client.force_login(self.admin)
        response = self.client.post("/api/regions/", {"name": "R3"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json().get("ok"))

    def test_regions_post_requires_csrf_after_hardening(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.admin)
        payload = {"name": "R-CSRF-001", "code": "RCSRF1"}
        denied = csrf_client.post(
            "/api/regions/",
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(denied.status_code, 403)

        csrf_token = "r1e2g3i4o5n6c7s8r9f0q1w2e3r4t5y6"
        csrf_client.cookies["csrftoken"] = csrf_token
        allowed = csrf_client.post(
            "/api/regions/",
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(allowed.status_code, 200)
        self.assertTrue(bool(allowed.json().get("ok")))

    def test_police_types_post_requires_csrf_after_hardening(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.admin)
        payload = {"name": "P-CSRF-001", "code": "PCSRF1"}
        denied = csrf_client.post(
            "/api/police-types/",
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(denied.status_code, 403)

        csrf_token = "p1o2l3i4c5e6c7s8r9f0q1w2e3r4t5y6"
        csrf_client.cookies["csrftoken"] = csrf_token
        allowed = csrf_client.post(
            "/api/police-types/",
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(allowed.status_code, 200)
        self.assertTrue(bool(allowed.json().get("ok")))

    def test_events_list_requires_login(self):
        response = self.client.get("/api/events/")
        self.assertEqual(response.status_code, 401)

        self.client.force_login(self.owner)
        response = self.client.get("/api/events/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("items", response.json())

    def test_events_list_auto_removes_alerts_when_snapshot_or_recording_file_missing(self):
        cache.clear()

        missing_snapshot = Event.objects.create(
            device=self.owner_device,
            event_type="fire",
            level=3,
            snapshot_url="/media/snapshots/deleted_snapshot_unit.jpg",
        )
        missing_video = Event.objects.create(
            device=self.owner_device,
            event_type="smoke",
            level=2,
            snapshot_url="/media/recordings/urgent/CAM-OWNER/deleted_clip_unit.mp4",
        )

        existing_rel = "snapshots/existing_snapshot_unit.jpg"
        existing_abs = self.media_root / existing_rel
        existing_abs.parent.mkdir(parents=True, exist_ok=True)
        existing_abs.write_bytes(b"unit")
        existing_event = Event.objects.create(
            device=self.owner_device,
            event_type="plate",
            level=1,
            snapshot_url=f"/media/{existing_rel}",
        )

        self.client.force_login(self.owner)
        response = self.client.get("/api/events/?page=1&page_size=200")
        self.assertEqual(response.status_code, 200)
        ids = {int(item.get("id")) for item in response.json().get("items", [])}

        self.assertNotIn(missing_snapshot.id, ids)
        self.assertNotIn(missing_video.id, ids)
        self.assertIn(existing_event.id, ids)
        self.assertFalse(Event.objects.filter(id=missing_snapshot.id).exists())
        self.assertFalse(Event.objects.filter(id=missing_video.id).exists())
        self.assertTrue(Event.objects.filter(id=existing_event.id).exists())

    def test_personnel_live_requires_login(self):
        response = self.client.get("/api/personnel/live/")
        self.assertEqual(response.status_code, 401)

    def test_traffic_live_requires_login(self):
        response = self.client.get("/api/traffic/live/")
        self.assertEqual(response.status_code, 401)

    def test_environment_live_requires_login(self):
        response = self.client.get("/api/environment/live/")
        self.assertEqual(response.status_code, 401)

    def test_alerts_realtime_live_requires_login(self):
        response = self.client.get("/api/alerts/realtime/live/")
        self.assertEqual(response.status_code, 401)

    def test_alerts_realtime_overlay_stream_requires_login(self):
        response = self.client.get("/api/alerts/realtime/overlay/stream/")
        self.assertEqual(response.status_code, 401)

    def test_alerts_realtime_source_stream_requires_login(self):
        response = self.client.get("/api/alerts/realtime/source/stream/")
        self.assertEqual(response.status_code, 401)

    def test_alerts_realtime_recordings_requires_login(self):
        response = self.client.get("/api/alerts/realtime/recordings/")
        self.assertEqual(response.status_code, 401)

    @patch("api.views._http_fetch_bytes")
    def test_traffic_live_reads_overlay_state(self, mocked_fetch):
        mocked_fetch.return_value = (
            b'{"updated_at":"2026-03-20T10:00:00","vehicle_count":4}',
            "application/json",
        )
        self.client.force_login(self.owner)
        response = self.client.get("/api/traffic/live/")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(bool(payload.get("ok")))
        self.assertEqual(payload.get("source"), "overlay")
        self.assertEqual(int(payload.get("current_count")), 4)

    @patch("api.views._http_fetch_bytes")
    def test_environment_live_reads_overlay_state(self, mocked_fetch):
        mocked_fetch.return_value = (
            b'{"updated_at":"2026-03-20T10:00:00","total_count":2,"fire_count":1,"smoke_count":1}',
            "application/json",
        )
        self.client.force_login(self.owner)
        response = self.client.get("/api/environment/live/")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(bool(payload.get("ok")))
        self.assertEqual(payload.get("source"), "overlay")
        self.assertEqual(int(payload.get("current_count")), 2)
        self.assertEqual(int(payload.get("fire_count")), 1)
        self.assertEqual(int(payload.get("smoke_count")), 1)

    @patch("api.views._http_fetch_bytes")
    def test_personnel_live_reads_overlay_state(self, mocked_fetch):
        mocked_fetch.return_value = (
            b'{"updated_at":"2026-03-20T10:00:00","current_count":3}',
            "application/json",
        )
        self.client.force_login(self.owner)
        response = self.client.get("/api/personnel/live/")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(bool(payload.get("ok")))
        self.assertEqual(payload.get("source"), "overlay")
        self.assertEqual(int(payload.get("current_count")), 3)

    @patch("api.views._http_fetch_bytes")
    def test_personnel_live_reads_device_scoped_count_from_devices_payload(self, mocked_fetch):
        mocked_fetch.return_value = (
            b'{"updated_at":"2026-03-20T10:00:00","current_count":9,"devices":{"CAM-OWNER":{"person_count":4},"CAM-OTHER":{"current_count":2}}}',
            "application/json",
        )
        self.client.force_login(self.owner)
        response = self.client.get("/api/personnel/live/", {"device_id": "CAM-OWNER"})
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(bool(payload.get("ok")))
        self.assertEqual(payload.get("source"), "overlay")
        self.assertEqual(int(payload.get("current_count")), 4)

    @patch("api.views._alerts_realtime_refresh_once")
    def test_alerts_realtime_live_reads_refresh_payload(self, mocked_refresh):
        mocked_refresh.return_value = (
            {
                "updated_at": "2026-03-20T10:00:00+08:00",
                "device_id": "CAM-OWNER",
                "vehicle_count": 2,
                "person_count": 1,
                "fire_count": 1,
                "smoke_count": 0,
                "fire_smoke_count": 1,
                "total_count": 4,
                "detections": [
                    {"kind": "vehicle", "label": "vehicle", "confidence": 0.88, "bbox": [1, 2, 3, 4]}
                ],
            },
            "",
        )
        self.client.force_login(self.owner)
        response = self.client.get("/api/alerts/realtime/live/", {"device_id": "CAM-OWNER"})
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(bool(payload.get("ok")))
        self.assertEqual(payload.get("source"), "realtime_refresh")
        self.assertEqual(int(payload.get("vehicle_count")), 2)
        self.assertEqual(int(payload.get("person_count")), 1)
        self.assertEqual(int(payload.get("fire_smoke_count")), 1)
        self.assertEqual(len(payload.get("detections") or []), 1)

    @patch("api.views._alerts_realtime_stream_response")
    def test_alerts_realtime_overlay_stream_uses_realtime_response(self, mocked_stream):
        mocked_stream.return_value = HttpResponse(
            b"stream-ok",
            content_type="text/plain; charset=utf-8",
        )
        self.client.force_login(self.owner)
        response = self.client.get(
            "/api/alerts/realtime/overlay/stream/",
            {"device_id": self.owner_device.device_id},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"stream-ok")
        mocked_stream.assert_called_once_with(self.owner_device.device_id)

    @patch("api.views._alerts_realtime_source_stream_response")
    def test_alerts_realtime_source_stream_uses_source_response(self, mocked_stream):
        mocked_stream.return_value = HttpResponse(
            b"source-ok",
            content_type="text/plain; charset=utf-8",
        )
        self.client.force_login(self.owner)
        response = self.client.get(
            "/api/alerts/realtime/source/stream/",
            {"device_id": self.owner_device.device_id},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"source-ok")
        mocked_stream.assert_called_once_with(self.owner_device.device_id)

    def test_alerts_realtime_recordings_upload_and_paginate(self):
        self.client.force_login(self.owner)

        for idx in range(6):
            content = b"\x1a\x45\xdf\xa3unit-test-recording" + bytes([idx])
            upload = SimpleUploadedFile(
                f"realtime_{idx}.webm",
                content,
                content_type="video/webm",
            )
            response = self.client.post(
                "/api/alerts/realtime/recordings/",
                data={
                    "device_id": self.owner_device.device_id,
                    "duration_seconds": "12",
                    "video": upload,
                },
            )
            self.assertEqual(response.status_code, 201)
            payload = response.json()
            self.assertTrue(bool(payload.get("ok")))
            self.assertIn("/media/realtime_recordings/", str(payload.get("item", {}).get("video_url", "")))

        page1 = self.client.get(
            "/api/alerts/realtime/recordings/",
            {"device_id": self.owner_device.device_id, "page": 1},
        )
        self.assertEqual(page1.status_code, 200)
        data1 = page1.json()
        self.assertEqual(int(data1.get("page_size")), 5)
        self.assertEqual(int(data1.get("total")), 6)
        self.assertEqual(len(data1.get("items") or []), 5)
        self.assertTrue(bool(data1.get("has_next")))

        page2 = self.client.get(
            "/api/alerts/realtime/recordings/",
            {"device_id": self.owner_device.device_id, "page": 2},
        )
        self.assertEqual(page2.status_code, 200)
        data2 = page2.json()
        self.assertEqual(int(data2.get("page")), 2)
        self.assertEqual(len(data2.get("items") or []), 1)
        self.assertFalse(bool(data2.get("has_next")))

    def test_alerts_realtime_capture_source_prefers_selected_device_in_test_mode(self):
        from api import views as api_views

        with patch("api.views._use_test_video_mode", return_value=True):
            capture_url = api_views._alerts_realtime_capture_source_url(self.owner_device.device_id)

        self.assertIn("/stream", capture_url)
        self.assertNotIn("/capture", capture_url)
        self.assertIn("127.0.0.1", capture_url)

    def test_alerts_realtime_capture_source_uses_selected_local_video_path(self):
        from api import views as api_views

        self.owner_device.stream_url = "/media/test_videos/personnel_target.mp4"
        self.owner_device.save(update_fields=["stream_url"])

        capture_url = api_views._alerts_realtime_capture_source_url(self.owner_device.device_id)
        self.assertIn("/media/test_videos/personnel_target.mp4", capture_url)

    @patch("api.views._http_fetch_bytes")
    def test_traffic_overlay_capture_fallbacks_to_device_capture_url(self, mocked_fetch):
        mocked_fetch.side_effect = [
            URLError("overlay down"),
            (b"\xff\xd8\xff\xd9", "image/jpeg"),
        ]
        self.client.force_login(self.owner)
        response = self.client.get(
            "/api/traffic/overlay/capture/",
            {"device_id": self.owner_device.device_id},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/jpeg")
        self.assertTrue(response.content.startswith(b"\xff\xd8"))
        self.assertEqual(mocked_fetch.call_count, 2)
        fallback_url = mocked_fetch.call_args_list[1].args[0]
        self.assertIn("/capture", fallback_url)

    @patch("api.views._http_fetch_bytes")
    def test_environment_overlay_capture_fallbacks_to_device_capture_url(self, mocked_fetch):
        mocked_fetch.side_effect = [
            URLError("overlay down"),
            (b"\xff\xd8\xff\xd9", "image/jpeg"),
        ]
        self.client.force_login(self.owner)
        response = self.client.get(
            "/api/environment/overlay/capture/",
            {"device_id": self.owner_device.device_id},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/jpeg")
        self.assertTrue(response.content.startswith(b"\xff\xd8"))
        self.assertEqual(mocked_fetch.call_count, 2)
        fallback_url = mocked_fetch.call_args_list[1].args[0]
        self.assertIn("/capture", fallback_url)

    @patch("api.views._http_fetch_bytes")
    def test_personnel_overlay_capture_fallbacks_to_device_capture_url(self, mocked_fetch):
        mocked_fetch.side_effect = [
            URLError("overlay down"),
            (b"\xff\xd8\xff\xd9", "image/jpeg"),
        ]
        self.client.force_login(self.owner)
        response = self.client.get(
            "/api/personnel/overlay/capture/",
            {"device_id": self.owner_device.device_id},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/jpeg")
        self.assertTrue(response.content.startswith(b"\xff\xd8"))
        self.assertEqual(mocked_fetch.call_count, 2)
        fallback_url = mocked_fetch.call_args_list[1].args[0]
        self.assertIn("/capture", fallback_url)

    def test_drone_devices_create_and_list(self):
        self.client.force_login(self.owner)
        create_resp = self.client.post(
            "/api/drone/devices/",
            data=json.dumps(
                {
                    "name": "TestDrone-2",
                    "drone_id": "DRN-002",
                    "region_id": self.region.id,
                    "stream_url": "http://127.0.0.1/live/drn002.m3u8",
                    "pilot_name": "Pilot-B",
                    "home_latitude": 39.9123,
                    "home_longitude": 116.4012,
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(create_resp.status_code, 200)
        self.assertTrue(create_resp.json().get("ok"))

        list_resp = self.client.get("/api/drone/devices/")
        self.assertEqual(list_resp.status_code, 200)
        payload = list_resp.json()
        items = payload.get("items", [])
        self.assertTrue(any(item.get("drone_id") == "DRN-001" for item in items))
        self.assertTrue(any(item.get("drone_id") == "DRN-002" for item in items))

    def test_devices_post_requires_csrf_after_hardening(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.owner)
        payload = {
            "name": "Device-CSRF",
            "device_id": "CAM-CSRF-001",
            "region_id": self.region.id,
            "police_type_id": self.police.id,
            "stream_url": "http://127.0.0.1/cam-csrf",
        }
        denied = csrf_client.post(
            "/api/devices/",
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(denied.status_code, 403)

        csrf_token = "d1e2v3i4c5e6c7s8r9f0q1w2e3r4t5y6"
        csrf_client.cookies["csrftoken"] = csrf_token
        allowed = csrf_client.post(
            "/api/devices/",
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(allowed.status_code, 200)
        self.assertTrue(Device.objects.filter(device_id="CAM-CSRF-001").exists())

    def test_device_detail_delete_requires_csrf_after_hardening(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.owner)
        denied = csrf_client.delete(f"/api/devices/{self.owner_device.id}/")
        self.assertEqual(denied.status_code, 403)

        csrf_token = "u1p2d3a4t5e6c7s8r9f0q1w2e3r4t5y6"
        csrf_client.cookies["csrftoken"] = csrf_token
        allowed = csrf_client.delete(
            f"/api/devices/{self.owner_device.id}/",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(allowed.status_code, 200)
        self.assertFalse(Device.objects.filter(id=self.owner_device.id).exists())

    def test_devices_get_can_expose_fixed_four_device_preset(self):
        self.client.force_login(self.admin)
        with patch.dict(
            os.environ,
            {
                "FIXED_DEVICE_PRESET_ENABLED_FOR_TESTS": "1",
                "FIXED_DEVICE_CAM001_STREAM_URL": "http://192.168.8.237:81/stream",
            },
            clear=False,
        ), patch("api.views._fixed_device_preset_probe_stream", return_value=True):
            response = self.client.get("/api/devices/")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload.get("fixed_preset_enabled"))
        items = payload.get("items", [])
        self.assertEqual([item.get("device_id") for item in items], ["CAM-001", "CAM-002", "CAM-003", "CAM-004"])
        self.assertEqual([item.get("name") for item in items], ["閻庡湱鍋炲鍌炴偨婵犳碍妗?, "閺夌儑绠掔欢鐘裁圭€ｎ厾妲?, "闁绘粠鍨伴。銊ッ圭€ｎ厾妲?, "濞存粌鎼幉鍐裁圭€ｎ厾妲?])
        self.assertEqual([item.get("status") for item in items], ["online", "online", "online", "online"])
        self.assertEqual(items[0].get("stream_url"), "http://192.168.8.237:81/stream")
        self.assertEqual(items[0].get("preview_url"), "http://192.168.8.237:81/stream")
        self.assertTrue(str(items[1].get("stream_url") or "").endswith("media\\test_videos\\閺夌儑绠掔欢鐘诲礆閸℃鈧?mp4"))
        self.assertTrue(str(items[2].get("stream_url") or "").endswith("media\\test_videos\\闁绘粠鍨伴。銊╁礆閸℃鈧?mp4"))
        self.assertTrue(str(items[3].get("stream_url") or "").endswith("media\\test_videos\\濞存粌鎼幉鎶藉礆閸℃鈧?mp4"))
        self.assertIn("/media/test_videos/", str(items[1].get("preview_url") or ""))
        self.assertIn("/media/test_videos/", str(items[2].get("preview_url") or ""))
        self.assertIn("/media/test_videos/", str(items[3].get("preview_url") or ""))
        self.assertFalse(any(item.get("device_id") == "CAM-OWNER" for item in items))

    def test_drone_devices_post_requires_csrf_after_hardening(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.owner)
        payload = {
            "name": "Drone-CSRF",
            "drone_id": "DRN-CSRF-001",
            "region_id": self.region.id,
        }
        denied = csrf_client.post(
            "/api/drone/devices/",
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(denied.status_code, 403)

        csrf_token = "a1b2c3d4e5f6g7h8i9j0k1l2m3n4o5p6"
        csrf_client.cookies["csrftoken"] = csrf_token
        allowed = csrf_client.post(
            "/api/drone/devices/",
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(allowed.status_code, 200)
        self.assertTrue(DroneDevice.objects.filter(drone_id="DRN-CSRF-001").exists())

    def test_drone_telemetry_ingest_and_latest(self):
        self.client.force_login(self.owner)
        ingest_resp = self.client.post(
            "/api/drone/telemetry/ingest/",
            data=json.dumps(
                {
                    "drone_id": self.drone.drone_id,
                    "latitude": 39.9099,
                    "longitude": 116.3975,
                    "altitude_m": 65.4,
                    "speed_mps": 12.8,
                    "heading_deg": 180.0,
                    "battery_pct": 78.5,
                    "source": "manual",
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(ingest_resp.status_code, 200)
        self.assertTrue(ingest_resp.json().get("ok"))

        self.drone.refresh_from_db()
        self.assertEqual(self.drone.status, "online")
        self.assertIsNotNone(self.drone.last_seen)
        self.assertAlmostEqual(float(self.drone.battery_pct), 78.5, places=1)

        latest_resp = self.client.get(f"/api/drone/telemetry/latest/?drone_id={self.drone.drone_id}&limit=20")
        self.assertEqual(latest_resp.status_code, 200)
        latest_payload = latest_resp.json()
        self.assertEqual(latest_payload.get("drone_id"), self.drone.drone_id)
        rows = latest_payload.get("items", [])
        self.assertGreaterEqual(len(rows), 1)
        self.assertAlmostEqual(float(rows[-1]["latitude"]), 39.9099, places=4)
        self.assertAlmostEqual(float(rows[-1]["longitude"]), 116.3975, places=4)

    @override_settings(DRONE_INGEST_TOKENS="token-alpha")
    def test_drone_telemetry_ingest_token_mode_still_works_without_csrf(self):
        csrf_client = Client(enforce_csrf_checks=True)
        response = csrf_client.post(
            "/api/drone/telemetry/ingest/",
            data=json.dumps(
                {
                    "drone_id": self.drone.drone_id,
                    "latitude": 39.9101,
                    "longitude": 116.3999,
                    "battery_pct": 77.0,
                }
            ),
            content_type="application/json",
            HTTP_X_DRONE_TOKEN="token-alpha",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json().get("auth_mode"), "token")

    def test_drone_telemetry_ingest_auto_alert_uses_stability_and_cooldown(self):
        self.client.force_login(self.owner)
        env_patch = {
            "DRONE_ALERT_MIN_CONF": "0.5",
            "DRONE_ALERT_MIN_HITS": "2",
            "DRONE_ALERT_HIT_WINDOW_SECONDS": "20",
            "DRONE_ALERT_COOLDOWN_SECONDS": "120",
            "DRONE_ALERT_MAX_EMIT_PER_INGEST": "2",
        }
        payload = {
            "drone_id": self.drone.drone_id,
            "latitude": 39.9103,
            "longitude": 116.3979,
            "source": "sdk",
            "detections": [
                {
                    "label": "fire",
                    "object_label": "drone_fire_hotspot",
                    "confidence": 0.92,
                    "track_id": "fire-1",
                }
            ],
        }

        with patch.dict("os.environ", env_patch, clear=False):
            first = self.client.post(
                "/api/drone/telemetry/ingest/",
                data=json.dumps(payload),
                content_type="application/json",
            )
            second = self.client.post(
                "/api/drone/telemetry/ingest/",
                data=json.dumps(payload),
                content_type="application/json",
            )
            third = self.client.post(
                "/api/drone/telemetry/ingest/",
                data=json.dumps(payload),
                content_type="application/json",
            )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(third.status_code, 200)
        self.assertEqual(first.json().get("auto_alerts_created"), 0)
        self.assertEqual(second.json().get("auto_alerts_created"), 1)
        self.assertEqual(third.json().get("auto_alerts_created"), 0)

        auto_events = [
            item
            for item in Event.objects.filter(object_label="drone_fire_hotspot").order_by("id")
            if isinstance(item.extra, dict) and item.extra.get("drone_auto_alert")
        ]
        self.assertEqual(len(auto_events), 1)
        self.assertEqual(auto_events[0].event_type, "fire")
        self.assertEqual(auto_events[0].level, 3)

        auto_device = Device.objects.filter(device_id=f"DRN-AUTO-{self.drone.id:04d}").first()
        self.assertIsNotNone(auto_device)
        self.assertEqual(auto_device.status, "online")
        self.assertIsNotNone(auto_device.latitude)
        self.assertIsNotNone(auto_device.longitude)

    def test_drone_telemetry_ingest_auto_alert_accepts_payload_extra_detections(self):
        self.client.force_login(self.owner)
        env_patch = {
            "DRONE_ALERT_MIN_CONF": "0.4",
            "DRONE_ALERT_MIN_HITS": "1",
            "DRONE_ALERT_COOLDOWN_SECONDS": "1",
        }
        with patch.dict("os.environ", env_patch, clear=False):
            response = self.client.post(
                "/api/drone/telemetry/ingest/",
                data=json.dumps(
                    {
                        "drone_id": self.drone.drone_id,
                        "latitude": 39.9112,
                        "longitude": 116.3981,
                        "source": "sdk",
                        "extra": {
                            "detections": [
                                {
                                    "event_type": "intrusion",
                                    "confidence": 0.86,
                                    "object_label": "drone_intrusion_target",
                                    "track_id": "p-7",
                                }
                            ]
                        },
                    }
                ),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload.get("auto_alerts_created"), 1)
        self.assertGreaterEqual(int(payload.get("auto_alert_detections") or 0), 1)

        event = (
            Event.objects.filter(object_label="drone_intrusion_target")
            .order_by("-id")
            .first()
        )
        self.assertIsNotNone(event)
        self.assertEqual(event.event_type, "intrusion")
        self.assertIsInstance(event.extra, dict)
        self.assertTrue(bool(event.extra.get("drone_auto_alert")))
        self.assertEqual(event.extra.get("drone_id"), self.drone.drone_id)

    def test_drone_alert_config_get_and_admin_update(self):
        response = self.client.get("/api/drone/alert-config/")
        self.assertEqual(response.status_code, 401)

        self.client.force_login(self.owner)
        owner_get = self.client.get("/api/drone/alert-config/")
        self.assertEqual(owner_get.status_code, 200)
        owner_payload = owner_get.json()
        self.assertTrue(owner_payload.get("ok"))
        self.assertIn("config", owner_payload)
        self.assertFalse(bool(owner_payload.get("can_save")))

        owner_set = self.client.post(
            "/api/drone/alert-config/",
            data=json.dumps({"config": {"min_hits": 1}}),
            content_type="application/json",
        )
        self.assertEqual(owner_set.status_code, 403)

        self.client.force_login(self.admin)
        admin_set = self.client.post(
            "/api/drone/alert-config/",
            data=json.dumps(
                {
                    "config": {
                        "min_conf": 0.44,
                        "min_hits": 1,
                        "hit_window_seconds": 9,
                        "cooldown_seconds": 2,
                        "max_emit_per_ingest": 3,
                    }
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(admin_set.status_code, 200)
        cfg = admin_set.json().get("config") or {}
        self.assertAlmostEqual(float(cfg.get("min_conf")), 0.44, places=2)
        self.assertEqual(int(cfg.get("min_hits")), 1)
        self.assertEqual(int(cfg.get("hit_window_seconds")), 9)
        self.assertEqual(int(cfg.get("cooldown_seconds")), 2)
        self.assertEqual(int(cfg.get("max_emit_per_ingest")), 3)
        platform_cfg = WorkerConfig.objects.filter(scope="platform").first()
        self.assertIsNotNone(platform_cfg)
        self.assertIsInstance(platform_cfg.payload, dict)
        self.assertIn("drone_alert_config", platform_cfg.payload)

    def test_drone_alert_config_override_is_used_by_ingest(self):
        WorkerConfig.objects.create(
            scope="platform",
            payload={
                "drone_alert_config": {
                    "min_conf": 0.4,
                    "min_hits": 1,
                    "hit_window_seconds": 12,
                    "cooldown_seconds": 60,
                    "max_emit_per_ingest": 1,
                }
            },
        )
        self.client.force_login(self.owner)
        response = self.client.post(
            "/api/drone/telemetry/ingest/",
            data=json.dumps(
                {
                    "drone_id": self.drone.drone_id,
                    "latitude": 39.90988,
                    "longitude": 116.39761,
                    "detections": [
                        {
                            "event_type": "intrusion",
                            "confidence": 0.87,
                            "object_label": "uav_intrusion_cfg_override",
                            "track_id": "cfg-1",
                        }
                    ],
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json().get("auto_alerts_created"), 1)
        self.assertEqual((response.json().get("auto_alert_summary") or {}).get("reason"), "created")
        event = Event.objects.filter(object_label="uav_intrusion_cfg_override").order_by("-id").first()
        self.assertIsNotNone(event)
        self.assertEqual(event.event_type, "intrusion")

        second = self.client.post(
            "/api/drone/telemetry/ingest/",
            data=json.dumps(
                {
                    "drone_id": self.drone.drone_id,
                    "latitude": 39.90988,
                    "longitude": 116.39761,
                    "detections": [
                        {
                            "event_type": "intrusion",
                            "confidence": 0.87,
                            "object_label": "uav_intrusion_cfg_override",
                            "track_id": "cfg-1",
                        }
                    ],
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json().get("auto_alerts_created"), 0)
        self.assertEqual((second.json().get("auto_alert_summary") or {}).get("reason"), "cooldown")

    @override_settings(DRONE_INGEST_TOKENS="token-a")
    def test_drone_telemetry_ingest_accepts_device_token_without_login(self):
        ingest_resp = self.client.post(
            "/api/drone/telemetry/ingest/",
            data=json.dumps(
                {
                    "drone_id": self.drone.drone_id,
                    "latitude": 39.9102,
                    "longitude": 116.3978,
                    "battery_pct": 77.2,
                    "source": "sdk",
                }
            ),
            content_type="application/json",
            HTTP_X_DRONE_TOKEN="token-a",
        )
        self.assertEqual(ingest_resp.status_code, 200)
        payload = ingest_resp.json()
        self.assertTrue(payload.get("ok"))
        self.assertEqual(payload.get("auth_mode"), "token")

    @override_settings(DRONE_INGEST_TOKENS="token-a")
    def test_drone_telemetry_ingest_rejects_invalid_device_token(self):
        ingest_resp = self.client.post(
            "/api/drone/telemetry/ingest/",
            data=json.dumps(
                {
                    "drone_id": self.drone.drone_id,
                    "latitude": 39.9102,
                    "longitude": 116.3978,
                    "source": "sdk",
                }
            ),
            content_type="application/json",
            HTTP_X_DRONE_TOKEN="bad-token",
        )
        self.assertEqual(ingest_resp.status_code, 401)
        self.assertEqual(ingest_resp.json().get("detail"), "missing_or_invalid_drone_token")

    @override_settings(
        INGEST_REQUIRE_AUTH=True,
        INGEST_ALLOW_SESSION_AUTH=False,
        INGEST_SIGNING_SECRET="sig-secret",
        INGEST_REQUIRE_SIGNATURE=True,
        DRONE_INGEST_TOKENS="drone-sig-token",
        INGEST_RATE_LIMIT_DRONE_SECONDS=0,
    )
    def test_drone_telemetry_ingest_signature_and_nonce_replay(self):
        cache.clear()
        payload = {
            "drone_id": self.drone.drone_id,
            "latitude": 39.9102,
            "longitude": 116.3978,
            "battery_pct": 77.2,
            "source": "sdk",
        }
        timestamp = int(timezone.now().timestamp())
        body, headers = self._build_ingest_signed_request(
            path="/api/drone/telemetry/ingest/",
            payload=payload,
            channel="drone",
            token="drone-sig-token",
            secret="sig-secret",
            nonce="replay-nonce-1",
            timestamp=timestamp,
        )
        first = self.client.post(
            "/api/drone/telemetry/ingest/",
            data=body,
            content_type="application/json",
            **headers,
        )
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json().get("auth_mode"), "token")

        second = self.client.post(
            "/api/drone/telemetry/ingest/",
            data=body,
            content_type="application/json",
            **headers,
        )
        self.assertEqual(second.status_code, 409)
        self.assertEqual(second.json().get("error"), "replay_detected")

    @override_settings(
        INGEST_REQUIRE_AUTH=True,
        INGEST_ALLOW_SESSION_AUTH=False,
        INGEST_REQUIRE_SIGNATURE=False,
        INGEST_SIGNING_SECRET="",
        DRONE_INGEST_TOKENS="drone-rate-token",
        INGEST_RATE_LIMIT_DRONE_SECONDS=60,
    )
    def test_drone_telemetry_ingest_rate_limited_by_token_principal(self):
        cache.clear()
        payload = {
            "drone_id": self.drone.drone_id,
            "latitude": 39.9104,
            "longitude": 116.3979,
            "source": "sdk",
        }
        first = self.client.post(
            "/api/drone/telemetry/ingest/",
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_X_DRONE_TOKEN="drone-rate-token",
        )
        self.assertEqual(first.status_code, 200)

        second = self.client.post(
            "/api/drone/telemetry/ingest/",
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_X_DRONE_TOKEN="drone-rate-token",
        )
        self.assertEqual(second.status_code, 429)
        self.assertEqual(second.json().get("error"), "rate_limited")
        self.assertEqual(second.json().get("detail"), "ingest_rate_limit_exceeded")

    def test_drone_simulate_generates_track(self):
        self.client.force_login(self.owner)
        before = DroneTelemetry.objects.filter(drone=self.drone).count()
        resp = self.client.post(
            "/api/drone/simulate/",
            data=json.dumps(
                {
                    "drone_id": self.drone.drone_id,
                    "steps": 18,
                    "radius_m": 180,
                    "step_seconds": 1,
                    "base_latitude": 39.90923,
                    "base_longitude": 116.397428,
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload.get("ok"))
        self.assertEqual(payload.get("created"), 18)

        after = DroneTelemetry.objects.filter(drone=self.drone).count()
        self.assertEqual(after - before, 18)

    def test_drone_control_get_and_update(self):
        self.client.force_login(self.owner)
        get_resp = self.client.get(f"/api/drone/control/?drone_id={self.drone.drone_id}")
        self.assertEqual(get_resp.status_code, 200)
        self.assertTrue(get_resp.json().get("ok"))

        update_resp = self.client.put(
            "/api/drone/control/",
            data=json.dumps(
                {
                    "drone_id": self.drone.drone_id,
                    "mission": {
                        "speed_mps": 8.5,
                        "waypoints": [
                            {"latitude": 39.90923, "longitude": 116.397428, "altitude_m": 45},
                            {"latitude": 39.91023, "longitude": 116.398428, "altitude_m": 48},
                        ],
                    },
                    "no_fly_zones": [
                        {
                            "name": "School",
                            "points": [
                                {"latitude": 39.9090, "longitude": 116.3970},
                                {"latitude": 39.9095, "longitude": 116.3978},
                                {"latitude": 39.9088, "longitude": 116.3981},
                            ],
                        }
                    ],
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(update_resp.status_code, 200)
        item = update_resp.json().get("item") or {}
        self.assertEqual(len((item.get("mission") or {}).get("waypoints") or []), 2)
        self.assertEqual(len(item.get("no_fly_zones") or []), 1)
        self.assertEqual((item.get("mission") or {}).get("speed_mps"), 8.5)

    def test_drone_control_update_forbidden_for_non_owner(self):
        self.client.force_login(self.other)
        update_resp = self.client.put(
            "/api/drone/control/",
            data=json.dumps(
                {
                    "drone_id": self.drone.drone_id,
                    "mission": {"waypoints": [{"latitude": 39.90923, "longitude": 116.397428}]},
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(update_resp.status_code, 403)

    def test_drone_command_rtl(self):
        self.client.force_login(self.owner)
        resp = self.client.post(
            "/api/drone/command/rtl/",
            data=json.dumps({"drone_id": self.drone.drone_id, "reason": "manual-test"}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload.get("ok"))
        rtl = payload.get("rtl") or {}
        command_state = payload.get("command_state") or {}
        command_history = payload.get("command_history") or []
        self.assertTrue(rtl.get("last_rtl_at"))
        self.assertEqual(rtl.get("last_rtl_by"), self.owner.username)
        self.assertEqual(command_state.get("status"), "dispatched")
        self.assertEqual(command_state.get("command_type"), "rtl")
        self.assertTrue(command_state.get("command_id"))
        self.assertGreaterEqual(len(command_history), 1)
        self.assertEqual(command_history[0].get("command_id"), command_state.get("command_id"))
        self.assertEqual(command_history[0].get("status"), "dispatched")

    @override_settings(DRONE_INGEST_TOKENS="token-a")
    def test_drone_command_receipt_updates_state_by_device_token(self):
        self.client.force_login(self.owner)
        rtl_resp = self.client.post(
            "/api/drone/command/rtl/",
            data=json.dumps({"drone_id": self.drone.drone_id, "reason": "manual-test"}),
            content_type="application/json",
        )
        self.assertEqual(rtl_resp.status_code, 200)
        command_id = (rtl_resp.json().get("command_state") or {}).get("command_id")
        self.assertTrue(command_id)
        self.client.logout()

        receipt_resp = self.client.post(
            "/api/drone/command/receipt/",
            data=json.dumps(
                {
                    "drone_id": self.drone.drone_id,
                    "command_id": command_id,
                    "command_type": "rtl",
                    "status": "running",
                    "message": "returning home",
                }
            ),
            content_type="application/json",
            HTTP_X_DRONE_TOKEN="token-a",
        )
        self.assertEqual(receipt_resp.status_code, 200)
        receipt_payload = receipt_resp.json()
        self.assertEqual(receipt_payload.get("auth_mode"), "token")
        state = receipt_payload.get("command_state") or {}
        history = receipt_payload.get("command_history") or []
        self.assertEqual(state.get("status"), "running")
        self.assertTrue(str(state.get("status_text") or "").strip())
        self.assertEqual(state.get("updated_by"), "device-token")
        self.assertGreaterEqual(len(history), 1)
        self.assertEqual(history[0].get("command_id"), command_id)
        self.assertEqual(history[0].get("status"), "running")
        self.assertEqual(len([row for row in history if row.get("command_id") == command_id]), 1)

    def test_drone_command_receipt_mismatch_rejected(self):
        self.client.force_login(self.owner)
        rtl_resp = self.client.post(
            "/api/drone/command/rtl/",
            data=json.dumps({"drone_id": self.drone.drone_id, "reason": "manual-test"}),
            content_type="application/json",
        )
        self.assertEqual(rtl_resp.status_code, 200)
        mismatch_resp = self.client.post(
            "/api/drone/command/receipt/",
            data=json.dumps(
                {
                    "drone_id": self.drone.drone_id,
                    "command_id": "mismatch-command-id",
                    "status": "running",
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(mismatch_resp.status_code, 409)
        self.assertEqual(mismatch_resp.json().get("error"), "command_id_mismatch")

    @override_settings(
        INGEST_REQUIRE_AUTH=True,
        INGEST_ALLOW_SESSION_AUTH=False,
        INGEST_SIGNING_SECRET="sig-secret",
        INGEST_REQUIRE_SIGNATURE=True,
        DRONE_INGEST_TOKENS="drone-cmd-token",
    )
    def test_drone_command_receipt_requires_signature_in_strict_mode(self):
        response = self.client.post(
            "/api/drone/command/receipt/",
            data=json.dumps({"drone_id": self.drone.drone_id, "status": "running"}),
            content_type="application/json",
            HTTP_X_DRONE_TOKEN="drone-cmd-token",
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json().get("error"), "invalid_signature")

    def test_drone_command_history_capped_to_20(self):
        self.client.force_login(self.owner)
        for _ in range(24):
            rtl_resp = self.client.post(
                "/api/drone/command/rtl/",
                data=json.dumps({"drone_id": self.drone.drone_id, "reason": "history-cap-test"}),
                content_type="application/json",
            )
            self.assertEqual(rtl_resp.status_code, 200)
        control_resp = self.client.get(f"/api/drone/control/?drone_id={self.drone.drone_id}")
        self.assertEqual(control_resp.status_code, 200)
        history = (control_resp.json().get("item") or {}).get("command_history") or []
        self.assertEqual(len(history), 20)

    def test_drone_device_detail_update_and_delete_permissions(self):
        self.client.force_login(self.owner)
        update_resp = self.client.put(
            f"/api/drone/devices/{self.drone.id}/",
            data=json.dumps(
                {
                    "name": "Drone-Updated",
                    "drone_id": "DRN-001",
                    "status": "online",
                    "region_id": self.region.id,
                    "stream_url": "http://127.0.0.1/live/updated.m3u8",
                    "pilot_name": "Pilot-Updated",
                    "home_latitude": 39.91,
                    "home_longitude": 116.40,
                    "battery_pct": 66.6,
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(update_resp.status_code, 200)
        self.drone.refresh_from_db()
        self.assertEqual(self.drone.name, "Drone-Updated")
        self.assertEqual(self.drone.status, "online")

        self.client.force_login(self.other)
        forbidden_update = self.client.put(
            f"/api/drone/devices/{self.drone.id}/",
            data=json.dumps(
                {
                    "name": "Hacked",
                    "drone_id": "DRN-001",
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(forbidden_update.status_code, 403)

        forbidden_delete = self.client.delete(f"/api/drone/devices/{self.drone.id}/")
        self.assertEqual(forbidden_delete.status_code, 403)

        self.client.force_login(self.owner)
        ok_delete = self.client.delete(f"/api/drone/devices/{self.drone.id}/")
        self.assertEqual(ok_delete.status_code, 200)
        self.assertFalse(DroneDevice.objects.filter(id=self.drone.id).exists())

    def test_drone_linked_alerts_filters_by_radius(self):
        self.client.force_login(self.owner)
        self.drone.home_latitude = 39.90923
        self.drone.home_longitude = 116.397428
        self.drone.save(update_fields=["home_latitude", "home_longitude"])

        response = self.client.get(
            f"/api/drone/alerts/linked/?drone_id={self.drone.drone_id}&radius_m=1500&limit=20"
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        items = payload.get("items", [])
        self.assertTrue(any(item.get("event_id") == self.owner_event.id for item in items))
        self.assertFalse(any(item.get("event_id") == self.other_event.id for item in items))
        self.assertTrue(all(float(item.get("distance_m", 0)) <= 1500.0 for item in items))
        if items:
            first = items[0]
            self.assertIn("device_latitude", first)
            self.assertIn("device_longitude", first)

    def test_drone_demo_scenario_switches_stream_and_injects_alerts(self):
        self.client.force_login(self.owner)
        resp = self.client.post(
            "/api/drone/demo-scenario/",
            data=json.dumps({"drone_id": self.drone.drone_id, "scenario": "fire"}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload.get("ok"))
        self.assertEqual(payload.get("scenario"), "fire")
        self.assertGreaterEqual(int(payload.get("created_events") or 0), 1)

        self.drone.refresh_from_db()
        self.assertEqual(self.drone.status, "online")
        self.assertTrue(bool(self.drone.stream_url))
        self.assertIsNotNone(self.drone.home_latitude)
        self.assertIsNotNone(self.drone.home_longitude)

        linked = self.client.get(
            f"/api/drone/alerts/linked/?drone_id={self.drone.drone_id}&radius_m=4000&limit=30"
        )
        self.assertEqual(linked.status_code, 200)
        items = linked.json().get("items", [])
        self.assertTrue(any(str(item.get("event_type")) == "fire" for item in items))
        injected_ids = {int(item) for item in (payload.get("event_ids") or [])}
        seen_ids = {int(item.get("event_id")) for item in items if item.get("event_id")}
        self.assertTrue(bool(injected_ids & seen_ids))

    def test_drone_telemetry_live_once_sse(self):
        self.client.force_login(self.owner)
        DroneTelemetry.objects.create(
            drone=self.drone,
            latitude=39.9099,
            longitude=116.3975,
            altitude_m=66.0,
            speed_mps=10.2,
            heading_deg=120.0,
            battery_pct=75.0,
            source="manual",
        )
        response = self.client.get(
            f"/api/drone/telemetry/live/?drone_id={self.drone.drone_id}&once=1&interval=0.5"
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/event-stream", response.get("Content-Type", ""))
        body = b"".join(response.streaming_content).decode("utf-8")
        self.assertIn("event: telemetry", body)
        self.assertIn(self.drone.drone_id, body)

    def test_drone_telemetry_ingest_broadcasts_websocket_group(self):
        self.client.force_login(self.owner)
        layer = MagicMock()
        payload = {
            "drone_id": self.drone.drone_id,
            "latitude": 39.9101,
            "longitude": 116.3976,
            "altitude_m": 78.2,
            "speed_mps": 11.4,
            "heading_deg": 92.0,
            "battery_pct": 73.0,
            "source": "sdk",
        }
        with patch("api.views.get_channel_layer", return_value=layer), patch(
            "api.views.async_to_sync", side_effect=lambda fn: fn
        ):
            response = self.client.post(
                "/api/drone/telemetry/ingest/",
                data=json.dumps(payload),
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 200)
        layer.group_send.assert_called_once()
        group_name, event = layer.group_send.call_args[0]
        self.assertEqual(group_name, f"drone_telemetry_{self.drone.id}")
        self.assertEqual(event.get("type"), "drone.telemetry")
        self.assertEqual((event.get("payload") or {}).get("drone_id"), self.drone.drone_id)

    def test_drone_simulate_broadcasts_websocket_group(self):
        self.client.force_login(self.owner)
        layer = MagicMock()
        with patch("api.views.get_channel_layer", return_value=layer), patch(
            "api.views.async_to_sync", side_effect=lambda fn: fn
        ):
            response = self.client.post(
                "/api/drone/simulate/",
                data=json.dumps({"drone_id": self.drone.drone_id, "steps": 12, "radius_m": 180}),
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 200)
        layer.group_send.assert_called_once()
        group_name, event = layer.group_send.call_args[0]
        self.assertEqual(group_name, f"drone_telemetry_{self.drone.id}")
        self.assertEqual(event.get("type"), "drone.telemetry")
        payload = event.get("payload") or {}
        self.assertEqual(payload.get("drone_id"), self.drone.drone_id)
        self.assertIsNotNone((payload.get("latest") or {}).get("captured_at"))

    def test_event_resolve_requires_owner_or_admin(self):
        self.client.force_login(self.other)
        response = self.client.post(f"/api/events/{self.owner_event.id}/resolve/", {"action": "confirm"})
        self.assertEqual(response.status_code, 403)

        self.client.force_login(self.owner)
        response = self.client.post(f"/api/events/{self.owner_event.id}/resolve/", {"action": "confirm"})
        self.assertEqual(response.status_code, 200)
        self.owner_event.refresh_from_db()
        self.assertTrue(self.owner_event.acknowledged)

    def test_event_resolve_post_requires_csrf_after_hardening(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.owner)
        denied = csrf_client.post(
            f"/api/events/{self.owner_event.id}/resolve/",
            data=json.dumps({"action": "confirm"}),
            content_type="application/json",
        )
        self.assertEqual(denied.status_code, 403)

        csrf_token = "z9y8x7w6v5u4t3s2r1q0p9o8n7m6l5k4"
        csrf_client.cookies["csrftoken"] = csrf_token
        allowed = csrf_client.post(
            f"/api/events/{self.owner_event.id}/resolve/",
            data=json.dumps({"action": "confirm"}),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(allowed.status_code, 200)

    def test_write_endpoints_reject_get_after_hardening(self):
        event_resp = self.client.get(
            "/api/event/",
            {"device_id": self.owner_device.device_id, "event_type": "fire"},
        )
        self.assertEqual(event_resp.status_code, 405)

        edge_resp = self.client.get("/api/edge/register/", {"node_id": "edge-get-01"})
        self.assertEqual(edge_resp.status_code, 405)

        heartbeat_resp = self.client.get("/api/heartbeat/", {"device_id": self.owner_device.device_id})
        self.assertEqual(heartbeat_resp.status_code, 405)

        resolve_resp = self.client.get(
            f"/api/events/{self.owner_event.id}/resolve/",
            {"action": "confirm"},
        )
        self.assertEqual(resolve_resp.status_code, 405)
        self.owner_event.refresh_from_db()
        self.assertFalse(self.owner_event.acknowledged)

    def test_event_batch_requires_owner_or_admin(self):
        self.client.force_login(self.owner)
        response = self.client.post(
            "/api/events/batch/",
            data=json.dumps({"action": "delete", "ids": [self.owner_event.id, self.other_event.id]}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)

        self.client.force_login(self.admin)
        response = self.client.post(
            "/api/events/batch/",
            data=json.dumps({"action": "delete", "ids": [self.owner_event.id, self.other_event.id]}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Event.objects.filter(id__in=[self.owner_event.id, self.other_event.id]).count(), 0)

    def test_event_batch_supports_confirm_and_false_alarm(self):
        self.client.force_login(self.owner)
        response = self.client.post(
            "/api/events/batch/",
            data=json.dumps({"action": "confirm", "ids": [self.owner_event.id]}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.owner_event.refresh_from_db()
        self.assertTrue(self.owner_event.acknowledged)
        self.assertFalse(self.owner_event.is_false_alarm)
        self.assertIsNotNone(self.owner_event.handled_at)

        response = self.client.post(
            "/api/events/batch/",
            data=json.dumps({"action": "false_alarm", "ids": [self.owner_event.id]}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.owner_event.refresh_from_db()
        self.assertTrue(self.owner_event.acknowledged)
        self.assertTrue(self.owner_event.is_false_alarm)
        self.assertIsNotNone(self.owner_event.handled_at)

    def test_events_export_returns_csv(self):
        self.client.force_login(self.owner)
        response = self.client.get("/api/events/export/?scope=traffic")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/csv", response["Content-Type"])

        content = response.content.decode("utf-8-sig")
        rows = list(csv.reader(io.StringIO(content)))
        self.assertGreaterEqual(len(rows), 2)
        header = rows[0]
        self.assertIn("event_type", header)
        self.assertIn("identity_id", header)
        self.assertIn("fused_score", header)
        self.assertIn("track_id", header)
        event_types = [row[header.index("event_type")] for row in rows[1:]]
        self.assertIn("plate", event_types)
        self.assertNotIn("fire", event_types)

    @override_settings(EVIDENCE_EXPORT_SIGNING_SECRET="export-sign-secret")
    def test_events_export_includes_evidence_hash_and_signature_headers(self):
        self.client.force_login(self.owner)
        response = self.client.get("/api/events/export/?scope=traffic")
        self.assertEqual(response.status_code, 200)

        content = response.content.decode("utf-8-sig")
        rows = list(csv.reader(io.StringIO(content)))
        self.assertGreaterEqual(len(rows), 2)
        header = rows[0]
        self.assertIn("evidence_event_sha256", header)
        self.assertIn("evidence_snapshot_sha256", header)
        self.assertIn("evidence_recording_sha256", header)
        self.assertIn("evidence_chain_sha256", header)

        file_sha = hashlib.sha256(response.content).hexdigest()
        self.assertEqual(response["X-Evidence-Export-SHA256"], file_sha)
        self.assertEqual(response["X-Evidence-Export-Signature-Alg"], "hmac-sha256")
        self.assertEqual(response["X-Evidence-Export-Signature-Enabled"], "1")

        chain_sha = response["X-Evidence-Export-Chain-SHA256"]
        self.assertEqual(len(chain_sha), 64)
        signed_at = response["X-Evidence-Export-Signed-At"]
        row_count = int(response["X-Evidence-Export-Row-Count"])
        self.assertEqual(row_count, len(rows) - 1)

        signing_text = "\n".join(
            [
                file_sha,
                chain_sha,
                signed_at,
                str(row_count),
                "scope=traffic",
            ]
        )
        expected = hmac.new(
            b"export-sign-secret",
            signing_text.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        self.assertEqual(response["X-Evidence-Export-Signature"], expected)

    @override_settings(EVIDENCE_EXPORT_SIGNING_SECRET="export-sign-secret")
    def test_events_export_verify_signature_api(self):
        self.client.force_login(self.owner)
        export_resp = self.client.get("/api/events/export/?scope=traffic")
        self.assertEqual(export_resp.status_code, 200)

        verify_payload = {
            "file_sha256": export_resp["X-Evidence-Export-SHA256"],
            "chain_sha256": export_resp["X-Evidence-Export-Chain-SHA256"],
            "signed_at": export_resp["X-Evidence-Export-Signed-At"],
            "row_count": export_resp["X-Evidence-Export-Row-Count"],
            "query": "scope=traffic",
            "signature": export_resp["X-Evidence-Export-Signature"],
        }
        verify_resp = self.client.post(
            "/api/events/export/verify-signature/",
            data=json.dumps(verify_payload),
            content_type="application/json",
        )
        self.assertEqual(verify_resp.status_code, 200)
        payload = verify_resp.json()
        self.assertTrue(payload.get("ok"))
        self.assertTrue(payload.get("signature_enabled"))
        self.assertTrue(payload.get("valid"))
        self.assertEqual(payload.get("signature_alg"), "hmac-sha256")

        verify_payload["row_count"] = str(int(verify_payload["row_count"]) + 1)
        bad_verify_resp = self.client.post(
            "/api/events/export/verify-signature/",
            data=json.dumps(verify_payload),
            content_type="application/json",
        )
        self.assertEqual(bad_verify_resp.status_code, 200)
        self.assertFalse(bad_verify_resp.json().get("valid"))

    def test_event_report_writes_evidence_chain_hash(self):
        payload = {
            "device_id": self.owner_device.device_id,
            "event_type": "fire",
            "level": 2,
            "object_label": "flame",
            "snapshot_base64": self._snapshot_base64(color=(20, 30, 40)),
            "extra": {"identity_id": "PID-EVIDENCE-001"},
        }
        response = self.client.post(
            "/api/event/",
            data=json.dumps(payload),
            content_type="application/json",
            **self._ingest_headers(),
        )
        self.assertEqual(response.status_code, 200)
        event_id = int(response.json().get("event_id") or 0)
        self.assertGreater(event_id, 0)
        event = Event.objects.get(id=event_id)
        evidence = (event.extra or {}).get("evidence_chain") or {}
        self.assertEqual(evidence.get("version"), "v1")
        self.assertEqual(evidence.get("algorithm"), "sha256")
        self.assertEqual(len(str(evidence.get("event_sha256") or "")), 64)
        self.assertEqual(len(str(evidence.get("snapshot_sha256") or "")), 64)
        self.assertEqual(len(str(evidence.get("chain_sha256") or "")), 64)

    def test_events_export_include_recording_hash_outputs_recording_digest(self):
        target_event = Event.objects.create(
            device=self.owner_device,
            event_type="plate",
            level=2,
            object_label="EVIDENCE-PLATE",
        )

        rel = "recordings/urgent/CAM-OWNER/CAM-OWNER_20260306_120000.mp4"
        abs_path = self.media_root / rel
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        content = b"\x00\x00\x00\x18ftypmp42-evidence-chain"
        abs_path.write_bytes(content)
        expected_digest = hashlib.sha256(content).hexdigest()

        Recording.objects.create(
            device=self.owner_device,
            source_event=target_event,
            level=2,
            start_time=timezone.now(),
            end_time=timezone.now(),
            file_path=f"/media/{rel}",
            is_key=True,
            retention_days=90,
            expire_at=timezone.now() + timezone.timedelta(days=90),
        )

        self.client.force_login(self.owner)
        response = self.client.get(
            "/api/events/export/",
            {
                "scope": "traffic",
                "ids": str(target_event.id),
                "include_recording_hash": "1",
            },
        )
        self.assertEqual(response.status_code, 200)
        rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
        self.assertEqual(len(rows), 2)
        header = rows[0]
        data = rows[1]
        digest_cell = data[header.index("evidence_recording_sha256")]
        self.assertIn(expected_digest, digest_cell)

    def test_events_list_supports_personnel_fusion_filters(self):
        Event.objects.create(
            device=self.owner_device,
            event_type="entry",
            level=2,
            object_label="Alice",
            extra={"identity_id": "PID-000111", "fused_score": 0.91},
        )
        Event.objects.create(
            device=self.owner_device,
            event_type="entry",
            level=2,
            object_label="Alice Low",
            extra={"identity_id": "PID-000111", "fused_score": 0.44},
        )
        Event.objects.create(
            device=self.owner_device,
            event_type="entry",
            level=2,
            object_label="Bob",
            extra={"identity_id": "PID-000222", "fused_score": 0.95},
        )

        self.client.force_login(self.owner)
        response = self.client.get(
            "/api/events/",
            {
                "scope": "personnel",
                "person_keyword": "Alice",
                "identity_keyword": "PID-000111",
                "has_fusion": "1",
                "min_fused_score": "0.80",
            },
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload.get("total"), 1)
        items = payload.get("items", [])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].get("event_type"), "entry")
        extra = items[0].get("extra") or {}
        self.assertEqual(extra.get("identity_id"), "PID-000111")
        self.assertGreaterEqual(float(extra.get("fused_score")), 0.8)

    def test_events_list_supports_fused_score_sorting(self):
        Event.objects.create(
            device=self.owner_device,
            event_type="entry",
            level=2,
            object_label="Low",
            extra={"identity_id": "PID-LOW", "fused_score": 0.31},
        )
        Event.objects.create(
            device=self.owner_device,
            event_type="entry",
            level=2,
            object_label="High",
            extra={"identity_id": "PID-HIGH", "fused_score": 0.95},
        )
        Event.objects.create(
            device=self.owner_device,
            event_type="entry",
            level=2,
            object_label="Mid",
            extra={"identity_id": "PID-MID", "fused_score": 0.72},
        )

        self.client.force_login(self.owner)
        response = self.client.get(
            "/api/events/",
            {
                "scope": "personnel",
                "event_type": "entry",
                "sort_by": "fused_score",
                "sort_order": "desc",
                "page_size": 10,
            },
        )
        self.assertEqual(response.status_code, 200)
        items = response.json().get("items", [])
        scores = [
            float((item.get("extra") or {}).get("fused_score"))
            for item in items
            if (item.get("extra") or {}).get("fused_score") is not None
        ]
        self.assertGreaterEqual(len(scores), 3)
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_events_export_supports_personnel_fusion_filters(self):
        Event.objects.create(
            device=self.owner_device,
            event_type="entry",
            level=2,
            object_label="Alice",
            extra={"identity_id": "PID-000111", "fused_score": 0.89, "track_id": 17},
        )
        Event.objects.create(
            device=self.owner_device,
            event_type="entry",
            level=2,
            object_label="Alice Weak",
            extra={"identity_id": "PID-000111", "fused_score": 0.51},
        )
        Event.objects.create(
            device=self.owner_device,
            event_type="entry",
            level=2,
            object_label="Bob",
            extra={"identity_id": "PID-000222", "fused_score": 0.95},
        )

        self.client.force_login(self.owner)
        response = self.client.get(
            "/api/events/export/",
            {
                "scope": "personnel",
                "person_keyword": "Alice",
                "identity_keyword": "PID-000111",
                "has_fusion": "1",
                "min_fused_score": "0.80",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/csv", response["Content-Type"])

        content = response.content.decode("utf-8-sig")
        rows = list(csv.reader(io.StringIO(content)))
        self.assertEqual(len(rows), 2)

        header = rows[0]
        data_row = rows[1]
        self.assertEqual(data_row[header.index("event_type")], "entry")
        self.assertEqual(data_row[header.index("identity_id")], "PID-000111")
        self.assertGreaterEqual(float(data_row[header.index("fused_score")]), 0.8)
        self.assertEqual(data_row[header.index("track_id")], "17")
        extra = json.loads(data_row[header.index("extra")] or "{}")
        self.assertEqual(extra.get("identity_id"), "PID-000111")
        self.assertGreaterEqual(float(extra.get("fused_score")), 0.8)
        self.assertEqual(int(extra.get("track_id")), 17)

    def test_events_export_supports_ids_subset(self):
        e1 = Event.objects.create(
            device=self.owner_device,
            event_type="entry",
            level=2,
            object_label="Keep",
            extra={"identity_id": "PID-KEEP", "fused_score": 0.88, "track_id": 5},
        )
        Event.objects.create(
            device=self.owner_device,
            event_type="entry",
            level=2,
            object_label="Drop",
            extra={"identity_id": "PID-DROP", "fused_score": 0.66, "track_id": 6},
        )

        self.client.force_login(self.owner)
        response = self.client.get(
            "/api/events/export/",
            {
                "scope": "personnel",
                "event_type": "entry",
                "ids": str(e1.id),
            },
        )
        self.assertEqual(response.status_code, 200)

        rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
        self.assertEqual(len(rows), 2)
        header = rows[0]
        data = rows[1]
        self.assertEqual(int(data[header.index("event_id")]), e1.id)
        self.assertEqual(data[header.index("identity_id")], "PID-KEEP")

    def test_recordings_endpoint_reports_copy_status(self):
        # Create a minimal mp4-like file path under recordings/urgent to trigger copy strategy.
        rel = "recordings/urgent/CAM-OWNER/CAM-OWNER_20260210_120000.mp4"
        primary_abs = self.media_root / rel
        primary_abs.parent.mkdir(parents=True, exist_ok=True)
        primary_abs.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"A" * 1024)

        recording = Recording.objects.create(
            device=self.owner_device,
            source_event=self.owner_event,
            level=3,
            start_time=timezone.now(),
            end_time=timezone.now(),
            file_path=f"/media/{rel}",
            is_key=True,
            retention_days=180,
            expire_at=timezone.now() + timezone.timedelta(days=180),
        )
        ensure_recording_copies(limit=50)

        self.client.force_login(self.owner)
        response = self.client.get("/api/recordings/?page=1&page_size=10")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload.get("copy_policy"), "urgent_only")
        items = payload.get("items", [])
        target = next((item for item in items if item["id"] == recording.id), None)
        self.assertIsNotNone(target)
        self.assertTrue(target.get("copy_required"))
        self.assertTrue(target.get("copy_exists"))
        self.assertTrue(target.get("copy_file_path"))

    def test_user_status_post_requires_csrf_after_hardening(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.admin)
        payload = {"action": "disable"}
        denied = csrf_client.post(
            f"/api/users/{self.owner.id}/status/",
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(denied.status_code, 403)

        csrf_token = "q1w2e3r4t5y6u7i8o9p0a1s2d3f4g5h6"
        csrf_client.cookies["csrftoken"] = csrf_token
        allowed = csrf_client.post(
            f"/api/users/{self.owner.id}/status/",
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(allowed.status_code, 200)
        self.owner.refresh_from_db()
        self.assertFalse(self.owner.is_active)

    def test_storage_cleanup_post_requires_csrf_after_hardening(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.admin)
        denied = csrf_client.post("/api/storage/cleanup/", data="{}", content_type="application/json")
        self.assertEqual(denied.status_code, 403)

        csrf_token = "m1n2b3v4c5x6z7a8s9d0f1g2h3j4k5l6"
        csrf_client.cookies["csrftoken"] = csrf_token
        allowed = csrf_client.post(
            "/api/storage/cleanup/",
            data="{}",
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(allowed.status_code, 200)
        self.assertTrue(bool(allowed.json().get("ok")))

    def test_recording_delete_post_requires_csrf_after_hardening(self):
        rel = "recordings/important/CAM-OWNER/CAM-OWNER_20260301_101500.mp4"
        primary_abs = self.media_root / rel
        primary_abs.parent.mkdir(parents=True, exist_ok=True)
        primary_abs.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"B" * 512)
        recording = Recording.objects.create(
            device=self.owner_device,
            source_event=self.owner_event,
            level=2,
            start_time=timezone.now(),
            end_time=timezone.now(),
            file_path=f"/media/{rel}",
            is_key=False,
            retention_days=30,
            expire_at=timezone.now() + timezone.timedelta(days=30),
        )

        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.owner)
        denied = csrf_client.post(f"/api/recordings/{recording.id}/delete/")
        self.assertEqual(denied.status_code, 403)

        csrf_token = "u1y2t3r4e5w6q7p8o9i0a1s2d3f4g5h6"
        csrf_client.cookies["csrftoken"] = csrf_token
        allowed = csrf_client.post(
            f"/api/recordings/{recording.id}/delete/",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(allowed.status_code, 200)
        self.assertFalse(Recording.objects.filter(id=recording.id).exists())
        self.assertFalse(primary_abs.exists())

    def test_env_config_post_requires_csrf_after_hardening(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.admin)
        payload = {"fire_conf": 0.72, "smoke_conf": 0.68, "temp_threshold_c": 66, "temp_enabled": True}
        denied = csrf_client.post(
            "/api/env-config/",
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(denied.status_code, 403)

        csrf_token = "e1n2v3c4f5g6c7s8r9f0q1w2e3r4t5y6"
        csrf_client.cookies["csrftoken"] = csrf_token
        allowed = csrf_client.post(
            "/api/env-config/",
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(allowed.status_code, 200)
        self.assertGreaterEqual(float(allowed.json().get("fire_conf", 0)), 0.05)

    def test_worker_config_get_and_admin_update(self):
        response = self.client.get("/api/worker-config/?scope=traffic")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json().get("scope"), "traffic")
        resolved = response.json().get("resolved", {})
        self.assertIn("tracker_backend", resolved)
        self.assertIn("track_persist_seconds", resolved)
        self.assertIn("sahi_enabled", resolved)
        self.assertIn("ocr_recalibrate_enabled", resolved)
        self.assertIn(resolved.get("tracker_backend"), {"simple_iou", "bytetrack", "botsort"})

        self.client.force_login(self.owner)
        response = self.client.post(
            "/api/worker-config/",
            data=json.dumps(
                {
                    "scope": "traffic",
                    "payload": {
                        "speed_limit_kmh": 72,
                        "tracker_backend": "ByteTrack",
                        "track_persist_seconds": 99,
                    },
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)

        self.client.force_login(self.admin)
        response = self.client.post(
            "/api/worker-config/",
            data=json.dumps(
                {
                    "scope": "traffic",
                    "payload": {
                        "speed_limit_kmh": 72,
                        "tracker_backend": "ByteTrack",
                        "track_persist_seconds": 99,
                    },
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json().get("payload", {})
        self.assertEqual(payload.get("speed_limit_kmh"), 72)
        self.assertEqual(payload.get("tracker_backend"), "bytetrack")
        self.assertEqual(float(payload.get("track_persist_seconds")), 30.0)
        self.assertTrue(WorkerConfig.objects.filter(scope="traffic").exists())

    def test_worker_config_post_requires_csrf_after_hardening(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.admin)
        payload = {"scope": "platform", "payload": {"notify_enabled": True}}
        denied = csrf_client.post(
            "/api/worker-config/",
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(denied.status_code, 403)

        csrf_token = "z1x2c3v4b5n6m7a8s9d0f1g2h3j4k5l6"
        csrf_client.cookies["csrftoken"] = csrf_token
        allowed = csrf_client.post(
            "/api/worker-config/",
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(allowed.json().get("scope"), "platform")

    def test_worker_config_traffic_and_environment_advanced_fields_update(self):
        self.client.force_login(self.admin)

        traffic_resp = self.client.post(
            "/api/worker-config/",
            data=json.dumps(
                {
                    "scope": "traffic",
                    "payload": {
                        "tracker_backend": "botsort",
                        "track_persist_seconds": 3.2,
                        "sahi_enabled": False,
                        "sahi_slice_height": 720,
                        "sahi_slice_width": 736,
                        "sahi_overlap_height_ratio": 0.31,
                        "sahi_overlap_width_ratio": 0.29,
                        "ocr_conf": 0.63,
                        "ocr_recalibrate_enabled": True,
                        "ocr_recal_w_ocr": 0.68,
                        "ocr_recal_w_det": 0.2,
                        "ocr_recal_w_assoc": 0.07,
                        "ocr_recal_w_quality": 0.05,
                        "ocr_recal_min_quality": 0.23,
                    },
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(traffic_resp.status_code, 200)
        traffic_payload = traffic_resp.json().get("payload", {})
        self.assertEqual(traffic_payload.get("tracker_backend"), "botsort")
        self.assertAlmostEqual(float(traffic_payload.get("track_persist_seconds")), 3.2, places=2)
        self.assertFalse(bool(traffic_payload.get("sahi_enabled")))
        self.assertEqual(int(traffic_payload.get("sahi_slice_height")), 720)
        self.assertEqual(int(traffic_payload.get("sahi_slice_width")), 736)
        self.assertAlmostEqual(float(traffic_payload.get("sahi_overlap_height_ratio")), 0.31, places=2)
        self.assertAlmostEqual(float(traffic_payload.get("sahi_overlap_width_ratio")), 0.29, places=2)
        self.assertAlmostEqual(float(traffic_payload.get("ocr_conf")), 0.63, places=2)
        self.assertTrue(bool(traffic_payload.get("ocr_recalibrate_enabled")))
        self.assertAlmostEqual(float(traffic_payload.get("ocr_recal_w_ocr")), 0.68, places=2)
        self.assertAlmostEqual(float(traffic_payload.get("ocr_recal_w_det")), 0.2, places=2)
        self.assertAlmostEqual(float(traffic_payload.get("ocr_recal_w_assoc")), 0.07, places=2)
        self.assertAlmostEqual(float(traffic_payload.get("ocr_recal_w_quality")), 0.05, places=2)
        self.assertAlmostEqual(float(traffic_payload.get("ocr_recal_min_quality")), 0.23, places=2)

        env_resp = self.client.post(
            "/api/worker-config/",
            data=json.dumps(
                {
                    "scope": "environment",
                    "payload": {
                        "sahi_enabled": False,
                        "sahi_slice_height": 704,
                        "sahi_slice_width": 672,
                        "sahi_overlap_height_ratio": 0.3,
                        "sahi_overlap_width_ratio": 0.26,
                    },
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(env_resp.status_code, 200)
        env_payload = env_resp.json().get("payload", {})
        self.assertFalse(bool(env_payload.get("sahi_enabled")))
        self.assertEqual(int(env_payload.get("sahi_slice_height")), 704)
        self.assertEqual(int(env_payload.get("sahi_slice_width")), 672)
        self.assertAlmostEqual(float(env_payload.get("sahi_overlap_height_ratio")), 0.3, places=2)
        self.assertAlmostEqual(float(env_payload.get("sahi_overlap_width_ratio")), 0.26, places=2)

    def test_worker_config_personnel_fusion_keys_and_update(self):
        response = self.client.get("/api/worker-config/?scope=personnel")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body.get("scope"), "personnel")
        resolved = body.get("resolved", {})
        for key in [
            "reid_enabled",
            "reid_weight",
            "gait_enabled",
            "gait_window_frames",
            "gait_min_frames",
            "gait_weight",
            "motion_weight",
            "fusion_threshold",
            "track_match_threshold",
            "appearance_ema_alpha",
            "identity_ttl_seconds",
        ]:
            self.assertIn(key, resolved)

        self.client.force_login(self.admin)
        response = self.client.post(
            "/api/worker-config/",
            data=json.dumps(
                {
                    "scope": "personnel",
                    "payload": {
                        "reid_enabled": False,
                        "gait_enabled": True,
                        "fusion_threshold": 0.66,
                        "gait_window_frames": 72,
                    },
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json().get("payload", {})
        self.assertEqual(payload.get("reid_enabled"), False)
        self.assertEqual(payload.get("gait_enabled"), True)
        self.assertEqual(payload.get("gait_window_frames"), 72)
        self.assertAlmostEqual(float(payload.get("fusion_threshold")), 0.66, places=2)

    def test_worker_config_traffic_tracker_normalization_invalid_backend(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            "/api/worker-config/",
            data=json.dumps(
                {
                    "scope": "traffic",
                    "payload": {
                        "tracker_backend": "invalid-backend",
                        "track_persist_seconds": -10,
                        "sahi_enabled": "invalid",
                        "sahi_slice_height": 80,
                        "sahi_slice_width": 9999,
                        "sahi_overlap_height_ratio": 0.9,
                        "sahi_overlap_width_ratio": -0.2,
                        "ocr_recalibrate_enabled": "invalid",
                        "ocr_recal_w_ocr": 5.0,
                        "ocr_recal_w_det": -3.0,
                        "ocr_recal_w_assoc": 0.33,
                        "ocr_recal_w_quality": "bad",
                        "ocr_recal_min_quality": -1.0,
                    },
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json().get("payload", {})
        self.assertEqual(payload.get("tracker_backend"), "botsort")
        self.assertEqual(float(payload.get("track_persist_seconds")), 0.5)
        self.assertTrue(bool(payload.get("sahi_enabled")))
        self.assertEqual(int(payload.get("sahi_slice_height")), 160)
        self.assertEqual(int(payload.get("sahi_slice_width")), 1600)
        self.assertEqual(float(payload.get("sahi_overlap_height_ratio")), 0.6)
        self.assertEqual(float(payload.get("sahi_overlap_width_ratio")), 0.05)
        self.assertTrue(bool(payload.get("ocr_recalibrate_enabled")))
        self.assertEqual(float(payload.get("ocr_recal_w_ocr")), 1.0)
        self.assertEqual(float(payload.get("ocr_recal_w_det")), 0.0)
        self.assertAlmostEqual(float(payload.get("ocr_recal_w_assoc")), 0.33, places=2)
        self.assertAlmostEqual(float(payload.get("ocr_recal_w_quality")), 0.05, places=2)
        self.assertEqual(float(payload.get("ocr_recal_min_quality")), 0.0)

    def test_worker_config_environment_sahi_normalization(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            "/api/worker-config/",
            data=json.dumps(
                {
                    "scope": "environment",
                    "payload": {
                        "sahi_enabled": "invalid",
                        "sahi_slice_height": 120,
                        "sahi_slice_width": 5000,
                        "sahi_overlap_height_ratio": 0.9,
                        "sahi_overlap_width_ratio": -0.3,
                    },
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json().get("payload", {})
        self.assertTrue(bool(payload.get("sahi_enabled")))
        self.assertEqual(int(payload.get("sahi_slice_height")), 160)
        self.assertEqual(int(payload.get("sahi_slice_width")), 1600)
        self.assertEqual(float(payload.get("sahi_overlap_height_ratio")), 0.6)
        self.assertEqual(float(payload.get("sahi_overlap_width_ratio")), 0.05)

    def test_traffic_stats_includes_runtime_fields(self):
        self.client.force_login(self.owner)
        response = self.client.get("/api/traffic/stats/")
        self.assertEqual(response.status_code, 200)
        runtime = response.json().get("runtime", {})
        for key in [
            "runtime_status",
            "tracker_backend_configured",
            "tracker_backend_runtime",
            "track_persist_seconds_configured",
            "track_persist_seconds_runtime",
            "traffic_model_runtime",
            "plate_model_runtime",
            "sahi_enabled_runtime",
            "sahi_source",
            "ocr_conf_gate_runtime",
            "ocr_recalibrate_enabled_runtime",
            "ocr_conf_final_last",
            "last_event_age_seconds",
        ]:
            self.assertIn(key, runtime)
        self.assertIn(
            runtime.get("tracker_backend_runtime"),
            {"simple_iou", "bytetrack", "botsort"},
        )

    def test_traffic_stats_runtime_prefers_event_metadata(self):
        Event.objects.create(
            device=self.owner_device,
            event_type="speed",
            level=2,
            object_label="car#1",
            extra={
                "speed_kmh": 78.0,
                "tracker_backend": "botsort",
                "track_persist_seconds": 4.5,
                "cnn_model": "yolo11s.pt",
                "cnn_profile": "cnn_advanced",
                "sahi_enabled": False,
                "sahi_slice_height": 512,
                "sahi_slice_width": 768,
                "sahi_overlap_height_ratio": 0.3,
                "sahi_overlap_width_ratio": 0.4,
                "sahi_disabled_reason": "SAHI not installed",
            },
        )
        Event.objects.create(
            device=self.owner_device,
            event_type="plate",
            level=1,
            object_label="A12345",
            extra={
                "cnn_model": "plate_v2.pt",
                "cnn_profile": "cnn_advanced",
                "ocr_conf_gate": 0.62,
                "ocr_recalibrate_enabled": True,
                "ocr_conf_raw": 0.58,
                "ocr_conf_calibrated": 0.66,
                "ocr_conf_final": 0.66,
                "ocr_recalibration_quality": 0.74,
                "ocr_recalibration_min_quality": 0.2,
            },
        )

        self.client.force_login(self.owner)
        response = self.client.get("/api/traffic/stats/")
        self.assertEqual(response.status_code, 200)
        runtime = response.json().get("runtime", {})
        self.assertEqual(runtime.get("tracker_backend_runtime"), "botsort")
        self.assertEqual(runtime.get("tracker_backend_source"), "event")
        self.assertEqual(float(runtime.get("track_persist_seconds_runtime")), 4.5)
        self.assertEqual(runtime.get("traffic_model_runtime"), "yolo11s.pt")
        self.assertEqual(runtime.get("traffic_profile_runtime"), "cnn_advanced")
        self.assertEqual(runtime.get("plate_model_runtime"), "plate_v2.pt")
        self.assertEqual(runtime.get("plate_profile_runtime"), "cnn_advanced")
        self.assertFalse(bool(runtime.get("sahi_enabled_runtime")))
        self.assertEqual(runtime.get("sahi_source"), "event")
        self.assertEqual(int(runtime.get("sahi_slice_height_runtime")), 512)
        self.assertEqual(int(runtime.get("sahi_slice_width_runtime")), 768)
        self.assertAlmostEqual(float(runtime.get("sahi_overlap_height_ratio_runtime")), 0.3, places=2)
        self.assertAlmostEqual(float(runtime.get("sahi_overlap_width_ratio_runtime")), 0.4, places=2)
        self.assertEqual(runtime.get("sahi_disabled_reason"), "SAHI not installed")
        self.assertAlmostEqual(float(runtime.get("ocr_conf_gate_runtime")), 0.62, places=2)
        self.assertTrue(bool(runtime.get("ocr_recalibrate_enabled_runtime")))
        self.assertAlmostEqual(float(runtime.get("ocr_conf_raw_last")), 0.58, places=2)
        self.assertAlmostEqual(float(runtime.get("ocr_conf_calibrated_last")), 0.66, places=2)
        self.assertAlmostEqual(float(runtime.get("ocr_conf_final_last")), 0.66, places=2)
        self.assertAlmostEqual(float(runtime.get("ocr_recalibration_quality_last")), 0.74, places=2)

    def test_module_runtime_returns_all_scopes(self):
        self.client.force_login(self.owner)
        response = self.client.get("/api/module-runtime/")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        items = body.get("items", {})
        self.assertIn("traffic", items)
        self.assertIn("environment", items)
        self.assertIn("personnel", items)
        self.assertIn("runtime_status", items.get("traffic", {}))
        self.assertIn("runtime_status", items.get("environment", {}))
        self.assertIn("runtime_status", items.get("personnel", {}))

    def test_module_runtime_scope_prefers_environment_and_personnel_event_metadata(self):
        Event.objects.create(
            device=self.owner_device,
            event_type="fire",
            level=3,
            object_label="fire",
            extra={
                "cnn_model": "fire_smoke_v2.pt",
                "cnn_profile": "cnn_advanced",
                "image_enhance": False,
                "vision_quality": 87.6,
                "sahi_enabled": False,
                "sahi_slice_height": 640,
                "sahi_slice_width": 736,
                "sahi_overlap_height_ratio": 0.32,
                "sahi_overlap_width_ratio": 0.28,
                "sahi_disabled_reason": "SAHI disabled by runtime",
            },
        )
        Event.objects.create(
            device=self.owner_device,
            event_type="entry",
            level=2,
            object_label="person#2",
            extra={
                "cnn_model": "personnel_v2.pt",
                "pose_model": "yolov8s-pose.pt",
                "cnn_profile": "cnn_advanced",
                "reid_enabled": False,
                "gait_enabled": True,
                "vision_quality": 82.5,
            },
        )

        self.client.force_login(self.owner)

        env_resp = self.client.get("/api/module-runtime/?scope=environment")
        self.assertEqual(env_resp.status_code, 200)
        env_runtime = env_resp.json().get("runtime", {})
        self.assertEqual(env_runtime.get("cnn_model_runtime"), "fire_smoke_v2.pt")
        self.assertEqual(env_runtime.get("cnn_profile_runtime"), "cnn_advanced")
        self.assertFalse(bool(env_runtime.get("image_enhance_runtime")))
        self.assertAlmostEqual(float(env_runtime.get("vision_quality_last")), 87.6, places=1)
        self.assertFalse(bool(env_runtime.get("sahi_enabled_runtime")))
        self.assertEqual(env_runtime.get("sahi_source"), "event")
        self.assertEqual(int(env_runtime.get("sahi_slice_height_runtime")), 640)
        self.assertEqual(int(env_runtime.get("sahi_slice_width_runtime")), 736)
        self.assertAlmostEqual(float(env_runtime.get("sahi_overlap_height_ratio_runtime")), 0.32, places=2)
        self.assertAlmostEqual(float(env_runtime.get("sahi_overlap_width_ratio_runtime")), 0.28, places=2)
        self.assertEqual(env_runtime.get("sahi_disabled_reason"), "SAHI disabled by runtime")

        person_resp = self.client.get("/api/module-runtime/?scope=personnel")
        self.assertEqual(person_resp.status_code, 200)
        person_runtime = person_resp.json().get("runtime", {})
        self.assertEqual(person_runtime.get("cnn_model_runtime"), "personnel_v2.pt")
        self.assertEqual(person_runtime.get("pose_model_runtime"), "yolov8s-pose.pt")
        self.assertEqual(person_runtime.get("cnn_profile_runtime"), "cnn_advanced")
        self.assertFalse(bool(person_runtime.get("reid_enabled_runtime")))
        self.assertTrue(bool(person_runtime.get("gait_enabled_runtime")))
        self.assertAlmostEqual(float(person_runtime.get("vision_quality_last")), 82.5, places=1)

    def test_module_runtime_emits_runtime_alert_event(self):
        cache.clear()
        old_time = timezone.now() - timezone.timedelta(minutes=5)
        Event.objects.filter(event_type__in=["plate", "speed", "parking", "flow"]).update(
            occurred_at=old_time
        )
        stale_event = Event.objects.create(
            device=self.owner_device,
            event_type="speed",
            level=2,
            object_label="car#offline",
        )
        Event.objects.filter(id=stale_event.id).update(occurred_at=old_time)

        self.client.force_login(self.owner)
        response = self.client.get("/api/module-runtime/?scope=traffic")
        self.assertEqual(response.status_code, 200)
        runtime = response.json().get("runtime", {})
        self.assertEqual(runtime.get("runtime_status"), "offline")

        alerts = Event.objects.filter(
            extra__runtime_alert=True,
            extra__runtime_scope="traffic",
            extra__runtime_status="offline",
        ).order_by("-id")
        self.assertEqual(alerts.count(), 1)
        alert = alerts.first()
        extra = alert.extra if isinstance(alert.extra, dict) else {}
        self.assertEqual(alert.event_type, "other")
        self.assertEqual(extra.get("runtime_source"), "module_runtime")
        self.assertEqual(extra.get("runtime_prev_status"), "")
        self.assertFalse(bool(extra.get("runtime_recovered")))

    def test_module_runtime_alert_respects_cooldown_dedupe(self):
        cache.clear()
        old_time = timezone.now() - timezone.timedelta(minutes=5)
        Event.objects.filter(event_type__in=["plate", "speed", "parking", "flow"]).update(
            occurred_at=old_time
        )
        WorkerConfig.objects.create(
            scope="platform",
            payload={
                "module_runtime_alert_enabled": True,
                "module_runtime_alert_cooldown_seconds": 600,
                "module_runtime_emit_recovery": True,
            },
        )
        stale_event = Event.objects.create(
            device=self.owner_device,
            event_type="speed",
            level=2,
            object_label="car#cooldown",
        )
        Event.objects.filter(id=stale_event.id).update(occurred_at=old_time)

        self.client.force_login(self.owner)
        response_1 = self.client.get("/api/module-runtime/?scope=traffic")
        response_2 = self.client.get("/api/module-runtime/?scope=traffic")
        self.assertEqual(response_1.status_code, 200)
        self.assertEqual(response_2.status_code, 200)

        qs = Event.objects.filter(
            extra__runtime_alert=True,
            extra__runtime_scope="traffic",
            extra__runtime_status="offline",
        )
        self.assertEqual(qs.count(), 1)

    def test_events_runtime_alert_only_filter_and_export(self):
        Event.objects.create(
            device=self.owner_device,
            event_type="entry",
            level=2,
            object_label="normal-personnel",
            extra={"identity_id": "PID-NORMAL"},
        )
        runtime_event = Event.objects.create(
            device=self.owner_device,
            event_type="other",
            level=2,
            object_label="runtime:personnel:offline",
            extra={
                "runtime_alert": True,
                "runtime_scope": "personnel",
                "runtime_status": "offline",
                "runtime_prev_status": "stale",
                "runtime_source": "module_runtime",
                "runtime_recovered": False,
            },
        )

        self.client.force_login(self.owner)
        response = self.client.get(
            "/api/events/",
            {"scope": "personnel", "runtime_alert_only": "1"},
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body.get("total"), 1)
        items = body.get("items", [])
        self.assertEqual(len(items), 1)
        self.assertEqual(int(items[0].get("id")), runtime_event.id)
        extra = items[0].get("extra") or {}
        self.assertTrue(bool(extra.get("runtime_alert")))
        self.assertEqual(extra.get("runtime_scope"), "personnel")
        self.assertEqual(extra.get("runtime_status"), "offline")
        self.assertEqual(extra.get("runtime_prev_status"), "stale")
        self.assertEqual(extra.get("runtime_source"), "module_runtime")
        self.assertFalse(bool(extra.get("runtime_recovered")))

        export_response = self.client.get(
            "/api/events/export/",
            {"scope": "personnel", "runtime_alert_only": "1"},
        )
        self.assertEqual(export_response.status_code, 200)
        rows = list(csv.reader(io.StringIO(export_response.content.decode("utf-8-sig"))))
        self.assertEqual(len(rows), 2)
        header = rows[0]
        data = rows[1]
        self.assertEqual(int(data[header.index("event_id")]), runtime_event.id)
        self.assertEqual(data[header.index("event_type")], "other")
        extra_csv = json.loads(data[header.index("extra")] or "{}")
        self.assertTrue(bool(extra_csv.get("runtime_alert")))
        self.assertEqual(extra_csv.get("runtime_scope"), "personnel")
        self.assertEqual(extra_csv.get("runtime_status"), "offline")
        self.assertEqual(extra_csv.get("runtime_prev_status"), "stale")
        self.assertEqual(extra_csv.get("runtime_source"), "module_runtime")

    def test_events_runtime_issue_filters_for_sahi_and_ocr_and_export(self):
        sahi_event = Event.objects.create(
            device=self.owner_device,
            event_type="speed",
            level=2,
            object_label="sahi-degraded",
            extra={
                "sahi_enabled": False,
                "sahi_disabled_reason": "SAHI not installed",
            },
        )
        sahi_runtime_event = Event.objects.create(
            device=self.owner_device,
            event_type="other",
            level=2,
            object_label="runtime:traffic:sahi",
            extra={
                "runtime_alert": True,
                "runtime_scope": "traffic",
                "runtime_status": "stale",
                "runtime_snapshot": {
                    "sahi_disabled_reason": "SAHI disabled by runtime",
                },
            },
        )
        ocr_low_event = Event.objects.create(
            device=self.owner_device,
            event_type="plate",
            level=2,
            object_label="ocr-low",
            extra={
                "ocr_conf_gate": 0.62,
                "ocr_conf_final": 0.41,
                "ocr_recalibration_quality": 0.1,
                "ocr_recalibration_min_quality": 0.2,
            },
        )
        ocr_runtime_low_event = Event.objects.create(
            device=self.owner_device,
            event_type="other",
            level=2,
            object_label="runtime:traffic:ocr",
            extra={
                "runtime_alert": True,
                "runtime_scope": "traffic",
                "runtime_status": "stale",
                "runtime_snapshot": {
                    "ocr_conf_gate_runtime": 0.55,
                    "ocr_conf_final_last": 0.42,
                    "ocr_recalibration_quality_last": 0.08,
                    "ocr_recalibration_min_quality_runtime": 0.2,
                },
            },
        )
        ocr_ok_event = Event.objects.create(
            device=self.owner_device,
            event_type="plate",
            level=2,
            object_label="ocr-good",
            extra={
                "ocr_conf_gate": 0.52,
                "ocr_conf_final": 0.71,
                "ocr_recalibration_quality": 0.45,
                "ocr_recalibration_min_quality": 0.2,
            },
        )

        self.client.force_login(self.owner)

        sahi_response = self.client.get(
            "/api/events/",
            {"runtime_sahi_degraded": "1", "page_size": 500},
        )
        self.assertEqual(sahi_response.status_code, 200)
        sahi_items = sahi_response.json().get("items", [])
        sahi_ids = {int(item.get("id")) for item in sahi_items}
        self.assertIn(sahi_event.id, sahi_ids)
        self.assertIn(sahi_runtime_event.id, sahi_ids)
        self.assertNotIn(ocr_low_event.id, sahi_ids)

        ocr_response = self.client.get(
            "/api/events/",
            {"runtime_ocr_low_quality": "1", "page_size": 500},
        )
        self.assertEqual(ocr_response.status_code, 200)
        ocr_items = ocr_response.json().get("items", [])
        ocr_ids = {int(item.get("id")) for item in ocr_items}
        self.assertIn(ocr_low_event.id, ocr_ids)
        self.assertIn(ocr_runtime_low_event.id, ocr_ids)
        self.assertNotIn(sahi_event.id, ocr_ids)
        self.assertNotIn(ocr_ok_event.id, ocr_ids)

        export_response = self.client.get(
            "/api/events/export/",
            {"runtime_ocr_low_quality": "1"},
        )
        self.assertEqual(export_response.status_code, 200)
        rows = list(csv.reader(io.StringIO(export_response.content.decode("utf-8-sig"))))
        self.assertGreaterEqual(len(rows), 2)
        header = rows[0]
        data_rows = rows[1:]
        export_ids = {int(row[header.index("event_id")]) for row in data_rows}
        self.assertIn(ocr_low_event.id, export_ids)
        self.assertIn(ocr_runtime_low_event.id, export_ids)
        self.assertNotIn(ocr_ok_event.id, export_ids)

    def test_worker_config_platform_keys_and_normalization(self):
        response = self.client.get("/api/worker-config/?scope=platform")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body.get("scope"), "platform")
        resolved = body.get("resolved", {})
        for key in [
            "arming_enabled",
            "arming_start",
            "arming_end",
            "timezone",
            "notify_enabled",
            "notify_channels",
            "notify_webhook_url",
            "notify_events",
            "notify_min_level",
            "notify_cooldown_seconds",
            "edge_heartbeat_timeout_seconds",
            "edge_offline_grace_seconds",
            "edge_alert_cooldown_seconds",
            "stream_reconnect_max_retries",
            "stream_reconnect_backoff_seconds",
            "module_runtime_alert_enabled",
            "module_runtime_alert_cooldown_seconds",
            "module_runtime_emit_recovery",
            "quality_alert_enabled",
            "quality_alert_min_issues",
            "quality_alert_cooldown_seconds",
            "event_rule_enabled",
            "event_rule_suppress_enabled",
            "event_rule_window_seconds",
            "event_rule_escalate_enabled",
            "event_rule_escalate_threshold",
            "event_rule_max_level",
            "event_rule_use_identity",
            "event_rule_event_types",
        ]:
            self.assertIn(key, resolved)

        self.client.force_login(self.admin)
        response = self.client.post(
            "/api/worker-config/",
            data=json.dumps(
                {
                    "scope": "platform",
                    "payload": {
                        "arming_enabled": "1",
                        "arming_start": "25:99",
                        "arming_end": "06:30",
                        "notify_enabled": "true",
                        "notify_channels": "webhook,dingtalk,bad-channel",
                        "notify_events": "fire,fall,unknown",
                        "notify_min_level": "9",
                        "notify_cooldown_seconds": "-2",
                        "edge_alert_cooldown_seconds": "-3",
                        "stream_reconnect_max_retries": "99999",
                        "stream_reconnect_backoff_seconds": "0.05",
                        "module_runtime_alert_enabled": "0",
                        "module_runtime_alert_cooldown_seconds": "9999",
                        "module_runtime_emit_recovery": "false",
                        "quality_alert_enabled": "yes",
                        "quality_alert_min_issues": "99",
                        "quality_alert_cooldown_seconds": "0",
                        "event_rule_enabled": "true",
                        "event_rule_suppress_enabled": "1",
                        "event_rule_window_seconds": "-5",
                        "event_rule_escalate_enabled": "yes",
                        "event_rule_escalate_threshold": "0",
                        "event_rule_max_level": "9",
                        "event_rule_use_identity": "no",
                        "event_rule_event_types": "fall,crowd,unknown",
                    },
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json().get("payload", {})
        self.assertTrue(payload.get("arming_enabled"))
        self.assertEqual(payload.get("arming_start"), "22:00")
        self.assertEqual(payload.get("arming_end"), "06:30")
        self.assertTrue(payload.get("notify_enabled"))
        self.assertEqual(payload.get("notify_channels"), ["webhook", "dingtalk"])
        self.assertEqual(payload.get("notify_events"), ["fire", "fall"])
        self.assertEqual(int(payload.get("notify_min_level")), 3)
        self.assertEqual(float(payload.get("notify_cooldown_seconds")), 0.0)
        self.assertEqual(float(payload.get("edge_alert_cooldown_seconds")), 0.0)
        self.assertEqual(int(payload.get("stream_reconnect_max_retries")), 500)
        self.assertEqual(float(payload.get("stream_reconnect_backoff_seconds")), 0.1)
        self.assertFalse(bool(payload.get("module_runtime_alert_enabled")))
        self.assertEqual(float(payload.get("module_runtime_alert_cooldown_seconds")), 3600.0)
        self.assertFalse(bool(payload.get("module_runtime_emit_recovery")))
        self.assertTrue(bool(payload.get("quality_alert_enabled")))
        self.assertEqual(int(payload.get("quality_alert_min_issues")), 10)
        self.assertEqual(float(payload.get("quality_alert_cooldown_seconds")), 10.0)
        self.assertTrue(bool(payload.get("event_rule_enabled")))
        self.assertTrue(bool(payload.get("event_rule_suppress_enabled")))
        self.assertEqual(float(payload.get("event_rule_window_seconds")), 1.0)
        self.assertTrue(bool(payload.get("event_rule_escalate_enabled")))
        self.assertEqual(int(payload.get("event_rule_escalate_threshold")), 1)
        self.assertEqual(int(payload.get("event_rule_max_level")), 3)
        self.assertFalse(bool(payload.get("event_rule_use_identity")))
        self.assertEqual(payload.get("event_rule_event_types"), ["fall", "crowd"])
        self.assertTrue(WorkerConfig.objects.filter(scope="platform").exists())

    def test_ingest_security_health_requires_admin(self):
        response = self.client.get("/api/ingest/security-health/")
        self.assertEqual(response.status_code, 401)

        self.client.force_login(self.owner)
        response = self.client.get("/api/ingest/security-health/")
        self.assertEqual(response.status_code, 403)

        self.client.force_login(self.admin)
        response = self.client.get("/api/ingest/security-health/")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertIn("overall", body)
        self.assertIn("summary", body)
        self.assertIn("snapshot", body)
        self.assertIn("checks", body)

    @override_settings(
        INGEST_REQUIRE_AUTH=True,
        INGEST_ALLOW_SESSION_AUTH=False,
        INGEST_REQUIRE_SIGNATURE=True,
        INGEST_SIGNING_SECRET="ingest_secret_demo_12345",
        INGEST_SIGNATURE_WINDOW_SECONDS=180,
        INGEST_NONCE_TTL_SECONDS=300,
        INGEST_RATE_LIMIT_SECONDS=2,
        INGEST_RATE_LIMIT_DRONE_SECONDS=1,
        INGEST_RATE_LIMIT_EDGE_SECONDS=0,
        INGEST_RATE_LIMIT_EVENT_SECONDS=0,
        INGEST_RATE_LIMIT_TEMPERATURE_SECONDS=0,
        DRONE_INGEST_TOKENS="drn_tok_123456,drn_tok_abcdef",
        EDGE_INGEST_TOKENS="edge_tok_999999",
        EVENT_INGEST_TOKENS="",
        TEMP_INGEST_TOKENS="tmp_tok_111111",
        INGEST_API_TOKENS="gen_tok_123456",
    )
    def test_ingest_security_health_payload_shape(self):
        self.client.force_login(self.admin)
        response = self.client.get("/api/ingest/security-health/")
        self.assertEqual(response.status_code, 200)

        body = response.json()
        summary = body.get("summary", {})
        snapshot = body.get("snapshot", {})
        checks = body.get("checks", [])

        self.assertIn(body.get("overall"), {"pass", "warn", "fail"})
        self.assertIn("pass_count", summary)
        self.assertIn("warn_count", summary)
        self.assertIn("fail_count", summary)
        self.assertTrue(summary.get("generated_at"))

        self.assertTrue(bool(snapshot.get("require_auth")))
        self.assertFalse(bool(snapshot.get("allow_session_auth")))
        self.assertTrue(bool(snapshot.get("require_signature")))
        self.assertTrue(bool(snapshot.get("has_signing_secret")))
        self.assertEqual(int(snapshot.get("signature_window_seconds")), 180)
        self.assertEqual(int(snapshot.get("nonce_ttl_seconds")), 300)
        self.assertEqual(int(snapshot.get("rate_limit_seconds")), 2)

        token_channels = snapshot.get("token_channels", {})
        self.assertEqual(int((token_channels.get("drone") or {}).get("count") or 0), 2)
        self.assertEqual(int((token_channels.get("edge") or {}).get("count") or 0), 1)
        self.assertEqual(int((token_channels.get("temperature") or {}).get("count") or 0), 1)
        self.assertEqual(int((token_channels.get("generic") or {}).get("count") or 0), 1)
        self.assertEqual(int(snapshot.get("total_token_count") or 0), 5)

        self.assertIsInstance(checks, list)
        self.assertTrue(any((item or {}).get("code") == "auth_required" for item in checks))
        self.assertTrue(any((item or {}).get("code") == "token_present" for item in checks))

    @override_settings(
        INGEST_REQUIRE_AUTH=True,
        INGEST_ALLOW_SESSION_AUTH=True,
        INGEST_REQUIRE_SIGNATURE=True,
        INGEST_SIGNING_SECRET="",
        DRONE_INGEST_TOKENS="",
        EDGE_INGEST_TOKENS="",
        EVENT_INGEST_TOKENS="",
        TEMP_INGEST_TOKENS="",
        INGEST_API_TOKENS="",
        INGEST_RATE_LIMIT_SECONDS=0,
        INGEST_RATE_LIMIT_DRONE_SECONDS=0,
        INGEST_RATE_LIMIT_EDGE_SECONDS=0,
        INGEST_RATE_LIMIT_EVENT_SECONDS=0,
        INGEST_RATE_LIMIT_TEMPERATURE_SECONDS=0,
    )
    def test_ingest_security_health_reports_failures(self):
        self.client.force_login(self.admin)
        response = self.client.get("/api/ingest/security-health/")
        self.assertEqual(response.status_code, 200)

        body = response.json()
        summary = body.get("summary", {})
        checks = body.get("checks", [])
        self.assertEqual(body.get("overall"), "fail")
        self.assertGreaterEqual(int(summary.get("fail_count") or 0), 1)
        self.assertTrue(any((item or {}).get("code") == "token_missing" for item in checks))
        self.assertTrue(any((item or {}).get("code") == "signature_secret_missing" for item in checks))

    def test_ingest_security_health_manual_record_and_history(self):
        self.client.force_login(self.admin)
        response = self.client.get("/api/ingest/security-health/?record=1&source=manual_console")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertIn("audit", body)
        self.assertTrue(bool(body.get("audit")))

        self.assertEqual(IngestSecurityCheckLog.objects.count(), 1)
        log = IngestSecurityCheckLog.objects.first()
        self.assertIsNotNone(log)
        self.assertEqual(log.source, "manual_console")
        self.assertEqual(log.triggered_by_id, self.admin.id)

        history_resp = self.client.get("/api/ingest/security-health/history/?limit=5")
        self.assertEqual(history_resp.status_code, 200)
        history_body = history_resp.json()
        items = history_body.get("items", [])
        self.assertGreaterEqual(len(items), 1)
        first = items[0]
        self.assertEqual(int(first.get("id") or 0), int(log.id))
        self.assertIn(first.get("overall"), {"pass", "warn", "fail"})
        self.assertEqual(first.get("source"), "manual_console")

        history_with_checks = self.client.get(
            "/api/ingest/security-health/history/?limit=5&include_checks=1"
        )
        self.assertEqual(history_with_checks.status_code, 200)
        with_checks_items = history_with_checks.json().get("items", [])
        self.assertTrue(with_checks_items)
        self.assertIn("checks", with_checks_items[0])
        self.assertIsInstance(with_checks_items[0].get("checks"), list)

    def test_ingest_security_health_history_requires_admin(self):
        response = self.client.get("/api/ingest/security-health/history/")
        self.assertEqual(response.status_code, 401)

        self.client.force_login(self.owner)
        response = self.client.get("/api/ingest/security-health/history/")
        self.assertEqual(response.status_code, 403)

        self.client.force_login(self.admin)
        response = self.client.get("/api/ingest/security-health/history/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("items", response.json())

    def test_ingest_security_health_history_status_filter(self):
        IngestSecurityCheckLog.objects.create(
            triggered_by=self.admin,
            source="manual_console",
            overall="pass",
            pass_count=7,
            warn_count=0,
            fail_count=0,
            snapshot={},
            checks=[],
            client_ip="127.0.0.1",
        )
        IngestSecurityCheckLog.objects.create(
            triggered_by=self.admin,
            source="manual_console",
            overall="fail",
            pass_count=1,
            warn_count=1,
            fail_count=2,
            snapshot={},
            checks=[{"status": "fail", "code": "token_missing", "message": "x", "hint": ""}],
            client_ip="127.0.0.1",
        )
        self.client.force_login(self.admin)
        fail_resp = self.client.get("/api/ingest/security-health/history/?status=fail&limit=10")
        self.assertEqual(fail_resp.status_code, 200)
        fail_items = fail_resp.json().get("items", [])
        self.assertTrue(fail_items)
        self.assertTrue(all(str(item.get("overall")) == "fail" for item in fail_items))

        invalid_resp = self.client.get("/api/ingest/security-health/history/?status=bad")
        self.assertEqual(invalid_resp.status_code, 400)
        self.assertEqual(invalid_resp.json().get("error"), "invalid_status")

    def test_ingest_security_health_history_pagination(self):
        for idx in range(5):
            IngestSecurityCheckLog.objects.create(
                triggered_by=self.admin,
                source="manual_console",
                overall="warn" if idx % 2 else "pass",
                pass_count=4,
                warn_count=1,
                fail_count=0,
                snapshot={},
                checks=[],
                client_ip="127.0.0.1",
            )
        self.client.force_login(self.admin)
        first = self.client.get("/api/ingest/security-health/history/?limit=2&offset=0")
        self.assertEqual(first.status_code, 200)
        body1 = first.json()
        self.assertEqual(int(body1.get("count") or 0), 2)
        self.assertEqual(int(body1.get("offset") or 0), 0)
        self.assertEqual(int(body1.get("limit") or 0), 2)
        self.assertEqual(int(body1.get("total") or 0), 5)
        self.assertTrue(bool(body1.get("has_more")))
        next_offset = int(body1.get("next_offset") or 0)
        self.assertEqual(next_offset, 2)

        second = self.client.get(f"/api/ingest/security-health/history/?limit=2&offset={next_offset}")
        self.assertEqual(second.status_code, 200)
        body2 = second.json()
        self.assertEqual(int(body2.get("count") or 0), 2)
        self.assertEqual(int(body2.get("offset") or 0), 2)
        self.assertEqual(int(body2.get("next_offset") or 0), 4)

    def test_event_report_platform_unarmed_skips_webhook_notify(self):
        now_local = timezone.localtime()
        arming_start = (now_local + timezone.timedelta(hours=2)).strftime("%H:%M")
        arming_end = (now_local + timezone.timedelta(hours=3)).strftime("%H:%M")
        WorkerConfig.objects.create(
            scope="platform",
            payload={
                "arming_enabled": True,
                "arming_start": arming_start,
                "arming_end": arming_end,
                "timezone": timezone.get_current_timezone_name(),
                "notify_enabled": True,
                "notify_channels": ["webhook"],
                "notify_webhook_url": "http://example.invalid/hook",
                "notify_events": ["entry"],
                "notify_min_level": 1,
                "notify_cooldown_seconds": 30,
            },
        )

        with override_settings(CLIP_ENABLED=False):
            with patch("api.views.urlopen") as mocked_urlopen:
                response = self.client.post(
                    "/api/event/",
                    data=json.dumps(
                        {
                            "device_id": self.owner_device.device_id,
                            "event_type": "entry",
                            "level": 2,
                            "object_label": "person-1",
                        }
                    ),
                    content_type="application/json",
                    **self._ingest_headers(),
                )
        self.assertEqual(response.status_code, 200)
        mocked_urlopen.assert_not_called()

        event_id = response.json().get("event_id")
        event = Event.objects.get(id=event_id)
        extra = event.extra if isinstance(event.extra, dict) else {}
        runtime = extra.get("platform_runtime") or {}
        self.assertFalse(bool(runtime.get("armed_now")))
        self.assertEqual(runtime.get("notify_status"), "skipped")
        self.assertEqual(runtime.get("notify_reason"), "unarmed_window")

    def test_event_report_platform_webhook_notify_respects_cooldown(self):
        WorkerConfig.objects.create(
            scope="platform",
            payload={
                "arming_enabled": False,
                "notify_enabled": True,
                "notify_channels": ["webhook"],
                "notify_webhook_url": "http://example.invalid/hook",
                "notify_events": ["entry"],
                "notify_min_level": 1,
                "notify_cooldown_seconds": 600,
            },
        )

        mocked_resp = MagicMock()
        mocked_resp.status = 200
        mocked_cm = MagicMock()
        mocked_cm.__enter__.return_value = mocked_resp
        mocked_cm.__exit__.return_value = False

        with override_settings(CLIP_ENABLED=False):
            with patch("api.views.urlopen", return_value=mocked_cm) as mocked_urlopen:
                response_1 = self.client.post(
                    "/api/event/",
                    data=json.dumps(
                        {
                            "device_id": self.owner_device.device_id,
                            "event_type": "entry",
                            "level": 2,
                            "object_label": "person-1",
                        }
                    ),
                    content_type="application/json",
                    **self._ingest_headers(),
                )
                response_2 = self.client.post(
                    "/api/event/",
                    data=json.dumps(
                        {
                            "device_id": self.owner_device.device_id,
                            "event_type": "entry",
                            "level": 2,
                            "object_label": "person-2",
                        }
                    ),
                    content_type="application/json",
                    **self._ingest_headers(),
                )

        self.assertEqual(response_1.status_code, 200)
        self.assertEqual(response_2.status_code, 200)
        self.assertEqual(mocked_urlopen.call_count, 1)

        event_1 = Event.objects.get(id=response_1.json().get("event_id"))
        runtime_1 = (event_1.extra or {}).get("platform_runtime") or {}
        self.assertEqual(runtime_1.get("notify_status"), "sent")

        event_2 = Event.objects.get(id=response_2.json().get("event_id"))
        runtime_2 = (event_2.extra or {}).get("platform_runtime") or {}
        self.assertEqual(runtime_2.get("notify_status"), "throttled")
        self.assertEqual(runtime_2.get("notify_reason"), "cooldown")

    def test_edge_register_and_heartbeat(self):
        response = self.client.post(
            "/api/edge/register/",
            data=json.dumps(
                {
                    "node_id": "edge-01",
                    "name": "Edge 01",
                    "host": "rk3588-a",
                    "ip_address": "192.168.1.31",
                    "runtime": "rk3588",
                    "version": "1.2.3",
                    "capabilities": ["video", "ai", "task"],
                }
            ),
            content_type="application/json",
            **self._ingest_headers(),
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body.get("ok"))
        self.assertEqual(body.get("node_id"), "edge-01")
        self.assertEqual(body.get("status"), "online")

        node = EdgeNode.objects.get(node_id="edge-01")
        self.assertEqual(node.name, "Edge 01")
        self.assertEqual(node.host, "rk3588-a")
        self.assertEqual(node.ip_address, "192.168.1.31")
        self.assertEqual(node.runtime, "rk3588")
        self.assertEqual(node.version, "1.2.3")
        self.assertEqual(node.capabilities, ["video", "ai", "task"])
        self.assertIsNotNone(node.last_seen)

        heartbeat = self.client.post(
            "/api/edge/heartbeat/",
            data=json.dumps(
                {
                    "node_id": "edge-01",
                    "status": "fault",
                    "extra": {"cpu": 0.82},
                }
            ),
            content_type="application/json",
            **self._ingest_headers(),
        )
        self.assertEqual(heartbeat.status_code, 200)
        self.assertEqual(heartbeat.json().get("status"), "fault")
        self.assertTrue(bool(heartbeat.json().get("status_transition_alerted")))

        node.refresh_from_db()
        self.assertEqual(node.status, "fault")
        self.assertEqual((node.extra or {}).get("cpu"), 0.82)
        self.assertTrue(
            EdgeNodeAlert.objects.filter(
                node=node,
                alert_type="fault",
                to_status="fault",
            ).exists()
        )

    @override_settings(
        INGEST_REQUIRE_AUTH=True,
        INGEST_ALLOW_SESSION_AUTH=False,
        INGEST_SIGNING_SECRET="sig-secret",
        INGEST_REQUIRE_SIGNATURE=True,
        EDGE_INGEST_TOKENS="edge-sig-token",
    )
    def test_edge_ingest_signature_required_and_valid(self):
        cache.clear()
        register_payload = {
            "node_id": "edge-sig-01",
            "name": "Edge Sig 01",
            "host": "rk3588-sig",
        }
        register_body, register_headers = self._build_ingest_signed_request(
            path="/api/edge/register/",
            payload=register_payload,
            channel="edge",
            token="edge-sig-token",
            secret="sig-secret",
            nonce="edge-nonce-1",
            timestamp=int(timezone.now().timestamp()),
        )
        register_resp = self.client.post(
            "/api/edge/register/",
            data=register_body,
            content_type="application/json",
            **register_headers,
        )
        self.assertEqual(register_resp.status_code, 200)
        self.assertEqual(register_resp.json().get("auth_mode"), "token")

        heartbeat_resp = self.client.post(
            "/api/edge/heartbeat/",
            data=json.dumps({"node_id": "edge-sig-01"}),
            content_type="application/json",
            HTTP_X_API_TOKEN="edge-sig-token",
        )
        self.assertEqual(heartbeat_resp.status_code, 401)
        self.assertEqual(heartbeat_resp.json().get("error"), "invalid_signature")

    def test_edge_nodes_status_computed_by_platform_thresholds(self):
        WorkerConfig.objects.create(
            scope="platform",
            payload={
                "edge_heartbeat_timeout_seconds": 30,
                "edge_offline_grace_seconds": 20,
            },
        )

        now_time = timezone.now()
        EdgeNode.objects.create(
            node_id="edge-online",
            name="online",
            status="online",
            last_seen=now_time - timezone.timedelta(seconds=8),
        )
        EdgeNode.objects.create(
            node_id="edge-stale",
            name="stale",
            status="online",
            last_seen=now_time - timezone.timedelta(seconds=35),
        )
        EdgeNode.objects.create(
            node_id="edge-offline",
            name="offline",
            status="online",
            last_seen=now_time - timezone.timedelta(seconds=72),
        )
        EdgeNode.objects.create(
            node_id="edge-fault",
            name="fault",
            status="fault",
            last_seen=now_time - timezone.timedelta(seconds=2),
        )

        hb = self.client.post(
            "/api/edge/heartbeat/",
            data=json.dumps({"node_id": "edge-created"}),
            content_type="application/json",
            **self._ingest_headers(),
        )
        self.assertEqual(hb.status_code, 200)
        self.assertTrue(hb.json().get("created"))

        response = self.client.get("/api/edge/nodes/")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(float(body.get("heartbeat_timeout_seconds")), 30.0)
        self.assertEqual(float(body.get("offline_grace_seconds")), 20.0)

        status_by_node = {item["node_id"]: item["status"] for item in body.get("items", [])}
        self.assertEqual(status_by_node.get("edge-online"), "online")
        self.assertEqual(status_by_node.get("edge-stale"), "stale")
        self.assertEqual(status_by_node.get("edge-offline"), "offline")
        self.assertEqual(status_by_node.get("edge-fault"), "fault")
        self.assertEqual(status_by_node.get("edge-created"), "online")
        self.assertTrue(
            EdgeNodeAlert.objects.filter(node__node_id="edge-offline", alert_type="offline").exists()
        )
        self.assertTrue(
            EdgeNodeAlert.objects.filter(node__node_id="edge-stale", alert_type="stale").exists()
        )

    def test_edge_register_requires_node_id(self):
        response = self.client.post(
            "/api/edge/register/",
            data=json.dumps({"name": "missing"}),
            content_type="application/json",
            **self._ingest_headers(),
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json().get("error"), "node_id_required")

    def test_edge_alerts_endpoint_and_recovered_transition(self):
        WorkerConfig.objects.create(
            scope="platform",
            payload={
                "edge_heartbeat_timeout_seconds": 10,
                "edge_offline_grace_seconds": 0,
                "edge_alert_cooldown_seconds": 0,
            },
        )
        node = EdgeNode.objects.create(
            node_id="edge-recover",
            name="recover-node",
            status="online",
            last_seen=timezone.now() - timezone.timedelta(seconds=40),
            extra={"last_computed_status": "online"},
        )

        sweep = self.client.get("/api/edge/nodes/")
        self.assertEqual(sweep.status_code, 200)
        self.assertTrue(
            EdgeNodeAlert.objects.filter(node=node, alert_type="offline", to_status="offline").exists()
        )

        hb = self.client.post(
            "/api/edge/heartbeat/",
            data=json.dumps({"node_id": "edge-recover"}),
            content_type="application/json",
            **self._ingest_headers(),
        )
        self.assertEqual(hb.status_code, 200)
        self.assertEqual(hb.json().get("status"), "online")
        self.assertTrue(bool(hb.json().get("status_transition_alerted")))
        self.assertTrue(
            EdgeNodeAlert.objects.filter(node=node, alert_type="recovered", to_status="online").exists()
        )

        alerts = self.client.get("/api/edge/alerts/?node_id=edge-recover&limit=10")
        self.assertEqual(alerts.status_code, 200)
        items = alerts.json().get("items", [])
        self.assertGreaterEqual(len(items), 2)
        types = {item.get("alert_type") for item in items}
        self.assertIn("offline", types)
        self.assertIn("recovered", types)

    def test_ai_context_returns_device_node_and_recent_events(self):
        node = EdgeNode.objects.create(
            node_id="edge-ai-01",
            name="Edge AI 01",
            status="online",
            runtime="esp32-s3",
            capabilities=["chat", "control"],
            last_seen=timezone.now(),
        )
        response = self.client.get(
            f"/api/ai/context/?device_id={self.owner_device.device_id}&node_id={node.node_id}&event_limit=3",
            **self._ingest_headers(),
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body.get("ok"))
        context = body.get("context") or {}
        self.assertEqual((context.get("device") or {}).get("device_id"), self.owner_device.device_id)
        self.assertEqual((context.get("edge_node") or {}).get("node_id"), node.node_id)
        self.assertIn("recent_events", context)
        self.assertGreaterEqual(len(context.get("recent_events") or []), 1)

    def test_ai_action_get_recent_events(self):
        response = self.client.post(
            "/api/ai/action/",
            data=json.dumps(
                {
                    "action": "get_recent_events",
                    "device_id": self.owner_device.device_id,
                    "limit": 2,
                }
            ),
            content_type="application/json",
            **self._ingest_headers(),
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body.get("ok"))
        self.assertEqual(body.get("action"), "get_recent_events")
        result = body.get("result") or {}
        self.assertIn("recent_events", result)
        self.assertLessEqual(len(result.get("recent_events") or []), 2)

    @override_settings(
        AI_PROXY_OPENAI_API_KEY="sk-test",
        AI_PROXY_OPENAI_MODEL="gpt-4.1-mini",
        AI_PROXY_OPENAI_BASE_URL="https://api.openai.com/v1",
    )
    @patch("api.ai_proxy.urlopen")
    def test_ai_chat_proxies_to_openai(self, mocked_urlopen):
        class _DummyResponse:
            def __init__(self, payload):
                self._payload = payload

            def read(self):
                return json.dumps(self._payload).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        mocked_urlopen.return_value = _DummyResponse(
            {
                "id": "chatcmpl-test",
                "model": "gpt-4.1-mini",
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "閺夆晝鍋炵敮鎾箣閹邦剙顫?,
                        }
                    }
                ],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 2,
                    "total_tokens": 12,
                },
            }
        )

        response = self.client.post(
            "/api/ai/chat/",
            data=json.dumps(
                {
                    "message": "閻犲洤鍢茶ぐ褔宕堕悙宸Щ闁挎稒淇虹换娑㈠箳閵夛箑鐏囬柛?,
                    "device_id": self.owner_device.device_id,
                }
            ),
            content_type="application/json",
            **self._ingest_headers(),
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body.get("ok"))
        self.assertEqual(body.get("reply"), "閺夆晝鍋炵敮鎾箣閹邦剙顫?)
        self.assertEqual(body.get("provider"), "openai")
        self.assertEqual(body.get("model"), "gpt-4.1-mini")
        self.assertEqual((body.get("usage") or {}).get("total_tokens"), 12)
        self.assertEqual(mocked_urlopen.call_count, 1)

    @override_settings(
        AI_PROXY_OPENAI_API_KEY="sk-test",
        AI_PROXY_OPENAI_MODEL="gpt-4.1-mini",
        AI_PROXY_OPENAI_BASE_URL="https://api.openai.com/v1",
    )
    @patch("api.ai_proxy.urlopen")
    def test_ai_chat_recent_alert_reply_short_circuits_without_openai(self, mocked_urlopen):
        response = self.client.post(
            "/api/ai/chat/",
            data=json.dumps({"message": "CAM-OWNER闁哄牃鍋撻弶鈺傚灥閹诧紕鎷?}),
            content_type="application/json",
            **self._ingest_headers(),
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body.get("ok"))
        self.assertEqual(body.get("provider"), "direct")
        self.assertIn("OwnerCam", str(body.get("reply") or ""))
        mocked_urlopen.assert_not_called()

    @patch("api.views._alerts_realtime_refresh_once")
    def test_ai_chat_device_live_counts_reply_for_cam001(self, mocked_refresh):
        Device.objects.create(
            name="RealtimeCam001",
            device_id="CAM-001",
            region=self.region,
            police_type=self.police,
            created_by=self.owner,
            stream_url="http://127.0.0.1/cam001",
            latitude=31.2,
            longitude=121.4,
        )
        mocked_refresh.return_value = (
            {
                "updated_at": timezone.now().isoformat(),
                "device_id": "CAM-001",
                "vehicle_count": 4,
                "person_count": 2,
                "fire_count": 1,
                "smoke_count": 3,
                "fire_smoke_count": 4,
                "total_count": 10,
                "detections": [],
                "ok": True,
                "source": "realtime_refresh",
            },
            "",
        )

        response = self.client.post(
            "/api/ai/chat/",
            data=json.dumps(
                {
                    "message": "CAM-001 device status realtime person count vehicle count fire count smoke count",
                }
            ),
            content_type="application/json",
            **self._ingest_headers(),
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body.get("ok"))
        self.assertEqual(body.get("provider"), "direct")
        reply = str(body.get("reply") or "")
        self.assertIn("CAM-001", reply)
        self.assertIn("person_count=2", reply)
        self.assertIn("vehicle_count=4", reply)
        self.assertIn("fire_count=1", reply)
        self.assertIn("smoke_count=3", reply)
        mocked_refresh.assert_called_with("CAM-001")


    @override_settings(
        AI_PROXY_OPENAI_API_KEY="sk-test",
        AI_PROXY_OPENAI_MODEL="gpt-4.1-mini",
        AI_PROXY_OPENAI_BASE_URL="https://api.openai.com/v1",
    )
    @patch("api.ai_proxy.urlopen")
    def test_ai_chat_infers_device_id_from_message_context(self, mocked_urlopen):
        class _DummyResponse:
            def __init__(self, payload):
                self._payload = payload

            def read(self):
                return json.dumps(self._payload).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        mocked_urlopen.return_value = _DummyResponse(
            {
                "id": "chatcmpl-test",
                "model": "gpt-4.1-mini",
                "choices": [{"message": {"role": "assistant", "content": "ok"}}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 1, "total_tokens": 12},
            }
        )

        response = self.client.post(
            "/api/ai/chat/",
            data=json.dumps({"message": "闁活潿鍔嬬粩鎾矗閵夈劎妯堥柟顒冨吹缁?CAM-OWNER 闁哄牃鍋撻弶鈺傚灥閹诧紕鎷?}),
            content_type="application/json",
            **self._ingest_headers(),
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json().get("ok"))
        request_payload = json.loads(mocked_urlopen.call_args.args[0].data.decode("utf-8"))
        payload_text = json.dumps(request_payload, ensure_ascii=False)
        self.assertIn("CAM-OWNER", payload_text)
        self.assertIn("OwnerCam", payload_text)
        self.assertNotIn("CAM-OTHER", payload_text)
        self.assertNotIn("OtherCam", payload_text)

    def test_ai_openai_compatible_connection_test_short_circuits(self):
        response = self.client.post(
            "/v1/chat/completions",
            data=json.dumps(
                {
                    "model": "camera-system-ai",
                    "messages": [
                        {"role": "system", "content": "ignored"},
                        {"role": "user", "content": "\u8bf7\u53ea\u56de\u590d\uff1a\u8fde\u63a5\u6210\u529f"},
                    ],
                }
            ),
            content_type="application/json",
            **self._ingest_headers(),
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body.get("object"), "chat.completion")
        self.assertEqual(body.get("model"), "camera-system-ai")
        choice = (body.get("choices") or [])[0]
        self.assertEqual((choice.get("message") or {}).get("content"), "\u8fde\u63a5\u6210\u529f")

    @override_settings(
        AI_PROXY_OPENAI_API_KEY="sk-test",
        AI_PROXY_OPENAI_MODEL="gpt-4.1-mini",
        AI_PROXY_OPENAI_BASE_URL="https://api.openai.com/v1",
    )
    @patch("api.ai_proxy.urlopen")
    def test_ai_openai_compatible_chat_completion_proxies(self, mocked_urlopen):
        class _DummyResponse:
            def __init__(self, payload):
                self._payload = payload

            def read(self):
                return json.dumps(self._payload).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        mocked_urlopen.return_value = _DummyResponse(
            {
                "id": "chatcmpl-test",
                "model": "gpt-4.1-mini",
                "choices": [{"message": {"role": "assistant", "content": "system ok"}}],
                "usage": {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12},
            }
        )

        response = self.client.post(
            "/v1/chat/completions",
            data=json.dumps(
                {
                    "model": "camera-system-ai",
                    "messages": [
                        {"role": "system", "content": "client scaffold should be ignored"},
                        {"role": "user", "content": "summarize CAM-OWNER"},
                    ],
                }
            ),
            content_type="application/json",
            **self._ingest_headers(),
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body.get("object"), "chat.completion")
        self.assertEqual(body.get("model"), "camera-system-ai")
        choice = (body.get("choices") or [])[0]
        content = str((choice.get("message") or {}).get("content") or "")
        self.assertIn("缂備焦鎹侀鎴︽晬?, content)
        self.assertIn("閻犲洣鐒﹀畵渚€鏁?, content)
        self.assertIn("鐎点倝缂氶鍛存晬?, content)
        self.assertIn("system ok", content)
        self.assertEqual((body.get("usage") or {}).get("total_tokens"), 12)
        self.assertEqual(mocked_urlopen.call_count, 1)

    def test_ai_openai_compatible_recent_alert_reply_filters_by_message_device_id(self):
        response = self.client.post(
            "/v1/chat/completions",
            data=json.dumps(
                {
                    "model": "camera-system-ai",
                    "messages": [
                        {"role": "system", "content": "ignored"},
                        {"role": "user", "content": "闁活潿鍔嬬粩鎾矗閵夈劎妯堥柟顒冨吹缁?CAM-OWNER 闁哄牃鍋撻弶鈺傚灥閹诧紕鎷?},
                    ],
                }
            ),
            content_type="application/json",
            **self._ingest_headers(),
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        choice = (body.get("choices") or [])[0]
        content = (choice.get("message") or {}).get("content") or ""
        self.assertIn("OwnerCam", content)
        self.assertNotIn("OtherCam", content)

    @patch("api.views._alerts_realtime_refresh_once")
    def test_ai_openai_compatible_live_counts_reply_for_cam001(self, mocked_refresh):
        Device.objects.create(
            name="RealtimeCam001",
            device_id="CAM-001",
            region=self.region,
            police_type=self.police,
            created_by=self.owner,
            stream_url="http://127.0.0.1/cam001",
            latitude=31.2,
            longitude=121.4,
        )
        mocked_refresh.return_value = (
            {
                "updated_at": timezone.now().isoformat(),
                "device_id": "CAM-001",
                "vehicle_count": 7,
                "person_count": 5,
                "fire_count": 0,
                "smoke_count": 1,
                "fire_smoke_count": 1,
                "total_count": 13,
                "detections": [],
                "ok": True,
                "source": "realtime_refresh",
            },
            "",
        )

        response = self.client.post(
            "/v1/chat/completions",
            data=json.dumps(
                {
                    "model": "camera-system-ai",
                    "messages": [
                        {"role": "system", "content": "ignored"},
                        {"role": "user", "content": "CAM-001 live status: person count, vehicle count, fire count, smoke count"},
                    ],
                }
            ),
            content_type="application/json",
            **self._ingest_headers(),
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body.get("object"), "chat.completion")
        choice = (body.get("choices") or [])[0]
        content = str((choice.get("message") or {}).get("content") or "")
        self.assertIn("CAM-001", content)
        self.assertIn("person_count=5", content)
        self.assertIn("vehicle_count=7", content)
        self.assertIn("smoke_count=1", content)
        mocked_refresh.assert_called_with("CAM-001")


    def test_ai_openai_compatible_recent_alert_reply_uses_scope_specific_fields(self):
        cam2 = Device.objects.create(
            name="閺夌儑绠掔欢鐘裁圭€ｎ厾妲?,
            device_id="CAM-002",
            region=self.region,
            police_type=self.police,
            created_by=self.owner,
            stream_url="http://127.0.0.1/cam2",
            latitude=31.2,
            longitude=121.4,
        )
        cam3 = Device.objects.create(
            name="闁绘粠鍨伴。銊ッ圭€ｎ厾妲?,
            device_id="CAM-003",
            region=self.region,
            police_type=self.police,
            created_by=self.owner,
            stream_url="http://127.0.0.1/cam3",
            latitude=30.1,
            longitude=120.1,
        )
        cam4 = Device.objects.create(
            name="濞存粌鎼幉鍐裁圭€ｎ厾妲?,
            device_id="CAM-004",
            region=self.region,
            police_type=self.police,
            created_by=self.owner,
            stream_url="http://127.0.0.1/cam4",
            latitude=39.9,
            longitude=116.4,
        )
        Event.objects.create(
            device=cam2,
            event_type="flow",
            level=2,
            object_label="lane-flow",
            extra={"vehicle_count": 12},
        )
        Event.objects.create(
            device=cam2,
            event_type="plate",
            level=1,
            object_label="婵炲瓨顭荤捄鐤汥017",
        )
        Event.objects.create(
            device=cam3,
            event_type="smoke",
            level=2,
            object_label="smoke",
        )
        Event.objects.create(
            device=cam4,
            event_type="fall",
            level=3,
            object_label="person",
            extra={"person_count": 7},
        )

        def _ask(question: str) -> str:
            response = self.client.post(
                "/v1/chat/completions",
                data=json.dumps(
                    {
                        "model": "camera-system-ai",
                        "messages": [
                            {"role": "system", "content": "ignored"},
                            {"role": "user", "content": question},
                        ],
                    }
                ),
                content_type="application/json",
                **self._ingest_headers(),
            )
            self.assertEqual(response.status_code, 200)
            body = response.json()
            choice = (body.get("choices") or [])[0]
            return str((choice.get("message") or {}).get("content") or "")

        cam2_text = _ask("CAM-002闁哄牃鍋撻弶鈺傚灥閹诧紕鎷?)
        self.assertIn("閺夌儑绠掔欢鐘裁圭€ｎ厾妲?, cam2_text)
        self.assertIn("闁告稑锕ㄩ鐔虹驳婢跺矂鐛?, cam2_text)
        self.assertIn("閻犱警鍨拌ぐ娑欐姜閿旂晫銈﹂梺?, cam2_text)

        cam3_text = _ask("CAM-003闁哄牃鍋撻弶鈺傚灥閹诧紕鎷?)
        self.assertIn("闁绘粠鍨伴。銊ッ圭€ｎ厾妲?, cam3_text)
        self.assertIn("濡炲閰ｅ▍鎾剁驳婢跺矂鐛?, cam3_text)
        self.assertIn("闁绘垹鍠栧ù妯何涢埀顒€霉?, cam3_text)

        cam4_text = _ask("CAM-004闁哄牃鍋撻弶鈺傚灥閹诧紕鎷?)
        self.assertIn("濞存粌鎼幉鍐裁圭€ｎ厾妲?, cam4_text)
        self.assertIn("闁告稑锕ㄩ鐔虹驳婢跺矂鐛?, cam4_text)
        self.assertIn("闁汇垹顭峰浼村箑鐠佽櫕鐪介柡?, cam4_text)
        self.assertIn("闁硅姤鏌ㄩ埀顒佸笩椤掔喖宕?, cam4_text)

        self.assertNotEqual(cam2_text, cam3_text)
        self.assertNotEqual(cam3_text, cam4_text)

    @override_settings(
        AI_PROXY_OPENAI_API_KEY="sk-test",
        AI_PROXY_OPENAI_MODEL="gpt-4.1-mini",
        AI_PROXY_OPENAI_BASE_URL="https://api.openai.com/v1",
        AI_PROXY_MOCK_FALLBACK_ON_QUOTA=True,
    )
    @patch("api.ai_proxy.urlopen")
    def test_ai_chat_falls_back_to_mock_reply_when_quota_is_exhausted(self, mocked_urlopen):
        error_payload = {
            "error": {
                "message": "You exceeded your current quota, please check your plan and billing details.",
                "type": "insufficient_quota",
                "code": "insufficient_quota",
            }
        }
        mocked_urlopen.side_effect = HTTPError(
            "https://api.openai.com/v1/chat/completions",
            429,
            "Too Many Requests",
            hdrs=None,
            fp=io.BytesIO(json.dumps(error_payload).encode("utf-8")),
        )

        response = self.client.post(
            "/api/ai/chat/",
            data=json.dumps(
                {
                    "message": "閻犲洤鍢茶ぐ褔宕堕悙宸Щ闁挎稒淇虹换娑㈠箳閵夛箑鐏囬柛?,
                    "device_id": self.owner_device.device_id,
                }
            ),
            content_type="application/json",
            **self._ingest_headers(),
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body.get("ok"))
        self.assertEqual(body.get("reply"), "閺夆晝鍋炵敮鎾箣閹邦剙顫?)
        self.assertEqual(body.get("provider"), "mock")
        self.assertEqual(body.get("model"), "quota-fallback")
        self.assertTrue(bool(body.get("degraded")))
        self.assertEqual(body.get("fallback_reason"), "insufficient_quota")

    @override_settings(AI_PROXY_OPENAI_API_KEY="")
    def test_ai_chat_requires_backend_openai_key(self):
        response = self.client.post(
            "/api/ai/chat/",
            data=json.dumps({"message": "鐠囧嘲鍨庨弸?CAM-OWNER 瑜版挸澧犻悩鑸碘偓浣歌嫙閻劋绔撮崣銉ㄧ樈閹崵绮?}),
            content_type="application/json",
            **self._ingest_headers(),
        )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json().get("error"), "openai_not_configured")

    def test_event_report_returns_fusion_extra(self):
        with override_settings(CLIP_ENABLED=False):
            response = self.client.post(
                "/api/event/",
                data=json.dumps(
                    {
                        "device_id": self.owner_device.device_id,
                        "event_type": "entry",
                        "confidence": 0.81,
                        "object_label": "person#7",
                        "extra": {
                            "identity_id": "PID-000777",
                            "track_id": 7,
                            "fused_score": 0.91,
                            "score_breakdown": {
                                "motion_score": 0.85,
                                "appearance_score": 0.93,
                                "gait_score": 0.88,
                            },
                        },
                    }
                ),
                content_type="application/json",
                **self._ingest_headers(),
            )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        event_id = body.get("event_id")
        self.assertIsNotNone(event_id)
        self.assertIn("extra", body)
        self.assertEqual(body["extra"].get("identity_id"), "PID-000777")
        self.assertAlmostEqual(float(body["extra"].get("fused_score")), 0.91, places=2)

        event = Event.objects.get(id=event_id)
        self.assertIsInstance(event.extra, dict)
        self.assertEqual(event.extra.get("identity_id"), "PID-000777")
        self.assertAlmostEqual(float(event.extra.get("fused_score")), 0.91, places=2)

    def test_event_report_enriches_temporal_and_quality_extra(self):
        with override_settings(CLIP_ENABLED=False):
            warmup = self.client.post(
                "/api/event/",
                data=json.dumps(
                    {
                        "device_id": self.owner_device.device_id,
                        "event_type": "other",
                        "confidence": 0.55,
                        "object_label": "scene-a",
                        "snapshot_base64": self._snapshot_base64(color=(10, 10, 10)),
                    }
                ),
                content_type="application/json",
                **self._ingest_headers(),
            )
            self.assertEqual(warmup.status_code, 200)

            response = self.client.post(
                "/api/event/",
                data=json.dumps(
                    {
                        "device_id": self.owner_device.device_id,
                        "event_type": "other",
                        "confidence": 0.55,
                        "object_label": "scene-b",
                        "snapshot_base64": self._snapshot_base64(color=(245, 245, 245)),
                    }
                ),
                content_type="application/json",
                **self._ingest_headers(),
            )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        extra = body.get("extra") or {}
        self.assertIn("quality_issues", extra)
        self.assertIn("quality_issue_count", extra)
        self.assertIn("quality_metrics", extra)
        self.assertIn("temporal_anomaly", extra)
        self.assertIn("temporal_anomaly_score", extra)
        self.assertIn("fused_score", extra)
        self.assertIsInstance(extra.get("quality_issues"), list)
        self.assertGreaterEqual(len(extra.get("quality_issues") or []), 1)
        self.assertGreaterEqual(float(extra.get("fused_score") or 0.0), 0.0)
        self.assertLessEqual(float(extra.get("fused_score") or 0.0), 1.0)

        event = Event.objects.get(id=body.get("event_id"))
        self.assertIsInstance(event.extra, dict)
        self.assertIn("temporal_anomaly", event.extra)

    def test_event_report_keeps_existing_fused_score_when_temporal_enriched(self):
        with override_settings(CLIP_ENABLED=False):
            warmup = self.client.post(
                "/api/event/",
                data=json.dumps(
                    {
                        "device_id": self.owner_device.device_id,
                        "event_type": "entry",
                        "confidence": 0.61,
                        "object_label": "person#1",
                        "snapshot_base64": self._snapshot_base64(color=(20, 20, 20)),
                    }
                ),
                content_type="application/json",
                **self._ingest_headers(),
            )
            self.assertEqual(warmup.status_code, 200)

            response = self.client.post(
                "/api/event/",
                data=json.dumps(
                    {
                        "device_id": self.owner_device.device_id,
                        "event_type": "entry",
                        "confidence": 0.61,
                        "object_label": "person#1",
                        "snapshot_base64": self._snapshot_base64(color=(220, 220, 220)),
                        "extra": {"fused_score": 0.91, "identity_id": "PID-KEEP"},
                    }
                ),
                content_type="application/json",
                **self._ingest_headers(),
            )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        extra = body.get("extra") or {}
        self.assertAlmostEqual(float(extra.get("fused_score")), 0.91, places=2)
        self.assertIn("temporal_anomaly", extra)

    def test_event_report_upserts_person_track_feature(self):
        with override_settings(CLIP_ENABLED=False):
            response = self.client.post(
                "/api/event/",
                data=json.dumps(
                    {
                        "device_id": self.owner_device.device_id,
                        "event_type": "entry",
                        "confidence": 0.83,
                        "object_label": "person-reid-1",
                        "snapshot_base64": self._snapshot_base64(color=(110, 110, 110)),
                        "extra": {
                            "identity_id": "PID-REID-001",
                            "track_id": "trk-1",
                            "fused_score": 0.88,
                            "appearance_embedding": [0.9, 0.1, 0.2, 0.3],
                            "gait_embedding": [0.8, 0.2, 0.1, 0.4],
                            "face_embedding": [0.7, 0.1, 0.0, 0.2],
                        },
                    }
                ),
                content_type="application/json",
                **self._ingest_headers(),
            )
        self.assertEqual(response.status_code, 200)
        event_id = int(response.json().get("event_id") or 0)
        self.assertGreater(event_id, 0)

        feature = PersonTrackFeature.objects.filter(event_id=event_id).first()
        self.assertIsNotNone(feature)
        self.assertEqual(feature.identity_id, "PID-REID-001")
        self.assertEqual(feature.track_id, "trk-1")
        self.assertGreaterEqual(len(feature.appearance_embedding or []), 4)
        self.assertGreaterEqual(len(feature.gait_embedding or []), 4)
        self.assertGreaterEqual(len(feature.face_embedding or []), 4)
        self.assertAlmostEqual(float(feature.fused_score or 0.0), 0.88, places=2)

    def test_event_report_rule_engine_suppresses_and_escalates_anchor(self):
        cache.clear()
        WorkerConfig.objects.create(
            scope="platform",
            payload={
                "event_rule_enabled": True,
                "event_rule_suppress_enabled": True,
                "event_rule_window_seconds": 300,
                "event_rule_escalate_enabled": True,
                "event_rule_escalate_threshold": 2,
                "event_rule_max_level": 3,
                "event_rule_use_identity": True,
                "event_rule_event_types": ["crowd"],
            },
        )

        with override_settings(CLIP_ENABLED=False):
            first = self.client.post(
                "/api/event/",
                data=json.dumps(
                    {
                        "device_id": self.owner_device.device_id,
                        "event_type": "crowd",
                        "confidence": 0.72,
                        "object_label": "crowd-zone-a",
                        "extra": {"identity_id": "PID-RULE-01"},
                    }
                ),
                content_type="application/json",
                **self._ingest_headers(),
            )
            second = self.client.post(
                "/api/event/",
                data=json.dumps(
                    {
                        "device_id": self.owner_device.device_id,
                        "event_type": "crowd",
                        "confidence": 0.74,
                        "object_label": "crowd-zone-a",
                        "extra": {"identity_id": "PID-RULE-01"},
                    }
                ),
                content_type="application/json",
                **self._ingest_headers(),
            )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        first_payload = first.json()
        second_payload = second.json()
        first_event_id = int(first_payload.get("event_id") or 0)
        self.assertGreater(first_event_id, 0)
        self.assertFalse(bool(first_payload.get("suppressed")))
        self.assertTrue(bool(second_payload.get("suppressed")))
        self.assertEqual(int(second_payload.get("event_id") or 0), first_event_id)
        self.assertGreater(int(second_payload.get("suppressed_event_id") or 0), 0)
        rule = second_payload.get("rule_engine") or {}
        self.assertEqual(rule.get("reason"), "within_window")
        self.assertEqual(int(rule.get("repeat_count") or 0), 2)
        self.assertTrue(bool(rule.get("escalated")))

        first_event = Event.objects.get(id=first_event_id)
        self.assertEqual(first_event.level, 3)
        extra = first_event.extra if isinstance(first_event.extra, dict) else {}
        self.assertIn("rule_engine", extra)
        remaining = Event.objects.filter(
            device=self.owner_device,
            event_type="crowd",
            object_label="crowd-zone-a",
        ).count()
        self.assertEqual(remaining, 1)

    def test_personnel_reid_search_returns_cross_device_candidates(self):
        now = timezone.now()
        source_event = Event.objects.create(
            device=self.owner_device,
            event_type="entry",
            level=2,
            object_label="source-person",
            extra={
                "identity_id": "PID-REID-SEARCH",
                "appearance_embedding": [1.0, 0.0, 0.0, 0.0],
                "gait_embedding": [0.9, 0.1, 0.0, 0.0],
                "face_embedding": [0.95, 0.05, 0.0, 0.0],
            },
        )
        PersonTrackFeature.objects.create(
            device=self.owner_device,
            event=source_event,
            identity_id="PID-REID-SEARCH",
            track_id="src-1",
            appearance_embedding=[1.0, 0.0, 0.0, 0.0],
            gait_embedding=[0.9, 0.1, 0.0, 0.0],
            face_embedding=[0.95, 0.05, 0.0, 0.0],
            occurred_at=now,
        )
        PersonTrackFeature.objects.create(
            device=self.owner_device,
            identity_id="PID-SAME-DEVICE",
            track_id="same-1",
            appearance_embedding=[0.99, 0.01, 0.0, 0.0],
            gait_embedding=[0.9, 0.1, 0.0, 0.0],
            face_embedding=[0.95, 0.05, 0.0, 0.0],
            occurred_at=now,
        )
        target_event = Event.objects.create(
            device=self.other_device,
            event_type="entry",
            level=2,
            object_label="target-person",
            extra={"identity_id": "PID-REID-TARGET"},
        )
        PersonTrackFeature.objects.create(
            device=self.other_device,
            event=target_event,
            identity_id="PID-REID-TARGET",
            track_id="tgt-1",
            appearance_embedding=[0.98, 0.02, 0.0, 0.0],
            gait_embedding=[0.88, 0.12, 0.0, 0.0],
            face_embedding=[0.91, 0.09, 0.0, 0.0],
            occurred_at=now,
        )

        denied = self.client.get("/api/personnel/reid/search/?event_id=99999")
        self.assertEqual(denied.status_code, 302)

        self.client.force_login(self.admin)
        response = self.client.get(
            f"/api/personnel/reid/search/?event_id={source_event.id}&window=7d&min_score=0.40&limit=10"
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        query = payload.get("query") or {}
        self.assertEqual(query.get("event_id"), source_event.id)
        self.assertTrue(bool(query.get("has_embedding")))
        items = payload.get("items") or []
        self.assertTrue(items)
        self.assertTrue(any(item.get("device_id") == self.other_device.device_id for item in items))
        self.assertTrue(all(item.get("device_id") != self.owner_device.device_id for item in items))

    def test_event_report_emits_quality_alert_event_with_cooldown(self):
        cache.clear()
        WorkerConfig.objects.create(
            scope="platform",
            payload={
                "quality_alert_enabled": True,
                "quality_alert_min_issues": 1,
                "quality_alert_cooldown_seconds": 600,
            },
        )
        with override_settings(CLIP_ENABLED=False):
            response_1 = self.client.post(
                "/api/event/",
                data=json.dumps(
                    {
                        "device_id": self.owner_device.device_id,
                        "event_type": "other",
                        "confidence": 0.51,
                        "object_label": "quality-check-1",
                        "snapshot_base64": self._snapshot_base64(color=(255, 255, 255)),
                    }
                ),
                content_type="application/json",
                **self._ingest_headers(),
            )
            response_2 = self.client.post(
                "/api/event/",
                data=json.dumps(
                    {
                        "device_id": self.owner_device.device_id,
                        "event_type": "other",
                        "confidence": 0.52,
                        "object_label": "quality-check-2",
                        "snapshot_base64": self._snapshot_base64(color=(255, 255, 255)),
                    }
                ),
                content_type="application/json",
                **self._ingest_headers(),
            )
        self.assertEqual(response_1.status_code, 200)
        self.assertEqual(response_2.status_code, 200)

        alerts = Event.objects.filter(
            device=self.owner_device,
            event_type="other",
            extra__quality_alert=True,
        ).order_by("id")
        self.assertGreaterEqual(alerts.count(), 1)
        first_extra = alerts.first().extra if isinstance(alerts.first().extra, dict) else {}
        self.assertEqual(first_extra.get("quality_source"), "event_report")
        self.assertTrue(str(first_extra.get("quality_issue") or "").strip())

        source_event = Event.objects.get(id=response_1.json().get("event_id"))
        source_extra = source_event.extra if isinstance(source_event.extra, dict) else {}
        self.assertGreaterEqual(int(source_extra.get("quality_alert_emitted_count") or 0), 1)

        # Cooldown dedupe: second report should not add same-issue alerts again.
        issue_types = {
            str((item.extra or {}).get("quality_issue"))
            for item in alerts
            if isinstance(item.extra, dict)
        }
        self.assertEqual(alerts.count(), len(issue_types))

    def test_quality_runtime_endpoint_filters_items(self):
        source_event = Event.objects.create(
            device=self.owner_device,
            event_type="other",
            level=2,
            object_label="quality-source",
            extra={
                "vision_quality": 41.2,
                "quality_issues": ["blur", "contrast_low"],
                "quality_issue_count": 2,
            },
        )
        _ = source_event
        Event.objects.create(
            device=self.owner_device,
            event_type="other",
            level=2,
            object_label="quality-alert",
            extra={
                "quality_alert": True,
                "quality_issue": "blur",
                "quality_source": "event_report",
            },
        )

        denied = self.client.get("/api/quality/runtime/")
        self.assertEqual(denied.status_code, 302)

        self.client.force_login(self.owner)
        response = self.client.get("/api/quality/runtime/?window=24h&limit=20")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertGreaterEqual(int((payload.get("summary") or {}).get("total") or 0), 2)
        self.assertIn("issues", payload.get("summary") or {})
        self.assertEqual(payload.get("trend_granularity"), "hour")
        trend_points = payload.get("trend_points") or []
        self.assertEqual(len(trend_points), 24)
        self.assertTrue(any(int(item.get("count") or 0) >= 1 for item in trend_points))
        self.assertTrue(all("label" in item for item in trend_points))

        only_alert = self.client.get("/api/quality/runtime/?window=24h&quality_alert_only=1")
        self.assertEqual(only_alert.status_code, 200)
        items = only_alert.json().get("items", [])
        self.assertTrue(items)
        self.assertTrue(all(bool(item.get("quality_alert")) for item in items))

    def test_quality_runtime_export_csv(self):
        Event.objects.create(
            device=self.owner_device,
            event_type="other",
            level=2,
            object_label="quality-source",
            extra={
                "vision_quality": 53.2,
                "quality_issues": ["blur", "contrast_low"],
                "quality_issue_count": 2,
            },
        )
        Event.objects.create(
            device=self.owner_device,
            event_type="other",
            level=2,
            object_label="quality-alert",
            extra={
                "quality_alert": True,
                "quality_issue": "blur",
                "quality_source": "event_report",
            },
        )

        denied = self.client.get("/api/quality/runtime/export/")
        self.assertEqual(denied.status_code, 302)

        self.client.force_login(self.owner)
        response = self.client.get(
            "/api/quality/runtime/export/?window=24h&quality_alert_only=1&limit=200"
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/csv", response.get("Content-Type", ""))
        rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
        self.assertGreaterEqual(len(rows), 2)
        header = rows[0]
        self.assertIn("quality_alert", header)
        self.assertIn("quality_issue", header)
        data = rows[1]
        self.assertEqual(data[header.index("quality_alert")], "1")
        self.assertEqual(data[header.index("quality_issue")], "blur")

    @override_settings(
        CLIP_ENABLED=False,
        INGEST_REQUIRE_AUTH=True,
        INGEST_ALLOW_SESSION_AUTH=False,
        INGEST_SIGNING_SECRET="sig-secret",
        INGEST_REQUIRE_SIGNATURE=True,
        EVENT_INGEST_TOKENS="event-sig-token",
    )
    def test_event_report_accepts_valid_signature(self):
        cache.clear()
        payload = {
            "device_id": self.owner_device.device_id,
            "event_type": "entry",
            "level": 2,
            "object_label": "signed-event",
        }
        body, headers = self._build_ingest_signed_request(
            path="/api/event/",
            payload=payload,
            channel="event",
            token="event-sig-token",
            secret="sig-secret",
            nonce="event-nonce-1",
            timestamp=int(timezone.now().timestamp()),
        )
        response = self.client.post(
            "/api/event/",
            data=body,
            content_type="application/json",
            **headers,
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json().get("ok"))
        self.assertEqual(response.json().get("auth_mode"), "token")
        self.assertTrue(response.json().get("event_id"))

    def test_temperature_ingest_and_latest(self):
        EnvConfig.objects.create(
            fire_conf=0.6,
            smoke_conf=0.6,
            temp_threshold_c=30.0,
            temp_enabled=True,
        )
        response = self.client.post(
            "/api/temperature/ingest/",
            data=json.dumps(
                {
                    "device_id": self.owner_device.device_id,
                    "temperature_c": 38.5,
                    "source": "api",
                    "extra": {"sensor_id": "tmp-1"},
                }
            ),
            content_type="application/json",
            **self._ingest_headers(),
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload.get("ok"))
        self.assertTrue(payload.get("exceeded"))
        self.assertIsNotNone(payload.get("event_id"))
        self.assertEqual(
            TemperatureReading.objects.filter(camera_device_id=self.owner_device.device_id).count(),
            1,
        )

        latest = self.client.get(f"/api/temperature/latest/?device_id={self.owner_device.device_id}")
        self.assertEqual(latest.status_code, 200)
        latest_items = latest.json().get("items", [])
        self.assertTrue(latest_items)
        self.assertEqual(latest_items[0]["device_id"], self.owner_device.device_id)

    @override_settings(
        INGEST_REQUIRE_AUTH=True,
        INGEST_ALLOW_SESSION_AUTH=False,
        INGEST_SIGNING_SECRET="sig-secret",
        INGEST_REQUIRE_SIGNATURE=True,
        TEMP_INGEST_TOKENS="temp-sig-token",
    )
    def test_temperature_ingest_requires_token_and_signature_in_strict_mode(self):
        payload = {
            "device_id": self.owner_device.device_id,
            "temperature_c": 36.8,
            "source": "api",
        }
        no_token_resp = self.client.post(
            "/api/temperature/ingest/",
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(no_token_resp.status_code, 401)
        self.assertEqual(no_token_resp.json().get("error"), "auth_required")

        token_only_resp = self.client.post(
            "/api/temperature/ingest/",
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_X_API_TOKEN="temp-sig-token",
        )
        self.assertEqual(token_only_resp.status_code, 401)
        self.assertEqual(token_only_resp.json().get("error"), "invalid_signature")

        signed_body, signed_headers = self._build_ingest_signed_request(
            path="/api/temperature/ingest/",
            payload=payload,
            channel="temperature",
            token="temp-sig-token",
            secret="sig-secret",
            nonce="temp-nonce-1",
            timestamp=int(timezone.now().timestamp()),
        )
        signed_resp = self.client.post(
            "/api/temperature/ingest/",
            data=signed_body,
            content_type="application/json",
            **signed_headers,
        )
        self.assertEqual(signed_resp.status_code, 200)
        self.assertEqual(signed_resp.json().get("auth_mode"), "token")

    def test_gis_event_distribution_requires_login_and_returns_counts(self):
        response = self.client.get("/api/gis/event-distribution/?window=24h")
        self.assertEqual(response.status_code, 401)

        Event.objects.create(device=self.owner_device, event_type="fire", level=3)
        Event.objects.create(device=self.owner_device, event_type="smoke", level=2)

        self.client.force_login(self.owner)
        response = self.client.get("/api/gis/event-distribution/?scope=environment&window=24h")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertGreaterEqual(payload.get("total_events", 0), 2)
        items = payload.get("items", [])
        self.assertTrue(items)
        owner_item = next((item for item in items if item.get("device_id") == self.owner_device.device_id), None)
        self.assertIsNotNone(owner_item)
        self.assertGreaterEqual(owner_item.get("event_count", 0), 2)

    def test_gis_event_distribution_status_filter_uses_computed_status(self):
        self.owner_device.status = "online"
        self.owner_device.last_seen = timezone.now() - timezone.timedelta(minutes=5)
        self.owner_device.save(update_fields=["status", "last_seen", "updated_at"])
        Event.objects.create(device=self.owner_device, event_type="temperature", level=2)

        self.client.force_login(self.owner)

        online_resp = self.client.get(
            "/api/gis/event-distribution/?window=24h&scope=environment&event_type=temperature&status=online"
        )
        self.assertEqual(online_resp.status_code, 200)
        self.assertEqual(online_resp.json().get("total_events", 0), 0)

        offline_resp = self.client.get(
            "/api/gis/event-distribution/?window=24h&scope=environment&event_type=temperature&status=offline"
        )
        self.assertEqual(offline_resp.status_code, 200)
        offline_payload = offline_resp.json()
        self.assertGreaterEqual(offline_payload.get("total_events", 0), 1)
        item = next(
            (
                row
                for row in offline_payload.get("items", [])
                if row.get("device_id") == self.owner_device.device_id
            ),
            None,
        )
        self.assertIsNotNone(item)
        self.assertEqual(item.get("status"), "offline")
        self.assertEqual(item.get("status_raw"), "online")

    def test_gis_event_distribution_rejects_invalid_time_range(self):
        self.client.force_login(self.owner)
        response = self.client.get(
            "/api/gis/event-distribution/?start=2026-02-20&end=2026-02-19&window=24h"
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json().get("error"), "invalid_range")

    def test_feedback_stats_returns_recommendation(self):
        response = self.client.get("/api/feedback/stats/?scope=traffic&window=24h")
        self.assertEqual(response.status_code, 401)

        for i in range(6):
            Event.objects.create(
                device=self.owner_device,
                event_type="plate",
                level=2,
                confidence=0.82,
                acknowledged=True,
                is_false_alarm=i < 4,
            )

        self.client.force_login(self.owner)
        response = self.client.get("/api/feedback/stats/?scope=traffic&window=24h&min_count=3")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertGreaterEqual(payload.get("recommendation_count", 0), 1)
        plate_item = next(
            (item for item in payload.get("items", []) if item.get("event_type") == "plate"),
            None,
        )
        self.assertIsNotNone(plate_item)
        rec = plate_item.get("recommendation") or {}
        self.assertEqual(rec.get("scope"), "traffic")
        self.assertEqual(rec.get("key"), "plate_conf")
        self.assertGreater(rec.get("suggested_value", 0), rec.get("current_value", 0))

    def test_feedback_stats_get_works_with_csrf_checks_enabled(self):
        for i in range(6):
            Event.objects.create(
                device=self.owner_device,
                event_type="plate",
                level=2,
                confidence=0.82,
                acknowledged=True,
                is_false_alarm=i < 3,
            )

        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.owner)
        response = csrf_client.get("/api/feedback/stats/?scope=traffic&window=24h&min_count=3")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload.get("scope"), "traffic")
        self.assertIn("items", payload)

    def test_apply_feedback_updates_worker_and_env_config(self):
        for i in range(6):
            Event.objects.create(
                device=self.owner_device,
                event_type="plate",
                level=2,
                confidence=0.81,
                acknowledged=True,
                is_false_alarm=i < 4,
            )
        for i in range(6):
            Event.objects.create(
                device=self.owner_device,
                event_type="fire",
                level=3,
                confidence=0.78,
                acknowledged=True,
                is_false_alarm=i < 3,
            )

        self.client.force_login(self.owner)
        response = self.client.post(
            "/api/worker-config/apply-feedback/",
            data=json.dumps({"scope": "all", "window": "24h", "min_count": 3}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)

        self.client.force_login(self.admin)
        response = self.client.post(
            "/api/worker-config/apply-feedback/",
            data=json.dumps({"scope": "all", "window": "24h", "min_count": 3}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body.get("ok"))
        self.assertGreaterEqual(body.get("applied_count", 0), 2)

        traffic_cfg = WorkerConfig.objects.get(scope="traffic")
        traffic_payload = traffic_cfg.payload if isinstance(traffic_cfg.payload, dict) else {}
        self.assertIn("plate_conf", traffic_payload)
        self.assertGreater(float(traffic_payload["plate_conf"]), 0.35)

        env_cfg = EnvConfig.objects.first()
        self.assertIsNotNone(env_cfg)
        self.assertGreater(float(env_cfg.fire_conf), 0.6)

    def test_apply_feedback_requires_csrf_after_hardening(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.admin)
        payload = {"scope": "all", "window": "24h", "min_count": 3}
        denied = csrf_client.post(
            "/api/worker-config/apply-feedback/",
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(denied.status_code, 403)

        csrf_token = "l1k2j3h4g5f6d7s8a9q0w1e2r3t4y5u6"
        csrf_client.cookies["csrftoken"] = csrf_token
        allowed = csrf_client.post(
            "/api/worker-config/apply-feedback/",
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(allowed.status_code, 200)
        self.assertTrue(bool(allowed.json().get("ok")))

    def test_gis_location_search_requires_login(self):
        response = self.client.get("/api/gis/location-search/?q=jiangxi")
        self.assertEqual(response.status_code, 401)

    @override_settings(AMAP_WEB_KEY="test-amap-web-key", AMAP_KEY="YOUR_AMAP_KEY")
    def test_gis_location_search_returns_national_results_and_uses_cache(self):
        cache.clear()
        self.client.force_login(self.owner)

        tips_payload = {
            "status": "1",
            "tips": [
                {
                    "name": "Jiangxi Province",
                    "district": "",
                    "address": "admin",
                    "location": "115.892151,28.676493",
                },
                {
                    "name": "Nanchang",
                    "district": "Jiangxi Province",
                    "address": "admin",
                    "location": "115.857963,28.682892",
                },
            ],
        }
        place_payload = {
            "status": "1",
            "pois": [
                {
                    "name": "Jiangxi Provincial Government",
                    "pname": "Jiangxi Province",
                    "cityname": "Nanchang",
                    "adname": "Honggutan",
                    "address": "Hongguzhong Road",
                    "location": "115.858198,28.682942",
                }
            ],
        }
        district_payload = {
            "status": "1",
            "districts": [
                {
                    "name": "Jiangxi Province",
                    "province": "Jiangxi Province",
                    "city": "",
                    "level": "province",
                    "center": "115.892151,28.676493",
                },
                {
                    "name": "Nanchang",
                    "province": "Jiangxi Province",
                    "city": "Nanchang",
                    "level": "city",
                    "center": "115.857963,28.682892",
                },
            ],
        }
        geocode_payload = {
            "status": "1",
            "geocodes": [
                {
                    "formatted_address": "Nanchang, Jiangxi",
                    "province": "Jiangxi Province",
                    "city": "Nanchang",
                    "district": "Donghu",
                    "location": "115.857963,28.682892",
                }
            ],
        }

        def fake_urlopen(req, timeout=0):
            url = getattr(req, "full_url", str(req))
            if "/v3/assistant/inputtips" in url:
                payload = tips_payload
            elif "/v3/place/text" in url:
                payload = place_payload
            elif "/v3/config/district" in url:
                payload = district_payload
            elif "/v3/geocode/geo" in url:
                payload = geocode_payload
            else:
                payload = {"status": "0", "info": "unknown_path"}

            mocked_resp = MagicMock()
            mocked_resp.read.return_value = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            mocked_cm = MagicMock()
            mocked_cm.__enter__.return_value = mocked_resp
            mocked_cm.__exit__.return_value = False
            return mocked_cm

        with patch("api.views.urlopen", side_effect=fake_urlopen) as mocked_urlopen:
            response = self.client.get("/api/gis/location-search/?q=jiangxi&limit=10")
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertEqual(body.get("provider"), "amap_webservice")
            debug = body.get("debug") or {}
            self.assertIn("amap_js_key_masked", debug)
            self.assertIn("amap_web_key_masked", debug)
            self.assertIn("last_error_code", debug)
            self.assertIn("latency_ms", debug)
            items = body.get("items", [])
            self.assertTrue(items)
            names = [item.get("name") for item in items]
            self.assertIn("Jiangxi Province", names)
            self.assertIn("Nanchang", names)
            first_with_location = next((item for item in items if item.get("location")), None)
            self.assertIsNotNone(first_with_location)
            self.assertIn("lng", first_with_location.get("location"))
            self.assertIn("lat", first_with_location.get("location"))

            calls_after_first = mocked_urlopen.call_count
            cached_response = self.client.get("/api/gis/location-search/?q=jiangxi&limit=10")
            self.assertEqual(cached_response.status_code, 200)
            cached_debug = (cached_response.json() or {}).get("debug") or {}
            self.assertTrue(cached_debug.get("cached"))
            self.assertEqual(mocked_urlopen.call_count, calls_after_first)

    @override_settings(AMAP_WEB_KEY="test-amap-web-key", AMAP_KEY="YOUR_AMAP_KEY")
    def test_gis_location_search_supports_paging_and_has_more(self):
        cache.clear()
        self.client.force_login(self.owner)

        def fake_urlopen(req, timeout=0):
            url = getattr(req, "full_url", str(req))
            parsed = urlparse(url)
            query = parse_qs(parsed.query)
            path = parsed.path

            if "/v3/assistant/inputtips" in path:
                payload = {
                    "status": "1",
                    "tips": [
                        {
                            "name": "婵湱鍠曢妶鍧楁儑?,
                            "district": "",
                            "address": "闁活亙鑳舵鍥╂偘鐏炵偓鏉洪柛?,
                            "location": "115.892151,28.676493",
                        }
                    ],
                }
            elif "/v3/place/text" in path:
                page = int((query.get("page", ["1"])[0] or "1"))
                offset = int((query.get("offset", ["25"])[0] or "25"))
                start = (page - 1) * offset + 1
                pois = []
                for idx in range(start, start + offset):
                    pois.append(
                        {
                            "name": f"婵炴潙顑堥惁顖炲捶閹殿喖浠瘂idx}",
                            "pname": "婵湱鍠曢妶鍧楁儑?,
                            "cityname": "闁告顨嗗Σ宥囨暜?,
                            "adname": "濞戞挻绮嶇粻褰掑礌?,
                            "address": f"婵炴潙顑堥惁顖滄崉閻︿堪dx}闁?,
                            "location": f"{115.80 + idx * 0.001:.6f},{28.60 + idx * 0.001:.6f}",
                        }
                    )
                payload = {"status": "1", "count": "120", "pois": pois}
            elif "/v3/config/district" in path:
                payload = {"status": "1", "districts": []}
            elif "/v3/geocode/geo" in path:
                payload = {"status": "1", "geocodes": []}
            else:
                payload = {"status": "0", "info": "unknown_path"}

            mocked_resp = MagicMock()
            mocked_resp.read.return_value = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            mocked_cm = MagicMock()
            mocked_cm.__enter__.return_value = mocked_resp
            mocked_cm.__exit__.return_value = False
            return mocked_cm

        with patch("api.views.urlopen", side_effect=fake_urlopen) as mocked_urlopen:
            first = self.client.get("/api/gis/location-search/?q=jiangxi&limit=25&page=1")
            self.assertEqual(first.status_code, 200)
            first_body = first.json()
            self.assertEqual(first_body.get("page"), 1)
            self.assertEqual(first_body.get("limit"), 25)
            self.assertTrue(first_body.get("has_more"))
            self.assertLessEqual(len(first_body.get("items", [])), 25)
            first_names = [row.get("name") for row in first_body.get("items", [])]
            self.assertIn("婵湱鍠曢妶鍧楁儑?, first_names)

            second = self.client.get("/api/gis/location-search/?q=jiangxi&limit=25&page=2")
            self.assertEqual(second.status_code, 200)
            second_body = second.json()
            self.assertEqual(second_body.get("page"), 2)
            self.assertEqual(second_body.get("limit"), 25)
            self.assertTrue(second_body.get("has_more"))
            self.assertLessEqual(len(second_body.get("items", [])), 25)
            second_names = [row.get("name") for row in second_body.get("items", [])]
            self.assertNotIn("婵湱鍠曢妶鍧楁儑?, second_names)
            self.assertIn("婵炴潙顑堥惁顖炲捶閹殿喖浠?6", second_names)

            called_urls = [
                getattr(call_obj.args[0], "full_url", str(call_obj.args[0]))
                for call_obj in mocked_urlopen.call_args_list
            ]
            self.assertTrue(
                any("/v3/place/text" in url and "page=2" in url for url in called_urls)
            )

    def test_gis_search_diagnose_requires_login(self):
        response = self.client.get("/api/gis/search-diagnose/")
        self.assertEqual(response.status_code, 401)

    @override_settings(AMAP_WEB_KEY="test-amap-web-key", AMAP_KEY="YOUR_AMAP_KEY")
    def test_gis_search_diagnose_returns_ip_and_error_code(self):
        self.client.force_login(self.owner)

        def fake_urlopen(req, timeout=0):
            url = getattr(req, "full_url", str(req))
            if "api.ipify.org" in url:
                payload = {"ip": "131.143.239.50"}
            elif "/v3/config/district" in url:
                payload = {"status": "0", "info": "INVALID_USER_IP", "infocode": "10005"}
            else:
                payload = {"status": "0", "info": "unknown_path"}
            mocked_resp = MagicMock()
            mocked_resp.read.return_value = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            mocked_cm = MagicMock()
            mocked_cm.__enter__.return_value = mocked_resp
            mocked_cm.__exit__.return_value = False
            return mocked_cm

        with patch("api.views.urlopen", side_effect=fake_urlopen):
            response = self.client.get("/api/gis/search-diagnose/")
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertFalse(bool(body.get("ok")))
            self.assertEqual(body.get("public_ip"), "131.143.239.50")
            self.assertEqual(body.get("error_code"), "10005")
            self.assertIn("131.143.239.50", str(body.get("message") or ""))

    @override_settings(AMAP_WEB_KEY="test-amap-web-key", AMAP_KEY="YOUR_AMAP_KEY")
    def test_gis_location_search_falls_back_to_offline_index_when_ip_blocked(self):
        cache.clear()
        self.client.force_login(self.owner)

        def fake_urlopen(req, timeout=0):
            url = getattr(req, "full_url", str(req))
            if "/v3/place/text" in url:
                payload = {"status": "0", "info": "INVALID_USER_IP", "infocode": "10005"}
            elif "/v3/assistant/inputtips" in url:
                payload = {"status": "0", "info": "INVALID_USER_IP", "infocode": "10005"}
            elif "/v3/config/district" in url:
                payload = {"status": "0", "info": "INVALID_USER_IP", "infocode": "10005"}
            elif "/v3/geocode/geo" in url:
                payload = {"status": "0", "info": "INVALID_USER_IP", "infocode": "10005"}
            else:
                payload = {"status": "0", "info": "unknown_path"}
            mocked_resp = MagicMock()
            mocked_resp.read.return_value = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            mocked_cm = MagicMock()
            mocked_cm.__enter__.return_value = mocked_resp
            mocked_cm.__exit__.return_value = False
            return mocked_cm

        offline_rows = [
            {
                "name": "闁告顨婇埀顒佽壘缁?,
                "district": "婵湱鍠曠€氬啴鎯?,
                "address": "閻炴稑鏈弬鍌炲礌?city)",
                "location": None,
                "source": "offline_admin",
                "adcode": "320600",
                "level": "city",
            }
        ]

        with patch("api.views.urlopen", side_effect=fake_urlopen):
            with patch("api.views._offline_admin_search_rows", return_value=[
                {**offline_rows[0], "_token": "闁告顨婇埀顒佽壘缁旇泛效閻旇鐝掗柣顏冩祰椤㈡垿寮ㄩ崹顔奸殬(city)"}
            ]):
                response = self.client.get("/api/gis/location-search/?q=闁告顨婇埀?limit=10&page=1")
                self.assertEqual(response.status_code, 200)
                body = response.json()
                self.assertEqual(body.get("provider"), "amap_webservice+offline_admin")
                self.assertEqual(body.get("fallback"), "offline_admin_index")
                items = body.get("items", [])
                self.assertTrue(items)
                self.assertEqual(items[0].get("name"), "闁告顨婇埀顒佽壘缁?)

    @override_settings(AMAP_WEB_KEY="test-amap-web-key", AMAP_KEY="YOUR_AMAP_KEY")
    def test_gis_location_search_offline_ranking_prefers_city_for_ambiguous_keyword(self):
        cache.clear()
        self.client.force_login(self.owner)

        def fake_urlopen(req, timeout=0):
            url = getattr(req, "full_url", str(req))
            if "/v3/place/text" in url:
                payload = {"status": "0", "info": "INVALID_USER_IP", "infocode": "10005"}
            elif "/v3/assistant/inputtips" in url:
                payload = {"status": "0", "info": "INVALID_USER_IP", "infocode": "10005"}
            elif "/v3/config/district" in url:
                payload = {"status": "0", "info": "INVALID_USER_IP", "infocode": "10005"}
            elif "/v3/geocode/geo" in url:
                payload = {"status": "0", "info": "INVALID_USER_IP", "infocode": "10005"}
            else:
                payload = {"status": "0", "info": "unknown_path"}
            mocked_resp = MagicMock()
            mocked_resp.read.return_value = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            mocked_cm = MagicMock()
            mocked_cm.__enter__.return_value = mocked_resp
            mocked_cm.__exit__.return_value = False
            return mocked_cm

        rows = [
            {
                "name": "\u5357\u4eac\u8857\u9053",
                "district": "\u5409\u6797\u7701\u5409\u6797\u5e02\u8239\u8425\u533a",
                "address": "\u884c\u653f\u533a(town)",
                "location": None,
                "source": "offline_admin",
                "adcode": "220204002",
                "level": "town",
                "_name_token": "\u5357\u4eac\u8857\u9053",
                "_district_token": "\u5409\u6797\u7701\u5409\u6797\u5e02\u8239\u8425\u533a",
                "_address_token": "\u884c\u653f\u533a(town)",
                "_token": "\u5357\u4eac\u8857\u9053\u5409\u6797\u7701\u5409\u6797\u5e02\u8239\u8425\u533a\u884c\u653f\u533a(town)",
            },
            {
                "name": "\u5357\u4eac\u5e02",
                "district": "\u6c5f\u82cf\u7701",
                "address": "\u884c\u653f\u533a(city)",
                "location": None,
                "source": "offline_admin",
                "adcode": "320100",
                "level": "city",
                "_name_token": "\u5357\u4eac\u5e02",
                "_district_token": "\u6c5f\u82cf\u7701",
                "_address_token": "\u884c\u653f\u533a(city)",
                "_token": "\u5357\u4eac\u5e02\u6c5f\u82cf\u7701\u884c\u653f\u533a(city)",
            },
            {
                "name": "\u5357\u4eac\u4e1c\u8def\u8857\u9053",
                "district": "\u4e0a\u6d77\u5e02\u5e02\u8f96\u533a\u9ec4\u6d66\u533a",
                "address": "\u884c\u653f\u533a(town)",
                "location": None,
                "source": "offline_admin",
                "adcode": "310101002",
                "level": "town",
                "_name_token": "\u5357\u4eac\u4e1c\u8def\u8857\u9053",
                "_district_token": "\u4e0a\u6d77\u5e02\u5e02\u8f96\u533a\u9ec4\u6d66\u533a",
                "_address_token": "\u884c\u653f\u533a(town)",
                "_token": "\u5357\u4eac\u4e1c\u8def\u8857\u9053\u4e0a\u6d77\u5e02\u5e02\u8f96\u533a\u9ec4\u6d66\u533a\u884c\u653f\u533a(town)",
            },
        ]

        with patch("api.views.urlopen", side_effect=fake_urlopen):
            with patch("api.views._offline_admin_search_rows", return_value=rows):
                response = self.client.get("/api/gis/location-search/?q=%E5%8D%97%E4%BA%AC&limit=10&page=1")
                self.assertEqual(response.status_code, 200)
                body = response.json()
                items = body.get("items", [])
                self.assertTrue(items)
                self.assertEqual(items[0].get("name"), "\u5357\u4eac\u5e02")
                self.assertEqual(items[0].get("level"), "city")

    def test_gis_location_center_resolves_by_adcode_via_datav(self):
        cache.clear()
        self.client.force_login(self.owner)

        def fake_urlopen(req, timeout=0):
            url = getattr(req, "full_url", str(req))
            if "geo.datav.aliyun.com/areas_v3/bound/360402.json" in url:
                payload = {
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "properties": {
                                "adcode": "360402",
                                "name": "婵犻潧鍊归柇顖炲礌?,
                                "center": "115.992811,29.671602",
                                "level": "district",
                            },
                            "geometry": {"type": "MultiPolygon", "coordinates": []},
                        }
                    ],
                }
                mocked_resp = MagicMock()
                mocked_resp.read.return_value = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                mocked_cm = MagicMock()
                mocked_cm.__enter__.return_value = mocked_resp
                mocked_cm.__exit__.return_value = False
                return mocked_cm
            raise HTTPError(url, 404, "not found", hdrs=None, fp=None)

        with patch("api.views.urlopen", side_effect=fake_urlopen):
            response = self.client.get("/api/gis/location-center/?adcode=360402090")
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertTrue(body.get("ok"))
            self.assertEqual(body.get("source"), "datav_adcode")
            location = body.get("location") or {}
            self.assertAlmostEqual(float(location.get("lng")), 115.992811, places=5)
            self.assertAlmostEqual(float(location.get("lat")), 29.671602, places=5)
            self.assertEqual(str(body.get("adcode")), "360402")

    def test_gis_location_center_geometry_returns_boundary_paths(self):
        cache.clear()
        self.client.force_login(self.owner)

        def fake_urlopen(req, timeout=0):
            url = getattr(req, "full_url", str(req))
            if "geo.datav.aliyun.com/areas_v3/bound/360402.json" in url:
                payload = {
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "properties": {
                                "adcode": "360402",
                                "name": "婵犻潧鍊归柇顖炲礌?,
                                "center": "115.992811,29.671602",
                                "level": "district",
                            },
                            "geometry": {
                                "type": "Polygon",
                                "coordinates": [
                                    [
                                        [115.982, 29.666],
                                        [116.002, 29.666],
                                        [116.002, 29.678],
                                        [115.982, 29.678],
                                        [115.982, 29.666],
                                    ]
                                ],
                            },
                        }
                    ],
                }
                mocked_resp = MagicMock()
                mocked_resp.read.return_value = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                mocked_cm = MagicMock()
                mocked_cm.__enter__.return_value = mocked_resp
                mocked_cm.__exit__.return_value = False
                return mocked_cm
            raise HTTPError(url, 404, "not found", hdrs=None, fp=None)

        with patch("api.views.urlopen", side_effect=fake_urlopen):
            response = self.client.get("/api/gis/location-center/?adcode=360402090&geometry=1")
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertTrue(body.get("ok"))
            paths = body.get("boundary_paths") or []
            self.assertTrue(paths)
            self.assertTrue(len(paths[0]) >= 4)
            self.assertEqual(str(body.get("boundary_adcode")), "360402")

    def test_gis_location_center_resolves_by_full_phrase_without_adcode(self):
        cache.clear()
        self.client.force_login(self.owner)

        rows = [
            {
                "name": "濞戞挸鍟撮崳宄帮耿閺嶎剦鏁庨梺?,
                "district": "婵湱鍠曢妶鍧楁儑娴ｉ鐦堟慨鍦枎缁旇泛鈹戦崒娑㈠仐闁?,
                "address": "閻炴稑鏈弬鍌炲礌?town)",
                "location": None,
                "source": "offline_admin",
                "adcode": "360402090",
                "level": "town",
                "_name_token": "濞戞挸鍟撮崳宄帮耿閺嶎剦鏁庨梺?,
                "_district_token": "婵湱鍠曢妶鍧楁儑娴ｉ鐦堟慨鍦枎缁旇泛鈹戦崒娑㈠仐闁?,
                "_address_token": "閻炴稑鏈弬鍌炲礌缁ㄥ朝wn",
                "_token": "濞戞挸鍟撮崳宄帮耿閺嶎剦鏁庨梺顒佹尰閻瑧鎲茬捄銊﹂槣濞戞梹绻冮惈娆戞暜閸屾稓闄勬繝褜浜滅亸顖滄偘鐏炵偓鏉洪柛鏍毆own",
            }
        ]

        def fake_urlopen(req, timeout=0):
            url = getattr(req, "full_url", str(req))
            if "geo.datav.aliyun.com/areas_v3/bound/360402.json" in url:
                payload = {
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "properties": {
                                "adcode": "360402",
                                "name": "婵犻潧鍊归柇顖炲礌?,
                                "center": "115.992811,29.671602",
                                "level": "district",
                            },
                            "geometry": {"type": "MultiPolygon", "coordinates": []},
                        }
                    ],
                }
                mocked_resp = MagicMock()
                mocked_resp.read.return_value = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                mocked_cm = MagicMock()
                mocked_cm.__enter__.return_value = mocked_resp
                mocked_cm.__exit__.return_value = False
                return mocked_cm
            raise HTTPError(url, 404, "not found", hdrs=None, fp=None)

        with patch("api.views.urlopen", side_effect=fake_urlopen):
            with patch("api.views._offline_admin_search_rows", return_value=rows):
                response = self.client.get(
                    "/api/gis/location-center/?q=%E6%B1%9F%E8%A5%BF%E7%9C%81%E4%B9%9D%E6%B1%9F%E5%B8%82%E6%BF%82%E6%BA%AA%E5%8C%BA%E4%B8%83%E9%87%8C%E6%B9%96%E8%A1%97%E9%81%93"
                )
                self.assertEqual(response.status_code, 200)
                body = response.json()
                self.assertTrue(body.get("ok"))
                self.assertEqual(body.get("source"), "datav_offline_index")
                location = body.get("location") or {}
                self.assertAlmostEqual(float(location.get("lng")), 115.992811, places=5)
                self.assertAlmostEqual(float(location.get("lat")), 29.671602, places=5)

    def test_gis_location_index_requires_login(self):
        response = self.client.get("/api/gis/location-index/")
        self.assertEqual(response.status_code, 401)

    def test_gis_location_index_refresh_requires_admin(self):
        self.client.force_login(self.owner)
        response = self.client.get("/api/gis/location-index/?refresh=1")
        self.assertEqual(response.status_code, 403)

    @override_settings(AMAP_WEB_KEY="test-amap-web-key", AMAP_KEY="YOUR_AMAP_KEY")
    def test_gis_location_index_refresh_builds_and_persists_file(self):
        cache.clear()
        with tempfile.TemporaryDirectory(prefix="gis_index_test_") as tmp_dir:
            index_path = Path(tmp_dir) / "china_admin_index.json"
            district_payload = {
                "status": "1",
                "districts": [
                    {
                        "name": "China",
                        "adcode": "100000",
                        "level": "country",
                        "center": "116.397428,39.90923",
                        "districtList": [
                            {
                                "name": "Jiangxi Province",
                                "adcode": "360000",
                                "level": "province",
                                "center": "115.892151,28.676493",
                                "districtList": [
                                    {
                                        "name": "Nanchang",
                                        "adcode": "360100",
                                        "level": "city",
                                        "center": "115.857963,28.682892",
                                        "districtList": [
                                            {
                                                "name": "Donghu District",
                                                "adcode": "360102",
                                                "level": "district",
                                                "center": "115.889675,28.698391",
                                                "districtList": [],
                                            }
                                        ],
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }

            def fake_urlopen(req, timeout=0):
                url = getattr(req, "full_url", str(req))
                if "/v3/config/district" in url:
                    payload = district_payload
                else:
                    payload = {"status": "0", "info": "unexpected_path"}
                mocked_resp = MagicMock()
                mocked_resp.read.return_value = json.dumps(payload).encode("utf-8")
                mocked_cm = MagicMock()
                mocked_cm.__enter__.return_value = mocked_resp
                mocked_cm.__exit__.return_value = False
                return mocked_cm

            self.client.force_login(self.admin)
            with override_settings(GIS_ADMIN_INDEX_PATH=str(index_path)):
                with patch("api.views.urlopen", side_effect=fake_urlopen) as mocked_urlopen:
                    response = self.client.get("/api/gis/location-index/?refresh=1")
                    self.assertEqual(response.status_code, 200)
                    body = response.json()
                    self.assertGreaterEqual(int(body.get("count") or 0), 3)
                    self.assertEqual(body.get("source"), "amap_build")
                    names = [item.get("name") for item in body.get("items", [])]
                    self.assertIn("Jiangxi Province", names)
                    self.assertIn("Nanchang", names)
                    self.assertIn("Donghu District", names)
                    self.assertTrue(index_path.exists())

                    calls_after_first = mocked_urlopen.call_count
                    response_cached = self.client.get("/api/gis/location-index/")
                    self.assertEqual(response_cached.status_code, 200)
                    self.assertEqual(mocked_urlopen.call_count, calls_after_first)
