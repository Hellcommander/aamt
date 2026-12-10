"""How close is a generated sound to a source clip? Independent audit metrics.

Written for the "never ship a raw or lightly edited pack sound" rule (Noise
Alchemy EULA: no redistributing raw or slightly modified sound effects). The
generator's own copy_corr only looks at the waveform against the blended
reference mix; this module compares against each raw clip, two ways:

  wave   Pearson correlation of the mono waveforms, best over every time offset
         (the shorter clip slides along the longer one, so a trimmed or padded
         copy still scores high). Catches copies, gain changes, trims, fades,
         added noise.
  spec   Pearson correlation of log-band spectrograms with each frame's mean
         removed (spectral shape over time, loudness envelope removed), best
         over time offset, a band shift of up to +-3 bands (about +-3 semitones)
         and a time stretch of 0.8x-1.25x, forwards and reversed. Catches edits
         that keep the sound but scramble the waveform: EQ, reverb, phase
         changes, pitch or speed changes, reversal.

Both are 0..1 (1 = the same signal). Thresholds come from calibration (see
ArcaneConduit/tools/check_audio_unique.py --calibrate), not from this module.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.signal import fftconvolve, resample_poly, stft

SR = 16000
N_FFT = 1024
HOP = 160                       # 10 ms
BANDS = 96
FMIN, FMAX = 50.0, 7800.0       # ~7.3 octaves -> ~13 bands per octave
FLOOR_DB = 80.0                 # spectrogram floor below the clip's peak
TRIM_DB = 50.0                  # leading/trailing silence below peak is cut
BAND_SHIFTS = range(-3, 4)
STRETCHES = (0.8, 0.9, 1.0, 1.11, 1.25)
MIN_SECONDS = 0.10              # shorter clips are not compared (too little signal)
ENERGY_FLOOR = 0.05             # window must hold this share of the query's energy


@dataclass
class Score:
    wave: float
    spec: float
    shift: int = 0              # bands
    stretch: float = 1.0
    reversed: bool = False


def to_mono(x: np.ndarray, sr: int) -> np.ndarray:
    """float mono at SR, leading/trailing silence trimmed."""
    y = np.asarray(x, dtype=np.float64)
    if y.ndim > 1:
        y = y.mean(axis=1) if y.shape[1] <= 8 else y.mean(axis=0)
    if sr != SR and y.size:
        g = np.gcd(int(sr), SR)
        y = resample_poly(y, SR // g, int(sr) // g)
    return _trim(y)


def _trim(y: np.ndarray) -> np.ndarray:
    if y.size == 0:
        return y
    frame = 160
    n = y.size // frame
    if n < 2:
        return y
    rms = np.sqrt((y[: n * frame].reshape(n, frame) ** 2).mean(axis=1) + 1e-20)
    db = 20 * np.log10(rms / (rms.max() + 1e-20) + 1e-20)
    keep = np.nonzero(db > -TRIM_DB)[0]
    if keep.size == 0:
        return y[:0]
    return y[keep[0] * frame : (keep[-1] + 1) * frame]


def _sliding_pearson_1d(query: np.ndarray, signal: np.ndarray) -> float:
    """Best |Pearson| of `query` against every same-length window of `signal`."""
    q = query - query.mean()
    qn = np.linalg.norm(q)
    if qn < 1e-12:
        return 0.0
    m = q.size
    num = fftconvolve(signal, q[::-1], mode="valid")
    c1 = np.concatenate(([0.0], np.cumsum(signal)))
    c2 = np.concatenate(([0.0], np.cumsum(signal * signal)))
    s1 = c1[m:] - c1[:-m]
    s2 = c2[m:] - c2[:-m]
    var = np.maximum(s2 - s1 * s1 / m, 0.0)
    ok = var > ENERGY_FLOOR * (qn * qn)
    if not ok.any():
        return 0.0
    r = np.abs(num[ok]) / (qn * np.sqrt(var[ok]))
    return float(min(1.0, r.max()))


def wave_score(a: np.ndarray, b: np.ndarray) -> float:
    """a, b: outputs of to_mono."""
    if min(a.size, b.size) < MIN_SECONDS * SR:
        return 0.0
    short, long_ = (a, b) if a.size <= b.size else (b, a)
    return _sliding_pearson_1d(short, long_)


_BAND_MAP: np.ndarray | None = None


def _band_map() -> np.ndarray:
    """(BANDS, N_FFT//2+1) triangular weights on a log-frequency axis."""
    global _BAND_MAP
    if _BAND_MAP is None:
        freqs = np.fft.rfftfreq(N_FFT, 1.0 / SR)
        edges = np.geomspace(FMIN, FMAX, BANDS + 2)
        w = np.zeros((BANDS, freqs.size))
        for i in range(BANDS):
            lo, mid, hi = edges[i], edges[i + 1], edges[i + 2]
            up = (freqs - lo) / (mid - lo)
            down = (hi - freqs) / (hi - mid)
            w[i] = np.clip(np.minimum(up, down), 0.0, None)
            if w[i].sum() == 0.0:  # narrow low bands: nearest bin
                w[i, np.argmin(np.abs(freqs - mid))] = 1.0
        _BAND_MAP = w
    return _BAND_MAP


def spectrogram(y: np.ndarray) -> np.ndarray:
    """(BANDS, frames) dB, floored, each frame's mean removed (shape, not loudness)."""
    if y.size < N_FFT:
        y = np.pad(y, (0, N_FFT - y.size))
    _, _, z = stft(y, fs=SR, nperseg=N_FFT, noverlap=N_FFT - HOP, boundary=None, padded=False)
    power = np.abs(z) ** 2
    bands = _band_map() @ power
    db = 10 * np.log10(bands + 1e-12)
    db = np.maximum(db, db.max() - FLOOR_DB)
    return db - db.mean(axis=0, keepdims=True)


def _stretch(spec: np.ndarray, factor: float) -> np.ndarray:
    if factor == 1.0:
        return spec
    n = spec.shape[1]
    m = max(2, int(round(n * factor)))
    src = np.linspace(0, n - 1, m)
    lo = np.floor(src).astype(int)
    hi = np.minimum(lo + 1, n - 1)
    t = src - lo
    return spec[:, lo] * (1 - t) + spec[:, hi] * t


def _sliding_pearson_2d(query: np.ndarray, signal: np.ndarray) -> float:
    """Best Pearson of `query` (bands x m) against every m-frame window of `signal`."""
    m = query.shape[1]
    if signal.shape[1] < m or m < 2:
        return 0.0
    q = query - query.mean()
    qn = np.linalg.norm(q)
    if qn < 1e-9:
        return 0.0
    num = np.zeros(signal.shape[1] - m + 1)
    for b in range(q.shape[0]):
        num += fftconvolve(signal[b], q[b, ::-1], mode="valid")
    col1 = signal.sum(axis=0)
    col2 = (signal * signal).sum(axis=0)
    c1 = np.concatenate(([0.0], np.cumsum(col1)))
    c2 = np.concatenate(([0.0], np.cumsum(col2)))
    n = q.size
    s1 = c1[m:] - c1[:-m]
    s2 = c2[m:] - c2[:-m]
    var = np.maximum(s2 - s1 * s1 / n, 0.0)
    ok = var > ENERGY_FLOOR * (qn * qn)
    if not ok.any():
        return 0.0
    r = num[ok] / (qn * np.sqrt(var[ok]))
    return float(min(1.0, max(0.0, r.max())))


def spec_score(a: np.ndarray, b: np.ndarray) -> tuple[float, int, float, bool]:
    """(score, band shift, stretch, reversed). a, b: outputs of to_mono."""
    if min(a.size, b.size) < MIN_SECONDS * SR:
        return 0.0, 0, 1.0, False
    sa, sb = spectrogram(a), spectrogram(b)
    best = (0.0, 0, 1.0, False)
    for rev in (False, True):
        qa = sa[:, ::-1] if rev else sa
        for stretch in STRETCHES:
            q = _stretch(qa, stretch)
            # The shorter one slides along the longer one.
            short, long_ = (q, sb) if q.shape[1] <= sb.shape[1] else (sb, q)
            flip = short is sb
            for shift in BAND_SHIFTS:
                k = -shift if flip else shift
                if k >= 0:
                    qs, ls = short[: BANDS - k], long_[k:]
                else:
                    qs, ls = short[-k:], long_[: BANDS + k]
                r = _sliding_pearson_2d(qs, ls)
                if r > best[0]:
                    best = (r, shift, stretch, rev)
    return best


def compare(a: np.ndarray, a_sr: int, b: np.ndarray, b_sr: int) -> Score:
    """Raw audio in, Score out (a = generated, b = source)."""
    ma, mb = to_mono(a, a_sr), to_mono(b, b_sr)
    return compare_mono(ma, mb)


def compare_mono(ma: np.ndarray, mb: np.ndarray) -> Score:
    w = wave_score(ma, mb)
    s, shift, stretch, rev = spec_score(ma, mb)
    return Score(wave=w, spec=s, shift=shift, stretch=stretch, reversed=rev)
