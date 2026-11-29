
@echo off
title clipping.in - One-Click Studio
cd /d "%~dp0"

echo ==================================================
echo   clipping.in - One-Click Studio
echo ==================================================

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Creating virtual environment...
    python -m venv .venv
    if errorlevel 1 (
        echo ERROR: Python 3.10 or newer is required on PATH.
        pause
        exit /b 1
    )
    echo [2/3] Installing dependencies. The first run takes several minutes...
    .venv\Scripts\python.exe -m pip install --upgrade pip
    .venv\Scripts\python.exe -m pip install -r requirements.txt
    if errorlevel 1 (
        echo ERROR: Installing dependencies failed. Scroll up to see why.
        rmdir /s /q .venv
        pause
        exit /b 1
    )
) else (
    echo [1/2] Virtual environment ready.
)

rem API keys must be configured as environment variables.
rem Set YOUTUBE_API_KEY and GEMINI_API_KEY before launching.

if not defined YOUTUBE_API_KEY (
    echo WARNING: YouTube import API key is not configured.
)

if not defined GEMINI_API_KEY (
    echo WARNING: Gemini chat API key is not configured.
)

where ffmpeg >nul 2>nul
if errorlevel 1 echo WARNING: ffmpeg was not found. Install it with: winget install Gyan.FFmpeg

echo.
echo Studio:  http://127.0.0.1:8000/
echo Admin:   http://127.0.0.1:8000/admin
echo Keep this window open while you use the site. Close it to stop.
echo.
start "" cmd /c "timeout /t 4 /nobreak >nul && start http://127.0.0.1:8000"

.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000
pause
