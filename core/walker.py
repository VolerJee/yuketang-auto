"""Course discovery, unit extraction, sequential walk and homework driver."""

import json
import random
import time

import dom
from cdp import alive
from exercise import Exercise, RESULT_CHALLENGED, RESULT_DONE, RESULT_INCOMPLETE
from util import read_json, set_status, write_json


INDEX_URL = 'https://www.yuketang.cn/v2/web/index'
STUDENT_LOG = ('https://www.yuketang.cn/v2/web/studentLog/%s'
               '?university_id=3415&platform_id=3&classroom_id=%s&content_url=&tab=content')
UNIT_URL = ('https://www.yuketang.cn/ai-workspace/lms-graph/%s/graph/%s'
            '?is_chapter=1&agentFrom=rain_blended&courseType=1')
VIDEO_URL = ('https://www.yuketang.cn/ai-workspace/lms-graph/%s/video/%s'
             '?is_chapter=1&agentFrom=rain_blended&courseType=1')
FORUM_URL = ('https://www.yuketang.cn/ai-workspace/lms-graph/%s/forum/%s'
             '?is_chapter=1&agentFrom=rain_blended&courseType=1')
EXERCISE_URL = ('https://www.yuketang.cn/ai-workspace/lms-graph/%s/exercise/%s'
                '?is_chapter=1%s&agentFrom=rain_blended&courseType=1')

PHRASES = ('老师好',)

TYPE_VIDEO = 0
TYPE_ARTICLE = 3
TYPE_DISCUSSION = 4
TYPE_HOMEWORK = 6

# 图文单元（design-round2 §5.1，与 v1.9.1 对齐）：
# 打开后停留 3 秒再记完成——平台只要求页面短暂打开过（v1.9.1 对应 time.sleep(3)）；
# 导航等待从 6000ms 提到 8000ms（v1.9.1 的 Nav-Cdp ... 8000）。
ARTICLE_DWELL_SECONDS = 3      # v1.9.1：Start-Sleep -Seconds 3（等同于 time.sleep(3)）
ARTICLE_NAV_WAIT_MS = 8000

# 作业状态文件（design-round2 §7.2 / design-retry §2）：
# {unit_id: {date, attempts, last_at, last_code, blocked, reason, code, ...}}
HOMEWORK_STATE_FILE = 'ykt_homework_state.json'

# 作业重试节流（design-retry §4/§5/§11）
RETRY_MAX_ATTEMPTS_PER_DAY = 3     # 每 unit、每本地日期、跨运行累计（含第一次）
RETRY_MAX_ATTEMPTS_PER_RUN = 2     # 单次运行：首跑 + 最多 1 次重试
RETRY_BACKOFF = (30, 90)           # 秒；仅同一次运行内的失败重试点之间
RETRY_RISK_LIMIT = 20              # 重试前风险分阈值（>= 则放弃重试）
BLOCKED_TTL_HOURS = 24             # blocked 有效期（唯一使用时间差的地方）


def _today():
    """本地日期字符串；跨零点重置只看它，不用时间差（design-retry §6.1）。"""
    return time.strftime('%Y-%m-%d')


def _mark_unit_blocked(paths, uid, reason, code=RESULT_CHALLENGED):
    """把单元记为 blocked 并落盘（design-retry §8.2 / §9.1 的扩展版）。

    t6 的 blocked/reason/code/last_at 原样保留，另外写 last_code，并在写盘前按 _today()
    归一化 attempts（昨天次数不继承到今天）。返回 True=写入成功；False=写盘失败。
    """
    path = paths.datafile(HOMEWORK_STATE_FILE)
    state = read_json(path, {}) or {}
    if not isinstance(state, dict):
        state = {}
    rec = state.get(str(uid))
    if not isinstance(rec, dict):
        rec = {}
    today = _today()
    if rec.get('date') != today:
        rec['attempts'] = 0
    rec.update({
        'date': today,
        'code': int(code),
        'last_code': int(code),
        'blocked': True,
        'reason': str(reason),
        'last_at': int(time.time()),
    })
    state[str(uid)] = rec
    try:
        write_json(path, state)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- discovery

