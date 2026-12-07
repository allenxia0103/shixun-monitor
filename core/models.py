from django.conf import settings
from django.db import models
from django.utils import timezone


class Region(models.Model):
    name = models.CharField(max_length=64, unique=True)
    code = models.CharField(max_length=32, unique=True)

    def __str__(self) -> str:
        return f"{self.name} ({self.code})"


class PoliceType(models.Model):
    name = models.CharField(max_length=64, unique=True)
    code = models.CharField(max_length=32, unique=True)

    def __str__(self) -> str:
        return f"{self.name} ({self.code})"


class Device(models.Model):
    STATUS_CHOICES = [
        ("online", "在线"),
        ("offline", "离线"),
        ("fault", "故障"),
    ]

    name = models.CharField(max_length=128)
    device_id = models.CharField(max_length=64, unique=True)
    region = models.ForeignKey(Region, on_delete=models.PROTECT, related_name="devices")
    police_type = models.ForeignKey(PoliceType, on_delete=models.PROTECT, related_name="devices")
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default="offline")
    ip_address = models.GenericIPAddressField(blank=True, null=True)
    stream_url = models.CharField(max_length=255, blank=True)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, blank=True, null=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, blank=True, null=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="devices_created",
    )
    last_seen = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.name} ({self.device_id})"


class Event(models.Model):
    LEVEL_CHOICES = [
        (1, "??"),
        (2, "??"),
        (3, "??"),
    ]
    TYPE_CHOICES = [
        ("crowd", "????"),
        ("intrusion", "????"),
        ("plate", "????"),
        ("speed", "Speed"),
        ("flow", "Flow"),
        ("parking", "Parking"),
        ("fire", "????"),
        ("smoke", "????"),
        ("temperature", "????"),
        ("face", "????"),
        ("entry", "????"),
        ("exit", "????"),
        ("fall", "????"),
        ("other", "??"),
    ]

    device = models.ForeignKey(Device, on_delete=models.CASCADE, related_name="events")
    event_type = models.CharField(max_length=32, choices=TYPE_CHOICES)
    level = models.PositiveSmallIntegerField(choices=LEVEL_CHOICES, default=1)
    confidence = models.DecimalField(max_digits=4, decimal_places=3, blank=True, null=True)
    object_label = models.CharField(max_length=64, blank=True)
    object_confidence = models.DecimalField(max_digits=4, decimal_places=3, blank=True, null=True)
    behavior_label = models.CharField(max_length=64, blank=True)
    behavior_confidence = models.DecimalField(max_digits=4, decimal_places=3, blank=True, null=True)
    extra = models.JSONField(blank=True, null=True)
    snapshot_url = models.CharField(max_length=255, blank=True)
    snapshot_file = models.FileField(upload_to="snapshots/", blank=True, null=True)
    occurred_at = models.DateTimeField(auto_now_add=True)
    acknowledged = models.BooleanField(default=False)
    is_false_alarm = models.BooleanField(default=False)
    handled_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        indexes = [
            models.Index(fields=["occurred_at"], name="event_occurred_idx"),
            models.Index(fields=["device", "occurred_at"], name="event_device_time_idx"),
            models.Index(fields=["event_type"], name="event_type_idx"),
            models.Index(fields=["level"], name="event_level_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.get_event_type_display()} - {self.get_level_display()}"


class PersonTrackFeature(models.Model):
    device = models.ForeignKey(Device, on_delete=models.CASCADE, related_name="person_track_features")
    event = models.OneToOneField(
        Event,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="track_feature",
    )
    identity_id = models.CharField(max_length=128, blank=True, db_index=True)
    track_id = models.CharField(max_length=64, blank=True, db_index=True)
    appearance_embedding = models.JSONField(default=list, blank=True)
    gait_embedding = models.JSONField(default=list, blank=True)
    face_embedding = models.JSONField(default=list, blank=True)
    fused_score = models.FloatField(blank=True, null=True)
    quality_score = models.FloatField(blank=True, null=True)
    source = models.CharField(max_length=32, default="event_report")
    extra = models.JSONField(blank=True, null=True)
    occurred_at = models.DateTimeField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["identity_id", "occurred_at"], name="track_feat_identity_time_idx"),
            models.Index(fields=["track_id", "occurred_at"], name="track_feat_track_time_idx"),
            models.Index(fields=["device", "occurred_at"], name="track_feat_device_time_idx"),
        ]

    def __str__(self) -> str:
        return f"PersonTrackFeature({self.identity_id or self.track_id or self.id})"


