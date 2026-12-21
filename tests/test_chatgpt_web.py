import base64

import chatgpt_web as cw


def test_pick_reply_waits_for_a_new_answer():
    assert cw.pick_reply(1, ['old']) is None
    assert cw.pick_reply(1, ['old', 'new']) == 'new'
    assert cw.pick_reply(0, []) is None


def test_image_payload_keeps_bytes_and_type():
    raw = b'\xff\xd8jpegbytes'
    url = 'data:image/jpeg;base64,' + base64.b64encode(raw).decode()
    png = 'data:image/png;base64,' + base64.b64encode(b'png').decode()
    out = cw.image_payload([url, png])
    assert [(x['name'], x['mime']) for x in out] == [('image_1.jpg', 'image/jpeg'), ('image_2.png', 'image/png')]
    assert base64.b64decode(out[0]['b64']) == raw


def test_headless_server_asks_for_the_pc_tunnel(monkeypatch):
    import pytest
    monkeypatch.setattr(cw, '_alive', lambda: False)
    monkeypatch.setattr(cw, 'can_launch', lambda: False)
    with pytest.raises(cw.ChatGPTError, match='ssh -N -R 19211:127.0.0.1:19211'):
        cw._launch()


def test_check_messages():
    import pytest
    with pytest.raises(cw.ChatGPTError, match='xác minh'):
        cw._check({'challenge': True, 'box': True})
    with pytest.raises(cw.ChatGPTError, match='đăng nhập'):
        cw._check({'box': True, 'login': True})
    cw._check({'box': True})


def test_docker_gateway_reads_default_route(tmp_path):
    route = tmp_path / 'route'
    route.write_text('Iface\tDestination\tGateway\tFlags\n'
                     'eth0\t0001000A\t00000000\t0001\n'
                     'eth0\t00000000\t0101000A\t0003\n')
    assert cw.docker_gateway(str(route)) == '10.0.1.1'
    assert cw.docker_gateway(str(tmp_path / 'missing')) is None


def test_image_payload_names_video_as_file():
    out = cw.image_payload(['data:image/png;base64,AAA', 'data:video/mp4;base64,BBB'])
    assert [(x['name'], x['mime'], x['b64']) for x in out] == [('image_1.png', 'image/png', 'AAA'), ('file_2.mp4', 'video/mp4', 'BBB')]
