"""词博士自动化控制面板（需以管理员身份运行）。

按钮：
  ▶ 开始 / 继续  —— 启动 auto_runner.py 自动作答（自动识别阶段：看词选义/看义选词/单词听写）
  ■ 停止         —— 结束自动作答（不会动词博士窗口）
关闭面板窗口时也会自动结束正在跑的脚本。
"""
import os
import subprocess
import sys
import time
import tkinter as tk
from tkinter import ttk

BASE = os.path.dirname(os.path.abspath(__file__))
# 跑自动化脚本的 Python（带 rapidocr/soundcard 等依赖）
WORKER_PY = r"C:\Users\admin\AppData\Local\DoubaoWork\User Data\sandbox_runtime\bases\443d029cf52a32ab98529bf54f395ce1\python\pythonw.exe"
if not os.path.exists(WORKER_PY):
    WORKER_PY = sys.executable
WORKER = "auto_runner.py"
LOG = os.path.join(BASE, "log", "autorun.log")
TSV = os.path.join(BASE, "log", "autorun.tsv")
DEPS_CODE = ("import rapidocr_onnxruntime, numpy, PIL, mss, scipy, soundfile, wordfreq, comtypes")
_deps_ok = None


def _is_admin():
    if os.environ.get("CIBOSHI_SKIP_ELEVATE") == "1":   # 仅开发自测用：跳过 UAC 提权
        return True
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return True


def _elevate():
    """不是管理员 → 通过 UAC 以管理员身份重新启动自己。"""
    try:
        import ctypes
        args = " ".join(f'"{a}"' for a in [os.path.abspath(__file__)] + sys.argv[1:])
        r = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, args, BASE, 1)
        return r > 32
    except Exception:
        return False


def _check_deps():
    """跑一次 worker 解释器，确认依赖都装好了。"""
    global _deps_ok
    if _deps_ok is None:
        try:
            r = subprocess.run([WORKER_PY, "-c", DEPS_CODE], cwd=BASE,
                               capture_output=True, timeout=90)
            _deps_ok = (r.returncode == 0)
        except Exception:
            _deps_ok = False
    return _deps_ok


def read_stats():
    total = corr = wr = 0
    if os.path.exists(TSV):
        try:
            for line in open(TSV, encoding="utf-8"):
                if line.startswith("CORRECT"):
                    corr += 1
                elif line.startswith("WRONG"):
                    wr += 1
            total = corr + wr
        except Exception:
            pass
    last = ""
    if os.path.exists(LOG):
        try:
            lines = open(LOG, encoding="utf-8").read().splitlines()
            last = lines[-1] if lines else ""
        except Exception:
            pass
    return total, corr, wr, last


class Panel(tk.Tk):
    def __init__(self, auto_start=False):
        super().__init__()
        self.title("词博士自动化控制台")
        self.geometry("420x230+1200+90")
        self.attributes("-topmost", True)
        self.proc = None
        self.protocol("WM_DELETE_WINDOW", self.on_close)

        bg = "#f4f6f8"
        self.configure(bg=bg)

        self.state_var = tk.StringVar(value="状态：已停止")
        self.cnt_var = tk.StringVar(value="本轮：0 题　对 0　错 0")
        self.last_var = tk.StringVar(value="")

        tk.Label(self, textvariable=self.state_var, bg=bg, fg="#1a5fb4",
                 font=("Microsoft YaHei UI", 15, "bold")).pack(anchor="w", padx=14, pady=(12, 2))
        tk.Label(self, textvariable=self.cnt_var, bg=bg, font=("Microsoft YaHei UI", 11)).pack(anchor="w", padx=14)
        tk.Label(self, textvariable=self.last_var, bg=bg, fg="#555", font=("Microsoft YaHei UI", 9),
                 wraplength=390, justify="left").pack(anchor="w", padx=14, pady=(4, 6))

        bar = tk.Frame(self, bg=bg)
        bar.pack(side="bottom", fill="x", padx=14, pady=10)

        self.btn_start = tk.Button(bar, text="▶  开始 / 继续", command=self.start,
                                   bg="#2ec27e", fg="white", font=("Microsoft YaHei UI", 13, "bold"),
                                   width=15, height=2, relief="flat", activebackground="#26a269")
        self.btn_start.pack(side="left")
        self.btn_stop = tk.Button(bar, text="■  停止", command=self.stop,
                                  bg="#e01b24", fg="white", font=("Microsoft YaHei UI", 13, "bold"),
                                  width=12, height=2, relief="flat", activebackground="#c01c28")
        self.btn_stop.pack(side="right")

        self.refresh()
        if auto_start:
            # 由启动器 exe 拉起时：面板出来 1.5 秒后自动点「开始」
            self.after(1500, self.start)

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self):
        if self.running():
            return
        if not _check_deps():
            self.last_var.set("缺少依赖：先在命令行运行  python -m pip install -r requirements.txt")
            return
        flags = 0
        try:
            self.proc = subprocess.Popen([WORKER_PY, WORKER, "5000"], cwd=BASE)
        except Exception as e:
            self.last_var.set(f"启动失败：{e}")
            return
        self.after(2000, self._check_started)

    def _check_started(self):
        if self.proc is not None and self.proc.poll() is not None and self.proc.returncode != 0:
            self.last_var.set(f"脚本一启动就退出了（code {self.proc.returncode}）—— 多为缺依赖，"
                              "先 pip install -r requirements.txt，或看 log/autorun.log")

    def stop(self):
        if self.running():
            try:
                self.proc.terminate()
            except Exception:
                pass
        self.proc = None

    def on_close(self):
        self.stop()
        self.destroy()

    def refresh(self):
        total, corr, wr, last = read_stats()
        if self.running():
            self.state_var.set("状态：运行中")
        else:
            self.state_var.set("状态：已停止")
        self.cnt_var.set(f"本轮：{total} 题　对 {corr}　错 {wr}")
        self.last_var.set(last[:120])
        self.after(1000, self.refresh)


if __name__ == "__main__":
    os.makedirs(os.path.join(BASE, "log"), exist_ok=True)
    auto_start = "--autostart" in sys.argv
    if not _is_admin():
        # 没管理员权限时自动申请 UAC 提权（否则模拟点击会被系统拦截），并退出当前实例
        if _elevate():
            sys.exit(0)
    Panel(auto_start=auto_start).mainloop()