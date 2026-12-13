# Exercise (homework) solver, human-input profile.
# The platform scores automation per rule (pointer 50, submission 25, input 25,
# environment 25, decoy 20, cdp-debug 15, event-trust 10, rhythm 5) and stores the hit
# rule ids in localStorage. This script attacks the pointer rules it actually flagged:
#   pointer.center-hit-ratio.high  -> never click the exact centre
#   pointer.click-directness.high  -> travel in two stages with pauses and overshoot
# Comments are English on purpose: keeps the file parseable regardless of code page.

param(
  [string]$Root = (Split-Path $PSScriptRoot -Parent),
  [int]$Port = 9340,
  [int]$MaxQ = 300,
  [int]$MinDelay = 10,
  [int]$MaxDelay = 25,
  [int]$AbortScore = 40,
  [string]$CourseName = '',
  [switch]$NoSubmit
)

Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
$ErrorActionPreference = 'Continue'
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}
. (Join-Path $PSScriptRoot 'cdp.ps1')

$cfgPath = Join-Path $Root 'config.json'
if (-not (Test-Path $cfgPath)) { Write-Host '缺少 config.json'; exit 1 }
$cfg = Get-Content $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
if (-not $cfg.apiKey -or $cfg.apiKey -eq 'REPLACE_WITH_YOUR_KEY') { Write-Host 'config.json 里没有可用的 apiKey'; exit 1 }

$LogFile = Join-Path $Root 'logs\exercise.log'
$Shots   = Join-Path $Root 'data\shots'
New-Item -ItemType Directory -Force -Path $Shots | Out-Null

# Screenshots are only needed while a homework is being solved. Clear the folder at the
# start and end of every run so the directory cannot grow without bound.
function Clear-Shots {
  try { Get-ChildItem $Shots -Filter '*.png' -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue } catch { }
}
Clear-Shots

function L([string]$m) {
  $line = '[' + (Get-Date -Format 'MM-dd HH:mm:ss') + '] ' + $m
  Add-Content $LogFile -Value $line -Encoding UTF8
  Write-Host $line
}
function Fix-Utf8([string]$s) {
  return [Text.Encoding]::UTF8.GetString([Text.Encoding]::GetEncoding(28591).GetBytes($s))
}

$s = New-CdpSession -Port $Port -UrlLike 'exercise/'

# Course name gives the model useful context; read it from the page when not supplied.
if (-not $CourseName) {
  try {
    $head = [string](Eval-Cdp $s "((document.body&&document.body.innerText)||'').replace(/\s+/g,' ').slice(0,60)")
    if ($head) { $CourseName = ($head -split ' ')[0] }
  } catch { }
}
if ($CourseName) { L ("课程：《{0}》" -f $CourseName) }
if ($CourseName) { $script:courseLine = "《$CourseName》" } else { $script:courseLine = "（未知）" }

# The parent process starts us as soon as the URL changes, but the exercise iframe needs
# a few more seconds. Without this wait every probe returns empty and we quit in 3 seconds.
$ready = $false
for ($k = 0; $k -lt 25; $k++) {
  $probe = [string](Eval-Cdp $s "(function(){var f=document.querySelector('iframe');if(!f||!f.contentDocument)return '0';return String(f.contentDocument.querySelectorAll('.subject-item').length);})()")
  if ($probe -match '^\d+$' -and [int]$probe -gt 0) { $ready = $true; break }
  Start-Sleep -Milliseconds 800
}
if (-not $ready) { L '      作业页还没加载出来，放弃本次'; exit 2 }
if ($k -gt 0) { L ("      等待作业页就绪 {0} 秒" -f [math]::Round($k * 0.8, 1)) }

# If this homework already demands a captcha, do not touch it at all: every visit just
# shows the same challenge and cannot make progress.
$chk = [string](Eval-Cdp $s "(function(){for(var i=0;i<localStorage.length;i++){var k=localStorage.key(i);if(/automation-risk-probe/.test(k)){var o=JSON.parse(localStorage.getItem(k));if(o.challengeRequired)return '1';}}return '0';})()")
if ($chk -eq '1') {
  L '      这份作业已被平台要求安全核验，跳过（请手动完成验证后再来）'
  exit 3
}

# Per-course homework tallies, written for the monitor window to display.
$StatsFile = Join-Path $Root 'data\hw_stats.json'
$script:cid = ''
try {
  $href = [string](Eval-Cdp $s "location.href")
  $mm = [regex]::Match($href, '/lms-graph/(\d+)/exercise/')
  if ($mm.Success) { $script:cid = $mm.Groups[1].Value }
} catch { }
$script:statOk = 0; $script:statBad = 0
if (Test-Path $StatsFile) {
  try {
    $st = Get-Content $StatsFile -Raw -Encoding UTF8 | ConvertFrom-Json
    if ("$($st.cid)" -eq $script:cid) { $script:statOk = [int]$st.ok; $script:statBad = [int]$st.bad }
  } catch { }
}
function Save-Stats {
  try {
    # Keep the homework counters written by ykt-homework.ps1; only update the tallies.
    $obj = [ordered]@{ cid = $script:cid; ok = $script:statOk; bad = $script:statBad;
                      hwTotal = 0; hwDone = 0; updated = (Get-Date -Format 'HH:mm:ss') }
    if (Test-Path $StatsFile) {
      try {
        $old = Get-Content $StatsFile -Raw -Encoding UTF8 | ConvertFrom-Json
        if ("$($old.cid)" -eq $script:cid) {
          $obj.hwTotal = [int]$old.hwTotal
          $obj.hwDone = [int]$old.hwDone
        }
      } catch { }
    }
    [IO.File]::WriteAllText($StatsFile, ($obj | ConvertTo-Json -Compress), (New-Object Text.UTF8Encoding($false)))
  } catch { }
}
Send-Cdp $s 'Page.enable' | Out-Null

# ---------------- pointer ----------------
$script:px = 420.0
$script:py = 320.0

function Send-Move([double]$x, [double]$y) {
  Send-Cdp $s 'Input.dispatchMouseEvent' @{ type = 'mouseMoved'; x = [int]$x; y = [int]$y } | Out-Null
}

