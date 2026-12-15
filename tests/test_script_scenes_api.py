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


def make_client(reply=None):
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
    r = c.post('/admin/script/batch', json={'characters': CHARS, 'scenes': SCENES, 'reference_images': []})
    assert r.json() == {'id': 'batch_x'}
    d = calls['batch']
    assert d['generation_mode'] == 'coherent' and d['kind'] == 'video' and d['concurrency'] == 1
    assert len(d['prompts']) == 2 and 'Phong Ca nói: «Gấp đôi là cướp.»' in d['prompts'][0]
    assert d['dialogues'] == ['Gấp đôi là cướp.', '']
    assert 'Phong Ca: áo xanh lam' in d['continuity_notes']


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


def test_batch_stores_dialogue_for_task(batch_g, monkeypatch):
    import batch_addon
    monkeypatch.setattr(batch_addon.threading, 'Thread', lambda **kw: SimpleNamespace(start=lambda: None))
    bid = batch_g['create_batch']({'prompts': ['a', 'b'], 'dialogues': ['Câu A', ''], 'kind': 'video',
                                   'generation_mode': 'coherent', 'size': '1280x720'})['id']
    path = __import__('pathlib').Path(batch_g['CFG'].data_dir) / 'batches.json'
    saved = json.loads(path.read_text('utf-8'))
    saved[bid]['items'][0]['task_id'] = 't1'
    saved[bid]['items'][1]['task_id'] = 't2'
    path.write_text(json.dumps(saved), 'utf-8')
    g2 = {**batch_g, 'app': FastAPI()}
    install_batch(g2)  # reload from disk, as after a restart
    assert g2['_batch_dialogue_for_task']('t1') == 'Câu A'
    assert g2['_batch_dialogue_for_task']('t2') == '' and g2['_batch_dialogue_for_task']('zz') == ''
