"""Reusable character library: fixed name, look and 1-2 reference images, shared across scripts."""
import base64
import json
import re
import threading
import time
import uuid
from pathlib import Path

from video_references import validate_references

MAX_IMAGES = 2
MAX_CHARACTERS = 200
EXTS = {'data:image/png;base64': '.png', 'data:image/jpeg;base64': '.jpg', 'data:image/webp;base64': '.webp'}
MIME = {v: k for k, v in EXTS.items()}
IMAGE_NAME = re.compile(r'(char_[0-9a-f]{12})_[0-9a-f]{8}\.(png|jpg|webp)')


def _key(name):
    return ' '.join(name.split()).casefold()


class Library:
    def __init__(self, data_dir):
        self.dir = Path(data_dir) / 'characters'
        self.path = Path(data_dir) / 'characters.json'
        self.lock = threading.RLock()
        try:
            self.items = json.loads(self.path.read_text('utf-8')) if self.path.exists() else {}
        except (OSError, ValueError):
            self.items = {}

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix('.tmp')
        tmp.write_text(json.dumps(self.items, ensure_ascii=False, indent=1), 'utf-8')
        tmp.replace(self.path)

    def list(self):
        with self.lock:
            return sorted(self.items.values(), key=lambda c: _key(c['name']))

    def find_by_name(self, name):
        with self.lock:
            return next((c for c in self.items.values() if _key(c['name']) == _key(name or '')), None)

    def image_path(self, name):
        if not isinstance(name, str) or not IMAGE_NAME.fullmatch(name):
            raise ValueError('Tên ảnh không hợp lệ')
        return self.dir / name

    def images_data(self, cid):
        with self.lock:
            names = list(self.items[cid]['images'])
        return [MIME[Path(n).suffix] + ',' + base64.b64encode(self.image_path(n).read_bytes()).decode() for n in names]

    def _check(self, cid, name, look):
        name, look = ' '.join((name or '').split()), (look or '').strip()
        if not name or len(name) > 200 or len(look) > 2000:
            raise ValueError('Cần tên nhân vật (tối đa 200 ký tự), ngoại hình tối đa 2000 ký tự')
        other = self.find_by_name(name)
        if other and other['id'] != cid:
            raise ValueError(f'Thư viện đã có nhân vật "{other["name"]}"')
        return name, look

    def _store_images(self, cid, images):
        """images: data URLs (new) or file names already owned by this character, in display order."""
        if not isinstance(images, list) or len(images) > MAX_IMAGES:
            raise ValueError(f'Mỗi nhân vật tối đa {MAX_IMAGES} ảnh mẫu')
        new = [x for x in images if isinstance(x, str) and x.startswith('data:')]
        if new:
            validate_references(new)
        owned = set(self.items.get(cid, {}).get('images', []))
        out, written = [], []
        try:
            for x in images:
                if isinstance(x, str) and x.startswith('data:'):
                    header, _, data = x.partition(',')
                    name = f'{cid}_{uuid.uuid4().hex[:8]}{EXTS[header]}'
                    self.dir.mkdir(parents=True, exist_ok=True)
                    self.image_path(name).write_bytes(base64.b64decode(data))
                    written.append(name)
                    out.append(name)
                elif x in owned:
                    out.append(x)
                else:
                    raise ValueError('Ảnh mẫu không thuộc nhân vật này')
        except Exception:
            for n in written:
                self.image_path(n).unlink(missing_ok=True)
            raise
        return out

    def create(self, name, look, images):
        with self.lock:
            if len(self.items) >= MAX_CHARACTERS:
                raise ValueError(f'Thư viện tối đa {MAX_CHARACTERS} nhân vật')
            cid = 'char_' + uuid.uuid4().hex[:12]
            name, look = self._check(cid, name, look)
            now = time.time()
            self.items[cid] = {'id': cid, 'name': name, 'look': look, 'images': self._store_images(cid, images),
                               'created_at': now, 'updated_at': now}
            self._save()
            return dict(self.items[cid])

    def update(self, cid, name, look, images):
        with self.lock:
            if cid not in self.items:
                raise KeyError(cid)
            name, look = self._check(cid, name, look)
            old = set(self.items[cid]['images'])
            kept = self._store_images(cid, images)
            self.items[cid].update(name=name, look=look, images=kept, updated_at=time.time())
            self._save()
            for n in old - set(kept):
                self.image_path(n).unlink(missing_ok=True)
            return dict(self.items[cid])

    def delete(self, cid):
        with self.lock:
            c = self.items.pop(cid)
            self._save()
            for n in c['images']:
                self.image_path(n).unlink(missing_ok=True)


def install(g):
    from fastapi import Depends, HTTPException
    from fastapi.responses import FileResponse
    from pydantic import BaseModel, Field

    class CharacterBody(BaseModel):
        name: str = Field(max_length=200)
        look: str = Field(default='', max_length=2000)
        images: list[str] = Field(default=[], max_length=MAX_IMAGES)

    lib = Library(g['CFG'].data_dir)
    g['character_library'] = lib
    app, wa = g['app'], g['webauth']
    viewer, member = wa.require_role('viewer'), wa.require_role('member')

    def public(c):
        return {**c, 'image_urls': [f'/admin/characters/images/{n}' for n in c['images']]}

    def guarded(fn, *args):
        try:
            return public(fn(*args))
        except KeyError:
            raise HTTPException(404, 'Không tìm thấy nhân vật')
        except ValueError as exc:
            raise HTTPException(409 if 'đã có' in str(exc) else 400, str(exc))

    @app.get('/admin/characters')
    def list_characters(_=Depends(viewer)):
        return [public(c) for c in lib.list()]

    @app.post('/admin/characters')
    def create_character(body: CharacterBody, _=Depends(member)):
        return guarded(lib.create, body.name, body.look, body.images)

    @app.put('/admin/characters/{cid}')
    def update_character(cid: str, body: CharacterBody, _=Depends(member)):
        return guarded(lib.update, cid, body.name, body.look, body.images)

    @app.delete('/admin/characters/{cid}')
    def delete_character(cid: str, _=Depends(member)):
        try:
            lib.delete(cid)
        except KeyError:
            raise HTTPException(404, 'Không tìm thấy nhân vật')
        return {'ok': True}

    @app.get('/admin/characters/images/{name}')
    def character_image(name: str, _=Depends(viewer)):
        try:
            path = lib.image_path(name)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        if not path.is_file():
            raise HTTPException(404, 'Không tìm thấy ảnh')
        return FileResponse(path)
