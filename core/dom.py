"""All page-side probes and actions.

The JavaScript here is the part that took the longest to get right against the
real site, so it is kept as close to the original as possible. Selectors target
the exercise iframe (``f.contentDocument``); everything else runs on the top
document.
"""

import json


def _load_json(raw, default=None, min_len=0):
    """安全解析 CDP 返回串（#6）：'EXC: ...' / 空 / 过短 / 非法 JSON → default。"""
    if not raw or not isinstance(raw, str):
        return default
    if raw.startswith('EXC:') or len(raw) < min_len:
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default

# ---------------------------------------------------------------- injection

HOOK = r"""
(function(){
  window.__cls = window.__cls || [];
  window.__capU = window.__capU || [];
  window.__csched = window.__csched || '';
  var XO = XMLHttpRequest.prototype.open, XS = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function(m,u){ this.__u = u; return XO.apply(this, arguments); };
  XMLHttpRequest.prototype.send = function(){
    var self = this;
    this.addEventListener('load', function(){
      try {
        var u = self.__u || '';
        if (/\/courses\/list/.test(u)) { window.__cls.push(self.responseText || ''); }
        else if (/course\/schedule/.test(u)) { window.__csched = self.responseText || ''; }
        else if (/course\/chapter/.test(u)) { window.__capU.push(self.responseText || ''); }
      } catch(e) {}
    });
    return XS.apply(this, arguments);
  };
})()
"""

CTRL = r"""
(function(){
  if (window.__yktCtl) return 'already';
  window.__yktCtl = true;
  function patch(v){
    if (!v || v.__yktPatched) return;
    try {
      const d = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'playbackRate');
      Object.defineProperty(v, 'playbackRate', {
        configurable: true,
        get: function(){ return d.get.call(v); },
        set: function(){ d.set.call(v, 2); }
      });
      v.__yktPatched = true;
    } catch(e) {}
  }
  setInterval(function(){
    var ms = document.querySelectorAll('video,audio');
    for (var i = 0; i < ms.length; i++) { try { ms[i].muted = true; ms[i].volume = 0; } catch(e) {} }
    var v = document.querySelector('video');
    if (!v) return;
    patch(v);
    if (v.paused && !v.ended && v.readyState >= 2) { try { v.play(); } catch(e) {} }
    if (v.playbackRate !== 2) { try { v.playbackRate = 2; } catch(e) {} }
  }, 1500);
  return 'ok';
})()
"""

# ---------------------------------------------------------------- course list

PICK_COURSES = r"""
(function(){
  var best = null, bestN = -1;
  (window.__cls || []).forEach(function(s){
    try {
      var d = JSON.parse(s).data;
      var n = (d && d.list) ? d.list.length : 0;
      if (n > bestN) { bestN = n; best = s; }
    } catch(e) {}
  });
  return JSON.stringify({n: bestN, raw: best || ''});
})()
"""

CLICK_MY_COURSES = r"""
(function(){
  var t = [].slice.call(document.querySelectorAll('.el-tabs__item')).filter(function(e){
    return /我听的课/.test(e.textContent || '');
  })[0];
  if (t) { t.click(); return 'clicked'; }
  return 'no tab';
})()
"""

DUMP_UNITS = r"""
(function(){
  var arr = window.__capU || [];
  if (!arr.length) return '';
  var raw = arr[arr.length - 1];
  var d;
  try { d = JSON.parse(typeof raw === 'string' ? raw : raw.b); } catch(e) { return ''; }
  var cc = (d.data || d).course_chapter || [];
  var prog = {};
  try {
    var ls = JSON.parse(window.__csched || '{}').data.leaf_schedules || {};
    Object.keys(ls).forEach(function(k){
      var v = ls[k], p = 0;
      if (typeof v === 'number') { p = v; }
      else if (v && typeof v === 'object') {
        if (typeof v.progress === 'number') { p = v.progress; }
        else if (v.total > 0) { p = (v.done || 0) / v.total; }
        else if (v.status === 1) { p = 1; }
      }
      prog[k] = p;
    });
  } catch(e) {}
  var out = [];
  function push(l, chap, sec){
    var p = (typeof prog[l.id] === 'number') ? prog[l.id] : null;
    out.push({
      id: l.id, node_id: l.node_id, type: l.leaf_type,
      name: (l.name || '').trim().slice(0, 30), chap: chap, sec: sec || '', prog: p
    });
  }
  cc.forEach(function(ch){
    (ch.section_leaf_list || []).forEach(function(l){
      if (l.leaf_list) l.leaf_list.forEach(function(x){ push(x, ch.name, l.name); });
      else push(l, ch.name, '');
    });
  });
  var by = {};
  out.forEach(function(l){ by[l.type] = (by[l.type] || 0) + 1; });
  return JSON.stringify({counts: by, total: out.length, list: out});
})()
"""

