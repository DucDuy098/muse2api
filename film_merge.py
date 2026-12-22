"""Merge library videos into one film with subtitles (ffmpeg, one job at a time)."""
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

VIDEO_EXTS = ('.mp4', '.webm', '.mov')
CROSSFADE = 0.5
MAX_SCENES = 100
MAX_TRIM = 5
NORMALIZE_V = ('scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,'
               'setsar=1,fps=24,format=yuv420p,setpts=PTS-STARTPTS')
NORMALIZE_A = 'aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,asetpts=PTS-STARTPTS'
SUB_STYLE = "FontName=Arial,FontSize={size},Outline=2"


def scene_lengths(scenes):
    return [s['duration'] - s['trim_start'] - s['trim_end'] for s in scenes]


def _ts(t):
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def build_srt(scenes, crossfade):
    cues, start = [], 0.0
    lengths = scene_lengths(scenes)
    for i, (s, length) in enumerate(zip(scenes, lengths)):
        begin = start - i * crossfade
        # stop before the crossfade into the next scene so two cues never overlap
        shown = length - (crossfade if i < len(lengths) - 1 else 0)
        lines = [x.strip() for x in (s.get('text') or '').splitlines() if x.strip()]
        for k, line in enumerate(lines):
            step = shown / len(lines)
            cues.append((begin + k * step, begin + (k + 1) * step, line))
        start += length
    return ''.join(f"{n}\n{_ts(a)} --> {_ts(b)}\n{t}\n" + ('\n' if n < len(cues) else '')
                   for n, (a, b, t) in enumerate(cues, 1))


def validate_scenes(media_dir, scenes):
    if not isinstance(scenes, list) or not 1 <= len(scenes) <= MAX_SCENES:
        raise ValueError(f'Chọn từ 1 đến {MAX_SCENES} cảnh')
    root = Path(media_dir).resolve()
    for s in scenes:
        name = s.get('name')
        if not isinstance(name, str) or Path(name).name != name or '/' in name or '\\' in name or '..' in name:
            raise ValueError(f'Tên file không hợp lệ: {name}')
        if Path(name).suffix.lower() not in VIDEO_EXTS:
            raise ValueError(f'Không phải video: {name}')
        if not (root / name).is_file():
            raise ValueError(f'Không tìm thấy video: {name}')
        for key in ('trim_start', 'trim_end'):
            v = s.get(key, 0)
            if not isinstance(v, (int, float)) or not 0 <= v <= MAX_TRIM:
                raise ValueError(f'Cắt đầu/cuối phải từ 0 đến {MAX_TRIM} giây')


def check_length(scene, crossfade):
    length = scene['duration'] - scene['trim_start'] - scene['trim_end']
    if length < 1 or length <= crossfade:
        raise ValueError(f'Cảnh {scene["name"]} còn quá ngắn sau khi cắt')


def ffmpeg_exe():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which('ffmpeg')


def probe(ff, path):
    err = subprocess.run([ff, '-hide_banner', '-i', str(path)], capture_output=True, text=True,
                         encoding='utf-8', errors='replace').stderr
    m = re.search(r'Duration: (\d+):(\d+):(\d+(?:\.\d+)?)', err)
    if not m or 'Video:' not in err:
        raise RuntimeError(f'Không đọc được video: {Path(path).name}')
    h, mi, s = m.groups()
    return int(h) * 3600 + int(mi) * 60 + float(s), bool(re.search(r'Stream #\S+.*Audio:', err))


def last_frame(ff, path):
    """JPEG data URL of the frame 0.1s before the end (the very last decoded frame can be black/partial)."""
    import base64
    out = subprocess.run([ff, '-v', 'error', '-sseof', '-0.1', '-i', str(path), '-frames:v', '1', '-q:v', '3',
                          '-f', 'image2', '-c:v', 'mjpeg', 'pipe:1'], capture_output=True)
    if out.returncode != 0 or not out.stdout.startswith(b'\xff\xd8'):
        raise RuntimeError(f'Không lấy được khung hình cuối của {Path(path).name}')
    return 'data:image/jpeg;base64,' + base64.b64encode(out.stdout).decode()


def _output_name(media_dir):
    base = time.strftime('phim_%Y%m%d_%H%M')
    name, n = base + '.mp4', 1
    while (Path(media_dir) / name).exists():
        n += 1
        name = f'{base}_{n}.mp4'
    return name


