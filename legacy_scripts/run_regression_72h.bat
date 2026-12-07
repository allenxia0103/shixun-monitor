@echo off
setlocal
cd /d %~dp0\..
python manage.py regression_monitor --hours 72 --cycles 72 --interval-seconds 3600 --samples 5 --output docs\regression_72h.jsonl
endlocal
