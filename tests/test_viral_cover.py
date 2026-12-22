import json
import math
import subprocess
import time
from array import array
from pathlib import Path
from types import SimpleNamespace

import numpy as np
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
        seg = res['segments'][i]
        assert 'bursts' in seg and all((tmp_path / f'burst_{i}_{j}.jpg').is_file() for j in range(len(seg['bursts'])))
    p = {'info': res['info'], 'cuts': res['cuts'], 'audio': res['audio'], 'segments': res['segments']}
    text = vc.cover_prompt(p, 1, 'en')
    assert 'giây 6.00–12.00' in text and '120' in text and 'tiếng Anh' in text and '===VIDEO===' in text


def make_client(tmp_path, reply='===VIDEO===\nprompt A\n===IMAGE===\nclean frame\n===NOTES===\nok'):
    app, calls, tasks = FastAPI(), {'videos': [], 'chat': []}, {}
    media = tmp_path / 'media'
    media.mkdir(exist_ok=True)

    def stream(cookies, prompt, exp, timeout, account_id=None, images=None):
        calls['chat'].append((prompt, images))
        yield reply(prompt) if callable(reply) else reply

    async def create_video(req, _=None):
        tid = f'task_{len(calls["videos"])}'
        calls['videos'].append(req)
        if req.prompt == 'FAIL':
            tasks[tid] = {'status': 'failed', 'error': 'Muse lỗi', 'result': None}
            return {'id': tid}
        make_source(media / f'{tid}.mp4')
        tasks[tid] = {'status': 'completed', 'result': {'filename': f'{tid}.mp4'}}
        return {'id': tid}

    calls['images'] = []

    def create_image_task(req, key=None, _=None):  # a finished clean frame right away
        tid = f'img_{len(calls["images"])}'
        calls['images'].append(req)
        subprocess.run([FF, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=pink:s=360x640', '-frames:v', '1',
                        str(media / f'{tid}.jpg')], check=True)
        tasks[tid] = {'status': 'completed', 'result': {'filename': f'{tid}.jpg'}}
        return SimpleNamespace(body=json.dumps({'id': tid}).encode())

    g = {'app': app, 'webauth': SimpleNamespace(require_role=lambda r: (lambda: {'role': 'owner'})),
         'store': SimpleNamespace(get_task=tasks.get, pick_account=lambda **k: {'id': 'a1', 'cookies': {}}),
         'CFG': SimpleNamespace(data_dir=str(tmp_path), media_dir=str(media), chat_timeout=60),
         'safe_chat_stream': stream, 'create_video': create_video, 'VideoRequest': lambda **k: SimpleNamespace(**k),
         'create_image_task': create_image_task, 'ImageRequest': lambda **k: SimpleNamespace(**k),
         'media_url': lambda n: '/v1/media/' + n}
    import characters
    characters.install(g)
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
def test_stems_feed_assembly_and_ocr_text_reaches_prompt(tmp_path, monkeypatch):
    import time
    import source_tools
    c, calls = make_client(tmp_path)
    src = tmp_path / 'in.mp4'
    make_source(src)
    pid = c.post('/admin/cover', files={'file': ('in.mp4', src.read_bytes(), 'video/mp4')}).json()['id']
    for i in range(2):
        c.patch(f'/admin/cover/{pid}/segments/{i}', json={'prompt': f'prompt {i}'})
    c.post(f'/admin/cover/{pid}/generate', json={})
    assert c.post(f'/admin/cover/{pid}/assemble', json={'keep_audio': True, 'audio': 'music'}).status_code == 400  # not split yet

    def fake_split(ff, path, out_dir, model_dir):  # the real model is a 67 MB download; its maths is covered below
        for name, hz in (('music', 440), ('vocals', 220)):
            subprocess.run([ff, '-v', 'error', '-y', '-f', 'lavfi', '-i', f'sine=f={hz}:d=12', str(Path(out_dir) / f'stem_{name}.wav')], check=True)
        return {'music': 'stem_music.wav', 'vocals': 'stem_vocals.wav', 'level_db': {'mix': -20, 'music': -20, 'vocals': -50}}
    monkeypatch.setattr(source_tools, 'have_stems', lambda: True)
    monkeypatch.setattr(source_tools, 'split_audio', fake_split)
    c.post(f'/admin/cover/{pid}/stems')
    for _ in range(100):
        st = c.get(f'/admin/cover/{pid}').json()['stems']
        if st['status'] != 'running':
            break
        time.sleep(0.1)
    assert st['status'] == 'done' and c.get(f'/admin/cover/{pid}/files/stem_music.wav').status_code == 200
    c.post(f'/admin/cover/{pid}/assemble', json={'keep_audio': True, 'audio': 'music'})
    for _ in range(200):
        a = c.get(f'/admin/cover/{pid}').json()['assembly']
        if a['status'] != 'running':
            break
        time.sleep(0.1)
    assert a['status'] == 'done', a
    out = tmp_path / 'media' / a['filename']
    pcm = subprocess.run([FF, '-v', 'error', '-i', str(out), '-t', '2', '-ac', '1', '-ar', '8000', '-f', 's16le', '-'],
                         capture_output=True).stdout
    x = np.frombuffer(pcm, np.int16).astype(float)
    peak = np.argmax(np.abs(np.fft.rfft(x))) * 8000 / len(x)
    assert abs(peak - 440) < 5  # the music stem, not the source clicks at 880 Hz

    p = c.get(f'/admin/cover/{pid}').json()
    p['segments'][0]['text'] = [{'text': 'Follow @shop', 'band': 'top', 'box': [0.1, 0.05, 0.5, 0.03], 'conf': 0.99}]
    assert '"Follow @shop" ở trên khung' in vc.cover_prompt(p, 0, 'vi')
    p['segments'][0]['text'] = []
    assert 'không thấy chữ' in vc.cover_prompt(p, 0, 'vi')


@needs_ff
def test_look_sends_one_timestamped_sheet(tmp_path):
    c, calls = make_client(tmp_path, reply='5.133')
    src = tmp_path / 'in.mp4'
    make_source(src)
    pid = c.post('/admin/cover', files={'file': ('in.mp4', src.read_bytes(), 'video/mp4')}).json()['id']
    assert c.post(f'/admin/cover/{pid}/look', json={'question': 'q', 'start': 0, 'end': 3, 'fps': 30}).status_code == 400  # 90 tiles
    r = c.post(f'/admin/cover/{pid}/look', json={'question': 'Ô nào?', 'start': 4.8, 'end': 5.34, 'fps': 24}).json()
    assert r['reply'] == '5.133' and r['tiles'] == 13
    prompt, images = calls['chat'][-1]
    assert prompt == 'Ô nào?' and len(images) == 1 and (tmp_path / 'cover' / pid / r['sheet']).stat().st_size > 10000


def test_parse_relook_windows():
    got = vc.parse_relook('===XEM===\n4,5 - 5.5: tay\n1-9: cả đoạn\n5.0-5.2: trùng', 6)
    assert got == [(4.5, 5.5), (2.5, 4.5)]  # 1–6 clamped to the segment, then its middle 2s; 5.0–5.2 overlaps
    assert vc.parse_relook('===VIDEO===\nprompt\n===XEM===\n1-2', 6) == []  # it wrote the prompt anyway
    assert vc.parse_relook('===VIDEO===\nprompt', 6) == []


