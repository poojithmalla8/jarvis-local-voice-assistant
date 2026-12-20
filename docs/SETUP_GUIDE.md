# Setup guide - build Jarvis from scratch

This guide rebuilds the whole system on a fresh mini PC. Read each step, run the
commands, and tick it off. Everything used here is free and open source.

> Placeholders used below: `YOUR_USER` (your Linux username), `192.168.1.10`
> (your server's LAN IP), `YOUR-TAILNET` (your Tailscale tailnet name).
> Replace them with your own values.

## 0. What you need

| Item | Notes |
|---|---|
| Mini PC or small server | The original uses a Beelink SEi (i5-8279U, 16 GB RAM). 8 GB RAM minimum. |
| Ubuntu Server 22.04 / 24.04 | Other Linux distributions work too |
| A USB SSD (optional) | Keeps data and AI models off the system disk (`/mnt/ssd`) |
| Echo Show 5 or any HA voice satellite | The original uses an Echo Show 5 (2nd gen) with TECHO5 firmware |
| Smart lights / TV | WiZ, Govee, Matter, Apple TV, Android TV - whatever you own |
| Same Wi-Fi network | Server and devices must be on the same LAN |

## 1. Install Docker

```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER
# log out and back in, then check:
docker compose version
```

## 2. Get the code and create data folders

```bash
git clone <this-repo-url> ~/src/voice-assistant
cd ~/src/voice-assistant
sudo mkdir -p /mnt/ssd/voice-assistant/{hass,whisper,piper,ollama,openwakeword,speech-to-phrase/{models,train,custom},voice-gate,logs,selfcorrect,matter-server,tailscale-home/{state,config}}
sudo chown -R 1000:1000 /mnt/ssd/voice-assistant/voice-gate /mnt/ssd/voice-assistant/logs
sudo chmod 700 /mnt/ssd/voice-assistant/logs /mnt/ssd/voice-assistant/voice-gate
cp -r speech-to-phrase/custom/. /mnt/ssd/voice-assistant/speech-to-phrase/custom/
```

If you don't have a USB SSD, change `/mnt/ssd/voice-assistant` in
`docker/docker-compose.yml` to a folder of your choice.

## 3. Create the secret files

Secrets are **never** stored in the repo. Create them from the template:

```bash
mkdir -p secrets && chmod 700 secrets
cp .env.example secrets/README.txt   # read the template
```

You need three files (see [.env.example](../.env.example)):

| File | Contents |
|---|---|
| `secrets/speech-to-phrase.env` | `HASS_TOKEN=...` - a Home Assistant **long-lived access token** (created after step 5) |
| `secrets/voice-gate.env` | `HASS_TOKEN=...`, `ENROLL_USER=...`, `ENROLL_PASSWORD=...` (login for the enrollment page) |
| `~/pi-setup/homeassistant.txt` | `username=` and `password=` of the HA owner account, used by the setup scripts |

```bash
chmod 600 secrets/*.env
scripts/write-credentials.sh   # creates ~/pi-setup/homeassistant.txt with a random password if missing
```

Until the tokens exist you can start everything except Speech-to-Phrase and
voice-gate, then come back.

## 4. Start the containers

```bash
cd docker
docker compose build voice-gate
docker compose up -d
docker compose ps
```

Optional Matter support (needed for Matter devices such as the Govee H6099):

```bash
docker compose -f matter-server/docker-compose.yml up -d
```

## 5. Home Assistant first start

1. Open `http://192.168.1.10:8123` in a browser.
2. Create the owner account (use the username/password from `~/pi-setup/homeassistant.txt`).
3. Turn off analytics if asked.
4. Create a token: **Profile → Security → Long-lived access tokens → Create token**.
   Put it in `secrets/speech-to-phrase.env` and `secrets/voice-gate.env`, then
   `docker compose up -d` again.

## 6. Copy the Home Assistant configuration

```bash
sudo cp homeassistant/configuration.yaml /mnt/ssd/voice-assistant/hass/configuration.yaml
sudo mkdir -p /mnt/ssd/voice-assistant/hass/custom_sentences/en /mnt/ssd/voice-assistant/hass/packages
sudo cp homeassistant/custom_sentences/en/*.yaml /mnt/ssd/voice-assistant/hass/custom_sentences/en/
sudo cp homeassistant/packages/*.yaml /mnt/ssd/voice-assistant/hass/packages/
docker restart homeassistant
```

`configuration.yaml` loads `packages/` with
`homeassistant: packages: !include_dir_named packages`.
Check it: **Developer tools → YAML → Check configuration**.

Edit `internal_url` / `external_url` in `configuration.yaml` for your network.

## 7. Local AI model (Ollama) and voice (Piper)

```bash
# base model + the Jarvis variant (qwen2.5:1.5b, 4 CPU threads)
docker exec ollama ollama pull qwen2.5:1.5b
docker exec -i ollama ollama create jarvis -f - < ollama/Modelfile.jarvis

# J.A.R.V.I.S. Piper voices (community voice models)
cd /mnt/ssd/voice-assistant/piper
sudo wget https://huggingface.co/jgkawell/jarvis/resolve/main/en/en_GB/jarvis/high/jarvis-high.onnx -O en_GB-jarvis-high.onnx
sudo wget https://huggingface.co/jgkawell/jarvis/resolve/main/en/en_GB/jarvis/high/jarvis-high.onnx.json -O en_GB-jarvis-high.onnx.json
sudo wget https://huggingface.co/jgkawell/jarvis/resolve/main/en/en_GB/jarvis/medium/jarvis-medium.onnx -O en_GB-jarvis-medium.onnx
sudo wget https://huggingface.co/jgkawell/jarvis/resolve/main/en/en_GB/jarvis/medium/jarvis-medium.onnx.json -O en_GB-jarvis-medium.onnx.json
docker restart wyoming-piper
```

If a download link changes, search Hugging Face for "piper jarvis" voices.
Check the voice license on its model page before sharing recordings.

## 8. Connect the speech services to Home Assistant

In Home Assistant go to **Settings → Devices & services → Add integration → Wyoming Protocol** and add:

| Name | Host | Port |
|---|---|---|
| faster-whisper | 127.0.0.1 | 10300 |
| Speech-to-Phrase | 127.0.0.1 | 10301 |
| Piper | 127.0.0.1 | 10200 |
| openWakeWord | 127.0.0.1 | 10400 |
| voice-gate | 127.0.0.1 | 10310 |

Then add **Ollama** (URL `http://127.0.0.1:11434`) and choose the `jarvis` model.

Or let the script do the Home Assistant side:

```bash
python3 scripts/configure-ha.py        # integrations + Jarvis pipeline
python3 scripts/setup-voice-gate.py    # make the Jarvis pipeline use stt.voice_gate
```

## 9. Create the "Jarvis" assist pipeline

**Settings → Voice assistants → Add assistant**

| Setting | Value |
|---|---|
| Name | Jarvis |
| Speech-to-text | voice-gate (English) |
| Conversation agent | jarvis (Ollama) |
| Text-to-speech | Piper, language `en_GB`, voice `en_GB-jarvis-high` |
| Wake word | openWakeWord - hey_jarvis |
| **Prefer handling commands locally** | **On** (very important for speed) |

Make it the preferred assistant.

## 10. Add your devices

| Device | Integration | Notes |
|---|---|---|
| WiZ bulbs | **WiZ** (auto-discovered) | Rename to *Bedroom light 1*, *Bedroom light 2* |
| Govee floor lamps | **Govee lights local** | Turn on "LAN Control" in the Govee app first |
| Govee H6099 TV light | **Matter** (needs matter-server) | Pair with the Matter setup code from the Govee app |
| Apple TV 4K | **Apple TV** | Enter the PIN shown on the TV |
| TCL / Android TV | **Android TV Remote** | Enter the PIN shown on the TV |
| Bluetooth | **Bluetooth** | The compose file passes the host D-Bus socket to HA |
| Fitbit / Google Health | **Google Health** | Optional, for steps/sleep commands |

Put the devices in an area (for example *Bedroom*). Then **edit
`packages/jarvis_devices.yaml`** so every `entity_id` matches *your* entity IDs
(**Developer tools → States** shows them). Watch out for swapped names - see
[TROUBLESHOOTING.md](TROUBLESHOOTING.md).

Replace the TV's MAC address in the Wake-on-LAN `shell_command`
(`AABBCCDDEEFF` placeholder) with your TV's MAC if you want "turn on the TV" to
wake it.

## 11. Echo Show 5 as the Jarvis satellite

1. Convert the Echo Show 5 to **TECHO5** following the TECHO5 project guide
   (community firmware; this can brick the device if done wrong, so read first).
2. In Home Assistant, the Echo appears as an **ESPHome** device named *Jarvis*.
3. On the Echo's device page set:
   - **Assistant** → Jarvis
   - **Wake word** → Hey Jarvis / Jarvis
   - **Follow-ups in a row** → 0 (prevents TV/room noise from starting a new turn)
4. Optional: build the custom screen from `echo-show/jarvis-ui/` as a TECHO5 add-on.

Any other Home Assistant satellite (ESP32-S3-BOX, HA Voice PE, a phone) works too.

## 12. Voice lock enrollment

1. Open the enrollment page: `http://127.0.0.1:10311/enroll/` on the server, or
   `https://home.YOUR-TAILNET.ts.net/enroll/` if you set up Funnel.
2. Log in with `ENROLL_USER` / `ENROLL_PASSWORD`.
3. Record the requested phrases in your normal voice, then finish enrollment.
4. Turn **voice lock** on and keep the threshold at **0.35** to start.
5. Test with `python3 scripts/test-voice-lock.py` (uses temporary synthetic
   voices and restores your enrollment afterwards).

## 13. Nightly self-correction timer

```bash
sudo cp systemd/jarvis-selfcorrect.service systemd/jarvis-selfcorrect.timer /etc/systemd/system/
sudo sed -i "s/YOUR_USER/$USER/" /etc/systemd/system/jarvis-selfcorrect.service
sudo systemctl daemon-reload
sudo systemctl enable --now jarvis-selfcorrect.timer
systemctl list-timers jarvis-selfcorrect.timer
```

The script uses `sudo` for files owned by root; give it permission or run it as root.

## 14. Optional: remote access with Tailscale Funnel

The `tailscale-home` container is a separate Tailscale node that publishes Home
Assistant (`/`) and the enrollment page (`/enroll/`) over HTTPS.

```bash
cd docker
docker compose logs -f tailscale-home   # open the login URL it prints, once
```

Funnel makes the page reachable from the internet, so keep strong passwords and
turn on Home Assistant two-factor login (**Profile → Security**).
If you don't need remote access, remove the `tailscale-home` service.

## 15. Check everything works

```bash
python3 scripts/test-wyoming.py      # Piper + Whisper smoke test
python3 scripts/test-stt.py 10301    # Speech-to-Phrase timing
python3 scripts/voice-e2e.py         # full pipeline timing with synthesized speech
python3 scripts/benchmark-ollama.py  # compare local AI models
```

Then try the commands in [VOICE_COMMANDS.md](VOICE_COMMANDS.md).

## 16. Optional: Beelink health healer

```bash
sudo cp maintenance/beelink-healer.py /usr/local/bin/ && sudo chmod +x /usr/local/bin/beelink-healer.py
sudo cp maintenance/beelink-healer.service maintenance/beelink-healer.timer /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now beelink-healer.timer
```

Edit the drive UUIDs in the script (`lsblk -o NAME,UUID,MOUNTPOINT`) first.
