@echo off
setlocal
cd /d "%~dp0.."
call .\.venv-traffic\Scripts\activate
python tools\temp_mock_server.py
pause