@needs_ff
def test_write_relook_round_sends_dense_sheets(tmp_path):
    def reply(prompt):
        if 'Bảng xem lại bạn đã xin' in prompt:
            return '===VIDEO===\nprompt B\n===IMAGE===\n\n===NOTES===\nô 0.75: tay ra khỏi khung'
        return '===XEM===\n0.5-1.5: tay đi đâu'
    c, calls = make_client(tmp_path, reply)
    src = tmp_path / 'in.mp4'
    make_source(src)
    pid = c.post('/admin/cover', files={'file': ('in.mp4', src.read_bytes(), 'video/mp4')}).json()['id']
    seg = c.post(f'/admin/cover/{pid}/segments/0/write', json={}).json()['segments'][0]
    assert seg['prompt'] == 'prompt B' and seg['relook'] == [{'start': 0.5, 'end': 1.5}]
    assert 'Muse xin xem lại giây 0.50–1.50 ở 24 khung/giây' in seg['warnings']
    (p1, im1), (p2, im2) = calls['chat'][-2:]
    assert '===XEM===' in p1 and len(im2) == len(im1) + 1 and f'Ảnh {len(im2)}: giây 0.50–1.50' in p2
    assert (tmp_path / 'cover' / pid / 'relook_0_0.jpg').stat().st_size > 10000


def test_separation_stft_round_trip():
    import source_tools as st
    rng = np.random.default_rng(0)
    x = rng.standard_normal((2, st.CHUNK)).astype(np.float32) * 0.1
    # a pass-through "model" keeps every bin: only the bins above DIM_F (top ~0.1% of the band) are lost
    y = st._istft(st._stft(x))
    assert y.shape == x.shape and np.abs(y - x)[:, st.N_FFT:-st.N_FFT].max() < 0.05


@pytest.mark.skipif(not __import__('source_tools').have_ocr(), reason='rapidocr not installed')
def test_frame_text_reads_overlay(tmp_path):
    import cv2
    import source_tools
    img = np.full((1280, 720, 3), 90, np.uint8)
    cv2.putText(img, 'SALE 50 OFF', (60, 1100), cv2.FONT_HERSHEY_SIMPLEX, 2.5, (255, 255, 255), 6)
    cv2.imwrite(str(tmp_path / 'f.jpg'), img)
    got = source_tools.frame_text(tmp_path / 'f.jpg')
    assert got and 'SALE' in got[0]['text'] and got[0]['band'] == 'bottom'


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


def make_long(path):
    """One 15s shot: split evenly into 2 segments, the second continues the first."""
    subprocess.run([FF, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=360x640:d=15:r=30',
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(path)], check=True)


def long_project(tmp_path, prompts=('prompt A', 'prompt B')):
    c, calls = make_client(tmp_path)
    src = tmp_path / 'long.mp4'
    make_long(src)
    pid = c.post('/admin/cover', files={'file': ('long.mp4', src.read_bytes(), 'video/mp4')}).json()['id']
    for i, text in enumerate(prompts):
        c.patch(f'/admin/cover/{pid}/segments/{i}', json={'prompt': text})
    return c, calls, pid


def wait_for(c, pid, cond):
    for _ in range(150):
        p = c.get(f'/admin/cover/{pid}').json()
        if cond(p):
            return p
        __import__('time').sleep(0.1)
    raise AssertionError(p)


@needs_ff
def test_continuing_segment_starts_from_previous_take_cut_frame(tmp_path):
    c, calls, pid = long_project(tmp_path)
    p = c.get(f'/admin/cover/{pid}').json()
    assert [s['continues'] for s in p['segments']] == [False, True]
    c.post(f'/admin/cover/{pid}/generate', json={})
    p = wait_for(c, pid, lambda p: p['segments'][1]['attempts'])
    s1 = p['segments'][1]
    assert s1['attempts'][0]['frame'] == 'chain' and not s1.get('waiting_chain') and not s1.get('chain_error')
    chain = tmp_path / 'cover' / pid / 'chain_1.jpg'
    assert calls['videos'][1].reference_images[0] == vc_data_url(chain)
    assert chain.read_bytes() != (tmp_path / 'cover' / pid / 'first_1.jpg').read_bytes()
    # previous take already exists: regenerating only segment 2 chains right away from that take
    c.post(f'/admin/cover/{pid}/generate', json={'indexes': [1]})
    assert c.get(f'/admin/cover/{pid}').json()['segments'][1]['attempts'][1]['frame'] == 'chain'


def vc_data_url(path):
    import base64
    return 'data:image/jpeg;base64,' + base64.b64encode(path.read_bytes()).decode()


@needs_ff
def test_chain_needs_previous_take_unless_turned_off(tmp_path):
    c, calls, pid = long_project(tmp_path)
    r = c.post(f'/admin/cover/{pid}/generate', json={'indexes': [1]})
    assert r.status_code == 400 and 'nối khung' in r.json()['detail']
    c.patch(f'/admin/cover/{pid}/segments/1', json={'chain': False})
    p = c.post(f'/admin/cover/{pid}/generate', json={'indexes': [1]}).json()
    assert p['segments'][1]['attempts'][0]['frame'] == 'source'


@needs_ff
def test_chain_after_failed_previous_take_reports_error(tmp_path):
    c, calls, pid = long_project(tmp_path, ('FAIL', 'prompt B'))
    c.post(f'/admin/cover/{pid}/generate', json={})
    p = wait_for(c, pid, lambda p: p['segments'][1].get('chain_error'))
    assert not p['segments'][1]['attempts'] and len(calls['videos']) == 1


@needs_ff
def test_chain_never_falls_back_to_an_older_previous_take(tmp_path):
    c, calls, pid = long_project(tmp_path)
    c.post(f'/admin/cover/{pid}/generate', json={})
    wait_for(c, pid, lambda p: p['segments'][1]['attempts'])
    c.patch(f'/admin/cover/{pid}/segments/0', json={'prompt': 'FAIL'})  # old segment-1 take stays "completed"
    c.post(f'/admin/cover/{pid}/generate', json={})
    p = wait_for(c, pid, lambda p: p['segments'][1].get('chain_error'))
    assert len(p['segments'][1]['attempts']) == 1 and len(calls['videos']) == 3


PNG = 'data:image/png;base64,' + __import__('base64').b64encode(b'\x89PNG\r\n\x1a\n' + b'0' * 64).decode()


