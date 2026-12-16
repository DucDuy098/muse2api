"""Cover helpers ported from rea-video (https://github.com/JuneYaooo/rea-video, Apache-2.0):
- split_audio: UVR MDX-Net "Inst HQ 3" on CPU (onnxruntime) splits the source soundtrack into music and vocals.
  The model predicts the instrumental; vocals = mix - instrumental. STFT layout and constants from rea_video/stems.py.
- frame_text: RapidOCR boxes on a frame, tagged top/middle/bottom like rea_video/overlay.py.

Both are optional: onnxruntime / rapidocr_onnxruntime are imported lazily and the rest of the app runs without them."""
import hashlib
import subprocess
import threading
from pathlib import Path

import numpy as np

SR = 44100
MODEL_NAME = 'UVR-MDX-NET-Inst_HQ_3.onnx'
MODEL_URL = f'https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/{MODEL_NAME}'
MODEL_SHA256 = '317554b07fe1ea5279a77f2b1520a41ea4b93432560c4ffd08792c30fddf9adc'
N_FFT, HOP, DIM_F, DIM_T = 6144, 1024, 3072, 256
COMPENSATE = 1.022
CHUNK = HOP * (DIM_T - 1)
TRIM = N_FFT // 2
GEN = CHUNK - 2 * TRIM
WINDOW = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(N_FFT) / N_FFT)).astype(np.float32)  # periodic hann
OCR_MIN_CONF = 0.6  # ponytail: picked by eye on TikTok frames; lower lets scenery read as text
OCR_MIN_HEIGHT = 0.015  # fraction of frame height: overlays are bigger; labels on objects in the scene read 0.6–1.4%

_dl_lock, _ocr_lock = threading.Lock(), threading.Lock()
_ocr = []


def have_stems():
    try:
        import onnxruntime  # noqa: F401
        return True
    except ImportError:
        return False


def have_ocr():
    try:
        import rapidocr_onnxruntime  # noqa: F401
        return True
    except ImportError:
        return False


def _sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def ensure_model(model_dir):
    """The separation model in model_dir, downloaded once (~67 MB) and checked against its SHA-256."""
    import requests
    f = Path(model_dir) / MODEL_NAME
    with _dl_lock:
        if f.is_file() and _sha256(f) == MODEL_SHA256:
            return f
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix('.part')
        with requests.get(MODEL_URL, stream=True, timeout=120) as r:
            r.raise_for_status()
            with open(tmp, 'wb') as out:
                for block in r.iter_content(1 << 20):
                    out.write(block)
        if _sha256(tmp) != MODEL_SHA256:
            tmp.unlink(missing_ok=True)
            raise RuntimeError('File mô hình tách tiếng tải về bị sai, thử lại')
        tmp.replace(f)
        return f


