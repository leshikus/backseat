# Backseat

An AI co-commentator for game streams. It watches the game, reads YouTube live chat, and decides on its own when to speak. Nobody has to prompt it. Voice, captions and an optional animated face come out through one OBS browser source.

Design, status and roadmap: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Chat design: [docs/CHAT.md](docs/CHAT.md).

## How it works

```
game picture ──> Sampler (change score) ─┐
                                         ├─> Director ──> Brain ──> filter ──> Voice ──> overlay (OBS)
YouTube chat ──> Inbox ──────────────────┘   (when?)      (what?)
```

The Director is the core of the project. Every half second it asks whether anything warrants a thought: new chat, a visible change on screen, or too long a silence. If so it sends a few frames and the new chat to the model, which may also choose to stay quiet. Pacing and an hourly cap on model calls are enforced in code.

## Setup

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
$env:OPENAI_API_KEY = "..."
.venv\Scripts\python -m backseat --video "@yourchannel"
```

Set `brain.backend = "fake"` in `config.toml` to test the wiring with no model or key.

Start it with `.venv\Scripts\python -m backseat` (add `--brain ollama` to run locally without an API key). Talk level, voice speed, pitch, presets, brain and OpenAI key are at `http://127.0.0.1:8765/control`; open that in a normal browser, not in OBS.

In OBS, add a Browser source with URL `http://127.0.0.1:8765/` and tick **Control audio via OBS** so the voice reaches the stream. Use `http://127.0.0.1:8765/?face=0` for voice and captions without the face, and add `caption=0` to hide captions. The page background is transparent, so only the face and subtitles show over the game. Only one overlay plays at a time: opening a new one tells the old one to stop.

### How much she talks

| Level | Voice | What she does |
|---|---|---|
| Off | none | Nothing: no voice, no subtitles, no model calls |
| Subtitles | none | Answers chat (and hint requests) as silent subtitles |
| Chat (default) | yes | Answers chat, reacts to game events in the screen text, hints on Ctrl+Alt+H |
| Active | yes | Also big screen changes, and a check-in after 3 quiet minutes |

**Ctrl+Alt+M** cycles Off → Subtitles → Chat → Active from anywhere, even in a game. **Ctrl+Alt+H** asks for a strategy hint. For buttons inside OBS, add `http://127.0.0.1:8765/mute` under **Docks → Custom Browser Docks**. `talk = "lots"` in `config.toml` comments on every change.

### Kibi on your desktop

A browser window can't be see-through, so for a floating face outside OBS there is a separate window that draws her itself, with a truly transparent background, always on top:

```powershell
.venv\Scripts\python -m pip install -e ".[desktop]"
.venv\Scripts\python -m backseat.desktop          # while Backseat is running
.venv\Scripts\python -m backseat.desktop --scale .6 --click-through
```

Drag her by the face; right-click her to close. `--click-through` lets the mouse pass through her entirely, like AIRI's overlay window. It counts as an overlay, and only the newest overlay plays, so use either this or the OBS Browser source, not both. To show her on stream this way, capture the display in OBS.

## Options

| Part | Setting | Choices |
|---|---|---|
| Vision | `vision.source` | `screen` (a whole monitor), `obs` (one OBS source; needs the OBS WebSocket server and `OBS_PASSWORD`) |
| Chat | `chat.source` | `youtube`, `none` |
| Brain | `brain.backend` | `openai`, `claude`, `ollama` (local GPU), `fake` |
| Voice | `voice.backend` | `edge` (free, online), `sovits` (free, local anime voice), `none` |

Prefer `vision.source = "obs"` when streaming. The `screen` mode sends whatever is on that monitor to the model provider, and OBS capture also handles exclusive-fullscreen games.

### Anime voice

Run a [GPT-SoVITS](https://github.com/RVC-Boss/GPT-SoVITS) server (`python api_v2.py -a 127.0.0.1 -p 9880`), set `voice.backend = "sovits"`, and point `sovits_ref_audio` and `sovits_ref_text` at a short clip and its transcript. The software is free and MIT-licensed, but a voice belongs to whoever recorded it: for a public stream use a clip you have the rights to, not a ripped character voice.

## Why not fork something

Checked November 2026.

| Project | License | Autonomous reaction to the screen | YouTube chat | Verdict |
|---|---|---|---|---|
| [AIRI](https://github.com/moeru-ai/airi) | MIT | No, still an open request ([#2060](https://github.com/moeru-ai/airi/issues/2060)) | No | Large TypeScript/Electron app built around user conversation |
| [Open-LLM-VTuber](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber) | MIT (Live2D samples excluded) | Partly: a frontend signal triggers a generic "say something" prompt, not what is on screen | No, Bilibili only | Closest match, but the missing parts are the whole product |
| [AI-Vtuber](https://github.com/Ikaros-521/AI-Vtuber) | GPL-3.0 | No | Yes, by replying to messages | Forking would bind the project to GPL |
| [Neuro](https://github.com/kimjammer/Neuro) | MIT | No | No, Twitch only | Inactive since January 2025 |
| [Persona Engine](https://github.com/fagenorn/handcrafted-persona-engine) | None published | Has screen awareness | No | No license, so it cannot legally be forked |

The missing piece in all of them is the decision loop, which is the core of this project and about 100 lines. Forking would mean inheriting a large app to replace its center, so this is written from scratch and calls existing engines (GPT-SoVITS, Ollama) as services.

## Tests

```powershell
.venv\Scripts\python -m pytest
```
