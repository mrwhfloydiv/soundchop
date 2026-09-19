# SOUNDchop 🎛️

A free, kid-friendly music studio that runs entirely in your browser. One file, no install, no accounts, no subscriptions — and your songs always reopen.

Built by a dad and Claude for a kid who loves making music.

## What it does

- 🥁 **Drums · Channel Rack** — six synthesized drum sounds on a classic step grid
- 🎹 **Instruments · Piano Roll** — 11 instruments (including the Whale Wub 🐋), unlimited tracks, Echo & Wah effects
- 🔪 **Chop** — load any song, auto-slice it onto playable pads, and sequence your chops into the beat
- 🧬 **Stems · Song X-Ray** — split any song into vocals, drums, bass, guitar, piano and other; see the notes each part plays and which drum hits when; then send a beat to the Channel Rack, a melody to the Piano Roll, or a stem to the Chop pads *(needs the Engine, below)*
- 🎲 **Surprise Me** — composes a random song: key, chords, drum style, bass, and melody that fit together
- 🎵 **MIDI import** — drop in a .mid file and its notes appear as editable music
- 💾 **Saves that last** — auto-save, project files that carry the sample inside, and WAV export

## Run it

Open `index.html` in a browser. That's the whole install.

Your music is saved on your own device — nothing you make ever leaves it.

## The Engine (for Stems)

Splitting a song apart and reading its notes takes real AI models, so that part runs in a small
helper on the PC called the **SOUNDchop Engine**. Everything still stays on your own computer.

1. Install [Python 3.10+](https://www.python.org/downloads/) (tick *"Add python.exe to PATH"*) and
   [FFmpeg](https://www.gyan.dev/ffmpeg/builds/) (or `winget install ffmpeg`).
2. Double-click **`START ENGINE.bat`**. The first run installs everything it needs into
   `%LOCALAPPDATA%\SOUNDchop` (a few GB, 10–20 minutes). After that it starts in seconds.
3. The engine window shows two addresses. Open the `localhost` one on the PC, or the other one on an
   iPad or phone on the same Wi-Fi. If Windows asks whether Python may use the network, click **Allow**.
4. In the app, the **Stems** panel lights up green. Pick a song file or paste a YouTube link.

Under the hood: [Demucs](https://github.com/facebookresearch/demucs) (Meta) does the separation, a
Wiener re-mask plus a gate cleans ghosts out of each stem, [Basic Pitch](https://github.com/spotify/basic-pitch)
(Spotify) reads the notes, and librosa finds the beat, bars, key and chords. An NVIDIA card makes it about
ten times faster (a 4-minute song takes roughly a minute on an RTX 3060); it also works on CPU, just slower.

Split songs live in `%LOCALAPPDATA%\SOUNDchop\jobs` (about 250 MB each) — use the panel's **Delete**
button to clear ones you no longer need. Please only split music you're allowed to use.
