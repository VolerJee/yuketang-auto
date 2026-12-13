# one-click: browser -> monitor -> wait login -> python core

param(
  [string]$Root = (Split-Path $PSScriptRoot -Parent),
  [int]$Port = 9340
)

Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
$ErrorActionPreference = 'Continue'
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}

# 出错时不要 Read-Host：隐藏模式（hidden-run.ps1）下没人能按回车，会永久挂住。
# 写一行日志（hidden-run 会把输出重定向到 logs\run-all.log），并弹一个可见窗口告知原因。
function Stop-WithNotice([string]$Message) {
  Write-Host "  $Message"
  Write-Host "  （5 秒后自动退出；日志见 logs\run-all.log）"
  try {
    $safe = $Message.Replace("'", "''")
    Start-Process powershell -ArgumentList @('-NoProfile', '-NoExit', '-Command', "Write-Host '$safe' -ForegroundColor Red") -WindowStyle Normal -ErrorAction SilentlyContinue | Out-Null
  } catch { }
  Start-Sleep -Seconds 5
  exit 1
}

function Find-Browser([string]$Prefer = '') {
  $list = @(
    @{ Name = 'Chrome'; Path = "$env:ProgramFiles\Google\Chrome\Application\chrome.exe" },
    @{ Name = 'Chrome'; Path = "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe" },
    @{ Name = 'Chrome'; Path = "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe" },
    @{ Name = 'Edge';   Path = "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe" },
    @{ Name = 'Edge';   Path = "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe" }
  )
  if ($Prefer) {
    foreach ($c in $list) {
      if ($c.Name -eq $Prefer -and (Test-Path $c.Path)) { return [pscustomobject]@{ Name = $c.Name; Path = $c.Path } }
    }
  }
  foreach ($c in $list) {
    if ($c.Path -and (Test-Path $c.Path)) { return [pscustomobject]@{ Name = $c.Name; Path = $c.Path } }
  }
  foreach ($reg in 'chrome.exe', 'msedge.exe') {
    $r = (Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\$reg" -ErrorAction SilentlyContinue).'(default)'
    if ($r -and (Test-Path $r)) {
      $n = if ($reg -like 'msedge*') { 'Edge' } else { 'Chrome' }
      return [pscustomobject]@{ Name = $n; Path = $r }
    }
  }
  return $null
}

function Resolve-Python([string]$Base) {
  $local = Join-Path $Base 'runtime\python\python.exe'
  if (Test-Path $local) { return $local }
  $cmd = Get-Command python.exe -ErrorAction SilentlyContinue
  if ($cmd) {
    try {
      $major = & $cmd.Source -c "import sys;print(sys.version_info[0])" 2>$null
      if ("$major".Trim() -eq '3') { return $cmd.Source }
    } catch { }
  }
  return $null
}

function Install-Python([string]$Base) {
  $dir = Join-Path $Base 'runtime\python'
  New-Item -ItemType Directory -Force -Path $dir | Out-Null
  $zip = Join-Path $Base 'runtime\python-embed.zip'
  Write-Host "      没有找到 Python，下载一个便携版（约 11 MB，只需一次）…"
  [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
  Invoke-WebRequest -Uri 'https://www.python.org/ftp/python/3.12.7/python-3.12.7-embed-amd64.zip' -OutFile $zip -UseBasicParsing
  Expand-Archive -Path $zip -DestinationPath $dir -Force
  Remove-Item $zip -Force -ErrorAction SilentlyContinue
  $exe = Join-Path $dir 'python.exe'
  if (-not (Test-Path $exe)) { return $null }
  return $exe
}

$browserFile = Join-Path $Root 'data\browser.txt'
$prefer = ''
if (Test-Path $browserFile) { try { $prefer = (Get-Content $browserFile -Raw -Encoding UTF8).Trim() } catch { } }

$browser = Find-Browser $prefer
if (-not $browser) {
  Stop-WithNotice "没有找到可用的浏览器，请先安装 Edge 或 Chrome，再双击一键启动"
}
if (-not $prefer) {
  try { [IO.File]::WriteAllText($browserFile, $browser.Name, (New-Object Text.UTF8Encoding($false))) } catch { }
}

$ProfileDir = Join-Path $Root 'data\cdp-profile'

function Test-Cdp {
  try { Invoke-RestMethod "http://127.0.0.1:$Port/json/version" -TimeoutSec 2 | Out-Null; return $true } catch { return $false }
}

# ---------- notice ----------
Write-Host ""
Write-Host "============ 雨课堂自动刷课 ============"
Write-Host "  等待确认使用须知…"
# 用一个可见的控制台窗口确认：主流程是隐藏窗口，WinForms 对话框在那里弹不出来。
# 同时加超时保护——窗口万一没显示出来（远程桌面/多桌面/杀软拦截），也不能让整个工具永远挂着。
$notice = Join-Path $PSScriptRoot 'notice.ps1'
if (Test-Path $notice) {
  $np = $null
  try {
    $np = Start-Process -FilePath 'powershell' -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $notice) -WindowStyle Normal -PassThru
  } catch {
    Write-Host ("  确认窗口打不开：{0}" -f $_.Exception.Message)
  }
  if ($np) {
    $confirmed = $false
    for ($w = 0; $w -lt 90; $w++) {          # 最多等 45 秒
      Start-Sleep -Milliseconds 500
      if ($np.HasExited) {
        if ($np.ExitCode -eq 0) { $confirmed = $true }
        break
      }
    }
    if (-not $np.HasExited) {
      Write-Host "  确认窗口 45 秒内没有响应，自动继续（可在 README 查看使用须知）"
      try { Stop-Process -Id $np.Id -Force -ErrorAction SilentlyContinue } catch { }
    } elseif (-not $confirmed) {
      Write-Host "  已取消，程序退出"
      Start-Sleep -Seconds 2
      exit 1
    }
  } else {
    Write-Host "  无法显示确认窗口，自动继续（可在 README 查看使用须知）"
  }
} else {
  Write-Host "  缺少 notice.ps1，跳过确认"
}
# ---------- python ----------
$py = Resolve-Python $Root
if (-not $py) { $py = Install-Python $Root }
if (-not $py -or -not (Test-Path $py)) {
  Stop-WithNotice "Python 运行时不可用（没找到 runtime\python\python.exe，下载便携版也失败），无法继续"
}
$env:PYTHONIOENCODING = 'utf-8'
$Cli = Join-Path $Root 'core\cli.py'

# ---------- browser ----------
Write-Host ("[1/4] 打开浏览器（{0}）" -f $browser.Name)
$browserPid = 0
if (Test-Cdp) {
  Write-Host "      浏览器已经在运行，直接用"
} else {
  # 上一次崩溃可能留下占着 profile 的浏览器 / 还在跑的 python 作业进程，先清掉
  Get-CimInstance Win32_Process -Filter "Name='chrome.exe' OR Name='msedge.exe' OR Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object {
      if (-not $_.CommandLine) { return $false }
      if ($_.Name -eq 'python.exe') { return ($_.CommandLine -match 'core[\\/]cli\.py') }
      return $_.CommandLine.Contains($ProfileDir)
    } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
  Start-Sleep -Milliseconds 1200

  $ok = $false
  for ($attempt = 1; $attempt -le 3 -and -not $ok; $attempt++) {
    if ($attempt -gt 1) {
      Write-Host ("      第 {0} 次重试打开浏览器…" -f $attempt)
      Start-Sleep -Seconds 2
    }
    try {
      # 关键：PowerShell 的 Start-Process 在这条隐藏链里会让 Chrome 崩溃（Crashpad 里能看到 dump），
      # 改用 .NET 的 ProcessStartInfo 直接起进程，实测可以稳定拉起。
      $argStr = @(
        "--user-data-dir=`"$ProfileDir`"",
        "--remote-debugging-port=$Port",
        "--mute-audio",
        "--window-size=1280,800",
        "--disable-background-timer-throttling",
        "--disable-backgrounding-occluded-windows",
        "--disable-renderer-backgrounding",
        "--autoplay-policy=no-user-gesture-required",
        "--no-first-run", "--no-default-browser-check",
        "https://www.yuketang.cn/v2/web/index"
      ) -join ' '
      $psi = New-Object System.Diagnostics.ProcessStartInfo
      $psi.FileName = $browser.Path
      $psi.Arguments = $argStr
      $psi.UseShellExecute = $false
      $psi.WorkingDirectory = $Root
      $proc = [System.Diagnostics.Process]::Start($psi)
      if ($proc) { $browserPid = $proc.Id }
    } catch {
      Write-Host ("      启动失败：{0}" -f $_.Exception.Message)
    }
    for ($i = 0; $i -lt 15; $i++) {
      Start-Sleep -Milliseconds 800
      if (Test-Cdp) { $ok = $true; break }
    }
  }

  if (-not $ok) {
    Write-Host "      浏览器打不开（已重试 3 次）"
    # 隐藏窗口里没人能按回车，所以不阻塞；弹一个可见窗口告知原因
    $msg = "浏览器打不开。可能原因：profile 被占用、杀毒拦截、Chrome 版本不兼容。可以先手动打开 Chrome，再重新双击一键启动。"
    Start-Process powershell -ArgumentList @('-NoProfile', '-NoExit', '-Command', "Write-Host '$msg' -ForegroundColor Red") -WindowStyle Normal
    exit 1
  }
}

# ---------- monitor ----------
Write-Host "[2/4] 打开监控窗口"
try {
  $monRunning = @(Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" -ErrorAction SilentlyContinue |
                  Where-Object { $_.CommandLine -like '*监控.ps1*' }).Count
  if ($monRunning -eq 0) {
    Start-Process -FilePath 'powershell' -ArgumentList @(
      '-NoProfile', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden',
      '-File', (Join-Path $PSScriptRoot '监控.ps1')
    ) | Out-Null
    Start-Sleep -Milliseconds 1200
  }
  Write-Host "      监控窗口就是唯一界面，进度都在那里看"
} catch {
  Write-Host "      监控窗口没起来，不影响刷课"
}

# ---------- login ----------
Write-Host "[3/4] 等你扫码登录"
Write-Host "      【需要你做的只有一件事】在弹出的浏览器里扫码登录"
Write-Host "      登录之后不用再操作，它会自己进课程、自己开始刷"
Write-Host "      最长等 15 分钟…"

$waitArgs = @('-X', 'utf8', $Cli, 'wait-login', '--port', "$Port", '--timeout', '900')
& $py @waitArgs
if ($LASTEXITCODE -ne 0) {
  Stop-WithNotice "等太久了，先退出。登录好之后再双击一次 一键启动.exe"
}
Write-Host "      登录成功"

# ---------- key ----------
$cfgPath = Join-Path $Root 'config.json'
$hasKey = $false
if (Test-Path $cfgPath) {
  try {
    $cf = Get-Content $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($cf.apiKey -and $cf.apiKey.Length -gt 10 -and $cf.apiKey -ne 'REPLACE_WITH_YOUR_KEY') { $hasKey = $true }
  } catch { }
}
if (-not $hasKey) {
  Write-Host ""
  Write-Host "=================================================="
  Write-Host "  没有找到答题用的 API Key"
  Write-Host "  请打开这个文件："
  Write-Host "    $cfgPath"
  Write-Host "  把 apiKey 那一行改成 sk- 开头的字符串并保存，"
  Write-Host "  下次启动就会自动开启答题功能。"
  Write-Host "  答题功能已关闭，30 秒后先继续刷课…"
  Write-Host "=================================================="
  Write-Host ""
  Start-Sleep -Seconds 30
}

# ---------- run ----------
Write-Host "[4/4] 开始全自动"
Start-Sleep -Seconds 2

$walkArgs = @('-X', 'utf8', $Cli, 'walk', '--root', $Root, '--port', "$Port")
if ($browserPid -gt 0) { $walkArgs += @('--browser-pid', "$browserPid") }
& $py @walkArgs
exit $LASTEXITCODE
