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

Start it with `.venv\Scripts\python -m backseat` (add `--local` to run the brain on a local Ollama model, with no API key or bill; `--local gemma4:26b` picks the model for that run). At launch it starts OBS if it isn't open (`vision.obs_autostart`) and starts Ollama in the background if it isn't running (`brain.ollama_autostart`), so switching to the local brain is instant; with `--brain ollama` it also preloads the model. An Ollama or OBS that Backseat started is closed again when Backseat exits; OBS gets a normal close, as from its X button, so it saves its scenes and asks first if it is streaming. One you opened yourself is left alone. Talk level, voice speed, pitch, presets, brain and OpenAI key are at `http://127.0.0.1:8765/control`; open that in a normal browser, not in OBS.

In OBS, add a Browser source with URL `http://127.0.0.1:8765/` and tick **Control audio via OBS** so the voice reaches the stream. Use `http://127.0.0.1:8765/?face=0` for voice and captions without the face, and add `caption=0` to hide captions. The page background is transparent, so only the face and subtitles show over the game. Only one overlay plays at a time: opening a new one tells the old one to stop.

### How much she talks

| Level | Voice | What she does |
|---|---|---|
| Off | none | Nothing: no voice, no subtitles, no model calls |
| Comments (default) | yes | Answers chat; hints on Ctrl+Alt+H; asks viewers questions when chat is quiet |
| Active | yes | Gives no game advice of her own: asks viewers for advice, and otherwise teaches you German about the screen |
| Very active | yes | Comments on every visible change and fills silences (the `lots` setting) |

When the stream has viewers (YouTube's "watching now" count, or anyone who chatted in the last 10 minutes) and chat has been quiet, she asks them a question about the game every `director.engage_every` seconds (90 by default, `0` turns it off), in every mode except Off. The questions ask for their game advice, never giving hers, and the kind rotates: what should the player do next, this or that, was that move smart, what to watch out for, best tip, how would you build this, what happens next, your advice for a newcomer. With only one person watching, which may just be you checking the stream, she asks once and then waits: no more questions until someone chats or a second viewer arrives.

In Active mode, game advice comes from the viewers, not from her: when a viewer question is due she asks them what the player should do. With no viewers, or when she has just asked them, she turns German teacher (the `german` plugin) every `plugins.german.every` seconds (240 by default, sooner on a new screen; `0` turns it off): a German phrase about something on screen, then its English translation, such as "Das Schwert. The sword. Er zieht das Schwert. He draws the sword." How hard the German is comes from `plugins.german.level`, a CEFR level from `A1` (beginner: single words, present tense) to `C1` (advanced, idiomatic); the default `A2` adds short everyday sentences, the perfect tense, separable and modal verbs. The kind rotates: a noun with its article, a verb for what is happening, an adjective, a plural, a number, a short sentence, a menu word. Lesson German is spoken by the same Ava voice in a request of its own, so it is pronounced as German. Chat answers and Ctrl+Alt+H still give advice, because someone asked.

**Ctrl+Alt+M** cycles Off → Comments → Active → Very active from anywhere, even in a game. **Ctrl+Alt+H** asks for a strategy hint. For buttons inside OBS, add `http://127.0.0.1:8765/mute` under **Docks → Custom Browser Docks**. `talk = "lots"` in `config.toml` comments on every change.

### Kibi on your desktop

A browser window can't be see-through, so for a floating face outside OBS there is a separate window that draws her itself, with a truly transparent background, always on top:

```powershell
.venv\Scripts\python -m pip install -e ".[desktop]"
.venv\Scripts\python -m backseat.desktop          # while Backseat is running
.venv\Scripts\python -m backseat.desktop --scale .6 --click-through
```

Drag her by the face; right-click her to close. `--click-through` lets the mouse pass through her entirely, like AIRI's overlay window. It counts as an overlay, and only the newest overlay plays, so use either this or the OBS Browser source, not both. To show her on stream this way, capture the display in OBS.

### Asking ChatGPT off stream

Ask ChatGPT about the game in your browser, and she retells the useful part of its reply on stream in her own words. A build guide becomes a spoken description of the build, never a link. Replies that are only links, small talk or off topic are skipped.

1. Install [Tampermonkey](https://www.tampermonkey.net/) or Violentmonkey. In Chrome or Edge, also turn on **Allow User Scripts** in the extension's details.
2. While Backseat runs, open `http://127.0.0.1:8765/chatgpt.user.js` and install it. It carries a key from `.advice-token`; if you delete that file, install the script again.
3. On chatgpt.com, open the chat or project you use for the game and click the **Backseat: off** badge in the bottom right to turn it on. In a project, the switch covers all its chats. Other chats are never sent.

Only replies written while the tab is open are sent, never old ones. She skips replies while she is Off, and forgets any reply she couldn't retell within 10 minutes.

## Plugins

Optional features are plugins, switched on in `config.toml` under `[plugins]`, each with its own `[plugins.<name>]` settings:

```toml
[plugins]
enabled = ["chatgpt", "german", "live_reminder", "regulars", "followup"]
```

| Plugin | What it does |
|---|---|
| `chatgpt` | Retells the replies you get from ChatGPT in your browser (see above) |
| `german` | Active mode: a German phrase about the screen between viewer questions |
| `live_reminder` | Says out loud when OBS is not streaming: first after `first_after` seconds off air, then every `every` seconds. Needs the OBS WebSocket server. You hear her only if her audio reaches you while off air (OBS audio monitoring, or the desktop window) |
| `regulars` | Remembers viewers across streams in `data/viewers.json`, on this PC only: welcomes regulars back by name and recalls notes, such as advice they gave. A viewer who types `!forget` is removed |
| `followup` | After she asks chat for advice, she comes back a minute later and says whether the player followed it and how it went, crediting the viewer by name |

A plugin is a class in `backseat/plugins/` with optional hooks: its own triggers (`wants`, `prepare`), system-prompt rules (`prompt`), extra context for the model (`context`), chat (`on_chat`), a veto on lines (`accept`), what she said (`spoke`), web routes, and a background task (`run`). Register it in `REGISTRY` in `backseat/plugins/__init__.py`.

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
