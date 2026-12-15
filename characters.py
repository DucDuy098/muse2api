"""Reusable libraries with a fixed name, description and reference images: characters (1-2 images,
shared across scripts and covers) and products (up to 4 images: front, back, side, label close-up)."""
import base64
import json
import re
import threading
import time
import uuid
from pathlib import Path

from video_references import validate_references

MAX_IMAGES = 2
MAX_PRODUCT_IMAGES = 4
MAX_CHARACTERS = 200
EXTS = {'data:image/png;base64': '.png', 'data:image/jpeg;base64': '.jpg', 'data:image/webp;base64': '.webp'}
MIME = {v: k for k, v in EXTS.items()}


def _key(name):
    return ' '.join(name.split()).casefold()


class Library:
    def __init__(self, data_dir, kind='characters', prefix='char', noun='nhân vật', max_images=MAX_IMAGES):
        self.dir = Path(data_dir) / kind
        self.path = Path(data_dir) / f'{kind}.json'
        self.prefix, self.noun, self.max_images = prefix, noun, max_images
        self.image_re = re.compile(rf'({prefix}_[0-9a-f]{{12}})_[0-9a-f]{{8}}\.(png|jpg|webp)')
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
        if not isinstance(name, str) or not self.image_re.fullmatch(name):
            raise ValueError('Tên ảnh không hợp lệ')
        return self.dir / name

    def images_data(self, cid):
        with self.lock:
            names = list(self.items[cid]['images'])
        return [MIME[Path(n).suffix] + ',' + base64.b64encode(self.image_path(n).read_bytes()).decode() for n in names]

    def _check(self, cid, name, look):
        name, look = ' '.join((name or '').split()), (look or '').strip()
        if not name or len(name) > 200 or len(look) > 2000:
            raise ValueError(f'Cần tên {self.noun} (tối đa 200 ký tự), mô tả tối đa 2000 ký tự')
        other = self.find_by_name(name)
        if other and other['id'] != cid:
            raise ValueError(f'Thư viện đã có {self.noun} "{other["name"]}"')
        return name, look

    def _store_images(self, cid, images):
        """images: data URLs (new) or file names already owned by this character, in display order."""
        if not isinstance(images, list) or len(images) > self.max_images:
            raise ValueError(f'Mỗi {self.noun} tối đa {self.max_images} ảnh mẫu')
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
                    raise ValueError(f'Ảnh mẫu không thuộc {self.noun} này')
        except Exception:
            for n in written:
                self.image_path(n).unlink(missing_ok=True)
            raise
        return out

    def create(self, name, look, images):
        with self.lock:
            if len(self.items) >= MAX_CHARACTERS:
                raise ValueError(f'Thư viện tối đa {MAX_CHARACTERS} {self.noun}')
            cid = f'{self.prefix}_' + uuid.uuid4().hex[:12]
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

    app, wa = g['app'], g['webauth']
    viewer, member = wa.require_role('viewer'), wa.require_role('member')

    def mount(lib, route):
        class Body(BaseModel):
            name: str = Field(max_length=200)
            look: str = Field(default='', max_length=2000)
            images: list[str] = Field(default=[], max_length=lib.max_images)

        missing = f'Không tìm thấy {lib.noun}'

        def public(c):
            return {**c, 'image_urls': [f'/admin/{route}/images/{n}' for n in c['images']]}

        def guarded(fn, *args):
            try:
                return public(fn(*args))
            except KeyError:
                raise HTTPException(404, missing)
            except ValueError as exc:
                raise HTTPException(409 if 'đã có' in str(exc) else 400, str(exc))

        @app.get(f'/admin/{route}')
        def list_items(_=Depends(viewer)):
            return [public(c) for c in lib.list()]

        @app.post(f'/admin/{route}')
        def create_item(body: Body, _=Depends(member)):
            return guarded(lib.create, body.name, body.look, body.images)

        @app.put(f'/admin/{route}/{{cid}}')
        def update_item(cid: str, body: Body, _=Depends(member)):
            return guarded(lib.update, cid, body.name, body.look, body.images)

        @app.delete(f'/admin/{route}/{{cid}}')
        def delete_item(cid: str, _=Depends(member)):
            try:
                lib.delete(cid)
            except KeyError:
                raise HTTPException(404, missing)
            return {'ok': True}

        @app.get(f'/admin/{route}/images/{{name}}')
        def item_image(name: str, _=Depends(viewer)):
            try:
                path = lib.image_path(name)
            except ValueError as exc:
                raise HTTPException(400, str(exc))
            if not path.is_file():
                raise HTTPException(404, 'Không tìm thấy ảnh')
            return FileResponse(path)

    g['character_library'] = Library(g['CFG'].data_dir)
    g['product_library'] = Library(g['CFG'].data_dir, 'products', 'prod', 'sản phẩm', MAX_PRODUCT_IMAGES)
    mount(g['character_library'], 'characters')
    mount(g['product_library'], 'products')