DUMP_HOMEWORK = r"""
(function(){
  var arr = window.__capU || [];
  if (!arr.length) return '';
  var best = null, bestN = -1;
  arr.forEach(function(raw){
    try {
      var dd = JSON.parse(typeof raw === 'string' ? raw : raw.b);
      var ccc = (dd.data || dd).course_chapter || [];
      var cnt = 0;
      ccc.forEach(function(ch){
        (ch.section_leaf_list || []).forEach(function(l){ cnt += l.leaf_list ? l.leaf_list.length : 1; });
      });
      if (cnt > bestN) { bestN = cnt; best = ccc; }
    } catch(e) {}
  });
  if (!best) return '';
  var prog = {};
  try {
    var ls = JSON.parse(window.__csched || '{}').data.leaf_schedules || {};
    Object.keys(ls).forEach(function(k){
      var v = ls[k], p = 0;
      if (typeof v === 'number') { p = v; }
      else if (v && typeof v === 'object') {
        if (typeof v.progress === 'number') { p = v.progress; }
        else if (v.total > 0) { p = (v.done || 0) / v.total; }
        else if (v.status === 1) { p = 1; }
      }
      prog[k] = p;
    });
  } catch(e) {}
  var out = [];
  function push(l, chap){
    if (l.leaf_type !== 6) return;
    out.push({
      id: l.id, node: l.node_id || 0, name: (l.name || '').trim().slice(0, 30),
      chap: chap, prog: (typeof prog[l.id] === 'number' ? prog[l.id] : null)
    });
  }
  best.forEach(function(ch){
    (ch.section_leaf_list || []).forEach(function(l){
      if (l.leaf_list) l.leaf_list.forEach(function(x){ push(x, ch.name); });
      else push(l, ch.name);
    });
  });
  return JSON.stringify(out);
})()
"""

# ---------------------------------------------------------------- iframe probes

_RECT_TMPL = r"""
(function(){
  var f = document.querySelector('iframe');
  if (!f || !f.contentDocument) return '';
  var d = f.contentDocument, fr = f.getBoundingClientRect();
  var view = d.defaultView || window;
  // 只按尺寸过滤，不按位置过滤：位置随滚动变化，按位置过滤会让索引在滚动后指向别的元素
  // （v1.9.1 的 Get-Rect 也是这么过滤的）。
  var els = [].slice.call(d.querySelectorAll('__SEL__')).filter(function(e){
    var r = e.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  });
  var e = els[__IDX__];
  if (!e) return '';
  var vh = (d.documentElement && d.documentElement.clientHeight) || f.clientHeight || fr.height || 0;

  // 底栏按钮（提交/下一题/上一题，以及自身为 fixed/sticky、或近层祖先为 fixed 的按钮）
  // 不参与整页滚动：已经可见时就原地测量。否则这些按钮会把题目滚走，后续坐标全部偏移。
  function inBar(el){
    var n = el;
    for (var i = 0; i < 4 && n && n.nodeType === 1; i++) {
      try {
        var cs = view.getComputedStyle(n);
        if (cs && (cs.position === 'fixed' || (i === 0 && cs.position === 'sticky'))) return true;
      } catch (x) {}
      n = n.parentElement;
    }
    return false;
  }
  var txt = (e.textContent || '').replace(/\s+/g, '');
  var bar = /^(提交|下一题|上一题)$/.test(txt) || inBar(e);

  var r = e.getBoundingClientRect();
  var seen = r.width > 0 && r.height > 0 && r.top >= 0 && r.bottom <= vh;
  if (!(bar && seen)) {
    // 先滚入可视，再重新取矩形；两步之间不能有第二次 CDP 往返，
    // 否则列表重排后拿到的仍是滚动前的旧坐标。
    try {
      e.scrollIntoView({block: bar ? 'nearest' : '__BLOCK__', inline: 'nearest', behavior: 'instant'});
    } catch (x) {
      try { e.scrollIntoView({block: bar ? 'nearest' : '__BLOCK__'}); } catch (y) {}
    }
    r = e.getBoundingClientRect();
  }
  return JSON.stringify({
    x: Math.round(fr.left + r.left), y: Math.round(fr.top + r.top),
    w: Math.round(r.width), h: Math.round(r.height), n: els.length
  });
})()
"""

