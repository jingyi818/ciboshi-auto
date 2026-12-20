"""WASAPI 进程级 loopback 录音：只抓某一个进程（默认 AndrowsVm.exe）的系统输出。

原理：mmdevapi!ActivateAudioInterfaceAsync + AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK，
再用 IAudioClient(AUDCLNT_STREAMFLAGS_LOOPBACK) 拉取 PCM。
"""
import ctypes
import ctypes.wintypes as wt
import threading
import time

import comtypes
from comtypes import COMMETHOD, COMObject, GUID, HRESULT, IUnknown

WINFUNCTYPE = ctypes.WINFUNCTYPE
ole32 = ctypes.windll.ole32
mmdevapi = ctypes.windll.mmdevapi

CLSID_MMDeviceEnumerator = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
IID_IMMDeviceEnumerator = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
IID_IAudioClient = GUID("{1CB9AD4C-DBFA-4c32-B178-C2F568A703B2}")
IID_IAudioCaptureClient = GUID("{C8ADBD64-E71E-48a0-A4DE-185C395CD317}")
IID_IActivateAudioInterfaceAsyncOperation = GUID("{72A22D78-CDE4-431D-B8CC-843A71199B6D}")
IID_IActivateAudioInterfaceCompletionHandler = GUID("{41D949AB-994A-4582-80C6-F0F6372B5F7C}")
IID_IAgileObject = GUID("{94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90}")

AUDCLNT_SHAREMODE_SHARED = 0
AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
AUDCLNT_BUFFERFLAGS_SILENT = 0x2

AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK = 1
PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE = 0


class AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS(ctypes.Structure):
    _fields_ = [("TargetProcessId", ctypes.c_uint32),
                ("ProcessLoopbackMode", ctypes.c_int)]


class AUDIOCLIENT_ACTIVATION_PARAMS(ctypes.Structure):
    _fields_ = [("ActivationType", ctypes.c_int),
                ("ProcessLoopbackParams", AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS)]


class PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort),
                ("r1", ctypes.c_ushort),
                ("r2", ctypes.c_ushort),
                ("r3", ctypes.c_ushort),
                ("blobSize", ctypes.c_ulong),
                ("blobData", ctypes.c_void_p)]


class WAVEFORMATEX(ctypes.Structure):
    _fields_ = [("wFormatTag", ctypes.c_ushort),
                ("nChannels", ctypes.c_ushort),
                ("nSamplesPerSec", ctypes.c_uint32),
                ("nAvgBytesPerSec", ctypes.c_uint32),
                ("nBlockAlign", ctypes.c_ushort),
                ("wBitsPerSample", ctypes.c_ushort),
                ("cbSize", ctypes.c_ushort)]


class IActivateAudioInterfaceAsyncOperation(IUnknown):
    _iid_ = IID_IActivateAudioInterfaceAsyncOperation
    _methods_ = [
        COMMETHOD([], HRESULT, "GetActivateResult",
                  (["in"], ctypes.POINTER(ctypes.c_long), "activateResult"),
                  (["out"], ctypes.POINTER(ctypes.c_void_p), "activatedInterface")),
    ]


class IActivateAudioInterfaceCompletionHandler(IUnknown):
    _iid_ = IID_IActivateAudioInterfaceCompletionHandler
    _methods_ = [
        COMMETHOD([], HRESULT, "ActivateCompleted",
                  (["in"], ctypes.c_void_p, "activateOperation")),
    ]


class IAgileObject(IUnknown):
    _iid_ = IID_IAgileObject
    _methods_ = []


def _vt(ptr, index, restype, *argtypes):
    """取 COM 接口指针的第 index 个虚函数。ptr 可为 int 地址。"""
    addr = ptr if isinstance(ptr, int) else ctypes.cast(ptr, ctypes.c_void_p).value
    vtable = ctypes.cast(addr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    fn = WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtable[index])
    return lambda *a: fn(addr, *a)


def _release(addr):
    try:
        _vt(addr, 2, ctypes.c_ulong)()
    except Exception:
        pass


class _Handler(COMObject):
    _com_interfaces_ = [IActivateAudioInterfaceCompletionHandler, IAgileObject]

    def __init__(self):
        super().__init__()
        self.event = threading.Event()

    def ActivateCompleted(self, activateOperation):
        self.event.set()
        return 0


