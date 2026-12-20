"""声学特征与 DTW 匹配：用于单词发音指纹。"""
import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

SR = 16000
N_MELS = 40
N_FFT = 400          # 25ms @16k
HOP = 160            # 10ms
PRE_EMPH = 0.97


def load_audio(path, sr=SR):
    x, orig_sr = sf.read(path, dtype="float32", always_2d=True)
    x = x.mean(axis=1)
    if orig_sr != sr:
        g = np.gcd(int(orig_sr), int(sr))
        x = resample_poly(x, sr // g, orig_sr // g).astype(np.float32)
    return x


def trim_silence(x, sr=SR, rel_db=10.0, pad=0.06):
    """按帧能量裁掉首尾静音：阈值取底噪（10 分位）之上 rel_db。"""
    if x.size == 0:
        return x
    frame = int(0.02 * sr)
    n = len(x) // frame
    if n == 0:
        return x
    rms = np.sqrt(np.mean(x[: n * frame].reshape(n, frame) ** 2, axis=1) + 1e-12)
    db = 20 * np.log10(rms + 1e-12)
    noise = float(np.percentile(db, 10))
    peak = float(db.max())
    thr = min(noise + rel_db, peak - 6.0)
    idx = np.where(db > thr)[0]
    if idx.size == 0:
        return x
    s = max(0, idx[0] * frame - int(pad * sr))
    e = min(len(x), (idx[-1] + 1) * frame + int(pad * sr))
    return x[s:e]


def _mel_fb(sr=SR, n_fft=N_FFT, n_mels=N_MELS):
    def hz2mel(f):
        return 2595 * np.log10(1 + f / 700.0)

    def mel2hz(m):
        return 700 * (10 ** (m / 2595.0) - 1)

    lo, hi = hz2mel(20), hz2mel(sr / 2)
    pts = mel2hz(np.linspace(lo, hi, n_mels + 2))
    bins = np.floor((n_fft + 1) * pts / sr).astype(int)
    fb = np.zeros((n_mels, n_fft // 2 + 1), dtype=np.float32)
    for m in range(1, n_mels + 1):
        l, c, r = bins[m - 1], bins[m], bins[m + 1]
        c = max(c, l + 1)
        r = max(r, c + 1)
        fb[m - 1, l:c] = np.linspace(0, 1, c - l, endpoint=False)
        fb[m - 1, c:r] = np.linspace(1, 0, r - c, endpoint=False)
    return fb


FB = _mel_fb()


def logmel(x, sr=SR):
    """40 维 log-mel，逐句做均值方差归一化（CMVN）。"""
    if x.size < N_FFT:
        x = np.pad(x, (0, N_FFT - x.size))
    x = np.append(x[0], x[1:] - PRE_EMPH * x[:-1])
    n = 1 + (len(x) - N_FFT) // HOP
    if n < 1:
        return np.zeros((1, N_MELS), dtype=np.float32)
    idx = np.arange(N_FFT)[None, :] + HOP * np.arange(n)[:, None]
    frames = x[idx] * np.hamming(N_FFT)[None, :]
    spec = np.abs(np.fft.rfft(frames, N_FFT)) ** 2
    mel = spec @ FB.T
    logmel = np.log(mel + 1e-8)
    mu = logmel.mean(axis=0, keepdims=True)
    sd = logmel.std(axis=0, keepdims=True) + 1e-6
    return ((logmel - mu) / sd).astype(np.float32)


def dtw_distance(a, b):
    """归一化 DTW 距离（余弦代价），返回 per-step 平均距离。"""
    if a.shape[0] == 0 or b.shape[0] == 0:
        return 1e9
    an = a / (np.linalg.norm(a, axis=1, keepdims=True) + 1e-8)
    bn = b / (np.linalg.norm(b, axis=1, keepdims=True) + 1e-8)
    # 余弦距离矩阵
    d = 1.0 - an @ bn.T
    n, m = d.shape
    acc = np.full((n + 1, m + 1), np.inf, dtype=np.float64)
    acc[0, 0] = 0.0
    for i in range(1, n + 1):
        di = d[i - 1]
        ai = acc[i]
        ap = acc[i - 1]
        for j in range(1, m + 1):
            ai[j] = di[j - 1] + min(ap[j], ai[j - 1], ap[j - 1])
    return float(acc[n, m] / (n + m))


def embed(path=None, samples=None, sr=SR):
    x = load_audio(path, sr) if samples is None else samples
    x = trim_silence(x, sr)
    return logmel(x, sr), x