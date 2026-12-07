@echo off
setlocal
cd /d "%~dp0.."

REM ====== Traffic test config ======
set USE_TEST_VIDEO=1
set TEST_VIDEO_STREAM=0
REM Put a traffic video here (fixed camera at intersection/highway):
set TEST_VIDEO_FILES=media\test_videos\traffic_target.mp4
set TEST_VIDEO_HOST=127.0.0.1
set TEST_VIDEO_PORT=9100
set CAPTURE_URL=http://%TEST_VIDEO_HOST%:%TEST_VIDEO_PORT%/capture
set TRAFFIC_CAPTURE_URL=http://%TEST_VIDEO_HOST%:%TEST_VIDEO_PORT%/capture
set TRAFFIC_OVERLAY_CAPTURE_URL=http://%TEST_VIDEO_HOST%:%TEST_VIDEO_PORT%/capture
set TRAFFIC_CAPTURE_URL=%CAPTURE_URL%
set TRAFFIC_OVERLAY_CAPTURE_URL=%CAPTURE_URL%

set SPEED_DISTANCE_M=8
set SPEED_LIMIT_KMH=60
set PARKING_SECONDS=180
set TRAFFIC_CONF=0.25
set TRAFFIC_MAX_DET=30
set TRACK_IOU=0.25
set TRACK_MAX_MISSES=8
set PARKING_MOVE_PX=6
set SPEED_COOLDOWN=4
set SPEED_MAX_SECONDS=6
set DISABLE_MODEL_SOURCE_CHECK=True
set MODEL_PROFILE=cpu_fast
set TRAFFIC_IMAGE_ENHANCE=0
set TRAFFIC_OVERLAY_IMGSZ=512

set TRAFFIC_OVERLAY_HOST=127.0.0.1
set TRAFFIC_OVERLAY_PORT=9200
set TRAFFIC_OVERLAY_URL=http://%TRAFFIC_OVERLAY_HOST%:%TRAFFIC_OVERLAY_PORT%/stream
set TRAFFIC_OVERLAY_FPS=20

echo Starting traffic test services...
echo Capture URL: %CAPTURE_URL%
start "" /b cmd /c "call %~dp0run_test_video_server.bat"
start "" /b cmd /c "call %~dp0run_server.bat"
start "" /b cmd /c "call %~dp0run_traffic_worker.bat"
start "" /b cmd /c "call %~dp0run_traffic_analytics_worker.bat"
start "" /b cmd /c "call %~dp0run_traffic_overlay.bat"

echo Traffic test started. Open http://127.0.0.1:8000/traffic/
pause
