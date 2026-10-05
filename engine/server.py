"""
SOUNDchop Engine - the local helper that grabs songs from YouTube (ZigTube), splits songs
into stems and reads their notes.

Start it with START ENGINE.bat (Windows) or:  python engine/server.py
It serves the SOUNDchop app itself at http://localhost:4173 and, on your home
network, at http://<this PC's address>:4173 for the iPad.

Nothing leaves this computer. Split songs live in %LOCALAPPDATA%\\SOUNDchop\\jobs
(override with SOUNDCHOP_DATA); YouTube grabs land in Desktop\\ZigTube\\<title>
(override with SOUNDCHOP_GRAB_DIR).
"""
from __future__ import annotations

import ctypes
import io
import json
import os
import queue
import re
import shutil
import socket
import sys
import threading
import time
import traceback
import uuid
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from flask import Flask, Response, abort, jsonify, request, send_file, send_from_directory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent                       # the folder with index.html
sys.path.insert(0, str(HERE))
DATA = Path(os.environ.get('SOUNDCHOP_DATA') or Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'SOUNDchop')
JOBS = DATA / 'jobs'
GRABS = DATA / 'grabs'
JOBS.mkdir(parents=True, exist_ok=True)
GRABS.mkdir(parents=True, exist_ok=True)
PORT = int(os.environ.get('SOUNDCHOP_PORT', '4173'))
HOST = os.environ.get('SOUNDCHOP_HOST', '0.0.0.0')
VERSION = '1.1'
AUDIO_EXTS = ('.mp3', '.wav', '.m4a', '.webm', '.opus', '.ogg', '.flac', '.aac')
VIDEO_EXTS = ('.mp4', '.mkv', '.mov')


def desktop_dir() -> Path:
    try:
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x0010, None, 0, buf) == 0 and buf.value:
            return Path(buf.value)
    except Exception:
        pass
    return Path.home() / 'Desktop'


GRAB_OUT = Path(os.environ.get('SOUNDCHOP_GRAB_DIR') or desktop_dir() / 'ZigTube')

app = Flask(__name__, static_folder=None)
app.config['MAX_CONTENT_LENGTH'] = 300 * 1024 * 1024

jobs: dict[str, dict] = {}
grabs: dict[str, dict] = {}
jobs_lock = threading.Lock()
work = queue.Queue()
grab_work = queue.Queue()
engine_info = {'device': 'starting', 'gpu': None, 'ready': False, 'error': None}
current_job = {'id': None}
current_grab = {'id': None}


