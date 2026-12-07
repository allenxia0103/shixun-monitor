@echo off
setlocal EnableExtensions

if /I "%~1"=="__server" goto __server
if /I "%~1"=="__video_file" goto __video_file
if /I "%~1"=="__video_url" goto __video_url
if /I "%~1"=="__traffic_worker" goto __traffic_worker
if /I "%~1"=="__traffic_analytics" goto __traffic_analytics
if /I "%~1"=="__traffic_overlay" goto __traffic_overlay
if /I "%~1"=="__environment_worker" goto __environment_worker
if /I "%~1"=="__personnel_worker" goto __personnel_worker
if /I "%~1"=="__temp_mock" goto __temp_mock

cd /d "%~dp0.."
set "ROOT_DIR=%CD%"
set "PYTHON_EXE=%ROOT_DIR%\.venv-traffic\Scripts\python.exe"

if not exist "%PYTHON_EXE%" (
  echo [ERROR] Missing virtual env python: %PYTHON_EXE%
  pause
  exit /b 1
)

REM ====== Cleanup stale Python workers from previous runs ======
powershell -NoProfile -Command ^
  "Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'python.exe' -and (($_.CommandLine -match 'manage.py runserver') -or ($_.CommandLine -match 'tools\\\\video_capture_server.py') -or ($_.CommandLine -match 'tools\\\\traffic_worker.py') -or ($_.CommandLine -match 'tools\\\\traffic_analytics_worker.py') -or ($_.CommandLine -match 'tools\\\\traffic_overlay_server.py') -or ($_.CommandLine -match 'tools\\\\environment_worker.py') -or ($_.CommandLine -match 'tools\\\\personnel_worker.py') -or ($_.CommandLine -match 'tools\\\\temp_mock_server.py')) } | ForEach-Object { try { Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop } catch {} }" >nul 2>nul
REM Kill stale listeners on service ports in case previous workers were started outside this script.
powershell -NoProfile -Command ^
  "$ports=@(8000,9100,9101,9102,9103,9200,9302,9303); Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object { $ports -contains $_.LocalPort } | Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object { try { Stop-Process -Id $_ -Force -ErrorAction Stop } catch {} }" >nul 2>nul
timeout /t 1 >nul

REM ====== Unified config ======
set "DEVICE_ID=CAM-001"
set "TRAFFIC_DEVICE_ID=CAM-002"
set "ENV_DEVICE_ID=CAM-003"
set "PERSONNEL_DEVICE_ID=CAM-004"
if "%ESP32_CAM_IP%"=="" set "ESP32_CAM_IP=172.22.14.90"
set "CAPTURE_URL=http://%ESP32_CAM_IP%:81/capture"
REM Set INGEST_API_TOKEN and INGEST_API_TOKENS in .env or the calling environment.
if defined INGEST_API_TOKEN if not defined INGEST_API_TOKENS set "INGEST_API_TOKENS=%INGEST_API_TOKEN%"
set "EVENT_INGEST_TOKEN=%INGEST_API_TOKEN%"
set "INGEST_TOKEN=%INGEST_API_TOKEN%"
set "INGEST_REQUIRE_AUTH=1"
set "DJANGO_ENV_FILE_OVERRIDE=0"

set "TEMP_ENABLED=0"
set "TEMP_URL=http://127.0.0.1:9101/temperature"
set "USE_TEST_TEMP=0"
set "TEMP_MOCK_MIN=45"
set "TEMP_MOCK_MAX=75"
set "TEMP_MOCK_MODE=sine"
set "TEMP_MOCK_PERIOD=90"

