"""第 3 阶段「看义选词」自动作答。

题目：上方中文释义，下方四个英文选项（A-D）。
每轮：滚回顶部 -> 截图 OCR 取中文释义 -> 若四个选项没露全则往下滚 -> 对每个选项词查有道译文 ->
      与中文释义打分 -> 点最高分选项 -> 等自动跳下一题（counter 变化）；4 秒没跳则左滑下一题。

用法：python stage3_quiz.py [limit]
"""
import ctypes
import re
import sys
import time

import numpy as np
from PIL import Image

import appctl
import youdao
import win_shot
from ocr_word import _engine

u = ctypes.windll.user32
u.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]

LOG = "log/stage3.log"
TSV = "log/stage3.tsv"

NOISE = {"提示", "词汇学习", "看词选义", "看义选词", "单词听写", "攻略", "全屏", "音量",
         "旋转", "反馈", "置顶", "调字体", "文件", "全部", "88", "词典详情页", "外教社词博士",
         "单词详解", "标为掌握"}
_CN = re.compile(r"[\u4e00-\u9fff]")
# 选项字母只用大写（或全角大写）；小写 c 开头的英文单词（convoy/centre…）不能当成选项 C
_OPT = re.compile(r"^\s*([A-DＡ-Ｄ])\s*[\.．。、:：]?\s*([A-Za-z][A-Za-z'\-\. ]*)\s*$")
_LONE = re.compile(r"^\s*([A-DＡ-Ｄ])\s*[\.．。、:：]?\s*$")
_ALPHA = re.compile(r"^[A-Za-z][A-Za-z'\-\. ]+$")
_FW = str.maketrans("ＡＢＣＤａｂｃｄ", "ABCDabcd")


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


def wheel(rect, delta, n):
    u.SetCursorPos(rect[0] + 250, rect[1] + 500)
    time.sleep(0.03)
    for _ in range(n):
        u.mouse_event(0x0800, 0, 0, delta, 0)
        time.sleep(0.03)
    time.sleep(0.4)


_low_engine = None


def _low_ocr(arr):
    """低置信度阈值的 OCR：单字题面（如“腺”）会被默认阈值 0.5 滤掉。"""
    global _low_engine
    if _low_engine is None:
        from rapidocr_onnxruntime import RapidOCR
        _low_engine = RapidOCR(text_score=0.0)
    res, _ = _low_engine(arr)
    return res or []


def parse3(img_path):
    """返回 (prompt_cn, options, items, counter)。
    options: {letter: {'word','cx','cy'}}
    """
    img = Image.open(img_path).convert("RGB")
    arr = np.array(img)
    res, _ = _engine(arr)
    if not res:
        return None, {}, [], None
    items = []
    for r in res:
        pts = r[0]
        cx = sum(p[0] for p in pts) / 4.0
        cy = sum(p[1] for p in pts) / 4.0
        items.append((cx, cy, r[1]))

    counter = None
    prompt_parts = []
    opts = {}
    lone_letters = []
    alpha_tokens = []

    for cx, cy, txt in items:
        if counter is None:
            m = re.search(r"(\d+\s*/\s*\d+)", txt)
            if m:
                counter = m.group(1).replace(" ", "")
        if cy < 120:          # 顶部标题栏
            continue
        if cx > 450:          # 右侧其他窗口的干扰文字
            continue
        t = txt.replace("》", "").strip()
        if not t or t in NOISE:
            continue
        if "本题未完成" in t or "不能进入下一题" in t:      # 左滑被拒时的 toast，不算题面
            continue
        fm = _OPT.match(t.translate(_FW))
        if fm:
            opts[fm.group(1).upper()] = {"word": fm.group(2).strip(), "cx": cx, "cy": cy}
            continue
        if _LONE.match(t.translate(_FW)):
            lone_letters.append((t, cx, cy))
            continue
        if _ALPHA.match(t):
            alpha_tokens.append((t, cx, cy))
            continue
        if _CN.search(t):
            prompt_parts.append(t)

    # OCR 把「A.」和单词拆成两块时，按同一行就近配对
    for lt, lx, ly in lone_letters:
        letter = lt.translate(_FW)[0].upper()
        if letter in opts:
            continue
        best = None
        for at, ax, ay in alpha_tokens:
            if abs(ay - ly) < 36 and ax > lx:
                if best is None or abs(ay - ly) < best[0]:
                    best = (abs(ay - ly), at, ax, ay)
        if best:
            opts[letter] = {"word": best[1].strip(), "cx": best[2], "cy": best[3]}

    # 仍缺字母选项时，把选项区（y>420）剩下的纯英文块按 y 顺序补给缺的字母
    _POS = {"vi", "vt", "v", "n", "adj", "adv", "prep", "conj", "pron", "num", "interj", "aux", "abbr", "pl"}

    def _plausible(t):
        w0 = t[0].strip()
        if w0.lower().strip(".") in _POS:      # 词性标注 vi./vt./adj. 不是选项
            return False
        if len(w0.strip(".")) < 3:
            return False
        return t[2] > 420                       # 选项区在题面下方

    missing = [l for l in "ABCD" if l not in opts]
    used = {v["word"].lower() for v in opts.values()}
    rest = sorted([t for t in alpha_tokens if t[0].strip().lower() not in used and _plausible(t)], key=lambda x: x[2])
    for l, (wt, wcx, wcy) in zip(missing, rest):
        opts[l] = {"word": wt.strip(), "cx": wcx, "cy": wcy}

    prompt = "".join(prompt_parts).strip()
    if not prompt:
        # 单字题面（如“腺”）会被 RapidOCR 默认置信度阈值滤掉 → 低阈值补识别一次题面区
        h, w = arr.shape[:2]
        crop = arr[100:min(h, 420), 0:min(w, 430)]
        for r in _low_ocr(crop):
            t = str(r[1]).replace("》", "").strip()
            if not t or t in NOISE or not _CN.search(t):
                continue
            if "本题未完成" in t or "不能进入下一题" in t:
                continue
            prompt_parts.append(t)
        prompt = "".join(prompt_parts).strip()
    return (prompt or None), opts, items, counter


