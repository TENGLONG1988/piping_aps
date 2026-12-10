@echo off
chcp 65001 >nul
cd /d "%~dp0"
title APS Exception Board Resident Sync
setlocal
set "PYEXE="
for /f "delims=" %%d in ('dir /b /ad /o-n "C:\Program Files (x86)\WXWork\5.*" 2^>nul') do (
  if not defined PYEXE if exist "C:\Program Files (x86)\WXWork\%%d\WeComAgent\python\3.10\python.exe" set "PYEXE=C:\Program Files (x86)\WXWork\%%d\WeComAgent\python\3.10\python.exe"
)
if not defined PYEXE set "PYEXE=python"
if not exist "sync_online_sheet.py" (
  echo [ERROR] sync_online_sheet.py not found.
  pause
  exit /b 2
)
if not exist "data\sync" mkdir "data\sync"
echo Resident sync started. Interval: 300 seconds.
echo Close this window to stop resident sync.
:LOOP
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd HH:mm:ss"') do set "TS=%%i"
echo [%TS%] START >> "data\sync\resident.log"
"%PYEXE%" -u sync_online_sheet.py >> "data\sync\resident.log" 2>&1
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd HH:mm:ss"') do set "TS2=%%i"
echo [%TS2%] END RC=%ERRORLEVEL% >> "data\sync\resident.log"
timeout /t 300 /nobreak >nul
goto LOOP
