@echo off
setlocal
cd /d "%~dp0.."
call ".\.venv-traffic\Scripts\activate.bat"
if not defined TRAFFIC_MODEL_PATH if not defined MODEL_PROFILE set TRAFFIC_MODEL_PATH=models\yolov8n.pt
if "%TRAFFIC_OVERLAY_SHOW_LINES%"=="" set TRAFFIC_OVERLAY_SHOW_LINES=0
if "%TRAFFIC_OVERLAY_FPS%"=="" set TRAFFIC_OVERLAY_FPS=20
python tools\traffic_overlay_server.py

pause
