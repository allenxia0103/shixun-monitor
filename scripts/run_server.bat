@echo off
setlocal
cd /d "%~dp0.."
call ".\.venv-traffic\Scripts\activate.bat"
python manage.py runserver 0.0.0.0:8000
