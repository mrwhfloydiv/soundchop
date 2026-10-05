# SOUNDchop 🎛️

A free, kid-friendly music studio that runs entirely in your browser. One file, no install, no accounts, no subscriptions — and your songs always reopen.

Built by a dad and Claude for a kid who loves making music.

## The journey

SOUNDchop is laid out as three stages, left to right across the top of the console:

1. **01 Grab** — paste a YouTube link, see what it is, take the video, the sound, or both.
2. **02 X-Ray** — split the song into stems, read the notes and drum hits, loop any bars, and
   **layer the stems straight into the studio**: the engine time-stretches the bars to your tempo
   with the pitch kept (Rubber Band, the stretcher inside professional DAWs) and can transpose them
   a few semitones to match your key. Stretched bars are cached, silent stems cost nothing, and the
   next window is fetched ahead of time so stepping through a song feels instant.
3. **03 Studio** — Channel Rack, Sampler and Piano Roll: your own beats, chops and melodies.

The transport at the top runs everything: Play, Stop, **Rec** (records whatever you hear into a WAV,
including pads you tap live), a **scrubber** you can drag to jump around the loop, tempo and length.
The Engine pill shows what's running on the PC — click it for detail. A **Light / Dark / Auto** switch
in the header sets the whole app's appearance: Light and Dark pin it explicitly, and Auto (the default
on a brand-new install) follows your system setting live, flipping the instant macOS/iOS/Windows
switches without a reload. Whichever you pick is remembered and restored on your next visit. The design
is a clean, card-based light-first look in the Apple/Figma idiom — system fonts, soft neutral surfaces,
one accent color, a warm instrument-color system shared by the Channel Rack, Piano Roll and every stem
lane, sliding-pill segmented controls for the stage and appearance switches — with a real,
separately-designed dark theme behind the toggle, not an inverted palette.

The hint bar under the header doubles as a guide: point at anything for what it does, and when you're
not pointing at anything it has its own opinion about what to try next — paste a link, split it, hit
Play stems, flip Layer into studio — reading the real state of your session rather than a fixed script.
A brand-new install opens on Grab with a one-time welcome line; every later visit returns wherever you
left off.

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
3. The engine window shows two addresses. Open the `127.0.0.1` one on the PC, or the other one on an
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

Four presets: **Quick** (4 stems), **Full band** (6 stems), **Best** (6 stems from the fine-tuned
Demucs models) and **Studio**. Studio pulls the vocals out first with [BS-RoFormer](https://github.com/ZFTurbo/Music-Source-Separation-Training)
(the strongest public vocal separator, via [audio-separator](https://github.com/nomadkaraoke/python-audio-separator)),
then runs the Demucs chain on the instrumental, and finishes by splitting the drum stem into
**kick, snare, toms, hi-hats, ride and crash** with the MDX23C DrumSep model — every piece lands in
the X-Ray as its own lane with a Chop button. Studio is the slowest preset and downloads about 1.3 GB of
models the first time it runs.

Under the hood: [Demucs](https://github.com/facebookresearch/demucs) (Meta) does the separation, a
Wiener re-mask plus a gate cleans ghosts out of each stem, [Basic Pitch](https://github.com/spotify/basic-pitch)
(Spotify) reads the notes, and librosa finds the beat, bars, key and chords. An NVIDIA card makes it about
ten times faster (a 4-minute song takes roughly a minute on an RTX 3060); it also works on CPU, just slower.

Split songs live in `%LOCALAPPDATA%\SOUNDchop\jobs` (about 250 MB each) — use the panel's **Delete**
button to clear ones you no longer need. Please only split music you're allowed to use.
