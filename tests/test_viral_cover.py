import json
import math
import subprocess
from array import array
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import viral_cover as vc
from film_merge import ffmpeg_exe

FF = ffmpeg_exe()
needs_ff = pytest.mark.skipif(not FF, reason='ffmpeg not installed')


def beeps(seconds=8, rate=16000, every=0.5):
    a = array('h', [0] * int(seconds * rate))
    for k in range(int(seconds / every)):
        for i in range(int(0.05 * rate)):
            a[int(k * every * rate) + i] = int(12000 * math.sin(2 * math.pi * 880 * i / rate))
    return a.tobytes()


def test_audio_tempo_and_peaks():
    res = vc.analyze_audio(beeps())
    assert res['silent'] is False and abs(res['bpm'] - 120) < 3 and abs(res['beat'] - 0.5) < 0.02
    assert res['peaks'] and all(abs(p['t'] / 0.5 - round(p['t'] / 0.5)) < 0.05 for p in res['peaks'])
    assert all(p['db'] <= 45 for p in res['peaks'])  # vs the audible floor, not digital silence
    assert vc.analyze_audio(bytes(32000))['silent'] is True


def test_plan_segments_prefers_cuts_and_marks_continuation():
    assert vc.plan_segments(8, []) == [{'start': 0.0, 'end': 8.0, 'continues': False}]
    segs = vc.plan_segments(15, [6.0])
    assert [(s['start'], s['end'], s['continues']) for s in segs] == [(0.0, 6.0, False), (6.0, 15.0, False)]
    segs = vc.plan_segments(15.08, [])  # one long shot: split evenly, second part continues the first
    assert [(s['start'], s['end'], s['continues']) for s in segs] == [(0.0, 7.54, False), (7.54, 15.08, True)]
    assert all(s['end'] - s['start'] <= 10 for s in vc.plan_segments(37, [1.0, 25.0]))


def test_parse_info_rotation_and_streams():
    err = ("Duration: 00:00:06.00, start: 0.000000\n  Stream #0:0[0x1](und): Video: h264 (High), yuv420p, "
           "1920x1080, 4000 kb/s, 30 fps, 30 tbr\n    displaymatrix: rotation of -90.00 degrees\n"
           "  Stream #0:1[0x2](und): Audio: aac (LC), 44100 Hz, stereo")
    info = vc.parse_info(err)
    assert (info['width'], info['height'], info['fps'], info['duration'], info['has_audio']) == (1080, 1920, 30.0, 6.0, True)
    with pytest.raises(ValueError):
        vc.parse_info('Duration: 00:00:01.00\n Stream #0:0: Audio: aac')


def test_parse_sections_and_vague_words():
    out = vc.parse_sections('xin chào\n===VIDEO===\nCảnh A\n===IMAGE===\n\n===NOTES===\ncó watermark')
    assert out == {'video': 'Cảnh A', 'image': '', 'notes': 'có watermark'}
    assert vc.parse_sections('chỉ prompt')['video'] == 'chỉ prompt'
    with pytest.raises(ValueError):
        vc.parse_sections('===VIDEO===\n\n===NOTES===\nx')
    assert vc.vague_words('Ánh sáng điện ảnh, cinematic, 3200K') == ['điện ảnh', 'cinematic']


