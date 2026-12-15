import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import script_scenes
from batch_addon import install as install_batch

SCENES = [{'visual': 'Phong Ca rút kiếm', 'characters': ['Phong Ca'],
           'dialogue': [{'speaker': 'Phong Ca', 'line': 'Gấp đôi là cướp.'}], 'camera': 'cận mặt'},
          {'visual': 'Trăng tròn trên núi', 'characters': [], 'dialogue': [], 'camera': ''}]
CHARS = [{'name': 'Phong Ca', 'look': 'áo xanh lam'}]


def make_client(reply=None, library=None):
    app, calls = FastAPI(), {}

    async def chat(req, _=None):
        calls['prompt'] = req.prompt
        return {'choices': [{'message': {'content': reply}}]}

    def create_batch(d):
        calls['batch'] = d
        return {'id': 'batch_x'}

    g = {'app': app, 'webauth': SimpleNamespace(require_role=lambda r: (lambda: {'role': 'owner'})),
         'chat_completions': chat, 'ChatRequest': lambda prompt: SimpleNamespace(prompt=prompt),
         'create_batch': create_batch}
    if library is not None:
        g['character_library'] = library
    script_scenes.install(g)
    return TestClient(app), calls


def test_split_returns_parsed_scenes():
    c, calls = make_client('```json\n' + json.dumps({'characters': CHARS, 'scenes': SCENES}) + '\n```')
    r = c.post('/admin/script/split', json={'script': 'Một câu chuyện', 'scene_count': 2})
    assert r.status_code == 200 and r.json()['scenes'][0]['camera'] == 'cận mặt'
    assert 'Một câu chuyện' in calls['prompt'] and '2 cảnh' in calls['prompt']


def test_split_bad_reply_502():
    c, _ = make_client('Tôi không hiểu yêu cầu.')
    r = c.post('/admin/script/split', json={'script': 'x'})
    assert r.status_code == 502 and 'không đúng định dạng' in r.json()['detail']
    assert make_client('{}')[0].post('/admin/script/split', json={'script': ''}).status_code == 422


def test_batch_builds_coherent_video_batch():
    c, calls = make_client()
    r = c.post('/admin/script/batch', json={'characters': CHARS, 'scenes': SCENES})
    assert r.json() == {'id': 'batch_x', 'dropped': []}
    d = calls['batch']
    assert d['generation_mode'] == 'coherent' and d['kind'] == 'video' and d['concurrency'] == 1
    assert len(d['prompts']) == 2 and 'Phong Ca nói: «Gấp đôi là cướp.»' in d['prompts'][0]
    assert d['dialogues'] == ['Gấp đôi là cướp.', '']
    assert 'Phong Ca: áo xanh lam' in d['continuity_notes']


def test_batch_uses_library_images_and_resend(tmp_path):
    from characters import Library
    from test_characters import PNG, JPG
    lib = Library(tmp_path)
    pc = lib.create('Phong Ca', 'áo xanh lam', [PNG, JPG])
    c, calls = make_client(library=lib)
    chars = [{'name': 'Phong Ca', 'look': 'áo xanh lam', 'library_id': pc['id']}, {'name': 'Lạ', 'look': '', 'library_id': 'char_000000000000'}]
    r = c.post('/admin/script/batch', json={'characters': chars, 'scenes': SCENES, 'resend_every': 2})
    assert r.status_code == 200
    d = calls['batch']
    assert d['reference_images'] == [PNG, JPG] and d['reference_roles'] == ['character', 'character']
    assert 'Phong Ca (giống ảnh mẫu 1, 2)' in d['prompts'][0] and 'Ảnh mẫu 1, 2 là Phong Ca' in d['continuity_notes']
    assert d['resend_every'] == 2


def test_batch_passes_continues_and_reserves_slot_for_first_frame(tmp_path):
    from characters import Library
    from test_characters import PNG
    lib = Library(tmp_path)
    ids = [lib.create(n, '', [PNG, PNG])['id'] for n in ('A', 'B', 'C', 'D')]
    c, calls = make_client(library=lib)
    chars = [{'name': n, 'library_id': i} for n, i in zip('ABCD', ids)]
    scenes = [{'visual': 'x', 'characters': list('ABCD'), 'dialogue': [], 'camera': '', 'continues': k > 0} for k in range(2)]
    r = c.post('/admin/script/batch', json={'characters': chars, 'scenes': scenes, 'resend_every': 1})
    assert calls['batch']['continues'] == [False, True]
    assert len(calls['batch']['reference_images']) == 6 and r.json()['dropped'] == ['D']
    c.post('/admin/script/batch', json={'characters': chars, 'scenes': scenes})  # no resend: frame never shares a turn with refs
    assert len(calls['batch']['reference_images']) == 8


def test_batch_matches_scene_names_case_insensitively():
    c, calls = make_client()
    scenes = [{'visual': 'Đối mặt', 'characters': ['phong  ca'], 'dialogue': [{'speaker': 'PHONG CA', 'line': 'Đi!'}], 'camera': ''}]
    c.post('/admin/script/batch', json={'characters': CHARS, 'scenes': scenes})
    p = calls['batch']['prompts'][0]
    assert '- Phong Ca: áo xanh lam' in p and 'Phong Ca nói: «Đi!»' in p


@pytest.fixture
def batch_g(tmp_path):
    app = FastAPI()
    g = {'app': app, 'auth': lambda: None, 'store': SimpleNamespace(get_account=lambda a: None, get_task=lambda t: None),
         'CFG': SimpleNamespace(data_dir=str(tmp_path)), 'BASE_DIR': str(tmp_path),
         'webauth': SimpleNamespace(require_role=lambda r: (lambda: {'role': 'owner'}))}
    install_batch(g)
    return g


