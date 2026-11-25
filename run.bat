@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

rem Manual API Gateway - Windows one-click launcher
rem Creates .venv, installs runtime deps, then starts the server.

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Creating virtual environment .venv ...
    python -m venv .venv
    if errorlevel 1 goto :error
) else (
    echo [1/3] Reusing existing .venv
)

echo [2/3] Installing dependencies ...
call ".venv\Scripts\activate.bat"
python -m pip install --disable-pip-version-check -q -r requirements.txt
if errorlevel 1 goto :error

echo [3/3] Starting server on http://127.0.0.1:8000/v1
echo.
python server.py
goto :eof

:error
echo.
echo Setup failed. Make sure Python 3.9+ is installed and on PATH:
echo     python --version
pause
