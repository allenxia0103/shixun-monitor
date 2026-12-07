@echo off
setlocal
cd /d "%~dp0.."
call ".\.venv-traffic\Scripts\activate.bat"
python tools\video_capture_server.py
pause