# 左栏题目的 data-order 定位（v1.9.1 Go-ToQuestion 的做法）：页面里有隐藏重复项，
# 按 .subject-item 索引取会漂移，data-order 是题目自己的编号（1-based）。
_ORDER_RECT_TMPL = r"""
(function(){
  var f = document.querySelector('iframe');
  if (!f || !f.contentDocument) return '';
  var d = f.contentDocument, fr = f.getBoundingClientRect();
  var list = d.querySelectorAll(".subject-item[data-order='__ORDER__']");
  var e = null;
  for (var i = 0; i < list.length; i++) {
    var rr = list[i].getBoundingClientRect();
    if (rr.width > 0 && rr.height > 0) { e = list[i]; break; }
  }
  if (!e) return '';
  // 先滚入可视，再重新取矩形（两步在同一段 JS 内，避免坐标过期）
  try {
    e.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'});
  } catch (x) {
    try { e.scrollIntoView({block: 'center'}); } catch (y) {}
  }
  var r = e.getBoundingClientRect();
  return JSON.stringify({
    x: Math.round(fr.left + r.left), y: Math.round(fr.top + r.top),
    w: Math.round(r.width), h: Math.round(r.height), n: list.length
  });
})()
"""

_LABEL_TMPL = r"""
(function(){
  var f = document.querySelector('iframe');
  if (!f || !f.contentDocument) return '';
  var d = f.contentDocument, fr = f.getBoundingClientRect();
  var view = d.defaultView || window;
  // 只按尺寸过滤，不按位置过滤：位置随滚动变化，按位置过滤会让滚出视口的按钮
  // 直接消失（v1.9.1 的 Wait-Label 仍是 left>-500，这里与 rect()/Get-Rect 口径统一）。
  var els = [].slice.call(d.querySelectorAll('button,.el-button,.rain-btn')).filter(function(e){
    var t = (e.textContent || '').replace(/\s+/g, '');
    if (t !== '__LABEL__') return false;
    var r = e.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  });
  var e = els[0];
  if (!e) return '';
  var vh = (d.documentElement && d.documentElement.clientHeight) || f.clientHeight || fr.height || 0;

  // 底栏按钮（提交/下一题/上一题，以及自身为 fixed/sticky、或近层祖先为 fixed 的按钮）
  // 已经可见时原地测量，避免把题目滚走、后续坐标全部偏移。
  function inBar(el){
    var n = el;
    for (var i = 0; i < 4 && n && n.nodeType === 1; i++) {
      try {
        var cs = view.getComputedStyle(n);
        if (cs && (cs.position === 'fixed' || (i === 0 && cs.position === 'sticky'))) return true;
      } catch (x) {}
      n = n.parentElement;
    }
    return false;
  }
  var txt = (e.textContent || '').replace(/\s+/g, '');
  var bar = /^(提交|下一题|上一题)$/.test(txt) || inBar(e);

  var r = e.getBoundingClientRect();
  var seen = r.width > 0 && r.height > 0 && r.top >= 0 && r.bottom <= vh;
  if (!(bar && seen)) {
    // 先滚入可视，再重新取矩形；两步之间不能有第二次 CDP 往返，
    // 否则列表重排后拿到的仍是滚动前的旧坐标。
    try {
      e.scrollIntoView({block: bar ? 'nearest' : '__BLOCK__', inline: 'nearest', behavior: 'instant'});
    } catch (x) {
      try { e.scrollIntoView({block: bar ? 'nearest' : '__BLOCK__'}); } catch (y) {}
    }
    r = e.getBoundingClientRect();
  }
  return JSON.stringify({
    x: Math.round(fr.left + r.left), y: Math.round(fr.top + r.top),
    w: Math.round(r.width), h: Math.round(r.height)
  });
})()
"""