def _default_render_device_id():
    enumerator = ctypes.c_void_p()
    hr = ole32.CoCreateInstance(ctypes.byref(CLSID_MMDeviceEnumerator), None, 23,
                                ctypes.byref(IID_IMMDeviceEnumerator), ctypes.byref(enumerator))
    if hr != 0:
        raise OSError(f"CoCreateInstance failed: {hr:#x}")
    device = ctypes.c_void_p()
    # GetDefaultAudioEndpoint(eRender=0, eConsole=0, &device)
    hr = _vt(enumerator, 4, ctypes.c_long, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(0, 0, ctypes.byref(device))
    if hr != 0:
        _release(enumerator.value)
        raise OSError(f"GetDefaultAudioEndpoint failed: {hr:#x}")
    str_ptr = ctypes.c_void_p()
    # GetId(&str)
    hr = _vt(device, 5, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(ctypes.byref(str_ptr))
    dev_id = ctypes.wstring_at(str_ptr.value) if hr == 0 and str_ptr.value else None
    ole32.CoTaskMemFree(str_ptr)
    _release(device.value)
    _release(enumerator.value)
    if not dev_id:
        raise OSError("GetId failed")
    return dev_id


def _activate_async(dev_id, pid):
    # 进程级 loopback 必须传这个虚拟设备名（SDK 里的 VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK）
    dev_id = r"VAD\Process_Loopback"
    params = AUDIOCLIENT_ACTIVATION_PARAMS()
    params.ActivationType = AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK
    params.ProcessLoopbackParams.TargetProcessId = pid
    params.ProcessLoopbackParams.ProcessLoopbackMode = PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE
    pv = PROPVARIANT()
    pv.vt = 65  # VT_BLOB
    pv.blobSize = ctypes.sizeof(params)
    pv.blobData = ctypes.cast(ctypes.byref(params), ctypes.c_void_p).value

    handler = _Handler()
    handler_iface = handler.QueryInterface(IActivateAudioInterfaceCompletionHandler)

    proto = WINFUNCTYPE(ctypes.c_long, ctypes.c_wchar_p, ctypes.POINTER(GUID),
                        ctypes.POINTER(PROPVARIANT), ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
    fn = proto(("ActivateAudioInterfaceAsync", mmdevapi))
    op = ctypes.c_void_p()
    hr = fn(dev_id, ctypes.byref(IID_IAudioClient), ctypes.byref(pv),
            ctypes.cast(handler_iface, ctypes.c_void_p), ctypes.byref(op))
    if hr != 0:
        raise OSError(f"ActivateAudioInterfaceAsync failed: {hr:#x}")
    if not handler.event.wait(5.0):
        raise TimeoutError("ActivateCompleted 超时")
    hr_res = ctypes.c_long(0)
    unk = ctypes.c_void_p()
    hr = _vt(op.value, 3, ctypes.c_long, ctypes.POINTER(ctypes.c_long), ctypes.POINTER(ctypes.c_void_p))(
        ctypes.byref(hr_res), ctypes.byref(unk))
    _release(op.value)
    if hr != 0:
        raise OSError(f"GetActivateResult call failed: {hr:#x}")
    if hr_res.value != 0 or not unk.value:
        raise OSError(f"GetActivateResult hr={hr_res.value:#x}")
    # QI IAudioClient
    audio = ctypes.c_void_p()
    hr = _vt(unk.value, 0, ctypes.c_long, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))(
        ctypes.byref(IID_IAudioClient), ctypes.byref(audio))
    if hr != 0:
        raise OSError(f"QI IAudioClient failed: {hr:#x}")
    _release(unk.value)
    return audio.value


class ProcessLoopback:
    """一次激活，可反复 record()。"""

    def __init__(self, pid=None, name="AndrowsVm.exe"):
        self.pid = pid if pid is not None else find_pid(name)
        self.dev_id = _default_render_device_id()
        self.audio = None
        self.capture = None
        self.fmt = None
        self._open()

    def _open(self):
        audio = _activate_async(self.dev_id, self.pid)
        self.audio = audio
        # 进程级 loopback 的 IAudioClient 不支持 GetMixFormat（E_NOTIMPL），
        # 自己指定 44.1k / 16bit / 立体声 PCM，靠 AUTOCONVERTPCM 让系统转换
        fmt = WAVEFORMATEX()
        fmt.wFormatTag = 1  # WAVE_FORMAT_PCM
        fmt.nChannels = 2
        fmt.nSamplesPerSec = 44100
        fmt.wBitsPerSample = 16
        fmt.nBlockAlign = fmt.nChannels * fmt.wBitsPerSample // 8
        fmt.nAvgBytesPerSec = fmt.nSamplesPerSec * fmt.nBlockAlign
        fmt.cbSize = 0
        self.fmt = (fmt.wFormatTag, fmt.nChannels, fmt.nSamplesPerSec, fmt.wBitsPerSample,
                    fmt.nBlockAlign, fmt.nAvgBytesPerSec)
        flags = (AUDCLNT_STREAMFLAGS_LOOPBACK
                 | 0x80000000   # AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM
                 | 0x08000000)  # AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY
        hr = _vt(audio, 3, ctypes.c_long, ctypes.c_int, ctypes.c_uint32, ctypes.c_int64,
                 ctypes.c_int64, ctypes.c_void_p, ctypes.c_void_p)(
            AUDCLNT_SHAREMODE_SHARED, flags, 0, 0, ctypes.byref(fmt), None)
        if hr != 0:
            raise OSError(f"Initialize failed: {hr:#x}")
        cap = ctypes.c_void_p()
        hr = _vt(audio, 14, ctypes.c_long, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))(
            ctypes.byref(IID_IAudioCaptureClient), ctypes.byref(cap))
        if hr != 0:
            raise OSError(f"GetService IAudioCaptureClient failed: {hr:#x}")
        self.capture = cap.value
        hr = _vt(audio, 10, ctypes.c_long)()
        if hr != 0:
            raise OSError(f"Start failed: {hr:#x}")

    def record(self, seconds=3.0):
        """返回 mono float32 ndarray（按原生混音采样率）。"""
        import numpy as np
        tag, nch, sr, bits, align, avg = self.fmt
        block = align
        buf = bytearray()
        t0 = time.time()
        while time.time() - t0 < seconds + 0.15:
            nframes = ctypes.c_uint32(0)
            _vt(self.capture, 5, ctypes.c_long, ctypes.POINTER(ctypes.c_uint32))(ctypes.byref(nframes))
            if nframes.value == 0:
                time.sleep(0.005)
                continue
            pdata = ctypes.c_void_p()
            frames = ctypes.c_uint32(0)
            flags = ctypes.c_uint32(0)
            pos = ctypes.c_uint64(0)
            qpc = ctypes.c_uint64(0)
            hr = _vt(self.capture, 3, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p),
                     ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32),
                     ctypes.POINTER(ctypes.c_uint64), ctypes.POINTER(ctypes.c_uint64))(
                ctypes.byref(pdata), ctypes.byref(frames), ctypes.byref(flags),
                ctypes.byref(pos), ctypes.byref(qpc))
            if hr != 0:
                break
            nbytes = frames.value * block
            if flags.value & AUDCLNT_BUFFERFLAGS_SILENT:
                buf.extend(b"\x00" * nbytes)
            elif pdata.value:
                buf.extend(ctypes.string_at(pdata.value, nbytes))
            _vt(self.capture, 4, ctypes.c_long, ctypes.c_uint32)(frames.value)
        return self._to_mono(bytes(buf))

    def _to_mono(self, raw):
        import numpy as np
        tag, nch, sr, bits, align, avg = self.fmt
        if bits == 32:
            arr = np.frombuffer(raw, dtype=np.float32).reshape(-1, nch).mean(axis=1)
        elif bits == 16:
            arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32).reshape(-1, nch).mean(axis=1) / 32768.0
        else:
            raise ValueError(f"unsupported bits {bits}")
        return arr.astype(np.float32)

    def close(self):
        if self.capture:
            _release(self.capture)
            self.capture = None
        if self.audio:
            try:
                _vt(self.audio, 11, ctypes.c_long)()  # Stop
            except Exception:
                pass
            _release(self.audio)
            self.audio = None


