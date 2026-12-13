# Minimal Chrome DevTools Protocol client (PowerShell 5.1 compatible)
# Usage: . .\cdp.ps1 ; $s = New-CdpSession ; Eval-Cdp $s "1+1"

function New-CdpSession {
  param([int]$Port = 9222, [string]$UrlLike = '')
  $targets = Invoke-RestMethod "http://127.0.0.1:$Port/json/list" -TimeoutSec 5
  $pages = $targets | Where-Object { $_.type -eq 'page' }
  if ($UrlLike) {
    $page = $pages | Where-Object { $_.url -like "*$UrlLike*" } | Select-Object -First 1
  }
  if (-not $page) { $page = $pages | Select-Object -First 1 }
  if (-not $page) { throw "no page target" }
  $ws = New-Object System.Net.WebSockets.ClientWebSocket
  $ws.ConnectAsync([Uri]$page.webSocketDebuggerUrl, [Threading.CancellationToken]::None).Wait()
  [pscustomobject]@{ WS = $ws; Id = 0; Page = $page; Buf = $null }
}

function Send-Cdp {
  param($S, [string]$Method, $Params = @{})
  $S.Id++
  $msg = @{ id = $S.Id; method = $Method; params = $Params } | ConvertTo-Json -Depth 20 -Compress
  $bytes = [Text.Encoding]::UTF8.GetBytes($msg)
  $seg = New-Object 'System.ArraySegment[byte]' -ArgumentList @(,$bytes)
  $S.WS.SendAsync($seg, [System.Net.WebSockets.WebSocketMessageType]::Text, $true, [Threading.CancellationToken]::None).Wait()

  $buf = New-Object byte[] 262144
  $sb = New-Object Text.StringBuilder
  $deadline = (Get-Date).AddSeconds(30)
  while ((Get-Date) -lt $deadline) {
    $rseg = New-Object 'System.ArraySegment[byte]' -ArgumentList @(,$buf)
    $t = $S.WS.ReceiveAsync($rseg, [Threading.CancellationToken]::None)
    try { $t.Wait() } catch { throw 'CDP 连接已断开' }
    $res = $t.Result
    [void]$sb.Append([Text.Encoding]::UTF8.GetString($buf, 0, $res.Count))
    if ($res.EndOfMessage) {
      $txt = $sb.ToString()
      [void]$sb.Clear()
      try { $obj = $txt | ConvertFrom-Json -ErrorAction Stop } catch { continue }
      if ($obj.id -eq $S.Id) { return $obj }
    }
  }
  throw "CDP timeout: $Method"
}

function Eval-Cdp {
  param($S, [string]$Expr)
  $r = Send-Cdp $S 'Runtime.evaluate' @{ expression = $Expr; returnByValue = $true; awaitPromise = $true; userGesture = $true }
  if ($r.result.exceptionDetails) { return "EXC: " + $r.result.exceptionDetails.text }
  return $r.result.result.value
}

  function Nav-Cdp {
    param($S, [string]$Url, [int]$WaitMs = 4000)
    $r = Send-Cdp $S 'Page.navigate' @{ url = $Url }
    if ($r.error) { return "NAV ERR: " + ($r.error | ConvertTo-Json -Compress) }
    # Wait until the document is ready instead of sleeping the whole timeout. Callers
    # that need more than a loaded document poll for their own content afterwards.
    $deadline = (Get-Date).AddMilliseconds($WaitMs)
    Start-Sleep -Milliseconds 250
    while ((Get-Date) -lt $deadline) {
      try {
        $st = [string](Eval-Cdp $S "String(document.readyState)")
        if ($st -eq 'complete') { break }
      } catch { }
      Start-Sleep -Milliseconds 200
    }
    return "ok"
  }

function Shot-Cdp {
  param($S, [string]$Path)
  $r = Send-Cdp $S 'Page.captureScreenshot' @{ format = 'png' }
  if ($r.result.data) {
    [IO.File]::WriteAllBytes($Path, [Convert]::FromBase64String($r.result.data))
    return "saved $Path ($((Get-Item $Path).Length) bytes)"
  }
  return "shot failed"
}

function Close-Cdp {
  param($S)
  try { $S.WS.Dispose() } catch {}
}

# Bring the browser window back when it has been minimized. Shared by the walker and the
# answering module; only acts while the window is actually iconic.
$script:winRestoreSrc = @'
using System;
using System.Runtime.InteropServices;
public class WinRestore {
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int n);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
}
'@
if (-not ('WinRestore' -as [type])) {
  Add-Type -TypeDefinition $script:winRestoreSrc -ErrorAction SilentlyContinue
}

function Restore-BrowserWindow {
  param([int]$Port = 9340)
  # Cache the handle: this is called dozens of times per question, and a WMI lookup each
  # time would be wasteful.
  if ($script:browserHwnd -and (Get-Process -Id $script:browserPid -ErrorAction SilentlyContinue)) {
    try {
      $h = $script:browserHwnd
      if (-not [WinRestore]::IsIconic($h)) { return $true }
      [void][WinRestore]::ShowWindow($h, 9)
      [void][WinRestore]::ShowWindow($h, 5)
      [void][WinRestore]::SetForegroundWindow($h)
      return $true
    } catch { }
  }
  $bp = Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -notmatch '--type=' -and $_.CommandLine -like "*--remote-debugging-port=$Port*" } |
        Select-Object -First 1
  if (-not $bp) {
    $bp = Get-CimInstance Win32_Process -Filter "Name='msedge.exe'" -ErrorAction SilentlyContinue |
          Where-Object { $_.CommandLine -notmatch '--type=' -and $_.CommandLine -like "*--remote-debugging-port=$Port*" } |
          Select-Object -First 1
  }
  if (-not $bp) { return $false }
  $pr = Get-Process -Id $bp.ProcessId -ErrorAction SilentlyContinue
  if (-not $pr -or $pr.MainWindowHandle -eq 0) { return $false }
  $h = $pr.MainWindowHandle
  $script:browserHwnd = $h
  $script:browserPid = $pr.Id
  try {
    if (-not [WinRestore]::IsIconic($h)) { return $true }
    [void][WinRestore]::ShowWindow($h, 9)
    [void][WinRestore]::ShowWindow($h, 5)
    [void][WinRestore]::SetForegroundWindow($h)
    return $true
  } catch { return $false }
}