# ------------------------------------------------------------------ helpers
def lan_ips() -> list[str]:
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('10.255.255.255', 1))
        ips.append(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if not ip.startswith('127.') and ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    return ips


JOB_KEYS = ('id', 'title', 'state', 'stage', 'progress', 'message', 'error', 'created', 'preset', 'polish',
            'duration', 'source', 'bpm', 'key')
GRAB_KEYS = ('id', 'title', 'url', 'what', 'height', 'audio', 'state', 'progress', 'message', 'error', 'created',
             'folder', 'files', 'thumbnail', 'duration')


def public(job: dict) -> dict:
    return {k: job.get(k) for k in JOB_KEYS}


def public_grab(g: dict) -> dict:
    out = {k: g.get(k) for k in GRAB_KEYS}
    files = []
    for name in g.get('files') or []:
        p = Path(g.get('folder') or '') / name
        files.append({'name': name, 'size': p.stat().st_size if p.exists() else 0,
                      'url': f"/api/grab/{g['id']}/files/{name}"})
    out['files'] = files
    return out


def save_json(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding='utf-8')
    except Exception:
        pass


def set_state(job: dict, state: str, progress: float | None = None, message: str | None = None, stage: str | None = None) -> None:
    job['state'] = state
    if progress is not None:
        job['progress'] = round(float(progress), 4)
    if message is not None:
        job['message'] = message
    if stage is not None:
        job['stage'] = stage
    job['updated'] = time.time()


def load_existing() -> None:
    for d in sorted(JOBS.iterdir()) if JOBS.exists() else []:
        jf = d / 'job.json'
        if not jf.exists():
            continue
        try:
            j = json.loads(jf.read_text(encoding='utf-8'))
        except Exception:
            continue
        if j.get('state') == 'done' and (d / 'analysis.json').exists():
            if j.get('bpm') is None:   # splits made before tempo/key were kept on the record
                try:
                    a = json.loads((d / 'analysis.json').read_text(encoding='utf-8'))
                    j['bpm'] = a.get('bpm')
                    j['key'] = (a.get('key') or {}).get('name')
                except Exception:
                    pass
            jobs[j['id']] = j
        else:
            shutil.rmtree(d, ignore_errors=True)   # half-finished from a previous run
    for d in sorted(GRABS.iterdir()) if GRABS.exists() else []:
        gf = d / 'grab.json'
        if not gf.exists():
            continue
        try:
            g = json.loads(gf.read_text(encoding='utf-8'))
        except Exception:
            continue
        if g.get('state') == 'done' and g.get('folder') and Path(g['folder']).exists():
            g['files'] = [n for n in g.get('files') or [] if (Path(g['folder']) / n).exists()]
            grabs[g['id']] = g
        else:
            shutil.rmtree(d, ignore_errors=True)


def safe_name(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', ' ', name or '').strip()
    return (name[:120] or 'song')


def new_id() -> str:
    return time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:6]


# ------------------------------------------------------------ stems worker
def worker() -> None:
    try:
        import torch
        engine_info['device'] = 'cuda' if torch.cuda.is_available() else 'cpu'
        engine_info['gpu'] = torch.cuda.get_device_name(0) if torch.cuda.is_available() else None
        import pipeline  # noqa: F401  (imports demucs lazily)
        engine_info['ready'] = True
        print(f"engine ready: {engine_info['gpu'] or 'CPU only (this will be slower)'}", flush=True)
    except Exception as e:
        engine_info['error'] = f'{e!r}'
        engine_info['ready'] = False
        print('ENGINE FAILED TO LOAD:', repr(e), flush=True)
        traceback.print_exc()
        return
    import grab as grabmod
    import pipeline
    while True:
        jid = work.get()
        job = jobs.get(jid)
        if not job:
            continue
        job_dir = JOBS / jid
        current_job['id'] = jid
        try:
            set_state(job, 'running', 0.0, 'Starting...', 'start')
            src = job_dir / job['src'] if job.get('src') else None
            if job.get('url'):
                set_state(job, 'running', 0.0, 'Fetching from YouTube...', 'download')
                res = grabmod.download(job['url'], 'audio', None, 'orig', job_dir,
                                       lambda f, m: set_state(job, 'running', 0.03 * f, 'Fetching from YouTube...'))
                src = Path(res['folder']) / res['files'][0]
                job['title'] = safe_name(res['title'])
                save_json(job_dir / 'job.json', public(job))

            def prog(frac, msg):
                set_state(job, 'running', 0.03 + 0.97 * frac, msg, 'process')

            info = pipeline.process_job(job_dir, src, job['preset'], job['polish'], prog, job['title'])
            job['duration'] = info['duration']
            job['bpm'] = info.get('bpm')
            job['key'] = (info.get('key') or {}).get('name')
            set_state(job, 'done', 1.0, 'Done!', 'done')
        except Exception as e:
            traceback.print_exc()
            job['error'] = grabmod.friendly_error(e)
            set_state(job, 'error', 0.0, job['error'], 'error')
        finally:
            current_job['id'] = None
            save_json(job_dir / 'job.json', public(job))


# ------------------------------------------------------------- grab worker
def grab_worker() -> None:
    import grab as grabmod
    while True:
        gid = grab_work.get()
        g = grabs.get(gid)
        if not g:
            continue
        current_grab['id'] = gid
        try:
            set_state(g, 'running', 0.0, 'Connecting to YouTube...')
            res = grabmod.download(g['url'], g['what'], g.get('height'), g.get('audio') or 'mp3', GRAB_OUT,
                                   lambda f, m: set_state(g, 'running', f, m), g.get('title') or '')
            g['folder'] = res['folder']
            g['files'] = res['files']
            g['title'] = safe_name(res['title'])
            set_state(g, 'done', 1.0, 'Done!')
        except Exception as e:
            traceback.print_exc()
            g['error'] = grabmod.friendly_error(e)
            set_state(g, 'error', 0.0, g['error'])
        finally:
            current_grab['id'] = None
            save_json(GRABS / gid / 'grab.json', {k: g.get(k) for k in GRAB_KEYS})


# ---------------------------------------------------------------------- api
@app.after_request
def cors(resp):
    if request.path.startswith('/api/'):
        resp.headers['Access-Control-Allow-Origin'] = '*'
        resp.headers['Access-Control-Allow-Methods'] = 'GET, POST, DELETE, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        resp.headers['Cache-Control'] = 'no-store'
    return resp


@app.route('/api/<path:_any>', methods=['OPTIONS'])
def preflight(_any):
    return Response(status=204)


@app.get('/api/health')
def health():
    from pipeline import PRESETS
    return jsonify(ok=True, engine='SOUNDchop Engine', version=VERSION, ready=engine_info['ready'],
                   device=engine_info['device'], gpu=engine_info['gpu'], error=engine_info['error'],
                   busy=current_job['id'] is not None, queued=work.qsize(), presets=PRESETS,
                   grab_busy=current_grab['id'] is not None, grab_dir=str(GRAB_OUT),
                   urls=[f'http://{ip}:{PORT}' for ip in lan_ips()])


# ---- stems jobs
@app.get('/api/jobs')
def list_jobs():
    with jobs_lock:
        items = sorted(jobs.values(), key=lambda j: j.get('created', 0), reverse=True)
        return jsonify([public(j) for j in items])


@app.post('/api/jobs')
def create_job():
    from pipeline import PRESETS
    if not engine_info['ready']:
        return jsonify(error=engine_info['error'] or 'The engine is still warming up - try again in a moment.'), 503
    preset = request.form.get('preset', 'best')
    if preset not in PRESETS:
        preset = 'best'
    polish = request.form.get('polish', '1') not in ('0', 'false', 'no', '')
    url = (request.form.get('url') or '').strip()
    grab_id = (request.form.get('grab_id') or '').strip()
    f = request.files.get('file')
    if not url and not f and not grab_id:
        return jsonify(error='Send a file, a YouTube link, or a grab id.'), 400
    jid = new_id()
    job_dir = JOBS / jid
    job_dir.mkdir(parents=True)
    job = {'id': jid, 'state': 'queued', 'stage': 'queued', 'progress': 0.0, 'message': 'Waiting in line...',
           'created': time.time(), 'preset': preset, 'polish': polish, 'error': None, 'duration': None}
    if f:
        ext = Path(f.filename or '').suffix.lower()[:8] or '.bin'
        if not re.fullmatch(r'\.[a-z0-9]+', ext):
            ext = '.bin'
        job['src'] = 'source' + ext
        job['title'] = safe_name(request.form.get('title') or Path(f.filename or 'song').stem)
        job['source'] = 'file'
        f.save(job_dir / job['src'])
    elif grab_id:
        g = grabs.get(grab_id)
        names = (g or {}).get('files') or []
        pick = next((n for n in names if n.lower().endswith(AUDIO_EXTS)), None) or \
               next((n for n in names if n.lower().endswith(VIDEO_EXTS)), None)
        if not g or not pick or not (Path(g['folder']) / pick).exists():
            shutil.rmtree(job_dir, ignore_errors=True)
            return jsonify(error='That grab has no audio or video file to split.'), 400
        job['src'] = 'source' + Path(pick).suffix.lower()
        shutil.copyfile(Path(g['folder']) / pick, job_dir / job['src'])
        job['title'] = safe_name(request.form.get('title') or g.get('title') or Path(pick).stem)
        job['source'] = 'youtube'
    else:
        if not re.match(r'^https?://', url):
            shutil.rmtree(job_dir, ignore_errors=True)
            return jsonify(error='That does not look like a link.'), 400
        job['url'] = url
        job['title'] = safe_name(request.form.get('title') or 'YouTube song')
        job['source'] = 'youtube'
    with jobs_lock:
        jobs[jid] = job
    save_json(job_dir / 'job.json', public(job))
    work.put(jid)
    return jsonify(public(job)), 202


def get_job(jid: str) -> dict:
    if not re.fullmatch(r'[0-9A-Za-z\-]+', jid or ''):
        abort(404)
    job = jobs.get(jid)
    if not job:
        abort(404)
    return job


@app.get('/api/jobs/<jid>')
def job_status(jid):
    return jsonify(public(get_job(jid)))


@app.delete('/api/jobs/<jid>')
def delete_job(jid):
    job = get_job(jid)
    if job.get('state') in ('running',):
        return jsonify(error='That one is still being worked on.'), 409
    with jobs_lock:
        jobs.pop(jid, None)
    shutil.rmtree(JOBS / jid, ignore_errors=True)
    return jsonify(ok=True)


@app.get('/api/jobs/<jid>/analysis')
def job_analysis(jid):
    get_job(jid)
    p = JOBS / jid / 'analysis.json'
    if not p.exists():
        abort(404)
    return send_file(p, mimetype='application/json', conditional=True)


def stretch_to_cache(jid: str, name: str, start: float, end: float, target: float, shift: float):
    """Cut [start, end) seconds of a stem, stretch it to exactly `target` seconds with the pitch kept
    (Rubber Band R3 via pedalboard), transpose by `shift` semitones, and cache the result on disk.
    Returns the cached file path. Cheap when the file already exists."""
    import numpy as np
    import soundfile as sf
    p = JOBS / jid / ('mix.wav' if name == 'mix' else f'stems/{name}.wav')
    with sf.SoundFile(str(p)) as fh:
        sr = fh.samplerate
        a = min(int(max(0.0, start) * sr), fh.frames)
        b = int(min(fh.frames, end * sr))
        target = max(0.5, min(120.0, target))
        shift = max(-24.0, min(24.0, shift))
        cache_dir = JOBS / jid / 'cache'
        cache_dir.mkdir(exist_ok=True)
        cp = cache_dir / f'{name}_{a}_{b}_{int(round(target * 1000))}_{int(round(shift * 100))}.wav'
        if cp.exists():
            return cp
        fh.seek(a)
        x = fh.read(max(0, b - a), dtype='float32', always_2d=True).T
    n_out = int(round(target * sr))
    factor = (x.shape[1] / sr) / target if x.shape[1] else 1.0
    if x.shape[1] == 0 or float(np.abs(x).max()) < 1e-4:
        y = np.zeros((x.shape[0] or 2, n_out), dtype=np.float32)          # silence: nothing to stretch
    elif abs(factor - 1.0) < 0.002 and abs(shift) < 0.01:
        y = x                                                            # already the right length
    else:
        from pedalboard import time_stretch
        t0 = time.time()
        y = time_stretch(np.ascontiguousarray(x), sr, stretch_factor=factor, pitch_shift_in_semitones=shift,
                         high_quality=True, transient_mode='crisp' if name == 'drums' else 'mixed')
        print(f'stretch {name} x{factor:.3f} shift {shift:+.1f}: {x.shape[1] / sr:.1f}s -> {target:.2f}s in {time.time() - t0:.2f}s', flush=True)
    if y.shape[1] >= n_out:
        y = y[:, :n_out]
    else:
        y = np.pad(y, ((0, 0), (0, n_out - y.shape[1])))
    tmp = cache_dir / (cp.stem + '.' + uuid.uuid4().hex[:6] + '.tmp')
    sf.write(str(tmp), np.clip(y.T, -1.0, 1.0), sr, format='WAV', subtype='PCM_16')
    try:
        tmp.replace(cp)
    except Exception:
        return tmp
    return cp


@app.get('/api/jobs/<jid>/audio/<name>.wav')
def job_audio(jid, name):
    """Whole stem, or a cut of it: ?start=S&end=S (16-bit WAV).

    Add &len=SECONDS to time-stretch the cut to exactly that length with the pitch kept, and
    &shift=SEMITONES to transpose it. Stretched cuts are cached next to the job.
    """
    get_job(jid)
    if not re.fullmatch(r'[a-z_]+', name):
        abort(404)
    p = JOBS / jid / ('mix.wav' if name == 'mix' else f'stems/{name}.wav')
    if not p.exists():
        abort(404)
    start = request.args.get('start', type=float)
    end = request.args.get('end', type=float)
    target = request.args.get('len', type=float)
    shift = request.args.get('shift', type=float) or 0.0
    if start is None and end is None and not target and not shift:
        return send_file(p, mimetype='audio/wav', conditional=True, download_name=f'{name}.wav')
    import soundfile as sf
    if target or shift:
        with sf.SoundFile(str(p)) as fh:
            frames, sr = fh.frames, fh.samplerate
        end_s = end if end is not None else frames / sr
        cp = stretch_to_cache(jid, name, start or 0.0, end_s, target or (end_s - (start or 0.0)), shift)
        return wav_response(cp.read_bytes(), name)
    with sf.SoundFile(str(p)) as fh:
        sr = fh.samplerate
        a = min(int(max(0.0, start or 0.0) * sr), fh.frames)
        b = int(min(fh.frames, (end if end is not None else fh.frames / sr) * sr))
        fh.seek(a)
        data = fh.read(max(0, b - a), dtype='int16', always_2d=True)
    buf = io.BytesIO()
    sf.write(buf, data, sr, format='WAV', subtype='PCM_16')
    return wav_response(buf.getvalue(), name)


def wav_response(data: bytes, name: str) -> Response:
    resp = Response(data, mimetype='audio/wav')
    resp.headers['Content-Length'] = str(len(data))
    resp.headers['Content-Disposition'] = f'inline; filename="{name}.wav"'
    return resp


prewarm_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix='prewarm')
prewarm_inflight: set = set()


