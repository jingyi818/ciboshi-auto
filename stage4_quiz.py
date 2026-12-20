"""第 4 阶段「单词听写」自动作答。

界面：上方喇叭、提示按钮；中间题面 = 已给字母 + 下划线空格（一个下划线 = 一个空）；
      下方 10 个字母键（2 行 × 5 列，字母随机），点字母依此填入空格（点过的键会变灰）；
      填满后「确定」可点 → 答对显示 ✓ 正确答案 + 单词详解 → 约 2~3 秒后自动跳到下一题。

流程：截屏 → 解析模板（字母 + 空位）+ 键盘字母 → 用 20 万词频词表 + 本地词库 按模板匹配候选，
      再要求"缺的字母必须在键盘里能凑齐"来消歧 → 依次点字母 → 点确定 → 等 counter 变化。

用法：python stage4_quiz.py [limit]
"""
import ctypes
import re
import sys
import time
from collections import Counter

import numpy as np
from PIL import Image

import appctl
import win_shot
from ocr_word import _engine

u = ctypes.windll.user32
u.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]

LOG = "log/stage4.log"
TSV = "log/stage4.tsv"

_low_engine = None


def low_ocr(arr):
    global _low_engine
    if _low_engine is None:
        from rapidocr_onnxruntime import RapidOCR
        _low_engine = RapidOCR(text_score=0.0)
    res, _ = _low_engine(arr)
    return res or []


def log(m):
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
    y = rect[1] + 500
    drag_abs(rect[0] + 430, y, rect[0] + 90, y)


_ALPHA_ONLY = re.compile(r"^[A-Za-z]+$")
_SINGLE = re.compile(r"^[A-Za-z]$")

# ---------- 键盘字母：字体模板匹配（RapidOCR 对单个 z/i 之类识别不稳） ----------
_tpls = None


