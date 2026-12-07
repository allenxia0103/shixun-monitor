@echo off
setlocal
cd /d %~dp0\..
python manage.py regression_monitor --hours 24 --cycles 24 --interval-seconds 3600 --samples 5 --output docs\regression_24h.jsonl
endlocal
