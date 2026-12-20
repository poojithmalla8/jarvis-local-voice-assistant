#!/usr/bin/env python3
"""Render the Jarvis documentation diagrams as SVG + PNG (matplotlib only)."""
import sys
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch, Rectangle

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "docs/diagrams")
OUT.mkdir(parents=True, exist_ok=True)
plt.rcParams["font.family"] = "DejaVu Sans"
plt.rcParams["svg.fonttype"] = "none"

C = {
    "device": ("#E3F2FD", "#1565C0"),
    "gate":   ("#FFF3E0", "#EF6C00"),
    "stt":    ("#E8F5E9", "#2E7D32"),
    "ha":     ("#EDE7F6", "#5E35B1"),
    "llm":    ("#FCE4EC", "#C2185B"),
    "tts":    ("#FFFDE7", "#F9A825"),
    "store":  ("#ECEFF1", "#455A64"),
    "ext":    ("#F3E5F5", "#8E24AA"),
    "bad":    ("#FFEBEE", "#C62828"),
    "ok":     ("#E8F5E9", "#2E7D32"),
}

def canvas(w, h, title, subtitle=None):
    fig, ax = plt.subplots(figsize=(w, h), dpi=110)
    ax.set_xlim(0, 100); ax.set_ylim(0, 100); ax.axis("off")
    fig.patch.set_facecolor("white")
    ax.text(50, 97, title, ha="center", va="center", fontsize=17, fontweight="bold", color="#1A237E")
    if subtitle:
        ax.text(50, 93.3, subtitle, ha="center", va="center", fontsize=10.5, color="#455A64")
    return fig, ax

def box(ax, x, y, w, h, text, kind="device", fs=10, bold=False, dashed=False):
    fc, ec = C[kind]
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.3,rounding_size=1.2",
                                fc=fc, ec=ec, lw=1.8, ls="--" if dashed else "-"))
    ax.text(x + w / 2, y + h / 2, text, ha="center", va="center", fontsize=fs,
            fontweight="bold" if bold else "normal", color="#212121", linespacing=1.35)

def group(ax, x, y, w, h, label, color="#607D8B"):
    ax.add_patch(Rectangle((x, y), w, h, fc="none", ec=color, lw=1.4, ls=(0, (6, 4))))
    ax.text(x + 1.2, y + h - 1.2, label, ha="left", va="top", fontsize=10.5, fontweight="bold", color=color)

def arrow(ax, p, q, text=None, color="#37474F", dashed=False, rad=0.0, fs=8.8, both=False, toff=(0, 1.6)):
    ax.add_patch(FancyArrowPatch(p, q, arrowstyle="<|-|>" if both else "-|>", mutation_scale=15,
                                 color=color, lw=1.6, ls="--" if dashed else "-",
                                 connectionstyle="arc3,rad=%s" % rad, shrinkA=2, shrinkB=2))
    if text:
        mx, my = (p[0] + q[0]) / 2 + toff[0], (p[1] + q[1]) / 2 + toff[1]
        ax.text(mx, my, text, ha="center", va="center", fontsize=fs, color=color,
                bbox=dict(fc="white", ec="none", alpha=0.85, pad=1.2))

def save(fig, name):
    for ext in ("svg", "png"):
        fig.savefig(OUT / (name + "." + ext), bbox_inches="tight", facecolor="white")
    plt.close(fig)
    print("wrote", name)

# ---------------------------------------------------------------- 1. architecture
fig, ax = canvas(16, 10, "Jarvis - System Architecture",
                 "Every box runs at home. Nothing in the voice path goes to a cloud service.")
group(ax, 2, 40, 20, 50, "Bedroom")
box(ax, 3.5, 68, 17, 16, "Echo Show 5 (TECHO5)\nWake word: \"Jarvis\"\nMic + speaker + screen", "device", 9, True)
box(ax, 3.5, 53, 17, 12, "Lights\nBedroom light 1 & 2 (WiZ)\nFloor lamp 1 & 2 (Govee)\nTV light (H6099, Matter)", "device", 8.2)
box(ax, 3.5, 42, 17, 8, "TCL TV (Android TV)\nApple TV 4K", "device", 8.6)