set "SPEED_DISTANCE_M=8"
set "SPEED_LIMIT_KMH=60"
set "PARKING_SECONDS=180"
set "TRAFFIC_CONF=0.25"
set "TRAFFIC_MAX_DET=30"
set "OCR_BACKEND=ensemble"
set "PLATE_CONF=0.10"
set "PLATE_IMGSZ=1600"
set "PLATE_OCR_CONF=0.12"
set "OCR_CONF=%PLATE_OCR_CONF%"
set "PLATE_ENABLE_VOTE=0"
set "PLATE_VOTE_MIN_COUNT=2"
set "PLATE_MODE=cn"
set "PLATE_REGION_HINT=ZJB"
set "PLATE_FORCE_REGION_HINT=1"
set "PLATE_CANDIDATE_TAILS="
set "PLATE_DEMO_FORCE_CANDIDATE=0"
set "PLATE_CORRECTION_MAP="
set "PLATE_MIN_LEN=6"
set "PLATE_MAX_LEN=8"
set "PLATE_REQUIRE_ALPHA=1"
set "PLATE_REQUIRE_DIGIT=1"
set "PLATE_MIN_ALPHA_COUNT=2"
set "PLATE_MIN_DIGIT_COUNT=2"
set "PLATE_CN_TAIL_REQUIRE_ALPHA=1"
set "PLATE_CN_TAIL_MIN_DIGITS=2"
set "PLATE_STABLE_MIN_COUNT=1"
set "PLATE_TEXT_CONFIRM_COUNT=1"
set "PLATE_TEXT_CONFIRM_WINDOW=8"
set "PLATE_REGION_LOCK=1"
set "PLATE_REGION_LOCK_STRICT=0"
set "PLATE_REGION_ALIAS_LEADS=E,F,B,8"
set "PLATE_COOLDOWN=120"
set "PLATE_MIN_AREA=900"
set "PLATE_TOPK=8"
set "PLATE_MIN_Y_RATIO=0.18"
set "PLATE_REQUIRE_VEHICLE_ASSOC=1"
set "PLATE_VEHICLE_MODEL_PATH=%ROOT_DIR%\models\yolov8n.pt"
set "PLATE_VEHICLE_CONF=0.22"
set "PLATE_VEHICLE_IMGSZ=960"
set "PLATE_VEHICLE_CLASSES=2,3,5,7"
set "PLATE_VEHICLE_PAD_RATIO=0.10"
set "PLATE_ASSOC_MIN_REL_Y=0.35"
set "PLATE_ASSOC_MAX_REL_Y=1.05"
set "PLATE_ASSOC_MIN_AREA_RATIO=0.0012"
set "PLATE_ASSOC_MAX_AREA_RATIO=0.20"
set "TRACK_IOU=0.25"
set "TRACK_MAX_MISSES=8"
set "PARKING_MOVE_PX=6"
set "SPEED_COOLDOWN=4"
set "SPEED_MAX_SECONDS=6"
set "MODEL_PROFILE=cpu_fast"
set "TRAFFIC_IMAGE_ENHANCE=0"
set "PERSONNEL_IMAGE_ENHANCE=0"
set "ENV_IMAGE_ENHANCE=0"
set "TRAFFIC_OVERLAY_FPS=20"
set "ENV_OVERLAY_FPS=20"
set "PERSONNEL_OVERLAY_FPS=20"
set "ENV_PROCESS_EVERY=0.08"
set "PERSONNEL_PROCESS_EVERY=0.08"
set "TRAFFIC_OVERLAY_IMGSZ=512"
set "ENV_IMGSZ=512"
set "PERSONNEL_IMGSZ=512"
set "POSE_IMGSZ=512"
set "PERSONNEL_MAX_DET=18"
set "ENV_WORKER_CONFIG_ENABLED=0"
set "PERSONNEL_CONFIG_ENABLED=0"
set "TRAFFIC_OVERLAY_SHOW_LINES=0"
set "ENV_OVERLAY_FIRE_CONF=0.20"
set "ENV_OVERLAY_SMOKE_CONF=0.20"
set "ENV_OVERLAY_MIN_CONF=0.15"
set "ENV_OVERLAY_FALLBACK_IMGSZ=960"
set "ENV_OVERLAY_RAW_FALLBACK=1"
set "FIRE_CLASS_IDS=0"
set "SMOKE_CLASS_IDS=1"
set "CASCADE_SRC=%ROOT_DIR%\tools\haarcascade_frontalface_default.xml"
set "CASCADE_DST=%TEMP%\haarcascade_frontalface_default.xml"
if not exist "%CASCADE_DST%" copy /Y "%CASCADE_SRC%" "%CASCADE_DST%" >nul
set "FACE_CASCADE_PATH=%CASCADE_DST%"
set "FACE_ENABLED=1"
set "DISABLE_MODEL_SOURCE_CHECK=True"

