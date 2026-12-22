"""Cover Viral: measure a reference video with ffmpeg (no guessing), let Muse read the frames and
write a tiered image-to-video prompt per <=10s segment, generate each segment from its source
first frame, then assemble the clips back to the source timing.

Method follows the 4 steps: machine-measured numbers -> read 10% grid coordinates and flaws ->
pick the prompt tier by shot type -> avoid Muse's known limits (10s cap, ASCII file names,
explicit sound layer, 720p/24fps ceiling)."""
import asyncio
import base64
import json
import math
import re
import shutil
import statistics
import subprocess
import threading
import time
import uuid
from array import array
from pathlib import Path

MAX_UPLOAD = 300 * 1024 * 1024
MAX_DURATION = 90.0
MAX_SEG = 10.0
MIN_SEG = 2.0
CUT_SCORE = 0.3          # ffmpeg scene score that counts as a hard cut
STRONG_MOTION = 0.02     # ponytail: mean scene score above this guesses "strong motion"; user can override per segment
SHEET_FPS = 2
BURST_FPS = 12           # dense sheet around fast moments: a 0.5s wheel turn is 1 tile at 2/s, 6 tiles here
BURST_PAD = 0.5          # seconds kept before and after a fast moment
BURST_MIN = 0.04         # ponytail: scene-score floor for a fast moment, picked by eye; tune on real clips
MAX_BURSTS = 2           # dense sheets per segment (each is one more image for Muse)
VIDEO_EXTS = {'.mp4', '.mov', '.webm', '.m4v'}
TIERS = ('micro', 'strong')
VAGUE_WORDS = ('cao cấp', 'sang trọng', 'tuyệt đẹp', 'điện ảnh', 'đầy cảm xúc', 'mượt mà', 'siêu thực', '8k',
               'đẹp lung linh', 'ấn tượng', 'cinematic', 'stunning', 'breathtaking', 'masterpiece', 'ultra realistic',
               'hyper realistic', 'beautiful', 'amazing', 'epic', 'high quality')
FILE_RE = re.compile(r'^[a-z0-9_]+\.(jpg|png|mp4|mov|webm|m4v|mp3|wav|m4a|aac|ogg)$')
AUDIO_EXTS = {'.mp3', '.wav', '.m4a', '.aac', '.ogg'}
MAX_VOICE = 30 * 1024 * 1024
PID_RE = re.compile(r'^[a-f0-9]{12}$')


# ---------------- measuring ----------------

def run(ff, args, binary=False, cwd=None):
    out = subprocess.run([ff, '-hide_banner', '-nostdin', '-v', 'error', *args], capture_output=True, cwd=cwd)
    if out.returncode != 0:
        tail = [x for x in out.stderr.decode('utf-8', 'replace').splitlines() if x.strip()][-1:] or ['ffmpeg lỗi']
        raise RuntimeError('ffmpeg: ' + tail[0])
    return out.stdout if binary else out.stdout.decode('utf-8', 'replace')


def parse_info(err):
    """Read `ffmpeg -i` banner: real size (after rotation), fps, exact duration, streams."""
    dur = re.search(r'Duration: (\d+):(\d+):(\d+(?:\.\d+)?)', err)
    video = re.search(r'Stream #\S+.*?Video: (\w+).*?, (\d{2,5})x(\d{2,5})[^\n]*', err)
    if not dur or not video:
        raise ValueError('Không đọc được video (file hỏng hoặc không có hình)')
    h, m, s = dur.groups()
    width, height = int(video.group(2)), int(video.group(3))
    fps = re.search(r'(\d+(?:\.\d+)?) fps', video.group(0))
    rot = re.search(r'rotation of (-?\d+(?:\.\d+)?) degrees', err)
    rotation = round(float(rot.group(1))) if rot else 0
    if abs(rotation) % 180 == 90:  # ffmpeg autorotates on decode; report what the viewer sees
        width, height = height, width
    audio = re.search(r'Stream #\S+.*?Audio: (\w+)', err)
    return {'duration': round(int(h) * 3600 + int(m) * 60 + float(s), 3), 'width': width, 'height': height,
            'fps': float(fps.group(1)) if fps else None, 'video_codec': video.group(1),
            'has_audio': bool(audio), 'audio_codec': audio.group(1) if audio else None, 'rotation': rotation}


def probe_info(ff, path):
    err = subprocess.run([ff, '-hide_banner', '-nostdin', '-i', str(path)], capture_output=True,
                         text=True, encoding='utf-8', errors='replace').stderr
    return parse_info(err)


def parse_scene_scores(text):
    """`metadata=print` output -> [(t, score)] per frame."""
    out, t = [], None
    for line in text.splitlines():
        m = re.search(r'pts_time:(-?[\d.]+)', line)
        if m:
            t = float(m.group(1))
            continue
        m = re.search(r'lavfi\.scene_score=([\d.]+)', line)
        if m and t is not None:
            out.append((t, float(m.group(1))))
            t = None
    return out


def scene_scores(ff, path):
    proc = subprocess.run([ff, '-hide_banner', '-nostdin', '-i', str(path), '-an', '-vf',
                           "scale=320:-2,select='gte(scene\\,0)',metadata=print", '-f', 'null', '-'],
                          capture_output=True, text=True, encoding='utf-8', errors='replace')
    return parse_scene_scores(proc.stderr)


def detect_cuts(scores, threshold=CUT_SCORE, min_gap=0.5):
    cuts = []
    for t, s in scores:
        if s >= threshold and t > 0.2 and (not cuts or t - cuts[-1] >= min_gap):
            cuts.append(round(t, 2))
    return cuts


def motion_level(scores, start=0.0, end=math.inf):
    """Mean frame-difference score inside [start, end), hard cuts excluded."""
    vals = [s for t, s in scores if start <= t < end and s < CUT_SCORE]
    return round(sum(vals) / len(vals), 4) if vals else 0.0


