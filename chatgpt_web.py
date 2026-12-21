"""Drive a logged-in chatgpt.com tab as Cover's optional "brain".

A visible Chrome with its own profile and port (never the headless Muse one):
the user logs in there once. We only type into the page like a person would;
no internal API, no anti-bot workarounds. A challenge page stops the call and
tells the user to solve it in that window.
"""
from __future__ import annotations

import base64
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.parse

import requests

from cdp import CDP, http_json
from config import CFG

_lock = threading.Lock()  # ponytail: one ChatGPT tab, one request at a time

# Selectors avoid UI text (the page is localized). Old data-testids kept as fallbacks.
BOX = 'form .ProseMirror[contenteditable=true], #prompt-textarea'
# the composer's own multi-image input; the first image/* input is a different (single) picker
FILE_JS = ("document.querySelector('form input[type=file][accept=\"image/*\"][multiple]')"
           " || document.querySelector('form input[type=file][accept*=\"image\"][multiple]')")
# the general "add files" input (no accept filter): a video sent here lands in ChatGPT's Python sandbox
OTHER_FILE_JS = "document.querySelector('form input[type=file]:not([accept])[multiple]')"
SEND = 'form button[data-composer-primary-action][type=submit], [data-testid="send-button"]'
STATE_JS = r"""(() => {
  const primary = document.querySelector('form button[data-composer-primary-action]');
  const send = document.querySelector('%s');
  const head = (document.title + ' ' + ((document.body && document.body.innerText) || '').slice(0, 400));
  // ChatGPT later adds a hidden copy of each answer with its line breaks gone: read only what is shown
  let msgs = [...document.querySelectorAll('[data-markdown-text-style="assistant-message"]')].filter(e => e.offsetParent !== null);
  if (!msgs.length) msgs = [...document.querySelectorAll('[data-message-author-role="assistant"]')];
  return {
    box: !!document.querySelector('%s'),
    login: !!document.querySelector('[data-testid="login-button"]'),
    challenge: /just a moment|verify you are human|xác minh bạn là con người/i.test(head)
               || !!document.querySelector('iframe[src*="challenges.cloudflare.com"]'),
    busy: !!document.querySelector('[data-testid="stop-button"]')
          || !!(primary && primary.type !== 'submit' && !primary.hasAttribute('data-composer-voice-start')),
    ready: !!(send && !send.disabled),
    msgs: msgs.map(e => e.innerText),
    att: document.querySelector('form') ? document.querySelector('form').querySelectorAll('img').length : 0,
  };
})()""" % (SEND, BOX)


class ChatGPTError(RuntimeError):
    pass


_host = '127.0.0.1'


def docker_gateway(route_file='/proc/net/route'):
    """The host's address seen from inside a container (default route), or None outside Linux."""
    try:
        for line in open(route_file).read().splitlines()[1:]:
            f = line.split()
            if len(f) > 2 and f[1] == '00000000':
                return socket.inet_ntoa(struct.pack('<L', int(f[2], 16)))
    except (OSError, ValueError):
        pass
    return None


def _base(host=None):
    return f'http://{host or _host}:{CFG.chatgpt_cdp_port}'


def profile_dir():
    return os.path.join(CFG.profile_root, 'chatgpt')


def _alive():
    """Chrome on this machine, or (server in Docker) the tunnel listening on the Docker host."""
    global _host
    for host in dict.fromkeys(['127.0.0.1', docker_gateway()]):
        if not host:
            continue
        try:
            if 'webSocketDebuggerUrl' in http_json(_base(host) + '/json/version', timeout=1):
                _host = host
                return True
        except Exception:
            continue
    return False


def can_launch():
    """Only a machine with a screen can open the login window. A VPS instead reaches the
    user's PC Chrome through an SSH reverse tunnel on the same port."""
    return os.name == 'nt' or sys.platform == 'darwin' or bool(os.environ.get('DISPLAY'))


TUNNEL_HELP = ('Chưa thấy Chrome ChatGPT. Trên PC: chạy 05_MO_CHATGPT.bat (mở Chrome ChatGPT và đường hầm '
               'ssh -N -R {port}:127.0.0.1:{port} lên VPS), giữ cửa sổ đó mở, rồi bấm Kiểm tra')


