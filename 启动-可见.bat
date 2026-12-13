@echo off
chcp 65001 >nul
title 雨课堂自动刷课 - 可见模式（排错用）
cd /d "%~dp0"
echo.
echo ================================================
echo   可见模式：下面所有输出都会留在窗口里
echo   出问题时把整个窗口内容截图发我
echo ================================================
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0app\launch.ps1"
echo.
echo ================================================
echo   脚本已结束（退出码 %ERRORLEVEL%）
echo ================================================
pause
