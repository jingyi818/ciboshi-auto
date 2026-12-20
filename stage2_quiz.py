"""第 2 阶段「看词选义」自动作答。

每轮：截图 -> OCR 取词 + 选项 -> 有道译文（含网络释义）给选项打分 -> 点最高分选项
      -> 若进入下一题（答对）计数+1；若停留在原题（答错，页面展开详解）则左滑进入下一题并记错。

用法：python stage2_quiz.py [limit]
"""
import ctypes
import re
import sys
import time

import appctl
import quiz
import youdao
import win_shot

u = ctypes.windll.user32
u.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]

LOG = "log/stage2.log"
TSV = "log/stage2.tsv"
# 右上角「标为掌握」按钮（按窗口宽高的相对位置，窗口尺寸变了也能点到）
MASTER_REL = (0.773, 0.136)

NOISE = {"提示", "词汇学习", "看词选义", "看义选词", "单词听写", "攻略", "全屏", "音量",
         "旋转", "反馈", "置顶", "调字体", "文件", "全部", "88", "词典详情页", "外教社词博士",
         "单词详解"}
_LEAD = re.compile(r"^\s*[A-Da-dＡ-Ｄ]\s*[\.。．、:：]?\s*")
_HAS_CN = re.compile(r"[\u4e00-\u9fff]")


def log(m):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(time.strftime("%H:%M:%S ") + str(m) + "\n")


def click_abs(x, y):
    u.SetCursorPos(int(x), int(y))
    time.sleep(0.04)
    u.mouse_event(0x0002, 0, 0, 0, 0)
    time.sleep(0.03)
    u.mouse_event(0x0004, 0, 0, 0, 0)


def wheel(rect, delta, n):
    u.SetCursorPos(rect[0] + 250, rect[1] + 500)
    time.sleep(0.03)
    for _ in range(n):
        u.mouse_event(0x0800, 0, 0, delta, 0)
        time.sleep(0.03)
    time.sleep(0.35)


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


def candidates(items):
    out = []
    seen = set()
    for cx, cy, txt in items:
        if cx >= 430 or cy <= 380:
            continue
        t = txt.replace("》", "").strip()
        t = _LEAD.sub("", t).strip().strip(";；,，。 ")
        if not t or t in NOISE or len(t) < 2:
            continue
        if "本题未完成" in t or "不能进入下一题" in t:      # 左滑被拒的 toast，不是选项
            continue
        if not _HAS_CN.search(t) and not re.search(r"[A-Za-z]{3}", t):
            continue
        if t in seen:
            continue
        seen.add(t)
        out.append({"text": t, "cx": cx, "cy": cy})
    return out


def pick_answer(word, items):
    trans = youdao.lookup(word)
    if not trans:
        return None, [], None
    cands = candidates(items)
    scored = [(youdao.score(c["text"], trans), c) for c in cands]
    scored.sort(key=lambda x: x[0], reverse=True)
    if not scored:
        return None, [], trans
    return scored[0][1], scored[:4], trans


def main():
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    open(LOG, "w", encoding="utf-8").close()
    # 每次「开始」把上一轮记录归档，本轮统计从 0 开始
    import os
    import shutil
    if os.path.exists(TSV):
        try:
            shutil.copy(TSV, "log/stage2_prev.tsv")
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

    def option_color(path, cx, cy):
        """看被点选项现在的底色：绿=答对，红=答错，其它=没判出来。"""
        import numpy as np
        from PIL import Image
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

    while ok + wrong < limit:
        i += 1
        # 每轮先把词博士提到最前，防止被豆包工作/QQ 等窗口挡住
        hcur = win_shot._hwnd()
        if hcur and u.GetForegroundWindow() != hcur:
            u.SetForegroundWindow(ctypes.c_void_p(hcur))
            time.sleep(0.3)

        shot = appctl.screenshot("log/s2_shot.png")
        word, opts, items, counter = quiz.parse_screen(shot)
        if not word:
            fail += 1
            consec_fail += 1
            log(f"[{i}] no word; texts={[it[2] for it in items][:8]}")
            time.sleep(0.6)
            if consec_fail >= 12:
                log("STOP: 连续多题读不到词，可能到阶段末尾")
                break
            continue
        consec_fail = 0

        key = (word, counter)
        tries = attempts.get(key, 0)

        if tries >= 3:
            # 同一题已经试了 3 次没对 → 随便点一个
            cands = candidates(items)
            if not cands:
                log(f"[{i}] {word} 试了 {tries} 次，也没有可点选项 → 左滑跳过")
                swipe_left(rect)
                time.sleep(0.8)
                continue
            pick = cands[0]
            cx, cy = pick["cx"], pick["cy"]
            clicked_text = pick["text"]
            log(f"[{i}] {word} 试了 {tries} 次没对 → 随便点一个 [{clicked_text[:18]}]")
        else:
            best, scores, trans = pick_answer(word, items)
            if best is None:
                fail += 1
                log(f"[{i}] {word} no candidate/trans trans={str(trans)[:40]} → 左滑跳过")
                swipe_left(rect)
                time.sleep(0.8)
                continue
            sc = round(scores[0][0], 2) if scores else 0
            log(f"[{i}] {word} -> [{best['text'][:20]}] sc={sc} counter={counter} tries={tries}")
            cx, cy = best["cx"], best["cy"]
            clicked_text = best["text"]

        click_abs(rect[0] + cx, rect[1] + cy)

        # 等反馈出现（约 0.5 秒），看被点选项的底色判断对错
        time.sleep(0.5)
        shot2 = appctl.screenshot("log/s2_shot2.png")
        col = option_color(shot2, cx, cy)
        if col == "unknown":
            # 反馈还没刷出来 → 再等 0.35 秒重拍一次（仍在 2 秒窗口内）
            time.sleep(0.35)
            shot2 = appctl.screenshot("log/s2_shot2.png")
            col = option_color(shot2, cx, cy)

        if col == "green":
            # 答对了 → 立刻点右上角「标为掌握」（约 2 秒窗口）
            mx = rect[0] + int((rect[2] - rect[0]) * MASTER_REL[0])
            my = rect[1] + int((rect[3] - rect[1]) * MASTER_REL[1])
            click_abs(mx, my)
            ok += 1
            attempts.pop(key, None)
            log(f"[{i}] CORRECT [{clicked_text[:20]}] → 点 标为掌握 at {(mx, my)}")
            tsv.write(f"CORRECT\t{word}\t{clicked_text}\t{counter}\n")
            tsv.flush()
            # 等它自动跳到下一题
            t0 = time.time()
            while time.time() - t0 < 4.0:
                time.sleep(0.45)
                s3 = appctl.screenshot("log/s2_shot2.png")
                w3, _, _, c3 = quiz.parse_screen(s3)
                if (c3 and counter and c3 != counter) or (w3 and w3 != word):
                    break
        else:
            # 答错（红）或没判出来 → 快速左滑，不点标为掌握
            attempts[key] = tries + 1
            wrong += 1
            log(f"[{i}] WRONG [{clicked_text[:20]}] color={col} → 左滑跳过")
            tsv.write(f"WRONG\t{word}\t{clicked_text}\t{col}\t{counter}\n")
            tsv.flush()
            time.sleep(0.5)          # 答错后等 0.5 秒再左滑
            swipe_left(rect)
            time.sleep(0.9)

    log(f"DONE ok={ok} wrong={wrong} fail={fail}")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        log("ERR " + traceback.format_exc())