REM ====== Demo video sources ======
set "DEMO_MODE=%DEMO_MODE%"
if "%DEMO_MODE%"=="" (
  if "%USE_TEST_VIDEO%"=="1" (
    set "DEMO_MODE=hybrid"
  ) else (
    set "DEMO_MODE=real"
  )
)
if /I "%DEMO_MODE%"=="real" (
  set "USE_TEST_VIDEO=0"
) else if /I "%DEMO_MODE%"=="hybrid" (
  set "USE_TEST_VIDEO=1"
) else if /I "%DEMO_MODE%"=="test" (
  set "USE_TEST_VIDEO=1"
) else (
  echo [WARN] Unknown DEMO_MODE=%DEMO_MODE%, fallback to real.
  set "DEMO_MODE=real"
  set "USE_TEST_VIDEO=0"
)

set "TEST_VIDEO_HOST=127.0.0.1"
set "TEST_VIDEO_URLS=http://download.openalpr.com/bench/720p.mp4"

set "TRAFFIC_TEST_VIDEO_FILE=%ROOT_DIR%\media\test_videos\traffic_target.mp4"
set "PERSONNEL_TEST_VIDEO_FILE=%ROOT_DIR%\media\test_videos\personnel_target.mp4"
set "ENV_TEST_VIDEO_FILE=%ROOT_DIR%\media\test_videos\environment_target.mp4"

if not exist "%TRAFFIC_TEST_VIDEO_FILE%" set "TRAFFIC_TEST_VIDEO_FILE="
if not exist "%PERSONNEL_TEST_VIDEO_FILE%" set "PERSONNEL_TEST_VIDEO_FILE="
if not exist "%ENV_TEST_VIDEO_FILE%" set "ENV_TEST_VIDEO_FILE="

set "TRAFFIC_VIDEO_PORT=9100"
set "PERSONNEL_VIDEO_PORT=9102"
set "ENV_VIDEO_PORT=9103"

set "TRAFFIC_OVERLAY_HOST=127.0.0.1"
set "TRAFFIC_OVERLAY_PORT=9200"
set "TRAFFIC_OVERLAY_URL=http://%TRAFFIC_OVERLAY_HOST%:%TRAFFIC_OVERLAY_PORT%/stream"
set "TRAFFIC_OVERLAY_INPUT_MODE=stream"
set "TRAFFIC_OVERLAY_STREAM_URL=http://%ESP32_CAM_IP%:81/stream"
set "TRAFFIC_OVERLAY_STREAM_RECONNECT_SECONDS=2.0"
set "TRAFFIC_INPUT_MODE=stream"
set "TRAFFIC_STREAM_URL=http://%ESP32_CAM_IP%:81/stream"
set "TRAFFIC_CAPTURE_URL=http://%ESP32_CAM_IP%:81/capture"
set "TRAFFIC_OVERLAY_CAPTURE_URL=%TRAFFIC_CAPTURE_URL%"
set "TRAFFIC_PROCESS_EVERY=0.12"
set "TRAFFIC_STREAM_RECONNECT_SECONDS=2.0"
set "ENV_INPUT_MODE=stream"
set "ENV_STREAM_URL=http://%ESP32_CAM_IP%:81/stream"
set "ENV_CAPTURE_URL=http://%ESP32_CAM_IP%:81/capture"
set "ENV_PROCESS_EVERY=0.12"
set "ENV_STREAM_RECONNECT_SECONDS=2.0"
set "PERSONNEL_INPUT_MODE=stream"
set "PERSONNEL_STREAM_URL=http://%ESP32_CAM_IP%:81/stream"
set "PERSONNEL_CAPTURE_URL=http://%ESP32_CAM_IP%:81/capture"
set "PERSONNEL_PROCESS_EVERY=0.10"
set "PERSONNEL_STREAM_RECONNECT_SECONDS=2.0"

