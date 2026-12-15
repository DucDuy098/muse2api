import base64
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from characters import Library, install

PNG = 'data:image/png;base64,' + base64.b64encode(b'\x89PNG\r\n\x1a\n' + b'0' * 20).decode()
JPG = 'data:image/jpeg;base64,' + base64.b64encode(b'\xff\xd8\xff' + b'1' * 20).decode()


def test_create_list_and_image_roundtrip(tmp_path):
    lib = Library(tmp_path)
    c = lib.create('Phong Ca', 'áo xanh lam', [PNG, JPG])
    assert c['name'] == 'Phong Ca' and len(c['images']) == 2
    assert c['images'][0].endswith('.png') and c['images'][1].endswith('.jpg')
    assert Library(tmp_path).list()[0]['id'] == c['id']  # persisted
    assert lib.images_data(c['id']) == [PNG, JPG]


def test_names_unique_case_insensitive(tmp_path):
    lib = Library(tmp_path)
    lib.create('Phong Ca', '', [])
    with pytest.raises(ValueError, match='đã có'):
        lib.create('  phong ca ', '', [])


def test_update_keeps_existing_and_removes_dropped_images(tmp_path):
    lib = Library(tmp_path)
    c = lib.create('Hắc Hổ', 'giáp đen', [PNG, JPG])
    keep, drop = c['images']
    u = lib.update(c['id'], 'Hắc Hổ', 'giáp đen đỏ', [keep, PNG])
    assert u['look'] == 'giáp đen đỏ' and u['images'][0] == keep and len(u['images']) == 2
    assert not lib.image_path(drop).exists() and lib.image_path(keep).exists()
    with pytest.raises(ValueError):
        lib.update(c['id'], 'Hắc Hổ', '', ['other_char_image.png'])


def test_limits_and_delete(tmp_path):
    lib = Library(tmp_path)
    with pytest.raises(ValueError):
        lib.create('A', '', [PNG, PNG, PNG])
    with pytest.raises(ValueError):
        lib.create('', '', [])
    with pytest.raises(ValueError):
        lib.create('B', '', ['data:image/png;base64,bm90IGFuIGltYWdl'])
    c = lib.create('C', '', [PNG])
    path = lib.image_path(c['images'][0])
    lib.delete(c['id'])
    assert lib.list() == [] and not path.exists()
    with pytest.raises(KeyError):
        lib.delete(c['id'])
    with pytest.raises(ValueError):
        lib.image_path('../secret.png')


def test_find_by_name(tmp_path):
    lib = Library(tmp_path)
    c = lib.create('Phong Ca', '', [])
    assert lib.find_by_name(' PHONG CA ')['id'] == c['id'] and lib.find_by_name('X') is None


def test_api(tmp_path):
    app = FastAPI()
    install({'app': app, 'CFG': SimpleNamespace(data_dir=str(tmp_path)),
             'webauth': SimpleNamespace(require_role=lambda r: (lambda: {'role': 'owner'}))})
    c = TestClient(app)
    r = c.post('/admin/characters', json={'name': 'Phong Ca', 'look': 'áo xanh', 'images': [PNG]})
    assert r.status_code == 200
    cid, img = r.json()['id'], r.json()['images'][0]
    assert c.post('/admin/characters', json={'name': 'phong ca', 'images': []}).status_code == 409
    listing = c.get('/admin/characters').json()
    assert listing[0]['image_urls'] == [f'/admin/characters/images/{img}']
    assert c.get(listing[0]['image_urls'][0]).content.startswith(b'\x89PNG')
    assert c.put(f'/admin/characters/{cid}', json={'name': 'Phong Ca', 'look': 'áo lam', 'images': [img]}).json()['look'] == 'áo lam'
    assert c.get('/admin/characters/images/..%2Fx.png').status_code in (400, 404)
    assert c.delete(f'/admin/characters/{cid}').status_code == 200
    assert c.delete(f'/admin/characters/{cid}').status_code == 404
