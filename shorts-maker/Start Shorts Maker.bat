@echo off
setlocal
cd /d "%~dp0"
title Shorts Maker

if exist ".venv\Scripts\python.exe" goto run

echo ==========================================================
echo   Shorts Maker - first time setup (takes 5 to 15 minutes)
echo   You only see this once.
echo ==========================================================
echo.

rem ---- 1. Python ----
set "PY="
for %%V in (3.12 3.11 3.13) do (
  if not defined PY py -%%V --version >nul 2>nul && set "PY=py -%%V"
)
if defined PY goto have_python
set "PYEXE=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if exist "%PYEXE%" set PY="%PYEXE%"
if defined PY goto have_python
echo Installing Python 3.12...
winget install -e --id Python.Python.3.12 --scope user --silent --accept-package-agreements --accept-source-agreements
if exist "%PYEXE%" set PY="%PYEXE%"
if not exist "%PYEXE%" (
  echo.
  echo Couldn't install Python automatically.
  echo Please install Python 3.12 from https://www.python.org/downloads/ then double-click this file again.
  pause
  exit /b 1
)
:have_python
echo Using Python: %PY%

rem ---- 2. FFmpeg ----
where ffmpeg >nul 2>nul && goto have_ffmpeg
if exist "tools\ffmpeg.exe" goto have_ffmpeg
dir /s /b "%LOCALAPPDATA%\Microsoft\WinGet\Packages\Gyan.FFmpeg*\ffmpeg.exe" >nul 2>nul && goto have_ffmpeg
echo Installing FFmpeg...
winget install -e --id Gyan.FFmpeg --silent --accept-package-agreements --accept-source-agreements
:have_ffmpeg

rem ---- 3. The app's own Python packages ----
echo Setting up the app (downloads Whisper and friends)...
%PY% -m venv .venv
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto fail

rem ---- 4. NVIDIA graphics card? Make transcription much faster ----
where nvidia-smi >nul 2>nul
if errorlevel 1 goto run
echo NVIDIA graphics card found. Adding GPU support for faster transcription (big download)...
".venv\Scripts\python.exe" -m pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"
rem (if this part fails the app still works, just slower)

:run
echo.
".venv\Scripts\python.exe" app\main.py
echo.
echo Shorts Maker stopped.
pause
exit /b 0

:fail
echo.
echo Something went wrong during setup. Take a screenshot of this window and send it to Claude.
if exist ".venv" rmdir /s /q ".venv"
pause
exit /b 1