def _stft(x):
    """x [2, CHUNK] -> model input [4, DIM_F, DIM_T] (L re, L im, R re, R im); same as torch.stft(center=True)."""
    xp = np.pad(x, ((0, 0), (N_FFT // 2, N_FFT // 2)), mode='reflect')
    idx = np.arange(DIM_T)[:, None] * HOP + np.arange(N_FFT)[None, :]
    spec = np.fft.rfft(xp[:, idx] * WINDOW, axis=-1).transpose(0, 2, 1)[:, :DIM_F]
    return np.stack([spec.real, spec.imag], axis=1).reshape(4, DIM_F, DIM_T).astype(np.float32)


def _istft(s):
    s = s.reshape(2, 2, DIM_F, DIM_T)
    c = s[:, 0] + 1j * s[:, 1]
    c = np.concatenate([c, np.zeros((2, N_FFT // 2 + 1 - DIM_F, DIM_T), c.dtype)], axis=1)
    frames = np.fft.irfft(c.transpose(0, 2, 1), n=N_FFT, axis=-1) * WINDOW
    n = N_FFT + HOP * (DIM_T - 1)
    out, norm = np.zeros((2, n), np.float32), np.zeros(n, np.float32)
    for t in range(DIM_T):
        out[:, t * HOP:t * HOP + N_FFT] += frames[:, t]
        norm[t * HOP:t * HOP + N_FFT] += WINDOW ** 2
    return (out / np.maximum(norm, 1e-8))[:, N_FFT // 2:N_FFT // 2 + CHUNK]


def separate(mix, model_path):
    """mix [2, n] float32 at 44.1 kHz -> (vocals, music)."""
    import onnxruntime as ort
    so = ort.SessionOptions()
    so.inter_op_num_threads = 1
    sess = ort.InferenceSession(str(model_path), sess_options=so, providers=['CPUExecutionProvider'])
    n = mix.shape[1]
    pad = GEN - n % GEN
    mp = np.concatenate([np.zeros((2, TRIM), np.float32), mix, np.zeros((2, pad + TRIM), np.float32)], axis=1)
    pieces = [_istft(sess.run(None, {'input': _stft(mp[:, s:s + CHUNK])[None]})[0][0])[:, TRIM:-TRIM]
              for s in range(0, n + pad, GEN)]
    music = np.concatenate(pieces, axis=1)[:, :n] * COMPENSATE
    return mix - music, music


def _db(x):
    return round(float(20 * np.log10(np.sqrt(np.mean(x ** 2)) + 1e-9)), 1)


def split_audio(ff, src, out_dir, model_dir):
    """Write stem_music.wav and stem_vocals.wav into out_dir; returns their names and loudness."""
    r = subprocess.run([ff, '-v', 'error', '-i', str(src), '-vn', '-ac', '2', '-ar', str(SR), '-f', 'f32le', '-'],
                       capture_output=True)
    if r.returncode != 0 or len(r.stdout) < SR * 8:  # under ~0.5s of stereo float32
        raise RuntimeError('Video gốc không có âm thanh để tách')
    mix = np.frombuffer(r.stdout, np.float32).reshape(-1, 2).T.copy()
    vocals, music = separate(mix, ensure_model(model_dir))
    out = {}
    for name, x in (('music', music), ('vocals', vocals)):
        f = Path(out_dir) / f'stem_{name}.wav'
        subprocess.run([ff, '-v', 'error', '-y', '-f', 'f32le', '-ar', str(SR), '-ac', '2', '-i', '-', '-c:a', 'pcm_s16le', str(f)],
                       input=np.clip(x, -1, 1).T.astype(np.float32).tobytes(), check=True)
        out[name] = f.name
    out['level_db'] = {'mix': _db(mix), 'music': _db(music), 'vocals': _db(vocals)}
    return out


def _band(y):
    return 'top' if y < 0.22 else 'bottom' if y > 0.70 else 'middle'


def frame_text(path):
    """Text RapidOCR reads on an image: [{'text', 'conf', 'band', 'box': [x, y, w, h] in frame fractions}]."""
    import cv2
    img = cv2.imread(str(path))
    if img is None:
        return []
    h, w = img.shape[:2]
    scale = 720 / w if w < 720 else 1.0  # small text on phone frames reads better upscaled
    if scale != 1.0:
        img = cv2.resize(img, (720, round(h * scale)))
    with _ocr_lock:
        if not _ocr:
            from rapidocr_onnxruntime import RapidOCR
            _ocr.append(RapidOCR())
        res, _ = _ocr[0](img)
    out = []
    for box, text, conf in res or []:
        pts = np.array(box, np.float32) / scale
        x0, y0 = pts.min(axis=0)
        x1, y1 = pts.max(axis=0)
        if float(conf) < OCR_MIN_CONF or (y1 - y0) / h < OCR_MIN_HEIGHT or not text.strip():
            continue
        out.append({'text': text.strip(), 'conf': round(float(conf), 2), 'band': _band((y0 + y1) / 2 / h),
                    'box': [round(float(x0 / w), 3), round(float(y0 / h), 3), round(float((x1 - x0) / w), 3), round(float((y1 - y0) / h), 3)]})
    return out
