"""Answer one homework, question by question.

Loop shape: read the current question meta -> maybe skip if already graded ->
ask the model (text when the page is readable, screenshot when it is not) ->
select the options -> submit -> read the grade mark -> watch the risk score.

Completion contract (design-round2 §3): ``Exercise.run()`` returns exactly one of
``RESULT_DONE`` / ``RESULT_INCOMPLETE`` / ``RESULT_CHALLENGED``, and "done" means
*every* ``.subject-item`` carries an ``.icon-status`` mark. The old x/N progress
counter is deliberately gone: it lags behind and once made a single answered
question look like a finished homework.
"""

import base64
import json
import os
import random
import re
import time

import dom
import model
from human import CHECKBOX, RADIO, Pointer

TRUE_WORDS = ('对', 'T', 'A', 'Y', 'TRUE')
FALSE_WORDS = ('错', 'F', 'B', 'N', 'FALSE')

KIND_JUDGE = '判断题'
KIND_SINGLE = '单选题'
KIND_MULTI = '多选题'
KIND_FILL = '填空题'

# 完成判定与退出码（design-round2 §3.1）：run() 只返回这三个值之一。
RESULT_DONE = 0          # 所有 .subject-item 都带 .icon-status
RESULT_INCOMPLETE = 2    # 仍有未判分题（含卡住/单次上限/页面读不到）
RESULT_CHALLENGED = 3    # 平台要求安全核验
RESULT_NAME = {
    RESULT_DONE: 'done',
    RESULT_INCOMPLETE: 'incomplete',
    RESULT_CHALLENGED: 'challenged',
}

# 「全部判分」只认 .subject-item 上的 .icon-status 数量（design-round2 §3.2）。
# 设计里这个探针放在 dom.py；本批次 dom.py 不在改动范围内，先放在 exercise.py，
# 语义与 §3.2 的 dom.MARK_STATS 一致，后续 dom.py 有改动时迁回。
_MARKS_TMPL = r"""
(function(){
  var f = document.querySelector('iframe');
  if (!f || !f.contentDocument) return '';
  var d = f.contentDocument;
  var it = [].slice.call(d.querySelectorAll('.subject-item'));
  if (!it.length) return '';
  var marked = it.filter(function(e){ return e.querySelector('.icon-status'); }).length;
  return JSON.stringify({total: it.length, marked: marked});
})()
"""


def mark_stats(cdp):
    """{'total': int, 'marked': int}；页面或题目列表读不到时返回 None。"""
    raw = cdp.evaluate(_MARKS_TMPL)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def all_graded(cdp):
    """total > 0 且 marked == total。读不到 → False（保守，绝不误判完成）。"""
    st = mark_stats(cdp)
    return bool(st) and st.get('total', 0) > 0 and st.get('marked', 0) >= st.get('total', 0)


# 课程名兜底（design-round2 §5.2 / §9 Q8(c)）：课程清单缺失时取页面前 60 字，
# 再取首个词——与 v1.9.1 的 ykt-exercise.ps1:53-58 完全一致。
_COURSE_HEAD_JS = r"""
(function(){
  var t = ((document.body && document.body.innerText) || '').replace(/\s+/g, ' ');
  return t.slice(0, 60);
})()
"""


# 截图裁剪（design §5 / v1.9.1）：只截题目区域并 2 倍放大，题干与选项才看得清。
# 区域 = iframe 内 .container-problem 的视口矩形 + iframe 在页面中的偏移（同一坐标系），
# 再裁到 iframe 可见范围内，避免把 iframe 外的页面内容截进来。
_CLIP_TMPL = r"""
(function(){
  var f = document.querySelector('iframe');
  if (!f || !f.contentDocument) return '';
  var d = f.contentDocument, fr = f.getBoundingClientRect();
  var box = d.querySelector('.container-problem');
  if (!box) return '';
  var r = box.getBoundingClientRect();
  if (!r || r.width <= 0 || r.height <= 0) return '';
  return JSON.stringify({
    x: Math.round(fr.left + r.left), y: Math.round(fr.top + r.top),
    w: Math.round(r.width), h: Math.round(r.height)
  });
})()
"""