def _prewarm_one(jid, name, start, end, target, shift, key):
    try:
        stretch_to_cache(jid, name, start, end, target, shift)
    except Exception as e:
        print('prewarm failed:', name, repr(e), flush=True)
    finally:
        prewarm_inflight.discard(key)


@app.post('/api/jobs/<jid>/prewarm')
def job_prewarm(jid):
    """Stretch every window of the song at the current tempo/key in the background, so jumping
    anywhere in a layered song is instant. Body: {stems: [...], windows: [{start, end, len, shift}]}."""
    get_job(jid)
    body = request.get_json(silent=True) or {}
    stems = [n for n in (body.get('stems') or []) if re.fullmatch(r'[a-z_]+', str(n)) and (JOBS / jid / 'stems' / f'{n}.wav').exists()]
    queued = 0
    for w in (body.get('windows') or [])[:400]:
        try:
            start, end, target, shift = float(w['start']), float(w['end']), float(w['len']), float(w.get('shift') or 0.0)
        except (KeyError, TypeError, ValueError):
            continue
        for name in stems:
            key = f'{jid}/{name}/{start:.3f}/{end:.3f}/{target:.4f}/{shift:.2f}'
            if key in prewarm_inflight:
                continue
            prewarm_inflight.add(key)
            prewarm_pool.submit(_prewarm_one, jid, name, start, end, target, shift, key)
            queued += 1
    return jsonify(queued=queued, inflight=len(prewarm_inflight))


