"""Motion tracking for Cover takes: pose, face, hands (MediaPipe Tasks) and optical flow (OpenCV Farneback)
sampled on a fixed clock, then a source-vs-take comparison with plain-language issues.

MediaPipe and OpenCV are imported lazily: the rest of the app runs without them. Model files are the official
MediaPipe ones, downloaded once into `model_dir`."""
import math
import statistics
import subprocess
import threading
from pathlib import Path

FPS = 8          # samples per second: enough for 10s takes, keeps CPU time to seconds
WIDTH = 480      # decode width; hands are small in selfie frames below this
FLOW_WIDTH = 160
FLOW_CAP = 16    # px between samples at FLOW_WIDTH; larger vectors are Farneback noise

MODELS = {
    'pose': ('pose_landmarker_lite.task', 'https://storage.googleapis.com/mediapipe-models/pose_landmarker/'
                                          'pose_landmarker_lite/float16/latest/pose_landmarker_lite.task'),
    'hand': ('hand_landmarker.task', 'https://storage.googleapis.com/mediapipe-models/hand_landmarker/'
                                     'hand_landmarker/float16/latest/hand_landmarker.task'),
    'face': ('blaze_face_short_range.tflite', 'https://storage.googleapis.com/mediapipe-models/face_detector/'
                                              'blaze_face_short_range/float16/latest/blaze_face_short_range.tflite'),
}
# nose, shoulders, elbows, wrists, hips, knees, ankles: the joints that carry a pose
JOINTS = (0, 11, 12, 13, 14, 15, 16, 23, 24, 25, 26, 27, 28)
VISIBLE = 0.5

# ponytail: thresholds picked on synthetic clips; tune on real takes
MOTION_CORR_MIN = 0.3    # Pearson of flow curves; below = motion timing differs
POSE_MEAN_MAX = 0.35     # mean joint distance in shoulder widths after aligning position and size
PLACE_MEAN_MAX = 0.15    # mean offset of the body centre, fraction of frame
CAMERA_MOVE = 0.03       # mean camera pan (frame widths per second) that counts as a moving camera
MIN_RUN = 0.5            # seconds a face/hand mismatch must last to be reported
FLOW_NOISE = 0.002       # flow spread below this is encoder noise: no timing to correlate
STILL, MOVING = 0.005, 0.02  # mean flow of a near-still clip / of a clearly moving one
MAX_LAG = 0.5            # seconds a take may run early/late before timing counts as different
POSE_COVER_MIN = 0.5     # share of both-visible frames with shoulders in view; below, pose numbers are noise
HANDS_CLOSEUP = 0.3      # share of source frames with hands (the detector misses hands filling the lens): a hands-to-camera shot hides the body

_dl_lock = threading.Lock()


def ensure_models(model_dir):
    """Download missing model files once; returns {name: path}."""
    import requests
    d = Path(model_dir)
    d.mkdir(parents=True, exist_ok=True)
    out = {}
    with _dl_lock:
        for key, (name, url) in MODELS.items():
            f = d / name
            if not f.is_file() or f.stat().st_size < 1000:
                r = requests.get(url, timeout=120)
                r.raise_for_status()
                tmp = f.with_suffix('.part')
                tmp.write_bytes(r.content)
                tmp.replace(f)
            out[key] = f
    return out


