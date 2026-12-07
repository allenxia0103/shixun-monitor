@echo off
setlocal
cd /d "%~dp0.."
call .\.venv-traffic\Scripts\activate
if "%FIRE_SMOKE_MODEL_PATH%"=="" if not defined MODEL_PROFILE set FIRE_SMOKE_MODEL_PATH=models\fire_smoke.pt
set FIRE_CLASS_IDS=0
set SMOKE_CLASS_IDS=1
if "%ESP32_CAM_IP%"=="" set ESP32_CAM_IP=172.22.14.90
if "%CAPTURE_URL%"=="" set CAPTURE_URL=http://%ESP32_CAM_IP%:81/capture
if "%ENV_PROCESS_EVERY%"=="" set ENV_PROCESS_EVERY=0.08
if "%FIRE_CONF%"=="" set FIRE_CONF=0.6
if "%SMOKE_CONF%"=="" set SMOKE_CONF=0.6
if "%ENV_OVERLAY_FPS%"=="" set ENV_OVERLAY_FPS=20
if "%ENV_WORKER_CONFIG_ENABLED%"=="" set ENV_WORKER_CONFIG_ENABLED=0
if "%ENV_OVERLAY_FIRE_CONF%"=="" set ENV_OVERLAY_FIRE_CONF=0.20
if "%ENV_OVERLAY_SMOKE_CONF%"=="" set ENV_OVERLAY_SMOKE_CONF=0.20
if "%ENV_OVERLAY_MIN_CONF%"=="" set ENV_OVERLAY_MIN_CONF=0.15
if "%ENV_OVERLAY_FALLBACK_IMGSZ%"=="" set ENV_OVERLAY_FALLBACK_IMGSZ=960
if "%ENV_OVERLAY_RAW_FALLBACK%"=="" set ENV_OVERLAY_RAW_FALLBACK=1
python tools\environment_worker.py
pause