group(ax, 25, 6, 73, 84, "Beelink mini PC (Ubuntu Server + Docker)")
box(ax, 27, 68, 16, 16, "voice-gate\nSpeaker check\n(voice lock)\nRoutes audio to STT", "gate", 9, True)
box(ax, 48, 76, 19, 8.5, "Speech-to-Phrase\nFast command STT\n~0.3-0.5 s", "stt", 8.8)
box(ax, 48, 65, 19, 8.5, "faster-whisper\nOpen-ended STT\n(fallback)", "stt", 8.8)
box(ax, 72, 65, 23, 19.5, "Home Assistant\nAssist pipeline \"Jarvis\"\n\nLocal intent matcher (< 5 ms)\n+ intent scripts (packages/*.yaml)", "ha", 9.3, True)

box(ax, 72, 44, 23, 13, "Device integrations in HA\nWiZ, Govee local, Matter\n(matter-server), Apple TV,\nAndroid TV Remote, Bluetooth", "ext", 8.8)
box(ax, 57, 44, 12.5, 13, "Ollama\njarvis model\n(qwen2.5:1.5b)\nOnly if no local\nintent matches", "llm", 8.2)
box(ax, 41, 44, 13.5, 13, "Piper TTS\nJ.A.R.V.I.S. voice\n(en_GB-\njarvis-high)", "tts", 8.6)
box(ax, 27, 44, 11.5, 13, "Reply audio\nsent back to\nthe Echo Show\nspeaker", "device", 8.6)

box(ax, 27, 12, 20, 17, "Interaction log (local)\nWAV + JSONL for every\nrequest: transcript, voice\nscore, handler, reply,\nper-stage latency, flags", "store", 8.6)
box(ax, 51, 12, 22, 17, "Nightly self-correction\njarvis-selfcorrect.timer\n(3:00 AM Pacific)\nLearns missed phrasings,\ntunes voice threshold,\nbackups + changelog", "store", 8.6)
box(ax, 77, 12, 18, 17, "Optional: Tailscale\nFunnel (HTTPS)\nremote access to the\nHA UI and the\n/enroll/ page", "store", 8.6, dashed=True)

arrow(ax, (20.5, 78), (27, 78), "audio stream\n(ESPHome API)", toff=(0, 3.8))
arrow(ax, (43, 79), (48, 80)); arrow(ax, (43, 73), (48, 69.5))
arrow(ax, (67, 80), (72, 78)); arrow(ax, (67, 69.5), (72, 71))
ax.text(69.5, 82.3, "text", fontsize=8.8, color="#37474F", ha="center")
# reply path right to left
arrow(ax, (83.5, 65), (83.5, 57), "controls", toff=(5, 0))
ax.plot([63, 63, 74], [65, 60.5, 60.5], color="#37474F", lw=1.6)
arrow(ax, (63, 61), (63, 57))
ax.text(69, 62.3, "no local match", fontsize=8.6, color="#37474F", ha="center")
arrow(ax, (57, 50.5), (54.5, 50.5))
arrow(ax, (41, 50.5), (38.5, 50.5))
arrow(ax, (27, 50.5), (22.5, 50.5))
ax.plot([22.5, 22.5], [50.5, 72], color="#37474F", lw=1.6)
arrow(ax, (22.5, 72), (20.5, 72))
ax.text(24.3, 61, "spoken\nreply", fontsize=8.4, color="#37474F", ha="center")
ax.text(39.7, 59.5, "reply text from\nHA or Ollama", fontsize=8.2, color="#37474F", ha="center")
# device control out to bedroom
ax.plot([72, 70.5, 70.5, 1, 1, 3.5], [47, 47, 37.5, 37.5, 48, 48], ls="--", color="#37474F", lw=1.5)
arrow(ax, (2.5, 48), (3.5, 48), dashed=True)
ax.text(48, 35.8, "device controls over Wi-Fi / Matter / Bluetooth", fontsize=8.6, color="#37474F", ha="center",
        bbox=dict(fc="white", ec="none", pad=1.0))
