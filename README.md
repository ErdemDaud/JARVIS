# J.A.R.V.I.S. — Mark VI

*A HiggSoft Industries build.*

A real desktop AI assistant for Windows, in the spirit of the one in the films: it
listens for **“Hey Jarvis”**, answers in a natural British voice, and actually
operates the machine — opening applications, reading telemetry, setting the
volume, looking at your screen, searching the web, running timers.

Everything runs as a single native window (Edge WebView2), backed by a local
Python core. There is no browser tab, no cloud requirement, and no Turkish
anywhere — the assistant thinks, listens and speaks in English.

---

## What is under the hood

| Layer | Technology | Notes |
|---|---|---|
| Window | pywebview + Edge WebView2 | Frameless native window, custom title bar, global hotkeys |
| Wake word | **openWakeWord** (`hey_jarvis`) | ONNX, runs continuously on ~0 % CPU, works while JARVIS is talking |
| Endpointing | **Silero VAD v5** | Decides when you have finished speaking; falls back to an adaptive energy gate |
| Recognition | **faster-whisper** (CTranslate2) | float16 on CUDA, int8 on CPU, chosen automatically |
| Reasoning | Ollama · Groq · **Claude** | Native tool calling on all three, with automatic fallback |
| Speech | **Edge Neural** · Kokoro-82M · Piper | Sentence-streamed, so the reply starts before the model has finished writing |
| Output | sounddevice | One 24 kHz stream, interruptible mid-sentence (barge-in) |

---

## Getting started

### Installing

Double-click **`setup.bat`**. That is the whole instruction.

It checks what is missing and offers to put it there: Python if absent, the Python
packages, **Ollama itself** (through winget, no website visit), and then the models.
Nothing is installed or downloaded before telling you what it is and how large it
is, and the model sets exist so you choose how much to download:

```
1) Just enough to use it                        5.2 GB
2) Recommended — adds vision                   11.2 GB
3) Everything                                  11.5 GB
4) Nothing for now
```

Run it again any time: it skips what is already there, and a half-finished model
download resumes rather than restarting.

**Everything installs into `.venv`, not the system Python.** An earlier version
installed straight into the system interpreter and dragged numpy up to 2.x, which
broke the version pins of unrelated tools sharing that Python. Now JARVIS keeps to
itself; `JARVIS.bat` runs from `.venv` and refuses to start without it.

On a machine with an NVIDIA GPU, setup installs the **CUDA build of PyTorch first**
(about 2.8 GB, once). The order matters more than it looks: silero-vad depends on
torch, and left alone pip fetches the CPU build from PyPI. Whisper decides whether
to use the GPU by asking torch, so a CPU torch quietly drops recognition from CUDA
float16 to CPU int8 — no error, just slower. It is pinned to CUDA 12.8 because
RTX 50-series cards are compute capability 12.0, which older CUDA builds cannot
drive at all.

From a terminal it is the same file:

```bash
.\setup.bat
```

