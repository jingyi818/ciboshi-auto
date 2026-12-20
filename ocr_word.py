"""从截图里识别当前单词。

策略：先整图 OCR（在 y 150~320 的标题带里找最长的纯英文候选）；
整图检测不到时，再退回到裁剪放大后的标题区 OCR。
（两种方法各有失效的情况：有的词整图检测不到、有的词裁剪后检测不到，所以组合用。）
"""
import re

import numpy as np
from PIL import Image
from rapidocr_onnxruntime import RapidOCR

_engine = RapidOCR()
_BAD = re.compile(r"[^A-Za-z]")
BAND = (150, 320)
_CROPS = [(27, 180, 516, 280), (27, 160, 516, 300), (40, 170, 500, 290), (60, 170, 480, 300)]


def _pick(res, lo, hi):
    if not res:
        return None
    cands = []
    for r in res:
        txt = r[1]
        pts = r[0]
        cy = sum(p[1] for p in pts) / 4.0
        s = _BAD.sub("", txt)
        if len(s) >= 3 and s.isalpha() and lo <= cy <= hi:
            cands.append((len(s), s))
    if not cands:
        return None
    cands.sort(reverse=True)
    return cands[0][1]


def read_word(img_path, band=None):
    """返回 (word, 原始文本列表)。"""
    lo, hi = band or BAND
    img = Image.open(img_path).convert("RGB")
    res, _ = _engine(np.array(img))
    texts = [r[1] for r in res] if res else []
    w = _pick(res, lo, hi)
    if w:
        return w, texts

    # 退回裁剪 OCR
    for box in _CROPS:
        crop = np.array(img.crop(box))
        r2, _ = _engine(crop)
        if not r2:
            continue
        cands = []
        for r in r2:
            s = _BAD.sub("", r[1])
            if len(s) >= 3 and s.isalpha():
                cands.append((len(s), s))
        if cands:
            cands.sort(reverse=True)
            return cands[0][1], texts + [c[1] for c in cands]
    return None, texts


if __name__ == "__main__":
    import sys
    for p in (sys.argv[1:] or ["log/fail_12.png", "log/fail_4.png"]):
        print(p, "->", read_word(p)[0])