# logs
arrow(ax, (35, 68), (35, 57), dashed=True)
ax.plot([35, 25.8, 25.8, 31], [57, 57, 20.5, 20.5], ls="--", color="#37474F", lw=1.5)
arrow(ax, (30, 20.5), (31, 20.5), dashed=True)
ax.text(25.8, 33, "logs\nevery\nrequest", fontsize=7.8, color="#37474F", ha="center",
        bbox=dict(fc="white", ec="none", pad=0.8))
arrow(ax, (47, 20.5), (51, 20.5), "reads", toff=(0, 2))
ax.plot([62, 62, 96.5, 96.5], [29, 33, 33, 70], ls="--", color="#37474F", lw=1.5)
arrow(ax, (96.5, 68), (95, 70), dashed=True)
ax.text(80, 34.6, "adds learned sentences", fontsize=8.8, color="#37474F", ha="center",
        bbox=dict(fc="white", ec="none", pad=1.2))
save(fig, "01_system_architecture")

# ---------------------------------------------------------------- 2. hardware & network
fig, ax = canvas(16, 10.5, "Jarvis - Hardware & Network Schematic",
                 "All devices share one home Wi-Fi network. Addresses are examples; use your own.")
group(ax, 2, 78, 96, 12, "Internet (optional)")
box(ax, 6, 79.5, 26, 8, "Tailscale Funnel\nhttps://home.YOUR-TAILNET.ts.net", "store", 9)
box(ax, 38, 79.5, 24, 8, "Open-Meteo weather API\n(forecast only, every 10 min)", "store", 9)
box(ax, 68, 79.5, 26, 8, "Phone: Home Assistant app\n(away from home)", "device", 9)
ax.add_patch(Rectangle((2, 70), 96, 4.5, fc="#CFD8DC", ec="#607D8B"))
ax.text(50, 72.2, "Home router / Wi-Fi   (example LAN 192.168.1.0/24)", ha="center", va="center", fontsize=11, fontweight="bold")

group(ax, 30, 5, 40, 62, "Beelink SEi mini PC  (example 192.168.1.10)")
box(ax, 32, 54, 36, 8, "Ubuntu Server 24.04  +  Docker Engine", "store", 9.5, True)
box(ax, 32, 43, 17, 9, "Home Assistant\n:8123 (host net)", "ha", 8.8)
box(ax, 51, 43, 17, 9, "voice-gate\n:10310 STT\n:10311 enroll  :10312 internal", "gate", 7.8)
box(ax, 32, 32, 17, 9, "Speech-to-Phrase\n127.0.0.1:10301", "stt", 8.6)
box(ax, 51, 32, 17, 9, "faster-whisper\n127.0.0.1:10300", "stt", 8.6)
box(ax, 32, 21, 17, 9, "Piper TTS\n127.0.0.1:10200", "tts", 8.6)
box(ax, 51, 21, 17, 9, "Ollama\n127.0.0.1:11434", "llm", 8.6)
box(ax, 32, 10, 17, 9, "Matter server\n(host network)", "ext", 8.6)
box(ax, 51, 10, 17, 9, "tailscale-home\n(Funnel node)", "store", 8.6)
ax.text(50, 7.3, "Data: internal SSD + USB SSD (/mnt/ssd/voice-assistant)", ha="center", va="center", fontsize=8.2, color="#37474F")

