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
        '"dialogue":[{"speaker":"Tên","line":"câu nói"}],"camera":"góc máy, chuyển động máy"}]}\n\n'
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
        scenes.append({'visual': _s(sc['visual']), 'characters': names, 'dialogue': lines, 'camera': _s(sc.get('camera'))})
    if not scenes:
        raise ValueError(BAD_FORMAT)
    return {'characters': characters[:MAX_CHARACTERS], 'scenes': scenes[:MAX_SCENES]}


def scene_prompt(scene, characters):
    looks = {c['name']: c.get('look', '') for c in characters}
    present = list(dict.fromkeys(scene.get('characters', []) + [d['speaker'] for d in scene.get('dialogue', []) if d.get('speaker')]))
    parts = [scene['visual']]
    if scene.get('camera'):
        parts.append('Góc máy: ' + scene['camera'])
    if present:
        parts.append('Nhân vật trong cảnh:\n' + '\n'.join(f'- {n}: {looks[n]}' if looks.get(n) else f'- {n}' for n in present))
    if scene.get('dialogue'):
        parts.append('Lời thoại (nhân vật nói thành tiếng, tiếng Việt, khớp khẩu hình):\n' + '\n'.join(
            (f'{d["speaker"]} nói: «{d["line"]}»' if d.get('speaker') else f'«{d["line"]}»') for d in scene['dialogue']))
    else:
        parts.append('Không có lời thoại; chỉ có âm thanh và nhạc nền.')
    parts.append('Không hiển thị chữ hay phụ đề trong hình.')
    return '\n\n'.join(parts)


def continuity_notes(characters):
    if not characters:
        return ''
    return 'Hồ sơ nhân vật cố định, giữ đúng ngoại hình ở mọi cảnh:\n' + '\n'.join(
        f'- {c["name"]}: {c.get("look", "")}' for c in characters)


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

    class Character(BaseModel):
        name: str = Field(min_length=1, max_length=200)
        look: str = Field(default='', max_length=2000)

    class BatchRequest(BaseModel):
        characters: list[Character] = Field(default=[], max_length=MAX_CHARACTERS)
        scenes: list[Scene] = Field(min_length=1, max_length=MAX_SCENES)
        size: str = '1280x720'
        account_id: str | None = None
        reference_images: list[str] = []
        reference_roles: list[str] | None = None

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
        scenes = [s.model_dump() for s in req.scenes]
        return g['create_batch']({
            'prompts': [scene_prompt(s, chars) for s in scenes],
            'dialogues': [dialogue_text(s) for s in scenes],
            'continuity_notes': continuity_notes(chars),
            'kind': 'video', 'size': req.size, 'duration': 10, 'concurrency': 1,
            'generation_mode': 'coherent', 'prompt_language': 'vi', 'account_id': req.account_id,
            'reference_images': req.reference_images,
            'reference_roles': req.reference_roles or ['character'] * len(req.reference_images)})
