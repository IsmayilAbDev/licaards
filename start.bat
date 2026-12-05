@echo off
chcp 65001 >nul
cd /d "%~dp0"

set PORT=8000
set PY=venv\Scripts\python.exe
if not exist "%PY%" set PY=python

echo ------------------------------------------------
echo   LI - Django dev server
echo   URL:  http://127.0.0.1:%PORT%/
echo   Stop: CTRL + C
echo ------------------------------------------------
echo.

netstat -ano | findstr /R /C:":%PORT% " | findstr /I "LISTENING" >nul
if not errorlevel 1 (
    echo [!] Port %PORT% is already in use - a server may already be running.
    echo     Opening the browser instead...
    start "" "http://127.0.0.1:%PORT%/"
    timeout /t 3 >nul
    exit /b 0
)

"%PY%" manage.py runserver 127.0.0.1:%PORT%
echo.
echo Server stopped.
pause

