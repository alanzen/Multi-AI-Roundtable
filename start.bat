@echo off
cd /d %~dp0

echo ============================================
echo   Multi-AI Roundtable - Starting
echo ============================================
echo.

set HTTP_PROXY=
set HTTPS_PROXY=

echo [1/2] Installing dependencies...
pip install -r requirements.txt
if errorlevel 1 (
    echo.
    echo Dependency install failed, see error above.
    pause
    exit /b 1
)

echo.
echo [2/2] Starting server...
echo Open http://127.0.0.1:8000 in your browser once ready.
echo Press Ctrl+C in this window to stop the server.
echo ============================================
echo.

uvicorn app:app --reload

pause
