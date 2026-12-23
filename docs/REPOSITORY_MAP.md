# Repository map

What every file is, where it lives on the server, and whether it contains secrets
(none do - all secrets are placeholders).

## docker/

| File | On the server | Purpose |
|---|---|---|
| `docker/docker-compose.yml` | `~/src/voice-assistant/docker-compose.yml` | Starts Home Assistant, Whisper, Piper, openWakeWord, Ollama, Speech-to-Phrase, voice-gate and the Tailscale node |
| `docker/matter-server/docker-compose.yml` | `~/src/voice-assistant/matter-server/` | Matter server (for the Matter TV light) |
| `docker/tailscale-home/serve.json` | `~/src/voice-assistant/tailscale-home-config/` | Funnel routes: `/` → Home Assistant, `/enroll/` → voice-gate page |
| `docker/tailscale-home/entrypoint.sh` | `~/src/voice-assistant/scripts/tailscale-home-entrypoint.sh` | One-time interactive Tailscale login, then Funnel |

## voice-gate/

| File | Purpose |
|---|---|
| `voice-gate/app.py` | Wyoming STT proxy: voice lock (ECAPA-TDNN speaker check, multi-voice mode), Speech-to-Phrase first, faster-whisper fallback, interaction log, auto-flags, retention, enrollment + log web page |
| `voice-gate/Dockerfile` | Builds the `voice-gate:local` image (CPU PyTorch + SpeechBrain) |

Ports: 10310 Wyoming STT, 10311 enrollment/log page (basic auth), 10312 internal API (flag last, status, reload).

## homeassistant/

| File | On the server | Purpose |
|---|---|---|
| `configuration.yaml` | `/mnt/ssd/voice-assistant/hass/configuration.yaml` | Loads packages, logging, recorder, silent reply for rejected voices, "that was wrong" command |
| `custom_sentences/en/devices.yaml` | same folder | All light / brightness / color / TV / Apple TV / media / routine phrases |
| `custom_sentences/en/jarvis_dashboard.yaml` | same | Steps, sleep, calories, quests, to-do, alarm puzzle, Fitbit battery phrases |
| `custom_sentences/en/time.yaml` | same | Extra time phrases |
| `custom_sentences/en/jarvis.yaml` | same | `JarvisVoiceRejected` (silent) and `JarvisMarkWrong` |
| `custom_sentences/en/auto_learned.yaml` | same | Phrases learned by the nightly job |
| `packages/jarvis_devices.yaml` | `/mnt/ssd/voice-assistant/hass/packages/` | Intent scripts: what each device command does, TV Wake-on-LAN |
| `packages/jarvis_dashboard.yaml` | same | Helpers, weather (Open-Meteo), health sensors, scripts, automations, dashboard intents |

## speech-to-phrase/ and ollama/

| File | Purpose |
|---|---|
| `speech-to-phrase/custom/en/jarvis.yaml` | Extra phrases for the fast command STT |
| `ollama/Modelfile.jarvis` | Builds the local `jarvis` model from `qwen2.5:1.5b` |

## ai-brain/

| Path | Purpose |
|---|---|
| `ai-brain/llm-router/app.py`, `jarvis_enhancements.py`, `Dockerfile` | Overflow router on 127.0.0.1:8892 used by Hindsight and Jarvis: smart tool gating/pruning, tool-call validation, safe local AST math/tips/splits/unit conversion, PT date/time answers, filler clarification, TTS sanitizer, and FreeLLMAPI overflow with privacy guard (see `docs/AI_BRAIN_AND_OVERFLOW.md`) |
| `ai-brain/llm-router.env.example` | Router settings with placeholder values |

## scripts/

| Script | Purpose |
|---|---|
| `configure-ha.py` | First-time HA setup: integrations (Wyoming, Ollama) and the Jarvis pipeline |
| `setup-voice-gate.py` | Adds voice-gate as STT and points the Jarvis pipeline at it (`--revert` goes back to Whisper) |
| `apply-assist-tuning.py` | Applies speed settings, entity exposure and runs checks |
| `benchmark-ollama.py` | Compares local AI models on a realistic Assist prompt |
| `write-credentials.sh` | Creates `~/pi-setup/homeassistant.txt` with a random password if missing (never prints it) |
| `check-mfa.py` | Reports whether two-factor login is available (never prints secrets) |
| `test-wyoming.py` | Smoke test for Piper and Whisper |
| `test-stt.py` | Sends synthesized phrases to an STT port and times them |
| `voice-e2e.py` | End-to-end timing through the whole pipeline |
| `test-voice-lock.py` | Voice lock self-test with synthetic voices (restores your enrollment) |
| `jarvis-selfcorrect.py` | Nightly safe self-learning (run by the systemd timer): learned aliases + jarvis:latest few-shot notes, see SELF_LEARNING.md |
| `jarvis-selfcorrect-revert.sh` | Undo a self-correction run (`list`, `last`, or a timestamp) |

The scripts read credentials from files outside the repo and never print them.

## systemd/

| File | Purpose |
|---|---|
| `jarvis-selfcorrect.service` | Runs the nightly job |
| `jarvis-selfcorrect.timer` | 03:00 America/Los_Angeles every night |

## maintenance/ (bonus)

| File | Purpose |
|---|---|
| `beelink-healer.py` | Health scanner: checks USB/SSD mounts, mergerfs pool, disk space, containers; remounts safely; never deletes files |
| `beelink-healer.service` / `.timer` | Runs every 2 minutes |

## echo-show/jarvis-ui/

Go add-on for the TECHO5 Echo Show that draws the Jarvis screen (background by
time of day, weather, to-dos, steps, listening/thinking/reply animations).
`go.mod` contains a local `replace` used during development; point it at your
TECHO5 checkout to build.

## workmode/

| Path | Purpose |
|---|---|
| `workmode/jarvis-workmode-vision.py` | 100% local OpenCV face/blink/motion tracker + 25m Pomodoro & daily forfeit analytics HTTP service on `:8786` (see `docs/WORK_MODE_AND_ROBOT_SCREENSAVER.md`) |
| `workmode/test_workmode_vision.py` | Silent unit tests for Pomodoro lifecycle, midnight PT rollover, motion tracking, and IP allowlist |
| `workmode/requirements.txt` | Python dependencies (`opencv-python-headless<5`, `numpy`) |
| `systemd/jarvis-workmode-vision.service` | Systemd unit running the vision tracker with `SupplementaryGroups=video` |

## Not included on purpose

Home Assistant `.storage/` (contains auth tokens and pairing keys), databases,
logs, recorded audio, voiceprints, TTS cache, backups (`.bak*`), Tailscale node
state, and all credential files.