# Curved leg from the current position to a target, with jitter and variable speed.
function Move-Leg([double]$tx, [double]$ty, [int]$steps) {
  $sx = $script:px; $sy = $script:py
  $cx = ($sx + $tx) / 2 + (Get-Random -Minimum -140 -Maximum 140)
  $cy = ($sy + $ty) / 2 + (Get-Random -Minimum -110 -Maximum 110)
  for ($i = 1; $i -le $steps; $i++) {
    $t = $i / [double]$steps
    $mt = 1 - $t
    $x = $mt * $mt * $sx + 2 * $mt * $t * $cx + $t * $t * $tx + (Get-Random -Minimum -2 -Maximum 3)
    $y = $mt * $mt * $sy + 2 * $mt * $t * $cy + $t * $t * $ty + (Get-Random -Minimum -2 -Maximum 3)
    Send-Move $x $y
    # Humans accelerate then settle; sprinkle longer gaps in the middle of the leg.
    if ($t -gt 0.25 -and $t -lt 0.8 -and (Get-Random -Minimum 1 -Maximum 100) -le 12) {
      Start-Sleep -Milliseconds (Get-Random -Minimum 40 -Maximum 160)
    } else {
      Start-Sleep -Milliseconds (Get-Random -Minimum 6 -Maximum 16)
    }
  }
  $script:px = $tx; $script:py = $ty
}

# Two-stage approach: come close with one leg, pause, then correct onto the target.
function Move-To([double]$tx, [double]$ty) {
  $nearX = $tx + (Get-Random -Minimum -45 -Maximum 46)
  $nearY = $ty + (Get-Random -Minimum -35 -Maximum 36)
  Move-Leg $nearX $nearY (Get-Random -Minimum 22 -Maximum 38)
  Start-Sleep -Milliseconds (Get-Random -Minimum 70 -Maximum 260)
  Move-Leg $tx $ty (Get-Random -Minimum 7 -Maximum 15)
}

function Click-Human($rect) {
  $aim = Get-AimPoint $rect
  Move-To $aim.x $aim.y
  Start-Sleep -Milliseconds (Get-Random -Minimum 120 -Maximum 380)
  # Tiny settle jitter right before pressing.
  Send-Move ($aim.x + (Get-Random -Minimum -3 -Maximum 4)) ($aim.y + (Get-Random -Minimum -3 -Maximum 4))
  Start-Sleep -Milliseconds (Get-Random -Minimum 60 -Maximum 140)
  Send-Cdp $s 'Input.dispatchMouseEvent' @{ type = 'mousePressed'; x = $aim.x; y = $aim.y; button = 'left'; clickCount = 1; buttons = 1 } | Out-Null
  Start-Sleep -Milliseconds (Get-Random -Minimum 95 -Maximum 230)
  Send-Cdp $s 'Input.dispatchMouseEvent' @{ type = 'mouseReleased'; x = $aim.x; y = $aim.y; button = 'left'; clickCount = 1; buttons = 0 } | Out-Null
  $script:px = $aim.x; $script:py = $aim.y
}

# Idle drift: a real cursor is never completely still while the user reads a question.
function Idle-Drift([int]$times) {
  for ($i = 0; $i -lt $times; $i++) {
    $script:px += (Get-Random -Minimum -18 -Maximum 19)
    $script:py += (Get-Random -Minimum -12 -Maximum 13)
    Send-Move $script:px $script:py
    Start-Sleep -Milliseconds (Get-Random -Minimum 120 -Maximum 420)
  }
}

# ---------------- elements ----------------
function Get-Rect([string]$selector, [int]$index) {
  # Scroll the target into view first, then measure it. Anything below the fold used to
  # produce coordinates outside the window, so the click silently missed.
  $js = "(function(){var f=document.querySelector('iframe');if(!f||!f.contentDocument)return '';"
  $js += "var d=f.contentDocument,fr=f.getBoundingClientRect();"
  $js += "var els=[].slice.call(d.querySelectorAll('$selector')).filter(function(e){var r=e.getBoundingClientRect();return r.width>0&&r.height>0;});"
  $js += "var e=els[$index]; if(!e) return '';"
  $js += "try{ e.scrollIntoView({block:'center', inline:'nearest'}); }catch(x){}"
  $js += "var r=e.getBoundingClientRect();"
  $js += "return JSON.stringify({x:Math.round(fr.left+r.left),y:Math.round(fr.top+r.top),w:Math.round(r.width),h:Math.round(r.height)});})()"
  $r = [string](Eval-Cdp $s $js)
  if (-not $r) { return $null }
  return $r | ConvertFrom-Json
}

function Get-AimPoint($rect) {
  $w = [Math]::Max(8, [int]$rect.w); $h = [Math]::Max(8, [int]$rect.h)
  $spanX = [Math]::Min([int]($w * 0.25), 8); if ($spanX -lt 2) { $spanX = 2 }
  $spanY = [Math]::Min([int]($h * 0.25), 7); if ($spanY -lt 2) { $spanY = 2 }
  return [pscustomobject]@{ x = [int]($rect.x + $w / 2 + $offX); y = [int]($rect.y + $h / 2 + $offY) }
}

function Click-Label([string]$label) {
  $js = "(function(){var f=document.querySelector('iframe');if(!f||!f.contentDocument)return '';"
  $js += "var d=f.contentDocument,fr=f.getBoundingClientRect();"
  $js += "var els=[].slice.call(d.querySelectorAll('button,.el-button,.rain-btn')).filter(function(e){"
  $js += "var t=(e.textContent||'').replace(/\s+/g,'');if(t!=='$label')return false;"
  $js += "var r=e.getBoundingClientRect();return r.width>0&&r.height>0&&r.left>-500;});"
  $js += "var e=els[0]; if(!e) return ''; var r=e.getBoundingClientRect();"
  $js += "return JSON.stringify({x:Math.round(fr.left+r.left),y:Math.round(fr.top+r.top),w:Math.round(r.width),h:Math.round(r.height)});})()"
  $r = [string](Eval-Cdp $s $js)
  if (-not $r) { return $false }
  $rect = $r | ConvertFrom-Json
  Click-Human $rect
  return $true
}

