@echo off
setlocal
cd /d "%~dp0.."
call ".\.venv-traffic\Scripts\activate.bat"
if not defined TRAFFIC_MODEL_PATH if not defined MODEL_PROFILE set TRAFFIC_MODEL_PATH=models\yolov8n.pt
if not defined TRAFFIC_PROCESS_EVERY set TRAFFIC_PROCESS_EVERY=1.0
if not defined SPEED_DISTANCE_M set SPEED_DISTANCE_M=8
if not defined SPEED_LIMIT_KMH set SPEED_LIMIT_KMH=60
if not defined PARKING_SECONDS set PARKING_SECONDS=180
python tools\traffic_analytics_worker.py

pause
