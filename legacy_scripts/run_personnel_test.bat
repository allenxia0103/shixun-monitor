@echo off
setlocal
cd /d "%~dp0.."

REM ====== Personnel test config ======
set TEST_VIDEO_STREAM=0
set TEST_VIDEO_FILES=media\test_videos\personnel_target.mp4
set TEST_VIDEO_HOST=127.0.0.1
set TEST_VIDEO_PORT=9100
set PERSONNEL_CAPTURE_URL=http://%TEST_VIDEO_HOST%:%TEST_VIDEO_PORT%/capture
set PERSONNEL_STREAM_URL=http://%TEST_VIDEO_HOST%:%TEST_VIDEO_PORT%/capture
set CAPTURE_URL=http://%TEST_VIDEO_HOST%:%TEST_VIDEO_PORT%/capture
set USE_TEST_VIDEO=1
set PERSONNEL_DEVICE_ID=CAM-001
set PERSONNEL_PROCESS_EVERY=0.08
set PERSONNEL_OVERLAY_FPS=20
set PERSONNEL_CONFIG_ENABLED=0
set MODEL_PROFILE=cpu_fast
set PERSONNEL_IMAGE_ENHANCE=0
set PERSONNEL_IMGSZ=512

REM Ensure OpenCV face cascade path is ASCII-safe
set CASCADE_SRC=%CD%\tools\haarcascade_frontalface_default.xml
set CASCADE_DST=%TEMP%\haarcascade_frontalface_default.xml
if not exist "%CASCADE_DST%" copy /Y "%CASCADE_SRC%" "%CASCADE_DST%" >nul
set FACE_CASCADE_PATH=%CASCADE_DST%

REM Optional tuning (uncomment if needed)
REM set ENTRY_LINE=0.1,0.6,0.9,0.6
REM set ENTRY_SIDE=positive
REM set FALL_ASPECT=1.1
REM set FALL_FRAMES=2

echo Starting personnel test services...
start "" /b cmd /c "call %~dp0run_test_video_server.bat"
start "" /b cmd /c "call %~dp0run_server.bat"
start "" /b cmd /c "call %~dp0run_personnel_worker.bat"

echo Personnel test started. Open http://127.0.0.1:8000/personnel/
echo Video source: media\test_videos\personnel_target.mp4
pause
