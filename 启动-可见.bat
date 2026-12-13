@echo off
cd /d "%~dp0"
title Yuketang Auto - Visible Mode

echo ================================================
echo   Yuketang Auto Study Tool
echo   Keep this window open. Progress is in the
echo   monitor window (Chinese UI).
echo ================================================
echo.

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0app\launch.ps1"
set RC=%ERRORLEVEL%

echo.
echo ================================================
if not "%RC%"=="0" (
  echo   FAILED - exit code %RC%
  echo   Check logs\ykt_error.log and logs\ykt_all.log
) else (
  echo   Finished.
)
echo ================================================
pause