def frames(ff, path, start, length, fps=FPS, width=WIDTH):
    """Yield RGB frames (numpy h×w×3) of [start, start+length) at a fixed rate, decoded by ffmpeg."""
    import numpy as np
    probe = subprocess.run([ff, '-hide_banner', '-nostdin', '-ss', f'{start:.3f}', '-t', f'{length:.3f}', '-i', str(path),
                            '-vf', f'fps={fps},scale={width}:-2', '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
                           capture_output=True)
    if not probe.stdout:
        raise RuntimeError('ffmpeg không đọc được khung hình')
    # height from the one-frame probe: scale keeps aspect, -2 rounds to even
    height = len(probe.stdout) // (width * 3)
    size = width * height * 3
    proc = subprocess.Popen([ff, '-hide_banner', '-nostdin', '-v', 'error', '-ss', f'{start:.3f}', '-t', f'{length:.3f}',
                             '-i', str(path), '-vf', f'fps={fps},scale={width}:-2', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
                            stdout=subprocess.PIPE)
    try:
        while True:
            buf = proc.stdout.read(size)
            if len(buf) < size:
                break
            yield np.frombuffer(buf, np.uint8).reshape(height, width, 3)
    finally:
        proc.stdout.close()
        proc.wait()


def track(ff, path, start, length, model_dir):
    """Per-sample series: optical flow, camera pan, pose joints, faces, hands."""
    import os
    os.environ.setdefault('GLOG_minloglevel', '2')  # MediaPipe/LiteRT log every model load to stderr
    import cv2
    import mediapipe as mp
    from mediapipe.tasks.python import BaseOptions
    from mediapipe.tasks.python import vision as v

    m = ensure_models(model_dir)
    video = v.RunningMode.VIDEO
    pose = v.PoseLandmarker.create_from_options(v.PoseLandmarkerOptions(
        base_options=BaseOptions(model_asset_path=str(m['pose'])), running_mode=video, num_poses=1))
    hands = v.HandLandmarker.create_from_options(v.HandLandmarkerOptions(
        base_options=BaseOptions(model_asset_path=str(m['hand'])), running_mode=video, num_hands=2))
    faces = v.FaceDetector.create_from_options(v.FaceDetectorOptions(
        base_options=BaseOptions(model_asset_path=str(m['face'])), running_mode=video))
    out = {'fps': FPS, 'flow': [], 'pan': [], 'pose': [], 'faces': [], 'hands': [], 'hand_xy': []}
    prev = None
    try:
        for k, rgb in enumerate(frames(ff, path, start, length)):
            ts = int(k * 1000 / FPS)
            img = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
            p = pose.detect_for_video(img, ts).pose_landmarks
            out['pose'].append([[round(p[0][j].x, 4), round(p[0][j].y, 4), round(p[0][j].visibility or 0, 2)]
                                for j in JOINTS] if p else None)
            hs = hands.detect_for_video(img, ts).hand_landmarks
            out['hands'].append(len(hs))
            # hand centres, left to right as the viewer sees them: the trajectory Muse cannot read at 2 frames/s
            out['hand_xy'].append(sorted([round(sum(q.x for q in h) / len(h), 3), round(sum(q.y for q in h) / len(h), 3)]
                                         for h in hs))
            out['faces'].append(len(faces.detect_for_video(img, ts).detections))
            small = cv2.cvtColor(cv2.resize(rgb, (FLOW_WIDTH, int(rgb.shape[0] * FLOW_WIDTH / rgb.shape[1]))),
                                 cv2.COLOR_RGB2GRAY)
            if prev is None:
                out['flow'].append(0.0)
                out['pan'].append([0.0, 0.0])
            else:
                f = cv2.calcOpticalFlowFarneback(prev, small, None, 0.5, 3, 15, 3, 5, 1.2, 0)
                m = cv2.magnitude(f[..., 0], f[..., 1])
                # Farneback blows up on flat areas (black bars: 800px vectors); 16px per 1/8s = 10% width is a real cap
                mag = float(m[m <= FLOW_CAP].sum() / m.size)
                out['flow'].append(round(mag / FLOW_WIDTH * FPS, 4))  # frame widths per second
                # whole-frame shift = the camera (median Farneback flow reads ~0 on flat backgrounds)
                (dx, dy), _ = cv2.phaseCorrelate(prev.astype('float32'), small.astype('float32'))
                out['pan'].append([round(dx / FLOW_WIDTH * FPS, 4), round(dy / FLOW_WIDTH * FPS, 4)])
            prev = small
    finally:
        pose.close()
        hands.close()
        faces.close()
    if not out['flow']:
        raise RuntimeError('Không có khung hình nào để phân tích')
    return out


def pearson(x, y):
    n = min(len(x), len(y))
    if n < 3:
        return None
    x, y = x[:n], y[:n]
    mx, my = sum(x) / n, sum(y) / n
    sx = math.sqrt(sum((a - mx) ** 2 for a in x))
    sy = math.sqrt(sum((b - my) ** 2 for b in y))
    if sx < 1e-9 or sy < 1e-9:
        return None
    return round(sum((a - mx) * (b - my) for a, b in zip(x, y)) / (sx * sy), 3)


def _norm_pose(p):
    """Visible joints re-expressed relative to the body: centred between the shoulders, scaled by shoulder
    width (both must be visible). Returns ({joint: (x, y)}, centre) or None."""
    pts = {j: (x, y) for j, (x, y, vis) in enumerate(p) if vis >= VISIBLE and -0.05 <= x <= 1.05 and -0.05 <= y <= 1.05}
    # both shoulders (indexes into JOINTS: 1, 2) or no reading: with hands over the lens MediaPipe
    # guesses a few joints and the spread-based scale turned that into 2+ shoulder widths of "pose gap"
    if 1 not in pts or 2 not in pts:
        return None
    scale = math.dist(pts[1], pts[2])
    if scale < 1e-3:
        return None
    cx, cy = (pts[1][0] + pts[2][0]) / 2, (pts[1][1] + pts[2][1]) / 2
    # hips/knees/ankles (index 7+) hidden in a selfie still come back "visible", even above the shoulders
    pts = {j: xy for j, xy in pts.items() if j < 7 or xy[1] > cy + 0.5 * scale}
    if len(pts) < 5:
        return None
    return {j: ((x - cx) / scale, (y - cy) / scale) for j, (x, y) in pts.items()}, (cx, cy)


def pose_gap(a, b):
    """(shape distance in shoulder widths, centre offset in frame fractions) of two poses, or None."""
    if not a or not b:
        return None
    na, nb = _norm_pose(a), _norm_pose(b)
    if not na or not nb:
        return None
    common = na[0].keys() & nb[0].keys()
    if len(common) < 3:
        return None
    shape = sum(math.dist(na[0][j], nb[0][j]) for j in common) / len(common)
    return round(shape, 3), round(math.dist(na[1], nb[1]), 3)


def runs(flags, fps, min_len=MIN_RUN):
    """[(t0, t1)] spans where flags hold for at least min_len seconds."""
    out, s = [], None
    for k, f in enumerate(list(flags) + [False]):
        if f and s is None:
            s = k
        elif not f and s is not None:
            if (k - s) / fps >= min_len:
                out.append((round(s / fps, 2), round(k / fps, 2)))
            s = None
    return out


def compare(src, take):
    """Source vs take on the shared clock: summary numbers, chart series and issues in Vietnamese."""
    fps = src['fps']
    n = min(len(src['flow']), len(take['flow']))
    t = [round(k / fps, 2) for k in range(n)]
    gaps = [pose_gap(src['pose'][k], take['pose'][k]) for k in range(n)]
    shape = [g[0] if g else None for g in gaps]
    place = [g[1] if g else None for g in gaps]
    have = [k for k in range(n) if shape[k] is not None]
    both = sum(1 for k in range(n) if src['pose'][k] is not None and take['pose'][k] is not None)
    pose_cover = round(len(have) / both, 2) if both else None
    if both and len(have) < POSE_COVER_MIN * both:
        have = []  # too few clean readings to say anything about pose or placement
    # median: a few misread frames (2+ shoulder widths) used to set the whole take's pose score
    pose_mean = round(statistics.median(shape[k] for k in have), 3) if have else None
    place_mean = round(statistics.median(place[k] for k in have), 3) if have else None
    worst = max(have, key=lambda k: shape[k]) if have else None
    sf, tf = src['flow'][1:n], take['flow'][1:n]
    spread = lambda x: math.sqrt(sum((a - sum(x) / len(x)) ** 2 for a in x) / len(x)) if x else 0
    corr, lag = None, 0
    if spread(sf) > FLOW_NOISE and spread(tf) > FLOW_NOISE:
        # best match within ±MAX_LAG (motion_lag > 0: take runs late): a 0.4s offset took a near-copy from 0.63 to 0.15 on a strict clock
        for d in range(-round(MAX_LAG * fps), round(MAX_LAG * fps) + 1):
            c = pearson(sf[d:], tf) if d >= 0 else pearson(sf, tf[-d:])
            if c is not None and (corr is None or c > corr or (c == corr and abs(d) < abs(lag))):
                corr, lag = c, d
    hands_closeup = sum(1 for x in src['hands'][:n] if x) >= HANDS_CLOSEUP * n
    src_move, take_move = (round(sum(x) / len(x), 4) if x else 0 for x in (sf, tf))
    cam = lambda s: sum(math.hypot(*p) for p in s['pan'][:n]) / n
    src_cam, take_cam = round(cam(src), 4), round(cam(take), 4)
    face_lost = runs([src['faces'][k] > 0 and take['faces'][k] == 0 for k in range(n)], fps)
    face_extra = runs([take['faces'][k] > max(src['faces'][k], 0) and take['faces'][k] > 1 for k in range(n)], fps)
    hand_diff = runs([src['hands'][k] != take['hands'][k] for k in range(n)], fps)
    pose_lost = runs([src['pose'][k] is not None and take['pose'][k] is None for k in range(n)], fps)

    span = lambda r: ', '.join(f'{a:.1f}–{b:.1f}s' for a, b in r)
    issues = []
    if src_move < STILL and take_move > MOVING:
        issues.append('bản tạo chuyển động nhiều trong khi gốc gần như đứng yên')
    elif src_move > MOVING and take_move < 0.3 * src_move:
        issues.append('bản tạo gần như đứng yên trong khi gốc chuyển động')
    if corr is not None and corr < MOTION_CORR_MIN:
        issues.append(f'nhịp chuyển động lệch gốc (tương quan {corr:.2f}, đã cho lệch ±{MAX_LAG:g}s)')
    if pose_mean is not None and pose_mean > POSE_MEAN_MAX:
        issues.append(f'tư thế lệch gốc trung bình {pose_mean:.2f} vai, lệch nhất ở {t[worst]:.1f}s')
    if place_mean is not None and place_mean > PLACE_MEAN_MAX:
        issues.append(f'người lệch vị trí trong khung {place_mean * 100:.0f}% khung hình')
    if src_cam < CAMERA_MOVE <= take_cam:
        issues.append(f'máy tự di chuyển trong khi gốc đứng yên ({take_cam:.3f} khung/giây)')
    if face_lost:
        issues.append(f'mất mặt ở {span(face_lost)}')
    if face_extra:
        issues.append(f'thừa người/mặt ở {span(face_extra)}')
    if pose_lost:
        issues.append(f'không thấy người ở {span(pose_lost)}')
    if hand_diff:
        issues.append(f'số bàn tay khác gốc ở {span(hand_diff)} (kiểm tra tay thừa/thiếu ngón bằng mắt)')
    return {
        'summary': {'motion_corr': corr, 'motion_lag': round(-lag / fps, 2), 'pose_cover': pose_cover,
                    'hands_closeup': hands_closeup, 'motion': {'source': src_move, 'take': take_move}, 'pose_mean': pose_mean, 'place_mean': place_mean,
                    'pose_worst_t': t[worst] if worst is not None else None,
                    'camera': {'source': src_cam, 'take': take_cam},
                    'faces': {'source': round(sum(1 for x in src['faces'][:n] if x) / n, 2),
                              'take': round(sum(1 for x in take['faces'][:n] if x) / n, 2)},
                    'hands_mismatch': hand_diff, 'face_lost': face_lost},
        'series': {'t': t, 'source_flow': src['flow'][:n], 'take_flow': take['flow'][:n], 'pose': shape},
        'issues': issues, 'ok': not issues,
    }


def _pan_text(pans):
    dx = sum(p[0] for p in pans) / len(pans)
    dy = sum(p[1] for p in pans) / len(pans)
    if math.hypot(dx, dy) < CAMERA_MOVE:
        return 'hình nền đứng yên'
    side = ('sang phải' if dx > 0 else 'sang trái') if abs(dx) >= abs(dy) else ('xuống' if dy > 0 else 'lên')
    return f'cả khung trôi {side} {math.hypot(dx, dy):.2f} khung/giây'


def _hands_text(xy):
    return ', '.join(f'x {x * 100:.0f}% y {y * 100:.0f}%' for x, y in xy) or 'không thấy tay'


def timeline(src, windows=(), step=0.5):
    """Source tracking as prompt lines: one per `step` seconds, plus every sample (1/FPS s) inside the
    given (start, end) windows so a fast move shows its hand path. Times from the start of the series."""
    fps, n = src['fps'], len(src['flow'])
    xy = src.get('hand_xy') or [[] for _ in range(n)]
    lines = []
    per = max(1, round(step * fps))
    for a in range(0, n, per):
        b = min(n, a + per)
        lines.append(f'{a / fps:.2f}–{b / fps:.2f}s: chuyển động {sum(src["flow"][a:b]) / (b - a):.3f}; '
                     f'{_pan_text(src["pan"][a:b])}; {max(src["hands"][a:b])} tay; {max(src["faces"][a:b])} mặt')
    for w0, w1 in windows:
        ks = [k for k in range(n) if w0 <= k / fps < w1]
        if ks:
            lines.append(f'Chi tiết {w0:.2f}–{w1:.2f}s (mỗi {1 / fps:.3f}s): '
                         + ' | '.join(f'{k / fps:.2f}s {_hands_text(xy[k])}, chuyển động {src["flow"][k]:.3f}, {_pan_text(src["pan"][k:k + 1])}'
                                      for k in ks))
    return '\n'.join(lines)
