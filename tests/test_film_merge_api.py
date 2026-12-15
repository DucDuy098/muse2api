import threading
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import film_merge


@pytest.fixture
def client(tmp_path, monkeypatch):
    (tmp_path / 'a.mp4').write_bytes(b'x')
    gate = threading.Event()

    def fake_merge(ff, media_dir, scenes, crossfade, mode, srt, on_progress):
        on_progress(0.5)
        gate.wait(5)
        return 'phim_20261215_1200.mp4'

    monkeypatch.setattr(film_merge, 'merge', fake_merge)
    monkeypatch.setattr(film_merge, 'probe', lambda ff, p: (10.0, True))
    monkeypatch.setattr(film_merge, 'ffmpeg_exe', lambda: 'ffmpeg')
    app = FastAPI()
    film_merge.install({'app': app, 'CFG': SimpleNamespace(media_dir=str(tmp_path)),
                        'webauth': SimpleNamespace(require_role=lambda r: (lambda: {'role': 'owner'})),
                        'media_url': lambda n: '/v1/media/' + n})
    c = TestClient(app)
    c.gate = gate
    return c


BODY = {'scenes': [{'name': 'a.mp4', 'text': 'Xin chào', 'trim_start': 0, 'trim_end': 0}],
        'crossfade': False, 'subtitle_mode': 'burn'}


def wait_done(c, jid):
    for _ in range(50):
        r = c.get(f'/admin/films/{jid}').json()
        if r['status'] != 'running':
            return r
        time.sleep(0.05)
    raise AssertionError('job never finished')


def test_job_lifecycle(client):
    jid = client.post('/admin/films', json=BODY).json()['id']
    assert client.get(f'/admin/films/{jid}').json()['status'] == 'running'
    client.gate.set()
    r = wait_done(client, jid)
    assert r['status'] == 'done' and r['filename'] == 'phim_20261215_1200.mp4'
    assert r['url'] == '/v1/media/phim_20261215_1200.mp4'
    assert client.get('/admin/films/nope').status_code == 404


def test_second_job_rejected_while_running(client):
    assert client.post('/admin/films', json=BODY).status_code == 200
    assert client.post('/admin/films', json=BODY).status_code == 409
    client.gate.set()


def test_invalid_scene_400(client):
    bad = {**BODY, 'scenes': [{'name': '../x.mp4', 'text': '', 'trim_start': 0, 'trim_end': 0}]}
    assert client.post('/admin/films', json=bad).status_code == 400
    assert client.post('/admin/films', json={**BODY, 'subtitle_mode': 'xyz'}).status_code == 422


def test_too_short_after_trim_400(client, monkeypatch):
    monkeypatch.setattr(film_merge, 'probe', lambda ff, p: (2.0, True))
    short = {**BODY, 'scenes': [{'name': 'a.mp4', 'text': '', 'trim_start': 1, 'trim_end': 0.5}]}
    assert client.post('/admin/films', json=short).status_code == 400


def test_missing_ffmpeg_returns_503(client, monkeypatch):
    monkeypatch.setattr(film_merge, 'ffmpeg_exe', lambda: None)
    r = client.post('/admin/films', json=BODY)
    assert r.status_code == 503 and 'ffmpeg' in r.json()['detail']


def test_merge_error_reported(client, monkeypatch):
    def boom(*a):
        raise RuntimeError('Ghép phim lỗi: x')
    monkeypatch.setattr(film_merge, 'merge', boom)
    r = wait_done(client, client.post('/admin/films', json=BODY).json()['id'])
    assert r['status'] == 'error' and 'Ghép phim lỗi' in r['error']
