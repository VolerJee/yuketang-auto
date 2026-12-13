# Answer every unfinished homework across all 2026 courses, then print an accuracy summary.
# Reuses the same CDP helpers and the same answering module as the main walker.
# Comments are English on purpose: keeps the file parseable regardless of code page.

param(
  [string]$Root = (Split-Path $PSScriptRoot -Parent),
  [int]$Port = 9340,
  [string]$OnlyCid = '',
  [int]$MaxQPerHomework = 60,
  [switch]$DryRun
)

Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
$ErrorActionPreference = 'Continue'
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}
. (Join-Path $PSScriptRoot 'cdp.ps1')

$Log = Join-Path $Root 'logs\homework.log'
$StatusFile = Join-Path $Root 'data\status.txt'
function Set-Status([string]$t) { try { [IO.File]::WriteAllText($StatusFile, $t, (New-Object Text.UTF8Encoding($false))) } catch { } }
function L([string]$m) {
  $line = '[' + (Get-Date -Format 'MM-dd HH:mm:ss') + '] ' + $m
  Add-Content $Log -Value $line -Encoding UTF8
  Write-Host $line
}

$cfgPath = Join-Path $Root 'config.json'
if (-not (Test-Path $cfgPath)) { L '缺少 config.json'; exit 1 }
$cfg = Get-Content $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
if (-not $cfg.apiKey -or $cfg.apiKey.Length -lt 10) { L 'config.json 里没有 apiKey，无法答题'; exit 1 }

$s = New-CdpSession -Port $Port -UrlLike 'yuketang'
Send-Cdp $s 'Page.enable' | Out-Null

# Hook: capture the course list, the chapter payload and the per-leaf progress.
$hookJs = "(function(){window.__cls=window.__cls||[];window.__capU=window.__capU||[];window.__csched=window.__csched||'';"
$hookJs += "var XO=XMLHttpRequest.prototype.open,XS=XMLHttpRequest.prototype.send;"
$hookJs += "XMLHttpRequest.prototype.open=function(m,u){this.__u=u;return XO.apply(this,arguments);};"
$hookJs += "XMLHttpRequest.prototype.send=function(){var self=this;"
$hookJs += "this.addEventListener('load',function(){try{var u=self.__u||'';"
$hookJs += "if(/\/courses\/list/.test(u)){window.__cls.push(self.responseText||'');}"
$hookJs += "else if(/course\/schedule/.test(u)){window.__csched=self.responseText||'';}"
$hookJs += "else if(/course\/chapter/.test(u)){window.__capU.push(self.responseText||'');}}catch(e){}});"
$hookJs += "return XS.apply(this,arguments);};})()"
Send-Cdp $s 'Page.addScriptToEvaluateOnNewDocument' @{ source = $hookJs } | Out-Null

# ---------- course list ----------
L '=== 读取课程清单 ==='
Nav-Cdp $s "https://www.yuketang.cn/v2/web/index" 8000 | Out-Null
Start-Sleep -Milliseconds 800

$pickJs = "(function(){var b=null,n=-1;(window.__cls||[]).forEach(function(s){try{var d=JSON.parse(s).data;"
$pickJs += "var c=(d&&d.list)?d.list.length:0;if(c>n){n=c;b=s;}}catch(e){}});"
$pickJs += "return JSON.stringify({n:n,raw:b||''});})()"
$tapJs = "(function(){var t=[].slice.call(document.querySelectorAll('.el-tabs__item')).filter(function(e){return /我听的课/.test(e.textContent||'');})[0];"
$tapJs += "if(t){t.click();return 'clicked';}return 'no tab';})()"

$res = [string](Eval-Cdp $s $pickJs)
$o = $res | ConvertFrom-Json
if ([int]$o.n -le 0) {
  L '  列表为空，切换到「我听的课」…'
  Eval-Cdp $s $tapJs | Out-Null
  for ($k = 0; $k -lt 8; $k++) {
    Start-Sleep -Seconds 2
    $res = [string](Eval-Cdp $s $pickJs)
    $o = $res | ConvertFrom-Json
    if ([int]$o.n -gt 0) { break }
  }
}
if ([int]$o.n -le 0) { L '课程清单为空，终止'; exit 1 }