REM ====== Runtime profile ======
if "%RUN_PROFILE%"=="" set "RUN_PROFILE=lite"
if /I "%RUN_PROFILE%"=="lite" (
  echo [INFO] RUN_PROFILE=lite ^(lower CPU/GPU load^)
  set "OMP_NUM_THREADS=1"
  set "MKL_NUM_THREADS=1"
  set "OPENBLAS_NUM_THREADS=1"
  set "NUMEXPR_NUM_THREADS=1"

  set "TRAFFIC_INPUT_MODE=capture"
  set "ENV_INPUT_MODE=capture"
  set "PERSONNEL_INPUT_MODE=capture"
  set "TRAFFIC_OVERLAY_INPUT_MODE=capture"

  set "TRAFFIC_OVERLAY_FPS=8"
  set "ENV_OVERLAY_FPS=6"
  set "PERSONNEL_OVERLAY_FPS=18"

  set "TRAFFIC_PROCESS_EVERY=0.35"
  set "ENV_PROCESS_EVERY=0.40"
  set "PERSONNEL_PROCESS_EVERY=0.08"

  set "TRAFFIC_MAX_DET=18"
  set "PERSONNEL_MAX_DET=10"
  set "TRAFFIC_OVERLAY_IMGSZ=416"
  set "ENV_IMGSZ=384"
  set "PERSONNEL_IMGSZ=320"
  set "POSE_IMGSZ=320"
  set "PLATE_IMGSZ=960"
  set "PLATE_VEHICLE_IMGSZ=640"
  set "ENV_OVERLAY_FALLBACK_IMGSZ=640"

  set "PERSONNEL_REID_ENABLED=0"
  set "PERSONNEL_GAIT_ENABLED=0"
  set "FACE_ENABLED=0"
  set "FALL_MODE=heuristic"
)

REM ====== Camera preflight (auto-fallback to test video when camera is offline) ======
if "%AUTO_FALLBACK_TO_TEST%"=="" set "AUTO_FALLBACK_TO_TEST=1"
if "%USE_TEST_VIDEO%"=="0" if /I "%AUTO_FALLBACK_TO_TEST%"=="1" (
  powershell -NoProfile -Command ^
    "$u='%CAPTURE_URL%'; try { $r=Invoke-WebRequest -Uri $u -UseBasicParsing -TimeoutSec 2; if($r.StatusCode -ge 200 -and $r.StatusCode -lt 400){ exit 0 } else { exit 2 } } catch { exit 1 }"
  if errorlevel 1 (
    echo [WARN] Real camera unreachable: %CAPTURE_URL%
    echo [WARN] Auto fallback to test video mode.
    set "DEMO_MODE=test"
    set "USE_TEST_VIDEO=1"
  )
)

echo Starting all demo services...
echo Web: http://127.0.0.1:8000/
if /I "%DEMO_MODE%"=="test" (
  echo Mode: full test video ^(all pages test video^)
) else if /I "%DEMO_MODE%"=="hybrid" (
  echo Mode: hybrid ^(analysis pages test video + CAM-001 real camera^)
) else (
  echo Mode: real stream ^(all pages from %ESP32_CAM_IP%:81/stream^)
)

if "%USE_TEST_VIDEO%"=="1" (
  set "TRAFFIC_CAPTURE_URL=http://%TEST_VIDEO_HOST%:%TRAFFIC_VIDEO_PORT%/capture"
  set "TRAFFIC_OVERLAY_CAPTURE_URL=http://%TEST_VIDEO_HOST%:%TRAFFIC_VIDEO_PORT%/capture"
  set "PERSONNEL_CAPTURE_URL=http://%TEST_VIDEO_HOST%:%PERSONNEL_VIDEO_PORT%/capture"
  set "PERSONNEL_STREAM_URL=http://%TEST_VIDEO_HOST%:%PERSONNEL_VIDEO_PORT%/capture"
  set "ENV_CAPTURE_URL=http://%TEST_VIDEO_HOST%:%ENV_VIDEO_PORT%/capture"
  set "TRAFFIC_INPUT_MODE=capture"
  set "ENV_INPUT_MODE=capture"
  set "PERSONNEL_INPUT_MODE=capture"
  set "PERSONNEL_IMGSZ=320"
  set "POSE_IMGSZ=320"
  set "PERSONNEL_MAX_DET=10"
  set "PERSONNEL_REID_ENABLED=0"
  set "PERSONNEL_GAIT_ENABLED=0"
  set "FALL_MODE=heuristic"
  set "FACE_ENABLED=0"
  set "TRAFFIC_OVERLAY_INPUT_MODE=capture"
  if /I "%DEMO_MODE%"=="test" (
    set "CAPTURE_URL=http://%TEST_VIDEO_HOST%:%TRAFFIC_VIDEO_PORT%/capture"
  )

  if defined TRAFFIC_TEST_VIDEO_FILE (
    echo Traffic video: %TRAFFIC_TEST_VIDEO_FILE%
    start "video-traffic" /b cmd /c call "%~f0" __video_file "%TRAFFIC_TEST_VIDEO_FILE%" "%TEST_VIDEO_HOST%" "%TRAFFIC_VIDEO_PORT%"
  ) else (
    echo Traffic video fallback URL: %TEST_VIDEO_URLS%
    start "video-traffic" /b cmd /c call "%~f0" __video_url "%TEST_VIDEO_URLS%" "%TEST_VIDEO_HOST%" "%TRAFFIC_VIDEO_PORT%"
  )

  if defined PERSONNEL_TEST_VIDEO_FILE (
    echo Personnel video: %PERSONNEL_TEST_VIDEO_FILE%
    start "video-personnel" /b cmd /c call "%~f0" __video_file "%PERSONNEL_TEST_VIDEO_FILE%" "%TEST_VIDEO_HOST%" "%PERSONNEL_VIDEO_PORT%"
  ) else (
    echo Personnel video fallback URL: %TEST_VIDEO_URLS%
    start "video-personnel" /b cmd /c call "%~f0" __video_url "%TEST_VIDEO_URLS%" "%TEST_VIDEO_HOST%" "%PERSONNEL_VIDEO_PORT%"
  )

  if defined ENV_TEST_VIDEO_FILE (
    echo Environment video: %ENV_TEST_VIDEO_FILE%
    start "video-environment" /b cmd /c call "%~f0" __video_file "%ENV_TEST_VIDEO_FILE%" "%TEST_VIDEO_HOST%" "%ENV_VIDEO_PORT%"
  ) else (
    echo Environment video fallback URL: %TEST_VIDEO_URLS%
    start "video-environment" /b cmd /c call "%~f0" __video_url "%TEST_VIDEO_URLS%" "%TEST_VIDEO_HOST%" "%ENV_VIDEO_PORT%"
  )
)