# ---- ZigTube grabs
@app.get('/api/grab/probe')
def grab_probe():
    import grab as grabmod
    url = (request.args.get('url') or '').strip()
    if not re.match(r'^https?://', url):
        return jsonify(error='That does not look like a link.'), 400
    try:
        return jsonify(grabmod.probe(url))
    except Exception as e:
        return jsonify(error=grabmod.friendly_error(e)), 400


@app.get('/api/grab')
def list_grabs():
    items = sorted(grabs.values(), key=lambda g: g.get('created', 0), reverse=True)
    return jsonify([public_grab(g) for g in items[:50]])


@app.post('/api/grab')
def create_grab():
    url = (request.form.get('url') or '').strip()
    if not re.match(r'^https?://', url):
        return jsonify(error='That does not look like a link.'), 400
    what = request.form.get('what', 'both')
    if what not in ('video', 'audio', 'both'):
        what = 'both'
    height = request.form.get('height', type=int)
    audio = request.form.get('audio', 'mp3')
    if audio not in ('mp3', 'wav', 'm4a', 'orig'):
        audio = 'mp3'
    gid = new_id()
    (GRABS / gid).mkdir(parents=True)
    g = {'id': gid, 'url': url, 'what': what, 'height': height, 'audio': audio, 'state': 'queued',
         'progress': 0.0, 'message': 'Waiting in line...', 'error': None, 'created': time.time(),
         'title': safe_name(request.form.get('title') or ''), 'thumbnail': request.form.get('thumbnail') or None,
         'duration': request.form.get('duration', type=float), 'folder': None, 'files': []}
    grabs[gid] = g
    save_json(GRABS / gid / 'grab.json', {k: g.get(k) for k in GRAB_KEYS})
    grab_work.put(gid)
    return jsonify(public_grab(g)), 202


