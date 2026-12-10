@echo off
chcp 65001 >nul
cd /d "%~dp0"
title APS Exception Board
echo ============================================
echo   APS Exception Board
echo ============================================
echo.

rem Auto-detect the newest WXWork bundled Python so client upgrades do not break startup.
set "PYEXE="
for /f "delims=" %%d in ('dir /b /ad /o-n "C:\Program Files (x86)\WXWork\5.*" 2^>nul') do (
  if not defined PYEXE if exist "C:\Program Files (x86)\WXWork\%%d\WeComAgent\python\3.10\python.exe" set "PYEXE=C:\Program Files (x86)\WXWork\%%d\WeComAgent\python\3.10\python.exe"
)
if defined PYEXE goto HAVE_PY

where python >nul 2>nul
if not errorlevel 1 (
  set "PYEXE=python"
  goto HAVE_PY
)

where py >nul 2>nul
if not errorlevel 1 (
  set "PYEXE=py"
  goto HAVE_PY
)

echo [ERROR] Python interpreter not found.
echo Tried WXWork bundled Python, python, py.
pause
exit /b 1

:HAVE_PY
echo Using Python: %PYEXE%
echo Starting service in THIS window...
echo Local URL: http://127.0.0.1:8765
echo LAN  URL: http://YOUR-IP:8765
echo.
echo KEEP THIS WINDOW OPEN. Closing it stops the service.
echo Data file: data\exceptions.db
echo.
echo If the lines below show READY, open a browser and go to:
echo   http://127.0.0.1:8765
echo.
echo --------------------------------------------

if not exist "server.py" (
  echo [ERROR] server.py not found in this folder.
  echo Current folder: %CD%
  pause
  exit /b 1
)

netstat -ano | findstr ":8765" | findstr "LISTENING" >nul 2>nul
if not errorlevel 1 (
  echo [WARN] Port 8765 is already in use.
  echo If the board is already open, just use it; otherwise stop the old listener manually.
  echo.
)

"%PYEXE%" -u server.py
echo.
echo [Service stopped] Exit code: %ERRORLEVEL%
echo If an error appears above, copy it and send it back.
pause