_vocab = None


def _load_vocab():
    global _vocab
    if _vocab is None:
        import glob
        import json
        import os
        words = set()
        for p in glob.glob("lib/*.wav"):
            words.add(os.path.splitext(os.path.basename(p))[0].lower())
        for fn in ("data/pages.jsonl",):
            if os.path.exists(fn):
                for line in open(fn, encoding="utf-8"):
                    try:
                        words.add(json.loads(line)["word"].lower())
                    except Exception:
                        pass
        for fn in ("log/stage2.tsv", "log/stage2_prev.tsv", "log/stage3.tsv"):
            if os.path.exists(fn):
                for line in open(fn, encoding="utf-8"):
                    ps = line.strip().split("\t")
                    if len(ps) > 1 and ps[1].isascii() and ps[1].replace("-", "").isalpha():
                        words.add(ps[1].lower())
        words.discard("")
        _vocab = sorted(words)
    return _vocab


def _lev(a, b):
    if a == b:
        return 0
    la, lb = len(a), len(b)
    dp = list(range(lb + 1))
    for i in range(1, la + 1):
        prev = dp[0]
        dp[0] = i
        for j in range(1, lb + 1):
            cur = dp[j]
            dp[j] = min(dp[j] + 1, dp[j - 1] + 1, prev + (a[i - 1] != b[j - 1]))
            prev = cur
    return dp[lb]


def _fix_word(w):
    """OCR 掉字/错字时，用词表做近似纠正。"""
    w = w.strip()
    if not w:
        return w
    if len(w) >= 4 and youdao.lookup(w):
        return w
    vocab = _load_vocab()
    cands = []
    for v in vocab:
        if abs(len(v) - len(w)) <= 2:
            d = _lev(w.lower(), v)
            if d <= 2 and v.lower() != w.lower():
                cands.append((d, v))
    cands.sort()
    for d, v in cands[:3]:
        if youdao.lookup(v):
            return v
    return w


def wait_window(max_wait=600):
    """词博士窗口不在时（被关/最小化）等它回来；返回 None 或新的 rect。"""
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


def _n_opts(opts):
    return sum(1 for l in "ABCD" if l in opts)


def read_question(rect, tag=""):
    """滚回顶部 -> 读中文题面 -> 选项没露全就往下滚补齐。

    返回 (prompt, opts, counter, shot_path)。
    opts 的坐标来自最后一张截图（当前视野），可以直接拿来点。
    """
    wheel(rect, 120, 25)
    time.sleep(0.7)
    shot_path = f"log/s3_q{tag}.png"
    shot = safe_shot(shot_path)
    if shot is None:
        return None, {}, None, None
    prompt, opts, items, counter = parse3(shot)

    # 防滚动动画没停：稍等再拍一张，取更完整的那份
    if not prompt or len(prompt) < 4:
        time.sleep(0.6)
        shot = safe_shot(shot_path)
        if shot is not None:
            p2, o2, it2, c2 = parse3(shot)
            if p2 and (not prompt or len(p2) > len(prompt)):
                prompt = p2
            if _n_opts(o2) > _n_opts(opts):
                opts, items = o2, it2
            if c2:
                counter = c2

    # 选项没露全就往下滚（每次 2 格），用信息最全的那张图
    k = 0
    while _n_opts(opts) < 4 and k < 4:
        k += 1
        wheel(rect, -120, 2)
        time.sleep(0.7)
        shot = safe_shot(shot_path)
        if shot is None:
            break
        p2, o2, it2, c2 = parse3(shot)
        if _n_opts(o2) > _n_opts(opts):
            opts, items = o2, it2
        if c2:
            counter = c2
        if not prompt and p2:
            prompt = p2
    return prompt, opts, counter, shot_path