def merge(ff, media_dir, scenes, crossfade, subtitle_mode, srt_text, on_progress):
    media_dir = str(Path(media_dir).resolve())
    scenes = [dict(s) for s in scenes]
    audio = []
    for s in scenes:
        s['duration'], has_audio = probe(ff, os.path.join(media_dir, s['name']))
        audio.append(has_audio)
    from viral_cover import probe_info
    first = probe_info(ff, os.path.join(media_dir, scenes[0]['name']))
    vertical = first['height'] > first['width']  # the first scene decides; other shapes are padded to fit
    normalize_v = NORMALIZE_V.format(w=720 if vertical else 1280, h=1280 if vertical else 720)
    cf = CROSSFADE if crossfade and len(scenes) > 1 else 0.0
    lengths = scene_lengths(scenes)
    for s in scenes:
        check_length(s, cf)
    total = sum(lengths) - cf * (len(scenes) - 1)
    srt = srt_text if srt_text and srt_text.strip() else build_srt(scenes, cf)
    use_subs = subtitle_mode in ('burn', 'soft') and bool(srt.strip())

    args, filters, idx = [ff, '-hide_banner', '-y', '-nostats', '-progress', 'pipe:1'], [], 0
    for i, (s, length) in enumerate(zip(scenes, lengths)):
        args += ['-ss', f'{s["trim_start"]:.3f}', '-t', f'{length:.3f}', '-i', os.path.join(media_dir, s['name'])]
        filters.append(f'[{idx}:v]{normalize_v}[v{i}]')
        if audio[i]:
            filters.append(f'[{idx}:a]{NORMALIZE_A}[a{i}]')
            idx += 1
        else:
            idx += 1
            args += ['-f', 'lavfi', '-t', f'{length:.3f}', '-i', 'anullsrc=r=48000:cl=stereo']
            filters.append(f'[{idx}:a]{NORMALIZE_A}[a{i}]')
            idx += 1
    n = len(scenes)
    if cf:
        v, a, offset = 'v0', 'a0', 0.0
        for i in range(1, n):
            offset += lengths[i - 1] - cf
            filters.append(f'[{v}][v{i}]xfade=transition=fade:duration={cf}:offset={offset:.3f}[x{i}]')
            filters.append(f'[{a}][a{i}]acrossfade=d={cf}[y{i}]')
            v, a = f'x{i}', f'y{i}'
    else:
        filters.append(''.join(f'[v{i}][a{i}]' for i in range(n)) + f'concat=n={n}:v=1:a=1[vc][ac]')
        v, a = 'vc', 'ac'
    if use_subs and subtitle_mode == 'burn':
        # ponytail: relative srt path via cwd, avoids escaping Windows "C:\" inside the filter graph
        # libass scales FontSize by frame height, so 12 on 1280 looks like 22 on 720
        style = SUB_STYLE.format(size=12 if vertical else 22)
        filters.append(f"[{v}]subtitles=subs.srt:force_style='{style}'[vo]")
        v = 'vo'
    args += ['-filter_complex', ';'.join(filters), '-map', f'[{v}]', '-map', f'[{a}]']
    if use_subs and subtitle_mode == 'soft':
        args[args.index('-filter_complex'):args.index('-filter_complex')] = ['-i', 'subs.srt']
        args += ['-map', f'{idx}:s', '-c:s', 'mov_text', '-metadata:s:s:0', 'language=vie']
    args += ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '160k',
             '-movflags', '+faststart', 'out.mp4']

    with tempfile.TemporaryDirectory(dir=media_dir, prefix='.film_') as tmp:
        if use_subs:
            Path(tmp, 'subs.srt').write_text(srt, encoding='utf-8')
        with open(os.path.join(tmp, 'ffmpeg.log'), 'w+', encoding='utf-8', errors='replace') as log:
            proc = subprocess.Popen(args, cwd=tmp, stdout=subprocess.PIPE, stderr=log, text=True,
                                    encoding='utf-8', errors='replace')
            for line in proc.stdout:
                if line.startswith('out_time_us=') and line[12:].strip().isdigit() and total:
                    on_progress(min(1.0, int(line[12:]) / 1e6 / total))
            if proc.wait() != 0:
                log.seek(0)
                tail = [x for x in log.read().splitlines() if x.strip()][-1:] or ['ffmpeg lỗi']
                raise RuntimeError('Ghép phim lỗi: ' + tail[0])
        name = _output_name(media_dir)
        os.replace(os.path.join(tmp, 'out.mp4'), os.path.join(media_dir, name))
        if srt.strip():
            Path(media_dir, name).with_suffix('.srt').write_text(srt, encoding='utf-8')
    on_progress(1.0)
    return name


def install(g):
    from typing import Literal
    from fastapi import Depends, HTTPException
    from pydantic import BaseModel, Field

    class FilmScene(BaseModel):
        name: str
        text: str = Field(default='', max_length=5000)
        trim_start: float = 0
        trim_end: float = 0

    class FilmRequest(BaseModel):
        scenes: list[FilmScene]
        crossfade: bool = False
        subtitle_mode: Literal['burn', 'soft', 'none'] = 'burn'
        srt: str | None = Field(default=None, max_length=1_000_000)

    app, media_dir = g['app'], g['CFG'].media_dir
    member = g['webauth'].require_role('member')
    jobs, lock = {}, threading.Lock()  # ponytail: in-memory, lost on restart; fine for one merge at a time

    def worker(jid, ff, scenes, req):
        def progress(p):
            jobs[jid]['progress'] = round(p, 3)
        try:
            name = merge(ff, media_dir, scenes, req.crossfade, req.subtitle_mode, req.srt, progress)
            jobs[jid].update(status='done', progress=1.0, filename=name, url=g['media_url'](name))
        except Exception as exc:
            jobs[jid].update(status='error', error=str(exc) or type(exc).__name__)

    @app.post('/admin/films')
    def create_film(req: FilmRequest, _=Depends(member)):
        ff = ffmpeg_exe()
        if not ff:
            raise HTTPException(503, 'Chưa có ffmpeg. Chạy lại 01_CAI_DAT.bat để cài')
        scenes = [s.model_dump() for s in req.scenes]
        try:
            validate_scenes(media_dir, scenes)
            cf = CROSSFADE if req.crossfade and len(scenes) > 1 else 0.0
            for s in scenes:
                check_length({**s, 'duration': probe(ff, os.path.join(media_dir, s['name']))[0]}, cf)
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(400, str(exc))
        with lock:
            if any(j['status'] == 'running' for j in jobs.values()):
                raise HTTPException(409, 'Đang ghép một phim khác, chờ xong rồi thử lại')
            jid = uuid.uuid4().hex[:12]
            jobs[jid] = {'id': jid, 'status': 'running', 'progress': 0.0}
        threading.Thread(target=worker, args=(jid, ff, scenes, req), daemon=True).start()
        return {'id': jid}

    @app.get('/admin/films/{jid}')
    def film_status(jid: str, _=Depends(member)):
        if jid not in jobs:
            raise HTTPException(404, 'Không tìm thấy lượt ghép')
        return jobs[jid]
