from django.contrib.auth import get_user_model
import os
from pathlib import Path

from django.conf import settings
from django.core.cache import cache
from django.test import Client, TestCase

from core.models import Device, EnvConfig, Event, PoliceType, Region


class WebPermissionTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_user(username="web_user", password="pass1234")
        self.admin = user_model.objects.create_user(
            username="web_admin", password="pass1234", is_staff=True
        )
        self.region = Region.objects.create(name="WebRegion", code="W-R")
        self.police = PoliceType.objects.create(name="WebPolice", code="W-P")
        self.device = Device.objects.create(
            name="WebCam",
            device_id="CAM-WEB",
            region=self.region,
            police_type=self.police,
            created_by=self.user,
            stream_url="http://127.0.0.1/stream",
        )

    def test_login_required_pages_redirect_when_unauthenticated(self):
        response = self.client.get("/traffic/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])

    def test_login_required_pages_access_after_login(self):
        self.client.force_login(self.user)
        response = self.client.get("/traffic/")
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")
        self.assertIn('data-traffic-runtime="sahi-sub"', html)
        self.assertIn('data-traffic-runtime="sahi-status"', html)
        self.assertIn('data-traffic-runtime="ocr-sub"', html)
        self.assertIn('data-traffic-runtime="ocr-status"', html)

        env_response = self.client.get("/environment/")
        self.assertEqual(env_response.status_code, 200)
        env_html = env_response.content.decode("utf-8")
        self.assertIn('id="env-runtime-sahi-sub"', env_html)
        self.assertIn('id="env-runtime-sahi-status"', env_html)
        self.assertIn('id="traffic-live-vehicle-count"', html)
        self.assertIn('data-live-api="/api/traffic/live/"', html)
        self.assertIn('id="env-live-smoke-fire-count"', env_html)
        self.assertIn('data-live-api="/api/environment/live/"', env_html)

        realtime_response = self.client.get("/alerts-realtime/")
        self.assertEqual(realtime_response.status_code, 200)
        realtime_html = realtime_response.content.decode("utf-8")
        self.assertIn('id="alerts-realtime-stream"', realtime_html)
        self.assertIn("/api/alerts/realtime/live/", realtime_html)
        self.assertIn("/api/alerts/realtime/overlay/stream/", realtime_html)
        self.assertIn("/api/alerts/realtime/source/stream/", realtime_html)
        self.assertIn("/api/alerts/realtime/recordings/", realtime_html)

    def test_pages_prefer_device_stream_url_for_realtime_preview(self):
        self.client.force_login(self.user)
        use_test_video = str(os.getenv("USE_TEST_VIDEO") or "").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }

        traffic_resp = self.client.get("/traffic/")
        self.assertEqual(traffic_resp.status_code, 200)
        if use_test_video:
            self.assertIn("/stream", str(traffic_resp.context["traffic_overlay_url"]))
        else:
            self.assertEqual(traffic_resp.context["traffic_overlay_url"], self.device.stream_url)
        self.assertIn("/capture", str(traffic_resp.context["traffic_capture_url"]))

        env_resp = self.client.get("/environment/")
        self.assertEqual(env_resp.status_code, 200)
        if use_test_video:
            self.assertIn("/stream", str(env_resp.context["env_stream_url"]))
        else:
            self.assertEqual(env_resp.context["env_stream_url"], self.device.stream_url)
            self.assertFalse(env_resp.context["env_stream_is_capture"])

        personnel_resp = self.client.get("/personnel/")
        self.assertEqual(personnel_resp.status_code, 200)
        if use_test_video:
            self.assertIn("/stream", str(personnel_resp.context["personnel_stream_url"]))
        else:
            self.assertEqual(personnel_resp.context["personnel_stream_url"], self.device.stream_url)
            self.assertFalse(personnel_resp.context["personnel_stream_is_capture"])

        realtime_resp = self.client.get("/alerts-realtime/")
        self.assertEqual(realtime_resp.status_code, 200)
        if not use_test_video:
            self.assertEqual(
                realtime_resp.context["alerts_realtime_source_stream_url"],
                self.device.stream_url,
            )
        self.assertIn(
            "/capture",
            str(realtime_resp.context["alerts_realtime_source_capture_url"]),
        )
        self.assertIn(
            "/api/alerts/realtime/source/stream/",
            str(realtime_resp.context["alerts_realtime_source_stream_api"]),
        )
        self.assertIn(
            "/api/alerts/realtime/recordings/",
            str(realtime_resp.context["alerts_realtime_recordings_api"]),
        )

    def test_alerts_realtime_prefers_esp32_device_for_single_stream(self):
        Device.objects.create(
            name="车辆测试",
            device_id="CAM-TRAFFIC-UNIT",
            region=self.region,
            police_type=self.police,
            created_by=self.user,
            stream_url="/media/test_videos/traffic_target.mp4",
        )
        Device.objects.create(
            name="环境测试",
            device_id="CAM-ENV-UNIT",
            region=self.region,
            police_type=self.police,
            created_by=self.user,
            stream_url="/media/test_videos/environment_target.mp4",
        )
        Device.objects.create(
            name="人员测试",
            device_id="CAM-PERSON-UNIT",
            region=self.region,
            police_type=self.police,
            created_by=self.user,
            stream_url="/media/test_videos/personnel_target.mp4",
        )
        Device.objects.create(
            name="实时画面",
            device_id="CAM-ESP32-UNIT",
            region=self.region,
            police_type=self.police,
            created_by=self.user,
            stream_url="http://192.168.8.151:81/stream",
        )
        Device.objects.create(
            name="ModuleRuntime",
            device_id="CAM-RUNTIME-UNIT",
            region=self.region,
            police_type=self.police,
            created_by=self.user,
            stream_url="http://127.0.0.1:9200/stream",
        )
        Device.objects.create(
            name="无人机视角-Drone Video Test 001",
            device_id="CAM-DRONE-UNIT",
            region=self.region,
            police_type=self.police,
            created_by=self.user,
            stream_url="http://127.0.0.1/live/drone-test.m3u8",
        )

        self.client.force_login(self.user)
        response = self.client.get("/alerts-realtime/")
        self.assertEqual(response.status_code, 200)
        items = response.context.get("filter_devices") or []
        self.assertEqual(len(items), 1)
        self.assertEqual(str(items[0].get("name") or ""), "实时画面")
        self.assertEqual(str(response.context.get("filter_device_id") or ""), "CAM-ESP32-UNIT")
        self.assertEqual(
            str(response.context.get("alerts_realtime_device_name") or ""),
            "实时画面",
        )
        self.assertEqual(
            str(response.context.get("alerts_realtime_source_stream_url") or ""),
            "http://192.168.8.151:81/stream",
        )

    def test_traffic_recent_plate_flow_deduplicates_same_plate(self):
        self.client.force_login(self.user)
        Event.objects.create(
            device=self.device,
            event_type="plate",
            level=2,
            object_label="浙B12345",
            confidence=0.91,
        )
        Event.objects.create(
            device=self.device,
            event_type="plate",
            level=2,
            object_label="浙B·12345",
            confidence=0.93,
        )
        Event.objects.create(
            device=self.device,
            event_type="plate",
            level=2,
            object_label="-",
            confidence=0.80,
        )
        Event.objects.create(
            device=self.device,
            event_type="plate",
            level=2,
            object_label="浙B8301GZ",
            confidence=0.88,
        )

        response = self.client.get("/traffic/")
        self.assertEqual(response.status_code, 200)
        recent = response.context["recent_plate_events"]
        labels = [str(getattr(item, "object_label", "") or "") for item in recent]
        self.assertIn("浙B·12345", labels)
        self.assertIn("浙B·8301GZ", labels)
        self.assertEqual(sum(1 for item in labels if item == "浙B·12345"), 1)
        self.assertNotIn("-", labels)

    def test_traffic_page_auto_removes_alert_when_local_media_deleted(self):
        cache.clear()
        missing = Event.objects.create(
            device=self.device,
            event_type="plate",
            level=2,
            snapshot_url="/media/snapshots/web_deleted_snapshot_unit.jpg",
        )
        existing_rel = "snapshots/web_existing_snapshot_unit.jpg"
        existing_abs = Path(settings.MEDIA_ROOT) / existing_rel
        existing_abs.parent.mkdir(parents=True, exist_ok=True)
        existing_abs.write_bytes(b"ok")
        existing = Event.objects.create(
            device=self.device,
            event_type="plate",
            level=2,
            snapshot_url=f"/media/{existing_rel}",
        )

        self.client.force_login(self.user)
        response = self.client.get("/traffic/")
        self.assertEqual(response.status_code, 200)

        self.assertFalse(Event.objects.filter(id=missing.id).exists())
        self.assertTrue(Event.objects.filter(id=existing.id).exists())

    def test_login_next_rejects_external_redirect(self):
        response = self.client.post(
            "/login/?next=https://example.com/phishing",
            {
                "username": self.user.username,
                "password": "pass1234",
                "login_mode": "user",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/devices/")

    def test_traffic_table_event_labels_are_readable(self):
        Event.objects.create(
            device=self.device,
            event_type="plate",
            level=2,
            object_label="TEST-PLATE",
        )
        Event.objects.create(
            device=self.device,
            event_type="parking",
            level=2,
            object_label="TEST-CAR",
        )
        Event.objects.create(
            device=self.device,
            event_type="flow",
            level=1,
            object_label="camera01",
        )

        self.client.force_login(self.user)
        response = self.client.get("/traffic/")
        self.assertEqual(response.status_code, 200)
        table_events = response.context.get("traffic_table_events") or []
        display_map = {item.event_type: item.display_type for item in table_events}
        self.assertEqual(display_map.get("plate"), "车牌识别")
        self.assertEqual(display_map.get("parking"), "违停告警")
        self.assertEqual(display_map.get("flow"), "流量统计")
        html = response.content.decode("utf-8")
        self.assertNotIn("杞︾墝璇嗗埆", html)
        self.assertNotIn("杩濆仠鍛婅", html)
        self.assertNotIn("杞︽祦璁℃暟", html)

    def test_logout_requires_post_and_csrf(self):
        self.client.force_login(self.user)
        denied_get = self.client.get("/logout/")
        self.assertEqual(denied_get.status_code, 405)

        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        denied_post = csrf_client.post("/logout/")
        self.assertEqual(denied_post.status_code, 403)

        csrf_token = "w3b1o2u3t4l5o6g7o8u9t0c1s2r3f4x5"
        csrf_client.cookies["csrftoken"] = csrf_token
        allowed_post = csrf_client.post(
            "/logout/",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(allowed_post.status_code, 302)
        self.assertEqual(allowed_post["Location"], "/")

    def test_system_config_requires_admin(self):
        response = self.client.get("/system-config/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])

        self.client.force_login(self.user)
        response = self.client.get("/system-config/")
        self.assertEqual(response.status_code, 302)

    def test_system_config_visible_for_admin(self):
        self.client.force_login(self.admin)
        response = self.client.get("/system-config/")
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")
        self.assertIn('id="platform-runtime-alert-enabled"', html)
        self.assertIn('id="platform-runtime-alert-cooldown"', html)
        self.assertIn('id="platform-runtime-emit-recovery"', html)
        self.assertIn('id="platform-event-rule-enabled"', html)
        self.assertIn('id="platform-event-rule-suppress-enabled"', html)
        self.assertIn('id="platform-event-rule-window-seconds"', html)
        self.assertIn('id="platform-event-rule-escalate-enabled"', html)
        self.assertIn('id="platform-event-rule-escalate-threshold"', html)
        self.assertIn('id="platform-event-rule-max-level"', html)
        self.assertIn('id="platform-event-rule-use-identity"', html)
        self.assertIn('id="platform-event-rule-event-types"', html)
        self.assertIn('id="platform-runtime-save"', html)
        self.assertIn('id="traffic-worker-tracker-backend"', html)
        self.assertIn('id="traffic-worker-track-persist"', html)
        self.assertIn('id="traffic-worker-sahi-enabled"', html)
        self.assertIn('id="traffic-worker-sahi-slice-height"', html)
        self.assertIn('id="traffic-worker-sahi-slice-width"', html)
        self.assertIn('id="traffic-worker-sahi-overlap-height"', html)
        self.assertIn('id="traffic-worker-sahi-overlap-width"', html)
        self.assertIn('id="traffic-worker-ocr-conf-gate"', html)
        self.assertIn('id="traffic-worker-ocr-recal-enabled"', html)
        self.assertIn('id="traffic-worker-ocr-recal-w-ocr"', html)
        self.assertIn('id="traffic-worker-ocr-recal-w-det"', html)
        self.assertIn('id="traffic-worker-ocr-recal-w-assoc"', html)
        self.assertIn('id="traffic-worker-ocr-recal-w-quality"', html)
        self.assertIn('id="traffic-worker-ocr-recal-min-quality"', html)
        self.assertIn('id="traffic-worker-reload"', html)
        self.assertIn('id="traffic-worker-save"', html)
        self.assertIn('id="environment-worker-sahi-enabled"', html)
        self.assertIn('id="environment-worker-sahi-slice-height"', html)
        self.assertIn('id="environment-worker-sahi-slice-width"', html)
        self.assertIn('id="environment-worker-sahi-overlap-height"', html)
        self.assertIn('id="environment-worker-sahi-overlap-width"', html)
        self.assertIn('id="environment-worker-reload"', html)
        self.assertIn('id="environment-worker-save"', html)
        self.assertIn('id="ingest-security-check"', html)
        self.assertIn('id="ingest-security-overall-badge"', html)
        self.assertIn('id="ingest-security-readonly"', html)
        self.assertIn('id="ingest-security-checks"', html)
        self.assertIn('id="ingest-security-history-refresh"', html)
        self.assertIn('id="ingest-security-history-filter"', html)
        self.assertIn('id="ingest-security-history-issues-only"', html)
        self.assertIn('id="ingest-security-history"', html)
        self.assertIn('id="ingest-security-history-more"', html)
        self.assertIn('id="ingest-security-tip"', html)

    def test_devices_page_shows_edge_nodes_section(self):
        self.client.force_login(self.user)
        response = self.client.get("/devices/")
        self.assertEqual(response.status_code, 200)

        html = response.content.decode("utf-8")
        self.assertIn("edge-nodes-table-body", html)
        self.assertIn('id="edge-nodes-table-body"', html)
        self.assertIn("edge-alerts-list", html)
        self.assertIn('id="edge-alerts-list"', html)
        self.assertIn('id="metric-quality"', html)
        self.assertIn('id="metric-quality-desc"', html)
        self.assertIn('id="dashboard-quality-issues"', html)
        self.assertIn('id="dashboard-quality-updated"', html)
        self.assertIn('id="devices-quality-trend-chart"', html)

    def test_environment_post_denied_for_non_admin(self):
        cfg = EnvConfig.objects.create(fire_conf=0.6, smoke_conf=0.6, temp_threshold_c=55.0, temp_enabled=False)
        self.client.force_login(self.user)
        response = self.client.post(
            "/environment/",
            {
                "fire_conf": "0.8",
                "smoke_conf": "0.8",
                "temp_threshold_c": "66",
                "temp_enabled": "1",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("forbidden=1", response["Location"])
        cfg.refresh_from_db()
        self.assertEqual(cfg.fire_conf, 0.6)

    def test_environment_post_allowed_for_admin(self):
        cfg = EnvConfig.objects.create(fire_conf=0.6, smoke_conf=0.6, temp_threshold_c=55.0, temp_enabled=False)
        self.client.force_login(self.admin)
        response = self.client.post(
            "/environment/",
            {
                "fire_conf": "0.82",
                "smoke_conf": "0.73",
                "temp_threshold_c": "67",
                "temp_enabled": "1",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("saved=1", response["Location"])
        cfg.refresh_from_db()
        self.assertAlmostEqual(cfg.fire_conf, 0.82)
        self.assertAlmostEqual(cfg.smoke_conf, 0.73)
        self.assertAlmostEqual(cfg.temp_threshold_c, 67.0)
        self.assertTrue(cfg.temp_enabled)

    def test_environment_stream_pagination_and_local_snapshot_sync(self):
        cache.clear()
        stale = Event.objects.create(
            device=self.device,
            event_type="fire",
            level=3,
            snapshot_url="/media/snapshots/env_stream_deleted_unit.jpg",
        )
        for idx in range(8):
            rel = f"snapshots/env_stream_keep_unit_{idx}.jpg"
            abs_path = Path(settings.MEDIA_ROOT) / rel
            abs_path.parent.mkdir(parents=True, exist_ok=True)
            abs_path.write_bytes(b"env-ok")
            Event.objects.create(
                device=self.device,
                event_type="fire",
                level=2,
                snapshot_url=f"/media/{rel}",
            )

        self.client.force_login(self.user)
        response = self.client.get("/environment/", {"stream_page": "2"})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Event.objects.filter(id=stale.id).exists())

        page_obj = response.context["env_stream_page_obj"]
        self.assertEqual(page_obj.number, 2)
        self.assertGreaterEqual(page_obj.paginator.num_pages, 2)
        self.assertLessEqual(len(response.context["recent_events"]), 5)
        html = response.content.decode("utf-8")
        self.assertIn("第 2 /", html)

    def test_personnel_records_follow_local_snapshot_files(self):
        cache.clear()
        rel = "snapshots/personnel_keep_unit.jpg"
        abs_path = Path(settings.MEDIA_ROOT) / rel
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        abs_path.write_bytes(b"person-ok")

        keep_event = Event.objects.create(
            device=self.device,
            event_type="entry",
            level=2,
            snapshot_url=f"/media/{rel}",
            object_label="keep-person",
        )
        stale_event = Event.objects.create(
            device=self.device,
            event_type="entry",
            level=2,
            snapshot_url="/media/snapshots/personnel_deleted_unit.jpg",
            object_label="stale-person",
        )
        no_snapshot_event = Event.objects.create(
            device=self.device,
            event_type="entry",
            level=1,
            object_label="no-snapshot-person",
        )

        self.client.force_login(self.user)
        response = self.client.get("/personnel/")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Event.objects.filter(id=stale_event.id).exists())
        self.assertTrue(Event.objects.filter(id=no_snapshot_event.id).exists())

        recent_ids = [item.id for item in response.context["recent_events"]]
        table_ids = [item.id for item in response.context["table_events"]]
        self.assertIn(keep_event.id, recent_ids)
        self.assertIn(keep_event.id, table_ids)
        self.assertNotIn(stale_event.id, recent_ids)
        self.assertNotIn(no_snapshot_event.id, recent_ids)

    def test_personnel_page_shows_fusion_fields(self):
        rel = "snapshots/personnel_fusion_fields_unit.jpg"
        abs_path = Path(settings.MEDIA_ROOT) / rel
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        abs_path.write_bytes(b"person-fusion")
        Event.objects.create(
            device=self.device,
            event_type="entry",
            level=2,
            object_label="寮犱笁",
            confidence=0.92,
            snapshot_url=f"/media/{rel}",
            extra={
                "identity_id": "PID-000123",
                "track_id": 7,
                "fused_score": 0.8732,
                "gait_frames_collected": 36,
                "gait_window_frames": 90,
                "score_breakdown": {
                    "motion_score": 0.8,
                    "appearance_score": 0.88,
                    "gait_score": 0.83,
                },
            },
        )

        self.client.force_login(self.user)
        response = self.client.get("/personnel/")
        self.assertEqual(response.status_code, 200)

        recent = response.context["recent_events"]
        self.assertTrue(recent)
        first = recent[0]
        self.assertEqual(first.identity_display, "PID-000123")
        self.assertTrue(first.has_fusion_score)
        self.assertAlmostEqual(float(first.fusion_score), 0.8732, places=3)
        self.assertEqual(first.gait_frames_collected, 36)
        self.assertEqual(first.gait_window_frames, 90)

        html = response.content.decode("utf-8")
        self.assertIn("PID-000123", html)
        self.assertIn("0.87", html)
        self.assertIn('id="personnel-stream-meta"', html)
        self.assertIn('id="personnel-live-count"', html)
        self.assertIn('data-live-api="/api/personnel/live/"', html)
        self.assertIn('name="identity_keyword"', html)
        self.assertIn('name="has_fusion"', html)
    def test_personnel_page_filters_by_fusion_fields(self):
        rel_a = "snapshots/personnel_filter_keep_unit.jpg"
        rel_b = "snapshots/personnel_filter_other_unit.jpg"
        abs_a = Path(settings.MEDIA_ROOT) / rel_a
        abs_b = Path(settings.MEDIA_ROOT) / rel_b
        abs_a.parent.mkdir(parents=True, exist_ok=True)
        abs_b.parent.mkdir(parents=True, exist_ok=True)
        abs_a.write_bytes(b"person-filter-a")
        abs_b.write_bytes(b"person-filter-b")
        Event.objects.create(
            device=self.device,
            event_type="entry",
            level=2,
            object_label="A",
            confidence=0.92,
            snapshot_url=f"/media/{rel_a}",
            extra={
                "identity_id": "PID-000111",
                "fused_score": 0.91,
            },
        )
        Event.objects.create(
            device=self.device,
            event_type="entry",
            level=2,
            object_label="B",
            confidence=0.76,
            snapshot_url=f"/media/{rel_b}",
            extra={
                "identity_id": "PID-000222",
                "fused_score": 0.45,
            },
        )

        self.client.force_login(self.user)
        response = self.client.get(
            "/personnel/",
            {
                "identity_keyword": "PID-000111",
                "min_fused_score": "0.80",
                "has_fusion": "1",
            },
        )
        self.assertEqual(response.status_code, 200)
        recent = list(response.context["recent_events"])
        self.assertEqual(len(recent), 1)
        self.assertEqual(recent[0].identity_display, "PID-000111")
        self.assertTrue(recent[0].has_fusion_score)
        self.assertGreaterEqual(float(recent[0].fusion_score), 0.8)

    def test_alerts_page_preserves_fusion_filters_and_export_button(self):
        self.client.force_login(self.user)
        response = self.client.get(
            "/alerts/",
            {
                "scope": "personnel",
                "device_id": "CAM-WEB",
                "identity_keyword": "PID-000111",
                "min_fused_score": "0.80",
                "has_fusion": "1",
                "runtime_alert_only": "1",
                "runtime_sahi_degraded": "1",
                "runtime_ocr_low_quality": "1",
                "sort_by": "fused_score",
                "sort_order": "desc",
                "export_range": "page",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["filter_scope"], "personnel")
        self.assertEqual(response.context["filter_device_id"], "CAM-WEB")
        self.assertEqual(response.context["filter_identity_keyword"], "PID-000111")
        self.assertEqual(response.context["filter_min_fused_score"], "0.80")
        self.assertTrue(response.context["filter_has_fusion"])
        self.assertTrue(response.context["filter_runtime_alert_only"])
        self.assertTrue(response.context["filter_runtime_sahi_degraded"])
        self.assertTrue(response.context["filter_runtime_ocr_low_quality"])
        self.assertEqual(response.context["filter_sort_by"], "fused_score")
        self.assertEqual(response.context["filter_sort_order"], "desc")
        self.assertEqual(response.context["filter_export_range"], "page")

        devices = response.context["filter_devices"]
        self.assertTrue(any(item["device_id"] == "CAM-WEB" for item in devices))

        html = response.content.decode("utf-8")
        self.assertIn('name="identity_keyword"', html)
        self.assertIn("PID-000111", html)
        self.assertIn('name="has_fusion"', html)
        self.assertIn('name="runtime_alert_only"', html)
        self.assertIn('name="runtime_sahi_degraded"', html)
        self.assertIn('name="runtime_ocr_low_quality"', html)
        self.assertIn('name="sort_by"', html)
        self.assertIn('name="sort_order"', html)
        self.assertIn('name="export_range"', html)
        self.assertIn("js-export-events", html)
        self.assertIn('data-scope="personnel"', html)
        self.assertIn('href="/alerts/?runtime_alert_only=1"', html)
        self.assertIn('href="/alerts/?runtime_sahi_degraded=1"', html)
        self.assertIn('href="/alerts/?runtime_ocr_low_quality=1"', html)
        self.assertIn('id="alert-runtime-meta"', html)
        self.assertIn('id="alerts-runtime-sahi"', html)
        self.assertIn('id="alerts-runtime-sahi-sub"', html)
        self.assertIn('id="alerts-runtime-ocr"', html)
        self.assertIn('id="alerts-runtime-ocr-sub"', html)
        self.assertIn('id="alert-runtime-sahi-meta"', html)
        self.assertIn('id="alert-runtime-sahi-state"', html)
        self.assertIn('id="alert-runtime-sahi-params"', html)
        self.assertIn('id="alert-runtime-sahi-source"', html)
        self.assertIn('id="alert-runtime-sahi-reason"', html)
        self.assertIn('id="alert-ocr-meta"', html)
        self.assertIn('id="alert-ocr-raw"', html)
        self.assertIn('id="alert-ocr-cal"', html)
        self.assertIn('id="alert-ocr-final"', html)
        self.assertIn('id="alert-ocr-gate"', html)
        self.assertIn('id="alert-ocr-recal"', html)
        self.assertIn('id="alert-ocr-quality"', html)
        self.assertIn('id="alert-runtime-jump"', html)
        self.assertIn('target="_blank"', html)
        self.assertIn("<th>运行态</th>", html)

    def test_gis_page_contains_core_controls(self):
        self.client.force_login(self.user)
        response = self.client.get("/gis/")
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")
        self.assertIn('id="map"', html)
        self.assertIn('data-amap-key="', html)
        self.assertIn('id="gis-location-search-input"', html)
        self.assertIn('id="gis-location-search-btn"', html)
        self.assertIn('id="gis-location-suggestions"', html)
        self.assertIn('id="gis-search-diagnostics"', html)
        self.assertIn('id="gis-diag-js-key"', html)
        self.assertIn('id="gis-diag-web-key"', html)
        self.assertIn('id="gis-diag-error-code"', html)
        self.assertIn('id="gis-diag-latency"', html)
        self.assertIn('id="gis-controls-toggle"', html)
        self.assertIn('id="gis-map-controls"', html)
        self.assertIn('id="gis-toggle-traffic"', html)
        self.assertIn('id="gis-toggle-satellite"', html)
        self.assertIn('id="gis-toggle-labels"', html)
        self.assertIn('id="gis-toggle-alerts"', html)
        self.assertIn('id="gis-filter-status"', html)
        self.assertIn('id="gis-filter-region"', html)
        self.assertIn('id="gis-filter-police"', html)
        self.assertIn('id="gis-filter-scope"', html)
        self.assertIn('id="gis-filter-level"', html)
        self.assertIn('id="gis-filter-window"', html)
        self.assertIn('id="gis-refresh-alerts"', html)
        self.assertIn('id="gis-fit"', html)

    def test_drone_page_contains_core_controls(self):
        self.client.force_login(self.user)
        response = self.client.get("/drone/")
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")
        self.assertIn('data-page="drone"', html)
        self.assertIn('id="drone-device-select"', html)
        self.assertIn('id="drone-refresh-btn"', html)
        self.assertIn('id="drone-simulate-btn"', html)
        self.assertIn('id="drone-player"', html)
        self.assertIn('id="drone-mjpeg"', html)
        self.assertIn('id="drone-player-tip"', html)
        self.assertIn('id="drone-telemetry-list"', html)
        self.assertIn('id="drone-map"', html)
        self.assertIn('id="drone-alert-list"', html)
        self.assertIn('id="drone-alert-radius"', html)
        self.assertIn('id="drone-alert-refresh-btn"', html)
        self.assertIn('id="drone-command-bar"', html)
        self.assertIn('id="drone-command-retry-btn"', html)
        self.assertIn('id="drone-command-history-list"', html)
        self.assertIn('id="drone-command-history-status"', html)
        self.assertIn('id="drone-command-history-type"', html)
        self.assertIn('id="drone-command-history-export-btn"', html)
        self.assertIn('id="drone-playback-toggle"', html)
        self.assertIn('id="drone-playback-live"', html)
        self.assertIn('id="drone-playback-speed"', html)
        self.assertIn('id="drone-playback-slider"', html)
        self.assertIn('id="drone-manage-add-btn"', html)
        self.assertIn('id="drone-manage-edit-btn"', html)
        self.assertIn('id="drone-manage-delete-btn"', html)
        self.assertIn('id="drone-modal"', html)
        self.assertIn('id="drone-form"', html)

