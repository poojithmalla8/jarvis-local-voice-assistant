# Jarvis - a fully local, free voice assistant

**Jarvis** is a home voice assistant that runs entirely on a small mini PC at home.
You say **"Jarvis, turn on bedroom light 1"**, and an old Amazon Echo Show 5 in the
bedroom listens, understands you, switches the light, and answers in a
J.A.R.V.I.S.-style British voice.

No Alexa, no Google, no paid subscriptions, and no audio sent to the internet.

![System architecture](docs/diagrams/01_system_architecture.png)

---

## What can Jarvis do?

| Say... | Jarvis... |
|---|---|
| "Jarvis, turn on bedroom light 1" | Switches on that one WiZ bulb |
| "Jarvis, set both bedroom lights to 50 percent" | Sets brightness on both bulbs |
| "Jarvis, make the TV light blue" | Changes the color |
| "Jarvis, turn on the TV" / "turn off the Apple TV" | Controls the TCL TV / Apple TV |
| "Jarvis, pause" / "volume up" | Controls whatever is playing |
| "Jarvis, goodnight" | Turns off all lights and the Apple TV |
| "Jarvis, movie mode" | Dims the room, TV light on at 40% |
| "Jarvis, what's the weather?" / "what time is it?" | Answers locally |
| "Jarvis, how did I sleep?" / "how many steps today?" | Reads Fitbit / Google Health data |
| "Jarvis, why is the sky blue?" | Asks the local AI model (slower) |
| "Jarvis, activate away mode" / "deactivate away mode" | Arms / disarms the local bedroom person guard (alerts your iPhone, saves clips to Nextcloud) |

Full list: **[docs/VOICE_COMMANDS.md](docs/VOICE_COMMANDS.md)**

## Why "local"?

| | Cloud assistants (Alexa, Google) | Jarvis |
|---|---|---|
| Where speech is processed | Company servers | Your Beelink at home |
| Monthly cost | Free tier, but data leaves home | **$0**, forever |
| Works without internet | No | Yes (except the weather forecast) |
| Who can use it | Anyone in the room | **Anyone in the room** for basic commands (lights, fan, TV, time, weather, routines); **only your enrolled voice** for security commands such as Away Mode / Bedroom Guard. A 4-digit guest PIN gives a visitor full access for 4 hours. |
| Speed for daily commands | ~1-3 s | ~3-5 s including the spoken reply |

## The pieces (in plain English)

| Piece | Everyday comparison | What it does |
|---|---|---|
| **Echo Show 5** running **TECHO5** firmware | The ears, mouth and face | Hears "Jarvis", records your sentence, plays the answer, shows the Jarvis screen |
| **voice-gate** | The doorman | Checks the voice is really yours, then picks the fastest speech-to-text engine |
| **Speech-to-Phrase** | A quick listener who only knows set phrases | Turns known commands into text in ~0.3-0.5 s |
| **faster-whisper** | A careful listener who writes down anything | Transcribes open-ended speech |
| **Home Assistant** | The brain and the light switches | Understands the command (intent matching) and controls devices |
| **Ollama** (local AI model) | A small librarian | Answers open questions when no command matches |
| **Piper** | The voice | Turns the reply text into the J.A.R.V.I.S. voice |
| **Nightly self-correction** | A night-shift cleaner | Reviews the day's mistakes at 3 AM and safely learns missed phrasings |

## Hardware

- **Beelink SEi mini PC** (Intel i5-8279U, 16 GB RAM) with Ubuntu Server 24.04 - runs everything in Docker
- **Amazon Echo Show 5 (2nd gen)** converted to TECHO5 (no Amazon software)
- **WiZ** bulbs: *Bedroom light 1*, *Bedroom light 2*
- **Govee** floor lamps: *Floor lamp 1*, *Floor lamp 2*
- **Govee H6099** *TV light* connected through **Matter**
- **TCL** TV (Android TV Remote) and **Apple TV 4K**
- **OmniBreeze** tower fan (Wonderfree, DC2313R) through the local *OmniBreeze Wonderfree* custom integration - see [voice commands](docs/VOICE_COMMANDS.md#fan-omnibreeze-tower-fan)
- **Fitbit Air** band (steps, sleep, workouts through Google Health)

## Quick-start checklist

1. Install Docker on the mini PC.
2. Copy this repo to the server and create the secret files from [.env.example](.env.example).
3. Start the stack: `cd docker && docker compose up -d --build`
4. Download the AI model and the Jarvis voice.
5. Set up Home Assistant and copy in `homeassistant/` (config, sentences, packages).
6. Add your lights, TV and Apple TV in Home Assistant.
7. Connect the Echo Show and pick the **Jarvis** assistant pipeline.
8. Enroll your voice on the `/enroll/` page and turn on the voice lock.
9. Install the nightly self-correction timer.

Step-by-step instructions: **[docs/SETUP_GUIDE.md](docs/SETUP_GUIDE.md)**

## Documentation

| Document | What's inside |
|---|---|
| [docs/HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md) | Beginner walkthrough of every part |
| [docs/ARCHITECTURE_AND_DIAGRAMS.md](docs/ARCHITECTURE_AND_DIAGRAMS.md) | Diagrams (PNG + SVG) and Mermaid versions |
| [docs/SETUP_GUIDE.md](docs/SETUP_GUIDE.md) | Build it from scratch |
| [docs/VOICE_COMMANDS.md](docs/VOICE_COMMANDS.md) | Every voice command |
| [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) | Common problems and fixes |
| [docs/REPOSITORY_MAP.md](docs/REPOSITORY_MAP.md) | What every file in this repo is |
| [docs/PRIVACY_AND_SECURITY.md](docs/PRIVACY_AND_SECURITY.md) | Where data lives, secrets handling |
| [docs/SELF_LEARNING.md](docs/SELF_LEARNING.md) | Safe nightly self-learning: alias learning, LLM few-shot notes, guardrails |
| [docs/AI_BRAIN_AND_OVERFLOW.md
- [Work Mode & Idle Robot Companion Screensaver](docs/WORK_MODE_AND_ROBOT_SCREENSAVER.md)](docs/AI_BRAIN_AND_OVERFLOW.md) | AI Brain stack (Hindsight, vault MCP, FreeLLMAPI) and the 45 s overflow router used by Jarvis |

## Repository layout

```text
.
├── README.md
├── .env.example                 # template for secret files (no real values)
├── docker/                      # docker-compose.yml, matter-server, Tailscale Funnel node
├── voice-gate/                  # voice lock + speech-to-text router (Python)
├── homeassistant/
│   ├── configuration.yaml
│   ├── custom_sentences/en/     # phrases Jarvis understands locally
│   └── packages/                # what each phrase does (intent scripts)
├── speech-to-phrase/custom/en/  # extra phrases for the fast command STT
├── ollama/Modelfile.jarvis      # the local AI model definition
├── ai-brain/llm-router/         # overflow router (local Ollama first, FreeLLMAPI for slow/long general questions)
├── scripts/                     # setup, tuning, tests, self-correction
├── systemd/                     # nightly self-correction timer, Away Guard service
├── away-guard/                  # local bedroom person detection for Away Mode
├── maintenance/                 # Beelink health scanner / auto-healer (bonus)
├── echo-show/jarvis-ui/         # custom Jarvis screen for the Echo Show (Go)
└── docs/                        # documentation + diagrams
```

## Privacy note

All addresses, usernames, device MAC addresses and secrets in this repository
are placeholders. Real credentials live only on the server, outside the repo.
