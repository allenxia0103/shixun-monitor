@echo off
setlocal
cd /d %~dp0\..
python manage.py evaluate_system --samples 20 --output docs\p0_metrics.json
endlocal
