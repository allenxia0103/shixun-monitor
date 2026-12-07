import hashlib
import shutil
import tempfile
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from PIL import Image

from core.maintenance import (
    cleanup_expired_recordings,
    ensure_recording_copy,
    ensure_recording_copies,
    recording_copy_abs_path,
    recording_copy_url,
    is_copy_required,
)
from core.models import Device, Event, PoliceType, Recording, Region
from core.video_anomaly import _CACHE, infer_temporal_anomaly


class RecordingCopyTests(TestCase):
    def setUp(self):
        self.media_root = Path(tempfile.mkdtemp(prefix="camera2_core_test_"))
        self.settings_override = override_settings(
            MEDIA_ROOT=str(self.media_root),
            MEDIA_URL="/media/",
            RECORDING_COPY_POLICY="urgent_only",
        )
        self.settings_override.enable()

        user_model = get_user_model()
        self.user = user_model.objects.create_user(username="core_owner", password="pass1234")
        region = Region.objects.create(name="CoreRegion", code="R-C")
        police = PoliceType.objects.create(name="CorePolice", code="P-C")
        self.device = Device.objects.create(
            name="CoreCam",
            device_id="CAM-CORE",
            region=region,
            police_type=police,
            created_by=self.user,
        )
        self.event = Event.objects.create(device=self.device, event_type="fire", level=3)

    def tearDown(self):
        self.settings_override.disable()
        shutil.rmtree(self.media_root, ignore_errors=True)

    def _create_recording_file(self, rel_path: str):
        abs_path = self.media_root / rel_path
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        abs_path.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"A" * 4096)
        return abs_path

    def test_copy_required_policy_urgent_only(self):
        self.assertTrue(is_copy_required(3))
        self.assertFalse(is_copy_required(2))

    def test_ensure_recording_copy_creates_backup(self):
        rel = "recordings/urgent/CAM-CORE/CAM-CORE_20260210_010101.mp4"
        self._create_recording_file(rel)
        recording = Recording.objects.create(
            device=self.device,
            source_event=self.event,
            level=3,
            start_time=timezone.now(),
            end_time=timezone.now() + timezone.timedelta(seconds=10),
            file_path=f"/media/{rel}",
            is_key=True,
            retention_days=180,
            expire_at=timezone.now() + timezone.timedelta(days=180),
        )

        created = ensure_recording_copy(recording)
        self.assertTrue(created)

        copy_abs = recording_copy_abs_path(recording)
        self.assertIsNotNone(copy_abs)
        self.assertTrue(Path(copy_abs).exists())
        copy_url = recording_copy_url(recording)
        self.assertTrue(copy_url and copy_url.startswith("/media/recordings_backup/"))

    def test_cleanup_expired_removes_primary_and_copy(self):
        rel = "recordings/urgent/CAM-CORE/CAM-CORE_20260210_020202.mp4"
        primary_abs = self._create_recording_file(rel)
        recording = Recording.objects.create(
            device=self.device,
            source_event=self.event,
            level=3,
            start_time=timezone.now() - timezone.timedelta(days=10),
            end_time=timezone.now() - timezone.timedelta(days=10, seconds=-10),
            file_path=f"/media/{rel}",
            is_key=True,
            retention_days=1,
            expire_at=timezone.now() - timezone.timedelta(days=1),
        )
        ensure_recording_copies(limit=20)
        copy_abs = recording_copy_abs_path(recording)
        self.assertTrue(copy_abs and Path(copy_abs).exists())
        self.assertTrue(primary_abs.exists())

        removed = cleanup_expired_recordings(limit=20)
        self.assertEqual(removed, 1)
        self.assertFalse(primary_abs.exists())
        self.assertFalse(Path(copy_abs).exists())
        self.assertFalse(Recording.objects.filter(id=recording.id).exists())


