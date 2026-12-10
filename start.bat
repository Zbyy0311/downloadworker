@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ==================================================
echo   VideoDrop - Local Video Downloader
echo ==================================================

where python >nul 2>&1
if errorlevel 1 goto :no_python

if exist ".venv\Scripts\python.exe" goto :check_deps
echo [1/3] Creating virtual environment .venv ...
python -m venv .venv
if errorlevel 1 goto :venv_fail

:check_deps
".venv\Scripts\python.exe" -c "import fastapi, uvicorn, yt_dlp, httpx, multipart" >nul 2>&1
if not errorlevel 1 goto :deps_ok

echo [2/3] Installing dependencies into .venv ...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :pip_fail
goto :check_ffmpeg

:deps_ok
echo [2/3] Dependencies ready in .venv

:check_ffmpeg
where ffmpeg >nul 2>&1
if not errorlevel 1 goto :start_server
echo [WARN] FFmpeg not found in PATH. Merging 1080P+ and MP3 extraction require FFmpeg.
echo        Windows install: winget install Gyan.FFmpeg

:start_server
if "%~1"=="--check" exit /b 0
echo [3/3] Starting local server http://127.0.0.1:8000 ...
start "" /b powershell -NoProfile -WindowStyle Hidden -Command "for($i=0;$i -lt 30;$i++){try{$r=Invoke-WebRequest -Uri 'http://127.0.0.1:8000/api/health' -UseBasicParsing -TimeoutSec 1;if($r.StatusCode -eq 200){Start-Process 'http://127.0.0.1:8000';break}}catch{};Start-Sleep -Milliseconds 500}"
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8000
pause
exit /b 0

:no_python
echo [ERROR] Python not found. Please install Python 3.10+ and check Add Python to PATH.
pause
exit /b 1

:venv_fail
echo [ERROR] Failed to create .venv virtual environment.
pause
exit /b 1

:pip_fail
echo [ERROR] Failed to install dependencies from requirements.txt.
pause
exit /b 1
