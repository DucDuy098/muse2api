"""Script -> scene list via Muse chat, then a coherent video batch whose dialogue follows into film merge."""
import json

MAX_SCENES = 100
MAX_CHARACTERS = 20
MAX_SCRIPT = 30000
BAD_FORMAT = 'AI trả về không đúng định dạng. Bấm Chia cảnh lại hoặc rút gọn kịch bản.'


def split_prompt(script, scene_count):
    count = (f'Chia thành đúng {scene_count} cảnh.' if scene_count
             else 'Số cảnh do bạn tự quyết theo nhịp câu chuyện.')
    return (
        'Bạn là biên kịch phim ngắn. Chia kịch bản dưới đây thành các cảnh video, mỗi cảnh khoảng 10 giây. '
        f'{count} Giữ nguyên lời thoại có sẵn; cảnh nào cần lời thoại mà kịch bản chưa có thì viết thêm, ngắn, '
        'tự nhiên, nói được trong 10 giây. Mô tả ngoại hình cố định của từng nhân vật (tuổi, tóc, râu, trang phục, màu) '
        'để giữ giống nhau ở mọi cảnh.\n\n'
        'CHỈ trả về một khối JSON, không giải thích, theo đúng cấu trúc:\n'
        '{"characters":[{"name":"Tên","look":"ngoại hình cố định"}],'
        '"scenes":[{"visual":"mô tả hình ảnh và hành động","characters":["Tên"],'
        '"dialogue":[{"speaker":"Tên","line":"câu nói"}],"camera":"góc máy, chuyển động máy",'
        '"continues":false}]}\n'
        '"continues" là true khi cảnh này cùng nơi, cùng lúc và hành động nối liền ngay cảnh trước '
        '(không cắt sang nơi hay thời điểm khác); cảnh đầu luôn là false.\n\n'
        'Kịch bản:\n' + script.strip())


def _s(v):
    return v.strip() if isinstance(v, str) else ''


def parse_reply(text):
    start, end = (text or '').find('{'), (text or '').rfind('}')
    try:
        data = json.loads(text[start:end + 1]) if start != -1 and end > start else None
    except ValueError:
        data = None
    if not isinstance(data, dict) or not isinstance(data.get('scenes'), list):
        raise ValueError(BAD_FORMAT)
    characters = [{'name': _s(c.get('name')), 'look': _s(c.get('look'))}
                  for c in data.get('characters') or [] if isinstance(c, dict) and _s(c.get('name'))]
    scenes = []
    for sc in data['scenes']:
        if not isinstance(sc, dict) or not _s(sc.get('visual')):
            continue
        lines = [{'speaker': _s(d.get('speaker')), 'line': _s(d.get('line'))}
                 for d in sc.get('dialogue') or [] if isinstance(d, dict) and _s(d.get('line'))]
        names = [_s(n) for n in sc.get('characters') or [] if _s(n)]
        cont = sc.get('continues') in (True, 'true', 'True', 1)
        scenes.append({'visual': _s(sc['visual']), 'characters': names, 'dialogue': lines, 'camera': _s(sc.get('camera')),
                       'continues': bool(scenes) and cont})
    if not scenes:
        raise ValueError(BAD_FORMAT)
    return {'characters': characters[:MAX_CHARACTERS], 'scenes': scenes[:MAX_SCENES]}


MAX_REFERENCES = 8


def _key(name):
    return ' '.join((name or '').split()).casefold()


def canonical_names(scenes, characters):
    """Rewrite scene character/speaker names to the profile spelling, ignoring case and spacing,
    so 'phong ca' in a scene still gets Phong Ca's look and reference images."""
    canon = {_key(c['name']): c['name'] for c in characters}
    fix = lambda n: canon.get(_key(n), n)
    return [{**s, 'characters': [fix(n) for n in s.get('characters', [])],
             'dialogue': [{**d, 'speaker': fix(d['speaker']) if d.get('speaker') else ''} for d in s.get('dialogue', [])]}
            for s in scenes]


def _present(scene):
    return list(dict.fromkeys(scene.get('characters', []) + [d['speaker'] for d in scene.get('dialogue', []) if d.get('speaker')]))


def gather_references(characters, scenes, images_for, limit=MAX_REFERENCES):
    """Pick reference images, most-seen characters first, up to `limit`.
    Returns (images, {name: [1-based image numbers]}, names left without images)."""
    count = {c['name']: 0 for c in characters}
    for s in scenes:
        for n in _present(s):
            if n in count:
                count[n] += 1
    images, image_map, dropped = [], {}, []
    for c in sorted(characters, key=lambda c: -count[c['name']]):  # sorted() is stable: ties keep script order
        own = images_for(c)
        if not own:
            continue
        if len(images) + len(own) > limit:
            dropped.append(c['name'])
            continue
        image_map[c['name']] = list(range(len(images) + 1, len(images) + len(own) + 1))
        images += own
    return images, image_map, dropped


def _label(name, image_map):
    nums = (image_map or {}).get(name)
    return f'{name} (giống ảnh mẫu {", ".join(map(str, nums))})' if nums else name


