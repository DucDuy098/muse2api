"""Muse's Rocky mascot animation is a <video> on the page; it must never be taken as a result."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine as E

MASCOT = 'https://muse.ai/videos/avatars/hatch_working.mp4'
REAL = 'https://scontent.xx.fbcdn.net/v/t66/result_123.mp4'


def wait(atts):
    eng = object.__new__(E.MuseEngine)
    eng.attachments = lambda: atts
    eng._scroll_bottom = lambda: None
    eng._reveal_video = lambda *a: ''
    eng.page = type('P', (), {'js': staticmethod(lambda *a, **k: '{}')})()
    return eng._wait_attachment('', timeout=2, expect='video')


def test_mascot_video_is_ignored():
    att = {'tid': 'hatch-chat-attachment-presentation-video', 'hasVideo': True,
           'src': MASCOT, 'vSrc': MASCOT, 'w': 320, 'h': 320}
    assert wait([att]) is None


def test_real_video_still_accepted():
    mascot = {'tid': 'video', 'hasVideo': True, 'src': MASCOT, 'vSrc': MASCOT, 'w': 320, 'h': 320}
    real = {'tid': 'video', 'hasVideo': True, 'src': REAL, 'vSrc': REAL, 'w': 720, 'h': 1280}
    assert wait([real, mascot])['vSrc'] == REAL
