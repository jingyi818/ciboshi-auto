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
    def __init__(self):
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

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self):
        if self.running():
            return
        flags = 0
        try:
            self.proc = subprocess.Popen([WORKER_PY, WORKER, "5000"], cwd=BASE)
        except Exception as e:
            self.last_var.set(f"启动失败：{e}")
            return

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
    Panel().mainloop()