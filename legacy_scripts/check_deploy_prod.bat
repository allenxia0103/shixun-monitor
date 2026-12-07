@echo off
setlocal
cd /d "%~dp0.."

call ".\.venv-traffic\Scripts\activate.bat"

if "%DJANGO_SECRET_KEY%"=="" set DJANGO_SECRET_KEY=replace-with-a-long-random-secret-key-for-production
if "%DJANGO_ALLOWED_HOSTS%"=="" set DJANGO_ALLOWED_HOSTS=example.com
if "%DJANGO_CSRF_TRUSTED_ORIGINS%"=="" set DJANGO_CSRF_TRUSTED_ORIGINS=https://example.com

set DJANGO_ENV=production
set DJANGO_DEBUG=0
set DJANGO_SECURE_MODE=1
set SECURE_SSL_REDIRECT=1
set SESSION_COOKIE_SECURE=1
set CSRF_COOKIE_SECURE=1
set SECURE_HSTS_SECONDS=31536000
set SECURE_HSTS_PRELOAD=1

python manage.py check --deploy

endlocal