def _norm_glyph(a, size=28):
    ys, xs = np.where(a)
    if len(ys) == 0:
        return None
    g = a[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    img = Image.fromarray((g * 255).astype(np.uint8)).resize((size, size))
    return (np.array(img) > 100).astype(np.float32)


def _load_tpls():
    global _tpls
    if _tpls is not None:
        return _tpls
    from PIL import ImageDraw, ImageFont
    tpl = {}
    for fp in (r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\calibri.ttf"):
        try:
            font = ImageFont.truetype(fp, 40)
        except Exception:
            continue
        for ch in "abcdefghijklmnopqrstuvwxyz":
            img = Image.new("L", (80, 80), 255)
            ImageDraw.Draw(img).text((20, 10), ch, font=font, fill=0)
            v = _norm_glyph(np.array(img) < 128)
            if v is not None:
                tpl[(fp, ch)] = v
    _tpls = tpl
    return _tpls


def classify_letter(cell_bool):
    v = _norm_glyph(cell_bool)
    if v is None:
        return None, 0.0
    per = {}
    for (fp, ch), t in _load_tpls().items():
        s = 1 - float(np.abs(v - t).mean())
        if ch not in per or s > per[ch]:
            per[ch] = s
    best = max(per.items(), key=lambda kv: kv[1])
    return best[0], best[1]


def read_keypad(gray):
    """按固定网格切出 10 个字母键，模板匹配读出字母。返回 [(ch,cx,cy,score)]"""
    h, w = gray.shape
    cols = [w * 79 / 582.0, w * 174 / 582.0, w * 269 / 582.0, w * 364 / 582.0, w * 458 / 582.0]
    rows = [h * 629 / 987.0, h * 740 / 987.0]
    out = []
    for r in rows:
        for c in cols:
            cell = gray[int(r) - 33:int(r) + 33, int(c) - 33:int(c) + 33] < 130
            ch, sc = classify_letter(cell)
            out.append((ch, c, r, round(float(sc), 3)))
    return out


# ---------- 词面字母兜底：OCR 偶尔漏识别某一个字母（框还在、文字为空）→ 用衬线字体模板认 ----------
_word_tpls = None


def _load_word_tpls():
    global _word_tpls
    if _word_tpls is not None:
        return _word_tpls
    from PIL import ImageDraw, ImageFont
    tpl = {}
    for fp in (r"C:\Windows\Fonts\times.ttf", r"C:\Windows\Fonts\georgia.ttf",
               r"C:\Windows\Fonts\cambria.ttc", r"C:\Windows\Fonts\cambriab.ttf"):
        try:
            font = ImageFont.truetype(fp, 40)
        except Exception:
            continue
        for ch in "abcdefghijklmnopqrstuvwxyz":
            img = Image.new("L", (90, 90), 255)
            ImageDraw.Draw(img).text((20, 10), ch, font=font, fill=0)
            v = _norm_glyph(np.array(img) < 128)
            if v is not None:
                tpl[(fp, ch)] = v
    _word_tpls = tpl
    return _word_tpls


def classify_word_glyph(gray, pts):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    x0, x1 = max(0, int(min(xs)) - 2), int(max(xs)) + 2
    y0, y1 = max(0, int(min(ys)) - 2), int(max(ys)) + 2
    cell = gray[y0:y1, x0:x1] < 128
    v = _norm_glyph(cell)
    if v is None:
        return None, 0.0
    per = {}
    for (fp, ch), t in _load_word_tpls().items():
        s = 1 - float(np.abs(v - t).mean())
        if ch not in per or s > per[ch]:
            per[ch] = s
    if not per:
        return None, 0.0
    ch, sc = max(per.items(), key=lambda kv: kv[1])
    return ch, sc


def parse4(img_path, gray_arr=None):
    """解析听写题面。返回 dict：
    counter, pattern('.'=空位, '?'=看不清的已显示字母), blanks(空位下标),
    keys=[(ch,cx,cy)], ok=(cx,cy)|None
    """
    img = Image.open(img_path).convert("RGB")
    arr = np.array(img)
    gray = np.array(img.convert("L"))
    res = low_ocr(arr)
    items = []
    for r in res:
        pts = r[0]
        cx = sum(p[0] for p in pts) / 4.0
        cy = sum(p[1] for p in pts) / 4.0
        x0 = min(p[0] for p in pts)
        x1 = max(p[0] for p in pts)
        items.append((cx, cy, x0, x1, str(r[1]).strip(), pts))

    counter = None
    word_toks = []
    ok_btn = None
    for cx, cy, x0, x1, t, pts in items:
        if counter is None:
            m = re.search(r"(\d+)\s*/\s*(\d+)", t)
            if m:
                counter = f"{m.group(1)}/{m.group(2)}"
        if "确定" in t and cy > 700:
            ok_btn = (cx, cy)
        if 420 <= cy <= 500 and cx < 400:
            tt = re.sub(r"[\s×]+\s*[xX×]?\s*$", "", t).strip()   # 去掉粘在词尾的“×”清除按钮
            tt = re.sub(r"[^A-Za-z0-9]+$", "", tt).strip()
            tt = tt.replace("0", "o").replace("1", "l")         # OCR 常把 o 认成 0
            if tt and _ALPHA_ONLY.match(tt):
                if tt in ("I", "l"):   # OCR 常把 i/l 混认（如 credential 末尾 l 认成 I）→ 当看不清处理
                    tt = "?"
                elif "I" in tt:        # 词中 I 也可能是 l 被认错（culminate→cuImi.ate）→ 该位通配
                    tt = tt.replace("I", "?")
                word_toks.append((x0, tt))
            else:
                # OCR 没认出来的“已显示字母”（空串/乱码）：框里有暗像素才算，占一个 '?' 位
                ys = [p[1] for p in pts]
                y0b, y1b = int(min(ys)), int(max(ys)) + 1
                boxdark = int((gray[y0b:y1b, int(x0):int(x1) + 1] < 140).sum())
                if boxdark >= 5:
                    word_toks.append((x0, "?"))

    # 10 个字母键：模板匹配（OCR 对单个字母不可靠）
    kp = read_keypad(gray)
    keys = [(ch, c, r) for ch, c, r, sc in kp if ch is not None]
    low_conf = [(ch, round(c), round(r), sc) for ch, c, r, sc in kp if sc < 0.8]

    # 下划线（浅灰 ~234）
    h, w = gray.shape
    sub = gray[466:min(h, 490), 30:min(w, 430)]   # 下划线固定在 y≈474 附近，别被其它灰线干扰
    best_y, best_c = -1, 0
    for y in range(sub.shape[0]):
        row = sub[y]
        c = int(((row > 180) & (row < 251)).sum())
        if c > best_c:
            best_c, best_y = c, y
    runs = []
    if best_y >= 0 and best_c > 20:
        row = sub[best_y]
        mask = (row > 180) & (row < 251)
        st = None
        for i, v in enumerate(mask):
            if v and st is None:
                st = i
            if not v and st is not None:
                if i - st >= 15:
                    runs.append((st + 30, i + 30))
                st = None
        if st is not None and len(mask) - st >= 15:
            runs.append((st + 30, len(mask) + 30))

    elems = [(x0, t) for x0, t in word_toks]
    for a, b in runs:
        elems.append((float(a), "."))
    elems.sort(key=lambda e: e[0])
    pattern = "".join(e[1] for e in elems)

    blanks = [i for i, ch in enumerate(pattern) if ch == "."]
    return {"counter": counter, "pattern": pattern, "blanks": blanks,
            "keys": keys, "ok": ok_btn, "low": low_conf}


# ---------------- 词典 / 候选 ----------------
_dict = None
_libset = None


def _load_words():
    global _dict, _libset
    if _dict is not None:
        return _dict
    import glob
    import json
    import os
    words = set()
    try:
        from wordfreq import top_n_list
        words.update(w.lower() for w in top_n_list("en", 200000))
    except Exception:
        pass
    for p in glob.glob("lib/*.wav"):
        words.add(os.path.splitext(os.path.basename(p))[0].lower())
    for fn in ("data/pages.jsonl",):
        if os.path.exists(fn):
            for line in open(fn, encoding="utf-8"):
                try:
                    words.add(json.loads(line)["word"].lower())
                except Exception:
                    pass
    for fn in ("log/stage3.tsv",):
        if os.path.exists(fn):
            for line in open(fn, encoding="utf-8"):
                ps = line.strip().split("\t")
                if len(ps) > 2 and ps[2].isascii() and ps[2].isalpha():
                    words.add(ps[2].lower())
    words = {w for w in words if w.isascii() and w.isalpha() and len(w) >= 2}
    _libset = set()
    for p in glob.glob("lib/*.wav"):
        _libset.add(os.path.splitext(os.path.basename(p))[0].lower())
    _dict = sorted(words)
    return _dict


def _solve_one(pattern, keys):
    words = _load_words()
    if not pattern or ("." not in pattern and "?" not in pattern):
        return []
    rx = re.compile("^" + "".join("[a-z]" if ch in ".?" else ch for ch in pattern) + "$", re.I)
    cand = [w for w in words if rx.match(w)]
    kc = Counter(k for k, _, _ in keys)
    blanks = [i for i, ch in enumerate(pattern) if ch == "."]

    def fit(w):
        need = Counter(w[i].lower() for i in blanks)
        return all(kc[c] >= n for c, n in need.items())

    cand = [w for w in cand if fit(w)]
    try:
        from wordfreq import zipf_frequency
        cand.sort(key=lambda w: (-(w in _libset), -zipf_frequency(w, "en")))
    except Exception:
        pass
    return cand


def solve(pattern, keys):
    """按模板 + 键盘可拼性找最可能的单词。
    末尾的 x 可能是右侧“×”清除按钮被 OCR 误认进来的，不行就去掉再试。"""
    for pat in ([pattern] + ([pattern[:-1]] if pattern.lower().endswith("x") else [])):
        cand = _solve_one(pat, keys)
        if cand:
            return cand
    return []


def wait_window(max_wait=600):
    t0 = time.time()
    while time.time() - t0 < max_wait:
        r = appctl.window_rect()
        if r:
            return r
        time.sleep(1.0)
    return None


def safe_shot(path):
    try:
        return appctl.screenshot(path)
    except Exception:
        return None


_pl = None
_SPEAKER_XY = (255, 184)     # 听写页大喇叭（窗口内坐标）


def audio_pick(cand, rect):
    """点喇叭播一次读音 → 进程 loopback 录音 → 和候选词在 lib 里的音频做 DTW，挑最像的。"""
    global _pl
    import os
    import threading
    import capture_word
    import ploop
    from features import embed, dtw_distance

    embs = {}
    for w in cand:
        p = os.path.join("lib", w + ".wav")
        if os.path.exists(p):
            try:
                e, _ = embed(path=p)
                embs[w] = e
            except Exception:
                pass
    if not embs:
        return None
    try:
        if _pl is None:
            _pl = ploop.ProcessLoopback()
        sr = _pl.fmt[2]
        t = threading.Timer(0.25, lambda: click_abs(rect[0] + _SPEAKER_XY[0], rect[1] + _SPEAKER_XY[1]))
        t.start()
        raw = _pl.record(2.4)
        t.join()
        seg = capture_word.trim_speech(raw, sr)
        if seg is None:
            log("audio_pick: 没录到声音")
            return None
        x16 = capture_word.to_16k(seg, sr)
        seq, _ = embed(samples=x16)
        scored = sorted((dtw_distance(seq, e), w) for w, e in embs.items())
        log(f"audio_pick scored={[(round(d, 4), w) for d, w in scored[:4]]}")
        if len(scored) == 1:
            return scored[0][1]
        if scored[0][0] * 1.15 < scored[1][0]:
            return scored[0][1]
        return None
    except Exception as e:
        log(f"audio_pick ERR {e}")
        return None


def main():
    import os
    import shutil

    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 10
    open(LOG, "w", encoding="utf-8").close()
    if os.path.exists(TSV):
        try:
            shutil.copy(TSV, "log/stage4_prev.tsv")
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
    if not rect:
        log("窗口未找到，等待词博士窗口…")
        rect = wait_window(600)
        if not rect:
            log("STOP: 窗口未出现")
            return
    log(f"start rect={rect} limit={limit}")

    ok = 0
    wrong = 0
    fail = 0
    consec_fail = 0
    i = 0
    last_counter = None
    same_rounds = 0
    stuck = 0

    while ok + wrong < limit:
        i += 1
        if not appctl.window_rect():
            log("窗口消失，等待词博士窗口回来…")
            r2 = wait_window(600)
            if not r2:
                log("STOP: 窗口未回来")
                break
            rect = r2

        # 每轮先把词博士提到最前：防止被豆包工作/QQ 等窗口挡住导致截到别人的画面
        hcur = win_shot._hwnd()
        if hcur and u.GetForegroundWindow() != hcur:
            u.SetForegroundWindow(ctypes.c_void_p(hcur))
            time.sleep(0.3)

        shot = safe_shot("log/s4_shot.png")
        if shot is None:
            time.sleep(1.0)
            continue
        q = parse4(shot)
        if not q["pattern"] or "." not in q["pattern"] or not q["keys"]:
            # 可能被别的窗口（QQ等）挡住或还在动画中 → 把词博士提到最前再截一次
            h = win_shot._hwnd()
            if h:
                u.ShowWindow(ctypes.c_void_p(h), 9)
                u.SetForegroundWindow(ctypes.c_void_p(h))
                time.sleep(0.45)
                shot = safe_shot("log/s4_shot.png")
                if shot is not None:
                    q2 = parse4(shot)
                    if q2["pattern"]:
                        q = q2
        c0 = q["counter"]
        pat = q["pattern"]
        log(f"[{i}] counter={c0} pattern={pat!r} keys={[k[0] for k in q['keys']]} ok={q['ok']}")

        if not pat or "." not in pat or not q["keys"]:
            # 可能还停在上一题的结果页/动画中，稍等再看
            fail += 1
            consec_fail += 1
            if consec_fail >= 90:
                log("STOP: 连续 90 次解析失败（可能已完成或窗口一直被挡），停在这里")
                break
            if consec_fail % 12 == 0:
                log(f"连续 {consec_fail} 次解析失败（可能窗口被挡/还在动画）→ 等 5 秒再试")
                time.sleep(5)
            else:
                time.sleep(1.2)
            continue
        consec_fail = 0
        if c0 == last_counter:
            same_rounds += 1
        else:
            same_rounds = 0
            last_counter = c0
        force = same_rounds >= 3
        if force:
            log(f"[{i}] 同一题 {c0} 已 {same_rounds} 次没进展 → 乱填提交，判错后左滑跳过")

        ans = None
        if not force:
            cand = solve(pat, q["keys"])
            log(f"[{i}] candidates={cand[:8]}")
            if not cand:
                fail += 1
                log(f"[{i}] NO CANDIDATE for {pat!r} keys={[k[0] for k in q['keys']]}")
                time.sleep(0.8)
                continue
            if len(cand) > 1:
                # 多个候选：先看是不是只有一个在 lib（已录音）里；还不是就用读音指纹挑
                inlib = [w for w in cand if w in _libset]
                pool = inlib if len(inlib) == 1 else (inlib if len(inlib) > 1 else cand)
                if len(pool) > 1:
                    picked = audio_pick(pool[:12], rect)
                else:
                    picked = pool[0]
                if picked:
                    cand = [picked] + [c for c in cand if c != picked]
                log(f"[{i}] after disambig: {cand[:5]}")
            ans = cand[0]

        # 按空格顺序点字母键（force 模式随便点满）
        used = [False] * len(q["keys"])
        ok_fill = True
        for bi in q["blanks"]:
            hit = -1
            if ans is not None:
                need = ans[bi].lower()
                for ki, (ch, kx, ky) in enumerate(q["keys"]):
                    if not used[ki] and ch == need:
                        hit = ki
                        break
            else:
                for ki in range(len(q["keys"])):
                    if not used[ki]:
                        hit = ki
                        break
            if hit < 0:
                ok_fill = False
                break
            used[hit] = True
            click_abs(rect[0] + q["keys"][hit][1], rect[1] + q["keys"][hit][2])
            time.sleep(0.45)
        if not ok_fill:
            fail += 1
            log(f"[{i}] 键盘缺字母 {ans} keys={[k[0] for k in q['keys']]}")
            time.sleep(0.5)
            continue

        if q["ok"]:
            click_abs(rect[0] + q["ok"][0], rect[1] + q["ok"][1])
        else:
            click_abs(rect[0] + 270, rect[1] + 847)
        log(f"[{i}] answered {ans} (counter={c0})")

        # 等自动跳题 / 结果
        advanced = False
        t0 = time.time()
        while time.time() - t0 < 9.0:
            time.sleep(0.6)
            s2 = safe_shot("log/s4_shot2.png")
            if s2 is None:
                break
            q2 = parse4(s2)
            if q2["counter"] and q2["counter"] != c0:
                advanced = True
                break
        if advanced:
            ok += 1
            tsv.write(f"CORRECT\t{ans}\t{q2['counter']}\n")
            tsv.flush()
            time.sleep(0.6)
        else:
            wrong += 1
            shutil.copy("log/s4_shot2.png", f"log/s4_wrong_{i}.png")
            tsv.write(f"WRONG\t{ans}\t{c0}\n")
            tsv.flush()
            log(f"[{i}] not advanced, cand={cand[:5]} -> 尝试左上滑动")
            swipe_left(rect)
            time.sleep(1.5)
            s3 = safe_shot("log/s4_after_swipe.png")
            if s3 is not None:
                q3 = parse4(s3)
                log(f"[{i}] after swipe counter={q3['counter']} pattern={q3['pattern']!r}")

        log(f"DONE ok={ok} wrong={wrong} fail={fail}")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        log("ERR " + traceback.format_exc())