$all = (($o.raw | ConvertFrom-Json).data.list) | ForEach-Object {
  [pscustomobject]@{ cid = $_.classroom_id; name = [string]$_.name; term = [string]$_.term_name }
}
$courses = @($all | Where-Object { $_.term -eq '202601' -or $_.name -match '2026' })
L ("课程 {0} 门：" -f $courses.Count)
foreach ($c in $courses) { L ("  {0}  {1}" -f $c.cid, $c.name) }
if ($OnlyCid) { $courses = @($courses | Where-Object { "$($_.cid)" -eq $OnlyCid }) }
if ($DryRun) { L 'DryRun：只列课程'; exit 0 }

# ---------- per course ----------
$dumpJs = @'
(function(){
  var arr=window.__capU||[]; if(!arr.length) return '';
  // Several chapter responses can arrive (one per section); keep the most complete one.
  var best=null, bestN=-1;
  arr.forEach(function(raw){
    try{
      var dd=JSON.parse(typeof raw==='string'? raw : raw.b);
      var ccc=(dd.data||dd).course_chapter||[];
      var cnt=0; ccc.forEach(function(ch){ (ch.section_leaf_list||[]).forEach(function(l){ cnt += l.leaf_list? l.leaf_list.length : 1; }); });
      if(cnt>bestN){ bestN=cnt; best=ccc; }
    }catch(e){}
  });
  if(!best) return '';
  var cc=best;
  var prog={};
  try{
    var ls=JSON.parse(window.__csched||'{}').data.leaf_schedules||{};
    Object.keys(ls).forEach(function(k){
      var v=ls[k], p=0;
      if(typeof v==='number'){ p=v; }
      else if(v && typeof v==='object'){
        if(typeof v.progress==='number'){ p=v.progress; }
        else if(v.total>0){ p=(v.done||0)/v.total; }
        else if(v.status===1){ p=1; }
      }
      prog[k]=p;
    });
  }catch(e){}
  var out=[];
  function push(l,chap){
    if(l.leaf_type!==6) return;
    out.push({id:l.id,node:l.node_id||0,name:(l.name||'').trim().slice(0,30),chap:chap,
              prog:(typeof prog[l.id]==='number'? prog[l.id] : null)});
  }
  cc.forEach(function(ch){ (ch.section_leaf_list||[]).forEach(function(l){ if(l.leaf_list) l.leaf_list.forEach(function(x){push(x,ch.name);}); else push(l,ch.name); }); });
  return JSON.stringify(out);
})()
'@

# Publish this course's homework counters for the monitor window.
$StatsFile = Join-Path $Root 'data\hw_stats.json'
function Save-CourseStats([string]$cid, [int]$total, [int]$done) {
  try {
    $ok = 0; $bad = 0
    if (Test-Path $StatsFile) {
      try {
        $old = Get-Content $StatsFile -Raw -Encoding UTF8 | ConvertFrom-Json
        if ("$($old.cid)" -eq $cid) { $ok = [int]$old.ok; $bad = [int]$old.bad }
      } catch { }
    }
    $obj = [ordered]@{ cid = $cid; ok = $ok; bad = $bad; hwTotal = $total; hwDone = $done; updated = (Get-Date -Format 'HH:mm:ss') }
    [IO.File]::WriteAllText($StatsFile, ($obj | ConvertTo-Json -Compress), (New-Object Text.UTF8Encoding($false)))
  } catch { }
}

