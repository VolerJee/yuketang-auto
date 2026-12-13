# 使用须知确认窗口（可见控制台）
$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch { }
$Host.UI.RawUI.WindowTitle = '雨课堂自动刷课 - 使用须知'

Write-Host ''
Write-Host '================ 使用须知 ================' -ForegroundColor Yellow
Write-Host ''
Write-Host '1. 本工具仅用于个人学习辅助，请遵守学校的学术规范。'
Write-Host '2. 视频会以 2 倍速播放，讨论区会发一句回复。'
Write-Host '3. 考试不会自动作答，需要你本人完成。'
Write-Host '4. 使用本工具产生的任何后果由使用者自行承担。'
Write-Host ''
Write-Host '==========================================' -ForegroundColor Yellow
Write-Host ''
Write-Host '同意以上内容请按回车继续；直接关闭窗口或按 Ctrl+C 取消。' -ForegroundColor Cyan
try {
  [void](Read-Host)
  exit 0
} catch {
  exit 1
}
