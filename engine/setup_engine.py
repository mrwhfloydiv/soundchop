"""
One-time setup for the SOUNDchop Engine.

Creates a private Python environment (outside OneDrive, in %LOCALAPPDATA%\\SOUNDchop\\venv)
and installs PyTorch (GPU build when an NVIDIA card is present), Demucs, Basic Pitch
and friends, then downloads the separation models. Nothing else on the PC is touched.

Run:  python engine/setup_engine.py      (START ENGINE.bat does this for you the first time)
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
VENV = Path(os.environ.get('SOUNDCHOP_VENV') or Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'SOUNDchop' / 'venv')
PY = VENV / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
TORCH_INDEXES = ['https://download.pytorch.org/whl/cu130', 'https://download.pytorch.org/whl/cu128', None]


def run(args, check=True):
    print('>', ' '.join(str(a) for a in args), flush=True)
    return subprocess.run([str(a) for a in args], check=check).returncode


def main() -> int:
    if sys.version_info < (3, 10):
        print('SOUNDchop Engine needs Python 3.10 or newer. Get it from https://www.python.org/downloads/')
        return 1
    if not shutil.which('ffmpeg'):
        print('WARNING: FFmpeg was not found on this PC. It is needed to read MP3/M4A files.')
        print('         Install it from https://www.gyan.dev/ffmpeg/builds/ (or: winget install ffmpeg) and re-run.')
    print(f'Private environment: {VENV}')
    if not PY.exists():
        run([sys.executable, '-m', 'venv', str(VENV)])
    run([PY, '-m', 'pip', 'install', '--upgrade', 'pip'])

    has_nvidia = shutil.which('nvidia-smi') is not None
    indexes = TORCH_INDEXES if has_nvidia else [None]
    print('NVIDIA GPU detected - installing the GPU build of PyTorch (a few GB).' if has_nvidia
          else 'No NVIDIA GPU found - installing the CPU build of PyTorch (slower, but it works).')
    ok = False
    for idx in indexes:
        cmd = [PY, '-m', 'pip', 'install', 'torch', 'torchaudio'] + (['--index-url', idx] if idx else [])
        if run(cmd, check=False) == 0:
            ok = True
            break
    if not ok:
        print('Could not install PyTorch.')
        return 1
    run([PY, '-m', 'pip', 'install', '-r', str(HERE / 'requirements.txt')])
    # Basic Pitch pins an old TensorFlow on new Pythons; we use its bundled ONNX model instead.
    run([PY, '-m', 'pip', 'install', '--no-deps', 'basic-pitch==0.4.0'])
    print('Downloading the separation models (about 500 MB, once)...', flush=True)
    run([PY, '-c', "from demucs.pretrained import get_model\n"
                   "for m in ['htdemucs', 'htdemucs_ft', 'htdemucs_6s']:\n"
                   "    get_model(m); print('model ready:', m, flush=True)"])
    run([PY, '-c', "import torch, demucs, librosa, basic_pitch.inference, flask, yt_dlp\n"
                   "print('GPU:', torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'none (CPU mode)')"])
    print('\nSetup complete. Double-click START ENGINE.bat to run the engine.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
