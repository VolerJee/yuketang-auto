"""Human-ish pointer movement over CDP.

The platform scores automation per rule group; the two that actually fire are
`pointer.center-hit-ratio` and `pointer.click-directness`, so the cursor never
lands on the exact centre and always travels in two stages with an overshoot.
"""

import json
import random
import time

import dom

RADIO = '.el-radio.homeworkElRadio'
CHECKBOX = '.el-checkbox'

# 选项点击前的命中校验（Q5=(b)：只校验选项，不校验按钮）。
# 用 iframe 内的 elementFromPoint 确认坐标真的落在目标元素（或其后代）上：命中元素沿祖先链
# 最多 5 层应包含目标；否则说明点到了容器/遮挡物（PS 版踩过：点空容器 → 「选项 0/4」）。
_HIT_JS = r"""
(function(){
  var f = document.querySelector('iframe');
  if (!f || !f.contentDocument) return JSON.stringify({s: 'no-frame', c: ''});
  var d = f.contentDocument, fr = f.getBoundingClientRect();
  var ix = __X__ - fr.left, iy = __Y__ - fr.top;
  if (ix < 0 || iy < 0 || ix > fr.width || iy > fr.height) {
    return JSON.stringify({s: 'outside', c: ''});
  }
  var els = [].slice.call(d.querySelectorAll('__SEL__')).filter(function(e){
    var r = e.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  });
  var cand = els[__IDX__];
  if (!cand) return JSON.stringify({s: 'gone', c: ''});
  var hit = d.elementFromPoint(ix, iy);
  if (!hit) return JSON.stringify({s: 'null', c: ''});
  var cls = String(hit.className || '').slice(0, 120);
  var n = hit;
  for (var i = 0; i <= 5 && n; i++) {
    if (n === cand) return JSON.stringify({s: 'hit', c: cls});
    n = n.parentElement;
  }
  return JSON.stringify({s: 'miss', c: cls});
})()
"""

# 选项选择参数（design-round2 §1.4 / 批次2-C'）：
MOUSE_SETTLE = (0.40, 0.60)   # 鼠标点击后到首次判读（原 0.26–0.52：Vue 的 class 更新在下一帧之后）
SPACE_HOLD = (0.07, 0.16)     # 空格按下 → 抬起
POLL_TIMEOUT_MS = 600         # 单次判读的最长等待
POLL_INTERVAL_MS = 120        # 判读间隔
POLL_TRIES = 3                # 首次判读 + 最多 2 次重试（另有 timeout 兜底）