@needs_ff
def test_product_library_and_cover_cast_references(tmp_path):
    import characters
    from fastapi import FastAPI
    app, calls, tasks, images = FastAPI(), {'videos': [], 'chat': []}, {}, []
    media = tmp_path / 'media'
    media.mkdir()

    def stream(cookies, prompt, exp, timeout, account_id=None, images=None):
        calls['chat'].append((prompt, images))
        yield '===VIDEO===\nngười giống Ảnh 2 cầm chai giống Ảnh 4\n===IMAGE===\nnew frame\n===NOTES===\n'

    async def create_video(req, _=None):
        calls['videos'].append(req)
        tasks['t0'] = {'status': 'queued', 'result': None}
        return {'id': 't0'}

    def create_image_task(req, key=None, _=None):
        images.append(req)
        return SimpleNamespace(body=json.dumps({'id': 'img_1'}).encode())

    g = {'app': app, 'webauth': SimpleNamespace(require_role=lambda r: (lambda: {'role': 'owner'})),
         'store': SimpleNamespace(get_task=tasks.get, pick_account=lambda **k: {'id': 'a1', 'cookies': {}}),
         'CFG': SimpleNamespace(data_dir=str(tmp_path), media_dir=str(media), chat_timeout=60),
         'safe_chat_stream': stream, 'create_video': create_video, 'VideoRequest': lambda **k: SimpleNamespace(**k),
         'create_image_task': create_image_task, 'ImageRequest': lambda **k: SimpleNamespace(**k),
         'media_url': lambda n: '/v1/media/' + n}
    characters.install(g)
    vc.install(g)
    c = TestClient(app)

    # product library: up to 4 images, own routes and messages
    assert c.post('/admin/products', json={'name': 'Serum', 'images': [PNG] * 5}).status_code == 422
    prod = c.post('/admin/products', json={'name': 'Serum', 'look': 'chai thuỷ tinh xanh, nhãn trắng "AQUA"', 'images': [PNG]}).json()
    assert prod['id'].startswith('prod_') and c.get(prod['image_urls'][0]).status_code == 200
    r = c.post('/admin/products', json={'name': 'serum'})
    assert r.status_code == 409 and 'sản phẩm' in r.json()['detail']
    char = c.post('/admin/characters', json={'name': 'Lan', 'look': 'tóc ngắn', 'images': [PNG, PNG]}).json()

    src = tmp_path / 'in.mp4'
    make_source(src)
    pid = c.post('/admin/cover', files={'file': ('in.mp4', src.read_bytes(), 'video/mp4')}).json()['id']
    assert c.patch(f'/admin/cover/{pid}/cast', json={'characters': ['char_nope']}).status_code == 404
    p = c.patch(f'/admin/cover/{pid}/cast', json={'characters': [char['id']], 'product': prod['id']}).json()
    assert [(x['name'], x['images']) for x in p['cast_lines']] == [('Lan', [2, 3]), ('Serum', [4])]

    c.post(f'/admin/cover/{pid}/segments/0/write', json={})
    prompt, sent = calls['chat'][0]
    assert len(sent) == 5 and sent[2] == PNG  # sheet, grid, then 2 character + 1 product images
    assert 'Nhân vật Lan — Ảnh 2, 3 khi tạo video (là Ảnh 3, 4 trong tin nhắn này)' in prompt and 'AQUA' in prompt

    c.post(f'/admin/cover/{pid}/segments/0/clean')
    assert images[0].reference_roles == ['scene', 'character', 'character', 'reference']
    # the person in the layout frame must be swapped out, in the image prompt's language (English here)
    assert 'Do NOT keep the person' in images[0].extra and 'Lan (Image 2–3): tóc ngắn' in images[0].extra
    assert 'Serum (Image 4)' in images[0].extra
    assert c.get(f'/admin/cover/{pid}').json()['segments'][0]['clean']['cast'] == ['Lan', 'Serum']

    p = c.post(f'/admin/cover/{pid}/generate', json={'indexes': [0]}).json()
    v = calls['videos'][0]
    assert v.reference_roles == ['first_frame', 'character', 'character', 'reference'] and v.reference_images[1] == PNG
    assert p['segments'][0]['attempts'][0]['cast'] == ['Lan', 'Serum']

    # changing the cast after writing: the old prompt still describes the old product, so generating is refused
    p = c.patch(f'/admin/cover/{pid}/cast', json={'characters': [char['id']]}).json()
    assert p['segments'][0]['cast_stale'] is True
    r = c.post(f'/admin/cover/{pid}/generate', json={'indexes': [0]})
    assert r.status_code == 409 and 'trước khi đổi nhân vật/sản phẩm' in r.json()['detail']
    assert c.post(f'/admin/cover/{pid}/segments/0/write', json={}).json()['segments'][0]['cast_stale'] is False
    c.patch(f'/admin/cover/{pid}/cast', json={'characters': [char['id']], 'product': prod['id']})

    c.delete(f'/admin/products/{prod["id"]}')  # deleted library item is skipped, not an error
    assert [x['name'] for x in c.get(f'/admin/cover/{pid}').json()['cast_lines']] == ['Lan']


@needs_ff
def test_clip_check_flags_black_freeze_short_and_jump(tmp_path):
    bad, good = tmp_path / 'bad.mp4', tmp_path / 'good.mp4'
    subprocess.run([FF, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=black:s=720x1280:d=1:r=24',
                    '-f', 'lavfi', '-i', 'color=red:s=720x1280:d=3:r=24', '-f', 'lavfi', '-i', 'testsrc2=s=720x1280:d=2:r=24',
                    '-filter_complex', '[0][1][2]concat=n=3:v=1', '-pix_fmt', 'yuv420p', str(bad)], check=True)
    subprocess.run([FF, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=720x1280:d=10:r=24', '-pix_fmt', 'yuv420p',
                    str(good)], check=True)
    rep = vc.check_clip(FF, bad, 8.0, (720, 1280))
    assert not rep['ok'] and (rep['black'], rep['freeze'], rep['duration']) == (1.0, 3.0, 6.0)
    assert any('ngắn hơn' in x for x in rep['issues']) and any('màn đen' in x for x in rep['issues'])
    assert any('đứng hình' in x for x in rep['issues'])

    same, other = tmp_path / 'same.jpg', tmp_path / 'other.jpg'
    subprocess.run([FF, '-v', 'error', '-y', '-i', str(good), '-frames:v', '1', str(same)], check=True)
    subprocess.run([FF, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'smptebars=s=720x1280', '-frames:v', '1', str(other)], check=True)
    assert vc.check_clip(FF, good, 9.94, (720, 1280), same, chained=True)['ok']
    jump = vc.check_clip(FF, good, 9.94, (720, 1280), other, chained=True)
    assert jump['start_match'] < vc.CHAIN_MATCH and any('chỗ nối' in x for x in jump['issues'])
    assert vc.check_clip(FF, good, 9.94, (720, 1280), other)['ok']  # a fresh start frame may differ: no jump to show
    assert 'sai tỉ lệ' in vc.check_clip(FF, good, 9.94, (1280, 720))['issues'][0]


@needs_ff
def test_retry_cap_budget_and_take_checks(tmp_path):
    c, calls = make_client(tmp_path)
    src = tmp_path / 'in.mp4'
    make_source(src)
    pid = c.post('/admin/cover', files={'file': ('in.mp4', src.read_bytes(), 'video/mp4')}).json()['id']
    for i in range(2):
        c.post(f'/admin/cover/{pid}/segments/{i}/write', json={})
    p = c.patch(f'/admin/cover/{pid}/limits', json={'max_attempts': 1, 'budget': 3}).json()
    assert p['limits'] == {'max_attempts': 1, 'budget': 3} and p['used'] == 0

    assert c.post(f'/admin/cover/{pid}/generate', json={'indexes': [0]}).json()['used'] == 1
    r = c.post(f'/admin/cover/{pid}/generate', json={'indexes': [0]})
    assert r.status_code == 400 and 'giới hạn 1' in r.json()['detail'] and len(calls['videos']) == 1
    c.post(f'/admin/cover/{pid}/generate', json={'indexes': [1]})
    c.patch(f'/admin/cover/{pid}/limits', json={'max_attempts': 5, 'budget': 3})
    r = c.post(f'/admin/cover/{pid}/generate', json={})  # 2 more would make 4 > 3
    assert r.status_code == 400 and 'Hết ngân sách' in r.json()['detail'] and len(calls['videos']) == 2

    a = c.get(f'/admin/cover/{pid}').json()['segments'][0]['attempts'][0]
    assert abs(a['check']['duration'] - 12) < 0.2 and any('độ phân giải thấp' in x for x in a['check']['issues'])
    assert a['check']['start_match'] > 0.9  # take starts like the source first frame (same test pattern)