def _launch():
    if _alive():
        return
    if not can_launch():
        raise ChatGPTError(TUNNEL_HELP.format(port=CFG.chatgpt_cdp_port))
    os.makedirs(profile_dir(), exist_ok=True)
    subprocess.Popen([CFG.chromium, f'--remote-debugging-port={CFG.chatgpt_cdp_port}', '--remote-allow-origins=*',
                      f'--user-data-dir={profile_dir()}', '--no-first-run', '--no-default-browser-check',
                      '--window-size=1280,900', CFG.chatgpt_url],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(60):
        if _alive():
            return
        time.sleep(0.5)
    raise ChatGPTError('Không mở được Chrome cho ChatGPT')


def _page(launch=True):
    if launch:
        _launch()
    elif not _alive():
        return None
    tabs = [t for t in requests.get(_base() + '/json/list', timeout=5).json() if t.get('type') == 'page']
    # chat tabs only: chatgpt.com also serves extension/welcome pages under /work/
    tab = next((t for t in tabs if t.get('url', '').startswith('https://chatgpt.com/') and '/work/' not in t['url']), None)
    if not tab:
        tab = requests.put(_base() + '/json/new?' + urllib.parse.quote(CFG.chatgpt_url, safe=':/?=&'), timeout=5).json()
    return CDP(tab['webSocketDebuggerUrl'], timeout=60)


def _state(page):
    s = page.js(STATE_JS)
    return s if isinstance(s, dict) else {}


def _check(s):
    if s.get('challenge'):
        raise ChatGPTError('ChatGPT đang yêu cầu xác minh; hãy xử lý trong cửa sổ Chrome ChatGPT rồi thử lại')
    if s.get('login') or not s.get('box'):
        raise ChatGPTError('Chưa đăng nhập ChatGPT; bấm "Mở ChatGPT để đăng nhập"')


def open_login():
    with _lock:
        page = _page()
        try:
            page.send('Page.bringToFront')
        finally:
            page.close()


def status():
    try:
        page = _page(launch=False)
    except Exception:
        page = None
    if page is None:
        return {'running': False, 'logged_in': False, 'challenge': False}
    try:
        s = _state(page)
    finally:
        page.close()
    return {'running': True, 'logged_in': bool(s.get('box') and not s.get('login')), 'challenge': bool(s.get('challenge'))}


def image_payload(images):
    """Data URLs -> {name, mime, b64}. Files are built inside the page, so Chrome may run on
    another machine than this server (the PC behind the SSH tunnel)."""
    out = []
    for n, img in enumerate(images):
        head, _, b64 = str(img).partition(',')
        mime = head[5:].split(';')[0] if head.startswith('data:') else 'image/jpeg'
        ext = {'image/png': 'png', 'image/webp': 'webp', 'video/mp4': 'mp4'}.get(mime, 'jpg')
        out.append({'name': f'{"image" if mime.startswith("image/") else "file"}_{n + 1}.{ext}', 'mime': mime, 'b64': b64})
    return out


ATTACH_JS = """((images) => {
  const input = %s;
  if (!input) return false;
  const dt = new DataTransfer();
  for (const im of images) {
    const bin = atob(im.b64), bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    dt.items.add(new File([bytes], im.name, {type: im.mime}));
  }
  input.files = dt.files;
  input.dispatchEvent(new Event('change', {bubbles: true}));
  return true;
})(%s)"""


def pick_reply(before, msgs):
    """The new answer, or None while ChatGPT has not added one past the `before` old ones."""
    return msgs[-1] if len(msgs) > before else None


def _wait(page, ok, seconds, what):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        s = _state(page)
        if s.get('challenge'):
            _check(s)
        if ok(s):
            return s
        time.sleep(0.5)
    raise ChatGPTError(f'ChatGPT quá thời gian chờ: {what}')


def chat(prompt, images=(), timeout=600):
    with _lock:
        page = _page()
        try:
            page.send('Page.navigate', {'url': CFG.chatgpt_url})  # a fresh chat each time
            time.sleep(1)
            s = _wait(page, lambda s: (s.get('box') and not s.get('msgs')) or s.get('login'), 40, 'mở chat mới')
            _check(s)
            before = 0
            # ChatGPT keeps unsent drafts: select the draft so the prompt replaces it
            page.js(f"document.querySelector({json.dumps(BOX)}).focus(); document.execCommand('selectAll')")
            page.send('Input.insertText', {'text': prompt})
            payload = image_payload(images)
            files = [f for f in payload if f['mime'].startswith('image/')]
            others = [f for f in payload if not f['mime'].startswith('image/')]
            if files:
                base = _state(page).get('att', 0)
                for _ in range(3):  # the composer remounts right after load and drops files set on the old input
                    if page.js(ATTACH_JS % (FILE_JS, json.dumps(files)), timeout=120) is not True:
                        raise ChatGPTError('Không tìm thấy chỗ đính ảnh trên ChatGPT')
                    try:
                        _wait(page, lambda s: s.get('att', 0) >= base + len(files), 10, 'đính ảnh')
                        break
                    except ChatGPTError:
                        continue
                else:
                    raise ChatGPTError('ChatGPT chưa nhận ảnh đính kèm')
                time.sleep(1)  # uploads disable the send button only after they start
            if others:
                # ponytail: no tile count for non-image files; the send button stays disabled while they upload
                if page.js(ATTACH_JS % (OTHER_FILE_JS, json.dumps(others)), timeout=300) is not True:
                    raise ChatGPTError('Không tìm thấy chỗ đính file trên ChatGPT')
                time.sleep(3)
            _wait(page, lambda s: s.get('ready'), 180, 'tải ảnh lên')
            page.js(f"document.querySelector({json.dumps(SEND)}).click()")
            _wait(page, lambda s: s.get('busy') or pick_reply(before, s.get('msgs') or []) is not None, 30, 'gửi tin nhắn')
            last, stable, end = None, 0, time.monotonic() + timeout
            while time.monotonic() < end:
                s = _state(page)
                if s.get('challenge'):
                    _check(s)
                reply = pick_reply(before, s.get('msgs') or [])
                stable = stable + 1 if (reply and not s.get('busy') and reply == last) else 0
                last = reply
                if stable >= 3:
                    return reply.strip()
                time.sleep(1)
            raise ChatGPTError('ChatGPT trả lời quá lâu')
        finally:
            page.close()
