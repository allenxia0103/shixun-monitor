@echo off
setlocal
cd /d "%~dp0.."

REM ====== Environment test config ======
set USE_TEST_VIDEO=1
set TEST_VIDEO_STREAM=0
set TEST_VIDEO_FILES=media\test_videos\environment_target.mp4
set TEST_VIDEO_HOST=127.0.0.1
set TEST_VIDEO_PORT=9100
set CAPTURE_URL=http://%TEST_VIDEO_HOST%:%TEST_VIDEO_PORT%/capture
set ENV_STREAM_URL=http://%TEST_VIDEO_HOST%:%TEST_VIDEO_PORT%/capture

set FIRE_CONF=0.55
set SMOKE_CONF=0.55
set ENV_PROCESS_EVERY=0.08
set ENV_OVERLAY_FPS=20
set ENV_WORKER_CONFIG_ENABLED=0

set TEMP_ENABLED=1
set TEMP_URL=http://127.0.0.1:9101/temperature
set TEMP_THRESHOLD_C=55

set ENV_CONFIG_ENABLED=1
set ENV_CONFIG_URL=http://127.0.0.1:8000/api/env-config/
set ENV_CONFIG_EVERY=10
set MODEL_PROFILE=cpu_fast
set ENV_IMAGE_ENHANCE=0
set ENV_IMGSZ=512

echo Starting environment test services...
start "" /b cmd /c "call %~dp0run_test_video_server.bat"
start "" /b cmd /c "call %~dp0run_temp_mock.bat"
start "" /b cmd /c "call %~dp0run_server.bat"
start "" /b cmd /c "call %~dp0run_environment_worker.bat"

echo Environment test started. Open http://127.0.0.1:8000/environment/
pause
