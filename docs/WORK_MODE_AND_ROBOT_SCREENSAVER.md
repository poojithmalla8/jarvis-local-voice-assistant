# Jarvis Work Mode & Idle Robot Companion Screensaver

100% local, zero-cost focus companion for the Beelink + Echo Show 5 (TECHO5), inspired by "Beep":

- **Idle Robot Companion Screensaver:** When the Echo Show 5 screen is on and idle, glowing rounded robot eyes smoothly follow anyone sitting at or moving around your desk using the Beelink's USB webcam (`/dev/video0`), with natural blinks and synced user-blink hints.
- **Jarvis Work Mode (25:00 Pomodoro):** Voice-activated focus mode with live focus-state expressions (`FOCUSED`, `LOOKING AWAY`, `MOVEMENT`, `AWAY`), a live annotated webcam preview box, a 25-minute Pomodoro timer with TECHO5 keep-awake, a 5-minute celebration break prompt on completion, and persistent daily forfeit/completion analytics.
- **Strict Bedtime / Screen-Off Safety:** Both `jarvis-workmode-vision.service` and `jarvis-ui` watch `light.bedroom_jarvis_screen`. Whenever the screen is off, the robot screensaver pauses all rendering and `jarvis-workmode-vision.service` closes `/dev/video0` so the webcam LED turns off and CPU drops to ~0%.

---

## Architecture

```
NexiGo N60 FHD USB Webcam (/dev/video0)
   │
   ▼  (V4L2 640x360 -> 480x270, ~7 FPS when screen is on, released when screen is off)
jarvis-workmode-vision.service (Beelink, Python + OpenCV 4.x, port :8786 LAN/loopback only)
   ├── Haar frontal + profile face detection + eye-blink hints
   ├── Frame-diff motion centroid fallback (tracks movement around desk)
   ├── Exponential moving average gaze smoothing: (gaze_x, gaze_y) in [-1.0, +1.0]
   ├── Annotated 280x168 JPEG preview (/preview.jpg) + JSON state (/state)
   └── 25m Pomodoro + 5m Break + daily forfeit/completion persistence (stats.json, midnight PT reset)
          │
          ├── Syncs to Home Assistant (127.0.0.1:8123)
          │     ├── input_boolean.jarvis_work_mode_active
          │     ├── input_number.jarvis_work_mode_forfeits_today
          │     ├── input_number.jarvis_work_mode_completed_today
          │     └── input_text.jarvis_work_mode_status
          │
          └── Polled over local Wi-Fi by Echo Show 5 TECHO5 add-on (jarvis-ui v0.2.0)
                ├── Mode 1: Idle Robot Companion Screensaver (default when awake & idle)
                ├── Mode 2: Jarvis Work Mode (eyes + live preview + 25:00 timer + forfeit footer)
                └── Mode 3: Full Jarvis Dashboard (auto-returns to Robot Screensaver after 45s)
```

---

## Services & Endpoints

| Component | Location | Port / Path |
|---|---|---|
| Vision & Pomodoro daemon | `workmode/jarvis-workmode-vision.py` (`jarvis-workmode-vision.service`) | `:8786` (`/health`, `/state`, `/preview.jpg`, `/workmode/start`, `/workmode/forfeit`, `/workmode/break`, `/workmode/stats`) |
| Persistent daily analytics | `/mnt/ssd/voice-assistant/workmode/stats.json` | Keyed by `YYYY-MM-DD` (`America/Los_Angeles`) |
| Echo Show TECHO5 add-on | `echo-show/jarvis-ui/` (`v0.2.0`) | Polls `JARVIS_VISION_URL` (default `http://192.168.1.195:8786`) |
| Home Assistant package | `homeassistant/packages/jarvis_work_mode.yaml` | Helpers, `rest_command`, completion announcement script, `intent_script` |
| Voice grammar | `homeassistant/custom_sentences/en/work_mode.yaml` & `speech-to-phrase/custom/en/work_mode.yaml` | Fast local Speech-to-Phrase + Assist intents |

---

## Voice Commands

All Work Mode commands are fast local intents and pass through `voice-gate`'s basic command allowlist:

- **Start Work Mode (25:00):** `"Jarvis, activate work mode"`, `"start work mode"`, `"enter work mode"`, `"begin work mode"`, `"work mode on"`, `"start another work session"`
- **Forfeit / Exit Early:** `"Jarvis, exit work mode"`, `"stop work mode"`, `"quit work mode"`, `"cancel work mode"`, `"end work mode"`, `"forfeit work mode"`
- **Daily Analytics / Status:** `"Jarvis, work mode status"`, `"work mode stats"`, `"how many times did I forfeit work mode today"`
- **Break:** `"Jarvis, take a break"`

---

## Privacy & Hardware Isolation

- **100% local:** OpenCV Haar cascades and motion tracking run entirely on the Beelink CPU; no frames ever leave the LAN.
- **No conflict with Away Guard:** `jarvis-away-guard.service` reads the Echo Show camera via Home Assistant, while `jarvis-workmode-vision.service` reads the Beelink USB webcam (`/dev/video0`).
- **IP allowlist:** Port `:8786` only accepts loopback, RFC1918 LAN, and Tailscale CGNAT addresses.
- **Graceful camera fallback:** If `/dev/video0` is unplugged, the service stays up and switches to gentle synthetic idle glances so `jarvis-ui` never crashes.