box(ax, 3, 52, 24, 13, "Echo Show 5, 2nd gen\nTECHO5 firmware\nESPHome API -> HA\nWake word on device", "device", 9, True)
box(ax, 3, 36, 24, 12, "WiZ bulbs\nBedroom light 1\nBedroom light 2", "device", 9)
box(ax, 3, 21, 24, 12, "Govee floor lamps\nFloor lamp 1\nFloor lamp 2\n(LAN control)", "device", 9)
box(ax, 73, 52, 24, 13, "Govee TV light (H6099)\nvia Matter", "device", 9)
box(ax, 73, 36, 24, 12, "TCL TV\n(Android TV Remote)\n+ Wake-on-LAN", "device", 9)
box(ax, 73, 21, 24, 12, "Apple TV 4K\n(Apple TV integration)", "device", 9)
box(ax, 73, 8, 24, 10, "Fitbit Air\n(Google Health integration)", "device", 9)
box(ax, 3, 8, 24, 10, "Bluetooth adapter (hci0)\npassthrough to HA", "ext", 9)

for y in (58, 42, 27):
    arrow(ax, (27, y), (30, y), both=True)
for y in (58, 42, 27, 13):
    arrow(ax, (73, y), (70, y), both=True)
arrow(ax, (15, 70), (19, 79.5), dashed=True)
arrow(ax, (60, 67), (60, 70), both=True)
arrow(ax, (81, 79.5), (70, 74.5), dashed=True)
save(fig, "02_hardware_network")

# ---------------------------------------------------------------- 3. voice flow
fig, ax = canvas(17, 11, "Jarvis - What Happens When You Say \"Jarvis, ...\"",
                 "Timings are typical values measured on the Beelink CPU. Local commands answer in about 3-5 seconds end to end.")
steps = [
    (3,  "1. Wake word", "You say \"Jarvis\".\nThe Echo Show detects it\non the device and starts\nstreaming mic audio.", "device", "~0.3 s"),
    (22.5, "2. Listening", "The Echo records until you\nstop talking (short pause)\nor the listening limit.", "device", "while you speak"),
    (42, "3. voice-gate", "Checks your voice against\nthe enrolled voiceprint\n(speaker embedding).", "gate", "~0.2-0.6 s"),
    (61.5, "4. Speech-to-text", "Speech-to-Phrase for known\ncommands; faster-whisper\nif it is open-ended.", "stt", "0.3-0.5 s (STP)\n1-3 s (Whisper)"),
    (81, "5. Home Assistant", "Local intent matcher looks\nfor the sentence in\ncustom_sentences/.", "ha", "< 5 ms"),
]
for x, t, body, k, lat in steps:
    box(ax, x, 66, 16, 20, "", k)
    ax.text(x + 8, 82.5, t, ha="center", va="center", fontsize=10.5, fontweight="bold")
    ax.text(x + 8, 74.5, body, ha="center", va="center", fontsize=8.6, linespacing=1.35)
    ax.text(x + 8, 63.2, lat, ha="center", va="center", fontsize=8.6, color="#37474F", style="italic")
for x in (19, 38.5, 58, 77.5):
    arrow(ax, (x, 76), (x + 3.5, 76))

box(ax, 61.5, 38, 16, 14, "Match found\nIntent script runs the\naction (light, TV, routine)\nand sets the reply text", "ok", 8.6, True)
box(ax, 81, 38, 16, 14, "No match\nLocal Ollama model\nanswers open questions\n(slowest path)", "llm", 8.6, True)
arrow(ax, (86, 66), (71, 52), "yes", toff=(-3, 0))
arrow(ax, (90, 66), (90, 52), "no", toff=(2.5, 0))
box(ax, 42, 38, 16, 14, "Voice rejected\nHA answers silently\n(no speech played)", "bad", 8.6, True)
arrow(ax, (50, 66), (50, 52), "score < threshold", toff=(9, -1))

box(ax, 22.5, 14, 16, 14, "Piper TTS\nTurns the reply text into\nthe J.A.R.V.I.S. voice", "tts", 8.8, True)
box(ax, 3, 14, 16, 14, "Echo Show speaker\nPlays the reply, then the\nmic closes until the next\n\"Jarvis\"", "device", 8.6, True)
arrow(ax, (66, 38), (38.5, 24), "", rad=0.1)
arrow(ax, (86, 38), (38.5, 20), "", rad=0.15)
arrow(ax, (22.5, 21), (19, 21), "~0.75-1.4 s", toff=(0, 2.4))