class Recording(models.Model):
    LEVEL_CHOICES = Event.LEVEL_CHOICES

    device = models.ForeignKey(Device, on_delete=models.CASCADE, related_name="recordings")
    source_event = models.ForeignKey(
        Event, on_delete=models.SET_NULL, null=True, blank=True, related_name="recordings"
    )
    level = models.PositiveSmallIntegerField(choices=LEVEL_CHOICES, default=1)
    start_time = models.DateTimeField()
    end_time = models.DateTimeField()
    file_path = models.CharField(max_length=255)
    is_key = models.BooleanField(default=False)
    retention_days = models.PositiveIntegerField(default=30)
    expire_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["start_time"], name="recording_start_idx"),
            models.Index(fields=["expire_at"], name="recording_expire_idx"),
            models.Index(fields=["device", "start_time"], name="recording_device_time_idx"),
            models.Index(fields=["level"], name="recording_level_idx"),
            models.Index(fields=["is_key"], name="recording_is_key_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.device.name} {self.start_time:%Y-%m-%d %H:%M}"


class EnvConfig(models.Model):
    fire_conf = models.FloatField(default=0.6)
    smoke_conf = models.FloatField(default=0.6)
    temp_threshold_c = models.FloatField(default=55.0)
    temp_enabled = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Environment Config"
        verbose_name_plural = "Environment Config"

    def __str__(self) -> str:
        return f"EnvConfig(fire={self.fire_conf}, smoke={self.smoke_conf}, temp={self.temp_threshold_c})"


class WorkerConfig(models.Model):
    SCOPE_CHOICES = [
        ("traffic", "Traffic"),
        ("environment", "Environment"),
        ("personnel", "Personnel"),
        ("platform", "Platform"),
    ]

    scope = models.CharField(max_length=32, unique=True, choices=SCOPE_CHOICES)
    payload = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Worker Config"
        verbose_name_plural = "Worker Config"

    def __str__(self) -> str:
        return f"WorkerConfig(scope={self.scope})"


class IngestSecurityCheckLog(models.Model):
    OVERALL_CHOICES = [
        ("pass", "Pass"),
        ("warn", "Warn"),
        ("fail", "Fail"),
    ]

    triggered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="ingest_security_checks",
    )
    source = models.CharField(max_length=32, default="manual_console")
    overall = models.CharField(max_length=8, choices=OVERALL_CHOICES, default="warn")
    pass_count = models.PositiveIntegerField(default=0)
    warn_count = models.PositiveIntegerField(default=0)
    fail_count = models.PositiveIntegerField(default=0)
    snapshot = models.JSONField(default=dict, blank=True)
    checks = models.JSONField(default=list, blank=True)
    client_ip = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        indexes = [
            models.Index(fields=["overall", "created_at"], name="ingest_sec_overall_time_idx"),
            models.Index(fields=["source", "created_at"], name="ingest_sec_source_time_idx"),
        ]

    def __str__(self) -> str:
        return f"IngestSecurityCheckLog({self.overall}@{self.created_at:%Y-%m-%d %H:%M:%S})"


class EdgeNode(models.Model):
    STATUS_CHOICES = [
        ("online", "Online"),
        ("offline", "Offline"),
        ("fault", "Fault"),
    ]

    node_id = models.CharField(max_length=64, unique=True)
    name = models.CharField(max_length=128, blank=True)
    host = models.CharField(max_length=128, blank=True)
    ip_address = models.GenericIPAddressField(blank=True, null=True)
    version = models.CharField(max_length=64, blank=True)
    runtime = models.CharField(max_length=64, blank=True)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default="offline")
    capabilities = models.JSONField(default=list, blank=True)
    extra = models.JSONField(blank=True, null=True)
    registered_at = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(blank=True, null=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["status"], name="edge_node_status_idx"),
            models.Index(fields=["last_seen"], name="edge_node_last_seen_idx"),
        ]

    def __str__(self) -> str:
        return f"EdgeNode({self.node_id})"


