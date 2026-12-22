import re
import subprocess

import pytest

from film_merge import build_srt, validate_scenes, ffmpeg_exe, probe, merge


def sc(name, text='', a=0, b=0, d=10):
    return {'name': name, 'text': text, 'trim_start': a, 'trim_end': b, 'duration': d}


def test_srt_even_split():
    assert build_srt([sc('a.mp4', 'Câu một\nCâu hai')], 0) == (
        "1\n00:00:00,000 --> 00:00:05,000\nCâu một\n\n2\n00:00:05,000 --> 00:00:10,000\nCâu hai\n")


def test_srt_offsets_with_trim_and_crossfade():
    out = build_srt([sc('a.mp4', 'A', 1, 1), sc('b.mp4', 'B')], 0.5)
    # scene A's subtitle ends where the crossfade into B starts, so cues never overlap
    assert "00:00:00,000 --> 00:00:07,500\nA" in out
    assert "00:00:07,500 --> 00:00:17,500\nB" in out


def test_srt_skips_empty_scenes():
    assert build_srt([sc('a.mp4', '  \n'), sc('b.mp4', 'X')], 0) == "1\n00:00:10,000 --> 00:00:20,000\nX\n"


def test_validate_rejects_bad_names(tmp_path):
    (tmp_path / 'ok.mp4').write_bytes(b'x')
    for bad in ['../x.mp4', 'sub/ok.mp4', 'missing.mp4', 'ok.png']:
        with pytest.raises(ValueError):
            validate_scenes(str(tmp_path), [sc(bad)])
    with pytest.raises(ValueError):
        validate_scenes(str(tmp_path), [sc('ok.mp4', a=6)])
    with pytest.raises(ValueError):
        validate_scenes(str(tmp_path), [])
    validate_scenes(str(tmp_path), [sc('ok.mp4')])


# ---- ffmpeg integration ----
FF = ffmpeg_exe()
needs_ff = pytest.mark.skipif(FF is None, reason='ffmpeg not available')


@pytest.fixture
def clips(tmp_path):
    def make(name, args):
        subprocess.run([FF, '-v', 'error', '-y', *args, '-t', '2', str(tmp_path / name)], check=True)
    make('c1.mp4', ['-f', 'lavfi', '-i', 'testsrc=size=640x360:rate=30', '-f', 'lavfi', '-i', 'sine=frequency=440',
                    '-shortest', '-pix_fmt', 'yuv420p'])
    make('c2.mp4', ['-f', 'lavfi', '-i', 'testsrc2=size=1280x720:rate=24', '-pix_fmt', 'yuv420p'])  # no audio
    return ['c1.mp4', 'c2.mp4']


def scenes(names, text=''):
    return [sc(n, text, d=2) for n in names]


def run(tmp_path, names, crossfade=False, mode='none', text='', srt=None):
    return merge(FF, str(tmp_path), scenes(names, text), crossfade, mode, srt, lambda p: None)


@needs_ff
def test_merge_concat_and_soft_subs(tmp_path, clips):
    name = run(tmp_path, clips, mode='soft', text='Xin chào')
    dur, has_audio = probe(FF, str(tmp_path / name))
    assert re.fullmatch(r'phim_\d{8}_\d{4}(_\d+)?\.mp4', name)
    assert abs(dur - 4) < 0.3 and has_audio
    assert (tmp_path / name).with_suffix('.srt').read_text('utf-8').startswith('1\n')


@needs_ff
def test_merge_crossfade_shortens(tmp_path, clips):
    dur, _ = probe(FF, str(tmp_path / run(tmp_path, clips, crossfade=True)))
    assert abs(dur - 3.5) < 0.3


@needs_ff
def test_merge_burn_subtitles(tmp_path, clips):
    name = run(tmp_path, clips, crossfade=True, mode='burn', text='Một kiếm đúng')
    info = subprocess.run([FF, '-i', str(tmp_path / name)], capture_output=True, text=True).stderr
    assert 'yuv420p' in info  # 4:4:4 output does not play in browsers/phones


@needs_ff
def test_merge_clip_without_audio(tmp_path, clips):
    dur, has_audio = probe(FF, str(tmp_path / run(tmp_path, ['c2.mp4', 'c1.mp4'])))
    assert has_audio and abs(dur - 4) < 0.3


@needs_ff
def test_merge_uses_given_srt(tmp_path, clips):
    srt = "1\n00:00:00,000 --> 00:00:01,000\nTừ file\n"
    name = run(tmp_path, clips, mode='soft', srt=srt)
    assert 'Từ file' in (tmp_path / name).with_suffix('.srt').read_text('utf-8')


@needs_ff
def test_last_frame_is_end_of_clip(tmp_path):
    import base64
    from film_merge import last_frame
    # 1s red then 1s blue: the last frame must be blue
    subprocess.run([FF, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=red:s=64x64:r=24:d=1', '-f', 'lavfi',
                    '-i', 'color=blue:s=64x64:r=24:d=1', '-filter_complex', '[0][1]concat=n=2:v=1:a=0',
                    '-pix_fmt', 'yuv420p', str(tmp_path / 'rb.mp4')], check=True)
    url = last_frame(FF, str(tmp_path / 'rb.mp4'))
    assert url.startswith('data:image/jpeg;base64,')
    jpg = tmp_path / 'f.jpg'
    jpg.write_bytes(base64.b64decode(url.partition(',')[2]))
    rgb = subprocess.run([FF, '-v', 'error', '-i', str(jpg), '-vf', 'scale=1:1', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
                         capture_output=True, check=True).stdout
    r, g, b = rgb[:3]
    assert b > 150 and r < 80
    with pytest.raises(RuntimeError):
        (tmp_path / 'bad.mp4').write_bytes(b'junk')
        last_frame(FF, str(tmp_path / 'bad.mp4'))


@needs_ff
def test_merge_failure_leaves_no_file(tmp_path, clips):
    (tmp_path / 'bad.mp4').write_bytes(b'not a video')
    with pytest.raises(RuntimeError):
        run(tmp_path, ['c1.mp4', 'bad.mp4'])
    assert not list(tmp_path.glob('phim_*'))


@needs_ff
def test_merge_keeps_vertical_frame(tmp_path, clips):
    from viral_cover import probe_info
    for n in ('v1.mp4', 'v2.mp4'):
        subprocess.run([FF, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=red:s=720x1280:r=24', '-t', '2',
                        '-pix_fmt', 'yuv420p', str(tmp_path / n)], check=True)
    size = lambda names, **k: [probe_info(FF, tmp_path / run(tmp_path, names, **k))[x] for x in ('width', 'height')]
    assert size(['v1.mp4', 'v2.mp4'], crossfade=True, mode='burn', text='Ủa… ngày đầu mà?') == [720, 1280]
    assert size(['v1.mp4', 'c1.mp4']) == [720, 1280]  # mixed: the first scene decides
    assert size(['c1.mp4', 'v1.mp4']) == [1280, 720]