@needs_ff
def test_source_preview_is_h264_at_output_size(tmp_path):
    c, _ = make_client(tmp_path)
    src = tmp_path / 'in.mp4'
    make_source(src)
    pid = c.post('/admin/cover', files={'file': ('in.mp4', src.read_bytes(), 'video/mp4')}).json()['id']
    r = c.get(f'/admin/cover/{pid}/preview.mp4')
    assert r.status_code == 200 and r.headers['content-type'] == 'video/mp4'
    out = tmp_path / 'cover' / pid / 'preview.mp4'
    info = vc.probe_info(FF, out)
    assert (info['video_codec'], info['width'], info['height'], info['has_audio']) == ('h264', 720, 1280, True)
    stamp = out.stat().st_mtime_ns
    assert c.get(f'/admin/cover/{pid}/preview.mp4').status_code == 200 and out.stat().st_mtime_ns == stamp  # made once
    assert c.get('/admin/cover/abcdef123456/preview.mp4').status_code == 404


def series(flow, pose=None, faces=None, hands=None, pan=None):
    n = len(flow)
    return {'fps': 8, 'flow': flow, 'pan': pan or [[0.0, 0.0]] * n, 'pose': pose or [None] * n,
            'faces': faces or [1] * n, 'hands': hands or [0] * n}


def test_motion_compare_flags_timing_pose_faces_hands_camera():
    import motion_track as mt
    # same joints moved and scaled: same shape, different place
    base = [[0.5 + 0.1 * (j % 3), 0.3 + 0.05 * j, 0.9] for j in range(13)]
    moved = [[0.2 + (x - 0.5) * 0.5, 0.2 + (y - 0.3) * 0.5, v] for x, y, v in base]
    shape, place = mt.pose_gap(base, moved)
    assert shape < 0.01 and place > 0.2
    other = [[x, 1 - y, v] for x, y, v in base]  # upside down
    assert mt.pose_gap(base, other)[0] > 1

    early = [0.0] + [0.05] * 16 + [0.001] * 16   # moves in the first 2s
    late = [0.0] + [0.001] * 16 + [0.05] * 16    # same motion, 2s late
    r = mt.compare(series(early), series(late))
    assert r['summary']['motion_corr'] < 0 and any('nhịp chuyển động' in x for x in r['issues'])
    assert mt.compare(series(early), series(early))['ok']
    bit_late = [0.0] + [0.001] * 3 + early[1:-3]  # same motion 0.375s late: within MAX_LAG
    r = mt.compare(series(early), series(bit_late))
    assert r['summary']['motion_corr'] > 0.9 and r['summary']['motion_lag'] == 0.38 and r['ok']
    no_shoulder = [[x, y, 0.1 if j in (1, 2) else v] for j, (x, y, v) in enumerate(base)]
    assert mt.pose_gap(base, no_shoulder) is None  # hands over the lens: no shoulder width, no reading
    ghost_hips = [[x, 0.1 if j >= 7 else y, v] for j, (x, y, v) in enumerate(base)]  # "visible" hips above the shoulders
    assert mt.pose_gap(base, ghost_hips)[0] == 0  # dropped from both sides, the upper body still matches
    assert mt.compare(series(early, hands=[2] * 33), series(early, hands=[2] * 33))['summary']['hands_closeup']

    n = 33
    lost = [1] * 8 + [0] * 8 + [1] * 17          # face gone 1.0–2.0s
    r = mt.compare(series([0.001] * n), series([0.001] * n, faces=lost, hands=[2] * n,
                                               pan=[[0.05, 0.0]] * n, pose=[moved] * n))
    text = ' | '.join(r['issues'])
    assert 'mất mặt ở 1.0–2.0s' in text and 'số bàn tay khác gốc' in text and 'máy tự di chuyển' in text
    assert 'không thấy người' not in text  # source had no pose either
    assert len(r['series']['t']) == n and r['series']['t'][8] == 1.0


def have_mediapipe():
    try:
        import cv2, mediapipe  # noqa: F401
        return True
    except ImportError:
        return False


def copy_models(tmp_path, request):
    """MediaPipe models live in pytest's cache so they download once per machine."""
    import shutil
    import motion_track as mt
    try:
        cached = mt.ensure_models(request.config.cache.mkdir('mediapipe_models'))
    except Exception as exc:
        pytest.skip(f'cannot fetch MediaPipe models: {exc}')
    (tmp_path / 'models').mkdir()
    for f in cached.values():
        shutil.copy(f, tmp_path / 'models' / f.name)


@needs_ff
@pytest.mark.skipif(not have_mediapipe(), reason='mediapipe not installed')
def test_track_endpoint_runs_in_background(tmp_path, request):
    import time
    copy_models(tmp_path, request)
    c, _ = make_client(tmp_path)
    src = tmp_path / 'in.mp4'
    make_source(src)
    pid = c.post('/admin/cover', files={'file': ('in.mp4', src.read_bytes(), 'video/mp4')}).json()['id']
    assert c.post(f'/admin/cover/{pid}/segments/0/track', json={}).status_code == 400  # no take yet
    c.post(f'/admin/cover/{pid}/segments/0/write', json={})
    c.post(f'/admin/cover/{pid}/generate', json={'indexes': [0]})
    assert c.post(f'/admin/cover/{pid}/segments/0/track', json={}).status_code == 200
    for _ in range(120):
        tr = c.get(f'/admin/cover/{pid}').json()['segments'][0]['attempts'][0]['track']
        if tr['status'] != 'running':
            break
        time.sleep(0.5)
    assert tr['status'] == 'done', tr
    assert len(tr['series']['t']) == 48 and 'motion_corr' in tr['summary']  # 6s segment at 8 samples/s
    assert (tmp_path / 'cover' / pid / 'track_src_0.json').is_file()


def test_score_take_and_judge_parsing():
    review = vc.parse_judge('ok\n===SCORES===\nnhan_dang: 6/10\nchuyen_dong: 7,5/10\nbo_cuc: 8\nloi_hinh: 4/10\n'
                            'tong: 5/10\n===ISSUES===\n- 2.5s: tay phải thừa ngón\n* 4s: mặt đổi\n')
    assert review['scores'] == {'nhan_dang': 6, 'chuyen_dong': 7.5, 'bo_cuc': 8, 'loi_hinh': 4, 'tong': 5}
    assert review['issues'] == ['2.5s: tay phải thừa ngón', '4s: mặt đổi']
    with pytest.raises(ValueError):
        vc.parse_judge('===SCORES===\nnhan_dang: 6\n===ISSUES===\n- x')

    assert vc.score_take()['score'] == 100
    check = {'issues': ['ngắn hơn đoạn gốc (5.00s < 6.00s), bản ghép sẽ hụt', 'có 1.0s màn đen']}
    track = {'status': 'done', 'issues': ['mất mặt ở 1.0–2.0s'],
             'summary': {'motion_corr': 0.1, 'pose_mean': 0.85}}
    s = vc.score_take(check, track)
    assert [p['delta'] for p in s['parts']] == [-25, -20, -20, -15, -15] and s['score'] == s['auto'] == 5
    closeup = {'status': 'done', 'summary': {'motion_corr': 0.9, 'hands_closeup': True},
               'issues': ['số bàn tay khác gốc ở 1.0–2.0s', 'người lệch vị trí trong khung 20% khung hình', 'mất mặt ở 1.0–2.0s']}
    assert [p['delta'] for p in vc.score_take(None, closeup)['parts']] == [-15]  # hands over the lens: count/place are noise
    s = vc.score_take({'issues': ['độ phân giải thấp (360×640)']}, None, review)
    assert (s['auto'], s['judge'], s['score'], s['motion']) == (90, 5, 50, False)  # no tracking: capped at Muse's mark
    good = {'status': 'done', 'issues': [], 'summary': {'motion_corr': 0.9, 'pose_mean': 0.1}}
    s = vc.score_take({'issues': ['độ phân giải thấp (360×640)']}, good, review)
    assert (s['auto'], s['score'], s['motion']) == (90, 70, True)  # with tracking Muse's mark weighs half