class EdgeNodeAlert(models.Model):
    ALERT_TYPE_CHOICES = [
        ("offline", "Offline"),
        ("stale", "Stale"),
        ("recovered", "Recovered"),
        ("fault", "Fault"),
    ]
    LEVEL_CHOICES = Event.LEVEL_CHOICES

    node = models.ForeignKey(EdgeNode, on_delete=models.CASCADE, related_name="alerts")
    alert_type = models.CharField(max_length=16, choices=ALERT_TYPE_CHOICES)
    level = models.PositiveSmallIntegerField(choices=LEVEL_CHOICES, default=1)
    from_status = models.CharField(max_length=16, blank=True)
    to_status = models.CharField(max_length=16)
    source = models.CharField(max_length=32, default="runtime")
    message = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        indexes = [
            models.Index(fields=["node", "created_at"], name="edge_alert_node_time_idx"),
            models.Index(fields=["alert_type"], name="edge_alert_type_idx"),
            models.Index(fields=["created_at"], name="edge_alert_created_idx"),
        ]

    def __str__(self) -> str:
        return f"EdgeNodeAlert({self.node.node_id}:{self.alert_type})"


class TemperatureReading(models.Model):
    SOURCE_CHOICES = [
        ("real", "Real"),
        ("mock", "Mock"),
        ("api", "API"),
    ]

    device = models.ForeignKey(
        Device,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="temperature_readings",
    )
    camera_device_id = models.CharField(max_length=64, db_index=True)
    temperature_c = models.FloatField()
    source = models.CharField(max_length=16, choices=SOURCE_CHOICES, default="real")
    extra = models.JSONField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        indexes = [
            models.Index(fields=["camera_device_id", "created_at"], name="temp_camdev_time_idx"),
            models.Index(fields=["created_at"], name="temp_created_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.camera_device_id} {self.temperature_c:.1f}C"


class DroneDevice(models.Model):
    STATUS_CHOICES = [
        ("online", "Online"),
        ("offline", "Offline"),
        ("fault", "Fault"),
    ]

    name = models.CharField(max_length=128)
    drone_id = models.CharField(max_length=64, unique=True)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default="offline")
    region = models.ForeignKey(
        Region, on_delete=models.SET_NULL, null=True, blank=True, related_name="drones"
    )
    stream_url = models.CharField(max_length=255, blank=True)
    pilot_name = models.CharField(max_length=64, blank=True)
    home_latitude = models.DecimalField(max_digits=9, decimal_places=6, blank=True, null=True)
    home_longitude = models.DecimalField(max_digits=9, decimal_places=6, blank=True, null=True)
    battery_pct = models.FloatField(blank=True, null=True)
    last_seen = models.DateTimeField(blank=True, null=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="drones_created",
    )
    extra = models.JSONField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["status"], name="drone_status_idx"),
            models.Index(fields=["last_seen"], name="drone_last_seen_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.drone_id})"


class DroneTelemetry(models.Model):
    SOURCE_CHOICES = [
        ("sdk", "SDK"),
        ("mock", "Mock"),
        ("manual", "Manual"),
    ]

    drone = models.ForeignKey(DroneDevice, on_delete=models.CASCADE, related_name="telemetry")
    latitude = models.DecimalField(max_digits=10, decimal_places=7)
    longitude = models.DecimalField(max_digits=10, decimal_places=7)
    altitude_m = models.FloatField(blank=True, null=True)
    speed_mps = models.FloatField(blank=True, null=True)
    heading_deg = models.FloatField(blank=True, null=True)
    battery_pct = models.FloatField(blank=True, null=True)
    source = models.CharField(max_length=16, choices=SOURCE_CHOICES, default="sdk")
    extra = models.JSONField(blank=True, null=True)
    captured_at = models.DateTimeField(default=timezone.now, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["drone", "captured_at"], name="drone_tm_drone_time_idx"),
            models.Index(fields=["captured_at"], name="drone_tm_time_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.drone.drone_id} @ {self.captured_at:%Y-%m-%d %H:%M:%S}"


class UserProfile(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile"
    )
    phone = models.CharField(max_length=20, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"{self.user.username} ({self.phone})"