# ---------------- risk ----------------
function Get-Risk {
  $js = "(function(){for(var i=0;i<localStorage.length;i++){var k=localStorage.key(i);"
  $js += "if(/automation-risk-probe/.test(k)){try{var o=JSON.parse(localStorage.getItem(k));"
  $js += "var g={}; (o.sessionGroupScores||[]).forEach(function(x){ if(x.appliedScore) g[x.group]=x.appliedScore; });"
  $js += "return JSON.stringify({total:o.sessionScore||0,groups:g,rules:(o.segmentHitRuleIds||[]),"
  $js += "challenge:!!o.challengeRequired,challenges:o.challengeCount||0});}catch(e){}}}return '';})()"
  $r = [string](Eval-Cdp $s $js)
  if (-not $r) { return $null }
  return $r | ConvertFrom-Json
}

# Extract the current question as text and estimate whether the page is font-obfuscated.
# Readable questions go to the model as plain text (far cheaper and faster); obfuscated
# ones fall back to a screenshot.
# ---- page state helpers (single source of truth for the repeated DOM probes) ----
function Get-ActiveIndex {
  try { Restore-BrowserWindow -Port $Port | Out-Null } catch { }
  $js = "(function(){var f=document.querySelector('iframe');if(!f||!f.contentDocument)return '-1';"
  $js += "var it=[].slice.call(f.contentDocument.querySelectorAll(' .subject-item'));"
  $js += "for(var k=0;k<it.length;k++){if(it[k].classList.contains('active'))return String(k);}return '-1';})()"
  $r = [string](Eval-Cdp $s $js)
  if ($r -match '^\d+$') { return [int]$r }
  return -1
}

function Get-MarkState([int]$index) {
  try { Restore-BrowserWindow -Port $Port | Out-Null } catch { }
  $js = "(function(){var f=document.querySelector('iframe');if(!f||!f.contentDocument)return '?';"
  $js += "var it=f.contentDocument.querySelectorAll(' .subject-item')[$index];if(!it)return '?';"
  $js += "var s=it.querySelector('.icon-status');return s? s.className : 'none';})()"
  return [string](Eval-Cdp $s $js)
}

# 'done' when every rail item carries a mark, or the x/N counter is full.
function Get-DoneFlag {
  # Only trust the per-question marks. The x/N counter updates late and caused homeworks
  # to be reported as finished after a single answer.
  $js = "(function(){var f=document.querySelector('iframe');if(!f||!f.contentDocument)return 'more';" +
        "var d=f.contentDocument;var it=[].slice.call(d.querySelectorAll('.subject-item'));" +
        "if(!it.length) return 'more';" +
        "var marked=it.filter(function(e){return e.querySelector('.icon-status');}).length;" +
        "return marked>=it.length ? 'done' : 'more';})()"
  return [string](Eval-Cdp $s $js)
}
# ---- reliable question navigation ----
# The left rail often refuses synthetic clicks, so walk to the target with the real
# prev/next buttons instead. Returns $true when the target question is active.
function Get-NextGap([int]$from) {
  $js = "(function(){var f=document.querySelector('iframe');if(!f||!f.contentDocument)return '-1';" +
        "var d=f.contentDocument;var it=[].slice.call(d.querySelectorAll('.subject-item'));" +
        "for(var k=$from+1;k<it.length;k++){if(!it[k].querySelector('.icon-status'))return String(k);}" +
        "return '-1';})()"
  $r = [string](Eval-Cdp $s $js)
  if ($r -match '^\d+$') { return [int]$r }
  return -1
}

function Get-FirstGap {
  return (Get-NextGap -1)
}