@needs_ff
def test_autofix_loop_revises_until_target_then_respects_limits(tmp_path):
    import time
    marks = iter(['3', '9', '8'])

    def reply(prompt):
        if 'người duyệt chất lượng' in prompt:
            return f'===SCORES===\ntong: {next(marks)}/10\n===ISSUES===\n- 1.0s: tay trái biến mất'
        if 'kỹ sư prompt' in prompt:
            return '===VIDEO===\nprompt B\n===CHANGES===\nthêm mỏ neo tay trái'
        return '===VIDEO===\nprompt A\n===IMAGE===\nclean frame\n===NOTES===\nok'

    c, calls = make_client(tmp_path, reply)
    src = tmp_path / 'in.mp4'
    make_source(src)
    pid = c.post('/admin/cover', files={'file': ('in.mp4', src.read_bytes(), 'video/mp4')}).json()['id']
    c.post(f'/admin/cover/{pid}/segments/0/write', json={})

    def run(**body):
        r = c.post(f'/admin/cover/{pid}/segments/0/autofix', json={'track': False, **body})
        assert r.status_code == 200, r.text
        for _ in range(240):
            seg = c.get(f'/admin/cover/{pid}').json()['segments'][0]
            if seg['autofix']['status'] != 'running':
                return seg
            time.sleep(0.25)
        raise AssertionError('autofix did not finish')

    seg = run(target=70, rounds=3)
    af = seg['autofix']
    # test clips: auto 70 (low-res -10, frozen colour bars -20), no tracking so capped at Muse's mark;
    # take 1 + Muse 3/10 -> 30, prompt revised; take 2 + Muse 9/10 -> 70 -> stop
    assert af['status'] == 'done' and 'Đạt 70' in af['message'], af
    assert [(x['round'], x['score']) for x in af['log']] == [(1, 30), (2, 70)]
    assert len(calls['videos']) == 2 and calls['videos'][1].prompt == 'prompt B' and seg['prompt'] == 'prompt B'
    assert seg['chosen'] == seg['attempts'][1]['task_id'] and af['best'] == 70
    assert seg['attempts'][0]['score']['review']['issues'] == ['1.0s: tay trái biến mất']

    c.patch(f'/admin/cover/{pid}/limits', json={'max_attempts': 2, 'budget': 40})
    af = run(target=100, rounds=3)['autofix']  # best take (70) is below 100, but no take left
    assert af['log'][0] == {'round': 0, 'task_id': seg['attempts'][1]['task_id'], 'score': 70}
    assert 'giới hạn 2' in af['message'] and len(calls['videos']) == 2


def test_overlay_ass_styles_positions_and_escaping():
    ass = vc.overlay_ass([
        {'text': 'Mua {ngay}' + '\\' + 'x\nđi', 'start': 5.5, 'end': 8, 'style': 'cta'},  # braces/backslash dropped
        {'text': 'Tiêu đề', 'start': 0, 'end': 2.25, 'position': 'top', 'style': 'title'},
        {'text': '   ', 'start': 0, 'end': 1},          # empty: skipped
        {'text': 'ngược', 'start': 3, 'end': 2},         # ends before it starts: skipped
    ], 1080, 1920)
    assert 'PlayResX: 1080' in ass and 'PlayResY: 1920' in ass
    assert 'Style: cta,Arial,96,&H00000000,&H00000000,&H0000D7FF,&H0000D7FF,-1' in ass  # black text on a yellow box
    events = [l for l in ass.splitlines() if l.startswith('Dialogue')]
    assert events == [r'Dialogue: 0,0:00:05.50,0:00:08.00,cta,,0,0,0,,{\fad(150,150)}Mua ngayx\Nđi',
                      r'Dialogue: 0,0:00:00.00,0:00:02.25,title,,0,0,0,,{\an8\fad(150,150)}Tiêu đề']


@needs_ff
def test_assemble_with_texts_voice_and_1080(tmp_path):
    c, _ = make_client(tmp_path)
    src = tmp_path / 'in.mp4'
    make_source(src)
    pid = c.post('/admin/cover', files={'file': ('in.mp4', src.read_bytes(), 'video/mp4')}).json()['id']
    for i in range(2):
        c.post(f'/admin/cover/{pid}/segments/{i}/write', json={})
    c.post(f'/admin/cover/{pid}/generate', json={})

    bad = c.post(f'/admin/cover/{pid}/voice', files={'file': ('v.txt', b'hi', 'text/plain')})
    assert bad.status_code == 400
    bad = c.post(f'/admin/cover/{pid}/voice', files={'file': ('v.mp3', b'not audio', 'audio/mpeg')})
    assert bad.status_code == 400 and not list((tmp_path / 'cover' / pid).glob('voice*'))
    assert c.post(f'/admin/cover/{pid}/assemble', json={'voice': {}}).status_code == 400  # nothing uploaded

    voice = tmp_path / 'voice.wav'  # 2s voice, shorter than the 12s cover: must not stall the ducking filter
    subprocess.run([FF, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'sine=f=900:d=2', str(voice)], check=True)
    p = c.post(f'/admin/cover/{pid}/voice', files={'file': ('Giọng đọc.wav', voice.read_bytes(), 'audio/wav')}).json()
    assert p['voice'] == {'file': 'voice.wav', 'name': 'Giọng đọc.wav', 'duration': 2.0}

    body = {'size': '1080', 'texts': [{'text': 'Mua ngay', 'start': 9, 'end': 12, 'style': 'cta'}],
            'voice': {'offset': 1.5, 'volume': 1.2, 'duck': True}}
    assert c.post(f'/admin/cover/{pid}/assemble', json=body).status_code == 200
    for _ in range(120):
        p = c.get(f'/admin/cover/{pid}').json()
        if p['assembly']['status'] != 'running':
            break
        time.sleep(0.25)
    assert p['assembly']['status'] == 'done', p['assembly']
    info = vc.probe_info(FF, tmp_path / 'media' / p['assembly']['filename'])
    assert (info['width'], info['height'], info['has_audio']) == (1080, 1920, True) and abs(info['duration'] - 12) < 0.2
    assert p['finish']['texts'][0]['text'] == 'Mua ngay' and p['finish']['voice']['offset'] == 1.5

    assert c.delete(f'/admin/cover/{pid}/voice').json()['voice'] is None
    assert not list((tmp_path / 'cover' / pid).glob('voice*'))