def main():
    import os
    import shutil

    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 10
    open(LOG, "w", encoding="utf-8").close()
    # 每次点「开始」：把上一轮记录归档，本轮统计从 0 开始
    if os.path.exists(TSV):
        try:
            shutil.copy(TSV, "log/stage3_prev.tsv")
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
    missed = 0
    consec_fail = 0
    i = 0
    last_counter = None
    same_counter_rounds = 0

    while ok + wrong < limit:
        i += 1
        if not appctl.window_rect():
            log("窗口消失，等待词博士窗口回来…")
            r2 = wait_window(600)
            if not r2:
                log("STOP: 窗口未回来")
                break
            rect = r2

        prompt, opts, counter0, _ = read_question(rect)
        if not prompt or len(opts) < 2:
            fail += 1
            consec_fail += 1
            log(f"[{i}] parse fail prompt={prompt} nopts={len(opts)}")
            if consec_fail >= 10:
                log("STOP: 连续多题解析失败")
                break
            time.sleep(0.6)
            continue
        consec_fail = 0

        # 同一道题反复重试的计数（防死循环）
        if counter0 == last_counter:
            same_counter_rounds += 1
        else:
            same_counter_rounds = 0
            last_counter = counter0
        if same_counter_rounds >= 8:
            log(f"STOP: 同一题 {counter0} 连续 {same_counter_rounds} 次没进展，停在这里")
            break

        scored = []
        for letter, o in opts.items():
            w = _fix_word(o["word"])
            trans = youdao.lookup(w)
            s = youdao.score(prompt, trans) if trans else 0.0
            scored.append((s, letter, w))
        scored.sort(reverse=True)
        best_score, best_letter, best_word = scored[0]
        o = opts[best_letter]

        log(f"[{i}] {prompt[:18]} -> {best_letter}.{best_word} sc={best_score:.2f} "
            f"all={[(round(s,2), w) for s,_,w in scored]} counter={counter0}")
        click_abs(rect[0] + o["cx"], rect[1] + o["cy"])

        # 等自动跳题：counter 变化
        advanced = False
        t0 = time.time()
        c2 = counter0
        p2 = prompt
        it2 = []
        while time.time() - t0 < 4.0:
            time.sleep(0.45)
            shot2 = safe_shot("log/s3_shot2.png")
            if shot2 is None:
                break
            p2, o2, it2, c2 = parse3(shot2)
            if counter0 and c2 and c2 != counter0:
                advanced = True
                break

        if advanced:
            ok += 1
            tsv.write(f"CORRECT\t{prompt}\t{best_word}\t{c2}\n")
            tsv.flush()
            time.sleep(0.8)          # 等新题动画稳定再截图
            continue

        # 没跳题：可能答错了，也可能点击没命中（还没作答）
        shutil.copy("log/s3_shot2.png", f"log/s3_wrong_{i}.png")
        log(f"[{i}] not advanced prompt2={p2} c2={c2} texts={[x[2] for x in it2][:10]}")

        # 先左滑：答错后 App 允许左滑进下一题；如果根本没作答会被拒（提示“本题未完成”）
        swipe_left(rect)
        time.sleep(1.3)
        c3 = None
        shot3 = safe_shot("log/s3_after_swipe.png")
        if shot3 is not None:
            p3, o3, it3, c3 = parse3(shot3)

        if c3 and counter0 and c3 != counter0:
            # 左滑成功 → 确实是答错了，记 WRONG
            wrong += 1
            tsv.write(f"WRONG\t{prompt}\t{best_word}\t{c3}\n")
            tsv.flush()
        else:
            # 左滑被拒 → 点击没命中、本题未作答，不计错，重试本词
            missed += 1
            log(f"[{i}] swipe rejected / unanswered (c3={c3}) -> 重试本题")
            time.sleep(2.2)          # 等 toast 消失

    log(f"DONE ok={ok} wrong={wrong} missed={missed} fail={fail}")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        log("ERR " + traceback.format_exc())