The leading `.\` is required — PowerShell does not run programs from the current
directory without it.

### What it needs

- **Windows 11** with the Edge WebView2 runtime (already present on a current Windows).
- **Python 3.10 or newer** — setup offers to install 3.12 if it is missing.
- **[Ollama](https://ollama.com)** — setup installs it. Nothing talks to a cloud
  service unless you give it a Groq or Anthropic key yourself.
- An **NVIDIA GPU** is optional but worth having: Whisper runs float16 on CUDA and
  falls back to int8 on the CPU. Developed against an 8 GB card.

To pull models by hand instead:

```bash
ollama pull qwen3:8b          # daily work: replies, tools, timers, apps
ollama pull qwen2.5vl:7b      # vision: the screen, pictures, scanned pages
ollama pull nomic-embed-text  # embeddings, only if you turn the record on
```

Only the first is needed to get an answer; the rest light up as you pull them, and
the model picker names what is missing along with the command that fixes it.

> On Windows, point the host at `127.0.0.1` rather than `localhost`. "localhost"
> resolves to `::1` first and Ollama binds IPv4 only, so every request waits about
> two seconds for the IPv6 attempt to fail — measured here at 2179 ms against 163 ms.
> The shipped default is already the literal address.

### Starting it

When setup finishes, start the assistant with **`JARVIS.bat`**.

The first launch downloads the recognition model (about 490 MB for the default
`small.en`) and the wake-word model (about 5 MB). Both are cached under `data/`.

Settings live in `config.json`, which is written from the defaults in
`core/settings.py` on first run — a fresh clone needs no configuration. See
`config.example.json` for the shape of it and what can be set.

Useful flags:

```bash
python jarvis.py --diagnose   # check microphone, models and providers
python jarvis.py --web        # run in the default browser instead of a window
python jarvis.py --headless   # core only, no interface
python jarvis.py --debug      # open the WebView developer tools
```

---

## Choosing a brain

JARVIS runs **one model at a time**. The **MODEL** pill in the title bar opens the
picker; shift-clicking it steps straight to the next one, and so does *"use Groq"*
or just *"switch models"* out loud.
Whichever model is leaving hands its video memory back before the next one loads, so
two never fight over an 8 GB card.

| Model | Where | Size | Best for |
|---|---|---|---|
| **Qwen3 8B** | local | 5.2 GB | Daily work: replies, tools, timers, apps. The default |
| **Groq LLaMA 3.3 70B** | cloud | — | Far larger than anything local, and leaves the card free |

Qwen3 8B won the daily role on measurement rather than reputation. On six real daily
tasks with the full tool list it scored 6/6 at a 0.85 s median; LLaMA 3.1 scored 5/6
at 0.74 s — and its miss was taking *"I'm done for tonight, this thing is killing
me"* as a request to call `power_action` and shut the machine down. LLaMA 3.1, Qwen3
14B and Qwen2.5 Coder were removed from the rotation after that.

Claude stays available as a provider if a key is configured, but it is not in the
rotation. The ring itself is `llm.rotation` in `config.json`.

> Some models print a tool call as JSON in the reply instead of emitting a real one
> (Qwen2.5 Coder did). The Ollama adapter holds back any reply that starts with `{`
> or a code fence and parses it as a tool call if that is what it turns out to be.
> An ordinary reply flushes on its first character, so nothing is delayed.

An entry that is not ready is skipped rather than selected and then failed on: a model
you have not pulled, or Groq with no key, is shown greyed out with the reason. Paste
API keys into **Settings ▸ Intelligence** — they are stored in `config.json` on this
machine only, and the interface never shows them again.

If the active backend fails mid-request, JARVIS falls back to the next configured one
rather than going quiet.

### Seeing

`qwen2.5vl:7b` (6.0 GB) is the vision model. The text model cannot see, so
anything visual is read by this one first and handed over as text — which means a
dropped schematic works no matter which model happens to be active. A drawing read
this way becomes an ordinary document, so `read_document` answers questions about it.

### Reading what you drop on it — or name

Drag a **PDF** or an **image** onto the window, use the 🖇 button next to the mic, or
just say what it is called: *"open my CV from the desktop"*, *"the plan in downloads"*.
Text, Markdown, CSV, JSON and log files work too.

Naming a file searches Desktop, Documents and Downloads — including OneDrive's
localised copies of them — two levels deep, skipping source trees. That is roughly
seventy files here and takes about 30 ms. It is deliberately not the whole disk: a
model that can read any path is a much bigger thing to hand over than one that can
read the desktop. If two files match equally well, it asks which you meant.

Nothing is pasted wholesale into the prompt — a 60-page datasheet would not fit in an
8k context. Each document is extracted once and kept page by page; the system prompt
carries only a one-line inventory, and the model pulls in what it needs with
`read_document`, `search_document` and `look_at_page`. Ask for one figure — a pin
number, a voltage rating, a part code — and it fetches that passage alone.

Pages with no selectable text are reported as drawings rather than returned empty, and
`look_at_page` renders them for the vision model. That is the path for a scanned plan
or a schematic sheet.

Dropped files live only for the session, and the originals are cleared at the next
start.

### Reading codes

*"Read the QR on my screen"*, *"scan this barcode"*, *"what does the code in that
datasheet say?"* — `read_code` looks at the screen by default, the webcam on request,
or a picture or PDF page already open.

zbar does the decoding, not a vision model. A QR either decodes or it does not, and
zbar reads a rotated, noisy photograph of one in milliseconds — faster and far more
certain than asking a model to squint at it. It also reads the linear barcodes on
component reels (EAN, UPC, Code 128, Code 39) and Data Matrix, which QR-only decoders
miss. Payloads are classified so the answer is useful spoken aloud: a web address,
Wi-Fi details, a contact card, a product number.

The webcam path decodes frame by frame and returns the moment something reads, so a
code does not have to be held still for a fixed count. The frame is kept in
`data/captures/` so a failed read can be looked at.

Whatever a code contains is **reported, never acted on** — printed codes are data
arriving from outside, not instructions.

### Drawing circuits

Ask for a circuit — *"draw a low pass RC filter"*, *"turn that plan into a schematic"*
— and `draw_circuit` renders a real one. No model draws a picture; what it writes is
schemdraw source, which is rendered here and shown in the window as SVG.

That source is model-written code that gets executed, so it is screened before a
process is ever started: no imports, no dunders, no function definitions, and only
`d` and `elm` in scope. It then runs in its own short-lived process with a 20-second
timeout, so a runaway loop cannot wedge the assistant. A render error goes back to the
model, which usually fixes its own source on the next attempt.

Drawings are saved to `data/circuits/`.

### The inspector

Anything worth looking at closely opens in one window: schematics the model drew,
images that were dropped in, and PDF pages that turned out to be drawings. Click an
attachment chip to open it.

Scroll to zoom, drag to pan, `FIT` to reset — or the `+` `-` `0` and arrow keys.
Schematics are drawn as gold on a dark grid, because schemdraw inlines its ink as
`style="stroke:black"` and CSS cannot override that; the colour is swapped in the
markup instead. `◐` flips back to black-on-paper, and raster content picks the paper
sheet on its own since it brings a white background of its own. `OPEN` hands the file
to Windows for real zoom and printing.

### Conversations, and what they add up to

Everything said is kept in `data/conversations.db` — one SQLite file, local, deletable.
Threads roll over after a two-hour gap, so this morning and tonight are separate, and
the sidebar groups them by day because that is how anyone actually looks for an old
conversation. The hamburger at the top left opens it; it slides over the telemetry
column and never covers the sphere.

Opening an old thread **reloads the model's working memory from it**, so the assistant
picks it up rather than merely showing it. That works spoken too — *"go back to the
regulator conversation"* — through `open_conversation`, which matches on the title
first and then, failing that, on what was actually said.

Every turn is recorded with what it cost and whether it went well: model, role, source,
latency, tools called, and any problems — a discarded output, a failed tool, a provider
fallback. The failures are the point. Counts of successes never say where the assistant
is weak.

### The embedding pool

Every question is embedded with `nomic-embed-text` (274 MB, 768 dimensions) and the
vector kept beside the turn. This is for understanding what the assistant is used for.
It never steers a reply.

Embedding is off the reply path entirely: a background worker sweeps up whatever is
unembedded every twenty seconds. It batches on purpose — measured here, one text costs
about 4.2 seconds and twenty cost 2.5, because nearly all of it is per-request
overhead. One at a time would be thirty times the work for the same result.

That pool answers two things counting cannot. `search_conversations` finds by meaning,
so *"have I asked about buck converters before"* works without the words matching. And
`/api/insight` clusters everything ever asked into themes with no categories defined in
advance — a theme is named by the question nearest its centre.

No vector database. One person produces a few thousand turns a year; at that size a
BLOB column and a numpy dot product beat a service, and the whole record stays one file.

**Recording is off until you ask for it.** The switch is **Settings ▸ Intelligence ▸
Conversation record**; it applies the moment you flick it rather than on Apply, because
a switch about whether you are being recorded should not wait, and the choice is written
to `config.json` so the next start remembers it. With it off, nothing said is written
down at all — not the text, not a vector, not an empty thread.

Two ways to take something back. **Erase everything recorded** in the same panel clears
the lot, and *"forget that"* erases the last exchange — rows and vectors together, and
the model's working memory with them, so neither the transcript nor a semantic search
can bring it back. The conversational model is told to call it at once and never to
reassure you instead: claiming not to be keeping something while it sits in the record
is the one thing it must not do.

### The phone

`JARVIS.apk` on the desktop is a native Android app — the same Core Sphere, ported
from `sphere.js` rather than rebuilt: four circuit shells, thirty ring arcs each
orbiting in its own plane, radial spokes, a counter-spinning core and a retrograde
halo, in the same rotation groups. All three palettes are there. It draws fewer
emitters than the window and batches them by brightness, because it runs on a battery.

Turn on **Settings ▸ Phone ▸ Allow devices on this network** and restart. The desktop
then advertises itself as `_jarvis._tcp.local`, so the phone finds it by name and
keeps finding it after the router hands out a new address.

**Nothing off this machine is trusted without a token.** Loopback is unchanged — the
desktop window never authenticates — but a request arriving over the network presents
a token or gets a 401, and so does the websocket. Pairing is a QR in Settings carrying
a code that works once and expires in five minutes; the phone trades it for a token
kept in the Android Keystore. Only the token's *hash* is written on this side, so a
stolen `data/devices.json` cannot be replayed. Revoke any device, or all of them, from
the same panel.

The phone runs on a **restricted profile**: conversation, documents, drawings, search,
weather and telemetry work; `press_keys`, `type_text`, `power_action`,
`terminate_process`, `open_app` and the rest of the machine controls do not. Eleven of
the forty-four tools are withheld. They are hidden from the model *and* refused at
execution, because hiding a tool is guidance and refusing it is enforcement. A lost
phone is then a lost conversation, not a lost keyboard.

Speech uses Android's own recogniser and voice, so audio never crosses the network —
only the text does.

### Building the phone app

The Android source is in `android/`. It is a plain Gradle project, so Android
Studio opens it directly — but it does not need Android Studio:

```bash
# Android SDK platform 36 and build-tools, plus a JDK 17+.
# Android Studio's bundled JBR works: set JAVA_HOME at it.
cd android
./gradlew assembleRelease
```

There is no committed Gradle wrapper. Either let Android Studio add one, or run a
Gradle 9.x you already have — the build was developed against Gradle 9.7.1 with
AGP 9.3.2 and Kotlin 2.4.10. Note that AGP 9 brings Kotlin support with it, so
there is deliberately no `kotlin-android` plugin in the build files.

`android/local.properties` is not committed, since it points at one machine's SDK.
Android Studio writes it; by hand it is one line:

```properties
sdk.dir=C\:\\Users\\you\\AppData\\Local\\Android\\Sdk
```

The doubled backslashes matter: a Java properties file treats a single one as
an escape, and the un-doubled form fails the build with `java.io.IOException:
Invalid file path`, which does not mention backslashes anywhere.

The release build is signed with the debug key on purpose, so the APK sideloads
without a keystore ceremony. It is never going to a store. The result lands at
`android/app/build/outputs/apk/release/app-release.apk`.

### Switching interface

`VIEW` in the title bar steps between the three: **Core Sphere → Arc Reactor →
Neural Mesh**. Arc is the dense one — three panels, long console, every subsystem
listed — so it is the one to work in when a task needs watching. The sphere is the
one to leave running.

Thinking is **off** by default — it nearly doubles the wait for no gain on
"what's the time". Turn it on under **Settings ▸ Intelligence** for hard questions.
Models without a thinking mode ignore the setting.

---

## Talking to it

Three listening modes, cycled from the **MIC** pill in the title bar:

* **Wake word** — say *“Hey Jarvis”*, then your request. This works even while
  it is mid-reply, which cuts it off and starts listening (barge-in).
* **Push to talk** — click the reactor, press `Ctrl + Alt + J` from anywhere, or
  tap `Space` when the window has focus. `Ctrl + Alt + K` hides and shows the
  window. If another application already owns a shortcut, JARVIS says so on
  startup — rebind it under **Settings ▸ Interface**.
* **Open mic** — every utterance is transcribed and answered.

If openWakeWord cannot be installed, wake-word mode degrades gracefully: JARVIS
transcribes each utterance and only responds to those addressed by name — either
“Jarvis” or whatever `assistant.name` is set to.

### Things to try

> “How is the system holding up?”
> “Take a screenshot and tell me what you see.”
> “What’s the weather in London tomorrow?”
> “Open Visual Studio Code.”
> “Set the volume to thirty percent.”
> “Set a timer for ten minutes for the pasta.”
> “Search the web for the latest on the Ariane rocket.”
> “Remember that I prefer metric units.”
> “Skip this track.”
> “Lock the workstation.”

---

## What it can actually do

34 tools, grouped by area. The model picks them itself; you never name a tool.

**System** — live CPU / GPU / memory / disk / battery telemetry, absolute volume
control through Core Audio, lock, sleep, restart, shut down, process listing and
termination, network status.

**Applications** — launches anything installed by fuzzy name match, closes apps,
lists and focuses open windows, opens URLs. The index is built from this machine:
Start Menu shortcuts *and* Microsoft Store apps, which have no shortcut and are
launched by AUMID through the shell's AppsFolder. Spotify, Terminal and Calculator
all arrive that way on a current Windows install.

**Desktop** — screenshots with optional vision analysis, clipboard read and
write, typing into the focused window, keyboard shortcuts, media transport keys.

> Taking a screenshot and *reading* it are separate abilities. The capture always
> works; describing it needs a multimodal model, which is `qwen2.5vl:7b`. The
> picker under **Settings ▸ Intelligence ▸ Vision model** lists only models Ollama
> reports as able to see, and a configured model that cannot see is passed over in
> favour of one that can — the setting once ended up on a text-only model and every
> screenshot went to something blind.

**Knowledge** — web search, news, page reading, weather and forecast via
Open-Meteo.

**Time** — clock in any timezone, spoken timers, timer management.

> **Music**: JARVIS can open Spotify and control whatever is playing — *"pause"*,
> *"skip this track"*, *"previous"* — through the system media keys, which work for
> any player. It cannot yet *choose* a song: "play Bohemian Rhapsody" needs a
> Spotify Web API search to turn the title into a track id, and that needs a free
> developer Client ID and Secret. The `spotify:` URI handler is already registered
> on this machine, so `spotify:track:<id>` would play in the desktop app — only the
> search half is missing.

**Memory** — durable notes that survive restarts and are folded into the prompt.

**Self** — switch model, voice, engine or listening mode on command.

Destructive tools (shutdown, restart, killing processes) never run on the
model's say-so: the interface raises an approval card with a countdown, and
nothing happens unless you authorise it.

---

## Three front ends

The same core drives three complete interfaces. Switch under
**Settings ▸ Interfaces**; the window reloads and every setting carries over.

| | **Core Sphere** (default) | **Arc Reactor HUD** | **Neural Mesh** |
|---|---|---|---|
| Centrepiece | A ~4k-emitter holographic sphere you can grab and spin | Rotating arc reactor with copper coils | An infinite procedural lattice you fly through |
| Layout | Telemetry gauges left, console drawer right | Three fixed panels | Full-bleed, chrome at the edges |
| Palette | Higgs Gold (cyan and violet too) | Arc cyan | Cyan / amber / violet |

The sphere is built once at load: circuit patches on four shells, thirty ring arcs
each orbiting in its own plane, radial spokes, a dense counter-spinning core and a
sparse retrograde halo — 37 independent rotation groups, so it seethes rather than
spinning rigidly. Drag it to turn it by hand. Ripples fire across it on real events,
the gauges read live telemetry, and the waveform under the composer is the actual
audio spectrum. Spin temper (calm / tumble / drift) and palette are remembered.

The mesh is not a stored model: every cell and edge is derived from a hash of its
integer coordinates, so the lattice is unbounded and deterministic — the camera
drifts forwards for ever and the visible block is rebuilt as it crosses each cell
boundary. Impulses fire along the edges on real events: the wake word, a tool
call, a reply beginning. Three densities (**web**, **columns**, **fibre**) and
three palettes (**arc cyan**, **higgs amber**, **synapse violet**) are switchable
from the bottom-left corner and remembered between sessions.

It began as a Claude Design canvas and was ported to plain canvas + DOM, wired to
the same WebSocket event contract as the Arc HUD.

---

## The CORE switch

The **CORE** button in the title bar switches the reasoning core on and off for the
session. With it off, nothing is sent to a language model — JARVIS still hears you
and shows the transcript, but does not answer — and Ollama hands its video memory
back immediately.

It is deliberately **not saved**: every launch starts with the core ON, so a session
you switched off cannot leave you wondering why JARVIS is mute the next day.

## Sharing the GPU with games

The local model lives in video memory, and on a laptop that is the same card your
games use. Measured on an RTX 5060 Laptop (8151 MiB):

| State | VRAM in use | Left for a game |
|---|---|---|
| Nothing running | 357 MiB | 7794 MiB |
| `llama3.1:8b` resident (8K context) | 5757 MiB | 2143 MiB |
| …plus JARVIS (Whisper on CUDA) | 6436 MiB | **1464 MiB** |
| **CORE switched off** | 1036 MiB | **7115 MiB** |

Switching **CORE** off releases it in about a second — worth doing before launching
a game. You can also shorten how long Ollama holds the model under
**Settings ▸ Interface**; `0` frees the GPU after every reply, at the cost of a
**2.4 s** reload on the next question (4.8 s instead of 2.3 s).

**Closing JARVIS does not free the model.** The model belongs to Ollama, not to
JARVIS: shutting the window releases only Whisper's ~680 MB, and Ollama keeps the
rest for another five minutes. To hand it all back at once:

```bash
ollama stop qwen3:8b
```

---

## Voices

**Edge Neural** is the default — `en-GB-RyanNeural` is the closest available
voice to the film's. It needs the network but nothing installed.

For a fully offline voice:

```bash
pip install -r requirements-optional.txt
```

Then pick **Kokoro-82M** (best offline quality, uses the GPU) or **Piper**
(fastest on CPU) in **Settings ▸ Voice**. Voice models download on first use.

---

## Layout

```
jarvis.py              desktop entry point: server thread, window, hotkeys
config.json            your settings (created on first run, git-ignored)
core/
  settings.py          dot-path configuration store
  bus.py               thread-safe event bus feeding the HUD
  server.py            FastAPI REST + WebSocket
  llm/
    agent.py           streaming reasoning loop, tool rounds, approvals
    prompts.py         the persona
    ollama_provider.py  groq_provider.py  anthropic_provider.py
    vision.py          screen understanding
  audio/
    pipeline.py        the voice loop — one thread owns the microphone
    wake.py            openWakeWord
    vad.py             Silero + energy fallback
    stt.py             faster-whisper
    speech.py          TTS engines, playback, barge-in
  tools/               everything JARVIS can do, one module per area
ui/
  sphere.html          Core Sphere      ·  assets/sphere.js + sphere.css (default)
  index.html           Arc Reactor HUD  ·  assets/app.js + reactor.js + style.css
  mesh.html            Neural Mesh      ·  assets/mesh.js + mesh.css
  assets/shell.html    settings sheet, approval dialog and toasts, shared
  assets/shell.js      the shared shell: socket, settings, confirmations, power
data/                  models, screenshots and memory (git-ignored)
```

---

## Troubleshooting

**No microphone / “mic error”** — pick an explicit input device in
**Settings ▸ Hearing**. `python jarvis.py --diagnose` lists what Windows exposes.

**Recognition is slow** — check the Hearing subsystem row in the left rail. If it
says `cpu/int8`, CUDA was not usable; a smaller model (`base.en`, `distil-small.en`)
will be much faster. If it says `cuda/float16`, try `distil-large-v3` for better
accuracy at similar speed.

**It hears itself** — lower the wake sensitivity, or use headphones. The mic is
deliberately gated during playback so only the wake word can interrupt.

**It cuts me off mid-sentence** — raise **end-of-speech pause** in
**Settings ▸ Hearing**. It ships at 1.5 seconds, which suits most speaking rhythms;
go higher if you think mid-sentence, lower if you want snappier turnaround.

**It acted on nothing** — saying only the name and going quiet used to send the bare
wake word to the model, which would then pick an arbitrary tool. The wake phrase is
now stripped in every mode and transcripts with no actual request — including the
phrases Whisper invents over silence — are discarded before they reach the model.

**Ollama unavailable** — start it and pull a model:
`ollama pull qwen3:8b`, or just run `setup.bat` again.

**Ollama replies are gibberish** — punctuation soup, `end{`, `//`, the same phrase
over and over. JARVIS detects this, stops the generation immediately and discards the
reply rather than reading it aloud, and the console shows a MODEL FAULT line.

The cause on a laptop with two GPUs is that **Ollama picked the AMD integrated GPU**.
Check its log for the line that names the backend:

```bash
ollama serve
```

`library=ROCm` with `amdhip64_*.dll` means it is on the integrated Radeon, and ROCm on
Windows corrupts output on long prompts — reproducibly, three times out of three here.
`library=CUDA` with your discrete card is the healthy case; the same request then
answers correctly in about three seconds.

To pin Ollama to the NVIDIA card, set this user environment variable and restart it:

```bash
setx HIP_VISIBLE_DEVICES -1
```

Then quit Ollama from the tray and start it again. Groq and Claude are unaffected by
any of this.

**It ignores a tool and answers from memory** — an 8B local model will sometimes
answer "everything looks fine" instead of actually reading the telemetry. That is a
limit of the model, not of the wiring. Groq's 70B and Claude call tools far more
reliably; switch in Settings ▸ Intelligence if it matters to you.

**Voice is silent** — the Edge engine needs the network. Check the Voice row in
the left rail for the actual error, or switch to Kokoro/Piper for offline speech.

**"I have no model that can read it"** — the screenshot was taken and saved to
`data/captures/`; only the *looking* failed, because the active model is text-only.
Pull `qwen2.5vl:3b`, or add a Groq or Claude key.