box(ax, 50, 8, 47, 14, "Interaction log (local only)\nEvery request stores audio, transcript, STT engine, voice score,\nhandler (local intent or LLM), reply and per-stage timings.\nSlow or failed requests are auto-flagged for the nightly review.", "store", 8.8)
arrow(ax, (56, 38), (62, 22), "", dashed=True)
save(fig, "03_voice_request_flow")

# ---------------------------------------------------------------- 4. voice lock
fig, ax = canvas(14, 11, "Jarvis - Voice Lock (Speaker Check) Flow",
                 "Only the enrolled voice can give spoken commands. Typed commands use the Home Assistant login instead.")
box(ax, 36, 82, 28, 8, "Audio of the request arrives at voice-gate", "device", 9.5, True)
box(ax, 36, 68, 28, 8, "Voice lock enabled and\na voiceprint enrolled?", "gate", 9.5)
arrow(ax, (50, 82), (50, 76))
box(ax, 4, 68, 24, 8, "No: pass through\n(still scored for the log)", "store", 9)
arrow(ax, (36, 72), (28, 72), "no")
box(ax, 36, 53, 28, 9, "Compute ECAPA-TDNN speaker\nembedding, compare with the\nvoiceprint (cosine similarity)", "gate", 9)
arrow(ax, (50, 68), (50, 62), "yes")
box(ax, 36, 39, 28, 8, "Score >= threshold (0.35)?", "gate", 9.5)
arrow(ax, (50, 53), (50, 47))
box(ax, 70, 46, 27, 12, "TV / other voices in the room?\nMulti-voice mode scans short\nwindows and keeps only the\nparts that match your voice", "gate", 8.6)
arrow(ax, (64, 57), (70, 54), "mixed audio", dashed=True, toff=(0, 2.4))
box(ax, 70, 30, 27, 10, "Rejected\nReturn \"voice authentication\nrejected\"; audio is NOT sent\nto Whisper or the LLM", "bad", 8.8, True)
arrow(ax, (64, 42), (70, 36), "no", toff=(0, 2.2))
box(ax, 70, 14, 27, 9, "HA intent JarvisVoiceRejected\nreplies with empty text\n-> nothing is spoken", "bad", 8.8)
arrow(ax, (83.5, 30), (83.5, 23))
box(ax, 4, 39, 26, 8, "Accepted", "ok", 10, True)
arrow(ax, (36, 43), (30, 43), "yes")
box(ax, 4, 24, 26, 9, "Speech-to-Phrase, else\nfaster-whisper -> transcript", "stt", 9)
arrow(ax, (17, 39), (17, 33))
arrow(ax, (16, 68), (16, 47), "", dashed=True)
box(ax, 4, 9, 26, 9, "Home Assistant handles\nthe command normally", "ha", 9)
arrow(ax, (17, 24), (17, 18))
box(ax, 36, 12, 28, 12, "Enrollment (one time)\nOpen the /enroll/ page (basic auth),\nrecord a few phrases in your voice.\nOnly the voiceprint is kept.", "store", 8.8)
save(fig, "04_voice_lock_flow")

# ---------------------------------------------------------------- 5. self-correction
fig, ax = canvas(14, 10.5, "Jarvis - Nightly Self-Correction (3:00 AM Pacific)",
                 "Safe, small, reversible fixes only. No model is retrained or fine-tuned.")
