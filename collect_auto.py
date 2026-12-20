"""批量采集（自动播放版）：左滑出新词 -> App 自动播读音 -> 进程级 loopback 录下来 -> 截图 OCR 取词 -> 存 wav。
若某次没听到自动发音，会兜底点一下蓝色喇叭再录一次。

用法：python collect_auto.py [limit]
"""
import ctypes
import os
import sys
import threading
import time

import numpy as np

import appctl
import capture_word
import ocr_word
import ploop
import win_shot

LOG = "log/collect_auto.log"
TSV = "log/collected.tsv"
PAGES = "data/pages.jsonl"
u = ctypes.windll.user32
u.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]

REC_SECS = 2.4


def log(msg):
    import os
    os.makedirs(os.path.dirname(LOG) or ".", exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(time.strftime("%H:%M:%S ") + str(msg) + "\n")


def click_abs(x, y):
    u.SetCursorPos(int(x), int(y))
    time.sleep(0.04)
    u.mouse_event(0x0002, 0, 0, 0, 0)
    time.sleep(0.03)
    u.mouse_event(0x0004, 0, 0, 0, 0)


def drag_abs(x1, y1, x2, y2, steps=12):
    u.SetCursorPos(int(x1), int(y1))
    time.sleep(0.05)
    u.mouse_event(0x0002, 0, 0, 0, 0)
    for i in range(1, steps + 1):
        u.SetCursorPos(int(x1 + (x2 - x1) * i / steps), int(y1 + (y2 - y1) * i / steps))
        time.sleep(0.01)
    time.sleep(0.06)
    u.mouse_event(0x0004, 0, 0, 0, 0)


def swipe_left(rect):
    y = rect[1] + 520
    drag_abs(rect[0] + 430, y, rect[0] + 90, y)


def onset_ms(raw, sr):
    frame = int(0.02 * sr)
    n = len(raw) // frame
    if n < 1:
        return None
    rms = np.sqrt(np.mean(raw[: n * frame].reshape(n, frame) ** 2, axis=1) + 1e-12)
    db = 20 * np.log10(rms + 1e-12)
    peak = float(db.max())
    if peak < -50:
        return None
    idx = np.where(db > peak - 30)[0]
    return int(idx[0] * 20) if idx.size else None


def main():
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 15
    open(LOG, "w", encoding="utf-8").close()
    tsv = open(TSV, "a", encoding="utf-8")

    h = win_shot._hwnd()
    if h:
        u.ShowWindow(ctypes.c_void_p(h), 9)
        u.SetForegroundWindow(ctypes.c_void_p(h))
        time.sleep(0.8)
    rect = appctl.window_rect()
    log(f"start rect={rect} limit={limit}")

    pl = ploop.ProcessLoopback()
    sr = pl.fmt[2]

    shot = appctl.screenshot("log/auto_shot.png")
    w0, _ = ocr_word.read_word(shot)
    log(f"start page word={w0}")

    ok = 0
    fail = 0
    consec_fail = 0
    i = 0
    while ok < limit:
        if consec_fail >= 30:
            log(f"STOP: 连续失败 {consec_fail} 次，可能已到词表末尾")
            break
        i += 1
        swipe_left(rect)
        raw = pl.record(REC_SECS)
        shot = appctl.screenshot("log/auto_shot.png")
        word, texts = ocr_word.read_word(shot)
        if not word:
            time.sleep(0.35)
            shot = appctl.screenshot("log/auto_shot.png")
            word, texts = ocr_word.read_word(shot)

        seg = capture_word.trim_speech(raw, sr)
        on = onset_ms(raw, sr)
        how = "auto"

        # 兜底：没听到自动发音 -> 找蓝色喇叭点一下再录
        if seg is None:
            xy = capture_word.find_blue_speaker(shot)
            if xy is None:
                time.sleep(0.4)
                shot = appctl.screenshot("log/auto_shot.png")
                if not word:
                    word, texts = ocr_word.read_word(shot)
                xy = capture_word.find_blue_speaker(shot)
            if xy:
                t = threading.Timer(0.25, lambda: click_abs(rect[0] + xy[0], rect[1] + xy[1]))
                t.start()
                raw = pl.record(REC_SECS)
                t.join()
                seg = capture_word.trim_speech(raw, sr)
                on = onset_ms(raw, sr)
                how = "click"

        if word and seg is not None:
            path, dur = capture_word.save_word(word, seg, sr)
            rms = float(np.sqrt(np.mean(seg ** 2)))
            log(f"[{i}] {word} saved {dur:.2f}s rms={rms:.4f} onset={on}ms via={how}")
            tsv.write(f"{word}\t{dur:.2f}\t{rms:.4f}\t{how}\n")
            tsv.flush()
            import json as _json
            os.makedirs(os.path.dirname(PAGES), exist_ok=True)
            with open(PAGES, "a", encoding="utf-8") as pf:
                pf.write(_json.dumps({"word": word, "texts": texts}, ensure_ascii=False) + "\n")
            ok += 1
            consec_fail = 0
        else:
            fail += 1
            consec_fail += 1
            log(f"[{i}] FAIL word={word} seg={'yes' if seg is not None else 'no'} "
                f"rms={float(np.sqrt(np.mean(raw ** 2))):.5f} texts={texts[:3]}")
            if not word:
                import shutil
                shutil.copy("log/auto_shot.png", f"log/fail_{i}.png")
            time.sleep(0.4)

        time.sleep(0.15)

    pl.close()
    tsv.close()
    log(f"DONE ok={ok} fail={fail}")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        log("ERR " + traceback.format_exc())