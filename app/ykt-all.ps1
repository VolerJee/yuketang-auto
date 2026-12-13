# Multi-course autopilot.
# 1. read the enrolled course list from the dashboard API (hooked, not re-fetched)
# 2. keep the 2026 courses only
# 3. per course: open its study-content page, capture the chapter structure, then walk it
# Comments are English on purpose: keeps the file parseable regardless of code page.

param(
  [string]$Root = (Split-Path $PSScriptRoot -Parent),
  [int]$Port = 9340,
  [string]$OnlyCid = '',
  [switch]$ExtractOnly,
  [switch]$DryRun
)

Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
$ErrorActionPreference = 'Continue'
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}
. (Join-Path $PSScriptRoot 'cdp.ps1')

$Log = Join-Path $Root 'logs\ykt_all.log'
function L([string]$m) {
  $line = '[' + (Get-Date -Format 'MM-dd HH:mm:ss') + '] ' + $m
  Add-Content $Log -Value $line -Encoding UTF8
  Write-Host $line
}

$s = New-CdpSession -Port $Port -UrlLike 'yuketang'
Send-Cdp $s 'Page.enable' | Out-Null

# Hook installed before any navigation: collects the course list and the chapter payload.
# The dashboard may fire the course-list request more than once (teacher tab, student tab),
# so every response is kept and the richest one wins.
$hookJs = "(function(){"
$hookJs += "window.__cls=window.__cls||[];window.__capU=window.__capU||[];"
$hookJs += "var XO=XMLHttpRequest.prototype.open,XS=XMLHttpRequest.prototype.send;"
$hookJs += "XMLHttpRequest.prototype.open=function(m,u){this.__u=u;return XO.apply(this,arguments);};"
$hookJs += "XMLHttpRequest.prototype.send=function(){var self=this;"
$hookJs += "this.addEventListener('load',function(){try{var u=self.__u||'';"
$hookJs += "if(/\/courses\/list/.test(u)){window.__cls.push(self.responseText||'');}else if(/course\/schedule/.test(u)){window.__csched=self.responseText||'';}"
$hookJs += "else if(/course\/chapter/.test(u)){window.__capU.push(self.responseText||'');}}catch(e){}});"
$hookJs += "return XS.apply(this,arguments);};})()"
Send-Cdp $s 'Page.addScriptToEvaluateOnNewDocument' @{ source = $hookJs } | Out-Null

# ---------- 1. course list ----------
L "=== 读取课程清单 ==="
Nav-Cdp $s "https://www.yuketang.cn/v2/web/index" 8000 | Out-Null
Start-Sleep -Milliseconds 800

$pickJs = "(function(){var best=null,bestN=-1;"
$pickJs += "(window.__cls||[]).forEach(function(s){try{var d=JSON.parse(s).data;"
$pickJs += "var n=(d&&d.list)?d.list.length:0;if(n>bestN){bestN=n;best=s;}}catch(e){}});"
$pickJs += "return JSON.stringify({n:bestN,raw:best||''});})()"

$tapJs = "(function(){var t=[].slice.call(document.querySelectorAll('.el-tabs__item')).filter(function(e){return /我听的课/.test(e.textContent||'');})[0];"
$tapJs += "if(t){t.click();return 'clicked';}return 'no tab';})()"

$res = [string](Eval-Cdp $s $pickJs)
$o = $res | ConvertFrom-Json
if ([int]$o.n -le 0) {
  L "  列表为空，切换到「我听的课」…"
  Eval-Cdp $s $tapJs | Out-Null
  for ($i = 0; $i -lt 8; $i++) {
    Start-Sleep -Seconds 2
    $res = [string](Eval-Cdp $s $pickJs)
    $o = $res | ConvertFrom-Json
    if ([int]$o.n -gt 0) { break }
  }
}
if ([int]$o.n -le 0) { L "课程清单为空，终止"; exit 1 }

$raw = [string]$o.raw
$all = (($raw | ConvertFrom-Json).data.list) | ForEach-Object {
  [pscustomobject]@{ cid = $_.classroom_id; name = [string]$_.name; term = [string]$_.term_name }
}
# 2026 courses only: term code 202601 or the name carries the year.
$courses = @($all | Where-Object { $_.term -eq '202601' -or $_.name -match '2026' })
L ("课程总数 {0}，其中 2026 的 {1} 门：" -f $all.Count, $courses.Count)
foreach ($c in $courses) { L ("  {0}  {1}" -f $c.cid, $c.name) }