@needs_ff
def test_variants_assist_mode_and_batch_run(tmp_path):
    import os

    def reply(prompt):
        if 'người duyệt chất lượng' in prompt:
            return '===SCORES===\ntong: 9/10\n===ISSUES===\n- không có'
        return '===VIDEO===\nprompt A\n===IMAGE===\nclean frame\n===NOTES===\nok'

    c, calls = make_client(tmp_path, reply)
    char = c.post('/admin/characters', json={'name': 'Lan', 'look': 'tóc ngắn', 'images': [PNG]}).json()
    src = tmp_path / 'in.mp4'
    make_source(src)
    pid = c.post('/admin/cover', files={'file': ('in.mp4', src.read_bytes(), 'video/mp4')}, data={'name': 'Mẫu'}).json()['id']

    assert c.post(f'/admin/cover/{pid}/variants', json={'variants': [{'name': 'x', 'characters': ['char_nope']}]}).status_code == 404
    r = c.post(f'/admin/cover/{pid}/variants', json={'variants': [
        {'name': 'Lan EN', 'characters': [char['id']], 'lang': 'en'}, {'name': 'Gốc VI'}]}).json()
    a, b = r['created']
    assert [(v['name'], v['cast'], v['lang']) for v in r['project']['variant_rows']] == [
        ('Mẫu · Lan EN', ['Lan'], 'en'), ('Mẫu · Gốc VI', [], 'vi')]
    va = c.get(f'/admin/cover/{a}').json()
    assert va['parent'] == pid and all(s['prompt'] == '' and s['attempts'] == [] for s in va['segments'])
    assert os.stat(tmp_path / 'cover' / a / 'source.mp4').st_nlink >= 2  # hard link, not a 2nd copy
    assert (tmp_path / 'cover' / a / 'sheet_1.jpg').is_file()

    def wait(p_id, until):
        for _ in range(400):
            p = c.get(f'/admin/cover/{p_id}').json()
            if (p.get('auto') or {}).get('status') in until:
                return p
            time.sleep(0.25)
        raise AssertionError(p.get('auto'))

    opts = {'track': False, 'target': 70, 'rounds': 2}  # untracked takes: auto 70, capped at Muse's 9/10
    assert c.post(f'/admin/cover/{a}/auto', json={**opts, 'mode': 'assist'}).status_code == 200
    p = wait(a, ('waiting', 'error'))
    assert p['auto']['status'] == 'waiting', p['auto']
    assert [s['prompt'] for s in p['segments']] == ['prompt A', 'prompt A'] and calls['videos'] == []
    assert all(s['use_clean'] for s in p['segments']) and len(calls['images']) == 2  # new cast: clean frame per scene
    assert 'tiếng Anh' in calls['chat'][0][0]  # the variant's language

    assert c.post(f'/admin/cover/{a}/auto/continue').status_code == 200
    p = wait(a, ('done', 'error', 'stopped'))
    assert p['auto']['status'] == 'done' and p['assembly']['status'] == 'done', (p['auto'].get('error'), p['auto'].get('log'))
    assert [v.reference_roles[0] for v in calls['videos']] == ['first_frame', 'first_frame'] and len(calls['videos']) == 2
    assert all(s['chosen'] for s in p['segments'])

    # batch: A is already good (re-scored, no new take), B gets prompts, takes and its assembly
    assert c.post(f'/admin/cover/{pid}/variants/run', json={**opts, 'clean': False}).status_code == 200
    for v in (a, b):
        p = wait(v, ('done', 'error', 'stopped'))
        assert p['auto']['status'] == 'done' and p['assembly']['status'] == 'done', (v, p['auto'])
    assert len(calls['videos']) == 4
    rows = c.get(f'/admin/cover/{pid}').json()['variant_rows']
    assert [r['auto']['status'] for r in rows] == ['done', 'done']


@needs_ff
@pytest.mark.skipif(not have_mediapipe(), reason='mediapipe not installed')
def test_end_to_end_auto_cover_with_tracking_texts_and_restart(tmp_path, request):
    """Upload -> automatic run (prompts, takes, check, real MediaPipe/flow tracking, Muse judge, assembly)
    -> re-assemble at 1080 with a CTA -> restart keeps the finished project. Only Muse is faked."""
    copy_models(tmp_path, request)

    def reply(prompt):
        if 'người duyệt chất lượng' in prompt:
            return ('===SCORES===\nnhan_dang: 8/10\nchuyen_dong: 8/10\nbo_cuc: 8/10\nloi_hinh: 8/10\ntong: 8/10\n'
                    '===ISSUES===\n- không có')
        return '===VIDEO===\nprompt A\n===IMAGE===\nclean frame\n===NOTES===\nok'

    c, calls = make_client(tmp_path, reply)
    src = tmp_path / 'in.mp4'
    make_source(src)
    pid = c.post('/admin/cover', files={'file': ('in.mp4', src.read_bytes(), 'video/mp4')}, data={'name': 'E2E'}).json()['id']
    r = c.post(f'/admin/cover/{pid}/auto', json={'mode': 'auto', 'target': 1, 'rounds': 1, 'judge': True, 'track': True})
    assert r.status_code == 200, r.text
    for _ in range(480):
        p = c.get(f'/admin/cover/{pid}').json()
        if (p.get('auto') or {}).get('status') not in (None, 'running'):
            break
        time.sleep(0.25)
    assert p['auto']['status'] == 'done', p['auto']
    assert len(calls['videos']) == 2 and p['used'] == 2
    for seg in p['segments']:
        take = next(a for a in seg['attempts'] if a['task_id'] == seg['chosen'])
        assert take['status'] == 'completed' and take['check']['issues'] is not None
        assert take['track']['status'] == 'done' and 'motion_corr' in take['track']['summary']
        assert take['score']['judge'] == 8 and 0 <= take['score']['score'] <= 100
    a = p['assembly']
    assert a['status'] == 'done', a
    info = vc.probe_info(FF, tmp_path / 'media' / a['filename'])
    assert (info['width'], info['height'], info['has_audio']) == (720, 1280, True) and abs(info['duration'] - 12) < 0.3

    body = {'size': '1080', 'keep_audio': True, 'texts': [{'text': 'Mua ngay', 'start': 9, 'end': 12, 'style': 'cta'}]}
    assert c.post(f'/admin/cover/{pid}/assemble', json=body).status_code == 200
    p = wait_for(c, pid, lambda x: x['assembly']['status'] != 'running')
    assert p['assembly']['status'] == 'done' and p['assembly']['filename'] != a['filename'], p['assembly']
    info = vc.probe_info(FF, tmp_path / 'media' / p['assembly']['filename'])
    assert (info['width'], info['height']) == (1080, 1920) and abs(info['duration'] - 12) < 0.3

    c2, _ = make_client(tmp_path, reply)  # restart: a fresh app over the same data dir
    q = c2.get(f'/admin/cover/{pid}').json()
    assert q['assembly'] == p['assembly'] and q['auto']['status'] == 'done' and q['finish']['size'] == '1080'


@needs_ff
def test_chatgpt_brain_and_fallback_to_muse(tmp_path, monkeypatch):
    import chatgpt_web
    c, calls = make_client(tmp_path)
    src = tmp_path / 'in.mp4'
    make_source(src)
    pid = c.post('/admin/cover', files={'file': ('a.mp4', src.read_bytes(), 'video/mp4')}, data={'name': 'T'}).json()['id']
    assert c.patch(f'/admin/cover/{pid}/brain', json={'brain': 'gpt'}).status_code == 422
    assert c.get(f'/admin/cover/{pid}').json().get('brain') is None  # old projects: Muse
    assert c.patch(f'/admin/cover/{pid}/brain', json={'brain': 'chatgpt'}).json()['brain'] == 'chatgpt'

    sent = []
    monkeypatch.setattr(chatgpt_web, 'chat', lambda prompt, images, timeout=600: sent.append(images) or
                        '=== VIDEO ===\nfrom gpt\n=== IMAGE ===\nimg\n=== NOTES ===\nok')
    seg = c.post(f'/admin/cover/{pid}/segments/0/write', json={}).json()['segments'][0]
    assert seg['prompt'] == 'from gpt' and seg['warnings'] == 'ok' and len(sent[0]) == 2 and not calls['chat']

    def down(*a, **k):
        raise chatgpt_web.ChatGPTError('Chưa đăng nhập ChatGPT')
    monkeypatch.setattr(chatgpt_web, 'chat', down)
    seg = c.post(f'/admin/cover/{pid}/segments/0/write', json={}).json()['segments'][0]
    assert seg['prompt'] == 'prompt A' and seg['warnings'].startswith('ChatGPT lỗi (Chưa đăng nhập ChatGPT), đã dùng Muse.')

    # send the segment video too: attached last, prompt says so; a Muse fallback gets the images only
    assert c.patch(f'/admin/cover/{pid}/brain', json={'video': True}).json()['gpt_video'] is True
    asks = []
    monkeypatch.setattr(chatgpt_web, 'chat', lambda prompt, images, timeout=600: asks.append((prompt, images)) or
                        '=== VIDEO ===\nfrom gpt\n=== IMAGE ===\n\n=== NOTES ===\nok')
    c.post(f'/admin/cover/{pid}/segments/0/write', json={})
    prompt, images = asks[0]
    assert images[-1].startswith('data:video/mp4;base64,') and 'File video đính kèm CUỐI CÙNG' in prompt
    assert (tmp_path / 'cover' / pid / 'clip_0.mp4').stat().st_size > 1000
    monkeypatch.setattr(chatgpt_web, 'chat', down)
    c.post(f'/admin/cover/{pid}/segments/0/write', json={})
    assert all(x.startswith('data:image') for x in calls['chat'][-1][1])


