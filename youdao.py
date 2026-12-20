"""有道词典查询 + 缓存。用于看词选义/看义选词时判断正确选项。"""
import json
import os
import re
import urllib.parse
import urllib.request

CACHE_PATH = os.path.join("data", "yd_cache.json")
_cache = None


def _load():
    global _cache
    if _cache is None:
        if os.path.exists(CACHE_PATH):
            try:
                _cache = json.load(open(CACHE_PATH, encoding="utf-8"))
            except Exception:
                _cache = {}
        else:
            _cache = {}
    return _cache


def _save():
    os.makedirs("data", exist_ok=True)
    json.dump(_cache, open(CACHE_PATH, "w", encoding="utf-8"), ensure_ascii=False)


def lookup(word):
    """返回该词的翻译文本（字符串）；失败返回 None。"""
    c = _load()
    k = word.strip().lower()
    if k in c:
        return c[k]
    txt = None
    try:
        url = "https://dict.youdao.com/jsonapi?q=" + urllib.parse.quote(word)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            d = json.loads(r.read().decode("utf-8", "ignore"))
        parts = []
        ec = d.get("ec")
        if ec and ec.get("word"):
            for w in ec["word"]:
                for trs in w.get("trs", []) or []:
                    for tr in trs.get("tr", []) or []:
                        li = (tr.get("l") or {}).get("i")
                        if isinstance(li, list):
                            li = " ".join(li)
                        if li:
                            parts.append(li)
        if not parts and d.get("web_trans"):
            pass
        # 网络释义里常有更口语化的对应译法（如 abreast -> 不落后于），一并收进来
        wb = d.get("web_trans")
        if wb:
            for wt in (wb.get("web-translation") or []):
                for v in (wt.get("trans") or []):
                    t = v.get("value")
                    if t:
                        parts.append(t)
        if parts:
            txt = "; ".join(parts)
    except Exception:
        txt = None
    c[k] = txt
    _save()
    return txt


_CN = re.compile(r"[^\u4e00-\u9fff]")


def cn_only(s):
    return _CN.sub("", s or "")


def score(option_text, trans):
    """选项中文与词典译文的重合度：匹配到的中文二元组个数 / sqrt(选项二元组数)。
    用 sqrt 归一化，避免过短选项靠一两个巧合二元组刷出高分（cosy 案例）。"""
    import math
    o = cn_only(option_text)
    t = cn_only(trans)
    if not o or not t:
        return 0.0
    bo = {o[i:i + 2] for i in range(len(o) - 1)}
    bt = {t[i:i + 2] for i in range(len(t) - 1)}
    if not bo:
        # 单字题面（如“腺”）没有二元组，退化为单字命中
        return 0.5 * len(set(o) & set(t))
    matched_b = len(bo & bt)
    matched_c = len(set(o) & set(t))
    return matched_b / math.sqrt(len(bo)) + 0.02 * matched_c