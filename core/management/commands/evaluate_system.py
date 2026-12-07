import json
import os
import time
from statistics import mean

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.test import Client
from django.utils import timezone

from core.maintenance import recording_abs_path, recording_copy_abs_path, is_copy_required
from core.models import Device, Event, Recording


def _percentile(values, ratio: float):
    if not values:
        return 0.0
    arr = sorted(values)
    if len(arr) == 1:
        return float(arr[0])
    idx = (len(arr) - 1) * ratio
    low = int(idx)
    high = min(low + 1, len(arr) - 1)
    frac = idx - low
    return float(arr[low] * (1.0 - frac) + arr[high] * frac)


def _resolve_probe_user():
    user_model = get_user_model()
    probe_username = "metrics_probe_user"
    user = user_model.objects.filter(username=probe_username).first()
    if not user:
        user = user_model.objects.create_user(
            username=probe_username,
            password=None,
            is_staff=True,
            is_active=True,
        )
        return user

    updates = []
    if not user.is_staff:
        user.is_staff = True
        updates.append("is_staff")
    if not user.is_active:
        user.is_active = True
        updates.append("is_active")
    if user.has_usable_password():
        user.set_unusable_password()
        updates.append("password")
    if updates:
        user.save(update_fields=updates)
    return user


class Command(BaseCommand):
    help = "Evaluate core P0 metrics: correctness, latency, stability, false alarm, storage efficiency."

    def add_arguments(self, parser):
        parser.add_argument("--samples", type=int, default=20, help="Probe count per API endpoint.")
        parser.add_argument(
            "--output",
            type=str,
            default="",
            help="Optional output json file path (e.g. docs/p0_metrics.json).",
        )

    def handle(self, *args, **options):
        samples = max(3, min(int(options["samples"]), 200))
        output_path = (options.get("output") or "").strip()

        probe_user = _resolve_probe_user()

        client = Client()
        client.force_login(probe_user)

        endpoints = [
            "/api/devices/",
            "/api/events/?page_size=200",
            "/api/recordings/?page_size=50",
            "/api/traffic/stats/",
        ]

        endpoint_latencies = {ep: [] for ep in endpoints}
        endpoint_status = {ep: {"ok": 0, "fail": 0} for ep in endpoints}
        all_latencies = []
        failure_count = 0

        for ep in endpoints:
            for _ in range(samples):
                t0 = time.perf_counter()
                response = client.get(ep, HTTP_HOST="localhost")
                latency_ms = (time.perf_counter() - t0) * 1000.0
                endpoint_latencies[ep].append(latency_ms)
                all_latencies.append(latency_ms)
                if 200 <= response.status_code < 300:
                    endpoint_status[ep]["ok"] += 1
                else:
                    endpoint_status[ep]["fail"] += 1
                    failure_count += 1

        total_requests = len(endpoints) * samples
        success_count = total_requests - failure_count
        success_rate = round(success_count * 100.0 / total_requests, 2) if total_requests else 0.0

        event_total = Event.objects.count()
        handled_total = Event.objects.filter(acknowledged=True).count()
        false_total = Event.objects.filter(is_false_alarm=True).count()
        false_alarm_rate = round(false_total * 100.0 / handled_total, 2) if handled_total else 0.0
        acknowledged_rate = round(handled_total * 100.0 / event_total, 2) if event_total else 0.0

        recordings = list(Recording.objects.select_related("device").all())
        recording_total = len(recordings)
        key_total = sum(1 for rec in recordings if rec.is_key)
        key_ratio = round(key_total * 100.0 / recording_total, 2) if recording_total else 0.0

        durations = []
        file_sizes = []
        missing_files = 0
        copy_required_total = 0
        copy_missing_total = 0
        copy_unmanaged_total = 0
        for rec in recordings:
            if rec.start_time and rec.end_time:
                durations.append(max(0.0, (rec.end_time - rec.start_time).total_seconds()))
            abs_path = recording_abs_path(rec)
            if abs_path and os.path.exists(abs_path):
                try:
                    file_sizes.append(os.path.getsize(abs_path) / (1024 * 1024))
                except OSError:
                    missing_files += 1
            else:
                missing_files += 1

            if is_copy_required(int(rec.level or 1)):
                copy_abs = recording_copy_abs_path(rec)
                # Some historical rows may point to snapshot urls instead of recordings/*.
                # For those rows no copy path can be derived, so exclude from copy KPI denominator.
                if not copy_abs:
                    copy_unmanaged_total += 1
                    continue
                copy_required_total += 1
                if not os.path.exists(copy_abs):
                    copy_missing_total += 1

        avg_duration = round(mean(durations), 2) if durations else 0.0
        avg_file_size_mb = round(mean(file_sizes), 3) if file_sizes else 0.0
        missing_file_ratio = (
            round(missing_files * 100.0 / recording_total, 2) if recording_total else 0.0
        )
        copy_missing_ratio = (
            round(copy_missing_total * 100.0 / copy_required_total, 2)
            if copy_required_total
            else 0.0
        )

        result = {
            "generated_at": timezone.now().isoformat(),
            "samples_per_endpoint": samples,
            "correctness": {
                "device_count": Device.objects.count(),
                "event_count": event_total,
                "recording_count": recording_total,
                "acknowledged_rate_pct": acknowledged_rate,
                "api_probe_endpoints": len(endpoints),
                "api_probe_success_endpoints": sum(
                    1 for ep in endpoints if endpoint_status[ep]["fail"] == 0
                ),
            },
            "latency": {
                "overall_p50_ms": round(_percentile(all_latencies, 0.5), 2),
                "overall_p95_ms": round(_percentile(all_latencies, 0.95), 2),
                "overall_avg_ms": round(mean(all_latencies), 2) if all_latencies else 0.0,
                "by_endpoint": {
                    ep: {
                        "p50_ms": round(_percentile(endpoint_latencies[ep], 0.5), 2),
                        "p95_ms": round(_percentile(endpoint_latencies[ep], 0.95), 2),
                        "avg_ms": round(mean(endpoint_latencies[ep]), 2)
                        if endpoint_latencies[ep]
                        else 0.0,
                    }
                    for ep in endpoints
                },
            },
            "stability": {
                "total_requests": total_requests,
                "success_requests": success_count,
                "failed_requests": failure_count,
                "success_rate_pct": success_rate,
            },
            "false_alarm": {
                "handled_total": handled_total,
                "false_alarm_total": false_total,
                "false_alarm_rate_pct": false_alarm_rate,
            },
            "storage_efficiency": {
                "recording_total": recording_total,
                "key_recording_ratio_pct": key_ratio,
                "avg_recording_duration_sec": avg_duration,
                "avg_recording_file_size_mb": avg_file_size_mb,
                "missing_file_ratio_pct": missing_file_ratio,
                "copy_required_total": copy_required_total,
                "copy_missing_ratio_pct": copy_missing_ratio,
                "copy_unmanaged_total": copy_unmanaged_total,
            },
        }

        output_text = json.dumps(result, ensure_ascii=False, indent=2)
        self.stdout.write(output_text)

        if output_path:
            out_dir = os.path.dirname(output_path)
            if out_dir:
                os.makedirs(out_dir, exist_ok=True)
            with open(output_path, "w", encoding="utf-8") as f:
                f.write(output_text + "\n")
            self.stdout.write(self.style.SUCCESS(f"Saved metrics to {output_path}"))