@needs_ff
def test_judge_names_the_brain_and_flags_fallback(tmp_path, monkeypatch):
    import chatgpt_web
    judge = '===SCORES===\nnhan_dang: 8\nchuyen_dong: 8\nbo_cuc: 8\nloi_hinh: 8\ntong: 8\n===ISSUES===\n- không'
    write = '===VIDEO===\nprompt A\n===IMAGE===\nclean\n===NOTES===\nok'
    c, calls = make_client(tmp_path, reply=lambda prompt: judge if '===SCORES===' in prompt else write)
    src = tmp_path / 'in.mp4'
    make_source(src)
    pid = c.post('/admin/cover', files={'file': ('a.mp4', src.read_bytes(), 'video/mp4')}, data={'name': 'T'}).json()['id']
    c.patch(f'/admin/cover/{pid}/brain', json={'brain': 'chatgpt'})
    c.patch(f'/admin/cover/{pid}/segments/0', json={'prompt': 'prompt A'})
    c.post(f'/admin/cover/{pid}/generate', json={'indexes': [0]})

    def scored(chat):
        monkeypatch.setattr(chatgpt_web, 'chat', chat)
        c.post(f'/admin/cover/{pid}/segments/0/score', json={'track': False})
        for _ in range(100):
            s = c.get(f'/admin/cover/{pid}').json()['segments'][0]['attempts'][0]['score']
            if s['status'] != 'running':
                return s
            time.sleep(0.1)

    s = scored(lambda prompt, images, timeout=600: judge)
    assert s['review']['by'] == 'chatgpt' and 'note' not in s['review'] and s['judge'] == 8

    def down(*a, **k):
        raise chatgpt_web.ChatGPTError('Chưa đăng nhập ChatGPT')
    s = scored(down)
    assert s['review']['by'] == 'muse' and s['review']['note'].startswith('ChatGPT lỗi') and s['judge'] == 8


def test_missing_cast_finds_unreferenced_items():
    lines = [{'name': 'Lan', 'images': [2, 3]}, {'name': 'Serum', 'images': [4]}]
    assert vc.missing_cast('Người giống Ảnh 2, cầm chai như ảnh 4.', lines) == []
    assert vc.missing_cast('Woman like Image 2 holds a bottle.', lines) == ['Serum']
    assert vc.missing_cast('Giữ nguyên cô gái, Ảnh 12 là nền.', lines) == ['Lan', 'Serum']  # Ảnh 12 is not Ảnh 2
    assert vc.missing_cast('anything', []) == []
    assert vc.missing_cast('Like Image #2, holding the bottle from ảnh số 4.', lines) == []


@needs_ff
def test_write_retries_once_when_prompt_ignores_the_cast(tmp_path):
    replies = iter(['===VIDEO===\ngiữ nguyên cô gái gốc\n===IMAGE===\nsame woman\n===NOTES===\nok',
                    '===VIDEO===\nngười giống Ảnh 2\n===IMAGE===\nwoman like Image 2\n===NOTES===\nok',
                    '===VIDEO===\nvẫn cô gái gốc\n===IMAGE===\nsame woman\n===NOTES===\nok'] * 2)
    c, calls = make_client(tmp_path, reply=lambda prompt: next(replies))
    src = tmp_path / 'in.mp4'
    make_source(src)
    pid = c.post('/admin/cover', files={'file': ('a.mp4', src.read_bytes(), 'video/mp4')}).json()['id']
    char = c.post('/admin/characters', json={'name': 'Lan', 'images': [PNG]}).json()
    c.patch(f'/admin/cover/{pid}/cast', json={'characters': [char['id']]})

    seg = c.post(f'/admin/cover/{pid}/segments/0/write', json={}).json()['segments'][0]
    assert seg['prompt'] == 'người giống Ảnh 2' and len(calls['chat']) == 2
    assert seg['warnings'] == 'Đã gửi lại lần 2 vì bản đầu quên Lan.' + chr(10) + 'ok'  # the resend is visible
    assert 'bỏ quên Lan' in calls['chat'][1][0]

    seg = c.post(f'/admin/cover/{pid}/segments/0/write', json={}).json()['segments'][0]  # ignores it twice
    assert len(calls['chat']) == 4 and 'Prompt chưa gọi tới mục đã chọn: Lan.' in seg['warnings']

    # ChatGPT: asked once (a resend re-uploads images and the clip), the gap is only reported
    import chatgpt_web
    sent = []
    old = chatgpt_web.chat
    chatgpt_web.chat = lambda prompt, images, timeout=600: sent.append(prompt) or '===VIDEO===' + chr(10) + 'cô gái gốc' + chr(10) + '===NOTES===' + chr(10) + 'ok'
    try:
        c.patch(f'/admin/cover/{pid}/brain', json={'brain': 'chatgpt'})
        seg = c.post(f'/admin/cover/{pid}/segments/0/write', json={}).json()['segments'][0]
    finally:
        chatgpt_web.chat = old
    assert len(sent) == 1 and seg['warnings'].startswith('Prompt chưa gọi tới mục đã chọn: Lan.')


def test_find_bursts_catches_fast_move_and_hidden_cut():
    seg = {'start': 0.0, 'end': 8.0}
    scores = [(k / 30, 0.005) for k in range(240)]
    for k in range(147, 156):          # 4.90–5.17s: the 0.47s wheel turn, blurred
        scores[k] = (k / 30, 0.1)
    scores[152] = (152 / 30, 0.5)      # hidden cut at 5.07s
    scores[30] = (1.0, 0.08)           # a second, weaker fast moment
    b = vc.find_bursts(scores, seg)
    assert [x['peak'] for x in b] == [1.0, 5.07] and b[1]['cut'] and not b[0]['cut']
    assert (b[1]['start'], b[1]['end']) == (4.57, 5.57)
    assert vc.find_bursts([(k / 30, 0.005) for k in range(240)], seg) == []  # nothing fast: no extra image
    assert len(vc.find_bursts(scores, seg, n=1)) == 1


def test_burst_lines_number_after_cast_images():
    seg = {'start': 2.0, 'end': 9.0, 'bursts': [{'peak': 7.07, 'start': 6.57, 'end': 7.57, 'cut': True}]}
    assert 'Ảnh 3: bảng khung DÀY giây 4.57–5.57' in vc.burst_lines(seg, None)
    cast = [{'images': [2, 3]}, {'images': []}]
    text = vc.burst_lines(seg, cast)
    assert text.startswith('- Ảnh 5:') and 'điểm cắt' in text and 'giây 5.07' in text
    assert vc.burst_lines({'start': 0, 'end': 5}, cast) == ''


