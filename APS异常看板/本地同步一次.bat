@echo off
chcp 65001 >nul
cd /d "%~dp0"
setlocal
set "PYEXE="
for /f "delims=" %%d in ('dir /b /ad /o-n "C:\Program Files (x86)\WXWork\5.*" 2^>nul') do (
  if not defined PYEXE if exist "C:\Program Files (x86)\WXWork\%%d\WeComAgent\python\3.10\python.exe" set "PYEXE=C:\Program Files (x86)\WXWork\%%d\WeComAgent\python\3.10\python.exe"
)
if not defined PYEXE set "PYEXE=python"
if not exist "sync_online_sheet.py" exit /b 2
set "OUT=data\sync\scheduler.log"
if not exist "data\sync" mkdir "data\sync"
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd HH:mm:ss"') do set "TS=%%i"
echo [%TS%] START >> "%OUT%"
"%PYEXE%" -u sync_online_sheet.py >> "%OUT%" 2>&1
set "RC=%ERRORLEVEL%"
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd HH:mm:ss"') do set "TS2=%%i"
echo [%TS2%] END RC=%RC% >> "%OUT%"
exit /b %RC%
