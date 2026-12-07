@echo off
setlocal

cd /d %~dp0..

if not exist ".venv-traffic\Scripts\python.exe" (
  echo [ERROR] Missing virtual env python: .venv-traffic\Scripts\python.exe
  exit /b 1
)

echo [INFO] Starting drone MQTT bridge...
echo [INFO] You can override env vars: MQTT_BROKER MQTT_PORT MQTT_TOPIC DRONE_INGEST_API DRONE_INGEST_TOKEN

".venv-traffic\Scripts\python.exe" scripts\drone_mqtt_bridge.py %*

endlocal