def discover_courses(cdp, log):
    log('=== 读取课程清单 ===')
    cdp.navigate(INDEX_URL, 8000)
    time.sleep(0.8)

    count, raw = dom.courses(cdp)
    if count <= 0:
        log('  列表为空，切换到「我听的课」…')
        cdp.evaluate(dom.CLICK_MY_COURSES)
        for _ in range(8):
            time.sleep(2)
            count, raw = dom.courses(cdp)
            if count > 0:
                break
    if count <= 0:
        log('课程清单为空，终止')
        return []

    try:
        items = json.loads(raw)['data']['list']
    except Exception:
        log('课程清单解析失败')
        return []

    courses = []
    for item in items:
        courses.append({
            'cid': str(item.get('classroom_id')),
            'name': str(item.get('name') or ''),
            'term': str(item.get('term_name') or ''),
        })
    picked = [c for c in courses if c['term'] == '202601' or '2026' in c['name']]
    log('课程总数 %d，其中 2026 的 %d 门：' % (len(courses), len(picked)))
    for c in picked:
        log('  %s  %s' % (c['cid'], c['name']))
    return picked


def _open_course(cdp, log, cid):
    cdp.navigate(STUDENT_LOG % (cid, cid), 8000)
    frame = ''
    for _ in range(10):
        frame = str(cdp.evaluate(dom.IFRAME_SRC) or '')
        if frame:
            break
        time.sleep(2)
    if not frame:
        log('  没有 iframe，跳过')
        return False
    cdp.navigate(frame, 12000)
    return True


def _wait_capture(cdp, log, timeout=10):
    length = 0
    for _ in range(timeout):
        length = int(str(cdp.evaluate('String((window.__capU||[]).length)') or 0))
        if length > 0:
            break
        time.sleep(2)
    if length <= 0:
        log('  抓不到结构数据，跳过')
        return False
    progress = 0
    for _ in range(8):
        progress = len(str(cdp.evaluate('String(window.__csched||"")') or ''))
        if progress > 100:
            break
        time.sleep(2)
    if progress <= 100:
        log('  ! 没拿到学习进度')
    return True


def extract_units(cdp, course, paths, log):
    cid = course['cid']
    if not _open_course(cdp, log, cid):
        return None
    if not _wait_capture(cdp, log):
        return None
    data = dom.units(cdp)
    if not data:
        log('  解析失败，跳过')
        return None
    path = paths.datafile('ykt_units_%s.json' % cid)
    write_json(path, data)
    counts = data.get('counts') or {}
    log('  单元 %d：视频 %s / 图文 %s / 讨论 %s / 作业 %s' % (
        data.get('total'),
        counts.get('0', 0), counts.get('3', 0), counts.get('4', 0), counts.get('6', 0)))
    return data


# ---------------------------------------------------------------- walk

