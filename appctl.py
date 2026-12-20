"""词博士客户端（Androws 窗口）的截屏与点击工具。"""
import ctypes
import ctypes.wintypes as wt
import time

import mss
import mss.tools

TITLE = "外教社词博士"

_user32 = ctypes.windll.user32
_EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)


def _text(h):
    n = _user32.GetWindowTextLengthW(h)
    buf = ctypes.create_unicode_buffer(n + 1)
    _user32.GetWindowTextW(h, buf, n + 1)
    return buf.value


def window_rect(title=TITLE):
    found = {}

    def cb(h, lp):
        if _user32.IsWindowVisible(h) and title in _text(h):
            r = wt.RECT()
            _user32.GetWindowRect(h, ctypes.byref(r))
            found["rect"] = (r.left, r.top, r.right, r.bottom)
            found["hwnd"] = h
        return True

    _user32.EnumWindows(_EnumWindowsProc(cb), 0)
    return found.get("rect")


def screenshot(path):
    l, t, r, b = window_rect()
    with mss.MSS() as sct:
        img = sct.grab({"left": l, "top": t, "width": r - l, "height": b - t})
        mss.tools.to_png(img.rgb, img.size, output=path)
    return path


def click(x, y, delay=0.05):
    _user32.SetCursorPos(int(x), int(y))
    time.sleep(delay)
    _user32.mouse_event(0x0002, 0, 0, 0, 0)
    time.sleep(0.02)
    _user32.mouse_event(0x0004, 0, 0, 0, 0)


def click_in_window(rx, ry):
    """rx, ry 是相对于窗口左上角的像素坐标（与截屏一致）。"""
    rect = window_rect()
    click(rect[0] + rx, rect[1] + ry)


def bring_to_front():
    rect = window_rect()
    if rect:
        hwnd = None

        def cb(h, lp):
            nonlocal hwnd
            if _user32.IsWindowVisible(h) and TITLE in _text(h):
                hwnd = h
            return True

        _user32.EnumWindows(_EnumWindowsProc(cb), 0)
        if hwnd:
            _user32.SetForegroundWindow(hwnd)
            time.sleep(0.2)