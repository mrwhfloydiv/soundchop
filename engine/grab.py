"""
ZigTube, living inside the SOUNDchop Engine.

probe(url)     -> what a YouTube link is (title, thumbnail, length, the video sizes on offer)
download(...)  -> the best video (up to 4K) and/or the best audio, saved into a folder named
                  after the video, exactly like the original ZigTube app did.

Why the old ZigTube.exe was stuck at 360p and squashed audio: it forced YouTube's "android"
player client (which only offers one pre-muxed 360p file) and asked for a single-file "best"
format. Real 1080p / 4K on YouTube only exists as separate video + audio streams that have
to be merged with FFmpeg, and the best audio is a separate Opus/AAC stream. This module uses
yt-dlp's default clients and merges streams, so you get everything YouTube actually offers.
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

MAX_MINUTES = 240
LADDER = [4320, 2160, 1440, 1080, 720, 480, 360, 240, 144]


def normalize_url(url: str) -> str:
    url = (url or '').strip()
    try:
        p = urlparse(url)
    except ValueError:
        return url
    host = p.netloc.lower()
    path = p.path or ''
    if host == 'youtu.be':
        vid = path.lstrip('/').split('/')[0]
        return f'https://www.youtube.com/watch?v={vid}' if vid else url
    if 'youtube.com' in host:
        if path.startswith('/shorts/') or path.startswith('/live/') or path.startswith('/embed/'):
            parts = path.split('/')
            if len(parts) > 2 and parts[2]:
                return f'https://www.youtube.com/watch?v={parts[2]}'
        if path.startswith('/watch'):
            vid = parse_qs(p.query).get('v', [''])[0]
            if vid:
                return f'https://www.youtube.com/watch?v={vid}'
    return url


def friendly_error(exc: Exception) -> str:
    msg = re.sub(r'\x1b\[[0-9;]*m', '', str(exc) or repr(exc))
    low = msg.lower()
    if 'sign in to confirm' in low or "confirm you're not a bot" in low or 'sign in' in low and 'age' in low:
        return 'YouTube wants a sign-in for this video (age limit or bot check). ZigTube only uses public access - try another video or a different link to the same one.'
    if 'private video' in low:
        return 'That video is private.'
    if 'video unavailable' in low or 'not available' in low:
        return 'That video is not available (removed, region-locked, or the link is wrong).'
    if 'unsupported url' in low or 'is not a valid url' in low:
        return 'That does not look like a YouTube link.'
    if 'ffmpeg' in low and ('not found' in low or 'not installed' in low):
        return 'FFmpeg is missing - it is needed to merge and convert. Install it and restart the engine.'
    return msg[:300]


def _base_opts() -> dict:
    return {
        'quiet': True, 'no_warnings': True, 'noprogress': True, 'noplaylist': True,
        'socket_timeout': 20, 'retries': 5, 'fragment_retries': 5, 'extractor_retries': 3,
        'concurrent_fragment_downloads': 4, 'geo_bypass': True, 'windowsfilenames': True,
    }


def probe(url: str) -> dict:
    """Read a link without downloading anything."""
    import yt_dlp
    url = normalize_url(url)
    with yt_dlp.YoutubeDL({**_base_opts(), 'skip_download': True}) as y:
        info = y.extract_info(url, download=False)
    if info.get('_type') == 'playlist':
        entries = [e for e in (info.get('entries') or []) if e]
        if not entries:
            raise RuntimeError('That playlist is empty.')
        info = entries[0]
    fmts = info.get('formats') or []
    heights = sorted({int(f['height']) for f in fmts if f.get('vcodec') not in (None, 'none') and f.get('height')}, reverse=True)
    heights = [h for h in LADDER if any(abs(x - h) <= h * 0.15 for x in heights)] or heights[:6]
    audio = [f for f in fmts if f.get('acodec') not in (None, 'none') and f.get('vcodec') in (None, 'none')]
    best_abr = max((f.get('abr') or f.get('tbr') or 0) for f in audio) if audio else 0
    fps = max((f.get('fps') or 0) for f in fmts if f.get('vcodec') not in (None, 'none')) if fmts else 0
    dur = info.get('duration') or 0
    if dur > MAX_MINUTES * 60:
        raise RuntimeError(f'That video is over {MAX_MINUTES // 60} hours - please pick something shorter.')
    return {
        'id': info.get('id'), 'title': info.get('title') or 'video',
        'uploader': info.get('uploader') or info.get('channel') or '',
        'duration': dur, 'thumbnail': info.get('thumbnail'),
        'url': info.get('webpage_url') or url,
        'heights': heights, 'fps': int(fps) if fps else None,
        'best_audio_kbps': int(round(best_abr)) if best_abr else None,
    }


def _run_step(yt_dlp, sanitize_filename, opts: dict, url: str, out_root, final_title: str, folder):
    """One yt-dlp download with the real output folder decided from the video title."""
    with yt_dlp.YoutubeDL(opts) as y:
        info = y.extract_info(url, download=False)
        if info.get('_type') == 'playlist':
            info = [e for e in (info.get('entries') or []) if e][0]
        final_title = final_title or info.get('title') or 'video'
        if folder is None:
            folder = Path(out_root) / (sanitize_filename(final_title).strip() or 'video')
            folder.mkdir(parents=True, exist_ok=True)
        y.params['outtmpl'] = {'default': str(folder / '%(title)s.%(ext)s')}
        y.params['outtmpl_na_placeholder'] = 'video'
        result = y.process_ie_result(info, download=True)
        got = []
        for rd in (result.get('requested_downloads') or []):
            fp = rd.get('filepath') or rd.get('_filename')
            if fp and Path(fp).exists():
                got.append(Path(fp).name)
        if not got:
            got = sorted(p.name for p in folder.iterdir() if p.is_file() and not p.name.endswith('.part'))
        return got, final_title, folder


def download(url: str, what: str, height: int | None, audio_fmt: str, out_root: Path, prog, title: str = '') -> dict:
    """what: 'video' | 'audio' | 'both'.  audio_fmt: 'mp3' | 'wav' | 'm4a' | 'orig'.
    prog(fraction, message).  Returns {'folder': str, 'files': [names], 'title': str}."""
    import yt_dlp
    from yt_dlp.utils import sanitize_filename
    url = normalize_url(url)
    steps = [s for s, on in (('video', what in ('video', 'both')), ('audio', what in ('audio', 'both'))) if on]
    if not steps:
        raise RuntimeError('Nothing to download - pick video, audio, or both.')
    span = 1.0 / len(steps)
    files: list[str] = []
    folder: Path | None = None
    final_title = title or ''
    for i, step in enumerate(steps):
        f0 = i * span
        last = [0.0]

        def hook(d, f0=f0, step=step):
            st = d.get('status')
            if st == 'downloading':
                tot = d.get('total_bytes') or d.get('total_bytes_estimate') or 0
                got = d.get('downloaded_bytes') or 0
                part = got / tot if tot else 0.0
                idict = d.get('info_dict') or {}
                if step == 'video' and '+' in (idict.get('format_id') or '') or step == 'video' and idict.get('acodec') in (None, 'none'):
                    # merged download: the video stream is the big part, the audio stream comes after
                    lo, hi = (0.0, 0.72) if idict.get('vcodec') not in (None, 'none') else (0.72, 0.88)
                else:
                    lo, hi = 0.0, 0.88
                frac = f0 + span * (lo + (hi - lo) * part)
                if frac > last[0]:
                    last[0] = frac
                    spd = d.get('_speed_str') or ''
                    prog(frac, f'Downloading {step}... {spd.strip()}'.rstrip())
            elif st == 'finished':
                last[0] = max(last[0], f0 + span * 0.88)
                prog(last[0], 'Merging...' if step == 'video' else 'Converting...')

        def pp_hook(d, f0=f0):
            if d.get('status') == 'started':
                prog(max(last[0], f0 + span * 0.9), 'Merging / converting with FFmpeg...')

        opts = {**_base_opts(), 'progress_hooks': [hook], 'postprocessor_hooks': [pp_hook], 'overwrites': True}
        if step == 'video':
            h = int(height) if height else 4320
            opts.update({
                'format': f'bestvideo[height<={h}]+bestaudio/best[height<={h}]/best',
                'format_sort': [f'res:{h}', 'fps', 'codec:avc:m4a', 'br'],   # H.264 + AAC when they exist (plays everywhere); VP9/AV1 for 4K
                'merge_output_format': 'mp4',
            })
        else:
            opts['format'] = 'bestaudio/best'
            if audio_fmt == 'mp3':
                opts['postprocessors'] = [{'key': 'FFmpegExtractAudio', 'preferredcodec': 'mp3', 'preferredquality': '320'}]
            elif audio_fmt == 'wav':
                opts['postprocessors'] = [{'key': 'FFmpegExtractAudio', 'preferredcodec': 'wav'}]
            elif audio_fmt == 'm4a':
                opts['postprocessors'] = [{'key': 'FFmpegExtractAudio', 'preferredcodec': 'm4a'}]
            else:
                opts['postprocessors'] = []   # keep exactly what YouTube sent (Opus in .webm or AAC in .m4a)
        # YouTube sometimes answers a stream URL with a one-off 403. Try again, then with the
        # other codec family (a different upstream client), before giving up.
        attempts = [dict(opts), dict(opts), dict(opts)]
        attempts[2]['format_sort'] = ['codec:avc:m4a'] if step == 'audio' else [f'res:{int(height) if height else 4320}', 'codec:vp9:opus', 'fps', 'br']
        last_exc: Exception | None = None
        for n, o in enumerate(attempts):
            try:
                got, final_title, folder = _run_step(yt_dlp, sanitize_filename, o, url, out_root, final_title, folder)
                files += [g for g in got if g not in files]
                last_exc = None
                break
            except Exception as e:  # noqa: BLE001
                last_exc = e
                if '403' not in str(e) and 'forbidden' not in str(e).lower() or n == len(attempts) - 1:
                    raise
                prog(f0, f'YouTube refused that stream once (403) - trying again ({n + 2}/{len(attempts)})...')
                time.sleep(2 + 2 * n)
        if last_exc:
            raise last_exc
        prog((i + 1) * span, f'{step.capitalize()} done')
    return {'folder': str(folder), 'files': files, 'title': final_title}