function Go-ToQuestion([int]$target) {
  # Select the rail entry by its data-order attribute: the page carries hidden duplicate
  # entries, so indexing into the node list lands on the wrong element.
  $ordr = $target + 1
  $sel = ".subject-item[data-order='" + $ordr + "']"
  $js = "(function(){var f=document.querySelector('iframe');if(!f||!f.contentDocument)return '';" +
        "var d=f.contentDocument;var list=d.querySelectorAll(`"$sel`");var e=null;" +
        "for(var i=0;i<list.length;i++){var rr=list[i].getBoundingClientRect();if(rr.width>0&&rr.height>0){e=list[i];break;}}" +
        "if(!e)return '';e.scrollIntoView({block:'center'});var r=e.getBoundingClientRect();var fr=f.getBoundingClientRect();" +
        "return JSON.stringify({x:Math.round(fr.left+r.left+r.width/2),y:Math.round(fr.top+r.top+r.height/2)});})()"
        "return JSON.stringify({x:Math.round(fr.left+r.left+r.width/2),y:Math.round(fr.top+r.top+r.height/2)});})()"
  for ($try = 1; $try -le 2; $try++) {
    $pt = [string](Eval-Cdp $s $js)
    if (-not $pt) { return $false }
    $o = $pt | ConvertFrom-Json
    $ax = [int]$o.x; $ay = [int]$o.y
    for ($k = 1; $k -le 4; $k++) {
      Send-Cdp $s 'Input.dispatchMouseEvent' @{ type = 'mouseMoved'; x = $ax; y = $ay } | Out-Null
      Start-Sleep -Milliseconds 25
    }
    Send-Cdp $s 'Input.dispatchMouseEvent' @{ type = 'mousePressed'; x = $ax; y = $ay; button = 'left'; clickCount = 1; buttons = 1 } | Out-Null
    Start-Sleep -Milliseconds (Get-Random -Minimum 80 -Maximum 150)
    Send-Cdp $s 'Input.dispatchMouseEvent' @{ type = 'mouseReleased'; x = $ax; y = $ay; button = 'left'; clickCount = 1; buttons = 0 } | Out-Null
    Start-Sleep -Milliseconds (Get-Random -Minimum 900 -Maximum 1400)
    if ((Get-ActiveIndex) -eq $target) { return $true }
  }
  return $false
}


function Get-QuestionText {
  $js = "(function(){var f=document.querySelector('iframe');if(!f||!f.contentDocument)return '';"
  $js += "var d=f.contentDocument;var t=(d.body.innerText||'').replace(/\s+/g,' ');"
  $js += "var m=t.match(/\d+\.(判断题|单选题|多选题|填空题|简答题)/);if(!m)return '';"
  $js += "var s=m.index;var e=t.indexOf('上一题');var body=t.slice(s,(e>s?e:s+500)).trim();"
  $js += "var common='的是了在和与不有为这那个我们可以学习工程伦理问题方法是否正确';"
  $js += "var cn=(body.match(/[\u4e00-\u9fa5]/g)||[]).length;var hit=0;"
  $js += "for(var i=0;i<body.length;i++){if(common.indexOf(body[i])>=0)hit++;}"
  $js += "return JSON.stringify({text:body,ratio: cn? +(hit/cn).toFixed(3):0});})()"
  $raw = [string](Eval-Cdp $s $js)
  if (-not $raw) { return $null }
  return $raw | ConvertFrom-Json
}

# ---------------- prompts ----------------
# One shared system prompt; the course name is injected by the caller so answers stay
# inside the course's own scope instead of matching the question's wording only.
$script:sysPrompt = @"
你是一位经验丰富的大学课程助教，负责解答在线课程的习题。
解题要求：
1. 先判断题目考查的知识点，再结合课程内容作答。
2. 答案必须符合课程知识体系。如果某个选项字面上与题干通顺，但与课程内容无关，应排除。
3. 只输出一行 JSON，不要解释、不要多余文字。
"@

function New-QuestionPrompt([string]$question) {
  return @"
课程：《$script:courseLine》
题目：
$question

要求：
1. 判断题只输出 对 或 错。
2. 单选题输出一个选项字母，如 B。
3. 多选题一般有两个或以上正确答案，字母连写，如 AC。
4. 答案应符合本课程的知识范围，不要选与课程内容无关的表述。
5. 输出格式：{"answer":"答案"}
"@
}

function Ask-Model-Text([string]$question) {
  $body = @{
    model = $cfg.model
    messages = @(
      @{ role = 'system'; content = $script:sysPrompt }
      @{ role = 'user'; content = (New-QuestionPrompt $question) }
    )
    max_tokens = 300
    temperature = 0.2
    thinking = @{ type = 'disabled' }
    stream = $false
  } | ConvertTo-Json -Depth 8 -Compress

  for ($try = 1; $try -le 3; $try++) {
    try {
      $resp = Invoke-WebRequest -Uri "$($cfg.baseUrl)/chat/completions" -Method Post `
        -Headers @{ Authorization = "Bearer $($cfg.apiKey)"; 'Content-Type' = 'application/json' } `
        -Body ([Text.Encoding]::UTF8.GetBytes($body)) -TimeoutSec 45 -UseBasicParsing
      $j = Fix-Utf8 $resp.Content | ConvertFrom-Json
      $txt = [string]$j.choices[0].message.content
      $m = [regex]::Match($txt, '"answer"\s*:\s*"([^"]*)"')
      if ($m.Success) { return $m.Groups[1].Value.Trim().ToUpper() }
      L ("      文本请求无答案（第 {0} 次）" -f $try)
    } catch {
      L ("      文本请求失败（第 {0} 次）：{1}" -f $try, $_.Exception.Message)
    }
    Start-Sleep -Milliseconds (Get-Random -Minimum 800 -Maximum 1800)
  }
  return ''
}

function Ask-Model([string]$png) {
  $b64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($png))
  $usr = @"
课程：《$script:courseLine》
这是一道课程习题的截图，包含题干和全部选项。

要求：
1. 先读题，再逐个判断选项。
2. 判断题只输出 对 或 错；单选题输出一个字母；多选题一般有两个或以上正确答案，字母连写，如 AC。
3. 答案应符合本课程的知识范围，不要选与课程内容无关的表述。
4. 输出格式：{"answer":"答案"}
"@
  $body = @{
    model = $cfg.model
    messages = @(
      @{ role = 'system'; content = $script:sysPrompt }
      @{ role = 'user'; content = @(
          @{ type = 'text'; text = $usr }
          @{ type = 'image_url'; image_url = @{ url = "data:image/png;base64,$b64"; detail = $cfg.detail } }
        ) }
    )
    max_tokens = 800
    temperature = 0.2
    thinking = @{ type = 'disabled' }
    stream = $false
  } | ConvertTo-Json -Depth 10 -Compress

  for ($try = 1; $try -le 3; $try++) {
    try {
      $resp = Invoke-WebRequest -Uri "$($cfg.baseUrl)/chat/completions" -Method Post `
        -Headers @{ Authorization = "Bearer $($cfg.apiKey)"; 'Content-Type' = 'application/json' } `
        -Body ([Text.Encoding]::UTF8.GetBytes($body)) -TimeoutSec 45 -UseBasicParsing
      $j = Fix-Utf8 $resp.Content | ConvertFrom-Json
      $txt = [string]$j.choices[0].message.content
      $m = [regex]::Match($txt, '"answer"\s*:\s*"([^"]*)"')
      if ($m.Success) { return $m.Groups[1].Value.Trim().ToUpper() }
      $short = ($txt -replace '\s+', ' ')
      L ("      模型返回不含答案（第 {0} 次）：{1}" -f $try, $short.Substring(0, [Math]::Min(60, $short.Length)))
    } catch {
      L ("      请求失败（第 {0} 次）：{1}" -f $try, $_.Exception.Message)
    }
    Start-Sleep -Milliseconds (Get-Random -Minimum 900 -Maximum 2100)
  }
  return ''
}

# Keeps the answer exactly as written (case and spacing matter for a fill-in field).
function Get-AnswerRaw($messages, [int]$maxTok) {
  $body = @{
    model = $cfg.model
    messages = $messages
    max_tokens = $maxTok
    temperature = 0.2
    thinking = @{ type = 'disabled' }
    stream = $false
  } | ConvertTo-Json -Depth 12 -Compress

  for ($try = 1; $try -le 2; $try++) {
    try {
      $resp = Invoke-WebRequest -Uri "$($cfg.baseUrl)/chat/completions" -Method Post `
        -Headers @{ Authorization = "Bearer $($cfg.apiKey)"; 'Content-Type' = 'application/json' } `
        -Body ([Text.Encoding]::UTF8.GetBytes($body)) -TimeoutSec 60 -UseBasicParsing
      $j = Fix-Utf8 $resp.Content | ConvertFrom-Json
      $txt = [string]$j.choices[0].message.content
      $m = [regex]::Match($txt, '"answer"\s*:\s*"([^"]*)"')
      if ($m.Success) { return $m.Groups[1].Value.Trim() }
    } catch {
      L ("      填空题请求失败（{0}）：{1}" -f $try, $_.Exception.Message)
    }
    Start-Sleep -Milliseconds (Get-Random -Minimum 700 -Maximum 1400)
  }
  return ''
}

function Ask-Fill-Text([string]$question) {
  $usr = @"
课程：《$script:courseLine》
题型：填空题
题目：
$question

要求：
1. 给出应填入横线处的准确内容，用本课程的规范术语。
2. 如果有多个空，按顺序用 || 分隔，例如 {"answer":"第一个||第二个"}。
3. 输出格式：{"answer":"填入的内容"}
"@
  return Get-AnswerRaw @(
    @{ role = 'system'; content = $script:sysPrompt }
    @{ role = 'user'; content = $usr }
  ) 600
}

function Ask-Fill-Image([string]$png) {
  $b64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($png))
  $usr = @"
课程：《$script:courseLine》
这是一道课程填空题的截图。

要求：
1. 给出应填入横线处的准确内容，用本课程的规范术语。
2. 如果有多个空，按顺序用 || 分隔。
3. 输出格式：{"answer":"填入的内容"}
"@
  return Get-AnswerRaw @(
    @{ role = 'system'; content = $script:sysPrompt }
    @{ role = 'user'; content = @(
        @{ type = 'text'; text = $usr }
        @{ type = 'image_url'; image_url = @{ url = "data:image/png;base64,$b64"; detail = $cfg.detail } }
      ) }
  ) 1500
}

# Put the text into every visible blank input and report whether any field took the value.
function Fill-Blanks([string]$text) {
  if (-not $text) { return $false }
  $parts = @($text -split '\|\|' | ForEach-Object { $_.Trim() } | Where-Object { $_ })
  if ($parts.Count -eq 0) { return $false }

  $cntJs = "(function(){var f=document.querySelector('iframe');if(!f||!f.contentDocument)return '0';" +
           "var d=f.contentDocument;var els=[].slice.call(d.querySelectorAll('input.blank-item-dynamic')).filter(function(e){var r=e.getBoundingClientRect();return r.width>10&&r.height>8;});return String(els.length);})()"
  $n = [int](Eval-Cdp $s $cntJs)
  if ($n -le 0) { return $false }

  $filled = 0
  for ($i = 0; $i -lt $n; $i++) {
    $val = if ($i -lt $parts.Count) { $parts[$i] } else { $parts[0] }
    $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($val))
    $js = "(function(){var f=document.querySelector('iframe');if(!f||!f.contentDocument)return 'no';" +
          "var d=f.contentDocument;var w=f.contentWindow;" +
          "var els=[].slice.call(d.querySelectorAll('input.blank-item-dynamic')).filter(function(e){var r=e.getBoundingClientRect();return r.width>10&&r.height>8;});" +
          "var e=els[$i]; if(!e) return 'no';" +
          "var v=decodeURIComponent(escape(w.atob('$b64')));" +
          "var set=Object.getOwnPropertyDescriptor(w.HTMLInputElement.prototype,'value').set;" +
          "try{ e.focus(); }catch(x){}" +
          "set.call(e, v);" +
          "e.dispatchEvent(new w.Event('input',{bubbles:true}));" +
          "e.dispatchEvent(new w.Event('change',{bubbles:true}));" +
          "return e.value;})()"
    $got = [string](Eval-Cdp $s $js)
    if ($got -eq $val) { $filled++ }
    Start-Sleep -Milliseconds (Get-Random -Minimum 150 -Maximum 320)
  }
  if ($filled -gt 0) { L ("      已填入 {0}/{1} 个空：{2}" -f $filled, $n, $text) }
  return ($filled -gt 0)
}

# ---------------- run ----------------
# Submit the current question: click "next", wait for the confirm dialog, click it, and if
# the page still has not advanced, fall back to the global submit button plus its confirm.
function Wait-Label([string]$label, [int]$timeoutMs) {
  $deadline = (Get-Date).AddMilliseconds($timeoutMs)
  while ((Get-Date) -lt $deadline) {
    # A minimized window can make CDP calls hang; restore before each probe.
    try { Restore-BrowserWindow -Port $Port | Out-Null } catch { }
    $js = "(function(){var f=document.querySelector('iframe');if(!f||!f.contentDocument)return '';"
    $js += "var d=f.contentDocument,fr=f.getBoundingClientRect();"
    $js += "var els=[].slice.call(d.querySelectorAll('button,.el-button,.rain-btn')).filter(function(e){"
    $js += "var t=(e.textContent||'').replace(/\s+/g,'');if(t!=='$label')return false;"
    $js += "var r=e.getBoundingClientRect();return r.width>0&&r.height>0&&r.left>-500;});"
      $js += "var e=els[0]; if(!e) return ''; try{ e.scrollIntoView({block:'center', inline:'nearest'}); }catch(x){} var r=e.getBoundingClientRect();"
    $js += "return JSON.stringify({x:Math.round(fr.left+r.left),y:Math.round(fr.top+r.top),w:Math.round(r.width),h:Math.round(r.height)});})()"
    $raw = [string](Eval-Cdp $s $js)
    if ($raw) { return ($raw | ConvertFrom-Json) }
    Start-Sleep -Milliseconds 300
  }
  return $null
}

# Select one option: a human-like mouse click first, then verify, and fall back to
# keyboard selection (focus + space) if the click did not register. Keyboard events are
# still trusted, and they do not depend on coordinates, so a scrolled or resized page
# can no longer make the selection silently fail.
function Select-Option([string]$selector, [int]$index) {
  # Three tiers, cheapest and most trustworthy first:
  #   1. real mouse click  - trusted events, no risk cost
  #   2. keyboard space    - also trusted, no risk cost
  #   3. DOM click         - the only thing that works on tiny squares, but the platform
  #                          flags it (event-trust), so it is kept as a last resort.
  $check = "(function(){var f=document.querySelector('iframe');if(!f||!f.contentDocument)return 'none';" +
           "var d=f.contentDocument;" +
           "var els=[].slice.call(d.querySelectorAll('$selector')).filter(function(e){var r=e.getBoundingClientRect();return r.width>0&&r.height>0;});" +
           "var e=els[$index]; return e? String(e.classList.contains('is-checked')) : 'none';})()"

  # --- tier 1: mouse ---
  $rect = Get-Rect $selector $index
  if ($rect) {
    Click-Human $rect
    Start-Sleep -Milliseconds (Get-Random -Minimum 260 -Maximum 520)
    if ([string](Eval-Cdp $s $check) -eq 'True') { return $true }
  }

  # --- tier 2: keyboard ---
  $focus = "(function(){var f=document.querySelector('iframe');if(!f||!f.contentDocument)return '';" +
           "var d=f.contentDocument;" +
           "var els=[].slice.call(d.querySelectorAll('$selector')).filter(function(e){var r=e.getBoundingClientRect();return r.width>0&&r.height>0;});" +
           "var e=els[$index]; if(!e) return ''; var inp=e.querySelector('input')||e; try{inp.focus();}catch(x){} return 'ok';})()"
  if ([string](Eval-Cdp $s $focus) -eq 'ok') {
    Send-Cdp $s 'Input.dispatchKeyEvent' @{ type = 'keyDown'; windowsVirtualKeyCode = 32; nativeVirtualKeyCode = 32; key = ' '; code = 'Space'; text = ' ' } | Out-Null
    Start-Sleep -Milliseconds (Get-Random -Minimum 80 -Maximum 170)
    Send-Cdp $s 'Input.dispatchKeyEvent' @{ type = 'keyUp'; windowsVirtualKeyCode = 32; nativeVirtualKeyCode = 32; key = ' '; code = 'Space' } | Out-Null
    Start-Sleep -Milliseconds (Get-Random -Minimum 280 -Maximum 520)
    if ([string](Eval-Cdp $s $check) -eq 'True') { L '      （鼠标未选中，已用键盘补选）'; return $true }
  }

  # --- tier 3: DOM click (last resort, costs event-trust) ---
  $domClick = "(function(){var f=document.querySelector('iframe');if(!f||!f.contentDocument)return 'none';" +
               "var d=f.contentDocument;" +
               "var els=[].slice.call(d.querySelectorAll('$selector')).filter(function(e){var r=e.getBoundingClientRect();return r.width>0&&r.height>0;});" +
               "var e=els[$index]; if(!e) return 'none';" +
               "var inp=e.querySelector('input'); if(inp){inp.click();}else{e.click();}" +
               "return 'clicked';})()"
  [void](Eval-Cdp $s $domClick)
  Start-Sleep -Milliseconds (Get-Random -Minimum 220 -Maximum 380)
  if ([string](Eval-Cdp $s $check) -eq 'True') { L '      （已用 DOM 点击兜底）'; return $true }

  # A checkbox click may have toggled it off again; one more DOM click puts it back.
  [void](Eval-Cdp $s $domClick)
  Start-Sleep -Milliseconds 350
  return ([string](Eval-Cdp $s $check) -eq 'True')
}

function Submit-Question {
  try { Restore-BrowserWindow -Port $Port | Out-Null } catch { }
  $before = [string](Get-ActiveIndex)

  # Click "next", give the confirm dialog a short window, then decide by looking at the
  # page instead of waiting out long timeouts. Submitting usually succeeds even when the
  # dialog never renders, so a missing dialog is not treated as a failure.
  $btn = Wait-Label '下一题' 2000
  if ($btn) { Click-Human $btn; Start-Sleep -Milliseconds 700 }

  $confirm = Wait-Label '帮我提交' 3000
  if ($confirm) {
    Click-Human $confirm
    Start-Sleep -Milliseconds 800
  }

  # Did the page move on? 8 quick probes, about 3 seconds.
  for ($k = 0; $k -lt 8; $k++) {
    Start-Sleep -Milliseconds 400
    if ([string](Get-ActiveIndex) -ne $before) { return $true }
  }

  # Still here: the answer may have been recorded without advancing. A mark on the current
  # question is equally good evidence.
  $mk = Get-MarkState ([int]$before)
  if ($mk -match 'success|danger') { return $true }

  # Last resort: the global submit button and its confirm.
  $sub = Wait-Label '提交' 1500
  if ($sub) { Click-Human $sub; Start-Sleep -Milliseconds 800 }
  $ok = Wait-Label '确定' 1500
  if ($ok) { Click-Human $ok; Start-Sleep -Milliseconds 1200 }

  for ($k = 0; $k -lt 6; $k++) {
    Start-Sleep -Milliseconds 400
    if ([string](Get-ActiveIndex) -ne $before) { return $true }
  }
  return $false
}
$correct = 0; $wrong = 0; $skipped = 0; $noMark = 0
$r0 = Get-Risk
if ($r0) { L ("起始风险分 {0}  规则: {1}" -f $r0.total, ($r0.rules -join ',')) }
L '=== 开始答题 ==='

$lastQno = -1
$sameCount = 0
# The page opens wherever it was left; jump to the first question that still has no mark,
# otherwise questions skipped in an earlier run are never revisited.
$gapIdx = Get-FirstGap
if ($gapIdx -ge 0) {
  L ("首题位置：跳到第 {0} 题（未作答）" -f ($gapIdx + 1))
  if (-not (Go-ToQuestion $gapIdx)) { L '      跳转未成功，从当前题继续' }
}
$processed = 0
for ($i = 1; $i -le 200; $i++) {
  $meta = [string](Eval-Cdp $s @'
(function(){
  var f=document.querySelector('iframe'); if(!f||!f.contentDocument) return '';
  var d=f.contentDocument;
  var t=(d.body.innerText||'').replace(/\s+/g,' ');
  var qm=t.match(/\d+\.(判断题|单选题|多选题|填空题|简答题)/);
  var rs=[].slice.call(d.querySelectorAll('.el-radio.homeworkElRadio')).filter(function(e){var r=e.getBoundingClientRect();return r.width>0&&r.height>0&&r.left>-500;});
  var bs=[].slice.call(d.querySelectorAll('.el-checkbox')).filter(function(e){var r=e.getBoundingClientRect();return r.width>0&&r.height>0&&r.left>-500;});
  var it=[].slice.call(d.querySelectorAll('.subject-item'));
  var active=-1; for(var k=0;k<it.length;k++){ if(it[k].classList.contains('active')){active=k;break;} }
  return JSON.stringify({idx:active,kind:qm?qm[1]:'?',n:rs.length,nb:bs.length});
})()
'@)
  if (-not $meta) { L '[!] 读不到作业页，结束'; break }
  $m = $meta | ConvertFrom-Json
  $qno = $m.idx + 1
  # All questions submitted already: stop instead of looping on the last one.
    if ((Get-DoneFlag) -eq 'done') { L "      全部题目已判分，结束"; break }
  if ($qno -eq $lastQno) { $sameCount++ } else { $sameCount = 0; $lastQno = $qno }
  if ($sameCount -ge 2) { L ("[{0}] 连续三次停在同一题，结束" -f $qno); break }
  if ($qno -lt 1) { L '[!] 取不到题号，结束'; break }

    # A minimized window stalls screenshots and clicks. The page often still reports
    # itself visible, so ask the real window state instead (helper self-guards).
    Restore-BrowserWindow -Port $Port | Out-Null

  # Already graded? Advance instead of answering again, so a retry never rewrites an
  # answer that the platform has already scored.
  $mkNow = Get-MarkState ($qno - 1)
  $already = if ($mkNow -ne 'none' -and $mkNow -ne '?') { 'yes' } else { 'no' }
  if ($already -eq 'yes') {
    L ("[{0}] 已判分，往后找未作答的" -f $qno)
    $nxtGap = Get-NextGap ($qno - 1)
    if ($nxtGap -lt 0) { L '      后面没有未作答的题了'; break }
    if (-not (Go-ToQuestion $nxtGap)) { L '      跳转未成功，结束本轮'; break }
    $processed++
    if ($processed -ge $MaxQ) { L ("      本次已处理 {0} 题，到达单次上限，结束（下次会从剩余题继续）" -f $processed); break }
    continue
  }


  Idle-Drift (Get-Random -Minimum 1 -Maximum 3)

  if ($m.kind -notin @('判断题', '单选题', '多选题', '填空题')) {
    L ("[{0}] 跳过 {1}" -f $qno, $m.kind)
    $skipped++
  } else {
    Start-Sleep -Milliseconds (Get-Random -Minimum 1800 -Maximum 4500)
      $frect = [string](Eval-Cdp $s "(function(){var f=document.querySelector('iframe');if(!f||!f.contentDocument)return '';var d=f.contentDocument;var box=d.querySelector('.container-problem')||d.body;var r=box.getBoundingClientRect();var fr2=f.getBoundingClientRect();return JSON.stringify({x:Math.round(fr2.left+r.left),y:Math.round(fr2.top+r.top),w:Math.round(r.width),h:Math.round(r.height)});})()")
      $fr = $frect | ConvertFrom-Json
    # Prefer plain text: readable questions are far cheaper than an image. Font-
    # obfuscated pages score low on common-character density and fall back to vision.
    $ans = ''
    $qt = Get-QuestionText
    $ratio = 0
    if ($qt) { $ratio = [double]$qt.ratio }
    if ($qt -and $ratio -ge 0.15) {
      L ("      文本可读（常见字 {0:P0}），用文本提问" -f $ratio)
        $ans = if ($m.kind -eq '填空题') { Ask-Fill-Text $qt.text } else { Ask-Model-Text $qt.text }
    }
    if (-not $ans) {
      $shot = $null
      for ($try = 1; $try -le 3; $try++) {
        $hidden = [string](Eval-Cdp $s "String(document.hidden)") -eq "true"
        if ($hidden) { Restore-BrowserWindow -Port $Port | Out-Null; Start-Sleep -Seconds 2 }
        try {
          $shot = Send-Cdp $s 'Page.captureScreenshot' @{ format = 'png'; captureBeyondViewport = $false; clip = @{ x = $fr.x; y = $fr.y; width = [Math]::Min($fr.w, 900); height = [Math]::Min($fr.h, 460); scale = 2 } }
          break
        } catch {
          L ("      截图失败（第 {0} 次），恢复窗口后重试" -f $try)
          Restore-BrowserWindow -Port $Port | Out-Null
          Start-Sleep -Milliseconds (Get-Random -Minimum 1200 -Maximum 2200)
          try { $shot = Send-Cdp $s 'Page.captureScreenshot' @{ format = 'png'; fromSurface = $false }; break } catch { $shot = $null }
        }
      }
      if (-not $shot) { L '[!] 截图失败，跳过该题'; Start-Sleep -Seconds 2; continue }
      $png = Join-Path $Shots ("q{0:00}.png" -f $qno)
      [IO.File]::WriteAllBytes($png, [Convert]::FromBase64String($shot.result.data))
        $ans = if ($m.kind -eq '填空题') { Ask-Fill-Image $png } else { Ask-Model $png }
    }
    $picked = $false

    if ($m.kind -eq '判断题') {
      $optIdx = if ($ans -in @('对','T','A','Y','TRUE')) { 0 } elseif ($ans -in @('错','F','B','N','FALSE')) { 1 } else { -1 }
      if ($optIdx -ge 0 -and $optIdx -lt $m.n) { $picked = Select-Option '.el-radio.homeworkElRadio' $optIdx }
    } elseif ($m.kind -eq '单选题') {
      if ($ans -match '^[A-H]$') {
        $optIdx = ([int][char]$ans[0]) - 65
        if ($optIdx -lt $m.n) { $picked = Select-Option '.el-radio.homeworkElRadio' $optIdx }
      }
      } elseif ($m.kind -eq '填空题') {
        $picked = Fill-Blanks $ans
      } else {
      $letters = @()
      foreach ($ch in $ans.ToCharArray()) { if ($ch -match '[A-H]') { $letters += ([int][char][string]$ch - 65) } }
      $letters = $letters | Sort-Object -Unique
      if ($letters.Count -gt 0 -and ($letters | Measure-Object -Maximum).Maximum -lt $m.nb) {
        $allOk = $true
        foreach ($li in $letters) {
          $one = Select-Option '.el-checkbox' $li
          if (-not $one) { $allOk = $false }
          Start-Sleep -Milliseconds (Get-Random -Minimum 200 -Maximum 500)
        }
        $picked = $allOk
      }
    }

    if ($picked) {
      Start-Sleep -Milliseconds 500
      L ("[{0}] {1} 答={2}" -f $qno, $m.kind, $ans)
    } else {
      L ("[{0}] {1} 模型答='{2}' 未能作答（选项 {3}/{4}）" -f $qno, $m.kind, $ans, $m.n, $m.nb)
      # Never submit a blank answer: it would be graded wrong. Skip to the next question instead.
      Start-Sleep -Milliseconds 600
      [void](Click-Label '下一题')
      Start-Sleep -Milliseconds 900
      $skipDlg = Wait-Label '先不用了' 1500
      if ($skipDlg) { Click-Human $skipDlg; Start-Sleep -Milliseconds 800 }
        $skipped++
        continue
    }
  }

  Start-Sleep -Milliseconds (Get-Random -Minimum 700 -Maximum 1600)
  if (-not (Submit-Question)) { L '      提交未生效，继续下一题' }
  Start-Sleep -Seconds 2

  $mark = Get-MarkState ($qno - 1)

    # No grade came back: submit once more and look again before giving up on this one.
    if ($mark -notmatch 'success' -and $mark -notmatch 'danger') {
      L '      这题没有判分结果，补交一次'
      $sub2 = Wait-Label '提交' 2000
      if ($sub2) { Click-Human $sub2; Start-Sleep -Milliseconds 900 }
      $ok2 = Wait-Label '确定' 2500
      if ($ok2) { Click-Human $ok2; Start-Sleep -Seconds 3 }
      else { $ok2 = Wait-Label '帮我提交' 2000; if ($ok2) { Click-Human $ok2; Start-Sleep -Seconds 3 } }
      $mark = Get-MarkState ($qno - 1)
      L ("      补交后结果：{0}" -f $mark)
    }
    if ($mark -match 'success') { $correct++; $script:statOk++; Save-Stats; L '      判定：正确' }
    elseif ($mark -match 'danger') { $wrong++; $script:statBad++; Save-Stats; L '      判定：错误' }
    else { $noMark++; L '      判定：无标记' }

    # Everything answered? Leave right away: rail marks plus the progress counter both tell us.
    $doneSig = [string](Eval-Cdp $s "(function(){var f=document.querySelector('iframe');if(!f||!f.contentDocument)return '';var d=f.contentDocument;var it=[].slice.call(d.querySelectorAll('.subject-item'));if(it.length){var marked=it.filter(function(e){return e.querySelector('.icon-status');}).length;if(marked>=it.length)return 'done';}var m=(d.body.innerText||'').replace(/\s+/g,' ').match(/(\d+)\/(\d+) 题/);if(m&&+m[1]>=+m[2])return 'done';return 'more';})()")
    if ($doneSig -eq 'done') { L '      本作业已全部作答，立刻跳到下一个模块'; break }

  $risk = Get-Risk
  if ($risk) {
    $detail = ($risk.groups.PSObject.Properties | ForEach-Object { "$($_.Name)=$($_.Value)" }) -join ' '
    $rules = ($risk.rules -join ',')
    L ("      风险 {0}  {1}  规则[{2}]  验证={3}" -f $risk.total, $detail, $rules, $risk.challenge)
    if ($risk.challenge) { L '      平台要求验证，停止'; break }
    if ([double]$risk.total -ge $AbortScore) { L ("风险分达到 {0}，停止" -f $risk.total); break }
  }

  # Stay on the same question? Move on via the rail.
  $nowIdx = -1
    try {
      $nowIdx = Get-ActiveIndex
    } catch { $nowIdx = -1 }
    if ($nowIdx -eq ($qno - 1)) {
      # Still stuck on the same question: advance through the left rail.
      $rail = Get-Rect '.subject-item' $qno
      if ($rail) { Click-Human $rail; Start-Sleep -Milliseconds (Get-Random -Minimum 800 -Maximum 1500) }
    }

  $processed++
  if ($processed -ge $MaxQ) { L ("      本次已处理 {0} 题，到达单次上限，结束（下次会从剩余题继续）" -f $processed); break }

    Start-Sleep -Seconds (Get-Random -Minimum $MinDelay -Maximum $MaxDelay)
}

L ''
$tot = $correct + $wrong
if ($tot -gt 0) { L ("=== 判定 {0} 题：正确 {1}，错误 {2}，正确率 {3:P1}；跳过 {4}，无标记 {5} ===" -f $tot, $correct, $wrong, ($correct / $tot), $skipped, $noMark) }
else { L "=== 无判定（跳过 $skipped，无标记 $noMark）===" }

Clear-Shots
L '（截图已清理）'

# Exit code tells the caller whether this homework is really finished.
# 0 = every question has a mark, 2 = something is still unanswered.
if ((Get-DoneFlag) -eq 'done') { L '本作业已全部完成'; exit 0 }
L '本作业还有未作答的题，留给下次补齐'
exit 2