_CHECKED_TMPL = r"""
(function(){
  var f = document.querySelector('iframe');
  if (!f || !f.contentDocument) return '';
  var d = f.contentDocument;
  var els = [].slice.call(d.querySelectorAll('__SEL__')).filter(function(e){
    var r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0;
  });
  var e = els[__IDX__];
  // 返回值必须与 human.select() 的比较（== 'True'）一致：JS 布尔转字符串得到的是小写 'true'，
  // 直接返回会让「鼠标已选中」快路径永远不生效，checkbox 随后再按空格就被反选（design §1.4）。
  if (!e) return 'none';
  return e.classList.contains('is-checked') ? 'True' : 'False';
})()
"""

_FOCUS_TMPL = r"""
(function(){
  var f = document.querySelector('iframe');
  if (!f || !f.contentDocument) return '';
  var d = f.contentDocument;
  var els = [].slice.call(d.querySelectorAll('__SEL__')).filter(function(e){
    var r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0;
  });
  var e = els[__IDX__];
  if (!e) return '';
  var inp = e.querySelector('input') || e;
  try { inp.focus(); } catch(x) {}
  return 'ok';
})()
"""

RISK = r"""
(function(){
  for (var i = 0; i < localStorage.length; i++) {
    var k = localStorage.key(i);
    if (/automation-risk-probe/.test(k)) {
      try {
        var o = JSON.parse(localStorage.getItem(k));
        var g = {};
        (o.sessionGroupScores || []).forEach(function(x){ if (x.appliedScore) g[x.group] = x.appliedScore; });
        return JSON.stringify({
          total: o.sessionScore || 0, groups: g, rules: (o.segmentHitRuleIds || []),
          challenge: !!o.challengeRequired, challenges: o.challengeCount || 0
        });
      } catch(e) {}
    }
  }
  return '';
})()
"""

ACTIVE_INDEX = r"""
(function(){
  var f = document.querySelector('iframe');
  if (!f || !f.contentDocument) return '-1';
  // 只算可见项（width/height>0）：左栏有隐藏重复项，按全部节点取索引会漂移；
  // 与 rect()/_RECT_TMPL 的尺寸过滤口径一致，META._MARK_TMPL 也用同一份列表。
  var it = [].slice.call(f.contentDocument.querySelectorAll('.subject-item')).filter(function(e){
    var r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0;
  });
  for (var k = 0; k < it.length; k++) {
    if (it[k].classList.contains('active')) return String(k);
  }
  return '-1';
})()
"""

ACTIVE_ORDER = r"""
(function(){
  var f = document.querySelector('iframe');
  if (!f || !f.contentDocument) return '';
  var it = f.contentDocument.querySelectorAll('.subject-item');
  for (var k = 0; k < it.length; k++) {
    if (it[k].classList.contains('active')) return it[k].getAttribute('data-order') || '';
  }
  return '';
})()
"""

_MARK_TMPL = r"""
(function(){
  var f = document.querySelector('iframe');
  if (!f || !f.contentDocument) return '?';
  // 只取可见项：索引与 META/ACTIVE_INDEX/rect 的可见列表保持一致
  var it = [].slice.call(f.contentDocument.querySelectorAll('.subject-item')).filter(function(e){
    var r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0;
  })[__IDX__];
  if (!it) return '?';
  var s = it.querySelector('.icon-status');
  return s ? s.className : 'none';
})()
"""

