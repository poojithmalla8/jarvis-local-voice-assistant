# Away Guard - local bedroom person detection for Away Mode

100% local on the Beelink. No cloud, no external AI, free.

## What it does

1. You say **"Hey Jarvis, activate away mode"**. Home Assistant turns on
   `input_boolean.jarvis_away_mode`.
2. `jarvis-away-guard.service` sees the change over the Home Assistant
   WebSocket (it uses ~0% CPU while Away Mode is off and never reads the camera).
3. It waits **60 seconds** so you can walk out. If Away Mode is turned off during
   those 60 seconds, it never arms.
4. It reads a snapshot from the Echo Show camera through Home Assistant
   (`/api/camera_proxy/camera.bedroom_jarvis_camera`) about every 2 seconds and
   runs **YOLOv8n** (ONNX Runtime, CPU, ~60 ms per frame) to look for people.
5. If a person is seen in **2 frames in a row** (confidence >= 0.45):
   - an annotated **snapshot (.jpg)** and an **event clip (.mp4, H.264, ~18 s,
     including ~4 s before the detection)** are saved in
     `/mnt/ssd/voice-assistant/away-guard/{snapshots,clips}/`;
   - both are copied to **Nextcloud `Bedroom-Alerts/`** and Nextcloud is
     rescanned so they show up in the Nextcloud app right away;
   - your iPhone gets a Home Assistant push notification:
     **"Bedroom Alert - Someone is in your bedroom (HH:MM AM/PM PT)"**;
   - if `sms.env` is filled in, a free T-Mobile email-to-SMS text is sent too;
   - `input_text.jarvis_away_last_alert` is updated in Home Assistant.
6. Further alerts wait at least **120 seconds** (cooldown).
7. **"Hey Jarvis, deactivate away mode"** turns it off: monitoring stops at once.
8. Snapshots and clips older than **15 days** are deleted automatically, both
   locally and in Nextcloud (then Nextcloud is rescanned).

Video is **never recorded continuously**. Clips are only made for a confirmed
person event while Away Mode is on.

The Echo Show camera already delivers live snapshots to Home Assistant while all
of its camera switches are off, so Away Guard does not turn any camera switch on.
Keep the **physical camera shutter open** when you leave, otherwise the picture
is black and nobody can be detected.

## Files

| File | Purpose |
|---|---|
| `jarvis-away-guard.py` | The guard service |
| `detector.py` | YOLOv8n ONNX person detector (class 0 only) |
| `test_detector.py` | Runs the detector on images and prints ms/frame |
| `sms.env.example` | Template for optional email-to-SMS |
| `../systemd/jarvis-away-guard.service` | systemd unit |
| `../homeassistant/packages/jarvis_away_mode.yaml` | Helpers + voice actions |
| `../homeassistant/custom_sentences/en/away_mode.yaml` | Voice phrases |

## Install

```bash
sudo apt install ffmpeg python3-venv
cd ~/src/voice-assistant/away-guard
python3 -m venv venv
./venv/bin/pip install onnxruntime numpy pillow websockets
mkdir -p models
curl -L -o models/yolov8n.onnx https://huggingface.co/Kalray/yolov8/resolve/main/yolov8n.onnx
mkdir -p /mnt/ssd/voice-assistant/away-guard/{snapshots,clips}
sudo cp ../../systemd/jarvis-away-guard.service /etc/systemd/system/   # adjust path
sudo systemctl daemon-reload
sudo systemctl enable --now jarvis-away-guard
```

The service reads the Home Assistant token from the `HASS_TOKEN=` line of
`~/pi-setup/voice-gate-token.txt` (never committed). The user running it must be
able to run `docker exec` on the Nextcloud container.

## Optional SMS (T-Mobile email-to-SMS)

```bash
cp sms.env.example /mnt/ssd/voice-assistant/away-guard/sms.env
chmod 600 /mnt/ssd/voice-assistant/away-guard/sms.env
# fill in SMTP_USER, SMTP_APP_PASSWORD (a Gmail App Password) and SMS_TO=<10 digits>@tmomail.net
./venv/bin/python jarvis-away-guard.py --test-sms
```

If `sms.env` is missing or incomplete, SMS is skipped and the iPhone push still works.

## Useful commands

```bash
journalctl -u jarvis-away-guard -f          # watch what the guard does
./venv/bin/python jarvis-away-guard.py --purge-now   # run the 15-day cleanup now
```