def find_pid(name="AndrowsVm.exe"):
    import subprocess
    out = subprocess.check_output(["tasklist", "/FI", f"IMAGENAME eq {name}", "/FO", "CSV", "/NH"], text=True, errors="ignore")
    for line in out.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) >= 2 and parts[0].lower() == name.lower():
            return int(parts[1])
    raise ProcessLookupError(name)


if __name__ == "__main__":
    import sys
    import numpy as np

    pid = None
    secs = 3.0
    args = sys.argv[1:]
    if args:
        try:
            pid = int(args[0])
            if len(args) > 1:
                secs = float(args[1])
        except ValueError:
            secs = float(args[0])
    pl = ProcessLoopback(pid=pid)
    print("pid:", pl.pid, "fmt(tag,ch,sr,bits,align,avg):", pl.fmt)
    x = pl.record(secs)
    pl.close()
    fr = int(0.1 * pl.fmt[2])
    n = len(x) // fr
    rms = np.sqrt(np.mean(x[: n * fr].reshape(n, fr) ** 2, axis=1)) if n else np.array([0.0])
    print("frames:", len(x), "rms=%.6f peak=%.5f" % (np.sqrt(np.mean(x ** 2)) if len(x) else 0, np.max(np.abs(x)) if len(x) else 0))
    print("100ms rms:", " ".join("%.4f" % v for v in rms))