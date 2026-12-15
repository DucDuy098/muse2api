import json

import pytest

from script_scenes import split_prompt, parse_reply, scene_prompt, continuity_notes, dialogue_text

CHARS = [{'name': 'Phong Ca', 'look': 'thanh niên 20 tuổi, tóc đuôi ngựa, áo xanh lam'},
         {'name': 'Hắc Hổ', 'look': 'tướng 45 tuổi, râu rậm, giáp đen đỏ'}]
REPLY = {'characters': CHARS, 'scenes': [
    {'visual': 'Quân giặc tràn vào chợ', 'characters': ['Hắc Hổ'],
     'dialogue': [{'speaker': 'Hắc Hổ', 'line': 'Làng này từ nay nộp cống gấp đôi.'}], 'camera': 'toàn cảnh'},
    {'visual': 'Phong Ca rút kiếm', 'characters': ['Phong Ca', 'Lão Ăn Mày'], 'dialogue': [], 'camera': ''}]}


def test_split_prompt_mentions_json_and_count():
    p = split_prompt('Truyện ngắn', 12)
    assert 'JSON' in p and '12' in p and 'Truyện ngắn' in p
    assert 'tự quyết' in split_prompt('x', None)


def test_parse_fenced_json_with_chatter():
    text = 'Đây là kịch bản của bạn:\n```json\n' + json.dumps(REPLY, ensure_ascii=False) + '\n```\nChúc vui!'
    out = parse_reply(text)
    assert [c['name'] for c in out['characters']] == ['Phong Ca', 'Hắc Hổ']
    assert out['scenes'][0]['dialogue'][0] == {'speaker': 'Hắc Hổ', 'line': 'Làng này từ nay nộp cống gấp đôi.'}
    assert out['scenes'][1]['camera'] == ''


def test_parse_normalizes_and_drops_empty_lines():
    raw = {'scenes': [{'visual': '  Cảnh  ', 'dialogue': [{'speaker': 'A', 'line': ' '}, {'line': 'Chào'}]}]}
    out = parse_reply(json.dumps(raw))
    assert out['characters'] == []
    assert out['scenes'][0] == {'visual': 'Cảnh', 'characters': [], 'camera': '', 'continues': False,
                                'dialogue': [{'speaker': '', 'line': 'Chào'}]}


def test_parse_continues_flag_first_scene_never_continues():
    raw = {'scenes': [{'visual': 'A', 'continues': True}, {'visual': 'B', 'continues': 'true'}, {'visual': 'C'}]}
    assert [s['continues'] for s in parse_reply(json.dumps(raw))['scenes']] == [False, True, False]
    assert '"continues"' in split_prompt('x', None)


def test_scene_prompt_first_frame_instruction():
    s = {**REPLY['scenes'][1], 'continues': True}
    assert 'khung hình đầu' in scene_prompt(s, CHARS) and 'khung hình đầu' not in scene_prompt(REPLY['scenes'][1], CHARS)


def test_parse_rejects_garbage():
    for bad in ['Xin lỗi, tôi không thể làm việc này.', '{"scenes": []}', '{"scenes": "abc"}', '{bad json}',
                json.dumps({'scenes': [{'visual': ''}]})]:
        with pytest.raises(ValueError, match='không đúng định dạng'):
            parse_reply(bad)


def test_scene_prompt_includes_present_characters_and_dialogue():
    p = scene_prompt(REPLY['scenes'][0], CHARS)
    assert 'Quân giặc tràn vào chợ' in p and 'toàn cảnh' in p
    assert 'giáp đen đỏ' in p and 'áo xanh lam' not in p
    assert 'Hắc Hổ nói: «Làng này từ nay nộp cống gấp đôi.»' in p


def test_scene_prompt_unknown_character():
    p = scene_prompt(REPLY['scenes'][1], CHARS)
    assert 'áo xanh lam' in p and 'Lão Ăn Mày' in p


def test_scene_prompt_no_dialogue():
    assert 'Không có lời thoại' in scene_prompt(REPLY['scenes'][1], CHARS)


def test_gather_references_prefers_frequent_characters_and_caps_at_8():
    from script_scenes import gather_references
    chars = [{'name': n} for n in 'ABCDE']
    scenes = [{'characters': ['E'], 'dialogue': []}] * 3 + [{'characters': ['A', 'B'], 'dialogue': [{'speaker': 'C', 'line': 'x'}]}]
    imgs = {'A': ['a1', 'a2'], 'B': ['b1', 'b2'], 'C': ['c1', 'c2'], 'D': ['d1', 'd2'], 'E': ['e1', 'e2']}
    images, image_map, dropped = gather_references(chars, scenes, lambda c: imgs[c['name']])
    assert images == ['e1', 'e2', 'a1', 'a2', 'b1', 'b2', 'c1', 'c2']
    assert image_map == {'E': [1, 2], 'A': [3, 4], 'B': [5, 6], 'C': [7, 8]}
    assert dropped == ['D']
    assert gather_references(chars, scenes, lambda c: []) == ([], {}, [])
    images, _, dropped = gather_references(chars, scenes, lambda c: imgs[c['name']], limit=7)
    assert len(images) == 6 and dropped == ['C', 'D']


def test_image_labels_in_notes_and_scene_prompt():
    image_map = {'Phong Ca': [1, 2]}
    assert 'Phong Ca (giống ảnh mẫu 1, 2): thanh niên 20 tuổi' in scene_prompt(REPLY['scenes'][1], CHARS, image_map)
    notes = continuity_notes(CHARS, image_map)
    assert 'Ảnh mẫu 1, 2 là Phong Ca' in notes and 'Hắc Hổ: tướng' in notes


def test_continuity_and_dialogue_text():
    notes = continuity_notes(CHARS)
    assert 'Phong Ca: thanh niên 20 tuổi' in notes and 'Hắc Hổ: tướng 45 tuổi' in notes
    assert continuity_notes([]) == ''
    scene = {'dialogue': [{'speaker': 'A', 'line': 'Một'}, {'speaker': 'B', 'line': 'Hai'}]}
    assert dialogue_text(scene) == 'Một\nHai'