SHOT_SCALE = 2          # 最大放大倍数；自适应时会往下调（见 _question_clip）
SHOT_MAX_W = 900        # 目标输出宽高：scale = min(SHOT_SCALE, 900/w, 460/h)，下限 1.0
SHOT_MAX_H = 460

# 填空题（v1.9.1 Fill-Blanks，ykt-exercise.ps1:490-521）：
# 只取可见的 input.blank-item-dynamic；值用 base64 传入，页面内还原，避免中文/引号编码问题。
_BLANK_COUNT_JS = r"""
(function(){
  var f = document.querySelector('iframe');
  if (!f || !f.contentDocument) return '0';
  var d = f.contentDocument;
  var els = [].slice.call(d.querySelectorAll('input.blank-item-dynamic')).filter(function(e){
    var r = e.getBoundingClientRect(); return r.width > 10 && r.height > 8;
  });
  return String(els.length);
})()
"""

_BLANK_FILL_JS = r"""
(function(){
  var f = document.querySelector('iframe');
  if (!f || !f.contentDocument) return 'no';
  var d = f.contentDocument, w = f.contentWindow;
  var els = [].slice.call(d.querySelectorAll('input.blank-item-dynamic')).filter(function(e){
    var r = e.getBoundingClientRect(); return r.width > 10 && r.height > 8;
  });
  var e = els[__IDX__];
  if (!e) return 'no';
  var v = decodeURIComponent(escape(w.atob('__B64__')));
  var set = Object.getOwnPropertyDescriptor(w.HTMLInputElement.prototype, 'value').set;
  try { e.focus(); } catch (x) {}
  set.call(e, v);
  e.dispatchEvent(new w.Event('input', {bubbles: true}));
  e.dispatchEvent(new w.Event('change', {bubbles: true}));
  return e.value;
})()
"""