# 按 data-order（题号）读判分状态：隐藏副本存在时索引会漂移，题号才是稳定的；
# 找不到 data-order 时回退到「可见列表的第 N 个」（1-based）。
_MARK_BY_ORDER_TMPL = r"""
(function(){
  var f = document.querySelector('iframe');
  if (!f || !f.contentDocument) return '?';
  var d = f.contentDocument;
  var arr = [].slice.call(d.querySelectorAll('.subject-item')).filter(function(e){
    var r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0;
  });
  var want = '__ORDER__', el = null;
  for (var i = 0; i < arr.length; i++) {
    if (arr[i].getAttribute('data-order') === want) { el = arr[i]; break; }
  }
  if (!el) el = arr[parseInt(want, 10) - 1];
  if (!el) return '?';
  var s = el.querySelector('.icon-status');
  return s ? s.className : 'none';
})()
"""

QUESTION_TEXT = r"""
(function(){
  var f = document.querySelector('iframe');
  if (!f || !f.contentDocument) return '';
  var d = f.contentDocument;
  var t = (d.body.innerText || '').replace(/\s+/g, ' ');
  var m = t.match(/\d+\.(判断题|单选题|多选题|填空题|简答题)/);
  if (!m) return '';
  var s = m.index;
  var e = t.indexOf('上一题');
  var body = t.slice(s, (e > s ? e : s + 500)).trim();
  var common = '的是了在和与不有为这那个我们可以学习工程伦理问题方法是否正确';
  var cn = (body.match(/[\u4e00-\u9fa5]/g) || []).length;
  var hit = 0;
  for (var i = 0; i < body.length; i++) { if (common.indexOf(body[i]) >= 0) hit++; }
  return JSON.stringify({text: body, ratio: cn ? +(hit / cn).toFixed(3) : 0});
})()
"""

META = r"""
(function(){
  var f = document.querySelector('iframe');
  if (!f || !f.contentDocument) return '';
  var d = f.contentDocument;
  var t = (d.body.innerText || '').replace(/\s+/g, ' ');
  var qm = t.match(/\d+\.(判断题|单选题|多选题|填空题|简答题)/);
  // 选项计数只按尺寸过滤，与 rect()/_RECT_TMPL 的索引口径完全一致。
  // 若这里额外排除离屏副本，meta.n 会小于 rect() 可索引的元素数，
  // exercise 侧 idx < n 的边界判断就会错位（选中错误选项或越界判失败）。
  var rs = [].slice.call(d.querySelectorAll('.el-radio.homeworkElRadio')).filter(function(e){
    var r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0;
  });
  var bs = [].slice.call(d.querySelectorAll('.el-checkbox')).filter(function(e){
    var r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0;
  });
  var it = [].slice.call(d.querySelectorAll('.subject-item')).filter(function(e){
    var r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0;
  });
  var active = -1, activeOrder = '';
  for (var k = 0; k < it.length; k++) {
    if (it[k].classList.contains('active')) {
      active = k;
      activeOrder = it[k].getAttribute('data-order') || '';
      break;
    }
  }
  // order 是题目自己的编号（data-order）：隐藏副本存在时 idx 会漂移，优先用 order
  return JSON.stringify({idx: active, order: activeOrder, kind: qm ? qm[1] : '?', n: rs.length, nb: bs.length});
})()
"""

IFRAME_RECT = r"""
(function(){
  var f = document.querySelector('iframe');
  if (!f) return '';
  var r = f.getBoundingClientRect();
  return JSON.stringify({
    x: Math.round(r.left), y: Math.round(r.top),
    w: Math.round(r.width), h: Math.round(r.height)
  });
})()
"""

LEFT_QUESTIONS = r"""
(function(){
  var f = document.querySelector('iframe');
  if (!f || !f.contentDocument) return '0';
  var d = f.contentDocument;
  // 只算可见项；有 data-order 时跳过没有 data-order 的幻影项（真机上第 6 个元素
  // data-order=null、无标记，会被算成「未判分」）。整页无 data-order 时回退可见项口径。
  var all = [].slice.call(d.querySelectorAll('.subject-item')).filter(function(e){
    var r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0;
  });
  var hasOrder = false;
  for (var k = 0; k < all.length; k++) {
    if (all[k].getAttribute('data-order')) { hasOrder = true; break; }
  }
  var it = all;
  if (hasOrder) {
    it = all.filter(function(e){ return !!e.getAttribute('data-order'); });
  }
  return String(it.filter(function(e){ return !e.querySelector('.icon-status'); }).length);
})()
"""