def test_motion_timeline_text():
    import motion_track as mt
    n = 16
    src = {'fps': 8, 'flow': [0.01] * n, 'pan': [[0.0, 0.0]] * 8 + [[0.1, 0.0]] * 8, 'hands': [2] * n, 'faces': [0] * n,
           'hand_xy': [[[0.3, 0.7], [0.6 + 0.02 * k, 0.7]] for k in range(n)]}
    text = mt.timeline(src, [(1.0, 1.5)])
    lines = text.splitlines()
    assert lines[0].startswith('0.00–0.50s') and 'hình nền đứng yên' in lines[0] and '2 tay' in lines[0]
    assert 'cả khung trôi sang phải' in lines[2]
    assert lines[-1].startswith('Chi tiết 1.00–1.50s') and lines[-1].count('|') == 3 and 'x 76% y 70%' in lines[-1]
    del src['hand_xy']  # cache from before hand positions were tracked
    assert 'không thấy tay' in mt.timeline(src, [(0, 0.25)])


def test_cast_keeps_the_before_state_of_the_source():
    # aff_test: the source opens shirtless and puts the shirt on later; the swap must not dress him from frame 0
    lines = [{'kind': 'character', 'noun': 'nhân vật', 'name': 'ADAM', 'images': [2], 'look': ''},
             {'kind': 'product', 'noun': 'sản phẩm', 'name': 'Áo ARM', 'images': [3], 'look': ''}]
    block = vc.cast_block(lines)
    assert 'chưa có sản phẩm' in block and 'KHÔNG thêm sản phẩm' in block and 'không đưa trạng thái đó' in block
    assert 'không mặc quần áo trong ảnh mẫu nhân vật' in block
    assert 'chưa có sản phẩm' in vc.replace_note(lines, 'Một người đứng trong phòng')
    assert 'do not add it' in vc.replace_note(lines, 'A man stands in a hotel room')


@needs_ff
def test_assemble_hook_variants(tmp_path):
    c, _ = make_client(tmp_path)
    src = tmp_path / 'in.mp4'
    make_source(src)
    pid = c.post('/admin/cover', files={'file': ('in.mp4', src.read_bytes(), 'video/mp4')}).json()['id']
    for i in range(2):
        c.post(f'/admin/cover/{pid}/segments/{i}/write', json={})
    c.post(f'/admin/cover/{pid}/generate', json={})
    assert c.post(f'/admin/cover/{pid}/assemble', json={'hooks': ['x' * 151]}).status_code == 400

    body = {'hooks': ['Đừng mua cái này', '  ', 'Mẹo 3 giây'], 'hook_len': 2,
            'texts': [{'text': 'Mua ngay', 'start': 9, 'end': 12, 'style': 'cta'}]}
    assert c.post(f'/admin/cover/{pid}/assemble', json=body).status_code == 200
    for _ in range(240):
        a = c.get(f'/admin/cover/{pid}').json()['assembly']
        if a['status'] != 'running':
            break
        time.sleep(0.25)
    assert a['status'] == 'done', a
    assert a['total'] == 2 and [h['text'] for h in a['hooks']] == ['Đừng mua cái này', 'Mẹo 3 giây']
    names = [h['filename'] for h in a['hooks']]
    assert len(set(names)) == 2 and names[1].endswith('_hook02.mp4') and a['filename'] == names[0]
    for n in names:
        info = vc.probe_info(FF, tmp_path / 'media' / n)
        assert abs(info['duration'] - 12) < 0.3


def test_parse_hooks_strips_numbering_quotes_and_dupes():
    text = 'ok nhé\n===HOOKS===\n1. "Đừng mua cái này"\n- Mẹo 3 giây\n\n2) Đừng mua cái này\n' + 'x' * 151
    assert vc.parse_hooks(text) == ['Đừng mua cái này', 'Mẹo 3 giây']
    assert vc.parse_hooks('a\nb\nc', n=2) == ['a', 'b']
    with pytest.raises(ValueError):
        vc.parse_hooks('===HOOKS===\n\n')


@needs_ff
def test_suggest_hooks_api(tmp_path):
    c, calls = make_client(tmp_path, '===HOOKS===\nHook một\nHook hai')
    src = tmp_path / 'in.mp4'
    make_source(src)
    pid = c.post('/admin/cover', files={'file': ('in.mp4', src.read_bytes(), 'video/mp4')}).json()['id']
    r = c.post(f'/admin/cover/{pid}/hooks/suggest', json={'count': 2, 'note': 'bán son'})
    assert r.status_code == 200, r.text
    assert r.json() == {'hooks': ['Hook một', 'Hook hai'], 'note': ''}
    prompt, images = calls['chat'][-1]
    assert 'Viết 2 hook' in prompt and 'bán son' in prompt and len(images) == 1
    assert c.post(f'/admin/cover/{pid}/hooks/suggest', json={'count': 11}).status_code == 422


def test_compose_caption_per_platform():
    post = {'platform': 'facebook', 'link': 'https://s.shopee.vn/abc', 'caption': 'Son lì 8 tiếng', 'hashtags': 'son, #review  mua'}
    assert vc.compose_caption(post, 'Đừng mua son này') == (
        'Đừng mua son này\n\nSon lì 8 tiếng\n\nhttps://s.shopee.vn/abc\n\n' + vc.DISCLOSURE + '\n\n#son #review #mua')
    tik = vc.compose_caption({**post, 'platform': 'tiktok'})
    assert 'https://' not in tik and 'giỏ hàng' in tik and vc.DISCLOSURE in tik
    assert vc.compose_caption({'platform': 'tiktok', 'caption': 'Chỉ caption'}) == 'Chỉ caption'  # no link, no disclosure
    assert vc.compose_caption({'platform': 'tiktok'}, 'hook') == '' and vc.compose_caption(None) == ''


@needs_ff
def test_caption_suggest_and_sidecar_per_hook(tmp_path):
    c, calls = make_client(tmp_path, '===CAPTION===\nSon lì cả ngày\n===HASHTAGS===\n#son   #review')
    src = tmp_path / 'in.mp4'
    make_source(src)
    pid = c.post('/admin/cover', files={'file': ('in.mp4', src.read_bytes(), 'video/mp4')}).json()['id']
    r = c.post(f'/admin/cover/{pid}/caption/suggest', json={'platform': 'shopee'})
    assert r.json() == {'caption': 'Son lì cả ngày', 'hashtags': '#son #review', 'note': ''}
    assert 'Shopee Video' in calls['chat'][-1][0]

    (tmp_path / 'b').mkdir()
    c2, _ = make_client(tmp_path / 'b')
    pid = c2.post('/admin/cover', files={'file': ('in.mp4', src.read_bytes(), 'video/mp4')}).json()['id']
    for i in range(2):
        c2.post(f'/admin/cover/{pid}/segments/{i}/write', json={})
    c2.post(f'/admin/cover/{pid}/generate', json={})
    bad = {'post': {'link': 'javascript:alert(1)'}}
    assert c2.post(f'/admin/cover/{pid}/assemble', json=bad).status_code == 422
    post = {'platform': 'facebook', 'link': 'https://s.shopee.vn/x', 'caption': 'Son lì', 'hashtags': 'son'}
    assert c2.post(f'/admin/cover/{pid}/assemble', json={'hooks': ['Hook A', 'Hook B'], 'post': post}).status_code == 200
    for _ in range(240):
        a = c2.get(f'/admin/cover/{pid}').json()['assembly']
        if a['status'] != 'running':
            break
        time.sleep(0.25)
    assert a['status'] == 'done', a
    for h in a['hooks']:
        side = (tmp_path / 'b' / 'media' / h['filename']).with_suffix('.txt').read_text('utf-8')
        assert side == h['caption'] and side.startswith(h['text']) and 'https://s.shopee.vn/x' in side