def scene_prompt(scene, characters, image_map=None):
    looks = {c['name']: c.get('look', '') for c in characters}
    present = _present(scene)
    parts = []
    if scene.get('continues'):
        parts.append('Cảnh này nối liền ngay cảnh trước: ảnh đính kèm cuối cùng của lượt này là khung hình đầu. '
                     'Bắt đầu video đúng từ ảnh khung hình đầu đó, giữ nguyên bố cục, ánh sáng, vị trí và trang phục nhân vật, '
                     'rồi tiếp tục hành động.')
    parts.append(scene['visual'])
    if scene.get('camera'):
        parts.append('Góc máy: ' + scene['camera'])
    if present:
        parts.append('Nhân vật trong cảnh:\n' + '\n'.join(
            f'- {_label(n, image_map)}: {looks[n]}' if looks.get(n) else f'- {_label(n, image_map)}' for n in present))
    if scene.get('dialogue'):
        parts.append('Lời thoại (nhân vật nói thành tiếng, tiếng Việt, khớp khẩu hình):\n' + '\n'.join(
            (f'{d["speaker"]} nói: «{d["line"]}»' if d.get('speaker') else f'«{d["line"]}»') for d in scene['dialogue']))
    else:
        parts.append('Không có lời thoại; chỉ có âm thanh và nhạc nền.')
    parts.append('Không hiển thị chữ hay phụ đề trong hình.')
    return '\n\n'.join(parts)


def continuity_notes(characters, image_map=None):
    if not characters:
        return ''
    notes = 'Hồ sơ nhân vật cố định, giữ đúng ngoại hình ở mọi cảnh:\n' + '\n'.join(
        f'- {c["name"]}: {c.get("look", "")}' for c in characters)
    if image_map:
        notes += '\nẢnh mẫu theo thứ tự đã gửi: ' + '; '.join(
            f'Ảnh mẫu {", ".join(map(str, nums))} là {name}' for name, nums in image_map.items()) + \
            '. Giữ đúng khuôn mặt, kiểu tóc và trang phục như ảnh của từng nhân vật.'
    return notes


def dialogue_text(scene):
    return '\n'.join(d['line'] for d in scene.get('dialogue', []))


def install(g):
    from fastapi import Depends, HTTPException
    from pydantic import BaseModel, Field

    class SplitRequest(BaseModel):
        script: str = Field(min_length=1, max_length=MAX_SCRIPT)
        scene_count: int | None = Field(default=None, ge=1, le=MAX_SCENES)

    class Line(BaseModel):
        speaker: str = Field(default='', max_length=200)
        line: str = Field(max_length=2000)

    class Scene(BaseModel):
        visual: str = Field(min_length=1, max_length=5000)
        characters: list[str] = Field(default=[], max_length=MAX_CHARACTERS)
        dialogue: list[Line] = Field(default=[], max_length=30)
        camera: str = Field(default='', max_length=500)
        continues: bool = False

    class Character(BaseModel):
        name: str = Field(min_length=1, max_length=200)
        look: str = Field(default='', max_length=2000)
        library_id: str | None = Field(default=None, max_length=100)

    class BatchRequest(BaseModel):
        characters: list[Character] = Field(default=[], max_length=MAX_CHARACTERS)
        scenes: list[Scene] = Field(min_length=1, max_length=MAX_SCENES)
        size: str = '1280x720'
        account_id: str | None = None
        resend_every: int = Field(default=0, ge=0, le=MAX_SCENES)

    app, member = g['app'], g['webauth'].require_role('member')

    @app.post('/admin/script/split')
    async def split(req: SplitRequest, _=Depends(member)):
        if not req.script.strip():
            raise HTTPException(400, 'Kịch bản đang trống')
        res = await g['chat_completions'](g['ChatRequest'](prompt=split_prompt(req.script, req.scene_count)), _=None)
        try:
            return parse_reply(res['choices'][0]['message']['content'] or '')
        except ValueError as exc:
            raise HTTPException(502, str(exc))

    @app.post('/admin/script/batch')
    def make_batch(req: BatchRequest, _=Depends(member)):
        chars = [c.model_dump() for c in req.characters]
        scenes = canonical_names([s.model_dump() for s in req.scenes], chars)
        scenes[0]['continues'] = False  # nothing before the first scene to continue from
        continues = [s['continues'] for s in scenes]
        lib = g.get('character_library')

        def images_for(c):
            # unknown or deleted library ids just mean "no images", not an error
            if not lib or not c.get('library_id') or c['library_id'] not in lib.items:
                return []
            return lib.images_data(c['library_id'])

        # a resend turn that also carries the first frame must stay within 8 attachments
        limit = MAX_REFERENCES - 1 if req.resend_every and any(continues) else MAX_REFERENCES
        images, image_map, dropped = gather_references(chars, scenes, images_for, limit)
        res = g['create_batch']({
            'continues': continues,
            'prompts': [scene_prompt(s, chars, image_map) for s in scenes],
            'dialogues': [dialogue_text(s) for s in scenes],
            'continuity_notes': continuity_notes(chars, image_map),
            'kind': 'video', 'size': req.size, 'duration': 10, 'concurrency': 1,
            'generation_mode': 'coherent', 'prompt_language': 'vi', 'account_id': req.account_id,
            'reference_images': images, 'reference_roles': ['character'] * len(images),
            'resend_every': req.resend_every if images else 0})
        return {**res, 'dropped': dropped}
