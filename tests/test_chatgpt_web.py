import base64
from pathlib import Path

import chatgpt_web as cw


def test_pick_reply_waits_for_a_new_answer():
    assert cw.pick_reply(1, ['old']) is None
    assert cw.pick_reply(1, ['old', 'new']) == 'new'
    assert cw.pick_reply(0, []) is None


def test_data_files_decode_images(tmp_path):
    raw = b'\xff\xd8jpegbytes'
    url = 'data:image/jpeg;base64,' + base64.b64encode(raw).decode()
    png = 'data:image/png;base64,' + base64.b64encode(b'png').decode()
    paths = cw.data_files([url, png], str(tmp_path))
    assert [Path(p).suffix for p in paths] == ['.jpg', '.png']
    assert Path(paths[0]).read_bytes() == raw


def test_check_messages():
    import pytest
    with pytest.raises(cw.ChatGPTError, match='xác minh'):
        cw._check({'challenge': True, 'box': True})
    with pytest.raises(cw.ChatGPTError, match='đăng nhập'):
        cw._check({'box': True, 'login': True})
    cw._check({'box': True})
