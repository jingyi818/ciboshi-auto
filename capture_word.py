"""单词音频采集：截图 -> OCR 取词 -> 点蓝色喇叭 -> 进程级 loopback 录音 -> 存 wav。"""
import os
import threading
import time

import numpy as np
import soundfile as sf

import appctl
import ocr_word
import ploop

LIB_DIR = "lib"
SR_OUT = 16000


def find_blue_speaker(img_path):
    """在截图里找单词行的蓝色喇叭图标，返回窗口内坐标 (x, y)。"""
    from PIL import Image
    from scipy import ndimage

    im = np.array(Image.open(img_path).convert("RGB")).astype(int)
    r, g, b = im[..., 0], im[..., 1], im[..., 2]
    mask = (b - r > 60) & (b > 150)
    mask[:250, :] = False
    mask[430:, :] = False
    mask[:, 430:] = False
    lab, n = ndimage.label(mask)
    best = None
    for i in range(1, n + 1):
        ys, xs = np.nonzero(lab == i)
        if len(xs) < 40:
            continue
        w, h = xs.max() - xs.min(), ys.max() - ys.min()
        if 20 <= w <= 60 and 20 <= h <= 60:
            if best is None or len(xs) > best[0]:
                best = (len(xs), int(xs.mean()), int(ys.mean()))
    if best is None:
        return None
    return best[1], best[2]


def trim_speech(x, sr, rel_db=30.0, pad=0.06):
    """按 20ms 帧能量裁出发音段；没找到返回 None。"""
    frame = int(0.02 * sr)
    n = len(x) // frame
    if n < 1:
        return None
    rms = np.sqrt(np.mean(x[: n * frame].reshape(n, frame) ** 2, axis=1) + 1e-12)
    db = 20 * np.log10(rms + 1e-12)
    peak = float(db.max())
    if peak < -50:
        return None
    thr = max(peak - rel_db, -55.0)
    idx = np.where(db > thr)[0]
    if idx.size == 0:
        return None
    s = max(0, idx[0] * frame - int(pad * sr))
    e = min(len(x), (idx[-1] + 1) * frame + int(pad * sr))
    return x[s:e]


def to_16k(x, sr):
    from scipy.signal import resample_poly
    import math
    if sr == SR_OUT:
        return x.astype(np.float32)
    g = math.gcd(int(sr), SR_OUT)
    return resample_poly(x, SR_OUT // g, sr // g).astype(np.float32)


def capture_word(pl, xy, click=True, secs=2.2, click_delay=0.25):
    """点击喇叭并录一段，返回 (samples, sr)。pl 为已打开的 ProcessLoopback。"""
    if click:
        threading.Timer(click_delay, lambda: appctl.click_in_window(xy[0], xy[1])).start()
    return pl.record(secs)


def save_word(word, seg, sr):
    os.makedirs(LIB_DIR, exist_ok=True)
    y = to_16k(seg, sr)
    path = os.path.join(LIB_DIR, f"{word}.wav")
    sf.write(path, y, SR_OUT)
    return path, len(y) / SR_OUT


if __name__ == "__main__":
    shot = appctl.screenshot("log/cap_shot.png")
    word, texts = ocr_word.read_word(shot)
    print("OCR:", word, texts)
    if not word:
        raise SystemExit("没识别到单词")
    xy = find_blue_speaker(shot)
    print("蓝色喇叭位置:", xy)
    if not xy:
        raise SystemExit("没找到蓝色喇叭")
    pl = ploop.ProcessLoopback()
    sr = pl.fmt[2]
    raw = capture_word(pl, xy, click=True, secs=2.2)
    pl.close()
    print("录音: %.2fs rms=%.5f peak=%.4f" % (len(raw) / sr, np.sqrt(np.mean(raw ** 2)), np.max(np.abs(raw))))
    seg = trim_speech(raw, sr)
    if seg is None:
        raise SystemExit("没录到发音")
    path, dur = save_word(word, seg, sr)
    print("保存:", path, "%.2fs" % dur)