"""ciboshi-auto 一键启动器（打包成 ciboshi-auto.exe，傻瓜式双击即可）

双击 ciboshi-auto.exe 之后自动完成：
  1. 不是管理员 → 自动弹 UAC 申请提权（权限不够模拟点击会被系统拦截）
  2. 在本机找 Python：
       - 「依赖 Python」：装了 rapidocr / numpy / ... 的解释器（跑自动答题用）
       - 「界面 Python」：Tk 界面库能用的解释器（跑控制面板窗口用）
     两者通常是同一个 Python；找不到装着依赖的 → 自动执行 pip install -r requirements.txt（弹黑窗口显示进度）
  3. 启动控制面板 panel.py --autostart → 面板出现 1.5 秒后自动点「开始 / 继续」

要求：ciboshi-auto.exe 放在解压出来的 ciboshi-auto 文件夹里（和 panel.py、auto_runner.py 同目录）。

开发自测：设环境变量 CIBOSHI_SKIP_ELEVATE=1 可跳过 UAC 提权（正常使用不要设）。
"""
import ctypes
import glob
import os
import re
import shutil
import subprocess
import sys
import time

DEPS_CODE = "import rapidocr_onnxruntime, numpy, PIL, mss, scipy, soundfile, wordfreq, comtypes"
TK_CODE = "import tkinter; tkinter.Tk().destroy()"
CREATE_NEW_CONSOLE = 0x00000010

_DBG = os.path.join(os.environ.get("TEMP", "."), "ciboshi_launcher.log")


def dbg(m):
    try:
        with open(_DBG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%H:%M:%S ") + str(m) + "\n")
    except Exception:
        pass


def base_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


BASE = base_dir()


def msgbox(text, title="ciboshi-auto"):
    try:
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x40)
    except Exception:
        pass


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return True


def elevate():
    """通过 UAC 以管理员身份重新启动自己。"""
    if getattr(sys, "frozen", False):
        exe, params = sys.executable, " ".join(sys.argv[1:])
    else:
        exe = sys.executable
        params = " ".join(f'"{a}"' for a in [os.path.abspath(__file__)] + sys.argv[1:])
    try:
        r = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, BASE, 1)
        return r > 32
    except Exception:
        return False


def python_candidates():
    """枚举本机所有 Python 解释器（去重）。"""
    cands = []

    def add(p):
        if p and p.strip():
            cands.append(p.strip())

    for name in ("python.exe", "pythonw.exe"):
        try:
            r = subprocess.run(["where", name], capture_output=True, text=True, timeout=20)
            for line in (r.stdout or "").splitlines():
                add(line)
        except Exception:
            pass
    for pyname in ("py.exe", "py"):
        pw = shutil.which(pyname)
        if pw:
            try:
                r = subprocess.run([pw, "-0p"], capture_output=True, text=True, timeout=20)
                for line in (r.stdout or "").splitlines():
                    m = re.search(r"([A-Za-z]:\\.*?python\.exe)\s*$", line.strip())
                    if m:
                        add(m.group(1))
            except Exception:
                pass
            break
    for pat in (os.path.expandvars(r"%LOCALAPPDATA%\Programs\Python\Python3*\python.exe"),
                os.path.expandvars(r"%ProgramFiles%\Python3*\python.exe"),
                os.path.expandvars(r"%USERPROFILE%\anaconda3\python.exe"),
                os.path.expandvars(r"%USERPROFILE%\miniconda3\python.exe"),
                r"C:\Python3*\python.exe"):
        cands.extend(glob.glob(pat))

    out, seen = [], set()
    for c in cands:
        if "windowsapps" in c.lower():      # 微软商店的占位符，排除
            continue
        try:
            k = os.path.normcase(os.path.abspath(c))
        except Exception:
            continue
        if k not in seen and os.path.exists(c):
            seen.add(k)
            out.append(c)
    return out