def get_grab(gid: str) -> dict:
    if not re.fullmatch(r'[0-9A-Za-z\-]+', gid or ''):
        abort(404)
    g = grabs.get(gid)
    if not g:
        abort(404)
    return g


@app.get('/api/grab/<gid>')
def grab_status(gid):
    return jsonify(public_grab(get_grab(gid)))


@app.delete('/api/grab/<gid>')
def grab_delete(gid):
    """Forgets the grab in the engine's list; the files on the Desktop are left alone."""
    g = get_grab(gid)
    if g.get('state') == 'running':
        return jsonify(error='That one is still downloading.'), 409
    grabs.pop(gid, None)
    shutil.rmtree(GRABS / gid, ignore_errors=True)
    return jsonify(ok=True)


@app.get('/api/grab/<gid>/files/<path:name>')
def grab_file(gid, name):
    g = get_grab(gid)
    if name not in (g.get('files') or []) or not g.get('folder'):
        abort(404)
    p = Path(g['folder']) / name
    if not p.exists():
        abort(404)
    return send_file(p, conditional=True, as_attachment=True, download_name=name)


@app.post('/api/grab/<gid>/open')
def grab_open(gid):
    g = get_grab(gid)
    folder = g.get('folder')
    if not folder or not Path(folder).exists():
        return jsonify(error='That folder is gone.'), 404
    try:
        os.startfile(folder)  # type: ignore[attr-defined]
    except Exception as e:
        return jsonify(error=str(e)), 500
    return jsonify(ok=True)