class Pointer:
    def __init__(self, cdp, log=None):
        self.cdp = cdp
        self.log = log or (lambda _m: None)
        self.x = 420.0
        self.y = 320.0

    def _move(self, x, y):
        self.cdp.mouse_move(int(x), int(y))

    def leg(self, tx, ty, steps):
        sx, sy = self.x, self.y
        cx = (sx + tx) / 2 + random.uniform(-140, 140)
        cy = (sy + ty) / 2 + random.uniform(-110, 110)
        for i in range(1, steps + 1):
            t = i / float(steps)
            mt = 1 - t
            x = mt * mt * sx + 2 * mt * t * cx + t * t * tx + random.uniform(-2, 2)
            y = mt * mt * sy + 2 * mt * t * cy + t * t * ty + random.uniform(-2, 2)
            self._move(x, y)
            if 0.25 < t < 0.8 and random.randint(1, 100) <= 12:
                time.sleep(random.uniform(0.04, 0.16))
            else:
                time.sleep(random.uniform(0.006, 0.016))
        self.x, self.y = tx, ty

    def to(self, tx, ty):
        near_x = tx + random.uniform(-45, 45)
        near_y = ty + random.uniform(-35, 35)
        self.leg(near_x, near_y, random.randint(22, 37))
        time.sleep(random.uniform(0.07, 0.26))
        self.leg(tx, ty, random.randint(7, 14))

    @staticmethod
    def aim(rect):
        w = max(8, int(rect.get('w') or 8))
        h = max(8, int(rect.get('h') or 8))
        span_x = min(int(w * 0.25), 8) or 2
        span_y = min(int(h * 0.25), 7) or 2
        ox = random.randint(-span_x, span_x)
        oy = random.randint(-span_y, span_y)
        return int(rect['x'] + w / 2.0 + ox), int(rect['y'] + h / 2.0 + oy)

    def click_point(self, ax, ay):
        """在已经算好的坐标上执行一次真实鼠标点击（命中校验过的点直接复用）。"""
        self.to(ax, ay)
        time.sleep(random.uniform(0.12, 0.38))
        self._move(ax + random.randint(-3, 3), ay + random.randint(-3, 3))
        time.sleep(random.uniform(0.06, 0.14))
        self.cdp.mouse_press(ax, ay)
        time.sleep(random.uniform(0.095, 0.23))
        self.cdp.mouse_release(ax, ay)
        self.x, self.y = ax, ay

    def click(self, rect):
        ax, ay = self.aim(rect)
        self.click_point(ax, ay)

    def drift(self, times):
        for _ in range(times):
            self.x += random.randint(-18, 18)
            self.y += random.randint(-12, 12)
            self._move(self.x, self.y)
            time.sleep(random.uniform(0.12, 0.42))

    def _checked_state(self, cdp, selector, index):
        """读一次 is_checked；读失败按 'none' 处理。"""
        try:
            return str(dom.is_checked(cdp, selector, index))
        except Exception:
            return 'none'

    def _poll_checked(self, cdp, selector, index,
                      timeout_ms=POLL_TIMEOUT_MS,
                      interval_ms=POLL_INTERVAL_MS,
                      tries=POLL_TRIES):
        """判读 is_checked，最多 tries 次（首次判读 + 最多 2 次重试），timeout_ms 兜底。

        返回 True=已选中；False=未选中/状态读不到。Vue 的 class 更新有延迟，
        单次判读会读到过期状态，所以这里必须重试。
        """
        tries = max(1, int(tries))
        deadline = time.time() + timeout_ms / 1000.0
        for attempt in range(tries):
            if self._checked_state(cdp, selector, index) == 'True':
                return True
            if attempt + 1 >= tries:
                break
            if time.time() + interval_ms / 1000.0 > deadline:
                break
            time.sleep(interval_ms / 1000.0)
        return False

    def _hit_state(self, cdp, selector, index, x, y):
        """elementFromPoint 命中状态，返回 (state, hit_class)；state='hit' 表示命中目标。"""
        src = (_HIT_JS
               .replace('__X__', str(int(x)))
               .replace('__Y__', str(int(y)))
               .replace('__SEL__', selector)
               .replace('__IDX__', str(index)))
        try:
            raw = cdp.evaluate(src)
        except Exception:
            return 'none', ''
        if not raw:
            return 'none', ''
        try:
            data = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError):
            return 'none', ''
        if not isinstance(data, dict):
            return 'none', ''
        return str(data.get('s') or 'none'), str(data.get('c') or '')

    def _hit_check(self, cdp, selector, index, rect):
        """对矩形算出点击点并做命中校验；返回 (ax, ay, state, cls)。"""
        ax, ay = self.aim(rect)
        state, cls = self._hit_state(cdp, selector, index, ax, ay)
        if state != 'hit':
            self.log('      [hit] 点击点未命中 selector=%s index=%d state=%s class=%s'
                     % (selector, index, state, (cls or '')[:40]))
        return ax, ay, state, cls

    def select(self, cdp, selector, index):
        """选中一个选项。True=已选中；False=未选中（鼠标失败后已用键盘兜底，仍失败才放弃）。"""
        rect = dom.rect(cdp, selector, index)
        clicked = False
        if rect:
            is_option = ('el-radio' in selector) or ('el-checkbox' in selector)
            if is_option:
                # 点击前命中校验（Q5=(b)）：点不到目标就重取一次矩形；
                # 仍不中则跳过鼠标级（点了也是错的），交给下面的键盘分支兜底。
                ax, ay, state, cls = self._hit_check(cdp, selector, index, rect)
                if state != 'hit':
                    rect = dom.rect(cdp, selector, index)
                    if rect:
                        ax, ay, state, cls = self._hit_check(cdp, selector, index, rect)
                if state != 'hit':
                    self.log('      [hit] 未命中目标，跳过鼠标点击，改用键盘兜底 '
                             'selector=%s index=%d state=%s class=%s'
                             % (selector, index, state, (cls or '')[:40]))
                else:
                    self.click_point(ax, ay)
                    clicked = True
            else:
                self.click(rect)
                clicked = True
            if clicked:
                # 点击后先等 400–600ms 再判读：判读太早会读到「还没勾上」的旧状态
                time.sleep(random.uniform(*MOUSE_SETTLE))
                if self._poll_checked(cdp, selector, index):
                    return True

        if dom.focus_option(cdp, selector, index) != 'ok':
            state = self._checked_state(cdp, selector, index)
            self.log('      [select] 未找到可聚焦的选项 selector=%s index=%d state=%s'
                     % (selector, index, state))
            self.log('      [select] 未选中 selector=%s index=%d state=%s'
                     % (selector, index, state))
            return False

        # 第一次空格
        cdp.key_space(True)
        time.sleep(random.uniform(*SPACE_HOLD))
        cdp.key_space(False)
        if self._poll_checked(cdp, selector, index):
            self.log('      （鼠标未选中，已用键盘补选）')
            return True

        # 再判读一次确认：连续两次都为 False 才允许按第二次空格。
        # 第一次空格其实已生效、只是判读早了时，这里会读到 True，从而避免把 checkbox 反选。
        if self._poll_checked(cdp, selector, index):
            self.log('      （鼠标未选中，已用键盘补选）')
            return True

        # 第二次空格（radio 幂等；checkbox 只在连续两次判读 False 后才会走到这里）
        cdp.key_space(True)
        time.sleep(0.1)
        cdp.key_space(False)
        if self._poll_checked(cdp, selector, index):
            self.log('      （鼠标未选中，已用键盘补选）')
            return True

        # 最后一次读数只用于判定位与日志，不再做任何输入动作（不做第三次尝试）
        state = self._checked_state(cdp, selector, index)
        if state == 'True':
            self.log('      （鼠标未选中，已用键盘补选）')
            return True
        self.log('      [select] 未选中 selector=%s index=%d state=%s'
                 % (selector, index, state))
        return False

    def click_label(self, cdp, label):
        """按文字点按钮（不做命中校验：按钮不参与 Q5=(b) 的选项校验）。"""
        rect = dom.label_rect(cdp, label)
        if not rect:
            return False
        self.click(rect)
        return True