# 第一道未判分题（可见项，按页面顺序）：data-order 优先，没有就用可见序号（1-based）。
# 与 _MARK_BY_ORDER_TMPL / META.order 同一套「题号 → 元素」口径；有 data-order 时
# 跳过没有 data-order 的幻影项（否则会把它当「未判分题」去跳转）。
FIRST_GAP = r"""
(function(){
  var f = document.querySelector('iframe');
  if (!f || !f.contentDocument) return '';
  var d = f.contentDocument;
  var all = [].slice.call(d.querySelectorAll('.subject-item')).filter(function(e){
    var r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0;
  });
  var hasOrder = false;
  for (var k = 0; k < all.length; k++) {
    if (all[k].getAttribute('data-order')) { hasOrder = true; break; }
  }
  var arr = all;
  if (hasOrder) {
    arr = all.filter(function(e){ return !!e.getAttribute('data-order'); });
  }
  for (var i = 0; i < arr.length; i++) {
    if (!arr[i].querySelector('.icon-status')) {
      var o = arr[i].getAttribute('data-order');
      return o || String(i + 1);
    }
  }
  return '';
})()
"""

DISPLAY_NAME = r"""
(function(){
  try {
    var u = JSON.parse(localStorage.getItem('Report.Daily.User') || '{}');
    return u.name || u.nickname || '';
  } catch(e) { return ''; }
})()
"""

IFRAME_SRC = r"""
(function(){ var f = document.querySelector('iframe'); return f ? f.src : ''; })()
"""


# ---------------------------------------------------------------- helpers

# 选项矩形：block='center' 保证整个选项进入 iframe 视口，点击点才稳定。
# 底栏按钮由模板内部强制 'nearest'（已在视口内则不滚动），不受此参数影响。
RECT_BLOCK_DEFAULT = 'center'

# 按钮矩形：非底栏按钮用 block='center'（与 v1.9.1 的 Wait-Label 一致）。
# 用 'nearest' 会把按钮贴在 iframe 视口底边，正好被固定底栏盖住，点击就打到栏上；
# 底栏按钮本身由模板内部固定用 'nearest'（已在视口内则完全不滚动）。
LABEL_BLOCK_DEFAULT = 'center'


def rect(cdp, selector, index=0, block=RECT_BLOCK_DEFAULT):
    """测量 iframe 内元素（滚动到视口之后再读坐标）。

    返回 {'x','y','w','h','n'}（x/y 为主文档坐标），取不到元素返回 None。
    block 透传给 scrollIntoView（'center' 默认；'nearest'/'start'/'end' 可选）。
    底栏按钮在模板内部固定用 'nearest'，不受 block 影响。
    位置参数与旧签名 rect(cdp, selector, index) 完全兼容，调用方无需修改。
    """
    src = (_RECT_TMPL
           .replace('__SEL__', selector)
           .replace('__IDX__', str(index))
           .replace('__BLOCK__', str(block)))
    raw = cdp.evaluate(src)
    if not raw:
        return None
    return _load_json(raw, None)


def label_rect(cdp, label):
    """测量 iframe 内文本为 ``label`` 的按钮（先滚入可视再读坐标）。

    返回 {'x','y','w','h'}（x/y 为主文档坐标），取不到按钮返回 None。
    签名保持不变：human.click_label / exercise 侧调用点无需修改。
    """
    src = (_LABEL_TMPL
           .replace('__LABEL__', label)
           .replace('__BLOCK__', LABEL_BLOCK_DEFAULT))
    raw = cdp.evaluate(src)
    if not raw:
        return None
    return _load_json(raw, None)


def order_rect(cdp, order):
    """按 data-order（1-based 题号）定位左栏题目并测量，滚动后再取坐标。

    多份命中时取第一个宽高都 >0 的副本（页面里有隐藏重复项）；
    取不到元素返回 None。
    """
    try:
        order = int(order)
    except (TypeError, ValueError):
        return None
    src = _ORDER_RECT_TMPL.replace('__ORDER__', str(order))
    raw = cdp.evaluate(src)
    if not raw:
        return None
    return _load_json(raw, None)


