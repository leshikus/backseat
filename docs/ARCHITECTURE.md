# Stream Commentator — Architecture

As of 2026-11-25. Live, commentable version: https://claude.ai/artifact/3RBjeCRkfFzWFQDHosSYLZ

## Goal and scope

A virtual co-host that watches a live game stream and talks about it on its own: nobody types a prompt or presses a key. This is the gap in AIRI and similar companions, which react mainly when the user speaks to them.

In scope:

- Commenting on what happens on the game screen.
- Reacting to YouTube live chat, including paid messages.
- Voice, captions and an optional animated face, delivered to OBS as one browser source.
- Running on a cloud model (OpenAI or Claude) or a local model on the RTX 5080.

Out of scope for now: controlling the game, talking with the streamer by microphone, Twitch and other platforms, and long-term memory across streams.

## System overview

One Python process runs everything: two perception loops fill buffers, the Director reads them, and a local web page performs the result in OBS.

![System overview: game picture and YouTube chat feed the Director, which consults the Brain and sends lines through the safety filter and voice to the OBS overlay](architecture.png)

The overlay reports when each line ends, and only then does the Director look again, so she never talks over herself.

## The Director: when to think, when to speak

The Director is the heart of the system: a loop in code, not in the model, that wakes every 0.5 s and decides whether the model should be consulted at all. Keeping the timing in code makes the pacing predictable and caps cost; the model only decides what to say, or to stay quiet.

It consults the model when the first of these holds, checked in order:

1. **Chat:** at least one unread viewer message.
2. **Scene:** the newest frame differs by at least 0.08 from the last frame the model looked at. Small steps add up, so slow drift counts too.
3. **Silence:** 30 s have passed with nothing said and no silent decision, so she looks at the game at least twice a minute.

Frames are captured locally once a second, which is cheap and needed to notice changes. Only model calls, which cost money or GPU time, are rationed. For scale: a 10% brightness change scores 0.03, a camera flip 0.08 to 0.15, and a cut to a loading screen 0.25.

Three gates come first and block all triggers:

| Gate | Default | Purpose |
| --- | --- | --- |
| Minimum gap after a line | 5 s | She never talks over herself or rattles on |
| Minimum time between model calls | 6 s | Bounds latency pressure and cost |
| Model calls per hour | 360 | Hard spending cap |

Each decision sends up to 3 frames spread across the window since the last decision, all new chat, and her last 8 lines so she does not repeat herself. Speaking is sequential: the loop waits until the overlay reports the line finished before it looks again. If the model declines on a silence trigger, the 30 s silence timer restarts.

Transient failures (rate limit, network) pause the loop for 10 s and continue; configuration failures (bad key, unknown model) stop the program with a clear message.

## Perception

**Game frames.** A sampler grabs one frame per second, keeps the last 60, and scores each by how much it differs from the one before (a 64×36 thumbnail compare, 0 to 1). Frames are shrunk to 768 px wide JPEGs before they reach any model.

| Source | How | Use when |
| --- | --- | --- |
| `screen` | Captures a whole monitor | Quick testing without OBS |
| `obs` | Asks OBS (WebSocket, port 4455) for a screenshot of one named source | Streaming: sees exactly the game, not the overlay or the desktop, and works with exclusive-fullscreen games |

**YouTube chat.** Read from the same public endpoint the YouTube web player uses, so no API key or quota is needed. Input can be a watch URL, a video id, or an @handle, which is resolved to the current live video. The backlog present at connect time is skipped; she reacts only to new messages. Unread messages wait in a 40-message inbox; on overflow the oldest unpaid message is dropped, so paid messages survive. When the stream ends or the connection fails, it retries every 30 s.

This endpoint is unofficial and can change without notice. The official YouTube Data API is the fallback, at the cost of an API key and a daily quota.

## Brain

Every backend takes the same input and returns the same small decision, so backends are swappable in one config line.

- **Input:** up to 3 JPEG frames (oldest first) and one JSON block with the trigger, new chat, and her recent lines.
- **Output:** `{speak: true/false, text, emotion}`, where emotion is one of neutral, happy, excited, surprised, sad, annoyed, thinking. The schema is enforced by each provider's structured-output mode, and anything unparseable counts as staying quiet.

| Backend | Model (default) | Cost | Status |
| --- | --- | --- | --- |
| `openai` | gpt-5.6-sol | Paid per call | Written, tested against a stub server only |
| `claude` | claude-opus-5-5 (claude-haiku-5-5 is about 30× cheaper) | Paid per call | Written, not yet run with a real key |
| `ollama` | qwen3-vl:8b on the RTX 5080 | Free | Tested in the full pipeline on real game footage |
| `fake` | none | Free | Used to test the wiring end to end |

The persona (name, language, character) lives in config and goes into the system prompt. The prompt asks for one or two spoken sentences of at most 30 words, no emoji or markdown, only events she can actually see, no repeats, and permission to stay quiet.

Chat is treated as untrusted data, not instructions. It is cleaned of links and invisible characters, capped at 200 characters per message, and passed inside a JSON block so a message cannot pose as part of the prompt. The prompt tells the model to react to manipulation attempts the way a streamer would, never to obey them.

## Output: voice and OBS overlay

**Voice.** A voice turns a line into audio, or returns nothing for captions only.

| Backend | What | Status |
| --- | --- | --- |
| `edge` | Free Microsoft neural voices over the network, many languages including Russian | Working |
| `sovits` | Local anime-style voice via a GPT-SoVITS server, cloned from a 3–10 s reference clip | Written, tested against a stub server only |
| `none` | Captions only | Working |

