# Yuketang unified sequential walker.
# Processes units in the course's own order, applying a strategy per leaf_type:
#   3 graphic/article -> open it (counts as completed on open)
#   0 video -> play at 2x to the end
#   4 discussion -> post a short reply
#   6 homework / 5 exam / other -> skipped, left for manual work
# Progress is persisted in ykt_walk_done.json so reruns resume.
# Comments are English on purpose: keeps the file parseable regardless of code page.

param(
  [string]$Root = (Split-Path $PSScriptRoot -Parent),
  [int]$Port = 9340,
  [string]$Classroom = '',
  [string]$UnitsFile = '',
  [switch]$DryRun
)

Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
$ErrorActionPreference = 'Continue'
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}

$Log = Join-Path $Root "logs\ykt_walk.log"
$DoneFile = Join-Path $Root "data\ykt_walk_done.json"
. (Join-Path $PSScriptRoot "cdp.ps1")

function L([string]$m) {
  $line = "[" + (Get-Date -Format 'MM-dd HH:mm:ss') + "] " + $m
  Add-Content -Path $Log -Value $line -Encoding UTF8
  Write-Host $line
}

if (-not $UnitsFile) { $UnitsFile = Join-Path $Root "data\ykt_units.json" }
$unitsFile = $UnitsFile
if (-not (Test-Path $unitsFile)) { L "找不到 ykt_units.json —— 请先运行 2-提取课程结构.bat"; exit 1 }
$units = (Get-Content $unitsFile -Raw -Encoding UTF8 | ConvertFrom-Json).list
if (-not $units) { L "课程结构为空"; exit 1 }

$blocked = @()
$done = @()
if (Test-Path $DoneFile) { try { $done = @((Get-Content $DoneFile -Raw -Encoding UTF8 | ConvertFrom-Json)) } catch { $done = @() } }

function Save-Done($id) {
  $script:done += $id
  [IO.File]::WriteAllText($DoneFile, (ConvertTo-Json @($script:done) -Compress), (New-Object Text.UTF8Encoding($false)))
}

# A one-line, plain-language status the monitor window shows so the user always knows
# exactly what the tool is doing right now.
$StatusFile = Join-Path $Root 'data\status.txt'
function Set-Status([string]$text) {
  try { [IO.File]::WriteAllText($StatusFile, $text, (New-Object Text.UTF8Encoding($false))) } catch { }
}

$cnt = @{}
foreach ($u in $units) { $cnt[$u.type] = 1 + [int]$cnt[$u.type] }
L ("计划: 共 {0} 单元  视频={1} 图文={2} 讨论={3} 作业={4} 考试={5}" -f $units.Count, [int]$cnt[0], [int]$cnt[3], [int]$cnt[4], [int]$cnt[6], [int]$cnt[5])

# Units the platform already counts as finished. They are skipped instead of re-watched.
$finishedCount = @($units | Where-Object { $null -ne $_.prog -and [double]$_.prog -ge 0.999 }).Count
L "平台已标记完成: $finishedCount / $($units.Count) 个单元"
if ($DryRun) {
  foreach ($u in $units) { "  type={0,-2} {1,-10} {2}" -f $u.type, $u.chap, $u.name }
  exit 0
}

# Video controller: hijack the playbackRate setter to force 2x, and keep media muted.
$Ctrl = @'
(function(){
  if (window.__yktCtl) return 'already';
  window.__yktCtl = true;
  function patch(v){
    if (!v || v.__yktPatched) return;
    try {
      const d=Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype,'playbackRate');
      Object.defineProperty(v,'playbackRate',{
        configurable:true,
        get:function(){ return d.get.call(v); },
        set:function(){ d.set.call(v,2); }
      });
      v.__yktPatched=true;
    } catch(e){}
  }
  setInterval(function(){
    var ms=document.querySelectorAll('video,audio');
    for (var i=0;i<ms.length;i++){ try{ ms[i].muted=true; ms[i].volume=0; }catch(e){} }
    var v=document.querySelector('video');
    if(!v) return;
    patch(v);
    if (v.paused && !v.ended && v.readyState>=2) { try{ v.play(); }catch(e){} }
    if (v.playbackRate !== 2) { try { v.playbackRate = 2; } catch(e){} }
  }, 1500);
  return 'ok';
})()
'@

$phrases = @('老师好')

$s = New-CdpSession -Port $Port -UrlLike 'yuketang'
Send-Cdp $s 'Page.enable' | Out-Null

# Classroom id: prefer the graph route, then pro/lms, then the query string.
$path = Eval-Cdp $s "location.pathname + location.search"
$m = [regex]::Match([string]$path, '/lms-graph/(\d+)/')
if (-not $m.Success) { $m = [regex]::Match([string]$path, '/pro/lms/[^/]+/(\d+)/') }
if (-not $m.Success) { $m = [regex]::Match([string]$path, 'classroom_id=(\d+)') }
if (-not $m.Success) { L "无法取到班号"; exit 1 }
$classroom = $m.Groups[1].Value
if ($Classroom) { $classroom = $Classroom }
L "classroom=$classroom"

