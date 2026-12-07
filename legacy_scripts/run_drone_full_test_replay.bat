@echo off
setlocal
cd /d "%~dp0.."

set "PYTHON_BIN=.venv-traffic\Scripts\python.exe"
if not exist "%PYTHON_BIN%" set "PYTHON_BIN=python"

echo [INFO] Replaying drone full-test telemetry...
echo [INFO] Optional token:
echo        set DRONE_REPLAY_TOKEN=token-a

"%PYTHON_BIN%" scripts\replay_drone_full_test.py %*
if errorlevel 1 (
  echo [ERROR] replay_drone_full_test failed.
  exit /b 1
)
echo [INFO] Done.

