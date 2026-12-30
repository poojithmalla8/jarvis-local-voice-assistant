# Echo Show Media: AirPlay 2, Now Playing, Apple Music Playlists, Bluetooth, and YouTube

This guide covers the local, zero-cost media setup for the bedroom Echo Show 5 running TECHO5 Linux (`v1.6.91`) paired with Home Assistant and the Beelink server.

## Overview

| Feature | Implementation | Status |
|---|---|---|
| **AirPlay 2 Audio** | Native TECHO5 receiver (`switch.bedroom_jarvis_airplay`, `switch.bedroom_jarvis_airplay_2`, `switch.bedroom_jarvis_airplay_sets_the_volume`) | Active |
| **Now Playing Screen** | Native TECHO5 Full-Page Now Playing (`select.bedroom_jarvis_now_playing = Full page`) layering automatically over `jarvis-ui` | Active |
| **Apple Music Voice Playlists (Shuffle)** | Local **Music Assistant** Docker server (Sendspin auto-connected to Echo Show) + HA `packages/jarvis_media.yaml` intents, with HA Companion App iOS Shortcut fallback | Ready (requires 1-time Apple Music sign-in in Music Assistant) |
| **Bluetooth A2DP Sink** | Native TECHO5 `switch.bedroom_jarvis_bluetooth_phone` (on-demand 2-minute pairing window via voice or HA) | Active |
| **YouTube on Echo Show** | Native TECHO5 H.264 720p Video (`switch.bedroom_jarvis_video`, `esphome.jarvis_play_video`) + local LAN-only `jarvis-youtube-bridge.service` (`yt-dlp` + `deno`) | Active |

## Privacy & Network Posture

- **LAN-only:** AirPlay 2, Bluetooth, DLNA, Music Assistant (`:8095`), and `jarvis-youtube-bridge` (`:8787`) are strictly local LAN services and are **never** exposed on Tailscale Funnel or the public internet.
- **No cloud STT/TTS:** Voice intents run through the local `voice-gate` + `speech-to-phrase` + Whisper + Home Assistant pipeline.
- **Bounded storage & memory:** Music Assistant is capped at `512 MiB` RAM with data on SSD; `jarvis-youtube-bridge` is capped at `256 MiB` RAM and keeps at most 3 cached MP4 files (max 200 MB each).

## AirPlay 2 & Speaker Name Note

- TECHO5 advertises AirPlay 2 (`_airplay._tcp`, `_raop._tcp`), Bluetooth, and DLNA using `config.Get().Device.Name` (currently `Jarvis`). TECHO5 does not expose a separate speaker-name entity in Home Assistant.
- Renaming the device name inside TECHO5 changes the ESPHome node/action prefix (`esphome.jarvis_*`), so keeping `Jarvis` preserves all existing automations and scripts.
- **AirPlay 2 vs Classic AirPlay:** With `switch.bedroom_jarvis_airplay_2` **ON**, your iPhone can group the Echo Show with other AirPlay 2 speakers (e.g., Apple TV). Turning `switch.bedroom_jarvis_airplay_2` **OFF** switches to Classic AirPlay, which enables two-way Play/Pause/Next/Previous control from the Echo Show touchscreen and Home Assistant back to your iPhone.

## One-Time Setup on Your iPhone / Browser (Home Wi-Fi)

1. **AirPlay 2 (ready now):** Open Apple Music on your iPhone → tap the AirPlay icon → select **Jarvis**.
2. **Bluetooth (ready now):** Say *"Hey Jarvis, connect my phone"* (opens a 2-minute pairing window), then select **Jarvis** in iPhone Settings → Bluetooth.
3. **Hands-free Apple Music voice playlists ("Hey Jarvis, play my <name> playlist on shuffle"):**
   - Open `http://<BEELINK_LAN_IP>:8095` on home Wi-Fi → create your local Music Assistant login.
   - Go to **Settings → Music Providers → Add Provider → Apple Music** and sign in with your Apple ID (no paid Apple Developer account required; token lasts ~180 days).
   - In Home Assistant (`http://<BEELINK_LAN_IP>:8123` → **Settings → Devices & Services → Add Integration → Music Assistant**), enter `http://127.0.0.1:8095` and approve the connection.
   - *(Optional fallback before Music Assistant login)*: Create an Apple Shortcut named `JarvisPlayAppleMusic` that splits Shortcut Input by `|`, gets the playlist from Apple Music, sets Playback Destination to **Jarvis**, and plays with Shuffle enabled.
4. **YouTube on Echo Show:**
   - Open `http://<BEELINK_LAN_IP>:8787/watch` on home Wi-Fi to paste any YouTube URL or search query, OR create a 2-action iOS Share Sheet Shortcut (**Receive URLs from Share Sheet** → **Get Contents of URL** `POST http://<BEELINK_LAN_IP>:8787/play` with JSON `{"url": Shortcut Input}`).
   - Or say: *"Hey Jarvis, play <topic> on YouTube"*, *"Hey Jarvis, pause the video"*, *"Hey Jarvis, stop the video"*.

## Files Included

- `homeassistant/packages/jarvis_media.yaml` — Home Assistant `rest_command`, scripts, and `intent_script` handlers (sanitized placeholders)
- `homeassistant/custom_sentences/en/jarvis_media.yaml` — Voice sentence templates (wildcard playlist & YouTube slots + playback/Bluetooth/AirPlay controls)
- `speech-to-phrase/custom/en/jarvis_media.yaml` — Fast fixed-phrase sentences for `wyoming-speech-to-phrase`
- `media/music-assistant/docker-compose.yml` — Bounded LAN-only Music Assistant Compose file
- `media/youtube-bridge/server.py` & `systemd/jarvis-youtube-bridge.service` — LAN-only YouTube H.264 720p bridge for TECHO5 `play_video`
