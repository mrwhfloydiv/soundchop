"""
SOUNDchop Engine - the song X-ray pipeline.

One song in  ->  stems out (Demucs)  ->  ghost-free polish  ->  musical analysis:
tempo / beats / bars, key, chords per beat, the notes each stem is playing
(Spotify Basic Pitch) and which drum is hit when (kick / snare / hat / open hat / tom).

Everything lands in a job folder:
    mix.wav             the song, 44.1 kHz 16-bit
    stems/<name>.wav    vocals, drums, bass, guitar, piano, other
    analysis.json       everything the app draws
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import shutil
import threading
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import soundfile as sf

SR = 44100
STEM_ORDER = ['vocals', 'drums', 'bass', 'guitar', 'piano', 'other']
PITCHED = ['vocals', 'bass', 'guitar', 'piano', 'other']
NOTE_NAMES = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']
# frequency range Basic Pitch is allowed to report for each stem (Hz)
FREQ_RANGE = {
    'vocals': (70.0, 1400.0),
    'bass': (28.0, 400.0),
    'guitar': (70.0, 1600.0),
    'piano': (27.0, 4200.0),
    'other': (40.0, 3000.0),
}
PRESETS = {
    'quick': 'Quick - 4 stems (vocals, drums, bass, other)',
    'full': 'Full band - 6 stems (adds guitar + piano)',
    'best': 'Best - 6 stems, highest quality (slower)',
    'studio': 'Studio - RoFormer vocals, 6 stems and a drum kit split (slowest, cleanest)',
}
MODELS_DIR = Path(os.environ.get('SOUNDCHOP_MODELS') or Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'SOUNDchop' / 'models')
ROFORMER_VOCALS = 'model_bs_roformer_ep_317_sdr_12.9755.ckpt'   # BS-RoFormer, the strongest public vocal separator
DRUMSEP = 'MDX23C-DrumSep-aufr33-jarredou.ckpt'                 # splits a drum stem into kick / snare / toms / hh / ride / crash
DRUM_KIT = ['kick', 'snare', 'toms', 'hh', 'ride', 'crash']
# seconds of model time per second of song on an RTX 3060 - only used to animate the progress bar
EST_ROFORMER, EST_DRUMSEP = 0.55, 0.15
MAX_MINUTES = 15
PEAKS_PER_SEC = 50


def log(msg: str) -> None:
    print(time.strftime('%H:%M:%S'), msg, flush=True)


# ----------------------------------------------------------------- audio io
def decode_to_wav(src: Path, dst: Path) -> None:
    """Any audio/video file -> 44.1 kHz stereo 16-bit WAV, via FFmpeg."""
    ff = shutil.which('ffmpeg')
    if not ff:
        raise RuntimeError('FFmpeg is not installed - it is needed to read MP3 / M4A / video files.')
    r = subprocess.run(
        [ff, '-y', '-v', 'error', '-i', str(src), '-vn', '-ac', '2', '-ar', str(SR), '-c:a', 'pcm_s16le', str(dst)],
        capture_output=True, text=True)
    if r.returncode != 0 or not dst.exists():
        raise RuntimeError('Could not read that file as audio. ' + (r.stderr or '').strip()[:300])


def read_wav(path: Path) -> np.ndarray:
    """-> float32 array shaped (2, samples)."""
    data, sr = sf.read(str(path), dtype='float32', always_2d=True)
    if sr != SR:
        raise RuntimeError(f'unexpected sample rate {sr}')
    if data.shape[1] == 1:
        data = np.repeat(data, 2, axis=1)
    return np.ascontiguousarray(data.T)


def write_wav(path: Path, x: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), np.clip(x.T, -1.0, 1.0), SR, subtype='PCM_16')


def rms_db(x: np.ndarray) -> float:
    return float(20 * np.log10(np.sqrt(np.mean(x.astype(np.float64) ** 2)) + 1e-9))


def peaks(x: np.ndarray, pps: int = PEAKS_PER_SEC) -> list[int]:
    """Waveform outline for drawing: peak level per 1/pps second, 0..100."""
    mono = np.abs(x).max(axis=0) if x.ndim == 2 else np.abs(x)
    seg = SR // pps
    m = int(math.ceil(len(mono) / seg))
    pad = np.zeros(m * seg, dtype=np.float32)
    pad[:len(mono)] = mono
    p = pad.reshape(m, seg).max(axis=1)
    return [int(v) for v in np.clip(np.round(p * 100), 0, 100)]


# ---------------------------------------------------------------- separation
def run_demucs(mix: np.ndarray, model: str, device: str, shifts: int, prog, f0: float, f1: float, label: str):
    import torch
    from demucs.api import Separator

    def cb(info):
        if info.get('state') != 'end':
            return
        models = max(1, int(info.get('models', 1)))
        mi = int(info.get('model_idx_in_bag', 0))
        nsh = max(1, shifts)
        si = int(info.get('shift_idx', 0))
        L = max(1, int(info.get('audio_length', 1)))
        off = min(L, int(info.get('segment_offset', 0)))
        frac = (mi + (si + off / L) / nsh) / models
        prog(f0 + (f1 - f0) * frac, label)

    sep = Separator(model=model, device=device, shifts=shifts, overlap=0.25, progress=False, callback=cb)
    _, stems = sep.separate_tensor(torch.from_numpy(mix), SR)
    out = {k: np.ascontiguousarray(v.cpu().numpy().astype(np.float32)) for k, v in stems.items()}
    del sep, stems
    if device == 'cuda':
        torch.cuda.empty_cache()
    return out


def separate(mix: np.ndarray, preset: str, device: str, prog, f0: float, f1: float, tmp_dir: Path | None = None) -> dict[str, np.ndarray]:
    if preset == 'studio':
        # 1. RoFormer takes the vocals out of the full mix (cleanest vocal split available)
        span = f1 - f0
        r = run_separator(mix, ROFORMER_VOCALS, tmp_dir or Path('.'), prog, f0, f0 + span * 0.30,
                          'Isolating the vocals (RoFormer)...', EST_ROFORMER)
        vocals = r.get('vocals')
        inst = r.get('instrumental')
        if vocals is None:
            vocals = mix - inst if inst is not None else np.zeros_like(mix)
        if inst is None:
            inst = mix - vocals
        # 2. hi-fi Demucs on the instrumental: drums, bass, other (anything vocal-ish left goes back to vocals)
        s4 = run_demucs(inst, 'htdemucs_ft', device, 1, prog, f0 + span * 0.30, f0 + span * 0.80,
                        'Separating drums and bass (hi-fi)...')
        vocals = vocals + s4['vocals']
        # 3. split "other" into guitar / piano / other
        s6 = run_demucs(s4['other'], 'htdemucs_6s', device, 1, prog, f0 + span * 0.80, f1, 'Finding guitar and piano...')
        other = s6['other'] + s6['vocals'] + s6['drums'] + s6['bass']
        return {'vocals': vocals, 'drums': s4['drums'], 'bass': s4['bass'],
                'guitar': s6['guitar'], 'piano': s6['piano'], 'other': other}
    if preset == 'best':
        # hi-fi 4-stem model first, then split its "other" into guitar / piano / other
        s4 = run_demucs(mix, 'htdemucs_ft', device, 1, prog, f0, f0 + (f1 - f0) * 0.78, 'Separating vocals, drums and bass (hi-fi)...')
        s6 = run_demucs(s4['other'], 'htdemucs_6s', device, 1, prog, f0 + (f1 - f0) * 0.78, f1, 'Finding guitar and piano...')
        other = s6['other'] + s6['vocals'] + s6['drums'] + s6['bass']  # fold any leftovers back in
        return {'vocals': s4['vocals'], 'drums': s4['drums'], 'bass': s4['bass'],
                'guitar': s6['guitar'], 'piano': s6['piano'], 'other': other}
    model = 'htdemucs_6s' if preset == 'full' else 'htdemucs'
    st = run_demucs(mix, model, device, 1, prog, f0, f1, 'Separating the stems...')
    return {k: st[k] for k in STEM_ORDER if k in st}


class ProgressTicker:
    """audio-separator has no progress callback, so the bar advances on an estimate while it runs."""
    def __init__(self, prog, f0, f1, est_seconds, label):
        self.prog, self.f0, self.f1, self.est, self.label = prog, f0, f1, max(1.0, est_seconds), label
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        t0 = time.time()
        while not self._stop.wait(0.5):
            frac = min(0.95, (time.time() - t0) / self.est)
            self.prog(self.f0 + (self.f1 - self.f0) * frac, self.label)

    def __enter__(self):
        self.prog(self.f0, self.label)
        self._t.start()
        return self

    def __exit__(self, *a):
        self._stop.set()
        self._t.join(timeout=1)
        self.prog(self.f1, self.label)


def run_separator(wav: np.ndarray, model: str, tmp_dir: Path, prog, f0: float, f1: float, label: str,
                  est_per_sec: float) -> dict[str, np.ndarray]:
    """Run an audio-separator model (BS-RoFormer, MDX23C ...) on a (2, n) float32 array.
    Returns {stem_name: (2, n)} trimmed/padded to the input length."""
    from audio_separator.separator import Separator
    tmp_dir.mkdir(parents=True, exist_ok=True)
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    src = tmp_dir / f'sep_in_{abs(hash(model)) % 10_000}.wav'
    sf.write(str(src), wav.T, SR, subtype='FLOAT')
    n = wav.shape[1]
    first_time = not (MODELS_DIR / model).exists()
    # overlap 2 instead of the model's default 4: twice as fast on the GPU, no measurable difference on our tests
    sep = Separator(model_file_dir=str(MODELS_DIR), output_dir=str(tmp_dir), output_format='WAV', log_level=logging.WARNING,
                    mdxc_params={'segment_size': 256, 'override_model_segment_size': False, 'batch_size': 1, 'overlap': 2, 'pitch_shift': 0})
    if first_time:
        with ProgressTicker(prog, f0, f0 + (f1 - f0) * 0.3, 120, f'Downloading the {model.split("_")[0]} model (one time)...'):
            sep.load_model(model_filename=model)
        f0 = f0 + (f1 - f0) * 0.3
    else:
        sep.load_model(model_filename=model)
    with ProgressTicker(prog, f0, f1, est_per_sec * n / SR, label):
        outs = sep.separate(str(src))
    result: dict[str, np.ndarray] = {}
    for fn in outs:
        fp = Path(fn) if Path(fn).is_absolute() else tmp_dir / Path(fn).name
        m = re.search(r'_\(([^)]+)\)_', fp.name)
        stem = (m.group(1) if m else fp.stem).strip().lower()
        try:
            y = read_wav(fp)
        finally:
            try:
                fp.unlink()
            except OSError:
                pass
        if y.shape[1] >= n:
            y = y[:, :n]
        else:
            y = np.pad(y, ((0, 0), (0, n - y.shape[1])))
        result[stem] = np.ascontiguousarray(y.astype(np.float32))
    try:
        src.unlink()
    except OSError:
        pass
    del sep
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass
    return result


# -------------------------------------------------------------------- polish
def smoothstep(x, lo, hi):
    t = np.clip((x - lo) / max(1e-9, hi - lo), 0.0, 1.0)
    return t * t * (3 - 2 * t)


def wiener_polish(mix: np.ndarray, stems: dict[str, np.ndarray], prog, f0, f1, alpha: float = 1.3):
    """Re-derive every stem from the original mix with sharpened soft masks.

    Each time-frequency bin of the mix is handed to the stems in proportion to
    how loud they already are there (raised to `alpha`, so the dominant stem wins
    a bit more). This removes most ghosting and makes the stems add up to the
    mix exactly.
    """
    import torch
    names = list(stems)
    n = mix.shape[1]
    n_fft, hop = 4096, 1024
    win = torch.hann_window(n_fft)
    chunk, ov = SR * 40, SR // 2
    bounds, s0 = [], 0
    while True:
        s1 = min(n, s0 + chunk)
        if n - s1 < 2 * ov:
            s1 = n
        bounds.append((s0, s1))
        if s1 >= n:
            break
        s0 = s1 - ov
    out = {k: np.zeros_like(mix) for k in names}
    for ci, (s0, s1) in enumerate(bounds):
        L = s1 - s0
        w = np.ones(L, dtype=np.float32)
        if s0 > 0:
            w[:ov] = np.linspace(0, 1, ov, dtype=np.float32)
        if s1 < n:
            w[-ov:] = np.minimum(w[-ov:], np.linspace(1, 0, ov, dtype=np.float32))
        for ch in range(2):
            X = torch.stft(torch.from_numpy(mix[ch, s0:s1]), n_fft, hop, window=win, center=True, return_complex=True)
            P = torch.stack([
                torch.stft(torch.from_numpy(stems[k][ch, s0:s1]), n_fft, hop, window=win, center=True,
                           return_complex=True).abs().pow(2 * alpha)
                for k in names])
            denom = P.sum(0) + 1e-12
            for i, k in enumerate(names):
                y = torch.istft(X * (P[i] / denom), n_fft, hop, window=win, center=True, length=L).numpy()
                out[k][ch, s0:s1] += y * w
        prog(f0 + (f1 - f0) * (ci + 1) / len(bounds), 'Polishing the stems...')
    return out


def gate_stem(stem: np.ndarray, mix: np.ndarray, hop: int = 1024, win: int = 2048) -> np.ndarray:
    """Fade a stem to true silence wherever it is only a faint ghost of the mix."""
    n = stem.shape[1]
    nf = max(1, (n - win) // hop + 1)

    def frame_rms(x):
        m = (x[0].astype(np.float64) ** 2 + x[1].astype(np.float64) ** 2) * 0.5
        c = np.concatenate([[0.0], np.cumsum(m)])
        idx = np.arange(nf) * hop
        return np.sqrt((c[idx + win] - c[idx]) / win + 1e-14)

    rs, rm = frame_rms(stem), frame_rms(mix)
    g = smoothstep(rs / (rm + 1e-6), 0.010, 0.030)          # quieter than -30..-40 dB below the mix -> ghost
    g *= smoothstep(20 * np.log10(rs + 1e-9), -64.0, -52.0)  # and absolute floor
    held = np.empty_like(g)
    prev = 0.0
    for i in range(nf):                                       # fast attack, ~250 ms release so decays survive
        prev = max(g[i], prev * 0.92)
        held[i] = prev
    t = np.arange(nf) * hop + win // 2
    env = np.interp(np.arange(n), t, held).astype(np.float32)
    return stem * env


# ------------------------------------------------------------------ analysis
KS_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
KS_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])


def detect_key(chroma_mean: np.ndarray) -> dict:
    scores = []
    for r in range(12):
        for mode, prof in (('major', KS_MAJOR), ('minor', KS_MINOR)):
            c = np.corrcoef(np.roll(prof, r), chroma_mean)[0, 1]
            scores.append((float(c), r, mode))
    scores.sort(reverse=True)
    best, second = scores[0], scores[1]
    root, mode = NOTE_NAMES[best[1]], best[2]
    return {'root': root, 'mode': mode, 'name': f'{root} {mode}',
            'confidence': round(max(0.0, best[0] - second[0]), 3)}


def chords_per_beat(chroma_b: np.ndarray, bass_b: np.ndarray, energy_b: np.ndarray) -> list[str]:
    """chroma_b: (12, nbeats) beat-synchronous chroma of the harmonic stems."""
    names = []
    templates = []
    for r in range(12):
        for mode, third in (('', 4), ('m', 3)):
            tpl = np.zeros(12)
            tpl[r] = 1.0
            tpl[(r + third) % 12] = 1.0
            tpl[(r + 7) % 12] = 1.0
            templates.append((NOTE_NAMES[r] + mode, r, tpl))
    floor = np.percentile(energy_b, 90) * 0.04 if len(energy_b) else 0
    prev = None
    for b in range(chroma_b.shape[1]):
        c = chroma_b[:, b]
        if energy_b[b] <= floor or c.sum() < 1e-6:
            names.append('N')
            prev = None
            continue
        c = c / (c.max() + 1e-9)
        bass = bass_b[:, b] / (bass_b[:, b].max() + 1e-9)
        best, best_s = 'N', -1e9
        scores = {}
        for name, r, tpl in templates:
            s = float((c * tpl).sum() - 0.35 * (c * (1 - tpl)).sum() + 0.5 * bass[r])
            scores[name] = s
            if s > best_s:
                best, best_s = name, s
        if prev is not None and prev in scores and scores[prev] > best_s - 0.15:
            best = prev   # a little stickiness so chords don't flicker
        names.append(best)
        prev = best
    return names


def analyze_rhythm_and_harmony(mix: np.ndarray, stems: dict[str, np.ndarray], prog, f0, f1) -> dict:
    import librosa
    ASR = 22050
    hop = 512
    mono = librosa.resample(mix.mean(0), orig_sr=SR, target_sr=ASR)
    drums = librosa.resample(stems['drums'].mean(0), orig_sr=SR, target_sr=ASR)
    harm_names = [k for k in stems if k != 'drums']
    harm = librosa.resample(sum(stems[k] for k in harm_names).mean(0), orig_sr=SR, target_sr=ASR)
    chord_names = [k for k in harm_names if k != 'vocals'] or harm_names
    chord_src = librosa.resample(sum(stems[k] for k in chord_names).mean(0), orig_sr=SR, target_sr=ASR)
    bass_src = librosa.resample(stems['bass'].mean(0), orig_sr=SR, target_sr=ASR) if 'bass' in stems else chord_src
    duration = mix.shape[1] / SR
    prog(f0, 'Finding the beat...')

    # --- tempo + beats, tracked on the drums when the song has any
    src = drums if rms_db(drums) > rms_db(mono) - 30 else mono
    oenv = librosa.onset.onset_strength(y=src, sr=ASR, hop_length=hop, aggregate=np.median)
    t0 = float(np.atleast_1d(librosa.feature.tempo(onset_envelope=oenv, sr=ASR, hop_length=hop, start_bpm=110))[0] or 120)
    while t0 < 70:
        t0 *= 2
    while t0 > 180:
        t0 /= 2
    _, beats = librosa.beat.beat_track(onset_envelope=oenv, sr=ASR, hop_length=hop, bpm=t0, units='time', trim=False)
    beats = np.asarray(beats, dtype=float)
    if len(beats) < 8:
        beats = np.arange(0, duration, 60 / t0)
    bpm = float(60 / np.median(np.diff(beats))) if len(beats) > 2 else t0
    beat_frames = librosa.time_to_frames(beats, sr=ASR, hop_length=hop)

    prog(f0 + (f1 - f0) * 0.35, 'Working out the key and chords...')
    # --- chroma (key + chords)
    chroma = librosa.feature.chroma_cqt(y=harm, sr=ASR, hop_length=hop)
    chroma_c = librosa.feature.chroma_cqt(y=chord_src, sr=ASR, hop_length=hop)
    chroma_bass = librosa.feature.chroma_cqt(y=bass_src, sr=ASR, hop_length=hop, n_octaves=4)
    key = detect_key(chroma.mean(axis=1))
    chroma_b = librosa.util.sync(chroma_c, beat_frames, aggregate=np.mean)
    bass_b = librosa.util.sync(chroma_bass, beat_frames, aggregate=np.mean)
    rmsf = librosa.feature.rms(y=chord_src, hop_length=hop)[0]
    energy_b = librosa.util.sync(rmsf[None, :], beat_frames, aggregate=np.mean)[0]
    # sync() gives one extra segment before the first beat when it does not start at 0
    if chroma_b.shape[1] == len(beats) + 1:
        chroma_b, bass_b, energy_b = chroma_b[:, 1:], bass_b[:, 1:], energy_b[1:]
    nb = min(len(beats), chroma_b.shape[1], bass_b.shape[1], len(energy_b))
    chords = chords_per_beat(chroma_b[:, :nb], bass_b[:, :nb], energy_b[:nb])

    # --- downbeats: which of the 4 beat phases has the strongest kicks + chord changes
    prog(f0 + (f1 - f0) * 0.8, 'Counting the bars...')
    S = np.abs(librosa.stft(drums, n_fft=2048, hop_length=hop))
    freqs = librosa.fft_frequencies(sr=ASR, n_fft=2048)
    low = S[(freqs >= 30) & (freqs < 120)].sum(axis=0)
    low = low / (np.percentile(low, 98) + 1e-9)
    kick_at = np.array([low[max(0, f - 2):f + 3].max() if f < len(low) else 0.0 for f in beat_frames])
    chg = np.zeros(nb)
    for i in range(1, nb):
        chg[i] = np.linalg.norm(chroma_b[:, i] - chroma_b[:, i - 1])
    chg = chg / (chg.max() + 1e-9)
    kick_at = kick_at[:nb]
    best_p, best_s = 0, -1.0
    for p in range(4):
        s = float(kick_at[p::4].mean() + 0.8 * chg[p::4].mean()) if nb > p else 0.0
        if s > best_s:
            best_p, best_s = p, s
    bars = beats[best_p::4]
    # if the song starts before the first found downbeat, count one earlier bar so nothing is lost
    if len(beats) > 4:
        step = float(np.median(np.diff(beats))) * 4
        if bars[0] - step >= -0.05:
            bars = np.concatenate([[max(0.0, bars[0] - step)], bars])
    return {
        'bpm': round(bpm, 1),
        'beats': [round(float(b), 3) for b in beats],
        'bars': [round(float(b), 3) for b in bars],
        'downbeat_phase': int(best_p),
        'key': key,
        'chords': [{'t': round(float(beats[i]), 3), 'name': chords[i]} for i in range(nb)],
    }


def drum_hits(drums: np.ndarray) -> dict[str, list]:
    """Which drum is hit when.

    Three bands are watched for sudden jumps: low thump (kick), body (snare / tom)
    and shimmer (hats / cymbals). A jump only counts as a hit when it is both a
    clear rise (>= 8 dB over the moment before) and loud for that band (within
    ~18 dB of the band's loudest hits) - that keeps rumble and ghosts out.
    """
    import librosa
    lanes: dict[str, list] = {k: [] for k in ('kick', 'snare', 'hat', 'openhat', 'tom')}
    y = drums.mean(0)
    if rms_db(y) < -55:
        return lanes
    hop, n_fft = 256, 2048
    S = np.abs(librosa.stft(y, n_fft=n_fft, hop_length=hop))
    P = S ** 2
    freqs = librosa.fft_frequencies(sr=SR, n_fft=n_fft)
    Sdb = librosa.amplitude_to_db(S, ref=np.max)
    fps = SR / hop
    nF = S.shape[1]

    def band(lo, hi):
        return (freqs >= lo) & (freqs < hi)

    def level_db(lo, hi):
        return 10 * np.log10(P[band(lo, hi)].sum(0) + 1e-12)

    L_lo, L_body, L_noise, L_hi = level_db(30, 120), level_db(150, 900), level_db(2000, 6000), level_db(8000, 16000)
    floor = np.percentile(10 * np.log10(P.sum(0) + 1e-12), 95) - 40  # absolute: nothing 40 dB under the loudest drums counts

    def candidates(lo, hi, L, delta, min_rise, min_level):
        e = librosa.onset.onset_strength(S=Sdb[band(lo, hi)], sr=SR, hop_length=hop, center=False, aggregate=np.mean)
        pos = e[e > 0]
        if not len(pos):
            return []
        e = e / (np.percentile(pos, 98) + 1e-9)
        frames = librosa.onset.onset_detect(onset_envelope=e, sr=SR, hop_length=hop, units='frames', backtrack=False,
                                            normalize=False, pre_max=3, post_max=3, pre_avg=10, post_avg=10,
                                            delta=delta, wait=6)
        ref = np.percentile(L, 95)
        out = []
        for f in frames:
            f = int(f)
            after = L[f:min(nF, f + 4)].max()
            before = np.median(L[max(0, f - 10):max(1, f - 1)])
            if after - before >= min_rise and after - ref >= min_level and after >= floor:
                out.append((f, float(min(1.0, e[f])), float(after)))
        return out

    def near(frames, f, tol):
        return len(frames) > 0 and np.min(np.abs(frames - f)) <= tol

    def add(lane, f, v):
        lanes[lane].append([round(f / fps, 3), round(v, 2)])

    kicks = candidates(30, 120, L_lo, 0.15, 8, -18)
    kick_frames = np.array([f for f, _, _ in kicks], dtype=int)
    for f, v, _ in kicks:
        add('kick', f, v)

    body_ref = np.percentile(L_body, 95)
    snare_frames = []
    for f, v, after in candidates(150, 900, L_body, 0.15, 8, -18):
        seg = slice(f, min(nF, f + 5))
        noise_ratio = 10 ** ((L_noise[seg].max() - L_body[seg].max()) / 10)
        if noise_ratio >= 0.3:            # snares crack: lots of 2-6 kHz noise on top of the body
            add('snare', f, v)
            snare_frames.append(f)
        else:                             # a pure thump: the kick's own body, or a tom
            if near(kick_frames, f, 7) or after - body_ref < -6 or after - np.median(L_body[max(0, f - 10):max(1, f - 1)]) < 14:
                continue
            add('tom', f, v)
    snare_frames = np.array(snare_frames, dtype=int)

    for f, v, _ in candidates(7000, 16000, L_hi, 0.12, 8, -15):
        seg = slice(f, min(nF, f + 4))
        if near(snare_frames, f, 3) and 10 ** ((L_hi[seg].max() - L_noise[seg].max()) / 10) < 0.6:
            continue                      # just the snare's own sizzle
        peak = L_hi[seg].max()
        k = f + 1
        while k < nF and L_hi[k] > peak - 10 and k - f < int(0.6 * fps):
            k += 1
        add('openhat' if (k - f) / fps * 1000 > 140 else 'hat', f, v)
    for k in lanes:
        lanes[k].sort()
    return lanes


def transcribe_notes(path: Path, name: str) -> list[list]:
    from basic_pitch import ICASSP_2022_MODEL_PATH
    from basic_pitch.inference import predict
    fmin, fmax = FREQ_RANGE.get(name, (None, None))
    _, _, events = predict(str(path), ICASSP_2022_MODEL_PATH, onset_threshold=0.5, frame_threshold=0.3,
                           minimum_note_length=70, minimum_frequency=fmin, maximum_frequency=fmax,
                           melodia_trick=True)
    notes = []
    for ev in events:
        s, e, p, a = ev[0], ev[1], int(ev[2]), float(ev[3])
        if a < 0.12 or e - s < 0.04:
            continue
        notes.append([round(float(s), 3), round(float(e), 3), p, round(a, 3)])
    notes.sort()
    return notes[:6000]


# ------------------------------------------------------------------ pipeline
def process_job(job_dir: Path, src: Path, preset: str, polish: bool, progress, title: str = '') -> dict:
    """progress(fraction 0..1, message) is called as work happens. Returns the analysis dict."""
    import torch
    job_dir = Path(job_dir)
    prog = lambda f, m: progress(max(0.0, min(1.0, f)), m)
    t_start = time.time()
    prog(0.01, 'Reading the song...')
    mix_path = job_dir / 'mix.wav'
    decode_to_wav(src, mix_path)
    mix = read_wav(mix_path)
    duration = mix.shape[1] / SR
    if duration > MAX_MINUTES * 60:
        raise RuntimeError(f'That song is over {MAX_MINUTES} minutes - please try a shorter one.')
    if duration < 2:
        raise RuntimeError('That file is too short to be a song.')
    device = 'cuda' if torch.cuda.is_available() else 'cpu'
    log(f'{title or src.name}: {duration:.0f}s, preset={preset}, polish={polish}, device={device}')

    stems = separate(mix, preset, device, prog, 0.03, 0.60, job_dir / 'tmp')
    log(f'separated in {time.time() - t_start:.0f}s')
    if polish:
        stems = wiener_polish(mix, stems, prog, 0.60, 0.67)
        stems = {k: gate_stem(v, mix) for k, v in stems.items()}
        log(f'polished ({time.time() - t_start:.0f}s)')
    prog(0.68, 'Saving the stems...')
    stem_dir = job_dir / 'stems'
    if stem_dir.exists():
        shutil.rmtree(stem_dir)
    for k, v in stems.items():
        write_wav(stem_dir / f'{k}.wav', v)
    kit: dict[str, np.ndarray] = {}
    if preset == 'studio' and rms_db(stems['drums']) > -50:
        try:
            raw = run_separator(stems['drums'], DRUMSEP, job_dir / 'tmp', prog, 0.69, 0.78,
                                'Splitting the drum kit (kick, snare, hats...)...', EST_DRUMSEP)
            for k in DRUM_KIT:
                if k in raw:
                    kit[k] = raw[k]
                    write_wav(stem_dir / f'kit_{k}.wav', raw[k])
            log(f'drum kit split ({time.time() - t_start:.0f}s): ' + ', '.join(f'{k} {rms_db(v):.0f}dB' for k, v in kit.items()))
        except Exception as e:  # the kit is a bonus; never sink the job over it
            log(f'drum kit split failed: {e!r}')
            kit = {}
    shutil.rmtree(job_dir / 'tmp', ignore_errors=True)

    info = {'version': 1, 'title': title or src.stem, 'duration': round(duration, 3), 'sr': SR,
            'preset': preset, 'polish': bool(polish), 'device': device,
            'peaks_per_sec': PEAKS_PER_SEC, 'mix_peaks': peaks(mix), 'stems': {}}
    for k in STEM_ORDER:
        if k not in stems:
            continue
        lvl = rms_db(stems[k])
        info['stems'][k] = {'file': f'stems/{k}.wav', 'rms_db': round(lvl, 1), 'active': lvl > -50,
                            'peaks': peaks(stems[k]), 'notes': None, 'hits': None}
    info['drumkit'] = {k: {'file': f'stems/kit_{k}.wav', 'rms_db': round(rms_db(v), 1), 'active': rms_db(v) > -50, 'peaks': peaks(v)}
                       for k, v in kit.items()} or None

    info.update(analyze_rhythm_and_harmony(mix, stems, prog, 0.78, 0.84))
    log(f"rhythm/harmony done ({time.time() - t_start:.0f}s): {info['bpm']} bpm, {info['key']['name']}")

    prog(0.85, 'Listening to the drums...')
    info['stems']['drums']['hits'] = drum_hits(stems['drums'])
    prog(0.87, 'Reading the notes...')
    todo = [k for k in PITCHED if k in stems and info['stems'][k]['active']]
    done = 0
    with ThreadPoolExecutor(max_workers=3) as ex:
        futs = {ex.submit(transcribe_notes, stem_dir / f'{k}.wav', k): k for k in todo}
        for fut in futs:
            k = futs[fut]
            try:
                info['stems'][k]['notes'] = fut.result()
            except Exception as e:  # a failed transcription should not sink the whole job
                log(f'notes for {k} failed: {e!r}')
                info['stems'][k]['notes'] = []
            done += 1
            prog(0.87 + 0.12 * done / max(1, len(todo)), f'Reading the notes... ({k})')
    for k in PITCHED:
        if k in info['stems'] and info['stems'][k]['notes'] is None:
            info['stems'][k]['notes'] = []
    info['seconds_taken'] = round(time.time() - t_start, 1)
    (job_dir / 'analysis.json').write_text(json.dumps(info), encoding='utf-8')
    prog(1.0, 'Done!')
    log(f'done in {info["seconds_taken"]}s')
    return info


if __name__ == '__main__':
    import argparse
    ap = argparse.ArgumentParser(description='SOUNDchop Engine - split a song into stems + notes')
    ap.add_argument('song')
    ap.add_argument('-o', '--out', default=None)
    ap.add_argument('-p', '--preset', default='best', choices=list(PRESETS))
    ap.add_argument('--no-polish', action='store_true')
    a = ap.parse_args()
    src = Path(a.song)
    out = Path(a.out or (src.parent / (src.stem + '_stems')))
    out.mkdir(parents=True, exist_ok=True)
    last = [-1]

    def show(f, m):
        pct = int(f * 100)
        if pct != last[0]:
            last[0] = pct
            print(f'\r{pct:3d}%  {m:<50}', end='', flush=True)

    res = process_job(out, src, a.preset, not a.no_polish, show, src.stem)
    print()
    print(json.dumps({k: v for k, v in res.items() if k not in ('mix_peaks', 'stems', 'beats', 'chords')}, indent=1))
    for k, v in res['stems'].items():
        extra = f"{len(v['notes'])} notes" if v['notes'] is not None else 'hits: ' + ', '.join(f'{l}={len(h)}' for l, h in v['hits'].items())
        print(f"  {k:7s} {v['rms_db']:6.1f} dB  {extra}")
    print('  chords:', ' '.join(c['name'] for c in res['chords'][:32]))
