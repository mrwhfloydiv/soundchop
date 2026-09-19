"""
SOUNDchop Engine - the local helper that splits songs into stems and reads their notes.

Start it with START ENGINE.bat (Windows) or:  python engine/server.py
It serves the SOUNDchop app itself at http://localhost:4173 and, on your home
network, at http://<this PC's address>:4173 for the iPad.

Nothing leaves this computer. Songs and stems are kept in
%LOCALAPPDATA%\\SOUNDchop\\jobs (override with SOUNDCHOP_DATA).
"""
from __future__ import annotations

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
from pathlib import Path

from flask import Flask, Response, abort, jsonify, request, send_file, send_from_directory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent                       # the folder with index.html
sys.path.insert(0, str(HERE))
DATA = Path(os.environ.get('SOUNDCHOP_DATA') or Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'SOUNDchop')
JOBS = DATA / 'jobs'
JOBS.mkdir(parents=True, exist_ok=True)
PORT = int(os.environ.get('SOUNDCHOP_PORT', '4173'))
HOST = os.environ.get('SOUNDCHOP_HOST', '0.0.0.0')
VERSION = '1.0'

app = Flask(__name__, static_folder=None)
app.config['MAX_CONTENT_LENGTH'] = 300 * 1024 * 1024

jobs: dict[str, dict] = {}
jobs_lock = threading.Lock()
work = queue.Queue()
engine_info = {'device': 'starting', 'gpu': None, 'ready': False, 'error': None}
current_job = {'id': None}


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


def public(job: dict) -> dict:
    keys = ('id', 'title', 'state', 'stage', 'progress', 'message', 'error', 'created', 'preset', 'polish', 'duration', 'source')
    return {k: job.get(k) for k in keys}


def save_job(job: dict) -> None:
    try:
        (JOBS / job['id'] / 'job.json').write_text(json.dumps(public(job)), encoding='utf-8')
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


def load_existing_jobs() -> None:
    for d in sorted(JOBS.iterdir()) if JOBS.exists() else []:
        jf = d / 'job.json'
        if not jf.exists():
            continue
        try:
            j = json.loads(jf.read_text(encoding='utf-8'))
        except Exception:
            continue
        if j.get('state') == 'done' and (d / 'analysis.json').exists():
            jobs[j['id']] = j
        else:
            shutil.rmtree(d, ignore_errors=True)   # half-finished from a previous run


def safe_name(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', ' ', name or '').strip()
    return (name[:120] or 'song')


def download_url(url: str, job_dir: Path, prog) -> tuple[Path, str]:
    import yt_dlp
    from pipeline import MAX_MINUTES

    def hook(d):
        if d.get('status') == 'downloading':
            tot = d.get('total_bytes') or d.get('total_bytes_estimate') or 0
            got = d.get('downloaded_bytes') or 0
            prog(got / tot if tot else 0.0)

    opts = {'format': 'bestaudio/best', 'outtmpl': str(job_dir / 'source.%(ext)s'), 'noplaylist': True,
            'quiet': True, 'no_warnings': True, 'progress_hooks': [hook], 'retries': 3}
    with yt_dlp.YoutubeDL(opts) as y:
        info = y.extract_info(url, download=False)
        if info.get('_type') == 'playlist' and info.get('entries'):
            info = info['entries'][0]
        dur = info.get('duration') or 0
        if dur > MAX_MINUTES * 60:
            raise RuntimeError(f'That video is over {MAX_MINUTES} minutes - please pick a shorter one.')
        title = info.get('title') or 'YouTube song'
        info = y.extract_info(info.get('webpage_url') or url, download=True)
        path = Path(y.prepare_filename(info))
    if not path.exists():
        cands = list(job_dir.glob('source.*'))
        if not cands:
            raise RuntimeError('The download did not produce an audio file.')
        path = cands[0]
    return path, title


# ------------------------------------------------------------------- worker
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
                src, title = download_url(job['url'], job_dir, lambda f: set_state(job, 'running', 0.02 * f, 'Fetching from YouTube...'))
                job['title'] = safe_name(title)
                save_job(job)

            def prog(frac, msg):
                set_state(job, 'running', 0.03 + 0.97 * frac, msg, 'process')

            info = pipeline.process_job(job_dir, src, job['preset'], job['polish'], prog, job['title'])
            job['duration'] = info['duration']
            set_state(job, 'done', 1.0, 'Done!', 'done')
        except Exception as e:
            traceback.print_exc()
            msg = str(e) or repr(e)
            if 'yt_dlp' in type(e).__module__ or 'DownloadError' in type(e).__name__:
                msg = 'Could not fetch that YouTube link. ' + re.sub(r'\x1b\[[0-9;]*m', '', msg)[:300]
            job['error'] = msg
            set_state(job, 'error', 0.0, msg, 'error')
        finally:
            current_job['id'] = None
            save_job(job)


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
                   urls=[f'http://{ip}:{PORT}' for ip in lan_ips()])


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
    f = request.files.get('file')
    if not url and not f:
        return jsonify(error='Send a file or a YouTube link.'), 400
    jid = time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:6]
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
    else:
        if not re.match(r'^https?://', url):
            shutil.rmtree(job_dir, ignore_errors=True)
            return jsonify(error='That does not look like a link.'), 400
        job['url'] = url
        job['title'] = safe_name(request.form.get('title') or 'YouTube song')
        job['source'] = 'youtube'
    with jobs_lock:
        jobs[jid] = job
    save_job(job)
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


@app.get('/api/jobs/<jid>/audio/<name>.wav')
def job_audio(jid, name):
    """Whole stem, or a cut of it: ?start=SECONDS&end=SECONDS (16-bit WAV)."""
    get_job(jid)
    if not re.fullmatch(r'[a-z]+', name):
        abort(404)
    p = JOBS / jid / ('mix.wav' if name == 'mix' else f'stems/{name}.wav')
    if not p.exists():
        abort(404)
    start = request.args.get('start', type=float)
    end = request.args.get('end', type=float)
    if start is None and end is None:
        return send_file(p, mimetype='audio/wav', conditional=True, download_name=f'{name}.wav')
    import soundfile as sf
    with sf.SoundFile(str(p)) as fh:
        sr = fh.samplerate
        a = int(max(0.0, start or 0.0) * sr)
        b = int(min(fh.frames, (end if end is not None else fh.frames / sr) * sr))
        a = min(a, fh.frames)
        fh.seek(a)
        data = fh.read(max(0, b - a), dtype='int16', always_2d=True)
    buf = io.BytesIO()
    sf.write(buf, data, sr, format='WAV', subtype='PCM_16')
    buf.seek(0)
    return send_file(buf, mimetype='audio/wav', download_name=f'{name}.wav')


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
    load_existing_jobs()
    threading.Thread(target=worker, daemon=True, name='engine-worker').start()
    urls = [f'http://localhost:{PORT}'] + [f'http://{ip}:{PORT}' for ip in lan_ips()]
    print('=' * 60)
    print('  SOUNDchop Engine is running.  Keep this window open.')
    print('  On this PC:      ', urls[0])
    for u in urls[1:]:
        print('  iPad / phone:    ', u, '  (same Wi-Fi)')
    print('  Songs & stems:   ', JOBS)
    print('  Press Ctrl+C to stop.')
    print('=' * 60, flush=True)
    if '--no-browser' not in sys.argv:
        threading.Timer(1.0, lambda: webbrowser.open(urls[0])).start()
    from werkzeug.serving import make_server
    srv = make_server(HOST, PORT, app, threaded=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
