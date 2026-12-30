# Echo Show Media: AirPlay 2, Now Playing, Apple Music Playlists, Bluetooth, and YouTube

This guide covers the local, zero-cost media setup for the bedroom Echo Show 5 running TECHO5 Linux (`v1.6.91`) paired with Home Assistant and the Beelink server.

## Overview

| Feature | Implementation | Status |
|---|---|---|
| **AirPlay 2 Audio** | Native TECHO5 receiver (`switch.bedroom_jarvis_airplay`, `switch.bedroom_jarvis_airplay_2`, `switch.bedroom_jarvis_airplay_sets_the_volume`) | Active |
| **Now Playing Screen** | Native TECHO5 Full-Page Now Playing (`select.bedroom_jarvis_now_playing = Full page`) layering automatically over `jarvis-ui` | Active |
| **Apple Music Voice Playlists (Shuffle)** | Local **Music Assistant** Docker server (Sendspin auto-connected to Echo Show) + HA `packages/jarvis_media.yaml` intents, with HA Companion App iOS Shortcut fallback | Active: Apple Music synced and Home Assistant connected; playlist intent targets `media_player.bedroom_jarvis` |
| **Bluetooth A2DP Sink** | Native TECHO5 `switch.bedroom_jarvis_bluetooth_phone` (on-demand 2-minute pairing window via voice or HA) | Active |
| **YouTube on Echo Show** | Native TECHO5 H.264 720p Video (`switch.bedroom_jarvis_video`, `esphome.jarvis_play_video`) + local LAN-only `jarvis-youtube-bridge.service` (`yt-dlp` + `deno`) | Active |

## Privacy & Network Posture

- **LAN-only:** AirPlay 2, Bluetooth, DLNA, Music Assistant (`:8095`), and `jarvis-youtube-bridge` (`:8787`) are strictly local LAN services and are **never** exposed on Tailscale Funnel or the public internet.
- **No cloud STT/TTS:** Voice intents run through the local `voice-gate` + `speech-to-phrase` + Whisper + Home Assistant pipeline.
- **Bounded storage & memory:** Music Assistant is capped at `512 MiB` RAM with data on SSD; `jarvis-youtube-bridge` is capped at `256 MiB` RAM and keeps at most 3 cached MP4 files (max 200 MB each).

## AirPlay 2 & Speaker Name Note

- TECHO5 advertises AirPlay 2 (`_airplay._tcp`, `_raop._tcp`), Bluetooth, and DLNA using `config.Get().Device.Name` (`Jarvis`, which remains the chosen name). TECHO5 does not expose a separate speaker-name entity in Home Assistant.
- Renaming the device name inside TECHO5 changes the ESPHome node/action prefix (`esphome.jarvis_*`), so keeping `Jarvis` preserves all existing automations and scripts.
- **AirPlay 2 vs Classic AirPlay:** With `switch.bedroom_jarvis_airplay_2` **ON**, your iPhone can group the Echo Show with other AirPlay 2 speakers (e.g., Apple TV). Turning `switch.bedroom_jarvis_airplay_2` **OFF** switches to Classic AirPlay, which enables two-way Play/Pause/Next/Previous control from the Echo Show touchscreen and Home Assistant back to your iPhone.

## One-Time Setup on Your iPhone / Browser (Home Wi-Fi)

1. **AirPlay 2 (ready now):** Open Apple Music on your iPhone → tap the AirPlay icon → select **Jarvis**.
2. **Bluetooth (ready now):** Say *"Hey Jarvis, connect my phone"* (opens a 2-minute pairing window), then select **Jarvis** in iPhone Settings → Bluetooth.
3. **Hands-free Apple Music voice playlists ("Hey Jarvis, play my <name> playlist on shuffle"):**
   - Apple Music has been added to Music Assistant at `http://<BEELINK_LAN_IP>:8095`. No paid Apple Developer account is required; the Apple Music authorization lasts about 180 days.
   - Wait for the initial library sync to finish and check **Library → Playlists** in Music Assistant.
   - Home Assistant is connected to Music Assistant (added Dec 30, 2026). The Echo appears as `media_player.bedroom_jarvis`. If the integration ever needs to be added again: on home Wi-Fi, open Home Assistant at `http://<BEELINK_LAN_IP>:8123` → **Settings → Devices & Services → Add Integration → Music Assistant**, enter `http://<BEELINK_LAN_IP>:8095`, sign in with the local Music Assistant account, and approve.
   - Verify that the Music Assistant player for **Jarvis** appears in Home Assistant. Playlist commands then play through `music_assistant.play_media` with shuffle and target only Jarvis.
   - *(Optional fallback if Home Assistant is not connected)*: Create an Apple Shortcut named `JarvisPlayAppleMusic` that splits Shortcut Input by `|`, gets the playlist from Apple Music, sets Playback Destination to **Jarvis**, and plays with Shuffle enabled.
4. **YouTube on Echo Show:**
   - Open `http://<BEELINK_LAN_IP>:8787/watch` on home Wi-Fi to paste any YouTube URL or search query, OR create a 2-action iOS Share Sheet Shortcut (**Receive URLs from Share Sheet** → **Get Contents of URL** `POST http://<BEELINK_LAN_IP>:8787/play` with JSON `{"url": Shortcut Input}`).
   - Or say: *"Hey Jarvis, play <topic> on YouTube"*, *"Hey Jarvis, pause the video"*, *"Hey Jarvis, stop the video"*.

## Files Included

- `homeassistant/packages/jarvis_media.yaml` — Home Assistant `rest_command`, scripts, and `intent_script` handlers (sanitized placeholders)
- `homeassistant/custom_sentences/en/jarvis_media.yaml` — Voice sentence templates (wildcard playlist & YouTube slots + playback/Bluetooth/AirPlay controls)
- `speech-to-phrase/custom/en/jarvis_media.yaml` — Fast fixed-phrase sentences for `wyoming-speech-to-phrase`
- `media/music-assistant/docker-compose.yml` — Bounded LAN-only Music Assistant Compose file
- `media/youtube-bridge/server.py` & `systemd/jarvis-youtube-bridge.service` — LAN-only YouTube H.264 720p bridge for TECHO5 `play_video`

## Voice commands

- "Hey Jarvis, play my <playlist name> playlist on shuffle" (optionally add "on Apple Music")
- "Hey Jarvis, shuffle my <playlist name> playlist"
- "Hey Jarvis, pause the music", "resume the music", "next song", "previous song", "stop the music"
- "Hey Jarvis, what song is playing"

The playlist intent currently starts playlists on shuffle whether or not "on shuffle" is spoken.
