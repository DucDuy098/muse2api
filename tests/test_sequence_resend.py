import threading
from types import SimpleNamespace

from fastapi import FastAPI

from generation_sequence import install


class FakeEngine:
    page = None

    def __init__(self):
        self.sent = []

    def start(self):
        pass

    def generate(self, cookies, prompt, reference_image=None, on_sent=None, **kw):
        self.sent.append(reference_image)
        if on_sent:
            on_sent()
        return {'filename': f'video_{len(self.sent)}.mp4'}

    def close_current_page(self):
        pass


def test_references_sent_once_unless_resend(tmp_path):
    engine = FakeEngine()
    pool = SimpleNamespace(acquire=lambda **kw: {'id': 'acc1', 'cookies': {}}, release=lambda aid: None)
    g = {'CFG': SimpleNamespace(data_dir=str(tmp_path), media_dir=str(tmp_path)), 'engine': engine,
         'ACCOUNT_POOL': pool, 'GEN_LOCK': threading.Lock(), 'MuseGenerationError': RuntimeError,
         'app': FastAPI(), 'auth': lambda: None}
    install(g)
    gen = g['coherent_generate']
    refs = ['data:image/png;base64,AAAA']
    # thread_url is only learned from the browser page; fake one so later scenes may continue the chain
    import json
    for i, resend in enumerate([False, False, True, False]):
        if i == 1:
            p = tmp_path / 'generation_sequences.json'
            d = json.loads(p.read_text('utf-8'))
            d['s1']['thread_url'] = 'https://muse.ai/thread/abc'
            p.write_text(json.dumps(d), 'utf-8')
            install(g)
            gen = g['coherent_generate']
        gen('s1', f'scene {i}', 'video', 30, refs, None, None, resend=resend)
    assert engine.sent == [refs, None, refs, None]