box(ax, 35, 82, 30, 8, "systemd timer starts\njarvis-selfcorrect.py", "store", 9.5, True)
box(ax, 35, 69, 30, 8, "Read the last 14 days of the\ninteraction log and flags", "store", 9.5)
arrow(ax, (50, 82), (50, 77))
box(ax, 3, 50, 29, 12, "1. Missed phrasings\nA phrase failed twice, and each\ntime a retry within 30 s worked\n-> add it as a custom sentence", "ok", 8.6)
box(ax, 35.5, 50, 29, 12, "2. Wake-word aliases\nA misheard first word that\nsounds like \"Jarvis\" seen twice\n-> add to the strip list", "ok", 8.6)
box(ax, 68, 50, 29, 12, "3. Voice threshold\nNudge toward your genuine\nscores, max 0.03 per night,\nkept between 0.30 and 0.60", "ok", 8.6)
for x in (17.5, 50, 82.5):
    arrow(ax, (50, 69), (x, 62))
box(ax, 3, 32, 29, 11, "Anything else\n(odd failures, device issues)\n-> written to suggestions.md\nfor a human to review", "bad", 8.6)
arrow(ax, (17.5, 50), (17.5, 43), "", dashed=True)
box(ax, 35.5, 32, 61.5, 11, "Before any change: back up the affected files (backups/<timestamp>/)\nand write what changed to changelog.md", "store", 9)
for x in (50, 82.5):
    arrow(ax, (x, 50), (x, 43))
box(ax, 35.5, 16, 29, 10, "Reload\nHA sentences reloaded,\nSpeech-to-Phrase retrained,\nvoice-gate settings reloaded", "ha", 8.6)
arrow(ax, (60, 32), (52, 26))
box(ax, 68, 16, 29, 10, "Undo anytime\njarvis-selfcorrect-revert.sh\n[last | STAMP | list]", "gate", 9)
arrow(ax, (82.5, 32), (82.5, 26), dashed=True)
save(fig, "05_self_correction_flow")

# ---------------------------------------------------------------- 6. docker services
fig, ax = canvas(15, 9, "Jarvis - Docker Services and Ports",
                 "Speech services listen on localhost only; Home Assistant is reachable on the LAN.")
rows = [
    ("homeassistant", "ghcr.io/home-assistant/home-assistant", ":8123 (LAN + tailnet)", "Brain: intents, devices, pipeline", "ha"),
    ("voice-gate", "built locally (voice-gate/Dockerfile)", "127.0.0.1:10310 / 10311 / 10312", "Voice lock, STT router, log, enroll page", "gate"),
    ("wyoming-speech-to-phrase", "rhasspy/wyoming-speech-to-phrase", "127.0.0.1:10301", "Fast command speech-to-text", "stt"),
    ("wyoming-whisper", "rhasspy/wyoming-whisper", "127.0.0.1:10300", "Open-ended speech-to-text", "stt"),
    ("wyoming-piper", "rhasspy/wyoming-piper", "127.0.0.1:10200", "Text-to-speech (J.A.R.V.I.S. voice)", "tts"),
    ("wyoming-openwakeword", "rhasspy/wyoming-openwakeword", ":10400", "Wake word for future satellites", "stt"),
    ("ollama", "ollama/ollama", "127.0.0.1:11434", "Local LLM for open questions", "llm"),
    ("matter-server", "python-matter-server", "host network", "Matter devices (TV light)", "ext"),
    ("tailscale-home", "tailscale/tailscale", "Funnel 443 (optional)", "Remote HTTPS access", "store"),
]
y = 84
ax.text(4, y, "Container", fontsize=10, fontweight="bold"); ax.text(27, y, "Image", fontsize=10, fontweight="bold")
ax.text(56, y, "Port", fontsize=10, fontweight="bold"); ax.text(77, y, "Job", fontsize=10, fontweight="bold")
for name, img, port, job, k in rows:
    y -= 8.3
    fc, ec = C[k]
    ax.add_patch(FancyBboxPatch((2.5, y - 3), 95, 6.6, boxstyle="round,pad=0.2,rounding_size=0.8", fc=fc, ec=ec, lw=1.2))
    ax.text(4, y, name, fontsize=9.5, va="center", fontweight="bold")
    ax.text(27, y, img, fontsize=9, va="center")
    ax.text(56, y, port, fontsize=9, va="center")
    ax.text(77, y, job, fontsize=9, va="center")
save(fig, "06_docker_services")
