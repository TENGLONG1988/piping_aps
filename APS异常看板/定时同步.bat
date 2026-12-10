@echo off
chcp 65001 >nul
cd /d "%~dp0"
title APS Exception Board Online Sync
echo ============================================
echo   APS Exception Board - Online Sheet Sync
echo ============================================
echo.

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
pause
exit /b 1

:HAVE_PY
if not exist "sync_online_sheet.py" (
  echo [ERROR] sync_online_sheet.py not found in this folder.
  pause
  exit /b 1
)

"%PYEXE%" -u sync_online_sheet.py
set RC=%ERRORLEVEL%
echo.
echo [Sync finished] Exit code: %RC%
exit /b %RC%