def active_order(cdp):
    """当前 active 题目的 data-order（字符串）；取不到返回 ''。"""
    raw = cdp.evaluate(ACTIVE_ORDER)
    return str(raw) if raw else ''


def is_checked(cdp, selector, index):
    src = _CHECKED_TMPL.replace('__SEL__', selector).replace('__IDX__', str(index))
    return cdp.evaluate(src)


def focus_option(cdp, selector, index):
    src = _FOCUS_TMPL.replace('__SEL__', selector).replace('__IDX__', str(index))
    return cdp.evaluate(src)


def mark_state(cdp, index):
    """当前题的判分状态；读不到 / 'EXC: ...' 一律归一化为 '?'（#6）。"""
    try:
        raw = cdp.evaluate(_MARK_TMPL.replace('__IDX__', str(index)))
    except Exception:
        return '?'
    return _mark_text(raw)


def mark_state_order(cdp, order):
    """按题号（data-order）读判分状态；没有 data-order 时回退可见列表索引。"""
    try:
        raw = cdp.evaluate(_MARK_BY_ORDER_TMPL.replace('__ORDER__', str(order)))
    except Exception:
        return '?'
    return _mark_text(raw)


def _mark_text(raw):
    if not raw:
        return '?'
    text = raw if isinstance(raw, str) else str(raw)
    if text.startswith('EXC:'):
        return '?'
    return text


def first_gap(cdp):
    """第一道未判分题的题号（data-order 优先，缺失用可见序号 1-based）；没有返回 0。"""
    try:
        raw = cdp.evaluate(FIRST_GAP)
    except Exception:
        return 0
    try:
        return int(raw) if raw else 0
    except (TypeError, ValueError):
        return 0


def risk(cdp):
    raw = cdp.evaluate(RISK)
    return _load_json(raw, None)


def meta(cdp):
    raw = cdp.evaluate(META)
    return _load_json(raw, None)


def question_text(cdp):
    raw = cdp.evaluate(QUESTION_TEXT)
    return _load_json(raw, None)


def units(cdp):
    raw = cdp.evaluate(DUMP_UNITS)
    return _load_json(raw, None, min_len=101)


def homework_units(cdp):
    raw = cdp.evaluate(DUMP_HOMEWORK)
    return _load_json(raw, None, min_len=6)


def courses(cdp):
    raw = cdp.evaluate(PICK_COURSES)
    data = _load_json(raw, None)
    if not isinstance(data, dict):
        return 0, ''
    try:
        n = int(data.get('n') or 0)
    except (TypeError, ValueError):
        n = 0
    return n, data.get('raw') or ''


# A leading `/* dom:name */` comment on every snippet keeps the browser output of
# the JSON-RPC identical while letting tests (and crash logs) tell probes apart.
_MARKERS = {
    'HOOK': 'hook', 'CTRL': 'ctrl', 'PICK_COURSES': 'pick', 'CLICK_MY_COURSES': 'tab',
    'DUMP_UNITS': 'units', 'DUMP_HOMEWORK': 'homework', 'RISK': 'risk',
    'ACTIVE_INDEX': 'active', 'QUESTION_TEXT': 'question',
    'META': 'meta', 'IFRAME_RECT': 'iframe',
    'LEFT_QUESTIONS': 'left', 'DISPLAY_NAME': 'display', 'FIRST_GAP': 'gap',
    'IFRAME_SRC': 'src', '_RECT_TMPL': 'rect', '_LABEL_TMPL': 'label',
    '_CHECKED_TMPL': 'checked', '_FOCUS_TMPL': 'focus', '_MARK_TMPL': 'mark',
    '_MARK_BY_ORDER_TMPL': 'marko', '_ORDER_RECT_TMPL': 'order', 'ACTIVE_ORDER': 'aorder',
}

for _name, _tag in _MARKERS.items():
    globals()[_name] = '/* dom:%s */' % _tag + globals()[_name]