# ---------------------------------------------------------------- the app
@app.get('/')
def index():
    return send_from_directory(ROOT, 'index.html', max_age=0)


@app.get('/<path:filename>')
def static_files(filename):
    if filename.startswith(('.git', '.claude', 'engine/')) or '..' in filename:
        abort(404)
    return send_from_directory(ROOT, filename, max_age=0)


def main() -> None:
    load_existing()
    GRAB_OUT.mkdir(parents=True, exist_ok=True)
    threading.Thread(target=worker, daemon=True, name='engine-worker').start()
    threading.Thread(target=grab_worker, daemon=True, name='grab-worker').start()
    urls = [f'http://127.0.0.1:{PORT}'] + [f'http://{ip}:{PORT}' for ip in lan_ips()]   # 127.0.0.1, not localhost: skips the browser's IPv6 try on every connection
    print('=' * 60)
    print('  SOUNDchop Engine is running.  Keep this window open.')
    print('  On this PC:      ', urls[0])
    for u in urls[1:]:
        print('  iPad / phone:    ', u, '  (same Wi-Fi)')
    print('  YouTube grabs:   ', GRAB_OUT)
    print('  Songs & stems:   ', JOBS)
    print('  Press Ctrl+C to stop.')
    print('=' * 60, flush=True)
    if '--no-browser' not in sys.argv:
        threading.Timer(1.0, lambda: webbrowser.open(urls[0])).start()
    from werkzeug.serving import WSGIRequestHandler, make_server
    WSGIRequestHandler.protocol_version = 'HTTP/1.1'   # keep-alive: the app fetches six stems per window
    srv = make_server(HOST, PORT, app, threaded=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