def test_batch_dialogues_length_mismatch(batch_g):
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as e:
        batch_g['create_batch']({'prompts': ['a', 'b'], 'dialogues': ['x'], 'kind': 'video'})
    assert e.value.status_code == 400


def test_batch_marks_resend_every_n(batch_g, monkeypatch):
    import batch_addon
    monkeypatch.setattr(batch_addon.threading, 'Thread', lambda **kw: SimpleNamespace(start=lambda: None))
    bid = batch_g['create_batch']({'prompts': list('abcde'), 'kind': 'video', 'generation_mode': 'coherent',
                                   'size': '1280x720', 'resend_every': 2})['id']
    saved = json.loads((__import__('pathlib').Path(batch_g['CFG'].data_dir) / 'batches.json').read_text('utf-8'))
    assert [bool(i.get('resend_refs')) for i in saved[bid]['items']] == [False, False, True, False, True]


def test_batch_continues_requires_coherent(batch_g):
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as e:
        batch_g['create_batch']({'prompts': ['a', 'b'], 'continues': [False, True], 'kind': 'video'})
    assert e.value.status_code == 400


def test_first_frame_for_uses_previous_scene_video(tmp_path):
    from batch_addon import first_frame_for
    from film_merge import ffmpeg_exe
    ff = ffmpeg_exe()
    if not ff:
        pytest.skip('ffmpeg not available')
    import subprocess
    subprocess.run([ff, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=green:s=64x64:r=24:d=1', '-pix_fmt', 'yuv420p',
                    str(tmp_path / 'video_001.mp4')], check=True)
    b = {'items': [{'index': 1, 'status': 'completed', 'result': {'filename': 'video_001.mp4'}},
                   {'index': 2, 'status': 'queued', 'continues': True}]}
    assert first_frame_for(b, b['items'][1], str(tmp_path), ff).startswith('data:image/jpeg;base64,')
    b['items'][0] = {'index': 1, 'status': 'failed'}
    with pytest.raises(RuntimeError, match='Cảnh 1'):
        first_frame_for(b, b['items'][1], str(tmp_path), ff)
    b['items'][0] = {'index': 1, 'status': 'completed', 'result': {'filename': '../evil.mp4'}}
    with pytest.raises(RuntimeError):
        first_frame_for(b, b['items'][1], str(tmp_path), ff)


def test_worker_sends_previous_last_frame_to_continuing_scene(tmp_path):
    import subprocess, time
    from film_merge import ffmpeg_exe
    ff = ffmpeg_exe()
    if not ff:
        pytest.skip('ffmpeg not available')
    media = tmp_path / 'media'
    media.mkdir()
    tasks, sent = {}, []

    async def create_video(req, _=None):
        tid = f't{len(tasks) + 1}'
        sent.append((req.prompt, getattr(req, 'first_frame', None)))  # real VideoRequest defaults it to None
        name = f'video_{len(tasks) + 1:03d}.mp4'
        subprocess.run([ff, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=red:s=64x64:r=24:d=1', '-pix_fmt', 'yuv420p',
                        str(media / name)], check=True)
        tasks[tid] = {'id': tid, 'status': 'completed', 'result': {'filename': name}}
        return {'id': tid}

    g = {'app': FastAPI(), 'auth': lambda: None,
         'store': SimpleNamespace(get_account=lambda a: None, get_task=lambda t: tasks.get(t), update_task=lambda *a, **k: None),
         'CFG': SimpleNamespace(data_dir=str(tmp_path), media_dir=str(media)), 'BASE_DIR': str(tmp_path),
         'webauth': SimpleNamespace(require_role=lambda r: (lambda: {'role': 'owner'})),
         'create_video': create_video, 'VideoRequest': lambda **kw: SimpleNamespace(**kw)}
    install_batch(g)
    g['create_batch']({'prompts': ['a', 'b', 'c'], 'continues': [False, True, False], 'kind': 'video',
                       'generation_mode': 'coherent', 'size': '1280x720'})
    for _ in range(100):
        if len(sent) == 3:
            break
        time.sleep(0.1)
    assert [p for p, _ in sent] == ['a', 'b', 'c']
    assert sent[0][1] is None and sent[1][1].startswith('data:image/jpeg;base64,') and sent[2][1] is None


def test_batch_stores_dialogue_for_task(batch_g, monkeypatch):
    import batch_addon
    monkeypatch.setattr(batch_addon.threading, 'Thread', lambda **kw: SimpleNamespace(start=lambda: None))
    bid = batch_g['create_batch']({'prompts': ['a', 'b'], 'dialogues': ['Câu A', ''], 'kind': 'video',
                                   'generation_mode': 'coherent', 'size': '1280x720', 'continues': [False, True]})['id']
    path = __import__('pathlib').Path(batch_g['CFG'].data_dir) / 'batches.json'
    saved = json.loads(path.read_text('utf-8'))
    saved[bid]['items'][0]['task_id'] = 't1'
    saved[bid]['items'][1]['task_id'] = 't2'
    path.write_text(json.dumps(saved), 'utf-8')
    g2 = {**batch_g, 'app': FastAPI()}
    install_batch(g2)  # reload from disk, as after a restart
    meta = g2['_batch_scene_meta_for_task']
    assert meta('t1') == {'dialogue': 'Câu A', 'continues': False}
    assert meta('t2') == {'dialogue': '', 'continues': True} and meta('zz') == {'dialogue': '', 'continues': False}
