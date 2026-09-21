# SOUNDchop 🎛️

A free, kid-friendly music studio that runs entirely in your browser. One file, no install, no accounts, no subscriptions — and your songs always reopen.

Built by a dad and Claude for a kid who loves making music.

## The journey

SOUNDchop is laid out as three stages, left to right across the top of the console:

1. **01 GRAB** — paste a YouTube link, see what it is, take the video, the sound, or both.
2. **02 X-RAY** — split the song into stems, read the notes and drum hits, loop any bars, and
   **layer the stems straight into the studio**: the engine time-stretches the bars to your tempo
   with the pitch kept (Rubber Band, the stretcher inside professional DAWs) and can transpose them
   a few semitones to match your key. Stretched bars are cached, silent stems cost nothing, and the
   next window is fetched ahead of time so stepping through a song feels instant.
3. **03 STUDIO** — Channel Rack, Sampler and Piano Roll: your own beats, chops and melodies.

The transport at the top runs everything: Play, Stop, **Rec** (records whatever you hear into a WAV,
including pads you tap live), a **scrubber** you can drag to jump around the loop, tempo and length.
The MAGI triad shows what the engine on the PC is doing. The look follows the PRIZM design language
(true black, neutral type, semantic accents, hard edges) — NERV console, not a costume.

## What it does

- 🥁 **Drums · Channel Rack** — six synthesized drum sounds on a classic step grid
- 🎹 **Instruments · Piano Roll** — 11 instruments (including the Whale Wub 🐋), unlimited tracks, Echo & Wah effects
- 🔪 **Chop** — load any song, auto-slice it onto playable pads, and sequence your chops into the beat
- 📥 **ZigTube · Grab from YouTube** — paste a link, see what it is, then take the video (up to 4K), the sound (MP3 320 / WAV / original), both, or send it straight to Stems *(needs the Engine, below)*
- 🧬 **Stems · Song X-Ray** — split any song into vocals, drums, bass, guitar, piano and other; see the notes each part plays and which drum hits when; then send a beat to the Channel Rack, a melody to the Piano Roll, or a stem to the Chop pads *(needs the Engine, below)*
- 🎲 **Surprise Me** — composes a random song: key, chords, drum style, bass, and melody that fit together
- 🎵 **MIDI import** — drop in a .mid file and its notes appear as editable music
- 💾 **Saves that last** — auto-save, project files that carry the sample inside, and WAV export

## Run it

Open `index.html` in a browser. That's the whole install.

Your music is saved on your own device — nothing you make ever leaves it.

## The Engine (for ZigTube and Stems)

Grabbing from YouTube, splitting a song apart and reading its notes all take real tools (yt-dlp,
FFmpeg, AI models), so that part runs in a small helper on the PC called the **SOUNDchop Engine**.
Everything still stays on your own computer.

1. Install [Python 3.10+](https://www.python.org/downloads/) (tick *"Add python.exe to PATH"*) and
   [FFmpeg](https://www.gyan.dev/ffmpeg/builds/) (or `winget install ffmpeg`).
2. Double-click **`START ENGINE.bat`**. The first run installs everything it needs into
   `%LOCALAPPDATA%\SOUNDchop` (a few GB, 10–20 minutes). After that it starts in seconds.
3. The engine window shows two addresses. Open the `localhost` one on the PC, or the other one on an
   iPad or phone on the same Wi-Fi. If Windows asks whether Python may use the network, click **Allow**.
4. In the app, the **ZigTube** and **Stems** panels wake up. Paste a YouTube link and press Connect,
   or pick a song file in Stems.

### ZigTube

ZigTube started life as a stand-alone `ZigTube.exe`. It now lives inside the engine (`engine/grab.py`)
with two fixes: it uses YouTube's normal player clients instead of the "android" one (which only ever
offered a single 360p file), and it downloads the separate video and audio streams and merges them
with FFmpeg — that is the only way YouTube hands out 1080p, 1440p and 4K. Sound is taken from the
best audio stream YouTube has (Opus, about 130–160 kbps) and saved as MP3 320, WAV, M4A, or left as-is.
YouTube never offers lossless audio, so "Original" is the truest copy you can get.

Grabs are saved to `Desktop\ZigTube\<video title>\`. Public videos only (no sign-in, no cookies).

### Stems

Under the hood: [Demucs](https://github.com/facebookresearch/demucs) (Meta) does the separation, a
Wiener re-mask plus a gate cleans ghosts out of each stem, [Basic Pitch](https://github.com/spotify/basic-pitch)
(Spotify) reads the notes, and librosa finds the beat, bars, key and chords. An NVIDIA card makes it about
ten times faster (a 4-minute song takes roughly a minute on an RTX 3060); it also works on CPU, just slower.

Split songs live in `%LOCALAPPDATA%\SOUNDchop\jobs` (about 250 MB each) — use the panel's **Delete**
button to clear ones you no longer need. Please only split music you're allowed to use.
