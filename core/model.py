"""DeepSeek chat client: text question or screenshot, same JSON-answer contract."""

import base64
import json
import random
import re
import time
import urllib.error
import urllib.request

_ANSWER_RE = re.compile(r'"answer"\s*:\s*"([^"]*)"')

# 与 v1.9.1 对齐（design-round2 §5.2）：同一套中文 system 提示，课程名由调用方注入，
# 让答案落在课程知识范围内，而不是只跟着题干字面走。
LLM_TEMPERATURE = 0.2
LLM_MAX_TOKENS_TEXT = 300      # v1.9.1 Ask-Model-Text（ykt-exercise.ps1:353）
LLM_MAX_TOKENS_IMAGE = 800     # v1.9.1 Ask-Model（ykt-exercise.ps1:398）
LLM_MAX_TOKENS_FILL_TEXT = 600   # v1.9.1 Ask-Fill-Text（ykt-exercise.ps1:466）
LLM_MAX_TOKENS_FILL_IMAGE = 1500  # v1.9.1 Ask-Fill-Image（ykt-exercise.ps1:486）

SYSTEM_TEXT = (
    '你是一位大学课程的助教，负责解答本课程的在线习题。\n'
    '作答要求：\n'
    '1. 先判断题目考查的知识点，再结合课程内容作答。\n'
    '2. 答案必须符合本课程的知识体系；如果某个选项字面上与题干通顺，但与课程内容无关，应排除。\n'
    '3. 只输出一行 JSON，不要解释、不要多余文字。'
)
SYSTEM_IMAGE = SYSTEM_TEXT

_TEXT_REQUIREMENTS = (
    '\n\n要求：\n'
    '1. 判断题只输出 对 或 错。\n'
    '2. 单选题输出一个选项字母，如 B。\n'
    '3. 多选题通常有 2 个以上正确答案；只选 1 个时，必须确信其余选项都不成立。\n'
    '   少选、多选都会得 0 分，请逐个选项核对后再给答案。\n'
    '4. 答案应符合本课程的知识范围，不要选与课程内容无关的表述。\n'
    '5. 可以先写判断理由再给答案：{"answer":"AB","why":"逐项依据…"}；'
    '只要 answer 是字母连写即可。'
)

_IMAGE_REQUIREMENTS = (
    '\n\n要求：\n'
    '1. 先读题，再逐个判断选项。\n'
    '2. 判断题只输出 对 或 错；单选题输出一个字母；'
    '多选题通常有 2 个以上正确答案，只选 1 个时必须确信其余选项都不成立，'
    '少选、多选都会得 0 分，请逐个选项核对，字母连写，如 AC。\n'
    '3. 答案应符合本课程的知识范围，不要选与课程内容无关的表述。\n'
    '4. 可以先写判断理由再给答案：{"answer":"AB","why":"逐项依据…"}；'
    '只要 answer 是字母连写即可。'
)

# 填空题（design / v1.9.1 Ask-Fill-Text + Ask-Fill-Image，ykt-exercise.ps1:451-489）
_FILL_TEXT_REQUIREMENTS = (
    '\n\n要求：\n'
    '1. 给出应填入横线处的准确内容，用本课程的规范术语。\n'
    '2. 如果有多个空，按顺序用 || 分隔，例如 {"answer":"第一个||第二个"}。\n'
    '3. 输出格式：{"answer":"填入的内容"}'
)

_FILL_IMAGE_REQUIREMENTS = (
    '\n\n要求：\n'
    '1. 给出应填入横线处的准确内容，用本课程的规范术语。\n'
    '2. 如果有多个空，按顺序用 || 分隔。\n'
    '3. 输出格式：{"answer":"填入的内容"}'
)


def _course_text(course):
    """课程名 → 《课程名》；缺失时用（未知课程）而不是空串。"""
    return ('《%s》' % course) if course else '（未知课程）'


def _text_prompt(course, question):
    return '课程：%s\n题目：\n%s%s' % (_course_text(course), question, _TEXT_REQUIREMENTS)


def _image_prompt(course):
    return '课程：%s\n这是一道课程习题的截图，包含题干和全部选项。%s' % (
        _course_text(course), _IMAGE_REQUIREMENTS)


def _fill_text_prompt(course, question):
    return '课程：%s\n题型：填空题\n题目：\n%s%s' % (
        _course_text(course), question, _FILL_TEXT_REQUIREMENTS)


def _fill_image_prompt(course):
    return '课程：%s\n这是一道课程填空题的截图。%s' % (
        _course_text(course), _FILL_IMAGE_REQUIREMENTS)


