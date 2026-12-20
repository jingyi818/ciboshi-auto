"""统一调度器：每轮截屏自动识别当前阶段（看词选义 / 看义选词 / 单词听写），
然后执行该阶段对应的自动化操作。

统一规则：
- 不上下滚动，只用当前屏幕上可见的内容；
- 答对（绿色反馈）→ 立刻点右上角「标为掌握」；
- 答错（红色反馈）→ 等 0.5 秒再左滑；
- 同一题试了 3 次没对 → 随便点一个；
- 遇到“确定退出吗”这种弹窗 → 点「取消」继续。

用法：python auto_runner.py [limit]
"""
import ctypes
import json
import os
import re
import sys
import time
from collections import Counter

import numpy as np
from PIL import Image

import appctl
import quiz
import stage2_quiz as s2q
import stage3_quiz as s3q
import stage4_quiz as s4q
import win_shot
import youdao
from stage4_quiz import _ALPHA_ONLY

u = ctypes.windll.user32
u.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]

LOG = "log/autorun.log"
TSV = "log/autorun.tsv"
LEARNED = "log/learned.json"
MASTER_REL = (0.773, 0.136)


def log(m):
    os.makedirs("log", exist_ok=True)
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


def click_master(rect):
    mx = rect[0] + int((rect[2] - rect[0]) * MASTER_REL[0])
    my = rect[1] + int((rect[3] - rect[1]) * MASTER_REL[1])
    click_abs(mx, my)
    return mx, my


def option_color(path, cx, cy):
    """看被点选项的底色：绿=答对，红=答错，其它=没判出来。"""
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


def green_red_counts(path):
    """整屏中部区域的绿/红像素数（听写反馈页用）。"""
    im = np.array(Image.open(path).convert("RGB")).astype(int)
    H, W = im.shape[:2]
    reg = im[int(0.45 * H):int(0.75 * H), int(0.15 * W):int(0.85 * W)]
    r, g, b = reg[..., 0], reg[..., 1], reg[..., 2]
    green = int((((g - r) > 30) & (g > 120)).sum())
    red = int((((r - g) > 30) & (r > 120)).sum())
    return green, red


