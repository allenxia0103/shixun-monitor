from django.contrib import admin

from .models import (
    Device,
    DroneDevice,
    DroneTelemetry,
    Event,
    IngestSecurityCheckLog,
    PersonTrackFeature,
    PoliceType,
    Recording,
    Region,
    TemperatureReading,
    WorkerConfig,
)


@admin.register(Region)
class RegionAdmin(admin.ModelAdmin):
    list_display = ("name", "code")
    search_fields = ("name", "code")


@admin.register(PoliceType)
class PoliceTypeAdmin(admin.ModelAdmin):
    list_display = ("name", "code")
    search_fields = ("name", "code")


@admin.register(Device)
class DeviceAdmin(admin.ModelAdmin):
    list_display = ("name", "device_id", "region", "police_type", "status")
    list_filter = ("status", "region", "police_type")
    search_fields = ("name", "device_id")


@admin.register(Event)
class EventAdmin(admin.ModelAdmin):
    list_display = (
        "device",
        "event_type",
        "level",
        "acknowledged",
        "is_false_alarm",
        "occurred_at",
    )
    list_filter = ("event_type", "level", "acknowledged", "is_false_alarm")
    search_fields = ("device__name", "device__device_id")


@admin.register(PersonTrackFeature)
class PersonTrackFeatureAdmin(admin.ModelAdmin):
    list_display = ("identity_id", "track_id", "device", "occurred_at", "source")
    list_filter = ("source",)
    search_fields = ("identity_id", "track_id", "device__name", "device__device_id")


@admin.register(Recording)
class RecordingAdmin(admin.ModelAdmin):
    list_display = ("device", "level", "is_key", "start_time", "end_time")
    list_filter = ("level", "is_key")


@admin.register(WorkerConfig)
class WorkerConfigAdmin(admin.ModelAdmin):
    list_display = ("scope", "updated_at")
    search_fields = ("scope",)


@admin.register(IngestSecurityCheckLog)
class IngestSecurityCheckLogAdmin(admin.ModelAdmin):
    list_display = (
        "overall",
        "source",
        "pass_count",
        "warn_count",
        "fail_count",
        "triggered_by",
        "created_at",
    )
    list_filter = ("overall", "source")
    search_fields = ("source", "triggered_by__username", "client_ip")
    readonly_fields = ("created_at",)


@admin.register(TemperatureReading)
class TemperatureReadingAdmin(admin.ModelAdmin):
    list_display = ("camera_device_id", "temperature_c", "source", "created_at")
    list_filter = ("source",)
    search_fields = ("camera_device_id", "device__name", "device__device_id")


@admin.register(DroneDevice)
class DroneDeviceAdmin(admin.ModelAdmin):
    list_display = ("name", "drone_id", "status", "region", "pilot_name", "last_seen")
    list_filter = ("status", "region")
    search_fields = ("name", "drone_id", "pilot_name")


@admin.register(DroneTelemetry)
class DroneTelemetryAdmin(admin.ModelAdmin):
    list_display = (
        "drone",
        "latitude",
        "longitude",
        "altitude_m",
        "speed_mps",
        "battery_pct",
        "source",
        "captured_at",
    )
    list_filter = ("source", "drone")
    search_fields = ("drone__name", "drone__drone_id")