def analyze_audio(pcm, rate=16000, hop=0.01, limit=MAX_DURATION):
    """Energy envelope from 16 kHz mono s16le: silence, tempo estimate, strong onset peaks (dB rise)."""
    a = array('h')
    a.frombytes(pcm[:min(len(pcm), int(limit * rate) * 2) // 2 * 2])
    step = int(rate * hop)
    env = []
    for i in range(0, len(a) - step + 1, step):
        e = sum(x * x for x in a[i:i + step]) / step
        env.append(10 * math.log10(e / 32768 ** 2 + 1e-10))
    if not env or max(env) < -50:
        return {'silent': True, 'bpm': None, 'beat': None, 'peaks': [], 'mean_db': round(sum(env) / len(env), 1) if env else None}
    floor = max(env) - 45
    onset = [0.0] + [max(0.0, env[i] - env[i - 1]) if env[i] > floor else 0.0 for i in range(1, len(env))]
    bpm = None
    lo, hi = round(60 / 180 / hop), round(60 / 60 / hop)
    if len(onset) > hi * 3:
        ac = {lag: sum(onset[i] * onset[i + lag] for i in range(len(onset) - lag)) / (len(onset) - lag)
              for lag in range(lo - 1, hi + 2)}
        best = max(range(lo, hi + 1), key=lambda lag: ac[lag])
        mean = sum(ac[lag] for lag in range(lo, hi + 1)) / (hi - lo + 1)
        if mean > 0 and ac[best] / mean >= 1.3:
            y0, y1, y2 = ac[best - 1], ac[best], ac[best + 1]
            den = y0 - 2 * y1 + y2
            lag = best + (0.5 * (y0 - y2) / den if den else 0)  # parabolic peak for a fractional lag
            bpm = round(60 / (lag * hop), 1)
    env = [max(v, floor) for v in env]  # rise is measured against the audible floor, not digital silence
    prefix = [0.0]
    for v in env:
        prefix.append(prefix[-1] + v)
    win = int(0.5 / hop)
    cand = []
    for i in range(win, len(env)):
        rise = env[i] - (prefix[i] - prefix[i - win]) / win
        if rise > 6 and env[i] >= max(env[max(0, i - 10):i + 11]):
            cand.append((rise, i))
    peaks = []
    for rise, i in sorted(cand, reverse=True):
        if all(abs(i - j) * hop >= 0.25 for _, j in peaks):
            peaks.append((rise, i))
        if len(peaks) >= 12:
            break
    return {'silent': False, 'bpm': bpm, 'beat': round(60 / bpm, 3) if bpm else None,
            'peaks': [{'t': round(i * hop, 2), 'db': round(r, 1)} for r, i in sorted(peaks, key=lambda p: p[1])],
            'mean_db': round(sum(env) / len(env), 1)}


def plan_segments(duration, cuts, max_len=MAX_SEG):
    """Split into <=10s parts, preferring the original cut points; a long single shot is split evenly
    and its later parts are marked `continues` so the prompt carries the subject lock over."""
    segs, start = [], 0.0
    while duration - start > max_len + 1e-6:
        inside = [c for c in cuts if start + MIN_SEG <= c <= start + max_len]
        if inside:
            end, cont = inside[-1], False
        else:
            n = math.ceil((duration - start) / max_len)
            end, cont = start + (duration - start) / n, True
        segs.append({'start': round(start, 2), 'end': round(end, 2), 'cut_after': not cont})
        start = end
    segs.append({'start': round(start, 2), 'end': round(duration, 2), 'cut_after': True})
    return [{'start': s['start'], 'end': s['end'], 'continues': i > 0 and not segs[i - 1]['cut_after']}
            for i, s in enumerate(segs)]


def guess_tier(scores, cuts, seg):
    has_cut = any(seg['start'] < c < seg['end'] for c in cuts)
    return 'strong' if has_cut or motion_level(scores, seg['start'], seg['end']) > STRONG_MOTION else 'micro'


def extract_frames(ff, src, out_dir):
    run(ff, ['-i', str(src), '-vf', f'fps={SHEET_FPS},scale=360:-2', '-q:v', '5', str(out_dir / 'f_%04d.jpg')])
    names = sorted(p.name for p in out_dir.glob('f_*.jpg'))
    return [{'name': n, 't': round(k / SHEET_FPS, 2)} for k, n in enumerate(names)]


def segment_sheet(ff, src, out, start, length, fps=SHEET_FPS, width=240, max_cols=5):
    n = max(1, math.ceil(length * fps))
    cols = min(max_cols, n)
    rows = math.ceil(n / cols)
    run(ff, ['-ss', f'{start:.3f}', '-t', f'{length:.3f}', '-i', str(src), '-vf',
             f'fps={fps},scale={width}:-2,tile={cols}x{rows}', '-frames:v', '1', '-q:v', '4', '-y', str(out)])


LOOK_MAX_TILES = 48  # one look sheet; at 30 khung/giây that is 1.6s


def look_sheet(ff, src, out, start, length, fps, width=240, cols=8, label=None):
    """Dense sheet with each tile's time printed top-left (source seconds, or `label` + offset into the sheet),
    for asking about exact frames."""
    n = max(1, math.ceil(length * fps))
    cols = min(cols, n)
    stamp = f"drawtext=text='%{{pts\:flt\:{start if label is None else label:.3f}}}':x=6:y=6:fontsize=20:fontcolor=yellow:box=1:boxcolor=black@0.6"
    run(ff, ['-ss', f'{start:.3f}', '-t', f'{length:.3f}', '-i', str(src), '-vf',
             f'fps={fps},scale={width}:-2,{stamp},tile={cols}x{math.ceil(n / cols)}', '-frames:v', '1', '-q:v', '3', '-y', str(out)])


# Re-look: Muse may ask for up to RELOOK_MAX windows at RELOOK_FPS before it writes. Measured on the live
# server (hands-to-camera clip, one try per rate): 24/s still found the frames without hands, 30/s did not.
RELOOK_FPS = 24
RELOOK_MAX = 2
RELOOK_LEN = 2.0  # seconds per window: 48 tiles at 24/s
RELOOK_ASK = """

XEM LẠI (tuỳ chọn, chỉ một lần): nếu có khoảng nào bạn chưa chắc chuyển động (tay đi đâu, vật xoay hay máy quay lia, có cắt ẩn không), đừng viết prompt vội. Khi đó CHỈ trả lời phần sau, không thêm gì khác:
===XEM===
(tối đa {n} dòng, mỗi dòng một khoảng giây tính từ đầu đoạn, dài tối đa {L:g} giây, dạng 4.50-5.50: lý do ngắn)
Máy sẽ gửi bảng {fps} khung/giây của các khoảng đó, mỗi ô in sẵn số giây, rồi bạn mới viết. Nếu đã chắc thì viết luôn 3 phần như trên."""


def parse_relook(reply, length):
    """[(start, end)] seconds into the segment that Muse asked to see densely; [] when it wrote the prompt."""
    m = re.search(r'^\s*=+\s*XEM\s*=+\s*$(.*)', reply or '', re.M | re.S)
    if not m or re.search(r'^\s*=+\s*VIDEO\s*=+\s*$', reply, re.M):
        return []
    out = []
    for a, b in re.findall(r'(\d+(?:[.,]\d+)?)\s*(?:-|–|—|đến)\s*(\d+(?:[.,]\d+)?)', m.group(1)):
        a, b = sorted((float(a.replace(',', '.')), float(b.replace(',', '.'))))
        a, b = max(0.0, a), min(length, b)
        if b - a > RELOOK_LEN:  # keep the middle: that is where Muse pointed
            mid = (a + b) / 2
            a, b = mid - RELOOK_LEN / 2, mid + RELOOK_LEN / 2
        if b - a >= 0.2 and all(b <= x or a >= y for x, y in out):
            out.append((round(a, 2), round(b, 2)))
        if len(out) == RELOOK_MAX:
            break
    return out


def relook_lines(wins, first):
    return ('\n\nBảng xem lại bạn đã xin (mỗi ô in số giây tính từ đầu đoạn):\n'
            + '\n'.join(f'- Ảnh {first + j}: giây {a:.2f}–{b:.2f} của đoạn, {RELOOK_FPS} khung/giây.' for j, (a, b) in enumerate(wins))
            + '\nGiờ viết đủ 3 phần ===VIDEO===, ===IMAGE===, ===NOTES===; không xin xem lại nữa. '
              'Ghi vào GHI CHÚ những gì các bảng này cho thấy (ô nào, giây nào).')


def find_bursts(scores, seg, n=MAX_BURSTS):
    """Fast moments inside a segment (frame-difference spikes, hard cuts included: a hidden cut inside a fast
    move is exactly what 2 frames/s misses) as ±BURST_PAD windows, strongest first, then in time order."""
    inside = [(t, s) for t, s in scores if seg['start'] + 0.1 <= t < seg['end']]
    calm = [s for _, s in inside if s < CUT_SCORE]
    if not inside or not calm:
        return []
    floor = max(BURST_MIN, 3 * statistics.median(calm))
    out = []
    for t, s in sorted(inside, key=lambda x: -x[1]):
        if s < floor or len(out) >= n:
            break
        if all(abs(t - b['peak']) > 2 * BURST_PAD for b in out):
            out.append({'peak': round(t, 2), 'start': round(max(seg['start'], t - BURST_PAD), 2),
                        'end': round(min(seg['end'], t + BURST_PAD), 2), 'cut': s >= CUT_SCORE})
    return sorted(out, key=lambda b: b['start'])


def burst_sheets(ff, src, out_dir, i, scores, seg):
    """Store the segment's fast moments and render burst_{i}_{j}.jpg at BURST_FPS."""
    seg['bursts'] = find_bursts(scores, seg)
    for j, b in enumerate(seg['bursts']):
        segment_sheet(ff, src, out_dir / f'burst_{i}_{j}.jpg', b['start'], b['end'] - b['start'],
                      fps=BURST_FPS, width=300, max_cols=6)


MAX_CLIP = 25 * 1024 * 1024  # bigger clips are not attached: the upload goes through the page as base64


def segment_clip(ff, src, out, start, length):
    """The segment as a small H.264 mp4 with sound, for a brain that can open video itself (ChatGPT)."""
    run(ff, ['-ss', f'{start:.3f}', '-t', f'{length:.3f}', '-i', str(src), '-vf', "scale='min(720,iw)':-2",
             '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '26', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '96k',
             '-movflags', '+faststart', '-y', str(out)])


VIDEO_NOTE = """
File video đính kèm CUỐI CÙNG là chính đoạn này của video gốc ({L} giây, có tiếng nếu gốc có tiếng). Nếu bạn chạy được Python: mở file, trích khung 15–30 khung/giây quanh các chuyển động nhanh và điểm cắt nghi ngờ, so các khung liên tiếp, nghe nhịp nhạc; dùng kết quả đó thay cho phỏng đoán từ bảng khung. Ghi vào phần GHI CHÚ những giây đã xem kỹ và thấy gì. Không chạy được thì đọc từ các ảnh như bình thường."""


def first_frame(ff, src, out_dir, i, t):
    """Full-res clean first frame (ASCII name, JPEG) + a 10% grid copy for reading coordinates."""
    run(ff, ['-ss', f'{t:.3f}', '-i', str(src), '-frames:v', '1', '-q:v', '2', '-y', str(out_dir / f'first_{i}.jpg')])
    run(ff, ['-ss', f'{t:.3f}', '-i', str(src), '-frames:v', '1', '-q:v', '3', '-vf',
             'scale=720:-2,drawgrid=w=iw/10:h=ih/10:t=2:c=red@0.7', '-y', str(out_dir / f'grid_{i}.jpg')])


def read_text(out_dir, i):
    """Text OCR reads on segment i's first frame, [] when OCR is not installed or fails (it is a hint for Muse)."""
    import source_tools
    if not source_tools.have_ocr():
        return None
    try:
        return source_tools.frame_text(Path(out_dir) / f'first_{i}.jpg')
    except Exception:
        return None


def analyze(ff, src, out_dir):
    info = probe_info(ff, src)
    if info['duration'] > MAX_DURATION:
        raise ValueError(f'Video dài {info["duration"]:.1f}s; tối đa {MAX_DURATION:.0f}s. Cắt ngắn rồi tải lại')
    if info['duration'] < 1:
        raise ValueError('Video quá ngắn')
    scores = scene_scores(ff, src)
    cuts = detect_cuts(scores)
    audio = None
    if info['has_audio']:
        audio = analyze_audio(run(ff, ['-i', str(src), '-vn', '-ac', '1', '-ar', '16000', '-f', 's16le', 'pipe:1'], binary=True))
    frames = extract_frames(ff, src, out_dir)
    segments = []
    for i, seg in enumerate(plan_segments(info['duration'], cuts)):
        tier = guess_tier(scores, cuts, seg)
        seg.update(tier=tier, tier_guess=tier, motion=motion_level(scores, seg['start'], seg['end']),
                   frame_t=round(min(seg['start'] + 0.04, seg['end'] - 0.05), 3),
                   notes='', prompt='', image_prompt='', warnings='', attempts=[], clean=None, use_clean=False)
        segment_sheet(ff, src, out_dir / f'sheet_{i}.jpg', seg['start'], seg['end'] - seg['start'])
        burst_sheets(ff, src, out_dir, i, scores, seg)
        first_frame(ff, src, out_dir, i, seg['frame_t'])
        seg['text'] = read_text(out_dir, i)
        segments.append(seg)
    return {'info': info, 'cuts': cuts, 'motion': motion_level(scores), 'audio': audio,
            'frames': frames, 'segments': segments}


# ---------------- prompts ----------------

MICRO_TEMPLATE = """Mẫu "vi sinh lý" (cận cảnh, selfie, một cú máy liền, cảm xúc vi mô). Prompt dài khoảng 400–900 từ, gồm các mục:
【Thông số】Video dài đúng {L} giây, tỷ lệ {ratio}, 24fps, một cú máy liền, tốc độ thực 1x. Ảnh đính kèm là khung hình giây 0: giữ đúng cốt mặt, trang điểm, tóc, trang phục, bố cục, phơi sáng và lớp nền. Mọi trái/phải theo góc nhìn người xem.
【Bố cục và máy quay】Máy cố định trên giá / cầm tay trôi nhẹ theo nhịp thở; không cắt cảnh, không zoom số. Neo bố cục bằng toạ độ lưới: đỉnh đầu ở X% chiều cao, đường nối hai mắt Y1–Y2%, mắt trái/phải ở X1%/X2% chiều rộng, vai ở S%. Nếu khung hình đổi cỡ, ghi rõ giây nào, do máy dịch chuyển hay người tự nghiêng tới/lùi.
【Chủ thể và mỏ neo】Độ tuổi trưởng thành, khuôn mặt, mắt, mũi, môi, da có lỗ chân lông thật và hạt nhiễu vùng tối, cấm da nhựa. 2–3 chi tiết nhỏ không đổi suốt video (dây áo, nốt ruồi, dây chuyền...).
【Cảnh, ánh sáng, khuyết điểm ống kính thật】Lớp tiền/trung/hậu cảnh, hướng và nhiệt độ màu nguồn sáng (K), nơi rơi highlight và bóng, hạt nhiễu ISO điện thoại, nhòe chuyển động nhẹ khi cử động nhanh.
【Dòng thời gian vi động tác】0.00–t1 / t1–t2 / ... / –{L} giây. Quay đầu theo thứ tự: nhãn cầu đi trước, mí mắt chậm nửa nhịp, đầu xoay theo, vai cổ nhấc nhẹ, tóc và vạt áo trễ nửa nhịp. Chớp mắt không đều. Thở làm ngực/vai nhấp nhô nhẹ.
【Âm thanh】Nền môi trường + tiếng thở/foley đúng giây + nhạc nền cụ thể hoặc ghi rõ "không nhạc"; không thoại thì ghi "không lời thoại, không nhép miệng".
【Cấm】đổi mặt, lệch tỉ lệ ngũ quan, làm mịn da quá mức, da sáp, thừa ngón tay, mất mỏ neo, cắt cảnh đột ngột, zoom số, slow-motion, chữ, phụ đề, watermark, logo, viền."""

STRONG_TEMPLATE = """Mẫu "động từ mạnh" (toàn thân, nhảy, nhiều cú máy, đổi trang phục, đoạn nối). Prompt dài khoảng 200–500 từ, dồn trọng lượng vào chuyển động cơ thể và nhịp cắt, KHÔNG tả lỗ chân lông:
【Thông số】Video dài đúng {L} giây, tỷ lệ {ratio}, 24fps, {{máy cố định toàn thân / đoạn ngắn nhiều cú máy theo nhịp}}. Ảnh đính kèm là khung hình giây 0, giữ nhân vật, trang phục, máy quay và bối cảnh. Trái/phải theo góc nhìn người xem.
【Chủ thể và khoá cố định】Ngoại hình, tóc, form và chất liệu trang phục, 2 mỏ neo nhỏ. (Đoạn nối: mục này phải chép nguyên văn từ đoạn trước.)
【Cảnh và ánh sáng】Địa điểm, nền gọn, hướng/nhiệt độ màu đèn chính, hạt nhiễu điện thoại, nhòe chuyển động nhẹ; cấm ánh sáng studio chỉnh sửa.
【Máy quay và dựng】Một cú máy liền, hoặc cắt cứng đúng giây X.XX sang cận; khung toàn thân phải có cả đỉnh đầu và bàn chân, không cắt chân; tốc độ thực 1x không slow-motion.
【Dòng thời gian theo nhịp】Mỗi mốc ghi trọng tâm dịch chuyển, quỹ đạo tay/hông/bước chân, điểm dừng gọn, xoay người/hất tóc, quán tính khi dừng, vạt áo và tóc chuyển động theo; khớp mốc với đỉnh âm thanh đã đo.
【Âm thanh】Nền môi trường + tiếng bước chân/click đúng giây + thể loại nhạc và BPM đã đo; không lời thoại.
【Cấm】đổi mặt, thừa ngón tay, xuyên chi thể, trượt chân, cắt đầu/chân, đạo cụ dịch chuyển tức thời, bóng phản chiếu nhân bản trong gương, trang phục biến dạng, làm mịn da quá mức, slow-motion, chữ, phụ đề, watermark, logo."""

LANG = {'vi': 'tiếng Việt', 'en': 'tiếng Anh (English)'}


def ratio_text(info):
    w, h = info['width'], info['height']
    g = math.gcd(w, h) or 1
    named = {(9, 16): '9:16 dọc', (16, 9): '16:9 ngang', (1, 1): '1:1 vuông', (3, 4): '3:4 dọc', (4, 3): '4:3 ngang'}
    r = (w // g, h // g)
    return named.get(r) or (f'{w}:{h} ({"dọc" if h > w else "ngang"})')


BANDS = {'top': 'trên', 'middle': 'giữa', 'bottom': 'dưới'}


def _text_lines(items):
    if items is None:
        return 'chưa đọc (máy chưa cài OCR); tự nhìn Ảnh 2'
    if not items:
        return 'không thấy chữ'
    return '; '.join(f'"{x["text"]}" ở {BANDS[x["band"]]} khung (x {x["box"][0] * 100:.0f}%, y {x["box"][1] * 100:.0f}%)'
                     for x in items[:8]) + '. Chữ dính trên khung đầu sẽ bị Muse chép lại: viết prompt ảnh sạch bỏ chữ này'


def _audio_lines(audio, start, end):
    if audio is None:
        return 'Video gốc không có tiếng. Vẫn phải viết rõ lớp âm thanh (tiếng nền hoặc "không nhạc").'
    if audio['silent']:
        return 'Âm thanh gần như im lặng (chỉ tiếng nền nhỏ).'
    parts = []
    if audio.get('bpm'):
        parts.append(f'Nhịp ước lượng {audio["bpm"]} BPM, mỗi nhịp {audio["beat"]} giây')
    else:
        parts.append('Không đo được nhịp đều (có thể là lời nói hoặc tiếng nền)')
    peaks = [p for p in audio.get('peaks', []) if start <= p['t'] < end]
    if peaks:
        parts.append('đỉnh âm mạnh tại ' + ', '.join(f'giây {p["t"] - start:.2f} (+{p["db"]} dB)' for p in peaks)
                     + ' tính từ đầu đoạn')
    return '; '.join(parts) + '. Không dùng lại bài nhạc gốc; viết nhạc/tiếng cùng nhịp.'


def burst_lines(seg, cast):
    """Prompt lines for the dense sheets; they are sent after the cast images so cast numbering stays put."""
    first = max((n for c in cast or [] for n in c['images']), default=1) + 2
    out = []
    for j, b in enumerate(seg.get('bursts') or []):
        a = b['start'] - seg['start']
        out.append(f'- Ảnh {first + j}: bảng khung DÀY giây {a:.2f}–{b["end"] - seg["start"]:.2f} của đoạn, {BURST_FPS} khung/giây '
                   f'(ô thứ k là giây {a:.2f} + k×{1 / BURST_FPS:.3f}), quanh '
                   + ('một điểm cắt/chuyển cảnh' if b.get('cut') else 'một chuyển động nhanh')
                   + f' ở giây {b["peak"] - seg["start"]:.2f}. Ảnh 1 chỉ có 1–2 ô cho khoảng này: đọc chuyển động ở đây từ ảnh này.')
    return '\n'.join(out)


MOTION_RULES = """- Đọc chuyển động: không suy ra từ một khung; so các khung liên tiếp để biết hướng. Theo dõi riêng bàn tay, cánh tay, vật thể, nền và máy quay; nói rõ vật nào gây ra chuyển động.
- Phân biệt: vật xoay, vật dịch chuyển thẳng, máy quay di chuyển, nhòe do chuyển động, cắt ẩn, biến đổi thật, hiệu ứng chuyển cảnh.
- Quanh mỗi điểm cắt hoặc chuyển động nhanh, xem 0.5 giây trước và sau. Không coi là một cú máy liền khi chưa kiểm tra nền và vật thể có liên tục không.
- Mỗi hành động quan trọng ghi kèm bằng chứng (ô nào, giây nào) vào phần GHI CHÚ; chỗ nào không chắc thì ghi rõ là không chắc."""


def cover_prompt(project, i, lang='vi', cast=None, motion=None):
    seg, info = project['segments'][i], project['info']
    n, L = len(project['segments']), round(seg['end'] - seg['start'], 2)
    cuts = [round(c - seg['start'], 2) for c in project['cuts'] if seg['start'] < c < seg['end']]
    template = (MICRO_TEMPLATE if seg['tier'] == 'micro' else STRONG_TEMPLATE).format(L=L, ratio=ratio_text(info))
    notes = seg.get('notes', '').strip() or ('Thay theo danh sách bên dưới; còn lại giữ như video gốc.' if cast else
                                             'Giữ nguyên nhân vật, trang phục, bối cảnh như ảnh khung đầu.')
    cont = ''
    if seg.get('continues') and i > 0 and project['segments'][i - 1].get('prompt'):
        cont = (f'\nĐoạn này nối tiếp đoạn {i} trong CÙNG một cú máy. Mở đầu prompt bằng câu: "Đây là đoạn {i + 1} của video, '
                f'dài {L} giây, tiếp nối liền mạch đoạn trước: cùng người, trang phục, tóc, bối cảnh và ánh sáng; dòng thời gian '
                'tính lại từ 0.00." Mục 【Chủ thể】 phải chép NGUYÊN VĂN từ prompt đoạn trước:\n<<<\n'
                + project['segments'][i - 1]['prompt'][:6000] + '\n>>>\n')
    return f"""Bạn là kỹ sư prompt cho Muse Video (tạo video từ ảnh khung đầu). Viết prompt tái tạo đoạn {i + 1}/{n} của một video tham chiếu: đúng cấu trúc, bố cục, chuyển động, nhịp, nhưng là nội dung gốc theo yêu cầu người dùng.
CHỈ trả lời bằng văn bản. KHÔNG tạo ảnh hay video.

Ảnh đính kèm:
- Ảnh 1: bảng khung hình của đoạn này, {SHEET_FPS} khung/giây, đọc trái→phải rồi trên→dưới; ô thứ k (đếm từ 0) là giây {k_text(seg)} của đoạn.
- Ảnh 2: khung hình đầu đoạn phủ lưới đỏ, mỗi đường cách 10% chiều rộng/chiều cao; mép trái = 0%, mép trên = 0%.
{burst_lines(seg, cast)}

Số đo bằng máy (dùng đúng các số này, không tự ước lại):
- Video gốc {info['width']}x{info['height']} ({ratio_text(info)}), {info['fps'] or '?'} fps. Muse xuất tối đa 720p/24fps: viết theo 24fps, không đòi 4K/60fps.
- Đoạn này: giây {seg['start']:.2f}–{seg['end']:.2f} của video gốc, dài {L} giây. Video cần tạo dài đúng {L} giây.
- Điểm cắt cảnh trong đoạn (tính từ đầu đoạn): {', '.join(f'giây {c:.2f}' for c in cuts) if cuts else 'không có, một cú máy liền'}.
- Mức chuyển động đo được: {seg['motion']} ({'cao' if seg['motion'] > STRONG_MOTION else 'thấp'}).
- Âm thanh: {_audio_lines(project.get('audio'), seg['start'], seg['end'])}
- Chữ máy đọc được trên khung đầu (OCR): {_text_lines(seg.get('text'))}
{('- Theo dõi chuyển động bằng máy (OpenCV + MediaPipe, tính từ đầu đoạn; toạ độ là % khung, trái/phải theo người xem):' + chr(10) + motion) if motion else ''}

Yêu cầu của người dùng: {notes}
{cast_block(cast)}{cont}
Quy tắc viết:
- Đọc toạ độ từ Ảnh 2 và ghi số % vào prompt; ghi rõ máy đứng yên hay di chuyển và chiều di chuyển.
{MOTION_RULES}
- Không dùng từ chung chung (cao cấp, tuyệt đẹp, điện ảnh, mượt mà, siêu thực 8K, đầy cảm xúc...). Thay bằng thông số máy quay và vật lý thực thi được: độ sâu trường ảnh, hướng và nhiệt độ màu ánh sáng, trọng tâm cơ thể, tốc độ thực 1x, hạt nhiễu điện thoại, nhòe chuyển động nhẹ.
- Dòng thời gian liên tục từ 0.00 đến {L} giây, không chồng lấn.
- Nếu khung đầu có watermark, sticker, chữ dính, viền đen, mắt nhắm hoặc nhòe: ghi vào phần GHI CHÚ và viết prompt ảnh sạch.
- Prompt video viết bằng {LANG.get(lang, 'tiếng Việt')}.

{template}

Trả lời đúng 3 phần với các dòng phân cách sau, không thêm gì khác:
===VIDEO===
(prompt video hoàn chỉnh)
===IMAGE===
(prompt tiếng Anh 80–120 từ để tạo lại khung đầu sạch: cùng bố cục, người, bối cảnh, không watermark/sticker/chữ; để trống nếu khung đầu đã sạch)
===NOTES===
(ghi chú ngắn tiếng Việt: những gì phát hiện ở khung đầu, rủi ro với Muse như gương lớn, túi nhỏ khi nhảy, thoại dài)"""


def hook_prompt(project, n=5, lang='vi', cast=None, note=''):
    """Ask for short on-screen hooks for the first seconds of the cover (shown as a title on top)."""
    segs = project['segments']
    what = (segs[0].get('prompt') or '')[:1500] or 'chưa có prompt; tự đọc từ ảnh'
    items = '; '.join(f"{x['noun']} {x['name']}" + (f" ({x['look']})" if x.get('look') else '') for x in cast or []) or 'không chọn'
    return f"""Bạn viết hook chữ trên màn hình cho video ngắn TikTok/Reels/Shorts. Hook hiện ở phía trên trong 2–3 giây đầu để người xem dừng lướt.
CHỈ trả lời bằng văn bản. KHÔNG tạo ảnh hay video.

Ảnh 1: bảng khung hình đoạn mở đầu (đọc trái→phải, trên→dưới).
Video dài {project['info']['duration']:.1f} giây, {len(segs)} đoạn. Nhân vật/sản phẩm đã chọn: {items}.
Nội dung đoạn mở đầu: {what}
Chữ đang có trên video gốc (OCR): {_text_lines(segs[0].get('text'))}
Yêu cầu thêm của người dùng: {note.strip() or 'không có'}

Quy tắc:
- Viết {n} hook khác hẳn nhau về góc: tò mò, phản trực giác, nỗi đau, kết quả/con số, cảnh báo, câu hỏi.
- Mỗi hook tối đa 12 từ, đọc xong trong 2 giây, bằng {LANG.get(lang, 'tiếng Việt')}, khớp đúng điều video cho thấy.
- Không hứa sai sự thật, không công dụng y tế, không tên thương hiệu người khác, không hashtag, không emoji, không ngoặc kép.

Trả lời đúng định dạng, mỗi dòng một hook, không đánh số:
===HOOKS===
(hook 1)
(hook 2)"""


PLATFORMS = {'tiktok': 'TikTok', 'facebook': 'Facebook Reels', 'shopee': 'Shopee Video', 'youtube': 'YouTube Shorts'}
DISCLOSURE = 'Link tiếp thị liên kết: mình nhận hoa hồng khi bạn mua qua link này.'


def compose_caption(post, hook=''):
    """Text to paste when posting: hook, caption, where to buy, affiliate disclosure, hashtags.
    TikTok captions do not make links clickable, so there the buyer is sent to the product tag instead."""
    if not post:
        return ''
    link = (post.get('link') or '').strip()
    where = ('Sản phẩm ở giỏ hàng trong video' if link else '') if post.get('platform') == 'tiktok' else link
    tags = ' '.join('#' + t.lstrip('#') for t in re.split(r'[\s,]+', post.get('hashtags') or '') if t.strip('#'))
    parts = [hook.strip(), (post.get('caption') or '').strip(), where, DISCLOSURE if link else '', tags]
    return '\n\n'.join(x for x in parts if x) if any(parts[1:]) else ''


def caption_prompt(project, platform='tiktok', lang='vi', cast=None, note=''):
    seg = project['segments'][0]
    items = '; '.join(f"{x['noun']} {x['name']}" + (f" ({x['look']})" if x.get('look') else '') for x in cast or []) or 'không chọn'
    return f"""Bạn viết caption đăng bài cho video ngắn trên {PLATFORMS.get(platform, platform)} để bán hàng tiếp thị liên kết.
CHỈ trả lời bằng văn bản. KHÔNG tạo ảnh hay video.

Ảnh 1: bảng khung hình đoạn mở đầu (đọc trái→phải, trên→dưới).
Nhân vật/sản phẩm đã chọn: {items}.
Nội dung đoạn mở đầu: {(seg.get('prompt') or '')[:1500] or 'chưa có prompt; tự đọc từ ảnh'}
Yêu cầu thêm của người dùng: {note.strip() or 'không có'}

Quy tắc:
- Caption 1–3 câu ngắn bằng {LANG.get(lang, 'tiếng Việt')}, tối đa 300 ký tự, nói lợi ích cụ thể video cho thấy và một lời kêu gọi mua nhẹ nhàng.
- Không chèn link, không ghi "link ở bio" (hệ thống tự thêm chỗ mua và dòng công khai tiếp thị liên kết).
- Không hứa sai sự thật, không công dụng y tế, không so sánh hạ thấp thương hiệu khác, không emoji.
- 3–5 hashtag liên quan, phổ biến trên {PLATFORMS.get(platform, platform)}, viết liền không dấu.

Trả lời đúng 2 phần với các dòng phân cách sau, không thêm gì khác:
===CAPTION===
(caption)
===HASHTAGS===
(các hashtag cách nhau bằng dấu cách)"""


def parse_hooks(text, n=10):
    body = text.split('===HOOKS===', 1)[-1]
    out = []
    for line in body.splitlines():
        h = re.sub(r'^\s*(?:[-*•]|\d+[.)])\s*', '', line).strip().strip('"“”\'').strip()
        if h and not h.startswith('===') and len(h) <= 150 and h not in out:
            out.append(h)
    if not out:
        raise ValueError('Không đọc được hook trong câu trả lời')
    return out[:n]


STALE_MSG = ('Đoạn {n}: prompt được viết trước khi đổi nhân vật/sản phẩm nên vẫn mô tả người/sản phẩm cũ. '
             'Bấm "Viết prompt cho tất cả đoạn" rồi tạo lại.')


def cast_block(lines):
    """Library characters/products that replace the source ones. Video numbering: Image 1 = start frame,
    library images from 2; in the chat message they are one later (sheet and grid come first)."""
    if not lines:
        return ''
    rows = []
    for c in lines:
        nums = c['images']
        where = (f' — Ảnh {", ".join(map(str, nums))} khi tạo video (là Ảnh {", ".join(str(n + 1) for n in nums)} trong tin nhắn này)'
                 if nums else ' — không có ảnh mẫu')
        rows.append(f'- {c["noun"].capitalize()} {c["name"]}{where}' + (f': {c["look"]}' if c['look'] else ''))
    return ('\nThay thế bắt buộc, lấy từ thư viện của người dùng:\n' + '\n'.join(rows) +
            '\nNgười trong video gốc phải được thay bằng nhân vật trên (nếu có), sản phẩm thay bằng sản phẩm trên (nếu có). '
            'Khi tạo video, Ảnh 1 là khung hình đầu và các ảnh mẫu mang số như trên: trong prompt video gọi đúng số ảnh '
            '(ví dụ "người giống Ảnh 2"), giữ đúng khuôn mặt, tóc, vóc dáng của nhân vật và đúng hình dạng, màu, chữ trên nhãn '
            'của sản phẩm theo ảnh; bố cục, chuyển động, nhịp giữ như video gốc. Không bịa chữ trên nhãn hay công dụng sản phẩm.\n'
            'Giữ đúng câu chuyện theo thời gian của video gốc: sản phẩm thay thế chỉ xuất hiện ở đúng lúc, đúng chỗ mà sản phẩm gốc '
            'xuất hiện trong đoạn này. Nếu đoạn này của bản gốc chưa có sản phẩm (cảnh "trước": cởi trần hoặc chưa mặc áo, '
            'chưa thoa kem, tay không, chưa mở hộp...) thì giữ nguyên trạng thái đó, KHÔNG thêm sản phẩm, không đưa trạng thái đó '
            'vào mục Cấm, và ghi rõ vào GHI CHÚ. Trang phục của nhân vật theo video gốc ở đoạn này; chỉ món nào là sản phẩm mới '
            'lấy theo ảnh sản phẩm, không mặc quần áo trong ảnh mẫu nhân vật.\n'
            'Prompt ảnh khung đầu sạch cũng phải đặt nhân vật/sản phẩm thay thế vào đúng bố cục khung gốc '
            '(khi tạo ảnh, Ảnh 1 là khung gốc, các ảnh mẫu giữ cùng số).\n')


def replace_note(lines, prompt):
    """Clean-frame instruction: Image 1 gives only the layout; the person in it must be swapped out.
    Without it Muse Image edits Image 1 and keeps the source person (seen on real Muse)."""
    from generation_prompts import language
    nums = lambda c: f'{c["images"][0]}–{c["images"][-1]}' if len(c['images']) > 1 else str(c['images'][0])
    chars = [c for c in lines if c['kind'] == 'character' and c['images']]
    prods = [c for c in lines if c['kind'] == 'product' and c['images']]
    if not chars and not prods:
        return ''
    vi = language(prompt) == 'vi'
    out = []
    if chars:
        who = '; '.join(f'{c["name"]} (Ảnh {nums(c)})' + (f': {c["look"]}' if c['look'] else '') for c in chars) if vi else \
              '; '.join(f'{c["name"]} (Image {nums(c)})' + (f': {c["look"]}' if c['look'] else '') for c in chars)
        out.append(
            f'THAY NGƯỜI: Ảnh 1 chỉ dùng để lấy bố cục, góc máy, ánh sáng, bối cảnh và tư thế. Không giữ người trong Ảnh 1: '
            f'bỏ hẳn khuôn mặt, tóc, kính, trang phục, phụ kiện của người đó. Người trong ảnh kết quả là {who} — giữ đúng '
            f'khuôn mặt, tóc, dáng theo ảnh mẫu; trang phục theo mô tả. Chỉ một người ở vị trí người cũ, không ghép ảnh.' if vi else
            f'REPLACE THE PERSON: use Image 1 only for layout, camera angle, lighting, setting and pose. Do NOT keep the person '
            f'in Image 1: drop their face, hair, glasses, clothing and accessories entirely. The person in the result is {who} — '
            f'match the face, hair and build of the reference images; clothing as described. One person in the old person\'s '
            f'place, no collage.')
    for c in prods:
        # a "before" frame (shirtless, bare hands) has no product yet: adding it here breaks the before/after story
        out.append(f'Nếu Ảnh 1 có sản phẩm thì đó là {c["name"]} (Ảnh {nums(c)}): đúng hình dạng, màu, chữ trên nhãn; không bịa chữ. '
                   f'Nếu Ảnh 1 chưa có sản phẩm (cảnh trước khi dùng/mặc) thì không thêm sản phẩm vào.' if vi else
                   f'If Image 1 shows the product, it is {c["name"]} (Image {nums(c)}): exact shape, colour and label text; invent no '
                   f'text. If Image 1 shows no product yet (the "before" moment), do not add it.')
    return '\n'.join(out)


def k_text(seg):
    return f'{seg["start"]:.2f} + k×{1 / SHEET_FPS:g} của video gốc (tức k×{1 / SHEET_FPS:g} giây tính từ đầu đoạn)'


def revise_prompt(project, i, issue, lang='vi', cast=None):
    seg = project['segments'][i]
    return f"""Bạn là kỹ sư prompt cho Muse Video. Một video đã tạo từ prompt bên dưới bị lệch so với video gốc.
CHỈ trả lời bằng văn bản. KHÔNG tạo ảnh hay video.
Ảnh 1: bảng khung hình video GỐC của đoạn (2 khung/giây, trái→phải, trên→dưới). Ảnh 2: bảng khung hình video ĐÃ TẠO, cùng cách xếp và cùng mốc giây.
Lỗi người dùng thấy: {issue.strip() or 'chưa mô tả; tự so sánh hai bảng'}
{cast_block(cast)}
Làm theo thứ tự:
1. So sánh cùng mốc giây, xác định chiều bị lệch: toạ độ bố cục / máy quay tự dịch chuyển / mỏ neo / biên độ động tác / ánh sáng và da / âm thanh và nhịp.
2. Chỉ sửa 1–2 mục gây lệch; các mục đã đúng giữ nguyên văn.
3. Nếu lỗi do giới hạn của Muse (gương lớn nhân bản, túi nhỏ xuyên khi nhảy nhanh, khẩu hình thoại dài), nói rõ nên bỏ yếu tố nào hoặc xử lý hậu kỳ, không cố chồng thêm tính từ.
Prompt viết bằng {LANG.get(lang, 'tiếng Việt')}.

Prompt cũ:
<<<
{seg.get('prompt', '')[:8000]}
>>>

Trả lời đúng 2 phần:
===VIDEO===
(prompt mới hoàn chỉnh, sao chép được ngay)
===CHANGES===
(đã sửa câu nào, vì sao; tiếng Việt, ngắn)"""


def judge_prompt(project, i, cast=None):
    seg = project['segments'][i]
    return f"""Bạn là người duyệt chất lượng video cover. CHỈ trả lời bằng văn bản. KHÔNG tạo ảnh hay video.
Ảnh 1: bảng khung hình video GỐC của đoạn {i + 1} (2 khung/giây, trái→phải, trên→dưới, {seg['end'] - seg['start']:.2f} giây).
Ảnh 2: bảng khung hình video ĐÃ TẠO, cùng cách xếp và cùng mốc giây.
{cast_block(cast)}
Chấm từng tiêu chí từ 0 đến 10 (10 = không thể tốt hơn), khắt khe như người duyệt quảng cáo:
- nhan_dang: người/sản phẩm trong video đã tạo đúng ảnh mẫu thay thế (nếu có), nhất quán suốt đoạn, không đổi mặt
- chuyen_dong: động tác, nhịp, hướng máy khớp video gốc theo từng mốc giây
- bo_cuc: khung hình, cỡ cảnh, vị trí chủ thể khớp video gốc
- loi_hinh: không méo tay/ngón, không méo mặt, không vật thể tan chảy, không chữ/watermark lạ (10 = không lỗi)
- tong: đánh giá chung, có dùng được để đăng không
Sau đó liệt kê lỗi CỤ THỂ, sửa được bằng prompt, mỗi dòng một lỗi kèm mốc giây (ví dụ "2.5s: tay phải thừa ngón"). Không khen.

Trả lời đúng 2 phần:
===SCORES===
nhan_dang: x/10
chuyen_dong: x/10
bo_cuc: x/10
loi_hinh: x/10
tong: x/10
===ISSUES===
- ..."""


JUDGE_KEYS = ('nhan_dang', 'chuyen_dong', 'bo_cuc', 'loi_hinh', 'tong')


def parse_judge(text):
    """Muse's review -> {'scores': {key: 0..10}, 'issues': [str]}; raises ValueError without an overall score."""
    parts = parse_sections(text, ('SCORES', 'ISSUES'))
    scores = {}
    for k in JUDGE_KEYS:
        m = re.search(rf'{k}\s*[:=]\s*(\d+(?:[.,]\d+)?)', parts['scores'], re.I)
        if m:
            scores[k] = max(0.0, min(10.0, float(m.group(1).replace(',', '.'))))
    if 'tong' not in scores:
        raise ValueError('Muse không trả điểm tổng')
    issues = [x.strip(' -*•\t') for x in parts['issues'].splitlines() if x.strip(' -*•\t')]
    return {'scores': scores, 'issues': issues[:12]}


# ponytail: penalties picked by hand so one serious defect drops a take below the default 75 target; tune on real takes
CHECK_PENALTY = (('ngắn hơn', 25), ('sai tỉ lệ', 25), ('độ phân giải', 10), ('có ', 20), ('đứng hình', 20), ('khung đầu lệch', 15))
TRACK_PENALTY = (('mất mặt', 15), ('thừa người', 20), ('không thấy người', 15), ('máy tự di chuyển', 10), ('số bàn tay', 5),
                 ('bản tạo chuyển động nhiều', 15), ('bản tạo gần như đứng yên', 15), ('người lệch vị trí', 10))


def score_take(check=None, track=None, judge=None):
    """0–100 score of a take with the reasons. Machine checks start from 100 and lose points per defect;
    Muse's overall mark (0–10), when present, weighs half. Without motion tracking the machine only saw
    the technical check, which says nothing about likeness, so the score is then capped at Muse's mark."""
    parts = []
    for issue in (check or {}).get('issues', []):
        pen = next((p for k, p in CHECK_PENALTY if issue.startswith(k)), 10)
        parts.append((issue, -pen))
    motion = bool(track and track.get('status') == 'done')
    if motion:
        s = track['summary']
        if s.get('motion_corr') is not None and s['motion_corr'] < 0.6:
            parts.append((f'nhịp chuyển động tương quan {s["motion_corr"]:.2f}', -round((0.6 - s['motion_corr']) * 40)))
        if s.get('pose_mean') is not None and s['pose_mean'] > 0.35:
            # ponytail: 30 per shoulder width; at 60 nearly every real take hit the -30 cap and pose stopped ranking
            parts.append((f'tư thế lệch {s["pose_mean"]:.2f} vai', -min(30, round((s['pose_mean'] - 0.35) * 30))))
        # hands over the lens hide the body: hand counts and body placement then read as noise
        skip = ('số bàn tay', 'người lệch vị trí', 'không thấy người') if s.get('hands_closeup') else ()
        for issue in track.get('issues', []):
            pen = next((p for k, p in TRACK_PENALTY if issue.startswith(k) and k not in skip), 0)
            if pen:
                parts.append((issue, -pen))
    auto = max(0, 100 + sum(d for _, d in parts))
    overall = (judge or {}).get('scores', {}).get('tong')
    if overall is None:
        score = auto
    elif motion:
        score = round(0.5 * auto + 5 * overall)
    else:  # ponytail: a plain cap, not a re-weighting; swap for weights once tracking runs everywhere
        score = round(min(auto, 10 * overall))
    return {'score': score, 'auto': auto, 'judge': overall, 'motion': motion,
            'parts': [{'label': l, 'delta': d} for l, d in parts]}


def parse_sections(text, keys=('VIDEO', 'IMAGE', 'NOTES')):
    text = (text or '').strip()
    parts = re.split(r'^\s*=+\s*([A-Z]+)\s*=+\s*$', text, flags=re.M)
    out = {k.lower(): '' for k in keys}
    main = keys[0].lower()  # the first section is the one that must be there
    if len(parts) == 1:
        out[main] = text  # no separators: Muse wrote only that section
    for name, body in zip(parts[1::2], parts[2::2]):
        if name in keys:
            out[name.lower()] = body.strip().strip('`').strip()
    if not out[main]:
        raise ValueError('Muse không trả về prompt video. Bấm viết lại.' if main == 'video' else f'Muse không trả về phần {keys[0]}')
    return out


def missing_cast(text, lines):
    """Chosen characters/products a prompt never points at by their image number (Ảnh n / Image n)."""
    return [c['name'] for c in lines or [] if c.get('images')
            and not re.search(rf'(?:Ảnh|Image)\s*(?:số\s*|#\s*)?{c["images"][0]}(?!\d)', text or '', re.I)]


def join_note(note, text):
    return '\n'.join(x for x in (note, text) if x)


def vague_words(prompt):
    low = (prompt or '').lower()
    return [w for w in VAGUE_WORDS if re.search(r'(?<!\w)' + re.escape(w) + r'(?!\w)', low)]


# ---------------- assembly ----------------

BLACK_MAX = 0.5    # seconds of black frames before a take is flagged
FREEZE_MAX = 2.0   # seconds of frozen picture before a take is flagged
CHAIN_MATCH = 0.9  # ponytail: thumbnail similarity, same shot ~0.98, other photo of same person ~0.78; tune on real takes


def parse_clip_report(err, duration):
    """blackdetect + freezedetect log -> (black seconds, longest freeze seconds). A freeze still open at the end runs to it."""
    black = sum(float(x) for x in re.findall(r'black_duration:\s*([\d.]+)', err))
    starts = [float(x) for x in re.findall(r'freeze_start:\s*([\d.]+)', err)]
    lens = [float(x) for x in re.findall(r'freeze_duration:\s*([\d.]+)', err)]
    if len(starts) > len(lens):
        lens.append(max(0.0, duration - starts[-1]))
    return round(black, 2), round(max(lens, default=0.0), 2)


def clip_issues(rep, want_len, want_size, chained):
    issues = []
    if rep['duration'] < want_len - 0.05:
        issues.append(f'ngắn hơn đoạn gốc ({rep["duration"]:.2f}s < {want_len:.2f}s), bản ghép sẽ hụt')
    w, h = rep['size']
    if abs(w / h - want_size[0] / want_size[1]) > 0.02:
        issues.append(f'sai tỉ lệ khung ({w}×{h}, cần {want_size[0]}×{want_size[1]})')
    elif h < 0.9 * want_size[1]:
        issues.append(f'độ phân giải thấp ({w}×{h})')
    if rep['black'] >= BLACK_MAX:
        issues.append(f'có {rep["black"]:.1f}s màn đen')
    if rep['freeze'] >= FREEZE_MAX:
        issues.append(f'đứng hình {rep["freeze"]:.1f}s')
    if chained and rep['start_match'] is not None and rep['start_match'] < CHAIN_MATCH:
        issues.append(f'khung đầu lệch khung nối (giống {rep["start_match"]:.2f}), chỗ nối sẽ giật')
    return issues


def frame_similarity(ff, a, b):
    """1 - mean gray difference of 18x32 thumbnails of the first frames: robust to noise, drops when framing jumps.
    (SSIM scored unrelated pictures 0.67, too close to a match to judge a cut.)"""
    def thumb(p):
        return run(ff, ['-i', str(p), '-frames:v', '1', '-vf', 'scale=18:32,format=gray', '-f', 'rawvideo', '-'], binary=True)
    x, y = thumb(a), thumb(b)
    if not x or len(x) != len(y):
        raise RuntimeError('không so được khung đầu')
    return round(1 - sum(abs(p - q) for p, q in zip(x, y)) / len(x) / 255, 3)


def check_clip(ff, path, want_len, want_size, start_frame=None, chained=False):
    """Technical check of one generated take: length, size, black frames, frozen picture, match to its start frame."""
    try:
        info = probe_info(ff, path)
    except ValueError:
        return {'ok': False, 'issues': ['không đọc được file video'], 'duration': 0, 'size': [0, 0],
                'black': 0, 'freeze': 0, 'start_match': None}
    err = subprocess.run([ff, '-hide_banner', '-nostdin', '-i', str(path), '-an', '-vf',
                          f'blackdetect=d=0.2:pix_th=0.10,freezedetect=n=0.003:d={FREEZE_MAX}', '-f', 'null', '-'],
                         capture_output=True, text=True, encoding='utf-8', errors='replace').stderr
    black, freeze = parse_clip_report(err, info['duration'])
    match = None
    if start_frame and Path(start_frame).is_file():
        try:
            match = frame_similarity(ff, path, start_frame)
        except RuntimeError:
            match = None
    rep = {'duration': info['duration'], 'size': [info['width'], info['height']], 'black': black, 'freeze': freeze,
           'start_match': match}
    rep['issues'] = clip_issues(rep, want_len, want_size, chained)
    rep['ok'] = not rep['issues']
    return rep


def target_size(info):
    w, h = info['width'], info['height']
    return (720, 1280) if h > w else ((1280, 720) if w > h else (720, 720))


def audio_duration(ff, path):
    err = subprocess.run([ff, '-hide_banner', '-nostdin', '-i', str(path)], capture_output=True, text=True,
                         encoding='utf-8', errors='replace').stderr
    m = re.search(r'Duration: (\d+):(\d+):(\d+(?:\.\d+)?)', err)
    if not m or not re.search(r'Stream #\S+.*Audio:', err):
        raise ValueError('Không đọc được file âm thanh')
    return round(int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)), 3)


def output_size(info, size='720'):
    """Output frame: Muse's 720p size, or 1.5× it (1080×1920 for portrait) — an upscale, Muse renders ~720p."""
    w, h = target_size(info)
    return (w * 3 // 2, h * 3 // 2) if size == '1080' else (w, h)


# ASS colours are &HAABBGGRR
TEXT_STYLES = {  # name: (size × height, bold, text colour, outline/box colour, border style, alignment, margin × height)
    'caption': (0.042, 0, '&H00FFFFFF', '&H00000000', 1, 2, 0.14),
    'title': (0.052, 1, '&H00FFFFFF', '&H00000000', 1, 8, 0.10),
    'cta': (0.050, 1, '&H00000000', '&H0000D7FF', 3, 2, 0.20),  # black on a yellow box
}
POSITIONS = {'top': 8, 'center': 5, 'bottom': 2}


def _ass_time(t):
    t = max(0.0, t)
    return f'{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}'


def overlay_ass(texts, w, h):
    """Captions, titles and CTAs as an ASS script sized to the output frame (rendered by ffmpeg's libass)."""
    lines = ['[Script Info]', 'ScriptType: v4.00+', f'PlayResX: {w}', f'PlayResY: {h}', 'WrapStyle: 0', '',
             '[V4+ Styles]',
             'Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, '
             'Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, '
             'MarginR, MarginV, Encoding']
    for name, (size, bold, text, edge, border, align, margin) in TEXT_STYLES.items():
        pad = round(h * (0.012 if border == 3 else 0.004))
        lines.append(f'Style: {name},Arial,{round(h * size)},{text},{text},{edge},{edge},{-1 if bold else 0},0,0,0,100,100,0,0,'
                     f'{border},{pad},0,{align},{round(w * 0.08)},{round(w * 0.08)},{round(h * margin)},1')
    lines += ['', '[Events]', 'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text']
    for x in texts:
        body = re.sub(r'[{}\\]', '', x['text'].strip()).replace('\r', '').replace('\n', '\\N')
        if not body or x['end'] <= x['start']:
            continue
        style = x.get('style') if x.get('style') in TEXT_STYLES else 'caption'
        pos = POSITIONS.get(x.get('position') or '', None)
        tags = '{' + (f'\\an{pos}' if pos else '') + '\\fad(150,150)}'
        lines.append(f'Dialogue: 0,{_ass_time(x["start"])},{_ass_time(x["end"])},{style},,0,0,0,,{tags}{body}')
    return '\n'.join(lines) + '\n'


def assemble(ff, media_dir, src, info, clips, keep_audio, size='720', texts=None, voice=None, audio_file=None, tag=''):
    """clips: [(media filename, segment length)]. Trims each generated clip to its source segment length
    so the cover keeps the original timing (and beat sync when the source audio is kept).
    texts: overlay items (see overlay_ass); voice: {'path', 'offset' s, 'volume', 'duck'} mixed over the soundtrack,
    which is turned down while the voice speaks when duck is set. audio_file: a separated stem used instead of the
    source soundtrack when keep_audio is set. tag: suffix that keeps names apart when several are made in one second."""
    import tempfile
    from film_merge import probe
    w, h = output_size(info, size)
    source_audio = keep_audio and info.get('has_audio')
    args, filters, idx = ['-y'], [], 0
    for i, (name, length) in enumerate(clips):
        path = Path(media_dir).resolve() / name  # absolute: ffmpeg runs in a temp dir
        dur, has_audio = probe(ff, path)
        use = min(dur, length)
        args += ['-t', f'{use:.3f}', '-i', str(path)]
        filters.append(f'[{idx}:v]scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,'
                       f'setsar=1,fps=24,format=yuv420p,tpad=stop_mode=clone:stop_duration={max(0, length - use):.3f},'
                       f'setpts=PTS-STARTPTS[v{i}]')
        idx += 1
        if source_audio:
            continue
        if has_audio:
            filters.append(f'[{idx - 1}:a]aresample=48000,aformat=channel_layouts=stereo,apad=whole_dur={length:.3f},'
                           f'atrim=0:{length:.3f},asetpts=PTS-STARTPTS[a{i}]')
        else:
            args += ['-f', 'lavfi', '-t', f'{length:.3f}', '-i', 'anullsrc=r=48000:cl=stereo']
            filters.append(f'[{idx}:a]asetpts=PTS-STARTPTS[a{i}]')
            idx += 1
    n = len(clips)
    if source_audio:
        filters.append(''.join(f'[v{i}]' for i in range(n)) + f'concat=n={n}:v=1:a=0[vc]')
        args += ['-i', str(Path(audio_file or src).resolve())]
        filters.append(f'[{idx}:a:0]aresample=48000,aformat=channel_layouts=stereo[ac]')
        idx += 1
    else:
        filters.append(''.join(f'[v{i}][a{i}]' for i in range(n)) + f'concat=n={n}:v=1:a=1[vc][ac]')
    video, audio = '[vc]', '[ac]'
    if voice:
        args += ['-i', str(Path(voice['path']).resolve())]
        ms = round(max(0.0, voice.get('offset', 0)) * 1000)
        filters.append(f'[{idx}:a:0]aresample=48000,aformat=channel_layouts=stereo,adelay={ms}|{ms},'
                       f'volume={voice.get("volume", 1.0):.2f},apad,asplit=2[vo1][vo2]')  # apad: sidechain must not end before the soundtrack
        idx += 1
        if voice.get('duck', True):  # soundtrack drops ~10 dB under the voice, comes back 0.4s after it
            filters.append('[ac][vo1]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=400[bd]')
            filters.append('[bd][vo2]amix=inputs=2:duration=first:normalize=0[am]')
        else:
            filters.append('[vo1]anullsink')
            filters.append('[ac][vo2]amix=inputs=2:duration=first:normalize=0[am]')
        audio = '[am]'
    texts = [x for x in (texts or []) if x.get('text', '').strip()]
    if texts:
        # ponytail: relative .ass path via cwd, avoids escaping Windows "C:\" inside the filter graph
        filters.append('[vc]subtitles=overlay.ass[vt]')
        video = '[vt]'
    name = time.strftime('cover_%Y%m%d_%H%M%S') + tag + '.mp4'
    args += ['-filter_complex', ';'.join(filters), '-map', video, '-map', audio, '-shortest',
             '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20', '-c:a', 'aac', '-b:a', '160k',
             '-movflags', '+faststart', str(Path(media_dir).resolve() / name)]
    with tempfile.TemporaryDirectory(dir=media_dir, prefix='.cover_') as tmp:
        if texts:
            Path(tmp, 'overlay.ass').write_text(overlay_ass(texts, w, h), encoding='utf-8')
        run(ff, args, cwd=tmp)
    return name


# ---------------- API ----------------

def install(g):
    from fastapi import Depends, File, Form, HTTPException, UploadFile
    from fastapi.responses import FileResponse
    from pydantic import BaseModel, Field
    from film_merge import ffmpeg_exe

    app, store, CFG = g['app'], g['store'], g['CFG']
    member = g['webauth'].require_role('member')
    root = Path(CFG.data_dir) / 'cover'
    lock = threading.RLock()

    def need_ff():
        ff = ffmpeg_exe()
        if not ff:
            raise HTTPException(503, 'Chưa có ffmpeg. Chạy lại 01_CAI_DAT.bat để cài')
        return ff

    def pdir(pid):
        if not PID_RE.match(pid or ''):
            raise HTTPException(404, 'Không tìm thấy dự án')
        d = root / pid
        if not (d / 'project.json').is_file():
            raise HTTPException(404, 'Không tìm thấy dự án')
        return d

    def load(pid):
        return json.loads((pdir(pid) / 'project.json').read_text('utf-8'))

    def save(p):
        d = root / p['id']
        tmp = d / 'project.tmp'
        tmp.write_text(json.dumps(p, ensure_ascii=False), encoding='utf-8')
        tmp.replace(d / 'project.json')

    def seg_of(p, i):
        if not 0 <= i < len(p['segments']):
            raise HTTPException(404, 'Không có đoạn này')
        return p['segments'][i]

    def task_view(tid):
        t = store.get_task(tid) if tid else None
        if not t:
            return {'task_id': tid, 'status': 'missing'}
        res = t.get('result') or {}
        return {'task_id': tid, 'status': t['status'], 'progress': t.get('progress'), 'error': t.get('error'),
                'url': t.get('url'), 'filename': res.get('filename')}

    DEFAULT_LIMITS = {'max_attempts': 5, 'budget': 40}

    def limits(p):
        return {**DEFAULT_LIMITS, **(p.get('limits') or {})}

    def used(p):
        # projects made before the counter: every take plus the current clean frame of each segment
        return p.get('used', sum(len(s['attempts']) + bool(s.get('clean')) for s in p['segments']))

    def spend(p, n):
        """Refuse before Muse is called when n more generations would pass the project budget."""
        lim = limits(p)['budget']
        if used(p) + n > lim:
            raise HTTPException(400, f'Hết ngân sách dự án: đã dùng {used(p)}/{lim} lượt tạo, cần thêm {n}. '
                                     'Tăng giới hạn nếu muốn tạo tiếp')

    def check_takes(pid):
        """Run the technical check once per finished take; ffmpeg runs outside the lock."""
        p = load(pid)
        todo = []
        for i, seg in enumerate(p['segments']):
            for k, a in enumerate(seg['attempts']):
                t = task_view(a['task_id'])
                if 'check' not in a and t['status'] == 'completed' and t['filename']:
                    todo.append((i, k, a, t['filename']))
        if not todo:
            return
        ff = ffmpeg_exe()
        if not ff:
            return
        size = target_size(p['info'])
        done = []
        for i, k, a, name in todo:
            seg = p['segments'][i]
            done.append((i, k, a['task_id'], check_clip(ff, Path(CFG.media_dir) / name, round(seg['end'] - seg['start'], 3),
                                                         size, a.get('frame_file'), a.get('frame') == 'chain')))
        with lock:
            p = load(pid)
            for i, k, tid, rep in done:
                a = p['segments'][i]['attempts'][k]
                if a['task_id'] == tid:
                    a['check'] = rep
            save(p)

    def view(p):
        out = json.loads(json.dumps(p))
        out['limits'], out['used'] = limits(p), used(p)
        for s in out['segments']:
            s['attempts'] = [{**a, **task_view(a['task_id'])} for a in s['attempts']]
            if s.get('clean'):
                s['clean'] = {**s['clean'], **task_view(s['clean']['task_id'])}
            s['vague'] = vague_words(s.get('prompt'))
        out['cast'] = out.get('cast') or {'characters': [], 'product': None}
        out['cast_lines'] = cast_refs(p, data=False)[1]
        out['variant_rows'] = []
        for vid in p.get('variants', []):
            try:
                q = load(vid)
            except HTTPException:
                continue  # deleted variant
            out['variant_rows'].append({'id': vid, 'name': q['name'], 'lang': q.get('lang', 'vi'),
                                        'cast': [c['name'] for c in cast_refs(q, data=False)[1]],
                                        'auto': q.get('auto'), 'assembly': q.get('assembly')})
        return out

    MAX_CAST_IMAGES = 7  # Muse takes 8 images per message and the start frame is one of them

    def cast_refs(p, data=True):
        """Library images of the project's cast in send order + labels numbered after the start frame.
        A deleted library item is skipped, not an error."""
        cast = p.get('cast') or {}
        sources = [(g.get('character_library'), cid, 'character', 'nhân vật') for cid in cast.get('characters', [])]
        if cast.get('product'):
            sources.append((g.get('product_library'), cast['product'], 'reference', 'sản phẩm'))
        refs, lines = [], []
        for lib, cid, role, noun in sources:
            if not lib or cid not in lib.items:
                continue
            item = lib.items[cid]
            room = MAX_CAST_IMAGES - len(refs)
            imgs = (lib.images_data(cid) if data else item['images'])[:max(0, room)]
            first = len(refs) + 2
            refs += [(x, role) for x in imgs]
            lines.append({'kind': 'product' if role == 'reference' else 'character', 'id': cid, 'noun': noun,
                          'name': item['name'], 'look': item.get('look', ''),
                          'images': list(range(first, first + len(imgs))), 'dropped': len(item['images']) - len(imgs)})
        return refs, lines

    def data_url(path):
        return 'data:image/jpeg;base64,' + base64.b64encode(Path(path).read_bytes()).decode()

    async def vision_chat(prompt, images, brain='muse'):
        """(reply, note): ChatGPT web when the project picked it, Muse otherwise or when ChatGPT fails."""
        if brain == 'chatgpt':
            import chatgpt_web
            try:
                return await asyncio.to_thread(chatgpt_web.chat, prompt, images, int(CFG.chat_timeout)), ''
            except Exception as exc:  # any ChatGPT failure: Muse still answers, and the user is told
                note = f'ChatGPT lỗi ({exc}), đã dùng Muse.'
                return await muse_chat(prompt, [x for x in images if str(x).startswith('data:image')]), note
        return await muse_chat(prompt, images), ''

    async def muse_chat(prompt, images):
        acc = store.pick_account(rotate=True)
        if not acc:
            raise HTTPException(400, 'Không có tài khoản khả dụng, hãy nhập cookie trước')
        stream = g['safe_chat_stream']

        def go():
            return ''.join(stream(acc['cookies'], prompt, acc.get('cookies_exp'), int(CFG.chat_timeout),
                                  account_id=acc['id'], images=images))
        try:
            return await asyncio.to_thread(go)
        except Exception as exc:
            raise HTTPException(502, f'Muse chưa đọc được ảnh hoặc chưa trả lời: {exc}')

    class SegmentPatch(BaseModel):
        tier: str | None = Field(default=None, pattern='^(micro|strong)$')
        notes: str | None = Field(default=None, max_length=4000)
        prompt: str | None = Field(default=None, max_length=20000)
        image_prompt: str | None = Field(default=None, max_length=4000)
        use_clean: bool | None = None
        chain: bool | None = None  # continuing segment starts from the previous take's cut frame
        chosen: str | None = Field(default=None, max_length=100)  # task id of the take used when assembling

    class FrameRequest(BaseModel):
        t: float

    class LookRequest(BaseModel):
        question: str = Field(min_length=1, max_length=8000)
        start: float = Field(ge=0)
        end: float = Field(gt=0)
        fps: float = Field(default=12, gt=0, le=60)
        width: int = Field(default=240, ge=120, le=480)
        brain: str = Field(default='muse', pattern='^(muse|chatgpt)$')

    class WriteRequest(BaseModel):
        lang: str = Field(default='vi', pattern='^(vi|en)$')

    class ReviseRequest(BaseModel):
        issue: str = Field(default='', max_length=4000)
        lang: str = Field(default='vi', pattern='^(vi|en)$')

    class GenerateRequest(BaseModel):
        indexes: list[int] | None = None
        account_id: str | None = Field(default=None, max_length=100)
        lang: str = Field(default='vi', pattern='^(vi|en)$')

    class HookSuggestRequest(BaseModel):
        count: int = Field(default=5, ge=1, le=10)
        lang: str | None = Field(default=None, pattern='^(vi|en)$')  # default: the project's
        note: str = Field(default='', max_length=500)

    @app.post('/admin/cover/{pid}/hooks/suggest')
    async def suggest_hooks(pid: str, req: HookSuggestRequest, _=Depends(member)):
        """Hook ideas from the project's brain; nothing is saved, the UI appends them to the hook box."""
        p = load(pid)
        lines = cast_refs(p, data=False)[1]
        reply, note = await vision_chat(hook_prompt(p, req.count, req.lang or p.get('lang', 'vi'), lines, req.note),
                                        [data_url(pdir(pid) / 'sheet_0.jpg')], p.get('brain', 'muse'))
        try:
            return {'hooks': parse_hooks(reply, req.count), 'note': note}
        except ValueError as exc:
            raise HTTPException(502, str(exc))

    class CaptionSuggestRequest(BaseModel):
        platform: str = Field(default='tiktok', pattern='^(tiktok|facebook|shopee|youtube)$')
        lang: str | None = Field(default=None, pattern='^(vi|en)$')
        note: str = Field(default='', max_length=500)

    @app.post('/admin/cover/{pid}/caption/suggest')
    async def suggest_caption(pid: str, req: CaptionSuggestRequest, _=Depends(member)):
        """Caption + hashtags from the project's brain; nothing is saved until the next assembly."""
        p = load(pid)
        lines = cast_refs(p, data=False)[1]
        reply, note = await vision_chat(caption_prompt(p, req.platform, req.lang or p.get('lang', 'vi'), lines, req.note),
                                        [data_url(pdir(pid) / 'sheet_0.jpg')], p.get('brain', 'muse'))
        try:
            parts = parse_sections(reply, ('CAPTION', 'HASHTAGS'))
        except ValueError as exc:
            raise HTTPException(502, str(exc))
        return {'caption': parts['caption'][:2000], 'hashtags': ' '.join(parts['hashtags'].split())[:300], 'note': note}

    class CastRequest(BaseModel):
        characters: list[str] = Field(default=[], max_length=3)
        product: str | None = Field(default=None, max_length=100)

    class TextItem(BaseModel):
        text: str = Field(max_length=300)
        start: float = Field(ge=0, le=MAX_DURATION)
        end: float = Field(ge=0, le=MAX_DURATION)
        position: str = Field(default='bottom', pattern='^(top|center|bottom)$')
        style: str = Field(default='caption', pattern='^(caption|title|cta)$')

    class VoiceOptions(BaseModel):
        offset: float = Field(default=0.0, ge=0, le=MAX_DURATION)  # seconds into the cover where the voice starts
        volume: float = Field(default=1.0, ge=0, le=3)
        duck: bool = True  # turn the soundtrack down while the voice speaks

    class PostInfo(BaseModel):
        platform: str = Field(default='tiktok', pattern='^(tiktok|facebook|shopee|youtube)$')
        link: str = Field(default='', max_length=500, pattern=r'^(https?://\S+)?$')
        caption: str = Field(default='', max_length=2000)
        hashtags: str = Field(default='', max_length=300)

    class AssembleRequest(BaseModel):
        keep_audio: bool = False
        audio: str = Field(default='source', pattern='^(source|music|vocals)$')  # with keep_audio: whole track or a stem
        size: str = Field(default='720', pattern='^(720|1080)$')
        texts: list[TextItem] = Field(default=[], max_length=30)
        voice: VoiceOptions | None = None  # None = no voice-over even if one was uploaded
        hooks: list[str] = Field(default=[], max_length=10)  # one cover per hook, the hook shown on top at the start
        hook_len: float = Field(default=2.5, ge=0.5, le=10)
        post: PostInfo | None = None  # caption written next to each exported video as <name>.txt

    class ScoreRequest(BaseModel):
        task_id: str | None = Field(default=None, max_length=100)
        judge: bool = True  # ask Muse to review the frames (a chat, not a generation)
        track: bool = True  # MediaPipe motion comparison (CPU seconds)

    class AutofixRequest(BaseModel):
        target: int = Field(default=75, ge=1, le=100)
        rounds: int = Field(default=3, ge=1, le=10)  # new takes at most; project limits still apply
        judge: bool = True
        track: bool = True
        lang: str = Field(default='vi', pattern='^(vi|en)$')
        account_id: str | None = Field(default=None, max_length=100)

    class VariantItem(BaseModel):
        name: str = Field(min_length=1, max_length=100)
        characters: list[str] = Field(default=[], max_length=3)
        product: str | None = Field(default=None, max_length=100)
        lang: str = Field(default='vi', pattern='^(vi|en)$')

    class VariantsRequest(BaseModel):
        variants: list[VariantItem] = Field(min_length=1, max_length=10)

    class PipelineRequest(BaseModel):
        mode: str = Field(default='auto', pattern='^(assist|auto)$')  # assist: stop after prompts for review
        target: int = Field(default=75, ge=1, le=100)
        rounds: int = Field(default=2, ge=1, le=10)
        judge: bool = True
        track: bool = True
        clean: bool = True       # clean first frames with the new cast at scene starts (when characters are swapped)
        assemble: bool = True
        lang: str | None = Field(default=None, pattern='^(vi|en)$')  # default: the project's (variant's) language
        account_id: str | None = Field(default=None, max_length=100)

    class TrackRequest(BaseModel):
        task_id: str | None = Field(default=None, max_length=100)  # default: the take used when assembling

    class LimitsRequest(BaseModel):
        max_attempts: int = Field(ge=1, le=50)   # takes per segment
        budget: int = Field(ge=1, le=1000)       # Muse generations (videos + clean frames) for the whole project

    @app.post('/admin/cover')
    async def create(file: UploadFile = File(...), name: str = Form(default=''), _=Depends(member)):
        ext = Path(file.filename or '').suffix.lower()
        if ext not in VIDEO_EXTS:
            raise HTTPException(400, 'Chỉ nhận video MP4, MOV, WEBM')
        ff = need_ff()
        pid = uuid.uuid4().hex[:12]
        d = root / pid
        d.mkdir(parents=True)
        src = d / ('source' + ext)  # ASCII name: Muse rejects non-ASCII uploads with HTTP 400
        size = 0
        try:
            with open(src, 'wb') as fh:
                while chunk := await file.read(1024 * 1024):
                    size += len(chunk)
                    if size > MAX_UPLOAD:
                        raise HTTPException(413, 'Video tối đa 300 MB')
                    fh.write(chunk)
            result = await asyncio.to_thread(analyze, ff, src, d)
        except HTTPException:
            shutil.rmtree(d, ignore_errors=True)
            raise
        except (ValueError, RuntimeError) as exc:
            shutil.rmtree(d, ignore_errors=True)
            raise HTTPException(400, str(exc))
        p = {'id': pid, 'name': name.strip()[:200] or Path(file.filename or 'video').stem[:200],
             'created': int(time.time()), 'source': src.name, 'assembly': None, **result}
        save(p)
        return view(p)

    @app.get('/admin/cover')
    def list_projects(_=Depends(member)):
        out = []
        for f in root.glob('*/project.json') if root.exists() else []:
            try:
                p = json.loads(f.read_text('utf-8'))
            except ValueError:
                continue
            out.append({'id': p['id'], 'name': p['name'], 'created': p['created'],
                        'duration': p['info']['duration'], 'segments': len(p['segments'])})
        return sorted(out, key=lambda x: -x['created'])

    @app.get('/admin/cover/{pid}')
    def get_project(pid: str, _=Depends(member)):
        check_takes(pid)
        return view(load(pid))

    @app.patch('/admin/cover/{pid}/limits')
    def set_limits(pid: str, req: LimitsRequest, _=Depends(member)):
        with lock:
            p = load(pid)
            p['limits'] = req.model_dump()
            save(p)
        return view(p)

    class BrainRequest(BaseModel):
        brain: str | None = Field(default=None, pattern='^(muse|chatgpt)$')
        video: bool | None = None  # ChatGPT only: also attach the segment's mp4 so it can extract frames itself

    @app.patch('/admin/cover/{pid}/brain')
    def set_brain(pid: str, req: BrainRequest, _=Depends(member)):
        with lock:
            p = load(pid)
            if req.brain is not None:
                p['brain'] = req.brain
            if req.video is not None:
                p['gpt_video'] = req.video
            save(p)
        return view(p)

    @app.get('/admin/cover-chatgpt/status')
    def chatgpt_status(_=Depends(member)):
        import chatgpt_web
        return chatgpt_web.status()

    @app.post('/admin/cover-chatgpt/open')
    def chatgpt_open(_=Depends(member)):
        import chatgpt_web
        try:
            chatgpt_web.open_login()
        except Exception as exc:
            raise HTTPException(502, str(exc))
        return chatgpt_web.status()

    @app.delete('/admin/cover/{pid}')
    def delete_project(pid: str, _=Depends(member)):
        shutil.rmtree(pdir(pid), ignore_errors=True)
        return {'ok': True}

    track_lock = threading.Lock()  # ponytail: MediaPipe is CPU-heavy, one analysis at a time

    def source_track(pid, i, ff):
        """Tracking of the source segment, cached: the source never changes. Call with track_lock held."""
        import motion_track as mt
        p = load(pid)
        seg = p['segments'][i]
        cache = pdir(pid) / f'track_src_{i}.json'
        src = json.loads(cache.read_text('utf-8')) if cache.is_file() else None
        if not src or src.get('span') != [seg['start'], seg['end']] or 'hand_xy' not in src:
            src = {**mt.track(ff, pdir(pid) / p['source'], seg['start'], round(seg['end'] - seg['start'], 3),
                              Path(CFG.data_dir) / 'models'), 'span': [seg['start'], seg['end']]}
            cache.write_text(json.dumps(src), encoding='utf-8')
        return src

    def motion_of(pid, i, filename, ff):
        """Motion comparison of a take against its (cached) source segment."""
        import motion_track as mt
        with track_lock:
            seg = load(pid)['segments'][i]
            src = source_track(pid, i, ff)
            return mt.compare(src, mt.track(ff, Path(CFG.media_dir) / filename, 0, round(seg['end'] - seg['start'], 3),
                                            Path(CFG.data_dir) / 'models'))

    def prepare_reading(pid, i):
        """Before Muse writes a prompt: dense sheets for fast moments (older projects lack them) and the
        source motion timeline. Both are extra evidence; missing ffmpeg/MediaPipe just means less of it."""
        import motion_track as mt
        ff = ffmpeg_exe()
        if not ff:
            return None
        p = load(pid)
        seg = p['segments'][i]
        if 'bursts' not in seg:  # ffmpeg runs outside the lock; only the stored list is written under it
            burst_sheets(ff, pdir(pid) / p['source'], pdir(pid), i, scene_scores(ff, pdir(pid) / p['source']), seg)
            with lock:
                p = load(pid)
                p['segments'][i]['bursts'] = seg['bursts']
                save(p)
        if not have_tracking():
            return None
        try:
            with track_lock:
                src = source_track(pid, i, ff)
        except Exception:
            return None
        return mt.timeline(src, [(b['start'] - seg['start'], b['end'] - seg['start']) for b in seg['bursts']])

    def have_tracking():
        try:
            import cv2, mediapipe  # noqa: F401
            return True
        except ImportError:
            return False

    def set_field(pid, i, tid, key, value):
        with lock:
            p = load(pid)
            for a in p['segments'][i]['attempts']:
                if a['task_id'] == tid:
                    a[key] = value
            save(p)

    def score_core(pid, i, tid, filename, ff, judge=True, motion=True):
        """Technical check + motion comparison + (optionally) Muse's review -> stored 0–100 score with reasons."""
        check_takes(pid)
        a = next(x for x in load(pid)['segments'][i]['attempts'] if x['task_id'] == tid)
        track = a.get('track') if (a.get('track') or {}).get('status') == 'done' else None
        if track is None and motion and have_tracking():
            try:
                track = {'status': 'done', 'at': int(time.time()), **motion_of(pid, i, filename, ff)}
                set_field(pid, i, tid, 'track', track)
            except Exception as exc:  # tracking is optional evidence; the score still stands without it
                track = None
                set_field(pid, i, tid, 'track', {'status': 'error', 'error': str(exc) or type(exc).__name__})
        review = None
        if judge:
            p = load(pid)
            seg = p['segments'][i]
            out = pdir(pid) / f'gen_sheet_{i}.jpg'
            segment_sheet(ff, Path(CFG.media_dir) / filename, out, 0, seg['end'] - seg['start'])
            refs, lines = cast_refs(p)
            reply, note = asyncio.run(vision_chat(judge_prompt(p, i, lines), [data_url(pdir(pid) / f'sheet_{i}.jpg'), data_url(out)]
                                                  + [r for r, _ in refs], p.get('brain', 'muse')))
            review = parse_judge(reply)
            review['by'] = 'chatgpt' if p.get('brain') == 'chatgpt' and not note else 'muse'
            if note:
                review['note'] = note
        a = next(x for x in load(pid)['segments'][i]['attempts'] if x['task_id'] == tid)
        res = score_take(a.get('check'), track, review)
        res['issues'] = [x['label'] for x in res['parts']] + (review['issues'] if review else [])
        res['review'] = review
        set_field(pid, i, tid, 'score', {'status': 'done', 'at': int(time.time()), **res})
        return res

    def score_worker(pid, i, tid, filename, ff, judge, motion):
        try:
            score_core(pid, i, tid, filename, ff, judge, motion)
        except Exception as exc:
            set_field(pid, i, tid, 'score', {'status': 'error', 'error': getattr(exc, 'detail', None) or str(exc) or type(exc).__name__})

    @app.post('/admin/cover/{pid}/segments/{i}/score')
    def score_endpoint(pid: str, i: int, req: ScoreRequest, _=Depends(member)):
        """Score one take in the background (default: the take used when assembling)."""
        ff = need_ff()
        with lock:
            p = load(pid)
            seg = seg_of(p, i)
            t = task_view(req.task_id) if req.task_id else take(seg)
            a = next((x for x in seg['attempts'] if t and x['task_id'] == t['task_id']), None)
            if not a or t['status'] != 'completed' or not t['filename']:
                raise HTTPException(400, f'Đoạn {i + 1} chưa có bản tạo xong để chấm')
            if (a.get('score') or {}).get('status') == 'running':
                raise HTTPException(409, 'Đang chấm bản này, chờ xong')
            a['score'] = {'status': 'running'}
            save(p)
        threading.Thread(target=score_worker, args=(pid, i, a['task_id'], t['filename'], ff, req.judge, req.track), daemon=True).start()
        return view(load(pid))

    def autofix_worker(pid, i, req, ff):
        """Generate → score → (below target) Muse rewrites the prompt from the found issues → generate again,
        at most `rounds` new takes, within the project's take and generation limits. Keeps the best take."""
        def upd(**kw):
            with lock:
                p = load(pid)
                p['segments'][i]['autofix'].update(kw)
                save(p)

        def log(entry):
            with lock:
                p = load(pid)
                p['segments'][i]['autofix']['log'].append(entry)
                save(p)

        def stopping():
            return load(pid)['segments'][i]['autofix'].get('stop')

        def fix(res):
            upd(step='Muse đang sửa prompt theo lỗi')
            asyncio.run(revise_core(pid, i, '\n'.join(f'- {x}' for x in res['issues']) or 'điểm thấp; tự so sánh hai bảng', req.lang))

        wait = getattr(CFG, 'video_timeout', 1800) + 600
        reason = None
        try:
            t = take(load(pid)['segments'][i])
            if t:  # start from what the segment already has
                a = next(x for x in load(pid)['segments'][i]['attempts'] if x['task_id'] == t['task_id'])
                done = (a.get('score') or {}).get('status') == 'done'
                upd(step='Đang chấm bản hiện có')
                res = a['score'] if done else score_core(pid, i, t['task_id'], t['filename'], ff, req.judge, req.track)
                log({'round': 0, 'task_id': t['task_id'], 'score': res['score']})
                if res['score'] >= req.target:
                    reason = f'Bản hiện có đạt {res["score"]} điểm (mục tiêu {req.target})'
                else:
                    fix(res)
            for r in range(1, req.rounds + 1):
                if reason:
                    break
                if stopping():
                    reason = 'Đã dừng theo yêu cầu'
                    break
                p = load(pid)
                seg = p['segments'][i]
                cap = limits(p)['max_attempts']
                if len(seg['attempts']) >= cap:
                    reason = f'Đã chạm giới hạn {cap} lần tạo cho đoạn này'
                    break
                try:
                    spend(p, 1)
                except HTTPException as exc:
                    reason = exc.detail
                    break
                upd(round=r, step='Đang tạo video')
                frame, kind = start_frame(p, i, ff)
                asyncio.run(submit(pid, i, seg['prompt'], frame, kind, req.lang, req.account_id))
                tid = load(pid)['segments'][i]['attempts'][-1]['task_id']
                end = time.time() + wait
                while True:
                    t = task_view(tid)
                    if t['status'] in ('completed', 'failed', 'missing') or time.time() > end:
                        break
                    time.sleep(3)
                if t['status'] != 'completed' or not t['filename']:
                    log({'round': r, 'task_id': tid, 'score': None, 'error': t.get('error') or t['status']})
                    continue
                upd(step='Đang chấm điểm')
                res = score_core(pid, i, tid, t['filename'], ff, req.judge, req.track)
                log({'round': r, 'task_id': tid, 'score': res['score']})
                if res['score'] >= req.target:
                    reason = f'Đạt {res["score"]} điểm ở vòng {r} (mục tiêu {req.target})'
                elif r < req.rounds and not stopping():
                    fix(res)
            reason = reason or f'Hết {req.rounds} vòng, chưa đạt mục tiêu {req.target}'
            status = 'done'
        except Exception as exc:
            reason = getattr(exc, 'detail', None) or str(exc) or type(exc).__name__
            status = 'error'
        # keep the best scored take for assembling
        with lock:
            p = load(pid)
            seg = p['segments'][i]
            scored = [a for a in seg['attempts'] if (a.get('score') or {}).get('status') == 'done']
            best = max(scored, key=lambda a: a['score']['score'], default=None)
            if best:
                seg['chosen'] = best['task_id']
            seg['autofix'].update(status=status, step=None, message=reason, stop=False,
                                  best=best['score']['score'] if best else None)
            save(p)

    @app.post('/admin/cover/{pid}/segments/{i}/autofix')
    def autofix(pid: str, i: int, req: AutofixRequest, _=Depends(member)):
        ff = need_ff()
        with lock:
            p = load(pid)
            seg = seg_of(p, i)
            if not seg.get('prompt', '').strip():
                raise HTTPException(400, f'Đoạn {i + 1} chưa có prompt')
            if seg.get('cast_stale'):
                raise HTTPException(409, STALE_MSG.format(n=i + 1))
            if (seg.get('autofix') or {}).get('status') == 'running':
                raise HTTPException(409, 'Vòng tự sửa của đoạn này đang chạy')
            if seg.get('waiting_chain') or (latest(seg) or {}).get('status') in ('queued', 'processing'):
                raise HTTPException(409, f'Đoạn {i + 1} đang tạo, chờ xong')
            seg['autofix'] = {'status': 'running', 'round': 0, 'rounds': req.rounds, 'target': req.target, 'judge': req.judge,
                              'step': 'Bắt đầu', 'log': [], 'started': int(time.time())}
            save(p)
        threading.Thread(target=autofix_worker, args=(pid, i, req, ff), daemon=True).start()
        return view(load(pid))

    @app.post('/admin/cover/{pid}/segments/{i}/autofix/stop')
    def autofix_stop(pid: str, i: int, _=Depends(member)):
        with lock:
            p = load(pid)
            a = seg_of(p, i).get('autofix') or {}
            if a.get('status') == 'running':
                a['stop'] = True
                a['step'] = 'Sẽ dừng sau bước hiện tại'
                save(p)
        return view(load(pid))

    def track_worker(pid, i, tid, filename, ff):
        try:
            res = motion_of(pid, i, filename, ff)
            set_field(pid, i, tid, 'track', {'status': 'done', 'at': int(time.time()), **res})
        except Exception as exc:
            set_field(pid, i, tid, 'track', {'status': 'error', 'error': str(exc) or type(exc).__name__})

    @app.post('/admin/cover/{pid}/segments/{i}/track')
    def track_take(pid: str, i: int, req: TrackRequest, _=Depends(member)):
        """Pose, face, hands and optical flow of a take against its source segment, in the background."""
        if not have_tracking():
            raise HTTPException(503, 'Chưa cài mediapipe/opencv. Chạy lại 01_CAI_DAT.bat (hoặc pip install -r requirements.txt)')
        ff = need_ff()
        with lock:
            p = load(pid)
            seg = seg_of(p, i)
            t = task_view(req.task_id) if req.task_id else take(seg)
            a = next((x for x in seg['attempts'] if t and x['task_id'] == t['task_id']), None)
            if not a or t['status'] != 'completed' or not t['filename']:
                raise HTTPException(400, f'Đoạn {i + 1} chưa có bản tạo xong để phân tích')
            if (a.get('track') or {}).get('status') == 'running':
                raise HTTPException(409, 'Đang phân tích bản này, chờ xong')
            a['track'] = {'status': 'running'}
            save(p)
        threading.Thread(target=track_worker, args=(pid, i, a['task_id'], t['filename'], ff), daemon=True).start()
        return view(load(pid))

    BIG_FILES = ('source', 'preview')  # hard-linked into variants, never rewritten in place

    @app.post('/admin/cover/{pid}/variants')
    def make_variants(pid: str, req: VariantsRequest, _=Depends(member)):
        """Copies of a project for other characters/products/languages: same measured source, segments and finish
        settings, no prompts or takes yet. Large files are hard-linked, not copied."""
        import os
        p = load(pid)
        for v in req.variants:
            for cid in v.characters:
                if cid not in g['character_library'].items:
                    raise HTTPException(404, f'Không có nhân vật {cid}')
            if v.product and v.product not in g['product_library'].items:
                raise HTTPException(404, f'Không có sản phẩm {v.product}')
        src_dir, made = pdir(pid), []
        for v in req.variants:
            vid = uuid.uuid4().hex[:12]
            d = root / vid
            d.mkdir(parents=True)
            for f in src_dir.iterdir():
                if not f.is_file() or f.name.startswith(('project.', 'voice', 'gen_sheet_', 'chain_', 'preview_tmp')):
                    continue
                if f.stem in BIG_FILES:
                    try:
                        os.link(f, d / f.name)
                        continue
                    except OSError:
                        pass  # other filesystem: copy
                shutil.copy2(f, d / f.name)
            q = json.loads(json.dumps(p))
            q.update(id=vid, name=f'{p["name"]} · {v.name}'[:200], created=int(time.time()), parent=pid, variants=[],
                     cast={'characters': v.characters, 'product': v.product}, lang=v.lang, assembly=None, voice=None,
                     used=0, auto=None)
            for seg in q['segments']:
                for k in ('waiting_chain', 'chain_error', 'autofix'):
                    seg.pop(k, None)
                seg.update(prompt='', image_prompt='', warnings='', attempts=[], clean=None, use_clean=False, chosen=None)
            save(q)
            made.append(vid)
        with lock:
            p = load(pid)
            p['variants'] = p.get('variants', []) + made
            save(p)
        return {'created': made, 'project': view(p)}

    def wait_task(tid, timeout):
        end = time.time() + timeout
        while True:
            t = task_view(tid)
            if t['status'] in ('completed', 'failed', 'missing') or time.time() > end:
                return t
            time.sleep(3)

    def run_pipeline(pid, req, ff, phase):
        """assist/auto mode for one project: prompts (+ clean frames) -> [assist: wait for review] -> per segment
        self-correction loop in order (continuing shots chain from the take just chosen) -> assembly."""
        def upd(**kw):
            with lock:
                p = load(pid)
                p['auto'] = {**(p.get('auto') or {}), **kw}
                save(p)

        def log(text):
            with lock:
                p = load(pid)
                p['auto'].setdefault('log', []).append({'at': int(time.time()), 'text': text})
                save(p)

        def stopping():
            return (load(pid).get('auto') or {}).get('stop')

        lang = req.lang or load(pid).get('lang', 'vi')
        wait = getattr(CFG, 'video_timeout', 1800) + 600
        try:
            n = len(load(pid)['segments'])
            if phase == 'prepare':
                for i in range(n):
                    if stopping():
                        raise InterruptedError
                    seg_i = load(pid)['segments'][i]
                    if not seg_i.get('prompt', '').strip() or seg_i.get('cast_stale'):
                        upd(step=f'Muse viết prompt đoạn {i + 1}/{n}')
                        asyncio.run(write_core(pid, i, lang))
                        log(f'Đã viết prompt đoạn {i + 1}')
                p = load(pid)
                cleaned = 0
                if req.clean and (p.get('cast', {}).get('characters') or p.get('cast', {}).get('product')):
                    for i, seg in enumerate(p['segments']):
                        if stopping():
                            raise InterruptedError
                        if chains(seg, i) or not seg.get('image_prompt', '').strip() or seg.get('use_clean'):
                            continue
                        upd(step=f'Tạo khung sạch có nhân vật mới cho đoạn {i + 1}')
                        clean_frame(pid, i, None)
                        t = wait_task(load(pid)['segments'][i]['clean']['task_id'], wait)
                        if t['status'] == 'completed':
                            with lock:
                                q = load(pid)
                                q['segments'][i]['use_clean'] = True
                                save(q)
                            cleaned += 1
                            log(f'Khung sạch đoạn {i + 1} xong, dùng làm khung đầu')
                        else:
                            log(f'Khung sạch đoạn {i + 1} lỗi ({t.get("error") or t["status"]}), dùng khung gốc')
                if req.mode == 'assist':
                    upd(status='waiting', step=None,
                        message='Đã viết prompt' + (f' và tạo {cleaned} khung sạch có nhân vật mới' if cleaned else '') +
                                '. Xem lại từng đoạn, sửa nếu cần, rồi bấm Tiếp tục để tạo video')
                    return
            for i in range(n):
                if stopping():
                    raise InterruptedError
                upd(step=f'Vòng tự sửa đoạn {i + 1}/{n}')
                af = AutofixRequest(target=req.target, rounds=req.rounds, judge=req.judge, track=req.track,
                                    lang=lang, account_id=req.account_id)
                with lock:
                    q = load(pid)
                    q['segments'][i]['autofix'] = {'status': 'running', 'round': 0, 'rounds': af.rounds, 'target': af.target,
                                                   'judge': af.judge, 'step': 'Bắt đầu', 'log': [], 'started': int(time.time())}
                    save(q)
                autofix_worker(pid, i, af, ff)
                seg = load(pid)['segments'][i]
                log(f'Đoạn {i + 1}: {seg["autofix"].get("message")}')
                if not take(seg):
                    raise RuntimeError(f'Đoạn {i + 1} không có bản tạo dùng được; dừng')
            if req.assemble:
                if stopping():
                    raise InterruptedError
                upd(step='Đang ghép bản cover')
                finish = load(pid).get('finish') or {}
                assemble_cover(pid, AssembleRequest(**{k: v for k, v in finish.items() if k not in ('voice', 'hooks')},
                                                    voice=finish.get('voice') if load(pid).get('voice') else None), None)
                end = time.time() + 1800
                while (load(pid).get('assembly') or {}).get('status') == 'running' and time.time() < end:
                    time.sleep(1)
                a = load(pid).get('assembly') or {}
                if a.get('status') != 'done':
                    raise RuntimeError(f'Ghép lỗi: {a.get("error") or a.get("status")}')
                log('Đã ghép bản cover')
            upd(status='done', step=None, stop=False, message='Hoàn tất' + (', đã ghép bản cover' if req.assemble else ''))
        except InterruptedError:
            upd(status='stopped', step=None, stop=False, message='Đã dừng theo yêu cầu')
        except Exception as exc:
            upd(status='error', step=None, stop=False, message=getattr(exc, 'detail', None) or str(exc) or type(exc).__name__)

    def start_pipeline(pid, req, step='Bắt đầu'):
        with lock:
            p = load(pid)
            if (p.get('auto') or {}).get('status') == 'running':
                raise HTTPException(409, f'Dự án {p["name"]} đang chạy tự động')
            p['auto'] = {'status': 'running', 'mode': req.mode, 'step': step, 'log': [], 'opts': req.model_dump(),
                         'started': int(time.time())}
            save(p)

    @app.post('/admin/cover/{pid}/auto')
    def auto_run(pid: str, req: PipelineRequest, _=Depends(member)):
        ff = need_ff()
        start_pipeline(pid, req)
        threading.Thread(target=run_pipeline, args=(pid, req, ff, 'prepare'), daemon=True).start()
        return view(load(pid))

    @app.post('/admin/cover/{pid}/auto/continue')
    def auto_continue(pid: str, _=Depends(member)):
        """Assisted mode: after the prompts were reviewed, generate, self-correct and assemble."""
        ff = need_ff()
        a = load(pid).get('auto') or {}
        if a.get('status') != 'waiting':
            raise HTTPException(400, 'Không có bước nào đang chờ duyệt')
        req = PipelineRequest(**a['opts'])
        start_pipeline(pid, req)
        threading.Thread(target=run_pipeline, args=(pid, req, ff, 'produce'), daemon=True).start()
        return view(load(pid))

    @app.post('/admin/cover/{pid}/auto/stop')
    def auto_stop(pid: str, _=Depends(member)):
        with lock:
            p = load(pid)
            a = p.get('auto') or {}
            if a.get('status') == 'running':
                a['stop'] = True
                a['step'] = 'Sẽ dừng sau bước hiện tại'
                for seg in p['segments']:  # also end a running self-correction loop early
                    if (seg.get('autofix') or {}).get('status') == 'running':
                        seg['autofix']['stop'] = True
            elif a.get('status') == 'waiting':
                a.update(status='stopped', message='Đã huỷ ở bước duyệt')
            save(p)
        return view(load(pid))

    @app.post('/admin/cover/{pid}/variants/run')
    def run_variants(pid: str, req: PipelineRequest, _=Depends(member)):
        """Batch: the same mode for every variant of this project, one after another (Muse runs one job at a time)."""
        ff = need_ff()
        ids = [v for v in load(pid).get('variants', []) if (root / v / 'project.json').is_file()]
        if not ids:
            raise HTTPException(400, 'Dự án chưa có biến thể')
        busy = [load(v)['name'] for v in ids if (load(v).get('auto') or {}).get('status') == 'running']
        if busy:
            raise HTTPException(409, f'Biến thể đang chạy: {", ".join(busy)}')
        for vid in ids:
            start_pipeline(vid, req, 'Chờ tới lượt')

        def batch():
            for vid in ids:
                if (load(vid).get('auto') or {}).get('stop'):
                    with lock:
                        q = load(vid)
                        q['auto'].update(status='stopped', step=None, stop=False, message='Đã dừng trước khi tới lượt')
                        save(q)
                    continue
                run_pipeline(vid, req, ff, 'prepare')
        threading.Thread(target=batch, daemon=True).start()
        return view(load(pid))

    preview_lock = threading.Lock()  # ponytail: one transcode at a time across projects; per-project locks if it queues

    @app.get('/admin/cover/{pid}/preview.mp4')
    def source_preview(pid: str, _=Depends(member)):
        """Source re-encoded once to H.264 at the output size, keyframe every 0.5s: plays in every browser (HEVC
        sources often do not) and seeks precisely for the side-by-side compare."""
        d = pdir(pid)
        out = d / 'preview.mp4'
        if not out.is_file():
            ff = need_ff()
            with preview_lock:
                if not out.is_file():
                    p = load(pid)
                    tmp = d / 'preview_tmp.mp4'
                    try:
                        run(ff, ['-i', str(d / p['source']), '-vf', f'scale={target_size(p["info"])[0]}:-2',
                                 '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '26', '-pix_fmt', 'yuv420p', '-g', '12',
                                 '-c:a', 'aac', '-b:a', '128k', '-movflags', '+faststart', '-y', str(tmp)])
                    except RuntimeError as exc:
                        raise HTTPException(500, f'Không tạo được bản xem của video gốc: {exc}')
                    tmp.replace(out)
        return FileResponse(out, media_type='video/mp4')

    @app.get('/admin/cover/{pid}/files/{name}')
    def get_file(pid: str, name: str, _=Depends(member)):
        if not FILE_RE.match(name):
            raise HTTPException(404, 'Không có file')
        f = pdir(pid) / name
        if not f.is_file():
            raise HTTPException(404, 'Không có file')
        return FileResponse(f)

    @app.patch('/admin/cover/{pid}/cast')
    def set_cast(pid: str, req: CastRequest, _=Depends(member)):
        chars = list(dict.fromkeys(req.characters))
        lib, plib = g.get('character_library'), g.get('product_library')
        if any(not lib or c not in lib.items for c in chars):
            raise HTTPException(404, 'Không tìm thấy nhân vật trong thư viện')
        if req.product and (not plib or req.product not in plib.items):
            raise HTTPException(404, 'Không tìm thấy sản phẩm trong thư viện')
        with lock:
            p = load(pid)
            cast = {'characters': chars, 'product': req.product}
            if cast != (p.get('cast') or {'characters': [], 'product': None}):
                # Written prompts describe the old person/product (e.g. the source's red nails): they must be rewritten.
                for seg in p['segments']:
                    if seg.get('prompt', '').strip():
                        seg['cast_stale'] = True
            p['cast'] = cast
            save(p)
        return view(p)

    @app.patch('/admin/cover/{pid}/segments/{i}')
    def patch_segment(pid: str, i: int, req: SegmentPatch, _=Depends(member)):
        with lock:
            p = load(pid)
            seg_of(p, i).update({k: v for k, v in req.model_dump().items() if v is not None})
            save(p)
        return view(p)

    @app.post('/admin/cover/{pid}/segments/{i}/frame')
    def pick_frame(pid: str, i: int, req: FrameRequest, _=Depends(member)):
        ff = need_ff()
        with lock:
            p = load(pid)
            seg = seg_of(p, i)
            if not seg['start'] <= req.t < seg['end']:
                raise HTTPException(400, f'Chọn khung trong giây {seg["start"]:.2f}–{seg["end"]:.2f}')
            try:
                first_frame(ff, pdir(pid) / p['source'], pdir(pid), i, req.t)
            except RuntimeError as exc:
                raise HTTPException(400, str(exc))
            seg.update(frame_t=round(req.t, 3), use_clean=False, text=read_text(pdir(pid), i))
            save(p)
        return view(p)

    @app.post('/admin/cover/{pid}/look')
    async def look(pid: str, req: LookRequest, _=Depends(member)):
        """Ask Muse a question about one dense, time-stamped sheet of the source (a chat, no generation).
        Measures how many frames per second Muse still reads correctly."""
        p = load(pid)
        end = min(req.end, p['info']['duration'])
        if end <= req.start or (end - req.start) * req.fps > LOOK_MAX_TILES:
            raise HTTPException(400, f'Tối đa {LOOK_MAX_TILES} khung một lần (độ dài × khung/giây)')
        out = pdir(pid) / f'look_{round(req.fps)}.jpg'
        await asyncio.to_thread(look_sheet, need_ff(), pdir(pid) / p['source'], out, req.start, end - req.start, req.fps, req.width)
        reply, note = await vision_chat(req.question, [data_url(out)], req.brain)
        return {'reply': reply, 'note': note, 'sheet': out.name, 'tiles': math.ceil((end - req.start) * req.fps)}

    @app.post('/admin/cover/{pid}/segments/{i}/write')
    async def write_prompt(pid: str, i: int, req: WriteRequest, _=Depends(member)):
        return await write_core(pid, i, req.lang)

    async def write_core(pid, i, lang):
        seg_of(load(pid), i)
        motion = await asyncio.to_thread(prepare_reading, pid, i)
        p = load(pid)
        d = pdir(pid)
        refs, lines = cast_refs(p)
        images = ([data_url(d / f'sheet_{i}.jpg'), data_url(d / f'grid_{i}.jpg')] + [r for r, _ in refs]
                  + [data_url(d / f'burst_{i}_{j}.jpg') for j in range(len(p['segments'][i].get('bursts') or []))])
        extra = ''
        if p.get('brain') == 'chatgpt' and p.get('gpt_video'):
            seg = p['segments'][i]
            clip = d / f'clip_{i}.mp4'
            if not clip.is_file():
                await asyncio.to_thread(segment_clip, need_ff(), d / p['source'], clip, seg['start'], seg['end'] - seg['start'])
            if clip.stat().st_size <= MAX_CLIP:
                images.append('data:video/mp4;base64,' + base64.b64encode(clip.read_bytes()).decode())
                extra = VIDEO_NOTE.format(L=round(seg['end'] - seg['start'], 2))
        ask = cover_prompt(p, i, lang, lines, motion) + extra
        seg = p['segments'][i]
        L = round(seg['end'] - seg['start'], 2)
        first, wins, looked = None, [], ''
        if p.get('brain', 'muse') == 'muse':  # ChatGPT with the clip cuts its own frames
            first = await vision_chat(ask + RELOOK_ASK.format(n=RELOOK_MAX, L=RELOOK_LEN, fps=RELOOK_FPS), images)
            wins = parse_relook(first[0], L)
        if wins:
            nth = len(images) + 1
            for j, (a, b) in enumerate(wins):
                out = d / f'relook_{i}_{j}.jpg'
                await asyncio.to_thread(look_sheet, need_ff(), d / p['source'], out, seg['start'] + a, b - a, RELOOK_FPS, label=a)
                images = images + [data_url(out)]  # new list: the first ask keeps what it sent
            ask += relook_lines(wins, nth)
            looked = 'Muse xin xem lại ' + ', '.join(f'giây {a:.2f}–{b:.2f}' for a, b in wins) + f' ở {RELOOK_FPS} khung/giây.'
            first = None
        # Muse gets one more try when the prompt leaves out the chosen cast. ChatGPT is asked once: a resend
        # re-uploads every image (and the clip) into a new chat, minutes for a fix the user can ask for.
        tries = 1 if p.get('brain') == 'chatgpt' else 2
        resent = ''
        for retry in range(tries):
            reply, note = first if retry == 0 and first else await vision_chat(ask, images, p.get('brain', 'muse'))
            try:
                parts = parse_sections(reply)
            except ValueError as exc:
                raise HTTPException(502, str(exc))
            miss = sorted(set(missing_cast(parts['video'], lines) + (missing_cast(parts['image'], lines) if parts['image'] else [])))
            if not miss or retry == tries - 1:
                break
            resent = f'Đã gửi lại lần 2 vì bản đầu quên {", ".join(miss)}.'
            ask = (cover_prompt(p, i, lang, lines, motion) + extra + (relook_lines(wins, nth) if wins else '')
                   + '\nLần trước prompt bỏ quên ' + ', '.join(miss)
                   + '. Viết lại: cả prompt video và prompt ảnh phải thay người/sản phẩm gốc bằng mục đã chọn và gọi đúng số ảnh.')
        note = join_note(looked, join_note(resent, note))
        if miss:
            note = join_note(note, 'Prompt chưa gọi tới mục đã chọn: ' + ', '.join(miss) + '. Bấm viết lại hoặc sửa tay.')
        with lock:
            p = load(pid)
            seg_of(p, i).update(prompt=parts['video'], image_prompt=parts['image'], warnings=join_note(note, parts['notes']),
                                cast_stale=False, relook=[{'start': a, 'end': b} for a, b in wins])
            save(p)
        return view(p)

    @app.post('/admin/cover/{pid}/segments/{i}/revise')
    async def revise(pid: str, i: int, req: ReviseRequest, _=Depends(member)):
        return await revise_core(pid, i, req.issue, req.lang)

    async def revise_core(pid, i, issue, lang):
        """Muse compares the source sheet with the latest take's sheet and rewrites the prompt for the given issues."""
        ff = need_ff()
        p = load(pid)
        seg = seg_of(p, i)
        done = [task_view(a['task_id']) for a in seg['attempts']]
        done = [a for a in done if a['status'] == 'completed' and a['filename']]
        if not seg.get('prompt') or not done:
            raise HTTPException(400, 'Cần có prompt và một video đã tạo xong cho đoạn này')
        d = pdir(pid)
        out = d / f'gen_sheet_{i}.jpg'
        try:
            await asyncio.to_thread(segment_sheet, ff, Path(CFG.media_dir) / done[-1]['filename'], out, 0,
                                    seg['end'] - seg['start'])
        except RuntimeError as exc:
            raise HTTPException(400, str(exc))
        refs, lines = cast_refs(p)
        reply, note = await vision_chat(revise_prompt(p, i, issue, lang, lines),
                                        [data_url(d / f'sheet_{i}.jpg'), data_url(out)] + [r for r, _ in refs],
                                        p.get('brain', 'muse'))
        try:
            parts = parse_sections(reply, ('VIDEO', 'CHANGES'))
        except ValueError as exc:
            raise HTTPException(502, str(exc))
        with lock:
            p = load(pid)
            seg_of(p, i).update(prompt=parts['video'], warnings=join_note(note, parts['changes']), cast_stale=False)
            save(p)
        return view(p)

    @app.post('/admin/cover/{pid}/segments/{i}/clean')
    def clean_frame(pid: str, i: int, _=Depends(member)):
        p = load(pid)
        seg = seg_of(p, i)
        if not seg.get('image_prompt', '').strip():
            raise HTTPException(400, 'Chưa có prompt ảnh khung đầu sạch')
        spend(p, 1)
        refs, lines = cast_refs(p)
        res = g['create_image_task'](g['ImageRequest'](
            prompt=seg['image_prompt'], size=f'{target_size(p["info"])[0]}x{target_size(p["info"])[1]}',
            reference_images=[data_url(pdir(pid) / f'first_{i}.jpg')] + [r for r, _ in refs],
            reference_roles=['scene'] + [role for _, role in refs],
            extra=replace_note(lines, seg['image_prompt']) or None), None, _=None)
        tid = json.loads(res.body)['id']
        with lock:
            p = load(pid)
            p['used'] = used(p) + 1
            seg_of(p, i).update(clean={'task_id': tid, 'at': int(time.time()), 'cast': [c['name'] for c in lines]})
            save(p)
        return view(p)

    def take(seg):
        """Take used downstream: the chosen one, else the latest finished."""
        done = [task_view(a['task_id']) for a in seg['attempts']]
        done = [a for a in done if a['status'] == 'completed' and a['filename']]
        return next((a for a in done if a['task_id'] == seg.get('chosen')), done[-1] if done else None)

    def latest(seg):
        return task_view(seg['attempts'][-1]['task_id']) if seg['attempts'] else None

    def chains(seg, i):
        # a clean frame the user picked wins; otherwise a continuing shot starts where the previous take is cut
        return i > 0 and seg.get('continues') and seg.get('chain', True) and not seg.get('use_clean')

    def chain_frame(ff, p, i, filename):
        """Frame where the previous segment's take ends once assembly trims it to the source length."""
        from film_merge import probe
        prev, path = p['segments'][i - 1], Path(CFG.media_dir) / filename
        t = max(0.0, min(probe(ff, path)[0], prev['end'] - prev['start']) - 0.1)
        out = pdir(p['id']) / f'chain_{i}.jpg'
        run(ff, ['-ss', f'{t:.3f}', '-i', str(path), '-frames:v', '1', '-q:v', '2', '-y', str(out)])
        return out

    async def submit(pid, i, prompt, frame, source, lang, account_id):
        raw = Path(frame).read_bytes()
        mime = 'image/png' if raw.startswith(b'\x89PNG') else ('image/webp' if raw[8:12] == b'WEBP' else 'image/jpeg')
        p = load(pid)
        w, h = target_size(p['info'])
        refs, lines = cast_refs(p)
        res = await g['create_video'](g['VideoRequest'](
            prompt=prompt, size=f'{w}x{h}', duration=10, prompt_language=lang, account_id=account_id,
            reference_images=[f'data:{mime};base64,' + base64.b64encode(raw).decode()] + [r for r, _ in refs],
            reference_roles=['first_frame'] + [role for _, role in refs]), _=None)
        with lock:
            p = load(pid)
            s = p['segments'][i]
            p['used'] = used(p) + 1  # before the append: a legacy count is derived from the attempts
            s['attempts'].append({'task_id': res['id'], 'prompt': prompt, 'at': int(time.time()), 'frame': source,
                                  'frame_file': str(frame), 'cast': [c['name'] for c in lines]})
            s.pop('waiting_chain', None)
            s.pop('chain_error', None)
            save(p)

    def start_frame(p, i, ff):
        """(start frame path, kind) for a new take of segment i: previous take's cut frame, clean frame or source frame."""
        seg = p['segments'][i]
        if chains(seg, i):
            t = take(p['segments'][i - 1])
            if not t:
                raise HTTPException(400, f'Đoạn {i} chưa có video để nối khung cuối sang đoạn {i + 1}. '
                                         'Tạo đoạn trước hoặc bỏ chọn nối khung')
            try:
                return chain_frame(ff, p, i, t['filename']), 'chain'
            except RuntimeError as exc:
                raise HTTPException(400, str(exc))
        if seg.get('use_clean') and seg.get('clean'):
            c = task_view(seg['clean']['task_id'])
            if c['status'] != 'completed' or not c['filename']:
                raise HTTPException(400, f'Khung sạch của đoạn {i + 1} chưa tạo xong')
            return Path(CFG.media_dir) / c['filename'], 'clean'
        return pdir(p['id']) / f'first_{i}.jpg', 'source'

    def chain_worker(pid, items, lang, account_id, ff):
        """Submit continuing segments in order, each once the previous segment's take from THIS run has finished
        (`base` = how many takes the previous segment had before it), never an older take.
        ponytail: in-memory thread; a restart drops the wait (marked on startup), user presses generate again."""
        wait = getattr(CFG, 'video_timeout', 1800) * 2 + 600
        for i, prompt, base in items:
            try:
                end = time.time() + wait
                while True:
                    prev = load(pid)['segments'][i - 1]
                    a = latest(prev) if len(prev['attempts']) > base else None
                    if a and a['status'] == 'completed' and a['filename']:
                        break
                    if (a and a['status'] in ('failed', 'missing')) or (not a and not prev.get('waiting_chain')):
                        raise RuntimeError(f'Đoạn {i} lỗi hoặc chưa có video, không có khung cuối để nối')
                    if time.time() > end:
                        raise RuntimeError(f'Chờ đoạn {i} quá lâu')
                    time.sleep(1)
                frame = chain_frame(ff, load(pid), i, a['filename'])
                asyncio.run(submit(pid, i, prompt, frame, 'chain', lang, account_id))
            except Exception as exc:
                with lock:
                    p = load(pid)
                    s = p['segments'][i]
                    s.pop('waiting_chain', None)
                    s['chain_error'] = str(exc) or type(exc).__name__
                    save(p)

    @app.post('/admin/cover/{pid}/generate')
    async def generate(pid: str, req: GenerateRequest, _=Depends(member)):
        ff = need_ff()
        p = load(pid)
        idx = sorted(set(req.indexes if req.indexes is not None else range(len(p['segments']))))
        cap = limits(p)['max_attempts']
        for i in idx:
            if len(seg_of(p, i)['attempts']) >= cap:
                raise HTTPException(400, f'Đoạn {i + 1} đã tạo {len(p["segments"][i]["attempts"])} lần (giới hạn {cap}). '
                                         'Sửa prompt hoặc tăng giới hạn')
        spend(p, len(idx))
        now, later = [], []
        for i in idx:
            seg = seg_of(p, i)
            if not seg.get('prompt', '').strip():
                raise HTTPException(400, f'Đoạn {i + 1} chưa có prompt')
            if seg.get('cast_stale'):
                raise HTTPException(409, STALE_MSG.format(n=i + 1))
            if seg.get('waiting_chain') or (latest(seg) or {}).get('status') in ('queued', 'processing'):
                raise HTTPException(409, f'Đoạn {i + 1} đang tạo, chờ xong')
            if chains(seg, i):
                prev = p['segments'][i - 1]
                if i - 1 in idx or (latest(prev) or {}).get('status') in ('queued', 'processing'):
                    later.append((i, seg['prompt'], len(prev['attempts']) - (0 if i - 1 in idx else 1)))
                    continue
            now.append((i, seg['prompt'], *await asyncio.to_thread(start_frame, p, i, ff)))
        for i, prompt, frame, source in now:
            await submit(pid, i, prompt, frame, source, req.lang, req.account_id)
        if later:
            with lock:
                p = load(pid)
                for i, *_ in later:
                    p['segments'][i].update(waiting_chain=True, chain_error=None)
                save(p)
            threading.Thread(target=chain_worker, args=(pid, later, req.lang, req.account_id, ff), daemon=True).start()
        return view(load(pid))

    @app.post('/admin/cover/{pid}/voice')
    async def upload_voice(pid: str, file: UploadFile = File(...), _=Depends(member)):
        """Voice-over recorded or made elsewhere (MP3/WAV/M4A/AAC/OGG ≤ 30 MB), mixed in when assembling."""
        ext = Path(file.filename or '').suffix.lower()
        if ext not in AUDIO_EXTS:
            raise HTTPException(400, 'Chỉ nhận MP3, WAV, M4A, AAC, OGG')
        ff = need_ff()
        d = pdir(pid)
        data = await file.read(MAX_VOICE + 1)
        if len(data) > MAX_VOICE:
            raise HTTPException(400, 'File lồng tiếng tối đa 30 MB')
        tmp = d / ('voice_tmp' + ext)
        tmp.write_bytes(data)
        try:
            dur = audio_duration(ff, tmp)
        except ValueError as exc:
            tmp.unlink(missing_ok=True)
            raise HTTPException(400, str(exc))
        with lock:
            p = load(pid)
            for old in d.glob('voice.*'):
                old.unlink()
            tmp.replace(d / ('voice' + ext))
            p['voice'] = {'file': 'voice' + ext, 'name': (file.filename or '')[:120], 'duration': dur}
            save(p)
        return view(p)

    @app.delete('/admin/cover/{pid}/voice')
    def delete_voice(pid: str, _=Depends(member)):
        with lock:
            p = load(pid)
            for old in pdir(pid).glob('voice.*'):
                old.unlink()
            p['voice'] = None
            save(p)
        return view(p)

    stems_lock = threading.Lock()  # ponytail: separation is CPU-heavy, one at a time across projects

    @app.post('/admin/cover/{pid}/stems')
    def split_stems(pid: str, _=Depends(member)):
        """Split the source soundtrack into music and vocals in the background (CPU, no Muse call)."""
        import source_tools
        if not source_tools.have_stems():
            raise HTTPException(503, 'Chưa cài onnxruntime. Chạy lại cài đặt (hoặc pip install -r requirements.txt)')
        ff = need_ff()
        with lock:
            p = load(pid)
            if not p['info'].get('has_audio'):
                raise HTTPException(400, 'Video gốc không có âm thanh')
            if (p.get('stems') or {}).get('status') == 'running':
                raise HTTPException(409, 'Đang tách, chờ xong')
            p['stems'] = {'status': 'running'}
            save(p)

        def work():
            try:
                with stems_lock:
                    res = {'status': 'done', **source_tools.split_audio(ff, pdir(pid) / p['source'], pdir(pid),
                                                                         Path(CFG.data_dir) / 'models')}
            except Exception as exc:
                res = {'status': 'error', 'error': str(exc) or type(exc).__name__}
            with lock:
                q = load(pid)
                q['stems'] = {**res, 'at': int(time.time())}
                save(q)
        threading.Thread(target=work, daemon=True).start()
        return view(load(pid))

    @app.post('/admin/cover/{pid}/assemble')
    def assemble_cover(pid: str, req: AssembleRequest, _=Depends(member)):
        ff = need_ff()
        with lock:
            p = load(pid)
            if (p.get('assembly') or {}).get('status') == 'running':
                raise HTTPException(409, 'Đang ghép, chờ xong')
            clips = []
            for i, seg in enumerate(p['segments']):
                chosen = take(seg)
                if not chosen:
                    raise HTTPException(400, f'Đoạn {i + 1} chưa có video tạo xong')
                clips.append((chosen['filename'], round(seg['end'] - seg['start'], 3)))
            stem = None
            if req.keep_audio and req.audio != 'source':
                if (p.get('stems') or {}).get('status') != 'done':
                    raise HTTPException(400, 'Chưa tách nhạc/giọng của video gốc')
                stem = pdir(pid) / p['stems'][req.audio]
            voice = None
            if req.voice:
                if not p.get('voice'):
                    raise HTTPException(400, 'Chưa tải file lồng tiếng lên')
                voice = {'path': pdir(pid) / p['voice']['file'], **req.voice.model_dump()}
            hooks = [h.strip() for h in req.hooks if h.strip()]
            if any(len(h) > 150 for h in hooks):
                raise HTTPException(400, 'Mỗi hook tối đa 150 ký tự')
            finish = req.model_dump()
            p['finish'] = finish  # remembered for the next assembly
            base = {'keep_audio': req.keep_audio, 'size': req.size}
            p['assembly'] = {'status': 'running', **base, **({'hooks': [], 'total': len(hooks)} if hooks else {})}
            save(p)

        def make(texts, tag='', hook=''):
            name = assemble(ff, CFG.media_dir, pdir(pid) / p['source'], p['info'], clips, req.keep_audio,
                            req.size, texts, voice, stem, tag)
            caption = compose_caption(finish['post'], hook)
            if caption:  # sidecar like film subtitles; the library lists only the video
                (Path(CFG.media_dir) / name).with_suffix('.txt').write_text(caption, encoding='utf-8')
            return {'filename': name, 'url': g['media_url'](name), 'caption': caption}

        def work():
            done = []
            try:
                if not hooks:
                    result = {'status': 'done', **make(finish['texts'])}
                else:
                    end = min(req.hook_len, sum(length for _, length in clips))
                    for k, h in enumerate(hooks):
                        hook = {'text': h, 'start': 0, 'end': end, 'position': 'top', 'style': 'title'}
                        done.append({'text': h, **make(finish['texts'] + [hook], f'_hook{k + 1:02d}', h)})
                        with lock:
                            q = load(pid)
                            q['assembly'] = {'status': 'running', **base, 'hooks': done, 'total': len(hooks)}
                            save(q)
                    result = {'status': 'done', **done[0], 'hooks': done, 'total': len(hooks)}
            except Exception as exc:  # finished hooks stay downloadable
                result = {'status': 'error', 'error': str(exc) or type(exc).__name__,
                          **({'hooks': done, 'total': len(hooks)} if hooks else {})}
            with lock:
                q = load(pid)
                q['assembly'] = {**result, **base}
                save(q)
        threading.Thread(target=work, daemon=True).start()
        return view(load(pid))

    # an interrupted assembly cannot finish after a restart
    for f in root.glob('*/project.json') if root.exists() else []:
        try:
            p = json.loads(f.read_text('utf-8'))
            dirty = False
            if (p.get('auto') or {}).get('status') == 'running':
                p['auto'].update(status='error', step=None, stop=False,
                                 message='Dịch vụ khởi động lại khi đang chạy tự động; bấm chạy lại')
                dirty = True
            if (p.get('assembly') or {}).get('status') == 'running':
                p['assembly'] = {'status': 'error', 'error': 'Dịch vụ khởi động lại khi đang ghép; bấm ghép lại'}
                dirty = True
            if (p.get('stems') or {}).get('status') == 'running':
                p['stems'] = {'status': 'error', 'error': 'Dịch vụ khởi động lại khi đang tách; bấm tách lại'}
                dirty = True
            for seg in p['segments']:
                if (seg.get('autofix') or {}).get('status') == 'running':
                    seg['autofix'].update(status='error', step=None, stop=False,
                                          message='Dịch vụ khởi động lại khi đang tự sửa; bấm chạy lại')
                    dirty = True
                for a in seg['attempts']:
                    if (a.get('score') or {}).get('status') == 'running':
                        a['score'] = {'status': 'error', 'error': 'Dịch vụ khởi động lại khi đang chấm; bấm chấm lại'}
                        dirty = True
                    if (a.get('track') or {}).get('status') == 'running':
                        a['track'] = {'status': 'error', 'error': 'Dịch vụ khởi động lại khi đang phân tích; bấm phân tích lại'}
                        dirty = True
                if seg.pop('waiting_chain', None):
                    seg['chain_error'] = 'Dịch vụ khởi động lại khi đang chờ đoạn trước; bấm tạo lại đoạn này'
                    dirty = True
            if dirty:
                save(p)
        except (ValueError, KeyError):
            continue