if ($DryRun) { L "DryRun：仅列出课程，不执行"; exit 0 }
if ($OnlyCid) { $courses = @($courses | Where-Object { "$($_.cid)" -eq $OnlyCid }); L "只处理 cid=$OnlyCid" }

# ---------- 2. per course ----------
function Test-Alive {
  try { Invoke-RestMethod "http://127.0.0.1:$Port/json/version" -TimeoutSec 3 | Out-Null; return $true } catch { return $false }
}
$summary = @()
try {
foreach ($c in $courses) {
  if (-not (Test-Alive)) { L "浏览器已关闭，程序退出"; break }
  L ''
  L ("=== 开始课程：{0} ({1}) ===" -f $c.name, $c.cid)

  Nav-Cdp $s "https://www.yuketang.cn/v2/web/studentLog/$($c.cid)?university_id=3415&platform_id=3&classroom_id=$($c.cid)&content_url=&tab=content" 8000 | Out-Null

  # The chapter request comes from the study-content iframe; open it as the main document.
  $frame = ''
  for ($i = 0; $i -lt 10; $i++) {
    $frame = [string](Eval-Cdp $s "var f=document.querySelector('iframe'); f? f.src : ''")
    if ($frame) { break }
    Start-Sleep -Seconds 2
  }
  if (-not $frame) { L "  没有 iframe，跳过"; $summary += "$($c.name): 无内容"; continue }

  Nav-Cdp $s $frame 12000 | Out-Null
  $capLen = 0
  for ($i = 0; $i -lt 10; $i++) {
    $capLen = [int](Eval-Cdp $s "String((window.__capU||[]).length)")
    if ($capLen -gt 0) { break }
    Start-Sleep -Seconds 2
  }
  if ($capLen -le 0) { L "  抓不到结构数据，跳过"; $summary += "$($c.name): 结构失败"; continue }

  # The per-leaf progress payload usually lands a moment after the chapter payload.
  $progLen = 0
  for ($i = 0; $i -lt 8; $i++) {
    $progLen = [int](Eval-Cdp $s "String((window.__csched||'').length)")
    if ($progLen -gt 100) { break }
    Start-Sleep -Seconds 2
  }
  if ($progLen -le 100) { L "  ! 没拿到学习进度" }

  $dump = @'
(function(){
  var arr=window.__capU||[]; if(!arr.length) return '';
  var raw=arr[arr.length-1];
  var d; try { d=JSON.parse(typeof raw==='string'? raw : raw.b); } catch(e){ return ''; }
  var cc=(d.data||d).course_chapter||[];
  // Per-leaf progress comes from the schedule endpoint: a number (1 = finished) or an
  // object with progress / done+total / status. Missing ids mean "not started".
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
  function push(l,chap,sec){
    var p=(typeof prog[l.id]==='number')? prog[l.id] : null;
    out.push({id:l.id,node_id:l.node_id,type:l.leaf_type,name:(l.name||'').trim().slice(0,30),chap:chap,sec:sec||'',prog:p});
  }
  cc.forEach(function(ch){ (ch.section_leaf_list||[]).forEach(function(l){ if(l.leaf_list) l.leaf_list.forEach(function(x){push(x,ch.name,l.name);}); else push(l,ch.name,''); }); });
  var by={}; out.forEach(function(l){ by[l.type]=(by[l.type]||0)+1; });
  return JSON.stringify({counts:by,total:out.length,list:out});
})()
'@
  $json = Eval-Cdp $s $dump
  if (-not $json -or $json.Length -lt 100) { L "  解析失败，跳过"; $summary += "$($c.name): 解析失败"; continue }

  $unitsFile = Join-Path $Root ("data\ykt_units_{0}.json" -f $c.cid)
  [IO.File]::WriteAllText($unitsFile, $json, (New-Object Text.UTF8Encoding($false)))
  $o2 = $json | ConvertFrom-Json
  L ("  单元 {0}：视频 {1} / 图文 {2} / 讨论 {3} / 作业 {4}" -f $o2.total, [int]$o2.counts.'0', [int]$o2.counts.'3', [int]$o2.counts.'4', [int]$o2.counts.'6')

  if (-not $ExtractOnly) {
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'ykt-walk.ps1') -Root $Root -Port $Port -Classroom $c.cid -UnitsFile $unitsFile
  }
  $summary += ("{0}: {1} 单元（视频{2}/图文{3}/讨论{4}）" -f $c.name, $o2.total, [int]$o2.counts.'0', [int]$o2.counts.'3', [int]$o2.counts.'4')
}
} catch { L "连接中断，退出" }

L ''
L "=== 全部结束 ==="
foreach ($x in $summary) { L "  $x" }
