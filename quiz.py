"""看词选义 / 看义选词 题目的解析与作答。"""
import re

import numpy as np
from PIL import Image

import youdao
from ocr_word import _engine

LETTER = re.compile(r"^\s*([A-Da-dＡ-Ｄａ-ｄ])\s*[\.。．、:：]?\s*(.+)$")
_FW = str.maketrans("ＡＢＣＤａｂｃｄ", "ABCDabcd")


def parse_screen(img_path):
    """返回 (word, options, items, counter)。
    options: {'A': {'text':..., 'cx':..., 'cy':...}, ...}
    """
    img = Image.open(img_path).convert("RGB")
    res, _ = _engine(np.array(img))
    if not res:
        return None, {}, [], None
    items = []
    for r in res:
        pts = r[0]
        cx = sum(p[0] for p in pts) / 4.0
        cy = sum(p[1] for p in pts) / 4.0
        items.append((cx, cy, r[1]))

    word = None
    best = 0
    H = img.size[1]
    lo, hi = int(H * 0.08), int(H * 0.36)
    for cx, cy, txt in items:
        if lo <= cy <= hi and cx < 430:
            s = re.sub(r"[^A-Za-z]", "", txt)
            if s.isalpha() and len(s) >= 3 and len(s) > best:
                word, best = s, len(s)

    opts = {}
    for cx, cy, txt in items:
        if cy > 340 and cx < 430:
            m = LETTER.match(txt.translate(_FW))
            if m:
                letter = m.group(1).upper()
                text = m.group(2).strip()
                if len(text) >= 1:
                    opts[letter] = {"text": text, "cx": cx, "cy": cy}

    counter = None
    for cx, cy, txt in items:
        mm = re.search(r"(\d+)\s*/\s*(\d+)", txt)
        if mm:
            counter = mm.group(0)
            break
    return word, opts, items, counter


def choose_by_translation(word, opts):
    """用有道译文给选项打分，返回 (best_letter, scores, trans)。"""
    trans = youdao.lookup(word)
    if not trans:
        return None, [], None
    scores = []
    for k, o in opts.items():
        scores.append((youdao.score(o["text"], trans), k))
    scores.sort(reverse=True)
    return (scores[0][1] if scores else None), scores, trans