def _run_ok(py, code, timeout=180):
    try:
        r = subprocess.run([py, "-c", code], capture_output=True, timeout=timeout)
        return r.returncode == 0
    except Exception:
        return False


def has_deps(py):
    return _run_ok(py, DEPS_CODE)


def has_tk(py):
    return _run_ok(py, TK_CODE, timeout=60)


def as_windowless(py):
    """python.exe → 同目录的 pythonw.exe（启动面板不弹黑窗口）"""
    if os.path.basename(py).lower() == "python.exe":
        w = os.path.join(os.path.dirname(py), "pythonw.exe")
        if os.path.exists(w):
            return w
    return py


def main():
    dbg(f"start base={BASE} frozen={getattr(sys, 'frozen', False)} admin={is_admin()}")
    # 1) 提权（CIBOSHI_SKIP_ELEVATE=1 仅用于开发时免 UAC 自测）
    if os.environ.get("CIBOSHI_SKIP_ELEVATE") != "1" and not is_admin():
        if elevate():
            return 0
        msgbox("需要管理员权限：请在弹出的 UAC 窗口点「是」后重试。")
        return 1

    panel = os.path.join(BASE, "panel.py")
    req = os.path.join(BASE, "requirements.txt")
    if not os.path.exists(panel):
        msgbox("没找到 panel.py。\n\n请把 ciboshi-auto.exe 放进解压出来的 ciboshi-auto 文件夹里"
               "（和 panel.py、auto_runner.py 同一个目录），再双击运行。\n\n当前目录：\n" + BASE)
        return 1

    # 2) 找 Python：谁能跑依赖、谁能跑 Tk 界面
    cands = python_candidates()
    dbg(f"cands={cands}")
    infos = []
    for py in cands:
        d = has_deps(py)
        t = has_tk(py)
        infos.append((py, d, t))
        dbg(f"  {py}: deps={d} tk={t}")

    deps_py = next((py for py, d, t in infos if d), None)
    tk_py = next((py for py, d, t in infos if t), None)

    # 2b) 没有任何 Python 装了依赖 → 用有 Tk 的 Python 自动装
    if deps_py is None:
        py = tk_py or (cands[0] if cands else None)
        if py is None:
            msgbox("没有检测到 Python。\n\n请先安装 Python 3.10 或更高版本（python.org），"
                   "安装时勾选「Add python.exe to PATH」，装好后重新双击本 exe。")
            return 1
        if not os.path.exists(req):
            msgbox("没找到 requirements.txt，无法自动安装依赖。\n请确认 exe 和 panel.py 在同一目录。")
            return 1
        dbg(f"pip install via {py}")
        rc = subprocess.run([py, "-m", "pip", "install", "-r", req], cwd=BASE,
                            creationflags=CREATE_NEW_CONSOLE).returncode
        if rc == 0 and has_deps(py):
            deps_py = py
        else:
            msgbox("依赖安装失败。\n\n请在命令行手动执行：\n    python -m pip install -r requirements.txt\n"
                   "然后重新双击本 exe。")
            return 1

    # 3) 选跑面板的 Python：优先「依赖 + Tk 都有」的；没有就用能用 Tk 的
    both = [py for py, d, t in infos if d and t]
    if both:
        panel_py = both[0]
    elif tk_py:
        panel_py = tk_py
    else:
        msgbox("找到了装了依赖的 Python，但没有找到带图形界面（Tk）的 Python，控制面板开不了。\n\n"
               "请安装官方 Python（python.org，自带 Tk），或直接用命令行运行：\n    python auto_runner.py")
        return 1

    # 4) 启动控制面板（--autostart：面板出来自动点「开始」）
    try:
        dbg(f"launch panel with {as_windowless(panel_py)} {panel} --autostart (deps_py={deps_py})")
        pp = subprocess.Popen([as_windowless(panel_py), panel, "--autostart"], cwd=BASE)
        dbg(f"panel pid {pp.pid}")
    except Exception as e:
        dbg(f"ERR {e}")
        msgbox(f"启动 panel.py 失败：{e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())