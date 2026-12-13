# Hidden entry point: shows the monitor window, then runs the orchestrator with all of
# its console output captured into run-all.log so the user never sees a cmd window.
# Comments are English on purpose: keeps the file parseable regardless of code page.

$Root = Split-Path $PSScriptRoot -Parent

# A fresh unzip has no logs/ or data/ folders; create them before anything writes.
foreach ($d in @('logs', 'data')) {
  $full = Join-Path $Root $d
  if (-not (Test-Path $full)) { New-Item -ItemType Directory -Force -Path $full | Out-Null }
}
$RunLog = Join-Path $Root 'logs\run-all.log'

# Kill leftovers from a previous run first. Closing the monitor window does not stop the
# background job, so a second launch used to collide with the old one and fail.
$stale = 'hidden-run\.ps1|run-all\.ps1|ykt-all\.ps1|ykt-walk\.ps1|监控\.ps1'
Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" -ErrorAction SilentlyContinue |
  Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -match $stale } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Milliseconds 900

# Fresh log for this run.
Remove-Item $RunLog -Force -ErrorAction SilentlyContinue

# Bring the monitor up first so the window appears immediately.
$mon = Join-Path $PSScriptRoot '监控.ps1'
if (Test-Path $mon) {
  $running = @(Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" -ErrorAction SilentlyContinue |
              Where-Object { $_.CommandLine -like '*监控.ps1*' }).Count
  if ($running -eq 0) {
    Start-Process -FilePath 'powershell' -ArgumentList @('-NoProfile','-ExecutionPolicy','Bypass','-WindowStyle','Hidden','-File',$mon) | Out-Null
    Start-Sleep -Milliseconds 1500
  }
}

# Run the orchestrator; every stream lands in the log the monitor is tailing.
& (Join-Path $PSScriptRoot 'run-all.ps1') *> $RunLog