# ---------------- 错词本（反馈页学答案）+ 带未知键的候选求解 + 音频消歧 ----------------
def load_learned():
    try:
        with open(LEARNED, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            return d
    except Exception:
        pass
    return {}


def save_learned(d):
    try:
        with open(LEARNED, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=0)
    except Exception:
        pass


def parse_answer_word(toks):
    """从反馈页的 OCR token 里抠出「正确答案：xxx」的 xxx。"""
    for text, cx, cy in toks:
        if "正确答案" in text:
            after = text.split("正确答案", 1)[1].lstrip("：: ")
            m = re.match(r"[A-Za-z][A-Za-z\-']*", after)
            if m:
                return m.group(0).lower()
            cands = [t for t, tx, ty in toks
                     if abs(ty - cy) < 40 and re.match(r"^[A-Za-z][A-Za-z\-']{1,}$", t)]
            if cands:
                return cands[0].lower()
    return None


def _solve_wild(pattern, keys):
    """keys 里带 '?'（没认出来的键）时，允许候选词有若干字母用未知键补。"""
    if not pattern or ("." not in pattern and "?" not in pattern):
        return []
    words = s4q._load_words()
    rx = re.compile("^" + "".join("[a-z]" if ch in ".?" else ch for ch in pattern) + "$", re.I)
    cand = [w for w in words if rx.match(w)]
    kc = Counter(k for k, _, _ in keys if k != "?")
    wild = sum(1 for k, _, _ in keys if k == "?")
    blanks = [i for i, ch in enumerate(pattern) if ch == "."]

    def fit(w):
        need = Counter(w[i].lower() for i in blanks)
        deficit = sum(max(0, n - kc.get(ch, 0)) for ch, n in need.items())
        return deficit <= wild

    cand = [w for w in cand if fit(w)]
    try:
        from wordfreq import zipf_frequency
        lib = s4q._libset or set()
        cand.sort(key=lambda w: (-(w in lib), -zipf_frequency(w, "en")))
    except Exception:
        pass
    return cand


def solve_ex(pattern, keys):
    """先严格解；解不出且有未知键 '?' → 带通配再解一次。"""
    cand = s4q.solve(pattern, keys)
    if cand:
        return cand
    if any(k[0] == "?" for k in keys):
        for pat in ([pattern] + ([pattern[:-1]] if pattern.lower().endswith("x") else [])):
            c = _solve_wild(pat, keys)
            if c:
                return c
    return []


def find_speaker(shot):
    """在听写页上方找绿色喇叭图标的中心（窗口内坐标）。"""
    try:
        im = np.array(Image.open(shot).convert("RGB")).astype(int)
        H, W = im.shape[:2]
        x0, y0 = int(0.15 * W), int(0.07 * H)
        reg = im[y0:int(0.32 * H), x0:int(0.85 * W)]
        r, g, b = reg[..., 0], reg[..., 1], reg[..., 2]
        m = ((g - r) > 25) & (g > 90)
        if int(m.sum()) < 20:
            return None
        ys, xs = np.nonzero(m)
        return int(xs.mean()) + x0, int(ys.mean()) + y0
    except Exception:
        return None


def disambig(cand, rect, shot):
    """多候选 → 用喇叭读音和 lib/*.wav 做 DTW 比对挑一个（旧 stage4 的 audio_pick）。"""
    try:
        lib = s4q._libset or set()
        inlib = [w for w in cand if w in lib]
        if len(inlib) == 1:
            # 只有一个有录音 → 直接用它比读音还麻烦，直接按它
            return [inlib[0]] + [c for c in cand if c != inlib[0]]
        if len(inlib) > 1:
            pool = inlib
        else:
            pool = cand
        if len(pool) < 2:
            return cand
        w = rect[2] - rect[0]
        h = rect[3] - rect[1]
        sp = find_speaker(shot)
        if sp:
            s4q._SPEAKER_XY = sp
        else:
            s4q._SPEAKER_XY = (int(255 * w / 582), int(184 * h / 987))
        picked = s4q.audio_pick(pool[:12], rect)
        log(f"audio_pick speaker={s4q._SPEAKER_XY} pool={pool[:6]} → {picked}")
        if picked:
            return [picked] + [c for c in cand if c != picked]
    except Exception as e:
        log(f"audio_pick ERR {e}")
    return cand


# ---------------- 尺寸自适应的听写页解析 ----------------
def read_keypad_ad(gray):
    """在屏幕下半部找 10 个字母键（按字形投影定位，适应不同窗口尺寸）。"""
    from scipy import ndimage
    H, W = gray.shape
    y0 = int(0.50 * H)
    mask = gray[y0:, :] < 120
    lab, n = ndimage.label(mask)
    pts = []
    for i in range(1, n + 1):
        yy, xx = np.nonzero(lab == i)
        if 5 <= len(xx) <= 500 and (xx.max() - xx.min()) <= 45 and (yy.max() - yy.min()) <= 35:
            cx = float(xx.mean())
            cy = float(yy.mean() + y0)
            if 0.05 * W < cx < 0.78 * W:
                pts.append((cx, cy))
    if len(pts) < 6:
        return []
    pts.sort(key=lambda p: p[1])
    rows = []
    cur = [pts[0]]
    for p in pts[1:]:
        if p[1] - cur[-1][1] > 40:
            rows.append(cur)
            cur = [p]
        else:
            cur.append(p)
    rows.append(cur)
    rows = [r for r in rows if len(r) >= 4][:2]

    out = []
    for row in rows:
        yc = int(np.mean([p[1] for p in row]))
        band = gray[yc - 25:yc + 25, :] < 120
        col = band.any(axis=0)
        runs = []
        st = None
        for i, v in enumerate(col):
            if v and st is None:
                st = i
            if not v and st is not None:
                if i - st >= 3:
                    runs.append((st + i) // 2)
                st = None
        cols = [c for c in runs if 0.05 * W < c < 0.78 * W]
        # 一行本应有 5 个键：只投影出 4 个 → 按间距在缺口处补一个「未知键」占位
        if len(cols) == 4:
            gaps = [cols[i + 1] - cols[i] for i in range(3)]
            med = sorted(gaps)[len(gaps) // 2]
            for i, g in enumerate(gaps):
                if g > 1.5 * med:
                    cols.insert(i + 1, (cols[i] + cols[i + 1]) // 2)
                    break
        for c in cols:
            cell = gray[yc - 33:yc + 33, c - 33:c + 33] < 130
            ch, sc = s4q.classify_letter(cell)
            if not ch:
                ch = "?"
            out.append((ch, c, yc, round(float(sc), 3)))
    return out


def parse4_ad(path):
    """尺寸自适应的听写页解析。返回同 stage4_quiz.parse4 的 dict。"""
    img = Image.open(path).convert("RGB")
    arr = np.array(img)
    gray = np.array(img.convert("L"))
    H, W = gray.shape
    res = s4q.low_ocr(arr)
    items = []
    for r in res:
        pts = r[0]
        cx = sum(p[0] for p in pts) / 4.0
        cy = sum(p[1] for p in pts) / 4.0
        x0 = min(p[0] for p in pts)
        x1 = max(p[0] for p in pts)
        items.append((cx, cy, x0, x1, str(r[1]).strip(), pts))

    counter = None
    ok_btn = None
    word_toks = []
    ylo, yhi = 0.35 * H, 0.50 * H
    for cx, cy, x0, x1, t, pts in items:
        if counter is None:
            m = re.search(r"(\d+)\s*/\s*(\d+)", t)
            if m:
                counter = f"{m.group(1)}/{m.group(2)}"
        if "确定" in t and cy > 0.70 * H:
            ok_btn = (cx, cy)
        if ylo <= cy <= yhi and cx < 0.78 * W:
            tt = re.sub(r"[\s×]+\s*[xX×]?\s*$", "", t).strip()
            tt = re.sub(r"[^A-Za-z0-9]+$", "", tt).strip()
            tt = tt.replace("0", "o").replace("1", "l")
            if tt and _ALPHA_ONLY.match(tt):
                if tt in ("x", "X"):      # 词尾「×」清除按钮被单独认成了一个 x → 丢掉
                    continue
                if tt in ("I", "l"):
                    tt = "?"
                elif "I" in tt:
                    tt = tt.replace("I", "?")
                word_toks.append((x0, tt, cy))
            else:
                ys = [p[1] for p in pts]
                y0b, y1b = int(min(ys)), int(max(ys)) + 1
                boxdark = int((gray[y0b:y1b, int(x0):int(x1) + 1] < 140).sum())
                if boxdark >= 5:
                    word_toks.append((x0, "?", cy))

    kp = read_keypad_ad(gray)
    keys = [(ch, c, r) for ch, c, r, sc in kp if ch is not None]
    low_conf = [(ch, round(c), round(r), sc) for ch, c, r, sc in kp if sc < 0.8]

    runs = []
    if word_toks:
        wcy = float(np.mean([t[2] for t in word_toks]))
        b0 = int(wcy + 4)
        b1 = int(wcy + 0.035 * H) + 4
        sub = gray[b0:min(H, b1), 20:min(W, int(0.80 * W))]
        best_y, best_c = -1, 0
        for y in range(sub.shape[0]):
            row = sub[y]
            c = int(((row > 180) & (row < 251)).sum())
            if c > best_c:
                best_c, best_y = c, y
        if best_y >= 0 and best_c > 20:
            row = sub[best_y]
            mask = (row > 180) & (row < 251)
            st = None
            for i, v in enumerate(mask):
                if v and st is None:
                    st = i
                if not v and st is not None:
                    if i - st >= 10:
                        runs.append((st + 20, i + 20))
                    st = None
            if st is not None and len(mask) - st >= 10:
                runs.append((st + 20, len(mask) + 20))

    elems = [(x0, t) for x0, t, _ in word_toks]
    for a, b in runs:
        elems.append((float(a), "."))
    elems.sort(key=lambda e: e[0])
    pattern = "".join(e[1] for e in elems)
    blanks = [i for i, ch in enumerate(pattern) if ch == "."]
    return {"counter": counter, "pattern": pattern, "blanks": blanks,
            "keys": keys, "ok": ok_btn, "low": low_conf}


# ---------------- 阶段探测 ----------------
def ocr_tokens(shot):
    try:
        res = s4q.low_ocr(np.array(Image.open(shot).convert("RGB")))
    except Exception:
        return []
    out = []
    for r in (res or []):
        bx = r[0]
        cx = sum(p[0] for p in bx) / 4.0
        cy = sum(p[1] for p in bx) / 4.0
        out.append((str(r[1]).strip(), cx, cy))
    return out


def detect(shot):
    # 反馈页（显示「正确答案：xxx」）：绝不能再当题目去作答
    toks = ocr_tokens(shot)
    joined = "".join(t[0] for t in toks)
    if "正确答案" in joined:
        g, r = green_red_counts(shot)
        # 答对页：大红勾、无红色图标 → green 高 red≈0；答错页带红喇叭 → red 几百
        verdict = "ok" if (g > 1200 and r < 300) else "bad"
        return "fb", (verdict, toks, g, r)
    # 词表页（学完一轮后回到的「大学英语六级考试词汇」列表：右上角有「管理」，每行有 单词听写 按钮）
    if "管理" in joined and "单词听写" in joined:
        return "list", None
    # 词汇学习（单词卡：大单词 + 音标 /ˈædvəsəri/ + 词性 + 释义 + 例句，底部有「词典详解」）
    # 这个阶段只需要左滑翻到下一个词，绝不能当题目去点
    for t, _, _ in toks:
        tt = t.strip()
        if tt.startswith("/") and len(tt) >= 4 and "/" in tt[1:]:
            return "vocab", None
        if any(ch in "ˈˌəæɑɪʊɛɔʌɜ" for ch in tt) and len(tt) >= 3:   # 音标里的 IPA 符号
            return "vocab", None
        # 单词卡上的英文释义/例句是长英文句子；选择题页面只有单词/选项，不会有这种长句
        if len(tt) >= 20 and " " in tt and sum(1 for ch in tt if ch.isascii() and ch.isalpha()) >= 0.7 * len(tt):
            return "vocab", None
    if "词典详解" in joined:
        return "vocab", None
    try:
        q4 = parse4_ad(shot)
    except Exception as e:
        q4 = None
    # 听写页一定会同时有「提示」或「确定」按钮（防止单词卡被误判成听写）
    if q4 and q4["pattern"] and "." in q4["pattern"] and len(q4["keys"]) >= 9 \
            and ("提示" in joined or "确定" in joined):
        return "s4", q4
    # 兜底：老版固定坐标解析（582x987 布局）
    try:
        q4b = s4q.parse4(shot)
    except Exception:
        q4b = None
    if q4b and q4b.get("pattern") and "." in q4b["pattern"] and len(q4b.get("keys", [])) >= 9 \
            and ("提示" in joined or "确定" in joined):
        return "s4", q4b
    try:
        p3, o3, it3, c3 = s3q.parse3(shot)
    except Exception:
        p3, o3, it3, c3 = None, {}, [], None
    if p3 and len(o3) >= 2:
        return "s3", (p3, o3, it3, c3)
    try:
        w2, o2, it2, c2 = quiz.parse_screen(shot)
    except Exception:
        w2, o2, it2, c2 = None, {}, [], None
    if w2:
        return "s2", (w2, o2, it2, c2)
    return None, None


def dialog_cancel(shot):
    """遇到“确定退出吗”弹窗 → 点「取消」。返回是否处理了。"""
    try:
        res = s4q.low_ocr(np.array(Image.open(shot).convert("RGB")))
    except Exception:
        return False
    texts = [(r[1], sum(p[0] for p in r[0]) / 4.0, sum(p[1] for p in r[0]) / 4.0) for r in (res or [])]
    joined = " ".join(t[0] for t in texts)
    if "确定退出吗" in joined or "学习贵在坚持" in joined:
        for t, cx, cy in texts:
            if "取消" in t:
                click_abs(cx, cy)
                log(f"弹窗 → 点取消 at {(round(cx), round(cy))}")
                return True
    return False


def wait_counter_change(counter, prompt_word, timeout=4.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(0.45)
        s3 = appctl.screenshot("log/ar_shot2.png")
        p3 = None
        try:
            w3, _, _, c3 = quiz.parse_screen(s3)
            if c3 and counter and c3 != counter:
                return True
            if w3 and w3 != prompt_word:
                return True
            p, _, _, c3b = s3q.parse3(s3)
            if c3b and counter and c3b != counter:
                return True
        except Exception:
            pass
    return False


def main():
    import os
    import shutil

    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 5000
    os.makedirs("log", exist_ok=True)
    open(LOG, "w", encoding="utf-8").close()
    if os.path.exists(TSV):
        try:
            shutil.copy(TSV, "log/autorun_prev.tsv")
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
    unknown_streak = 0
    i = 0
    attempts = {}
    last_stage = None
    learned = load_learned()
    pending_pat = None
    list_said = False

    while ok + wrong < limit:
        i += 1
        hcur = win_shot._hwnd()
        if hcur and u.GetForegroundWindow() != hcur:
            u.SetForegroundWindow(ctypes.c_void_p(hcur))
            time.sleep(0.3)
        rect = appctl.window_rect()
        if not rect:
            time.sleep(1.0)
            continue

        shot = appctl.screenshot("log/ar_shot.png")
        stage, data = detect(shot)
        if stage != last_stage:
            if stage == "s4" and data:
                extra = data.get("counter")
            elif stage in ("s3", "s2") and data:
                extra = data[-1]
            else:
                extra = ""
            log(f"=== 检测到阶段: {stage} {extra}")
            last_stage = stage

        if stage is None:
            if dialog_cancel(shot):
                time.sleep(0.8)
                continue
            unknown_streak += 1
            if unknown_streak >= 30:
                log("连续 30 次认不出画面，停")
                break
            time.sleep(1.0)
            continue
        unknown_streak = 0

        if stage == "list":
            if not list_said:
                log(f"[{i}] 画面是词表页（不是题目）→ 停在这里不动，等人工处理")
                list_said = True
            time.sleep(1.5)
            continue
        list_said = False

        if stage == "vocab":
            # 词汇学习（单词卡）：只需要左滑翻到下一个词，每 0.2 秒翻一个，不判对错不点任何按钮
            swipe_left(rect)
            time.sleep(0.2)
            continue

        if stage == "fb":
            verdict, toks, g, r = data
            if pending_pat:
                w = parse_answer_word(toks)
                if w:
                    learned[pending_pat] = w
                    save_learned(learned)
                    log(f"[{i}] 错词本 += {pending_pat!r} → {w}")
                pending_pat = None
            if verdict == "ok":
                # 答对反馈页：右上角有「标为掌握」→ 点它，然后等它翻到下一题
                hit = [t for t in toks if "标为掌握" in t[0] or "已掌握" in t[0]]
                log(f"[{i}] 反馈页(答对) green={g} red={r} 按钮={bool(hit)}")
                if hit:
                    click_abs(rect[0] + hit[0][1], rect[1] + hit[0][2])
                time.sleep(0.8)
            else:
                # 答错反馈页：等 0.5 秒 → 左滑
                log(f"[{i}] 反馈页(答错) green={g} red={r} → 等 0.5 秒左滑")
                time.sleep(0.5)
                swipe_left(rect)
                time.sleep(0.9)
            continue

        if stage == "s4":
            q = data
            counter = q["counter"]
            pat = q["pattern"]
            keys = q["keys"]
            key = ("s4", counter, pat)
            tries = attempts.get(key, 0)
            pending_pat = pat
            cand = solve_ex(pat, keys)
            lw = learned.get(pat)
            if lw:
                cand = [lw] + [c for c in cand if c != lw]
            elif len(cand) > 1 and tries < 3:
                cand = disambig(cand, rect, shot)
            log(f"[{i}] 听写 counter={counter} pattern={pat!r} keys={[k[0] for k in keys]} cand={cand[:4]} tries={tries}")
            blind = not cand
            if blind:
                log(f"[{i}] 听写 没有候选 → 随便填，提交后 0.5 秒左滑")

            used = [False] * len(keys)
            letters_to_fill = []
            if blind or tries >= 3:
                # 没有候选 / 同一题 3 次没对 → 随便点（按顺序取没用的键）
                for _ in q["blanks"]:
                    letters_to_fill.append(None)
            else:
                ans = cand[0]
                for bi in q["blanks"]:
                    letters_to_fill.append(ans[bi].lower())

            ok_fill = True
            for j, bi in enumerate(q["blanks"]):
                hit = -1
                need = letters_to_fill[j]
                if need is not None:
                    for ki, (ch, kx, ky) in enumerate(keys):
                        if not used[ki] and ch == need:
                            hit = ki
                            break
                    if hit < 0:
                        # 需要的字母没被认出来 → 用「未知键」（'?'）补位
                        for ki, (ch, kx, ky) in enumerate(keys):
                            if not used[ki] and ch == "?":
                                hit = ki
                                break
                else:
                    for ki in range(len(keys)):
                        if not used[ki]:
                            hit = ki
                            break
                if hit < 0:
                    ok_fill = False
                    break
                used[hit] = True
                click_abs(rect[0] + keys[hit][1], rect[1] + keys[hit][2])
                time.sleep(0.45)
            if not ok_fill:
                log(f"[{i}] 听写 没法填满 (cand={cand[:2]}) → 左滑跳过")
                swipe_left(rect)
                time.sleep(0.9)
                continue

            if q["ok"]:
                click_abs(rect[0] + q["ok"][0], rect[1] + q["ok"][1])
            else:
                click_abs(rect[0] + int((rect[2] - rect[0]) * 0.45),
                          rect[1] + int((rect[3] - rect[1]) * 0.80))

            if blind:
                time.sleep(0.5)
                wrong += 1
                log(f"[{i}] 盲填提交 → 0.5 秒后左滑")
                tsv.write(f"WRONG\t{stage}\t{pat}\tblind\t{counter}\n")
                tsv.flush()
                swipe_left(rect)
                time.sleep(0.9)
                continue

            time.sleep(0.5)
            shot2 = appctl.screenshot("log/ar_shot2.png")
            g, r = green_red_counts(shot2)
            is_correct = (g > 1200 and r < 300)
            log(f"[{i}] 听写 提交后 green={g} red={r} → {'对' if is_correct else '错/没判出'}")
            if is_correct:
                mx, my = click_master(rect)
                ok += 1
                attempts.pop(key, None)
                log(f"[{i}] CORRECT→ 点标为掌握 {(mx, my)}")
                tsv.write(f"CORRECT\t{stage}\t{pat}\t{counter}\n")
                tsv.flush()
                wait_counter_change(counter, None)
            else:
                wrong += 1
                attempts[key] = tries + 1
                tsv.write(f"WRONG\t{stage}\t{pat}\t{counter}\n")
                tsv.flush()
                time.sleep(0.5)
                swipe_left(rect)
                time.sleep(0.9)
            continue

        if stage == "s3":
            prompt, opts, items, counter = data
            key = ("s3", prompt, counter)
            tries = attempts.get(key, 0)
            if tries >= 3:
                pick = list(opts.values())[0]
                cx, cy = pick["cx"], pick["cy"]
                clicked = pick["word"]
                log(f"[{i}] 看义选词 试了 {tries} 次 → 随便点 [{clicked}]")
            else:
                scored = []
                for letter, o in opts.items():
                    w = s3q._fix_word(o["word"])
                    tr = youdao.lookup(w)
                    s = youdao.score(prompt, tr) if tr else 0.0
                    scored.append((s, letter, w, o))
                scored.sort(key=lambda x: x[0], reverse=True)
                best = scored[0]
                cx, cy = best[3]["cx"], best[3]["cy"]
                clicked = best[2]
                log(f"[{i}] 看义选词 {prompt[:14]} -> {best[1]}.{clicked} sc={best[0]:.2f} c={counter} tries={tries}")

            click_abs(rect[0] + cx, rect[1] + cy)
            time.sleep(0.5)
            shot2 = appctl.screenshot("log/ar_shot2.png")
            col = option_color(shot2, cx, cy)
            for _try in range(3):
                if col != "unknown":
                    break
                time.sleep(0.35 if _try == 0 else 0.5)
                shot2 = appctl.screenshot("log/ar_shot2.png")
                col = option_color(shot2, cx, cy)
            if col == "green":
                mx, my = click_master(rect)
                ok += 1
                attempts.pop(key, None)
                log(f"[{i}] CORRECT [{clicked}] → 点标为掌握 {(mx, my)}")
                tsv.write(f"CORRECT\t{stage}\t{clicked}\t{counter}\n")
                tsv.flush()
                wait_counter_change(counter, prompt)
            else:
                wrong += 1
                attempts[key] = tries + 1
                log(f"[{i}] WRONG [{clicked}] color={col} → 等 0.5 秒左滑")
                tsv.write(f"WRONG\t{stage}\t{clicked}\t{col}\t{counter}\n")
                tsv.flush()
                time.sleep(0.5)
                swipe_left(rect)
                time.sleep(0.9)
            continue

        if stage == "s2":
            word, opts, items, counter = data
            key = ("s2", word, counter)
            tries = attempts.get(key, 0)
            if tries >= 3:
                cands = s2q.candidates(items)
                if not cands:
                    log(f"[{i}] 看词选义 {word} 无候选 → 左滑跳过")
                    swipe_left(rect)
                    time.sleep(0.9)
                    continue
                pick = cands[0]
                cx, cy = pick["cx"], pick["cy"]
                clicked = pick["text"]
                log(f"[{i}] 看词选义 {word} 试了 {tries} 次 → 随便点 [{clicked[:16]}]")
            else:
                best, scores, trans = s2q.pick_answer(word, items)
                if best is None:
                    log(f"[{i}] 看词选义 {word} 没有可用候选 → 左滑跳过")
                    swipe_left(rect)
                    time.sleep(0.9)
                    continue
                cx, cy = best["cx"], best["cy"]
                clicked = best["text"]
                sc = round(scores[0][0], 2) if scores else 0
                log(f"[{i}] 看词选义 {word} -> [{clicked[:18]}] sc={sc} c={counter} tries={tries}")

            click_abs(rect[0] + cx, rect[1] + cy)
            time.sleep(0.5)
            shot2 = appctl.screenshot("log/ar_shot2.png")
            col = option_color(shot2, cx, cy)
            for _try in range(3):
                if col != "unknown":
                    break
                time.sleep(0.35 if _try == 0 else 0.5)
                shot2 = appctl.screenshot("log/ar_shot2.png")
                col = option_color(shot2, cx, cy)
            if col == "green":
                mx, my = click_master(rect)
                ok += 1
                attempts.pop(key, None)
                log(f"[{i}] CORRECT [{clicked[:16]}] → 点标为掌握 {(mx, my)}")
                tsv.write(f"CORRECT\t{stage}\t{clicked}\t{counter}\n")
                tsv.flush()
                wait_counter_change(counter, word)
            else:
                wrong += 1
                attempts[key] = tries + 1
                log(f"[{i}] WRONG [{clicked[:16]}] color={col} → 等 0.5 秒左滑")
                tsv.write(f"WRONG\t{stage}\t{clicked[:30]}\t{col}\t{counter}\n")
                tsv.flush()
                time.sleep(0.5)
                swipe_left(rect)
                time.sleep(0.9)
            continue

    log(f"DONE ok={ok} wrong={wrong}")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        log("ERR " + traceback.format_exc())