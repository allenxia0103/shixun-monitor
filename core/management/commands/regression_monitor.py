import json
import os
import time
from statistics import mean

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db.models import Count
from django.test import Client
from django.utils import timezone

from core.maintenance import is_copy_required, recording_abs_path, recording_copy_abs_path
from core.models import Event, Recording


def _percentile(values, ratio: float) -> float:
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
    probe_username = "regression_probe_user"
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
    help = "Continuous regression monitor (24h/72h) for API stability and event/storage quality."

    def add_arguments(self, parser):
        parser.add_argument("--hours", type=int, default=24, help="Observe recent window hours.")
        parser.add_argument("--samples", type=int, default=5, help="Probe count per API endpoint.")
        parser.add_argument("--cycles", type=int, default=1, help="Run cycles for continuous monitor.")
        parser.add_argument(
            "--interval-seconds",
            type=int,
            default=3600,
            help="Sleep seconds between cycles when cycles > 1.",
        )
        parser.add_argument(
            "--output",
            type=str,
            default="",
            help="Optional jsonl output path (append mode).",
        )

    def _collect_snapshot(self, hours: int, samples: int) -> dict:
        now = timezone.now()
        window_start = now - timezone.timedelta(hours=hours)

        probe_user = _resolve_probe_user()

        client = Client()
        client.force_login(probe_user)
        endpoints = [
            "/api/devices/",
            "/api/events/?page_size=100",
            "/api/recordings/?page_size=30",
            "/api/traffic/stats/",
        ]

        endpoint_latencies = {ep: [] for ep in endpoints}
        endpoint_fail = {ep: 0 for ep in endpoints}
        all_latencies = []
        total_fail = 0

        for ep in endpoints:
            for _ in range(samples):
                t0 = time.perf_counter()
                response = client.get(ep, HTTP_HOST="localhost")
                latency_ms = (time.perf_counter() - t0) * 1000.0
                endpoint_latencies[ep].append(latency_ms)
                all_latencies.append(latency_ms)
                if response.status_code >= 300:
                    endpoint_fail[ep] += 1
                    total_fail += 1

        total_requests = max(1, len(endpoints) * samples)
        success_rate = round((total_requests - total_fail) * 100.0 / total_requests, 2)

        window_events = Event.objects.filter(occurred_at__gte=window_start)
        total_events = window_events.count()
        handled_events = window_events.filter(acknowledged=True).count()
        false_events = window_events.filter(is_false_alarm=True).count()
        false_alarm_rate = round(false_events * 100.0 / handled_events, 2) if handled_events else 0.0

        resolved_seconds = []
        for item in window_events.filter(handled_at__isnull=False).only("occurred_at", "handled_at")[:5000]:
            if item.occurred_at and item.handled_at and item.handled_at >= item.occurred_at:
                resolved_seconds.append((item.handled_at - item.occurred_at).total_seconds())
        avg_resolve_seconds = round(mean(resolved_seconds), 2) if resolved_seconds else 0.0
        p95_resolve_seconds = round(_percentile(resolved_seconds, 0.95), 2) if resolved_seconds else 0.0

        type_rows = list(
            window_events.values("event_type").annotate(total=Count("id")).order_by("-total", "event_type")[:8]
        )
        type_counts = {row["event_type"]: row["total"] for row in type_rows}

        window_recordings = list(
            Recording.objects.select_related("device").filter(start_time__gte=window_start)[:5000]
        )
        rec_total = len(window_recordings)
        rec_missing_primary = 0
        rec_missing_copy = 0
        rec_copy_required = 0
        for rec in window_recordings:
            abs_path = recording_abs_path(rec)
            if not abs_path or not os.path.exists(abs_path):
                rec_missing_primary += 1
            if is_copy_required(int(rec.level or 1)):
                rec_copy_required += 1
                copy_abs = recording_copy_abs_path(rec)
                if not copy_abs or not os.path.exists(copy_abs):
                    rec_missing_copy += 1

        return {
            "generated_at": now.isoformat(),
            "window_hours": hours,
            "window_start": window_start.isoformat(),
            "window_end": now.isoformat(),
            "api_probe": {
                "samples_per_endpoint": samples,
                "success_rate_pct": success_rate,
                "overall_p50_ms": round(_percentile(all_latencies, 0.5), 2),
                "overall_p95_ms": round(_percentile(all_latencies, 0.95), 2),
                "overall_avg_ms": round(mean(all_latencies), 2) if all_latencies else 0.0,
                "by_endpoint": {
                    ep: {
                        "fail_count": endpoint_fail[ep],
                        "p50_ms": round(_percentile(endpoint_latencies[ep], 0.5), 2),
                        "p95_ms": round(_percentile(endpoint_latencies[ep], 0.95), 2),
                        "avg_ms": round(mean(endpoint_latencies[ep]), 2)
                        if endpoint_latencies[ep]
                        else 0.0,
                    }
                    for ep in endpoints
                },
            },
            "events": {
                "total": total_events,
                "handled": handled_events,
                "false_alarm": false_events,
                "false_alarm_rate_pct": false_alarm_rate,
                "avg_resolve_seconds": avg_resolve_seconds,
                "p95_resolve_seconds": p95_resolve_seconds,
                "top_types": type_counts,
            },
            "recordings": {
                "total": rec_total,
                "missing_primary": rec_missing_primary,
                "missing_primary_pct": round(rec_missing_primary * 100.0 / rec_total, 2)
                if rec_total
                else 0.0,
                "copy_required": rec_copy_required,
                "missing_copy": rec_missing_copy,
                "missing_copy_pct": round(rec_missing_copy * 100.0 / rec_copy_required, 2)
                if rec_copy_required
                else 0.0,
            },
        }

    def handle(self, *args, **options):
        hours = max(1, min(int(options["hours"]), 24 * 30))
        samples = max(1, min(int(options["samples"]), 100))
        cycles = max(1, min(int(options["cycles"]), 2000))
        interval_seconds = max(1, int(options["interval_seconds"]))
        output_path = (options.get("output") or "").strip()

        if output_path:
            out_dir = os.path.dirname(output_path)
            if out_dir:
                os.makedirs(out_dir, exist_ok=True)

        for idx in range(cycles):
            snapshot = self._collect_snapshot(hours=hours, samples=samples)
            output_text = json.dumps(snapshot, ensure_ascii=False, indent=2)
            self.stdout.write(output_text)

            if output_path:
                with open(output_path, "a", encoding="utf-8") as fp:
                    fp.write(json.dumps(snapshot, ensure_ascii=False) + "\n")

            if idx < cycles - 1:
                self.stdout.write(
                    self.style.WARNING(
                        f"[{idx + 1}/{cycles}] sleeping {interval_seconds}s before next cycle..."
                    )
                )
                time.sleep(interval_seconds)

        if output_path:
            self.stdout.write(self.style.SUCCESS(f"Saved monitor snapshots to {output_path}"))
