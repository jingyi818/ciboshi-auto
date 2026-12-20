"""「看义选词」（中文释义 → 选英文单词）自动化。

规则（按用户要求）：
- 不上下滚动，只看当前屏幕上出现的选项；
- 点完选项约 0.5 秒后看被点选项的底色：绿=答对 → 立刻点右上角「标为掌握」；
  红=答错 → 等 0.5 秒再左滑；看不出颜色时再等 0.35 秒重拍一次；
- 同一题（同题面+同进度）试了 3 次没对 → 随便点一个（错了照样等 0.5 秒左滑）。

用法：python stage3_run.py [limit]
"""
import ctypes
import sys
import time

import numpy as np
from PIL import Image

import appctl
import win_shot
import youdao
from stage3_quiz import parse3, _fix_word

u = ctypes.windll.user32
u.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]

LOG = "log/stage3b.log"
TSV = "log/stage3b.tsv"
MASTER_REL = (0.773, 0.136)     # 右上角「标为掌握」相对窗口的位置


def log(m):
    import os
    os.makedirs(os.path.dirname(LOG) or ".", exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(time.strftime("%H:%M:%S ") + str(m) + "\n")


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
    time.sleep(0.05)
    u.mouse_event(0x0004, 0, 0, 0, 0)


def swipe_left(rect):
    y = rect[1] + int((rect[3] - rect[1]) * 0.5)
    drag_abs(rect[0] + int((rect[2] - rect[0]) * 0.78), y,
             rect[0] + int((rect[2] - rect[0]) * 0.16), y)


def option_color(path, cx, cy):
    """看被点选项现在的底色：绿=答对，红=答错，其它=没判出来。"""
    im = np.array(Image.open(path).convert("RGB")).astype(int)
    H, W = im.shape[:2]
    x0, x1 = max(0, int(cx) - 30), min(W, int(cx) + 30)
    y0, y1 = max(0, int(cy) - 8), min(H, int(cy) + 8)
    r, g, b = im[y0:y1, x0:x1].reshape(-1, 3).mean(axis=0)
    if g - r > 20:
        return "green"
    if r - g > 20:
        return "red"
    return "unknown"


def main():
    import os
    import shutil

    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    open(LOG, "w", encoding="utf-8").close()
    if os.path.exists(TSV):
        try:
            shutil.copy(TSV, "log/stage3b_prev.tsv")
            os.remove(TSV)
        except Exception:
            pass
    tsv = open(TSV, "a", encoding="utf-8")

    h = win_shot._hwnd()
    if h:
        u.ShowWindow(ctypes.c_void_p(h), 9)
        u.SetForegroundWindow(ctypes.c_void_p(h))
        time.sleep(0.6)
    rect = appctl.window_rect()
    log(f"start rect={rect} limit={limit}")

    ok = 0
    wrong = 0
    fail = 0
    consec_fail = 0
    i = 0
    attempts = {}

    while ok + wrong < limit:
        i += 1
        hcur = win_shot._hwnd()
        if hcur and u.GetForegroundWindow() != hcur:
            u.SetForegroundWindow(ctypes.c_void_p(hcur))
            time.sleep(0.3)

        shot = appctl.screenshot("log/s3b_shot.png")
        prompt, opts, items, counter = parse3(shot)
        if not prompt or len(opts) < 2:
            fail += 1
            consec_fail += 1
            log(f"[{i}] parse fail prompt={prompt} nopts={len(opts)} counter={counter}")
            time.sleep(0.6)
            if consec_fail >= 12:
                log("STOP: 连续多题解析失败")
                break
            continue
        consec_fail = 0

        key = (prompt, counter)
        tries = attempts.get(key, 0)

        if tries >= 3:
            pick = list(opts.values())[0]
            cx, cy = pick["cx"], pick["cy"]
            clicked_text = pick["word"]
            log(f"[{i}] 同一题试了 {tries} 次没对 → 随便点一个 [{clicked_text}]")
        else:
            scored = []
            for letter, o in opts.items():
                w = _fix_word(o["word"])
                tr = youdao.lookup(w)
                s = youdao.score(prompt, tr) if tr else 0.0
                scored.append((s, letter, w, o))
            scored.sort(key=lambda x: x[0], reverse=True)
            best = scored[0]
            cx, cy = best[3]["cx"], best[3]["cy"]
            clicked_text = best[2]
            log(f"[{i}] {prompt[:16]} -> {best[1]}.{clicked_text} sc={best[0]:.2f} counter={counter} tries={tries}")

        click_abs(rect[0] + cx, rect[1] + cy)

        time.sleep(0.5)
        shot2 = appctl.screenshot("log/s3b_shot2.png")
        col = option_color(shot2, cx, cy)
        if col == "unknown":
            time.sleep(0.35)
            shot2 = appctl.screenshot("log/s3b_shot2.png")
            col = option_color(shot2, cx, cy)

        if col == "green":
            mx = rect[0] + int((rect[2] - rect[0]) * MASTER_REL[0])
            my = rect[1] + int((rect[3] - rect[1]) * MASTER_REL[1])
            click_abs(mx, my)
            ok += 1
            attempts.pop(key, None)
            log(f"[{i}] CORRECT [{clicked_text}] → 点 标为掌握 at {(mx, my)}")
            tsv.write(f"CORRECT\t{prompt}\t{clicked_text}\t{counter}\n")
            tsv.flush()
            t0 = time.time()
            while time.time() - t0 < 4.0:
                time.sleep(0.45)
                s3 = appctl.screenshot("log/s3b_shot2.png")
                p3, _, _, c3 = parse3(s3)
                if (c3 and counter and c3 != counter) or (p3 and p3 != prompt):
                    break
        else:
            attempts[key] = tries + 1
            wrong += 1
            log(f"[{i}] WRONG [{clicked_text}] color={col} → 等 0.5 秒左滑")
            tsv.write(f"WRONG\t{prompt}\t{clicked_text}\t{col}\t{counter}\n")
            tsv.flush()
            time.sleep(0.5)
            swipe_left(rect)
            time.sleep(0.9)

    log(f"DONE ok={ok} wrong={wrong} fail={fail}")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        log("ERR " + traceback.format_exc())