def _post(cfg, body, timeout=45):
    data = json.dumps(body, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(
        cfg.base_url + '/chat/completions',
        data=data,
        headers={
            'Authorization': 'Bearer ' + cfg.api_key,
            'Content-Type': 'application/json',
        },
        method='POST',
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode('utf-8', 'replace'))


def _extract(content):
    m = _ANSWER_RE.search(content or '')
    return m.group(1).strip().upper() if m else ''


def _extract_raw(content):
    """填空用：保留原大小写与空格，只去掉首尾空白（判断/选择仍走 _extract 的大写归一）。"""
    m = _ANSWER_RE.search(content or '')
    return m.group(1).strip() if m else ''


def _body_text(cfg, question, course=''):
    return {
        'model': cfg.model,
        'messages': [
            {'role': 'system', 'content': SYSTEM_TEXT},
            {'role': 'user', 'content': _text_prompt(course, question)},
        ],
        'max_tokens': LLM_MAX_TOKENS_TEXT,
        'temperature': LLM_TEMPERATURE,
        'thinking': {'type': 'disabled'},
        'stream': False,
    }


def _body_image(cfg, png_b64, course=''):
    return {
        'model': cfg.model,
        'messages': [
            {'role': 'system', 'content': SYSTEM_IMAGE},
            {'role': 'user', 'content': [
                {'type': 'text', 'text': _image_prompt(course)},
                {'type': 'image_url', 'image_url': {
                    'url': 'data:image/png;base64,' + png_b64,
                    'detail': cfg.detail,
                }},
            ]},
        ],
        'max_tokens': LLM_MAX_TOKENS_IMAGE,
        'temperature': LLM_TEMPERATURE,
        'thinking': {'type': 'disabled'},
        'stream': False,
    }


def _body_fill_text(cfg, question, course=''):
    return {
        'model': cfg.model,
        'messages': [
            {'role': 'system', 'content': SYSTEM_TEXT},
            {'role': 'user', 'content': _fill_text_prompt(course, question)},
        ],
        'max_tokens': LLM_MAX_TOKENS_FILL_TEXT,
        'temperature': LLM_TEMPERATURE,
        'thinking': {'type': 'disabled'},
        'stream': False,
    }


def _body_fill_image(cfg, png_b64, course=''):
    return {
        'model': cfg.model,
        'messages': [
            {'role': 'system', 'content': SYSTEM_IMAGE},
            {'role': 'user', 'content': [
                {'type': 'text', 'text': _fill_image_prompt(course)},
                {'type': 'image_url', 'image_url': {
                    'url': 'data:image/png;base64,' + png_b64,
                    'detail': cfg.detail,
                }},
            ]},
        ],
        'max_tokens': LLM_MAX_TOKENS_FILL_IMAGE,
        'temperature': LLM_TEMPERATURE,
        'thinking': {'type': 'disabled'},
        'stream': False,
    }


def _ask_once(cfg, body, log=None, label='模型', extract=_extract, tries=3):
    for attempt in range(1, int(tries) + 1):
        try:
            resp = _post(cfg, body)
            content = ((resp.get('choices') or [{}])[0].get('message') or {}).get('content') or ''
            answer = extract(content)
            if answer:
                return answer
            if log:
                short = re.sub(r'\s+', ' ', content)[:60]
                log('      %s 返回不含答案（第 %d 次）：%s' % (label, attempt, short))
        except Exception as exc:
            if log:
                log('      %s 请求失败（第 %d 次）：%s' % (label, attempt, exc))
        time.sleep(random.uniform(0.9, 2.1))
    return ''


def ask_text(cfg, question, course='', log=None):
    return _ask_once(cfg, _body_text(cfg, question, course), log=log, label='文本请求')


def ask_image(cfg, png_path, course='', log=None):
    with open(png_path, 'rb') as f:
        b64 = base64.b64encode(f.read()).decode('ascii')
    return _ask_once(cfg, _body_image(cfg, b64, course), log=log, label='请求')


def ask_fill_text(cfg, question, course='', log=None):
    """填空题文本版（v1.9.1 Ask-Fill-Text）：保留大小写/空格，max_tokens=600。"""
    return _ask_once(cfg, _body_fill_text(cfg, question, course), log=log,
                     label='填空题', extract=_extract_raw, tries=2)


def ask_fill_image(cfg, png_path, course='', log=None):
    """填空题截图版（v1.9.1 Ask-Fill-Image）：保留大小写/空格，max_tokens=1500。"""
    with open(png_path, 'rb') as f:
        b64 = base64.b64encode(f.read()).decode('ascii')
    return _ask_once(cfg, _body_fill_image(cfg, b64, course), log=log,
                     label='填空题', extract=_extract_raw, tries=2)


def ask(cfg, question=None, png_path=None, course='', log=None):
    """Ask once: text when the question is readable, screenshot otherwise."""
    if question:
        return ask_text(cfg, question, course, log)
    return ask_image(cfg, png_path, course, log)