class Exercise:
    def __init__(self, cdp, cfg, paths, log, restorer=None,
                 max_q=40, min_delay=10, max_delay=25, abort_score=40,
                 course_name=''):
        self.cdp = cdp
        self.cfg = cfg
        self.paths = paths
        self.log = log
        self.restorer = restorer
        self.max_q = max_q
        self.min_delay = min_delay
        self.max_delay = max_delay
        self.abort_score = abort_score
        self.course_name = (course_name or '').strip()
        self._course_from_page = False
        self.pointer = Pointer(cdp, log)
        self.stats_path = paths.datafile('hw_stats.json')
        self.shots = paths.shots
        self.cid = ''
        self.ok = 0
        self.bad = 0
        self.hw_total = 0
        self.hw_done = 0
        # 本次 run() 的统计（design §3.1：由局部变量升为实例属性，便于汇总读取）
        self.skipped = 0
        self.no_mark = 0

    # ---------- bookkeeping ----------

    def _restore(self):
        if self.restorer:
            self.restorer.restore()

    def _clear_shots(self):
        try:
            for name in os.listdir(self.shots):
                if name.lower().endswith('.png'):
                    os.remove(os.path.join(self.shots, name))
        except Exception:
            pass

    def _load_stats(self):
        old = None
        try:
            with open(self.stats_path, 'r', encoding='utf-8-sig') as f:
                old = json.load(f)
        except Exception:
            old = None
        if not old:
            return
        if str(old.get('cid') or '') == str(self.cid):
            self.ok = int(old.get('ok') or 0)
            self.bad = int(old.get('bad') or 0)
            self.hw_total = int(old.get('hwTotal') or 0)
            self.hw_done = int(old.get('hwDone') or 0)

    def _save_stats(self):
        from util import write_json
        try:
            write_json(self.stats_path, {
                'cid': self.cid,
                'ok': self.ok,
                'bad': self.bad,
                'hwTotal': self.hw_total,
                'hwDone': self.hw_done,
                'updated': time.strftime('%H:%M:%S'),
            })
        except Exception:
            pass

    # ---------- actions ----------

    def _wait_label(self, label, timeout_ms):
        deadline = time.time() + timeout_ms / 1000.0
        while time.time() < deadline:
            self._restore()
            rect = dom.label_rect(self.cdp, label)
            if rect:
                return rect
            time.sleep(0.3)
        return None

    def _submit(self):
        self._restore()
        before = str(self.cdp.evaluate(dom.ACTIVE_INDEX))

        for attempt in (1, 2):
            btn = self._wait_label('下一题', 3000)
            if btn:
                self.log('      [submit] 下一题=%d,%d' % (btn['x'], btn['y']))
                self.pointer.click(btn)
            confirm = self._wait_label('帮我提交', 5000)
            if confirm:
                self.log('      [submit] 帮我提交=%d,%d' % (confirm['x'], confirm['y']))
                self.pointer.click(confirm)
                break
            self.log('      [submit] 对话框第 %d 次没出现，重试' % attempt)
            time.sleep(0.8)

        time.sleep(2)
        after = before
        for _ in range(16):
            time.sleep(0.5)
            after = str(self.cdp.evaluate(dom.ACTIVE_INDEX))
            if after != before:
                break
        if after != before:
            return True

        sub = self._wait_label('提交', 2500)
        if sub:
            self.pointer.click(sub)
            time.sleep(1.2)
        ok = self._wait_label('确定', 3000)
        if ok:
            self.pointer.click(ok)
            time.sleep(2)

        return str(self.cdp.evaluate(dom.ACTIVE_INDEX)) != before

    def _active_question_no(self):
        """当前活动题号：优先用 active 元素的 data-order，没有属性时退回 .subject-item 索引 + 1。"""
        order = dom.active_order(self.cdp)
        if order:
            try:
                return int(order)
            except (TypeError, ValueError):
                pass
        try:
            return int(str(self.cdp.evaluate(dom.ACTIVE_INDEX))) + 1
        except Exception:
            return 0

    def jump_to(self, qno):
        """按 data-order 精确跳到第 qno 题（1-based）。成功返回 True。

        页面里 .subject-item 有隐藏重复项，按索引取会漂移；data-order 是题目自己的编号。
        定位后先滚入可视再测量，点击走 human.Pointer.click（真实鼠标事件）；
        点击后按活动题号校验，不匹配最多重试 1 次，仍失败返回 False（不连点扫射）。
        """
        try:
            qno = int(qno)
        except (TypeError, ValueError):
            return False
        for attempt in (1, 2):
            rect = dom.order_rect(self.cdp, qno)
            if not rect:
                if attempt == 1:
                    self.log('      第 %d 题没有 data-order 条目，回退按索引定位' % qno)
                rect = dom.rect(self.cdp, '.subject-item', qno - 1)
            if not rect:
                self.log('      跳转到第 %d 题失败（找不到题目条目）' % qno)
                return False
            self.pointer.click(rect)
            time.sleep(random.uniform(0.9, 1.5))
            now = self._active_question_no()
            if now == qno:
                return True
            if attempt == 1:
                self.log('      跳转未生效（当前第 %d 题），重试一次' % now)
        self.log('      跳转到第 %d 题失败' % qno)
        return False

    def _pick(self, kind, answer, n_radio, n_box):
        if kind == KIND_JUDGE:
            if answer in TRUE_WORDS:
                idx = 0
            elif answer in FALSE_WORDS:
                idx = 1
            else:
                return False
            if 0 <= idx < n_radio:
                return self.pointer.select(self.cdp, RADIO, idx)
            return False

        if kind == KIND_SINGLE:
            if re.match(r'^[A-H]$', answer or ''):
                idx = ord(answer[0]) - 65
                if idx < n_radio:
                    return self.pointer.select(self.cdp, RADIO, idx)
            return False

        letters = sorted(set(ord(ch) - 65 for ch in (answer or '') if 'A' <= ch <= 'H'))
        if not letters or max(letters) >= n_box:
            return False
        all_ok = True
        for idx in letters:
            if not self.pointer.select(self.cdp, CHECKBOX, idx):
                all_ok = False
            time.sleep(random.uniform(0.2, 0.5))
        return all_ok

    def _resolve_course_name(self):
        """课程名：构造时传入的课程清单名优先；缺失时按 v1.9.1 读页面前 60 字首个词。"""
        if self.course_name or self._course_from_page:
            return self.course_name
        self._course_from_page = True
        head = ''
        try:
            head = str(self.cdp.evaluate(_COURSE_HEAD_JS) or '').strip()
        except Exception:
            head = ''
        if head:
            self.course_name = head.split(' ')[0]
        return self.course_name

    def _question_clip(self, frame):
        """题目区域 clip：.container-problem 矩形 + 自适应缩放。

        缩放 = min(2.0, 900/宽, 460/高)，下限 1.0：小题干拿满 2 倍，长题干自动降到
        刚好装进 900×460 的比例。拿不到该元素（或矩形无效）时返回 None，调用方回退整页。
        frame 是 iframe 的页面坐标矩形，用来把裁剪区域限制在 iframe 可见范围内。
        """
        raw = self.cdp.evaluate(_CLIP_TMPL)
        data = None
        if raw:
            try:
                data = json.loads(raw)
            except (TypeError, ValueError):
                data = None
        if not data:
            return None
        try:
            x = int(data['x'])
            y = int(data['y'])
            w = int(data['w'])
            h = int(data['h'])
        except (KeyError, TypeError, ValueError):
            return None
        if w <= 0 or h <= 0:
            return None
        if frame:
            try:
                fx, fy = int(frame.get('x') or 0), int(frame.get('y') or 0)
                fw, fh = int(frame.get('w') or 0), int(frame.get('h') or 0)
            except (TypeError, ValueError):
                fx = fy = fw = fh = 0
            if fw > 0 and fh > 0:
                x0, y0 = max(x, fx), max(y, fy)
                x1, y1 = min(x + w, fx + fw), min(y + h, fy + fh)
                if x1 > x0 and y1 > y0:
                    x, y, w, h = x0, y0, x1 - x0, y1 - y0
        # 自适应缩放（批次2-I2）：取代 t17 的固定 2 倍，避免长题干文件翻倍
        scale = min(float(SHOT_SCALE), SHOT_MAX_W / float(w), SHOT_MAX_H / float(h))
        scale = max(1.0, round(scale, 3))
        # 硬上限：输出任一维不超过 900×460 的 2 倍（极端宽高时把区域等比收进来）
        if w * scale > SHOT_MAX_W * 2 or h * scale > SHOT_MAX_H * 2:
            factor = min(SHOT_MAX_W * 2 / float(w), SHOT_MAX_H * 2 / float(h))
            w = max(1, int(w * factor))
            h = max(1, int(h * factor))
        return {'x': x, 'y': y, 'width': w, 'height': h, 'scale': scale}

    def _screenshot(self, qno):
        """截题目区域并保存 qNN.png；失败返回 None（3 次重试 + 整页回退，沿用 2-I2 裁剪）。"""
        rect = None
        raw = self.cdp.evaluate(dom.IFRAME_RECT)
        if raw:
            try:
                rect = json.loads(raw)
            except Exception:
                rect = None

        clip = self._question_clip(rect)
        if clip is None:
            self.log('      未找到题目区域，使用整页截图')
            if rect:
                clip = {
                    'x': rect['x'], 'y': rect['y'],
                    'width': min(rect['w'], 1100), 'height': min(rect['h'], 520),
                    'scale': 1,
                }
        else:
            self.log('      截图缩放 %.2f（题目区域 %d×%d）'
                     % (clip['scale'], clip['width'], clip['height']))

        shot = None
        for attempt in (1, 2, 3):
            if str(self.cdp.evaluate('String(document.hidden)')) == 'true':
                self._restore()
                time.sleep(2)
            shot = self.cdp.screenshot(clip)
            if shot:
                break
            self.log('      截图失败（第 %d 次），恢复窗口后重试' % attempt)
            self._restore()
            time.sleep(random.uniform(1.2, 2.2))

        if not shot:
            return None
        png = os.path.join(self.shots, 'q%02d.png' % qno)
        with open(png, 'wb') as f:
            f.write(shot)
        return png

    def _ask(self, qno):
        course = self._resolve_course_name()
        q = dom.question_text(self.cdp)
        if q and float(q.get('ratio') or 0) >= 0.15:
            self.log('      文本可读（常见字 %d%%），用文本提问' % int(float(q['ratio']) * 100))
            answer = model.ask(self.cfg, question=q['text'], course=course, log=self.log)
            if answer:
                return answer
        else:
            if q is not None:
                self.log('      文本不可读（常见字 %d%%），改用截图' % int(float(q.get('ratio') or 0) * 100))

        png = self._screenshot(qno)
        if png:
            return model.ask(self.cfg, png_path=png, course=course, log=self.log)

        self.log('[!] 截图失败，回退文本提问')
        if q and q.get('text'):
            return model.ask(self.cfg, question=q['text'], course=course, log=self.log)
        self.log('[!] 截不到图且读不到题目文本，跳过该题')
        return ''

    def _ask_fill(self, qno):
        """填空题提问：文本可读走 ask_fill_text，否则截图走 ask_fill_image；答案保留原大小写。"""
        course = self._resolve_course_name()
        q = dom.question_text(self.cdp)
        if q and float(q.get('ratio') or 0) >= 0.15:
            self.log('      文本可读（常见字 %d%%），用文本提问' % int(float(q['ratio']) * 100))
            answer = model.ask_fill_text(self.cfg, q['text'], course=course, log=self.log)
            if answer:
                return answer
        else:
            if q is not None:
                self.log('      文本不可读（常见字 %d%%），改用截图' % int(float(q.get('ratio') or 0) * 100))

        png = self._screenshot(qno)
        if png:
            answer = model.ask_fill_image(self.cfg, png, course=course, log=self.log)
            if answer:
                return answer

        if q and q.get('text'):
            self.log('      填空题截图/识别失败，回退文本提问')
            return model.ask_fill_text(self.cfg, q['text'], course=course, log=self.log)
        self.log('[!] 填空题拿不到题目文本，跳过该题')
        return ''

    def fill_blanks(self, text):
        """把答案填入可见的填空题输入框，返回 (filled, total)。

        多个空按 || 拆分：第 i 个空用第 i 段，段数不够时用第一段重复（与 v1.9.1 一致）。
        值以 base64 传入页面，用原生 value setter 写入并派发 input/change，
        随后逐个回读校验；只有回读值等于期望值才算填入。
        """
        if not text:
            return 0, 0
        parts = [p.strip() for p in str(text).split('||')]
        parts = [p for p in parts if p]
        if not parts:
            return 0, 0
        try:
            total = int(str(self.cdp.evaluate(_BLANK_COUNT_JS)))
        except Exception:
            total = 0
        if total <= 0:
            return 0, 0
        filled = 0
        for i in range(total):
            val = parts[i] if i < len(parts) else parts[0]
            b64 = base64.b64encode(val.encode('utf-8')).decode('ascii')
            src = _BLANK_FILL_JS.replace('__IDX__', str(i)).replace('__B64__', b64)
            got = ''
            try:
                got = str(self.cdp.evaluate(src) or '')
            except Exception:
                got = ''
            if got == val:
                filled += 1
            time.sleep(random.uniform(0.15, 0.32))
        if filled > 0:
            self.log('      已填入 %d/%d 个空：%s' % (filled, total, text))
        return filled, total

    # ---------- main loop ----------

    def run(self) -> int:
        """答一份作业。返回 RESULT_DONE(0) / RESULT_INCOMPLETE(2) / RESULT_CHALLENGED(3)。

        所有退出路径都显式设置 ``result``，不存在隐式 None（design-round2 §3.3）。
        """
        self._clear_shots()

        try:
            href = str(self.cdp.evaluate('location.href'))
            m = re.search(r'/lms-graph/(\d+)/exercise/', href)
            if m:
                self.cid = m.group(1)
        except Exception:
            pass
        self._load_stats()

        # 入口预检（design §3.3 #1）：进入作业页先读风控；要求核验就立刻返回 3，
        # 不答题、不点击，也不写任何状态文件（状态由 walker 按返回值处理）。
        start_risk = dom.risk(self.cdp)
        if start_risk:
            self.log('起始风险分 %s  规则: %s' % (start_risk.get('total'), ','.join(start_risk.get('rules') or [])))
            if start_risk.get('challenge'):
                self.log('      平台要求安全核验（入口预检），本次不答题')
                return RESULT_CHALLENGED

        course = self._resolve_course_name()
        if course:
            self.log('      课程：《%s》' % course)

        self.log('=== 开始答题 ===')
        correct = wrong = 0
        self.skipped = 0
        self.no_mark = 0
        result = RESULT_INCOMPLETE
        last_qno = -1
        same_count = 0
        processed = 0

        for _ in range(200):
            meta = dom.meta(self.cdp)
            if not meta:
                self.log('[!] 读不到作业页，结束')
                result = RESULT_INCOMPLETE
                break

            # 完成判定只认 .icon-status 数量（design §3.2）。原来的 x/N 计数已删除：
            # 它滞后，PS 版就是因为它在答完一题时误报整份完成。
            if all_graded(self.cdp):
                self.log('      全部题目已判分，结束')
                result = RESULT_DONE
                break

            qno = int(meta['idx']) + 1
            if qno < 1:
                self.log('[!] 取不到题号，结束')
                result = RESULT_INCOMPLETE
                break

            if qno == last_qno:
                same_count += 1
            else:
                same_count = 0
                last_qno = qno
            if same_count >= 2:
                self.log('[%d] 连续三次停在同一题，结束' % qno)
                result = RESULT_INCOMPLETE
                break

            self._restore()

            mark_now = dom.mark_state(self.cdp, qno - 1)
            if mark_now not in ('none', '?', None):
                self.log('[%d] 已判分，跳过' % qno)
                self.pointer.click_label(self.cdp, '下一题')
                time.sleep(0.9)
                dlg = self._wait_label('先不用了', 1500)
                if dlg:
                    self.pointer.click(dlg)
                    time.sleep(0.8)
                processed += 1
                if processed >= self.max_q:
                    self.log('      本次已处理 %d 题，到达单次上限，结束（下次会从剩余题继续）' % processed)
                    result = RESULT_INCOMPLETE
                    break
                time.sleep(2)
                continue

            self.pointer.drift(random.randint(1, 2))

            kind = meta.get('kind') or '?'
            n_radio = int(meta.get('n') or 0)
            n_box = int(meta.get('nb') or 0)

            if kind == KIND_FILL:
                # 填空题链路（批次4-H，v1.9.1 Fill-Blanks）：提问 → 原生 setter 写入 → 回读校验
                time.sleep(random.uniform(1.8, 4.5))
                answer = self._ask_fill(qno)
                filled, total = self.fill_blanks(answer)
                if total > 0 and filled == total:
                    time.sleep(0.5)
                    self.log('[%d] %s 答=%s' % (qno, kind, answer))
                else:
                    self.log('[%d] 填空题 未填满（%d/%d 个空，答=%r），不提交' %
                             (qno, filled, total, answer))
                    time.sleep(0.6)
                    self.pointer.click_label(self.cdp, '下一题')
                    time.sleep(0.9)
                    dlg = self._wait_label('先不用了', 1500)
                    if dlg:
                        self.pointer.click(dlg)
                        time.sleep(0.8)
                    self.skipped += 1
                    continue
            elif kind not in (KIND_JUDGE, KIND_SINGLE, KIND_MULTI):
                self.log('[%d] 跳过 %s' % (qno, kind))
                self.skipped += 1
            else:
                time.sleep(random.uniform(1.8, 4.5))
                answer = self._ask(qno)
                picked = self._pick(kind, answer, n_radio, n_box)
                if picked:
                    time.sleep(0.5)
                    self.log('[%d] %s 答=%s' % (qno, kind, answer))
                else:
                    self.log('[%d] %s 模型答=%r 未能作答（选项 %d/%d）' % (qno, kind, answer, n_radio, n_box))
                    time.sleep(0.6)
                    self.pointer.click_label(self.cdp, '下一题')
                    time.sleep(0.9)
                    dlg = self._wait_label('先不用了', 1500)
                    if dlg:
                        self.pointer.click(dlg)
                        time.sleep(0.8)
                    self.skipped += 1
                    continue

            time.sleep(random.uniform(0.7, 1.6))
            if not self._submit():
                self.log('      提交未生效，继续下一题')
            time.sleep(2)

            mark = dom.mark_state(self.cdp, qno - 1)
            if mark is None or ('success' not in mark and 'danger' not in mark):
                self.log('      这题没有判分结果，补交一次')
                sub2 = self._wait_label('提交', 2000)
                if sub2:
                    self.pointer.click(sub2)
                    time.sleep(0.9)
                ok2 = self._wait_label('确定', 2500)
                if ok2:
                    self.pointer.click(ok2)
                    time.sleep(3)
                else:
                    ok2 = self._wait_label('帮我提交', 2000)
                    if ok2:
                        self.pointer.click(ok2)
                        time.sleep(3)
                mark = dom.mark_state(self.cdp, qno - 1) or ''
                self.log('      补交后结果：%s' % mark)

            if mark and 'success' in mark:
                correct += 1
                self.ok += 1
                self._save_stats()
                self.log('      判定：正确')
            elif mark and 'danger' in mark:
                wrong += 1
                self.bad += 1
                self._save_stats()
                self.log('      判定：错误')
            else:
                self.no_mark += 1
                self.log('      判定：无标记')

            if all_graded(self.cdp):
                self.log('      本作业已全部作答，立刻跳到下一个模块')
                result = RESULT_DONE
                break

            risk = dom.risk(self.cdp)
            if risk:
                groups = risk.get('groups') or {}
                detail = ' '.join('%s=%s' % (k, v) for k, v in groups.items())
                self.log('      风险 %s  %s  规则[%s]  验证=%s' % (
                    risk.get('total'), detail, ','.join(risk.get('rules') or []), risk.get('challenge')))
                if risk.get('challenge'):
                    self.log('      响应风控：平台要求核验（运行中），停止')
                    result = RESULT_CHALLENGED
                    break
                try:
                    if float(risk.get('total') or 0) >= self.abort_score:
                        self.log('风险分达到 %s，停止' % risk.get('total'))
                        result = RESULT_INCOMPLETE
                        break
                except Exception:
                    pass

            now_idx = -1
            try:
                now_idx = int(str(self.cdp.evaluate(dom.ACTIVE_INDEX)))
            except Exception:
                now_idx = -1
            if now_idx == qno - 1:
                # 提交后仍停在本题：用 data-order 精确跳到下一题（PS Go-ToQuestion 的等价做法）
                self.jump_to(qno + 1)

            processed += 1
            if processed >= self.max_q:
                self.log('      本次已处理 %d 题，到达单次上限，结束（下次会从剩余题继续）' % processed)
                result = RESULT_INCOMPLETE
                break
            time.sleep(random.randint(self.min_delay, self.max_delay))
        else:
            self.log('[!] 达到循环上限，结束')
            result = RESULT_INCOMPLETE

        # 收尾复查：因单次上限/卡住等路径退出时，如果页面其实已经没有未判分题，
        # 仍按「0 = 全部题都有判分标记」的定义返回完成（不覆盖风控返回的 3）。
        if result == RESULT_INCOMPLETE and all_graded(self.cdp):
            self.log('      复查：全部题目已判分，按完成处理')
            result = RESULT_DONE

        self.log('')
        total = correct + wrong
        if total > 0:
            self.log('=== 判定 %d 题：正确 %d，错误 %d，正确率 %.1f%%；跳过 %d，无标记 %d ===' % (
                total, correct, wrong, correct * 100.0 / total, self.skipped, self.no_mark))
        else:
            self.log('=== 无判定（跳过 %d，无标记 %d）===' % (self.skipped, self.no_mark))

        self._clear_shots()
        self.log('（截图已清理）')
        return result
