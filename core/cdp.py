"""Chrome DevTools Protocol session over WebSocket."""

import base64
import json
import time
import urllib.request

from wsclient import WebSocket, WSError


class CDPError(Exception):
    pass


def _get_json(url, timeout=5):
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode('utf-8', 'replace'))


def alive(port):
    try:
        _get_json('http://127.0.0.1:%d/json/version' % port, timeout=3)
        return True
    except Exception:
        return False


def pick_page(port, url_like='', timeout=5):
    targets = _get_json('http://127.0.0.1:%d/json/list' % port, timeout=timeout)
    pages = [t for t in targets if t.get('type') == 'page']
    if not pages:
        raise CDPError('no page target')
    if url_like:
        for page in pages:
            if url_like in (page.get('url') or ''):
                return page
    return pages[0]


class CDP:
    def __init__(self, port=9340, url_like='', timeout=30.0, ws_url=None):
        self.port = port
        if ws_url:
            page = {'url': ws_url, 'webSocketDebuggerUrl': ws_url}
        else:
            page = pick_page(port, url_like)
        self.page = page
        self.ws = WebSocket(page['webSocketDebuggerUrl'], timeout=timeout)
        self.msg_id = 0
        self.timeout = timeout

    # ---------- core ----------

    def send(self, method, params=None):
        self.msg_id += 1
        mid = self.msg_id
        payload = json.dumps(
            {'id': mid, 'method': method, 'params': params or {}},
            ensure_ascii=False,
        )
        self.ws.send_text(payload)
        deadline = time.time() + self.timeout
        while time.time() < deadline:
            raw = self.ws.recv_text()
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            if msg.get('id') == mid:
                return msg
        raise CDPError('timeout: ' + method)

    def evaluate(self, expression):
        r = self.send('Runtime.evaluate', {
            'expression': expression,
            'returnByValue': True,
            'awaitPromise': True,
            'userGesture': True,
        })
        result = r.get('result') or {}
        if result.get('exceptionDetails'):
            return 'EXC: ' + str((result['exceptionDetails'] or {}).get('text'))
        return (result.get('result') or {}).get('value')

    def navigate(self, url, wait_ms=4000):
        r = self.send('Page.navigate', {'url': url})
        if r.get('error'):
            return 'NAV ERR: ' + json.dumps(r['error'], ensure_ascii=False)
        deadline = time.time() + wait_ms / 1000.0
        time.sleep(0.25)
        while time.time() < deadline:
            try:
                if str(self.evaluate('String(document.readyState)')) == 'complete':
                    break
            except Exception:
                pass
            time.sleep(0.2)
        return 'ok'

    def screenshot(self, clip=None):
        params = {'format': 'png'}
        if clip:
            params['clip'] = clip
        else:
            params['captureBeyondViewport'] = False
        r = self.send('Page.captureScreenshot', params)
        data = (r.get('result') or {}).get('data')
        return base64.b64decode(data) if data else None

    def save_screenshot(self, path, clip=None):
        blob = self.screenshot(clip)
        if not blob:
            return False
        with open(path, 'wb') as f:
            f.write(blob)
        return True

    def enable(self):
        self.send('Page.enable')
        return self

    def add_init_script(self, source):
        self.send('Page.addScriptToEvaluateOnNewDocument', {'source': source})

    # ---------- input ----------

    def mouse_move(self, x, y):
        self.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': int(x), 'y': int(y)})

    def mouse_press(self, x, y):
        self.send('Input.dispatchMouseEvent', {
            'type': 'mousePressed', 'x': int(x), 'y': int(y),
            'button': 'left', 'clickCount': 1, 'buttons': 1,
        })

    def mouse_release(self, x, y):
        self.send('Input.dispatchMouseEvent', {
            'type': 'mouseReleased', 'x': int(x), 'y': int(y),
            'button': 'left', 'clickCount': 1, 'buttons': 0,
        })

    def key_space(self, down=True):
        params = {
            'type': 'keyDown' if down else 'keyUp',
            'windowsVirtualKeyCode': 32,
            'nativeVirtualKeyCode': 32,
            'key': ' ',
            'code': 'Space',
        }
        if down:
            params['text'] = ' '
        self.send('Input.dispatchKeyEvent', params)

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


class ResilientCDP:
    """CDP 代理：传输层断线（WSError/OSError/CDPError）时重建会话并重装 hook，重试一次。

    Walker / Exercise 只拿到这一个对象，所有 evaluate/navigate/screenshot/
    鼠标键盘调用都走 _call；断线时不需要每个调用点各写一遍 try/except。
    """

    def __init__(self, port=9340, url_like='', hook=None, timeout=30.0):
        self.port = port
        self.url_like = url_like
        self.hook = hook
        self.timeout = timeout
        self.session = None
        self.reconnects = 0

    def _new_session(self):
        session = CDP(self.port, self.url_like, timeout=self.timeout)
        try:
            session.enable()
        except Exception:
            pass
        if self.hook:
            try:
                session.add_init_script(self.hook)
            except Exception:
                pass
        return session

    def get(self):
        if self.session is None:
            self.session = self._new_session()
        return self.session

    def _call(self, method, *args, **kwargs):
        try:
            return getattr(self.get(), method)(*args, **kwargs)
        except (WSError, OSError, CDPError):
            # 断线：关掉旧连接、重建、重装 hook，再试一次（只重试一次，避免死循环）
            self.close()
            self.reconnects += 1
            return getattr(self.get(), method)(*args, **kwargs)

    # ---------- proxy surface (与 CDP 同名) ----------
    def evaluate(self, expr):
        return self._call('evaluate', expr)

    def navigate(self, url, wait_ms=4000):
        return self._call('navigate', url, wait_ms)

    def screenshot(self, clip=None):
        return self._call('screenshot', clip)

    def save_screenshot(self, path, clip=None):
        return self._call('save_screenshot', path, clip)

    def send(self, method, params=None):
        return self._call('send', method, params)

    def add_init_script(self, source):
        return self._call('add_init_script', source)

    def enable(self):
        return self._call('enable')

    def mouse_move(self, x, y):
        return self._call('mouse_move', x, y)

    def mouse_press(self, x, y):
        return self._call('mouse_press', x, y)

    def mouse_release(self, x, y):
        return self._call('mouse_release', x, y)

    def key_space(self, down=True):
        return self._call('key_space', down)

    def close(self):
        if self.session is not None:
            try:
                self.session.close()
            except Exception:
                pass
            self.session = None
