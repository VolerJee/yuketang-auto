@echo off
chcp 65001 >nul
title 雨课堂自动刷课
cd /d "%~dp0"

echo.
echo ============ 雨课堂自动刷课 ============
echo   这个窗口显示运行状态，不用管它
echo   进度和统计在监控窗口里看
echo ========================================
echo.

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0app\launch.ps1"
set RC=%ERRORLEVEL%

echo.
if not "%RC%"=="0" (
  echo ========================================
  echo   启动失败（退出码 %RC%）
  echo   把上面几行错误信息发我
  echo ========================================
  pause
  exit /b %RC%
)
echo ========================================
echo   已结束
echo ========================================
pause
