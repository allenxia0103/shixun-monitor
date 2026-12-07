@echo off
setlocal
cd /d "%~dp0.."

set "PYTHON_BIN=.venv-traffic\Scripts\python.exe"
if not exist "%PYTHON_BIN%" set "PYTHON_BIN=python"

echo [INFO] Seeding drone full test pack...
"%PYTHON_BIN%" scripts\setup_drone_full_test_pack.py %*
if errorlevel 1 (
  echo [ERROR] setup_drone_full_test_pack failed.
  exit /b 1
)
echo [INFO] Done.

