@echo off
setlocal
cd /d "%~dp0.."
set PYTHON_EXE=%CD%\.venv-traffic\Scripts\python.exe
if not exist "%PYTHON_EXE%" (
  echo Missing venv python: %PYTHON_EXE%
  pause
  exit /b 1
)
if not defined PERSONNEL_MODEL_PATH if not defined MODEL_PROFILE set PERSONNEL_MODEL_PATH=models\yolov8n.pt
if "%PERSONNEL_PROCESS_EVERY%"=="" set PERSONNEL_PROCESS_EVERY=0.08
if "%PERSONNEL_OVERLAY_FPS%"=="" set PERSONNEL_OVERLAY_FPS=20
if "%PERSONNEL_CONFIG_ENABLED%"=="" set PERSONNEL_CONFIG_ENABLED=0
set FACE_ENABLED=1
if "%FACE_CASCADE_PATH%"=="" (
  set CASCADE_SRC=%CD%\tools\haarcascade_frontalface_default.xml
  set CASCADE_DST=%TEMP%\haarcascade_frontalface_default.xml
  if not exist "%CASCADE_DST%" copy /Y "%CASCADE_SRC%" "%CASCADE_DST%" >nul
  set FACE_CASCADE_PATH=%CASCADE_DST%
)
"%PYTHON_EXE%" tools\personnel_worker.py

pause