class Walker:
    def __init__(self, cdp, cfg, paths, log, restorer=None, homework_enabled=False,
                 course_name='', max_q=300):
        self.cdp = cdp
        self.cfg = cfg
        self.paths = paths
        self.log = log
        self.restorer = restorer
        self.homework_enabled = homework_enabled
        self.course_name = (course_name or '').strip()
        try:
            self.max_q = max(1, int(max_q))
        except (TypeError, ValueError):
            self.max_q = 300
        self.done_path = paths.datafile('ykt_walk_done.json')
        self.done = set(read_json(self.done_path, []) or [])

    def _save_done(self, unit_id):
        self.done.add(unit_id)
        write_json(self.done_path, sorted(self.done, key=str))

    # ---------- retry bookkeeping (design-retry §8.2) ----------

    def _state_all(self):
        state = read_json(self.paths.datafile(HOMEWORK_STATE_FILE), {}) or {}
        return state if isinstance(state, dict) else {}

    def _state_get(self, uid):
        rec = self._state_all().get(str(uid))
        return dict(rec) if isinstance(rec, dict) else {}

    def _state_put(self, uid, rec):
        state = self._state_all()
        state[str(uid)] = rec
        try:
            write_json(self.paths.datafile(HOMEWORK_STATE_FILE), state)
            return True
        except Exception as exc:
            self.log('      [!] 状态文件写入失败：%s' % exc)
            return False

    def _state_drop(self, uid):
        state = self._state_all()
        if str(uid) not in state:
            return
        state.pop(str(uid), None)
        try:
            write_json(self.paths.datafile(HOMEWORK_STATE_FILE), state)
        except Exception as exc:
            self.log('      [!] 状态文件写入失败：%s' % exc)

    def _record_today(self, uid):
        """返回可改副本；date 不是今天就先把 attempts 归零（防止昨天次数继承）。"""
        rec = self._state_get(uid)
        if rec.get('date') != _today():
            rec['attempts'] = 0
        return rec

    def _attempts_today(self, uid):
        rec = self._state_get(uid)
        if rec.get('date') != _today():
            return 0
        try:
            return max(0, int(rec.get('attempts') or 0))
        except (TypeError, ValueError):
            return 0

    def _is_blocked(self, uid):
        rec = self._state_get(uid)
        if not rec.get('blocked'):
            return False
        try:
            last_at = int(rec.get('last_at') or 0)
        except (TypeError, ValueError):
            last_at = 0
        return (int(time.time()) - last_at) < BLOCKED_TTL_HOURS * 3600

    def _bump_attempt(self, uid, code):
        """计一次失败的尝试：attempts+1（clamp 3），写 date/last_at/last_code/code，清 blocked。

        先落盘再返回，保证进程在退避中崩溃时计数不丢（design-retry §2.4）。
        """
        rec = self._record_today(uid)
        try:
            n = int(rec.get('attempts') or 0) + 1
        except (TypeError, ValueError):
            n = 1
        n = min(n, RETRY_MAX_ATTEMPTS_PER_DAY)
        last = code if isinstance(code, (int, str)) else 'unknown'
        rec.update({
            'date': _today(),
            'attempts': n,
            'last_at': int(time.time()),
            'last_code': last,
            'blocked': False,
            'reason': '',
            'code': last if isinstance(last, int) else 0,
        })
        self._state_put(uid, rec)
        return n

    def _clear_retry(self, uid):
        """成功即清零：整条记录删除（兼容 t6 的 state=={} 断言）。"""
        self._state_drop(uid)

    def _mark_blocked(self, uid, reason='challenge'):
        """平台要求安全核验：记 blocked、不记完成，等人工验证后再跑。"""
        if not _mark_unit_blocked(self.paths, uid, reason):
            self.log('      [!] blocked 状态写入失败：%s' % reason)

    def _risk_ok_for_retry(self, uid):
        """重试前风险检查：challenge → blocked 并放弃；风险分超限 → 放弃。"""
        try:
            risk = dom.risk(self.cdp)
        except Exception:
            risk = None
        if not risk:
            return True
        if risk.get('challenge'):
            self._mark_blocked(uid, 'challenge')
            self.log('      [!] 重试前检测到平台要求核验，已记 blocked，放弃本次重试')
            return False
        try:
            if float(risk.get('total') or 0) >= RETRY_RISK_LIMIT:
                self.log('      [!] 重试前风险分 %s ≥ %d，放弃本次重试，保留待补'
                         % (risk.get('total'), RETRY_RISK_LIMIT))
                return False
        except Exception:
            pass
        return True

    def _skip_if_exhausted(self, tag, uid):
        """入口闸门：blocked 或今日额度用尽 → 日志并返回原因；否则 None。

        调用方必须在导航之前调用：达上限时不导航、不点击、不写状态文件。
        """
        if self._is_blocked(uid):
            self.log('%s 作业被要求安全核验（已记 blocked），跳过；请手动验证后再来' % tag)
            return 'blocked-skip'
        if self._attempts_today(uid) >= RETRY_MAX_ATTEMPTS_PER_DAY:
            self.log('%s 作业今日已达上限（%d/%d 次），跳过；明天再补齐'
                     % (tag, RETRY_MAX_ATTEMPTS_PER_DAY, RETRY_MAX_ATTEMPTS_PER_DAY))
            return 'capped-skip'
        return None

    def _run_homework_attempts(self, tag, uid, open_page, course_name, max_q, on_done=None):
        """作业重试主循环（两个入口共用，design-retry §8.3）。

        open_page() -> bool：导航 + 等待就绪，每次尝试都调用。
        返回 'done' | 'incomplete' | 'challenged' | 'blocked-skip' | 'capped-skip'。
        """
        run_attempts = 0
        min_delay, max_delay = self._homework_delays()
        while True:
            if self._attempts_today(uid) >= RETRY_MAX_ATTEMPTS_PER_DAY:
                self.log('%s 作业今日已达上限（%d/%d 次），跳过；明天再补齐'
                         % (tag, RETRY_MAX_ATTEMPTS_PER_DAY, RETRY_MAX_ATTEMPTS_PER_DAY))
                return 'capped-skip'
            run_attempts += 1
            if open_page():
                try:
                    code = Exercise(self.cdp, self.cfg, self.paths, self.log,
                                    self.restorer, max_q=max_q,
                                    min_delay=min_delay, max_delay=max_delay,
                                    course_name=course_name).run()
                except Exception as exc:
                    code = 'error'
                    self.log('%s 作业执行异常：%s' % (tag, exc))
            else:
                code = 'nav'
                self.log('%s 作业页没加载出来（第 %d/%d 次）'
                         % (tag, self._attempts_today(uid) + 1,
                            RETRY_MAX_ATTEMPTS_PER_DAY))
            if code == RESULT_DONE:
                if on_done:
                    on_done()
                self._clear_retry(uid)
                self.log('%s 作业已完成（退出码 0）' % tag)
                return 'done'
            if code == RESULT_CHALLENGED:
                self._mark_blocked(uid, 'challenge')
                self.log('%s 作业被要求安全核验（退出码 3），已记 blocked，跳过；请手动验证后再来'
                         % tag)
                return 'challenged'
            if code not in (RESULT_INCOMPLETE, 'error', 'nav'):
                self.log('%s 作业返回值异常（%r），按未完成处理' % (tag, code))
            n = self._bump_attempt(uid, code)
            if n >= RETRY_MAX_ATTEMPTS_PER_DAY:
                self.log('%s 作业未做完（第 %d/%d 次，退出码 %s），今日不再重试，保留待补'
                         % (tag, n, RETRY_MAX_ATTEMPTS_PER_DAY, code))
                return 'incomplete'
            if run_attempts >= RETRY_MAX_ATTEMPTS_PER_RUN:
                self.log('%s 作业未做完（第 %d/%d 次，退出码 %s），本次运行不再重试，保留待补'
                         % (tag, n, RETRY_MAX_ATTEMPTS_PER_DAY, code))
                return 'incomplete'
            if not self._risk_ok_for_retry(uid):
                return 'incomplete'
            wait = random.uniform(*RETRY_BACKOFF)
            self.log('%s 作业未做完（第 %d/%d 次，退出码 %s），%d 秒后重试'
                     % (tag, n, RETRY_MAX_ATTEMPTS_PER_DAY, code, int(wait)))
            time.sleep(wait)

    def _restore(self):
        if self.restorer:
            self.restorer.restore()

    def _homework_delays(self):
        """作业题间延时：config.homework.minDelay/maxDelay（缺省 30/110，与 PS 一致）。"""
        try:
            lo = int(getattr(self.cfg, 'homework_min_delay', 30) or 30)
            hi = int(getattr(self.cfg, 'homework_max_delay', 110) or 110)
        except (TypeError, ValueError):
            lo, hi = 30, 110
        if lo < 0 or hi < lo:
            lo, hi = 30, 110
        return lo, hi

    def _alive(self, port):
        return alive(port)

    def run(self, units, classroom, port):
        # 兼容 extract_units/dom.units 的结构：{counts,total,list} → 只取 list
        if isinstance(units, dict):
            units = units.get('list') or []
        if not units:
            self.log('课程结构为空')
            return

        counts = {}
        for u in units:
            counts[u.get('type')] = counts.get(u.get('type'), 0) + 1
        self.log('计划: 共 %d 单元  视频=%s 图文=%s 讨论=%s 作业=%s 考试=%s' % (
            len(units), counts.get(0, 0), counts.get(3, 0), counts.get(4, 0),
            counts.get(6, 0), counts.get(5, 0)))

        finished = len([u for u in units if u.get('prog') is not None and float(u['prog']) >= 0.999])
        self.log('平台已标记完成: %d / %d 个单元' % (finished, len(units)))
        self.log('classroom=%s' % classroom)
        if self.homework_enabled:
            self.log('作业自动答题: 已启用')
        else:
            self.log('作业自动答题: 未启用（缺少 API Key）')

        for index, unit in enumerate(units, 1):
            if not self._alive(port):
                self.log('浏览器已关闭，程序退出')
                break
            uid = unit.get('id')
            if uid in self.done:
                continue
            if unit.get('prog') is not None and float(unit['prog']) >= 0.999:
                self._save_done(uid)
                continue

            tag = '[%d/%d]' % (index, len(units))
            # type=0 是视频：不能用 `or -1`（0 会被当成缺失），显式判断 None
            raw_type = unit.get('type')
            try:
                kind = int(raw_type) if raw_type is not None else -1
            except (TypeError, ValueError):
                kind = -1
            try:
                if kind == TYPE_ARTICLE:
                    self._article(tag, unit, classroom)
                elif kind == TYPE_VIDEO:
                    self._video(tag, unit, classroom)
                elif kind == TYPE_DISCUSSION:
                    self._discussion(tag, unit, classroom)
                elif kind == TYPE_HOMEWORK:
                    self._homework(tag, unit, classroom, port)
                else:
                    self.log('%s 跳过 type=%s  %s/%s' % (tag, kind, unit.get('chap'), unit.get('name')))
            except Exception as exc:
                self.log('%s 单元出错: %s' % (tag, exc))

        pct = str(self.cdp.evaluate(
            "var t=(document.body&&document.body.innerText)||''; (t.match(/完成度[^\\n]{0,12}/)||[''])[0]") or '')
        self.log('=== 结束，%s ===' % pct)

    # ---------- per type ----------

    def _article(self, tag, unit, classroom):
        self.cdp.navigate(UNIT_URL % (classroom, unit['id']), ARTICLE_NAV_WAIT_MS)
        set_status(self.paths, '正在阅读图文：%s' % unit.get('name'))
        self.log('%s 正在阅读图文  %s/%s' % (tag, unit.get('chap'), unit.get('name')))
        # 停留 3 秒再记完成（design §5.1；v1.9.1 对应实现即 time.sleep(3)）
        time.sleep(ARTICLE_DWELL_SECONDS)
        self._save_done(unit['id'])

    def _video(self, tag, unit, classroom):
        self.cdp.navigate(VIDEO_URL % (classroom, unit['id']), 9000)
        self.cdp.evaluate(dom.CTRL)

        duration = 0
        for _ in range(8):
            time.sleep(2)
            value = self.cdp.evaluate(
                "var v=document.querySelector('video'); v&&isFinite(v.duration)? Math.round(v.duration):0")
            if value:
                duration = int(value)
                break
        if duration <= 0:
            time.sleep(5)
            value = self.cdp.evaluate(
                "var v=document.querySelector('video'); v&&isFinite(v.duration)? Math.round(v.duration):0")
            if value:
                duration = int(value)
        if duration <= 0:
            self.log('%s 视频 no-video  %s/%s' % (tag, unit.get('chap'), unit.get('name')))
            return

        self.log('%s 视频  %ds  %s/%s' % (tag, duration, unit.get('chap'), unit.get('name')))
        set_status(self.paths, '正在看视频：%s　2 倍速　全长 %d 分钟' % (unit.get('name'), (duration + 119) // 120))

        deadline = time.time() + max(180, duration // 2 + 200)
        ok = False
        current = 0
        while time.time() < deadline:
            wait = 6
            if current > 0:
                wait = min(15, max(2, (duration - current) // 2))
            time.sleep(wait)
            raw = self.cdp.evaluate(
                "var v=document.querySelector('video'); v? JSON.stringify({c:Math.round(v.currentTime),"
                "d:Math.round(v.duration||0),e:v.ended}) : ''")
            if not raw:
                break
            state = json.loads(raw)
            current = int(state.get('c') or 0)
            left = max(0, (duration - current) // 2)
            set_status(self.paths, '正在看视频：%s　2 倍速　还剩 %d 分 %02d 秒' % (
                unit.get('name'), left // 60, left % 60))
            if state.get('e'):
                ok = True
                break
            # d=0（时长没读出来）时 current >= -1 恒真 → 会误判完成；要求 d>0 才比
            total = int(state.get('d') or 0)
            if total > 0 and current >= total - 1:
                ok = True
                break
            self.cdp.evaluate(dom.CTRL)

        if ok:
            self._save_done(unit['id'])
        else:
            self.log('%s 视频 timeout' % tag)

    def _discussion(self, tag, unit, classroom):
        self.cdp.navigate(FORUM_URL % (classroom, unit['id']), 10000)
        text = random.choice(PHRASES)
        set_status(self.paths, '正在发讨论：%s' % unit.get('name'))

        fill = ("(function(){var t=document.querySelectorAll('textarea')[0];if(!t)return 'no box';"
                "var st=Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype,'value').set;"
                "st.call(t,'%s');t.dispatchEvent(new Event('input',{bubbles:true}));return 'filled';})()") % text
        r1 = self.cdp.evaluate(fill)

        r2 = ''
        for _ in range(30):
            r2 = self.cdp.evaluate(
                "var b=document.querySelector('.prompt-send-btn'); if(!b){'no btn'} "
                "else if(b.classList.contains('disabled')){'disabled'} else {'ready'}")
            if r2 != 'disabled':
                break
            time.sleep(0.1)

        if r2 == 'ready':
            r2 = self.cdp.evaluate(
                "var b=document.querySelector('.prompt-send-btn'); if(!b){'no btn'} "
                "else { b.click(); 'clicked' }")

        seen = 'missing'
        for _ in range(12):
            time.sleep(0.5)
            seen = self.cdp.evaluate(
                "var b=(document.body&&document.body.innerText)||''; b.indexOf('%s')>=0?'ok':'missing'" % text)
            if seen == 'ok':
                break

        if r2 == 'clicked' and seen == 'ok':
            self.log('%s 讨论  %s/%s -> 「%s」' % (tag, unit.get('chap'), unit.get('name'), text))
            self._save_done(unit['id'])
        else:
            self.log('%s 讨论 失败 fill=%s click=%s seen=%s' % (tag, r1, r2, seen))

    def _homework(self, tag, unit, classroom, port):
        if not (self.homework_enabled and self.cfg.has_key):
            self.log('%s 作业 需你自己做  %s/%s' % (tag, unit.get('chap'), unit.get('name')))
            return
        uid = unit['id']
        # 入口闸门（design-retry §7）：blocked / 今日额度用尽 → 导航前跳过
        if self._skip_if_exhausted(tag, uid):
            return
        self.log('%s 作业  %s/%s' % (tag, unit.get('chap'), unit.get('name')))
        node_q = '&node_id=%s' % unit['node_id'] if int(unit.get('node_id') or 0) > 0 else ''
        url = EXERCISE_URL % (classroom, unit['id'], node_q)

        def open_page():
            self.cdp.navigate(url, 12000)
            for attempt in range(10):
                if attempt:
                    time.sleep(2)
                if str(self.cdp.evaluate(
                        "String(document.querySelectorAll('iframe').length)")) != '0':
                    return True
            return False

        self._run_homework_attempts(tag, uid, open_page, self.course_name, self.max_q,
                                    on_done=lambda: self._save_done(uid))


# ---------------------------------------------------------------- homework

def homework_units(cdp, course, paths, log):
    if not _open_course(cdp, log, course['cid']):
        return None
    if not _wait_capture(cdp, log):
        return None
    return dom.homework_units(cdp)


def run_homework(cdp, cfg, paths, log, restorer, courses, max_q=300, only_cid=''):
    total_done = 0
    total_open = 0
    total_skip = 0
    for course in courses:
        if only_cid and course['cid'] != only_cid:
            continue
        log('')
        log('=== %s (%s) ===' % (course['name'], course['cid']))
        set_status(paths, '正在处理课程：%s' % course['name'])
        units = homework_units(cdp, course, paths, log)
        if units is None:
            log('  没有作业单元')
            continue
        todo = [u for u in units if u.get('prog') is None or float(u['prog']) < 0.999]
        log('  作业 %d 个，未完成 %d 个' % (len(units), len(todo)))
        total_skip += len(units) - len(todo)
        # 同一套状态机/闸门，复用 Walker（design-retry §8.4）
        walker = Walker(cdp, cfg, paths, log, restorer, True,
                        course_name=course.get('name') or '', max_q=max_q)

        for unit in todo:
            uid = unit['id']
            # 入口闸门：blocked / 今日额度用尽 → 不导航、不点击、不写状态文件
            if walker._skip_if_exhausted('     ', uid):
                total_open += 1
                continue
            log('  -> %s/%s' % (unit.get('chap'), unit.get('name')))
            set_status(paths, '正在答作业：%s' % unit.get('name'))
            node_q = '&node_id=%s' % unit['node'] if int(unit.get('node') or 0) > 0 else ''
            url = EXERCISE_URL % (course['cid'], unit['id'], node_q)

            def open_page(url=url):
                cdp.navigate(url, 12000)
                for attempt in range(10):
                    if attempt:
                        time.sleep(2)
                    if str(cdp.evaluate(
                            "String(location.href.indexOf('/exercise/')>=0 "
                            "&& document.querySelectorAll('iframe').length>0)")) == 'true':
                        return True
                return False

            status = walker._run_homework_attempts(
                '     ', uid, open_page, course.get('name') or '', max_q)

            # 复查只打一行日志，不参与决策、不因重试重复打印（design-retry §8.4）
            left = -1
            try:
                left = int(str(cdp.evaluate(dom.LEFT_QUESTIONS)))
            except Exception:
                left = -1
            if left >= 0:
                log('     复查：剩余 %d 题' % left)

            if status == 'done':
                total_done += 1
            else:
                total_open += 1

    log('')
    log('=== 结束：作业完成 %d 份，未完成/待核验 %d 份，跳过已完成 %d 份 ===' % (
        total_done, total_open, total_skip))
    summary = _exercise_summary(paths)
    if summary:
        log('  正确 %d / 错误 %d / 合计 %d' % summary)


def _exercise_summary(paths):
    ok = bad = 0
    try:
        with open(paths.log('exercise.log'), 'r', encoding='utf-8', errors='replace') as f:
            for line in f:
                if '判定：正确' in line:
                    ok += 1
                elif '判定：错误' in line:
                    bad += 1
    except Exception:
        return None
    return ok, bad, ok + bad