$totalDone = 0; $totalSkip = 0
foreach ($c in $courses) {
  L ''
  L ("=== {0} ({1}) ===" -f $c.name, $c.cid)
  Set-Status "正在处理课程：$($c.name)"
  Nav-Cdp $s "https://www.yuketang.cn/v2/web/studentLog/$($c.cid)?university_id=3415&platform_id=3&classroom_id=$($c.cid)&content_url=&tab=content" 8000 | Out-Null
  $frame = ''
  for ($k = 0; $k -lt 8; $k++) {
    $frame = [string](Eval-Cdp $s "var f=document.querySelector('iframe'); f? f.src : ''")
    if ($frame) { break }
    Start-Sleep -Seconds 2
  }
  if (-not $frame) { L '  无 iframe，跳过'; continue }
  Nav-Cdp $s $frame 10000 | Out-Null

  $capLen = 0
  for ($k = 0; $k -lt 8; $k++) {
    $capLen = [int](Eval-Cdp $s "String((window.__capU||[]).length)")
    if ($capLen -gt 0) { break }
    Start-Sleep -Seconds 2
  }
  for ($k = 0; $k -lt 6; $k++) {
    if ([int](Eval-Cdp $s "String((window.__csched||'').length)") -gt 100) { break }
    Start-Sleep -Seconds 2
  }
  if ($capLen -le 0) { L '  结构读取失败，跳过'; continue }

  $hwJson = [string](Eval-Cdp $s $dumpJs)
  if (-not $hwJson -or $hwJson.Length -lt 5) { L '  没有作业单元'; continue }
  $hw = @(($hwJson | ConvertFrom-Json))
  $todo = @($hw | Where-Object { $null -eq $_.prog -or [double]$_.prog -lt 0.999 })
  L ("  作业 {0} 个，未完成 {1} 个" -f $hw.Count, $todo.Count)
  Save-CourseStats "$($c.cid)" $hw.Count ($hw.Count - $todo.Count)
  $totalSkip += ($hw.Count - $todo.Count)

  foreach ($h in $todo) {
    L ("  -> {0}/{1}" -f $h.chap, $h.name)
    Set-Status "正在答作业：$($h.name)"
    $nodeQ = if ([int]$h.node -gt 0) { "&node_id=$($h.node)" } else { "" }
    $url = "https://www.yuketang.cn/ai-workspace/lms-graph/$($c.cid)/exercise/$($h.id)?is_chapter=1$nodeQ&agentFrom=rain_blended&courseType=1"
    Nav-Cdp $s $url 12000 | Out-Null
    $ready = $false
    for ($k = 0; $k -lt 10; $k++) {
      if ($k -gt 0) { Start-Sleep -Seconds 2 }
      if ([string](Eval-Cdp $s "String(location.href.indexOf('/exercise/')>=0 && document.querySelectorAll('iframe').length>0)") -eq 'true') { $ready = $true; break }
    }
    if (-not $ready) { L '     作业页没加载出来'; continue }
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'ykt-exercise.ps1') -Root $Root -Port $Port -MaxQ $MaxQPerHomework
            # Final check: every question must carry a grade mark before moving on.
            $leftQ = -1
            try { $leftQ = [int](Eval-Cdp $s "(function(){var f=document.querySelector('iframe');if(!f||!f.contentDocument)return ''0'';var d=f.contentDocument;var it=[].slice.call(d.querySelectorAll('' .subject-item''));return String(it.filter(function(e){return !e.querySelector('' .icon-status'');}).length);})()") } catch { }
            if ($leftQ -gt 0) {
              L ("     复查：还有 {0} 题没有完成，重新作答" -f $leftQ)
              & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'ykt-exercise.ps1') -Root $Root -Port $Port -MaxQ $MaxQPerHomework
              try { $leftQ = [int](Eval-Cdp $s "(function(){var f=document.querySelector('iframe');if(!f||!f.contentDocument)return ''0'';var d=f.contentDocument;var it=[].slice.call(d.querySelectorAll('' .subject-item''));return String(it.filter(function(e){return !e.querySelector('' .icon-status'');}).length);})()") } catch { }
            }
            if ($leftQ -eq 0) { L '     复查通过：全部题目已完成' } elseif ($leftQ -gt 0) { L ("     复查：仍有 {0} 题未完成（留给你手动补）" -f $leftQ) }
    $totalDone++
    Save-CourseStats "$($c.cid)" $hw.Count ($hw.Count - $todo.Count + $totalDone)
  }
}

L ''
L ("=== 结束：本次处理作业 {0} 份，跳过已完成 {1} 份 ===" -f $totalDone, $totalSkip)
L '逐题判定见 exercise.log；统计可用下面的汇总：'
$elog = Join-Path $Root 'logs\exercise.log'
if (Test-Path $elog) {
  $ok = @(Get-Content $elog -Encoding UTF8 | Where-Object { $_ -match '判定：正确' }).Count
  $bad = @(Get-Content $elog -Encoding UTF8 | Where-Object { $_ -match '判定：错误' }).Count
  L ("  正确 {0} / 错误 {1} / 合计 {2}" -f $ok, $bad, ($ok + $bad))
}