class TemporalAnomalyBackendTests(TestCase):
    def setUp(self):
        _CACHE.clear()

    def tearDown(self):
        _CACHE.clear()

    def _frame_bytes(self, gray_value: int) -> bytes:
        value = int(max(0, min(255, gray_value)))
        image = Image.new("L", (64, 48), color=value)
        buff = BytesIO()
        image.save(buff, format="JPEG", quality=90)
        return buff.getvalue()

    @override_settings(TEMPORAL_FLOW_BACKEND="farneback")
    def test_infer_temporal_anomaly_uses_farneback_backend_when_available(self):
        device_id = "CAM-FLOW-1"
        with (
            patch("core.video_anomaly._resolve_flow_backend", return_value="farneback"),
            patch("core.video_anomaly._farneback_motion", return_value=[0.2] * 48),
        ):
            first = infer_temporal_anomaly(device_id, self._frame_bytes(20))
            self.assertIsNone(first)
            result = infer_temporal_anomaly(device_id, self._frame_bytes(200))

        self.assertIsInstance(result, dict)
        self.assertEqual(result.get("flow_backend"), "farneback")
        self.assertEqual(result.get("flow_backend_requested"), "farneback")
        self.assertEqual(result.get("model"), "farneback_motion_context_v1")

    @override_settings(TEMPORAL_FLOW_BACKEND="farneback")
    def test_infer_temporal_anomaly_falls_back_to_lite_when_farneback_failed(self):
        device_id = "CAM-FLOW-2"
        with (
            patch("core.video_anomaly._resolve_flow_backend", return_value="farneback"),
            patch("core.video_anomaly._farneback_motion", return_value=None),
        ):
            first = infer_temporal_anomaly(device_id, self._frame_bytes(15))
            self.assertIsNone(first)
            result = infer_temporal_anomaly(device_id, self._frame_bytes(210))

        self.assertIsInstance(result, dict)
        self.assertEqual(result.get("flow_backend"), "lite")
        self.assertEqual(result.get("flow_backend_requested"), "farneback")
        self.assertEqual(result.get("model"), "lite_motion_context_v1")


class EvidenceBackfillCommandTests(TestCase):
    def setUp(self):
        self.media_root = Path(tempfile.mkdtemp(prefix="camera2_evidence_backfill_"))
        self.settings_override = override_settings(
            MEDIA_ROOT=str(self.media_root),
            MEDIA_URL="/media/",
            EVIDENCE_EXPORT_SIGNING_SECRET="unit-secret",
        )
        self.settings_override.enable()

        user_model = get_user_model()
        self.user = user_model.objects.create_user(username="evidence_owner", password="pass1234")
        region = Region.objects.create(name="EvidenceRegion", code="R-EV")
        police = PoliceType.objects.create(name="EvidencePolice", code="P-EV")
        self.device = Device.objects.create(
            name="EvidenceCam",
            device_id="CAM-EVID",
            region=region,
            police_type=police,
            created_by=self.user,
        )

    def tearDown(self):
        self.settings_override.disable()
        shutil.rmtree(self.media_root, ignore_errors=True)

    def _create_snapshot(self, name: str):
        snap_dir = self.media_root / "snapshots"
        snap_dir.mkdir(parents=True, exist_ok=True)
        path = snap_dir / name
        image = Image.new("RGB", (64, 48), color=(10, 20, 30))
        image.save(path, format="JPEG")
        return path

    def test_backfill_event_evidence_chain_updates_missing_only(self):
        self._create_snapshot("CAM-EVID_1.jpg")
        missing = Event.objects.create(
            device=self.device,
            event_type="fire",
            level=2,
            snapshot_url="/media/snapshots/CAM-EVID_1.jpg",
            extra={"identity_id": "PID-A"},
        )
        existed = Event.objects.create(
            device=self.device,
            event_type="smoke",
            level=2,
            extra={"evidence_chain": {"version": "v0", "chain_sha256": "keep-me"}},
        )

        call_command("backfill_event_evidence_chain")
        missing.refresh_from_db()
        existed.refresh_from_db()

        chain = (missing.extra or {}).get("evidence_chain") or {}
        self.assertEqual(chain.get("version"), "v1")
        self.assertEqual(chain.get("algorithm"), "sha256")
        self.assertEqual(len(str(chain.get("chain_sha256") or "")), 64)

        old_chain = ((existed.extra or {}).get("evidence_chain") or {}).get("chain_sha256")
        self.assertEqual(old_chain, "keep-me")

    def test_backfill_event_evidence_chain_force_rewrites_existing_and_recordings(self):
        event = Event.objects.create(
            device=self.device,
            event_type="plate",
            level=2,
            extra={"evidence_chain": {"version": "v0", "chain_sha256": "old"}},
        )
        rel = "recordings/urgent/CAM-EVID/CAM-EVID_20260306_120000.mp4"
        path = self.media_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        content = b"\x00\x00\x00\x18ftypmp42-backfill"
        path.write_bytes(content)
        expected = hashlib.sha256(content).hexdigest()
        Recording.objects.create(
            device=self.device,
            source_event=event,
            level=2,
            start_time=timezone.now(),
            end_time=timezone.now(),
            file_path=f"/media/{rel}",
            is_key=True,
            retention_days=90,
            expire_at=timezone.now() + timezone.timedelta(days=90),
        )

        call_command(
            "backfill_event_evidence_chain",
            "--force",
            "--include-recordings",
        )
        event.refresh_from_db()
        chain = (event.extra or {}).get("evidence_chain") or {}
        self.assertEqual(chain.get("version"), "v1")
        rows = chain.get("recording_sha256") or []
        digests = [str(item.get("sha256") or "") for item in rows if isinstance(item, dict)]
        self.assertIn(expected, digests)