def make_source(path):
    subprocess.run([FF, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=360x640:d=6:r=30',
                    '-f', 'lavfi', '-i', 'smptebars=s=360x640:d=6:r=30',
                    '-f', 'lavfi', '-i', "aevalsrc='0.6*sin(2*PI*880*t)*lt(mod(t,0.5),0.05)':s=44100:d=12",
                    '-filter_complex', '[0:v][1:v]concat=n=2:v=1:a=0[v]', '-map', '[v]', '-map', '2:a',
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-shortest', str(path)], check=True)


@needs_ff
def test_analyze_real_video(tmp_path):
    src = tmp_path / 'source.mp4'
    make_source(src)
    res = vc.analyze(FF, src, tmp_path)
    assert (res['info']['width'], res['info']['height']) == (360, 640) and abs(res['info']['duration'] - 12) < 0.2
    assert any(abs(c - 6) < 0.1 for c in res['cuts'])
    assert abs(res['audio']['bpm'] - 120) < 3
    assert [(s['start'], round(s['end'])) for s in res['segments']] == [(0.0, 6), (6.0, 12)]
    assert len(res['frames']) >= 23 and (tmp_path / res['frames'][0]['name']).is_file()
    for i in range(2):
        for f in (f'sheet_{i}.jpg', f'first_{i}.jpg', f'grid_{i}.jpg'):
            assert (tmp_path / f).stat().st_size > 1000
    p = {'info': res['info'], 'cuts': res['cuts'], 'audio': res['audio'], 'segments': res['segments']}
    text = vc.cover_prompt(p, 1, 'en')
    assert 'giây 6.00–12.00' in text and '120' in text and 'tiếng Anh' in text and '===VIDEO===' in text


def make_client(tmp_path, reply='===VIDEO===\nprompt A\n===IMAGE===\nclean frame\n===NOTES===\nok'):
    app, calls, tasks = FastAPI(), {'videos': [], 'chat': []}, {}
    media = tmp_path / 'media'
    media.mkdir()

    def stream(cookies, prompt, exp, timeout, account_id=None, images=None):
        calls['chat'].append((prompt, images))
        yield reply

    async def create_video(req, _=None):
        tid = f'task_{len(calls["videos"])}'
        calls['videos'].append(req)
        make_source(media / f'{tid}.mp4')
        tasks[tid] = {'status': 'completed', 'result': {'filename': f'{tid}.mp4'}}
        return {'id': tid}

    g = {'app': app, 'webauth': SimpleNamespace(require_role=lambda r: (lambda: {'role': 'owner'})),
         'store': SimpleNamespace(get_task=tasks.get, pick_account=lambda **k: {'id': 'a1', 'cookies': {}}),
         'CFG': SimpleNamespace(data_dir=str(tmp_path), media_dir=str(media), chat_timeout=60),
         'safe_chat_stream': stream, 'create_video': create_video, 'VideoRequest': lambda **k: SimpleNamespace(**k),
         'media_url': lambda n: '/v1/media/' + n}
    vc.install(g)
    return TestClient(app), calls


@needs_ff
def test_api_flow_upload_write_generate_assemble(tmp_path):
    c, calls = make_client(tmp_path)
    src = tmp_path / 'in.mp4'
    make_source(src)
    r = c.post('/admin/cover', files={'file': ('ảnh gốc.mp4', src.read_bytes(), 'video/mp4')}, data={'name': 'Test'})
    assert r.status_code == 200, r.text
    p = r.json()
    pid = p['id']
    assert p['source'] == 'source.mp4' and len(p['segments']) == 2
    assert c.get(f'/admin/cover/{pid}/files/sheet_0.jpg').status_code == 200
    assert c.get(f'/admin/cover/{pid}/files/..%2Fproject.json').status_code == 404

    r = c.post(f'/admin/cover/{pid}/segments/0/write', json={'lang': 'vi'})
    assert r.json()['segments'][0]['prompt'] == 'prompt A' and r.json()['segments'][0]['image_prompt'] == 'clean frame'
    prompt, images = calls['chat'][0]
    assert len(images) == 2 and all(x.startswith('data:image/jpeg;base64,') for x in images)
    assert c.post(f'/admin/cover/{pid}/generate', json={}).status_code == 400  # segment 2 has no prompt yet
    c.patch(f'/admin/cover/{pid}/segments/1', json={'prompt': 'prompt B', 'tier': 'strong'})
    assert c.post(f'/admin/cover/{pid}/segments/1/frame', json={'t': 2.0}).status_code == 400  # outside segment
    assert c.post(f'/admin/cover/{pid}/segments/1/frame', json={'t': 7.0}).json()['segments'][1]['frame_t'] == 7.0

    r = c.post(f'/admin/cover/{pid}/generate', json={'account_id': 'a1'})
    v = calls['videos']
    assert [x.prompt for x in v] == ['prompt A', 'prompt B'] and v[0].reference_roles == ['first_frame']
    assert v[0].size == '720x1280' and v[0].reference_images[0].startswith('data:image/jpeg;base64,')
    assert r.json()['segments'][1]['attempts'][0]['status'] == 'completed'

    r = c.post(f'/admin/cover/{pid}/assemble', json={'keep_audio': True})
    assert r.status_code == 200
    for _ in range(200):
        a = c.get(f'/admin/cover/{pid}').json()['assembly']
        if a['status'] != 'running':
            break
        __import__('time').sleep(0.1)
    assert a['status'] == 'done', a
    info = vc.probe_info(FF, tmp_path / 'media' / a['filename'])
    assert (info['width'], info['height']) == (720, 1280) and abs(info['duration'] - 12) < 0.3 and info['has_audio']
    assert c.get('/admin/cover').json()[0]['id'] == pid


@needs_ff
def test_assemble_without_source_audio_trims_to_segments(tmp_path):
    media = tmp_path / 'm'
    media.mkdir()
    make_source(media / 'a.mp4')  # 12s clips trimmed to 3s + 5s
    subprocess.run([FF, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=640x360:d=2:r=24', str(media / 'b.mp4')], check=True)
    info = {'width': 1080, 'height': 1920, 'has_audio': True}
    name = vc.assemble(FF, media, media / 'a.mp4', info, [('a.mp4', 3.0), ('b.mp4', 5.0)], keep_audio=False)
    out = vc.probe_info(FF, media / name)
    assert (out['width'], out['height']) == (720, 1280) and abs(out['duration'] - 8) < 0.3 and out['has_audio']
