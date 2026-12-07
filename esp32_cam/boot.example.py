import network
import time

SSID = "YOUR_WIFI_SSID"
PASSWORD = "YOUR_WIFI_PASSWORD"

CONNECT_TIMEOUT_SEC = 15
RETRY_INTERVAL_SEC = 3
# 0 means retry forever until WiFi is connected.
MAX_RETRIES = 0

FAIL_STATUSES = tuple(
    status
    for status in (
        getattr(network, "STAT_WRONG_PASSWORD", None),
        getattr(network, "STAT_NO_AP_FOUND", None),
        getattr(network, "STAT_CONNECT_FAIL", None),
    )
    if status is not None
)


def _wait_for_wifi(wlan, timeout_sec):
    for _ in range(timeout_sec):
        if wlan.isconnected():
            return True
        if wlan.status() in FAIL_STATUSES:
            return False
        time.sleep(1)
    return wlan.isconnected()


def connect_wifi():
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)

    if wlan.isconnected():
        print("WiFi connected:", wlan.isconnected())
        print("IP:", wlan.ifconfig()[0])
        return wlan

    attempt = 0
    while True:
        attempt += 1
        print("Connecting WiFi... attempt", attempt)
        try:
            wlan.disconnect()
        except Exception:
            pass

        wlan.connect(SSID, PASSWORD)
        if _wait_for_wifi(wlan, CONNECT_TIMEOUT_SEC):
            break

        print("WiFi connect failed, status:", wlan.status())

        if MAX_RETRIES > 0 and attempt >= MAX_RETRIES:
            break
        time.sleep(RETRY_INTERVAL_SEC)

    print("WiFi connected:", wlan.isconnected())
    if wlan.isconnected():
        print("IP:", wlan.ifconfig()[0])
    return wlan


wlan = connect_wifi()
if not wlan.isconnected():
    print("WiFi unavailable, main.py will not start.")
    raise SystemExit