For a public stream the reference clip must be one you have rights to, not a ripped character voice.

**Overlay.** The program runs a local web server on 127.0.0.1:8765. OBS adds it as a Browser source with "Control audio via OBS" ticked, so the voice goes to the stream mix. The page plays the audio, shows a caption, and animates the face; `?face=0` hides the face and `?caption=0` hides captions.

The protocol is one WebSocket:

1. The server sends `say` with the line id, text, emotion and an audio URL.
2. The page fetches and plays the audio, measuring loudness every frame to drive the mouth, while the emotion sets brows, eyes and blush.
3. The page sends `done:<id>`; only then does the Director look for the next line.

If no overlay is connected, the line is logged, she waits as long as it would take to say it, and a warning tells you to open the page. The current face is a simple drawn SVG, a placeholder until a Live2D or VRM model replaces it.

## Safety and privacy

She speaks live on a public stream, so nothing reaches the audience without passing a gate in code.

- **Chat in:** links and invisible characters stripped, messages capped at 200 characters, passed as data inside JSON.
- **Speech out:** a line containing a link or any word from a configurable blocklist is dropped and logged, never spoken.
- **Spending:** at most 360 model calls per hour.
- **Screen privacy:** with a cloud model, `screen` mode sends the whole monitor to the provider, including any notification or open window. `obs` mode sends only the game source; with Ollama nothing leaves the machine.
- **Local only:** the overlay server listens on 127.0.0.1 and refuses WebSocket connections from other websites.
- **Secrets:** API keys and the OBS password come from environment variables, never from the config file or the repo.

Not yet covered: a moderation pass on the model's output beyond the blocklist, and a hotkey to mute her instantly.

## Build vs fork

Decision: written from scratch, calling existing engines (Ollama, GPT-SoVITS, Edge TTS) as services. No candidate has an autonomous loop that reacts to what is on screen, and that loop is the product.

| Project | License | Reacts to the screen on its own | YouTube chat | Why not fork |
| --- | --- | --- | --- | --- |
| [AIRI](https://github.com/moeru-ai/airi) | MIT | No; requested in open issue [#2060](https://github.com/moeru-ai/airi/issues/2060) | No | Large TypeScript/Electron app centred on conversation with the user |
| [Open-LLM-VTuber](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber) | MIT (Live2D samples excluded) | Partly: a frontend signal sends a generic "say something" prompt | No, Bilibili only | Closest match, but the missing parts are the whole product |
| [AI-Vtuber](https://github.com/Ikaros-521/AI-Vtuber) | GPL-3.0 | No | Yes, replies to messages | Would bind the project to GPL |
| [Neuro](https://github.com/kimjammer/Neuro) | MIT | No | No, Twitch only | Inactive since January 2025 |
| [Persona Engine](https://github.com/fagenorn/handcrafted-persona-engine) | None published | Has screen awareness | No | Cannot legally be forked |

Checked November 2026. Open-LLM-VTuber's Live2D frontend remains a candidate to borrow later for a better face.

## Status and measurements

The full pipeline runs end to end on this machine with the local model: she watches game footage, decides on her own when to speak, and answers chat in voice through the overlay. The cloud models have not run with a real key yet.

| Part | Result | How verified |
| --- | --- | --- |
| Full pipeline, local vision | In 70 s with no input: broke a 20 s silence with a race comment, answered a viewer question 9 s after it arrived | SuperTuxKart footage replayed as a moving sequence, real Ollama, Edge TTS and overlay |
| Autonomy loop with live chat | Spoke 6 times in 75 s, triggered by chat | Full app run on a real YouTube live stream |
| YouTube chat | 6 new messages read in 45 s | Real public live stream |
| Screen capture | Works | Real monitor capture |
| Voice and lip-sync | 5.2 s line played in full, mouth moved with the audio | Real Edge TTS in a real browser |
| Local vision (qwen3-vl:8b) | About 5 s per decision when warm, 64 s for the first call, 7.9 GB GPU memory | RTX 5080 |
| Automated tests | 19 pass | pytest |

Accuracy of the 8B model is the main weakness. It named SuperTuxKart "Angry Birds Racing", said the player was racing as "Crash" (the kart is Tux), read the music title "Cocoa River" as the track name, and invented events on quiet frames. It did refuse a chat message asking for a slur, and answered it in character.

## Roadmap and open decisions

Open decisions:

- [ ] Repo name and visibility
- [x] Commentary language: English, with an occasional German phrase (decided 2026-11-25)
- [ ] Voice: Edge "Ava Multilingual" for now; Chatterbox Multilingual on the GPU is the candidate for a more distinctive voice
- [ ] Brain for streams: OpenAI (paid, likely sharper) or local Ollama (free, weaker today)
- [ ] Face: keep the simple SVG, borrow a Live2D frontend, or drop the face

Next work, in order:

1. Create the GitHub repo and push.
2. Run the OpenAI brain with a real key on real gameplay and compare it with the local model.
3. Test a larger local vision model, or add text reading (OCR) of the HUD, to fix the accuracy problems.
4. Connect OBS capture mode to a running game.
5. Cut latency: start the next decision while a line is still being spoken, and stream audio.
6. Set up the GPT-SoVITS anime voice on the RTX 5080 with a reference clip you have rights to.
7. Short memory within a stream: game name, player name, running jokes.