if "%USE_TEST_TEMP%"=="1" (
  set "TEMP_ENABLED=1"
  start "temp-mock" /b cmd /c call "%~f0" __temp_mock
)

start "web" /b "%PYTHON_EXE%" manage.py runserver 0.0.0.0:8000 --noreload
start "traffic-worker" /b "%PYTHON_EXE%" tools\traffic_worker.py
start "traffic-analytics" /b "%PYTHON_EXE%" tools\traffic_analytics_worker.py
start "traffic-overlay" /b "%PYTHON_EXE%" tools\traffic_overlay_server.py
start "environment-worker" /b "%PYTHON_EXE%" tools\environment_worker.py
start "personnel-worker" /b "%PYTHON_EXE%" tools\personnel_worker.py

echo.
echo All services started in this console.
echo Keep this window open while demonstrating the full system.
pause
exit /b 0

:__bootstrap
cd /d "%~dp0.."
set "ROOT_DIR=%CD%"
set "PYTHON_EXE=%ROOT_DIR%\.venv-traffic\Scripts\python.exe"
if not exist "%PYTHON_EXE%" exit /b 1
exit /b 0

:__server
call :__bootstrap
"%PYTHON_EXE%" manage.py runserver 0.0.0.0:8000 --noreload
exit /b %errorlevel%

:__video_file
call :__bootstrap
set "TEST_VIDEO_FILES=%~2"
set "TEST_VIDEO_HOST=%~3"
set "TEST_VIDEO_PORT=%~4"
"%PYTHON_EXE%" tools\video_capture_server.py
exit /b %errorlevel%

:__video_url
call :__bootstrap
set "TEST_VIDEO_URLS=%~2"
set "TEST_VIDEO_HOST=%~3"
set "TEST_VIDEO_PORT=%~4"
"%PYTHON_EXE%" tools\video_capture_server.py
exit /b %errorlevel%

:__traffic_worker
call :__bootstrap
"%PYTHON_EXE%" tools\traffic_worker.py
exit /b %errorlevel%

:__traffic_analytics
call :__bootstrap
"%PYTHON_EXE%" tools\traffic_analytics_worker.py
exit /b %errorlevel%

:__traffic_overlay
call :__bootstrap
"%PYTHON_EXE%" tools\traffic_overlay_server.py
exit /b %errorlevel%

:__environment_worker
call :__bootstrap
set "FIRE_CLASS_IDS=0"
set "SMOKE_CLASS_IDS=1"
"%PYTHON_EXE%" tools\environment_worker.py
exit /b %errorlevel%

:__personnel_worker
call :__bootstrap
set "FACE_ENABLED=1"
"%PYTHON_EXE%" tools\personnel_worker.py
exit /b %errorlevel%

:__temp_mock
call :__bootstrap
"%PYTHON_EXE%" tools\temp_mock_server.py
exit /b %errorlevel%