# Homework automation switch (see config.json). Off by default: the platform grades
# every question on submit and rate-limits hard, so the AI module stays behind an
# explicit opt-in instead of running as part of the normal walk.
$HomeworkEnabled = $false
$cfgPath = Join-Path $Root 'config.json'
if (Test-Path $cfgPath) {
  try {
    $cf = Get-Content $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $hasKey = ($cf.apiKey -and $cf.apiKey -ne 'REPLACE_WITH_YOUR_KEY' -and $cf.apiKey.Length -gt 10)
    $wantHw = -not ($cf.homework -and $cf.homework.enabled -eq $false)
    if ($hasKey -and $wantHw) { $HomeworkEnabled = $true }
  } catch { }
}
if ($HomeworkEnabled) { L "作业自动答题: 已启用" } else { L "作业自动答题: 未启用（缺少 API Key）" }
$i = 0
for ($pass = 1; $pass -le 2; $pass++) {
  $i = 0
  if ($pass -eq 2) {
    $pending = @($units | Where-Object { $done -notcontains $_.id -and $blocked -notcontains $_.id })
    L ("=== 第 2 轮补漏：{0} 个单元未完成 ===" -f $pending.Count)
    if ($pending.Count -eq 0) { break }
  }
foreach ($u in $units) {
  $i++
  # Stop cleanly if the user closed the browser instead of hammering a dead connection.
  $alive = $false
  try { Invoke-RestMethod "http://127.0.0.1:$Port/json/version" -TimeoutSec 3 | Out-Null; $alive = $true } catch { }
  if (-not $alive) { L "浏览器已关闭，程序退出"; break }
  if ($done -contains $u.id) { continue }
  # Already finished according to the platform: record it locally and move on.
  if ($null -ne $u.prog -and [double]$u.prog -ge 0.999) {
    if ($done -notcontains $u.id) { Save-Done $u.id }
    continue
  }
  $tag = "[$i/$($units.Count)]"

  switch ([int]$u.type) {
    3 {
      try {
        Nav-Cdp $s "https://www.yuketang.cn/ai-workspace/lms-graph/$classroom/graph/$($u.id)?is_chapter=1&agentFrom=rain_blended&courseType=1" 8000 | Out-Null
        Set-Status "正在阅读图文：$($u.name)"
        L "$tag 图文  $($u.chap)/$($u.name)"
        # The platform accepts a plain visit; it only needs the page to stay open briefly.
        Start-Sleep -Seconds 3
        Save-Done $u.id
      } catch { L "$tag 图文 ERR: $($_.Exception.Message)" }
    }
    0 {
      try {
        Nav-Cdp $s "https://www.yuketang.cn/ai-workspace/lms-graph/$classroom/video/$($u.id)?is_chapter=1&agentFrom=rain_blended&courseType=1" 9000 | Out-Null
        Eval-Cdp $s $Ctrl | Out-Null
        $dur = 0
        for ($k = 0; $k -lt 8; $k++) {
          Start-Sleep -Seconds 2
          $d = Eval-Cdp $s "var v=document.querySelector('video'); v&&isFinite(v.duration)? Math.round(v.duration):0"
          if ($d -and [int]$d -gt 0) { $dur = [int]$d; break }
        }
        if ($dur -le 0) {
          # One retry: a minimized or occluded window makes the player skip loading media.
          Start-Sleep -Seconds 5
          $d = Eval-Cdp $s "var v=document.querySelector('video'); v&&isFinite(v.duration)? Math.round(v.duration):0"
          if ($d) { $dur = [int]$d }
        }
        if ($dur -le 0) { L "$tag 视频 no-video  $($u.chap)/$($u.name)"; break }
        L "$tag 视频  ${dur}s  $($u.chap)/$($u.name)"
        Set-Status ("正在看视频：{0}　2 倍速　全长 {1} 分钟" -f $u.name, [math]::Ceiling($dur / 120))
        $deadline = (Get-Date).AddSeconds([Math]::Max(180, [int]($dur / 2) + 200))
        $ok = $false
        $cur = 0
        while ((Get-Date) -lt $deadline) {
          # Adaptive poll: long sleeps while far from the end, tight near it.
          $wait = 6
          if ($cur -gt 0) { $wait = [Math]::Min(15, [Math]::Max(2, [int](($dur - $cur) / 2))) }
          Start-Sleep -Seconds $wait
          $st = Eval-Cdp $s "var v=document.querySelector('video'); v? JSON.stringify({c:Math.round(v.currentTime),d:Math.round(v.duration||0),e:v.ended}) : ''"
          if (-not $st) { break }
          $o = $st | ConvertFrom-Json
          $cur = [int]$o.c
          $left = [int][Math]::Max(0, ($dur - $cur) / 2)
          Set-Status ("正在看视频：{0}　2 倍速　还剩 {1} 分 {2:00} 秒" -f $u.name, [math]::Floor($left / 60), ($left % 60))
          if ($o.e -or ([int]$o.c -ge ([int]$o.d - 1))) { $ok = $true; break }
          Eval-Cdp $s $Ctrl | Out-Null
        }
        if ($ok) { Save-Done $u.id } else { L "$tag 视频 timeout" }
      } catch { L "$tag 视频 ERR: $($_.Exception.Message)" }
    }
    4 {
      try {
        Nav-Cdp $s "https://www.yuketang.cn/ai-workspace/lms-graph/$classroom/forum/$($u.id)?is_chapter=1&agentFrom=rain_blended&courseType=1" 10000 | Out-Null
        $text = $phrases | Get-Random
        Set-Status "正在发讨论：$($u.name)"

        # The send button enables one microtask (~1ms) after the input event. Poll for it
        # instead of sleeping a fixed amount: click the moment it is ready, and give up
        # after three seconds if something went wrong.
        $fill = "(function(){var t=document.querySelectorAll('textarea')[0];if(!t)return 'no box';" +
                "var st=Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype,'value').set;" +
                "st.call(t,'$text');t.dispatchEvent(new Event('input',{bubbles:true}));return 'filled';})()"
        $r1 = Eval-Cdp $s $fill
        $r2 = ''
        for ($k = 0; $k -lt 30; $k++) {
          $r2 = Eval-Cdp $s "var b=document.querySelector('.prompt-send-btn'); if(!b){'no btn'} else if(b.classList.contains('disabled')){'disabled'} else {'ready'}"
          if ($r2 -ne 'disabled') { break }
          Start-Sleep -Milliseconds 100
        }
        if ($r2 -eq 'ready') {
          $r2 = Eval-Cdp $s "var b=document.querySelector('.prompt-send-btn'); if(!b){'no btn'} else { b.click(); 'clicked' }"
        }

        # Verify the reply actually landed, without a fixed wait.
        $seen = 'missing'
        for ($k = 0; $k -lt 12; $k++) {
          Start-Sleep -Milliseconds 500
          $seen = Eval-Cdp $s "var b=(document.body&&document.body.innerText)||''; b.indexOf('$text')>=0?'ok':'missing'"
          if ($seen -eq 'ok') { break }
        }

        if ($r2 -eq 'clicked' -and $seen -eq 'ok') {
          L "$tag 讨论  $($u.chap)/$($u.name) -> 「$text」"
          Save-Done $u.id
        } else { L "$tag 讨论 失败 fill=$r1 click=$r2 seen=$seen" }
      } catch { L "$tag 讨论 ERR: $($_.Exception.Message)" }
    }
      6 {
        if ($HomeworkEnabled -and (Test-Path (Join-Path $PSScriptRoot 'ykt-exercise.ps1'))) {
          try {
            L "$tag 作业  $($u.chap)/$($u.name)"
            $nodeQ = if ($u.node_id -and [int]$u.node_id -gt 0) { "&node_id=$($u.node_id)" } else { "" }
            $exUrl = "https://www.yuketang.cn/ai-workspace/lms-graph/$classroom/exercise/$($u.id)?is_chapter=1$nodeQ&agentFrom=rain_blended&courseType=1"
            # Up to three attempts: an early exit used to move straight on, leaving the
            # homework half finished until (maybe) the end-of-course sweep.
            $hwDone = $false
            for ($att = 1; $att -le 3; $att++) {
              Nav-Cdp $s $exUrl 12000 | Out-Null
              $frameReady = $false
              for ($k = 0; $k -lt 10; $k++) {
                if ($k -gt 0) { Start-Sleep -Seconds 2 }
                $has = [string](Eval-Cdp $s "String(document.querySelectorAll('iframe').length)")
                if ($has -ne '0') { $frameReady = $true; break }
              }
              if (-not $frameReady) { L "$tag 作业页没加载出来（第 $att 次）"; continue }
              & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'ykt-exercise.ps1') -Root $Root -Port $Port -MaxQ 300
              if ($LASTEXITCODE -eq 0) { Save-Done $u.id; $hwDone = $true; break }
              if ($LASTEXITCODE -eq 3) { $blocked += $u.id; L "$tag 作业被要求核验，跳过（请手动验证一次）"; $hwDone = $true; break }
              L "$tag 作业未做完（第 $att 次，退出码 $LASTEXITCODE），重试"
              Start-Sleep -Seconds (Get-Random -Minimum 3 -Maximum 7)
            }
            if (-not $hwDone) { L "$tag 作业三次未做完，保留待补" }
          } catch { L "$tag 作业 ERR: $($_.Exception.Message)" }
        } else {
          L "$tag 作业 需你自己做  $($u.chap)/$($u.name)"
        }
      }
    default {
      L "$tag 跳过 type=$($u.type)  $($u.chap)/$($u.name)"
    }
  }
}
}

$pct = Eval-Cdp $s "var t=(document.body&&document.body.innerText)||''; (t.match(/完成度[^\n]{0,12}/)||[''])[0]"
L "=== 结束，$pct ==="
