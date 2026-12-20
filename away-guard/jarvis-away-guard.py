#!/usr/bin/env python3
"""Jarvis Away Guard - 100% local bedroom person detector for Away Mode.

Runs on the Beelink only. No cloud, no external AI.

* Idle (Away Mode OFF): holds one Home Assistant WebSocket subscription and uses
  ~0% CPU. The camera is never polled and nothing is recorded.
* "Hey Jarvis, activate away mode" turns on input_boolean.jarvis_away_mode.
  After a 60 s exit grace period the guard starts reading snapshots from
  camera.bedroom_jarvis_camera through Home Assistant (local) about every 2 s
  and runs a local YOLOv8n person detector (ONNX Runtime, CPU).
* 2 consecutive frames with a person (confidence >= 0.45) => alert:
    - annotated .jpg snapshot + ~18 s H.264 .mp4 event clip (with ~4 s pre-roll)
      saved to /mnt/ssd/voice-assistant/away-guard/{snapshots,clips}
    - both copied into Nextcloud  <user>/files/Bedroom-Alerts/  (+ occ files:scan)
    - Home Assistant push notification to the iPhone (notify.mobile_app_...)
    - optional email-to-SMS (T-Mobile tmomail.net) if sms.env is configured
    - input_text.jarvis_away_last_alert updated in Home Assistant
  120 s cooldown between alerts. Clips are ONLY recorded for an alert event.
* Away Mode OFF: polling stops immediately.
* Snapshots/clips older than 15 days are deleted locally and in Nextcloud.
"""
from __future__ import annotations

import asyncio
import collections
import json
import logging
import os
import shutil
import smtplib
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo
from email.message import EmailMessage
from pathlib import Path

import websockets

sys.path.insert(0, str(Path(__file__).resolve().parent))
from detector import PersonDetector, annotate, decode  # noqa: E402

# ---------------------------------------------------------------- settings
HA_URL = os.environ.get("HA_URL", "http://127.0.0.1:8123")
TOKEN_FILE = Path(os.environ.get("HA_TOKEN_FILE", str(Path.home() / "pi-setup/voice-gate-token.txt")))
AWAY_ENTITY = "input_boolean.jarvis_away_mode"
LAST_ALERT_ENTITY = "input_text.jarvis_away_last_alert"
CAMERA = "camera.bedroom_jarvis_camera"
NOTIFY_SERVICE = os.environ.get("NOTIFY_SERVICE", "mobile_app_your_iphone")

GRACE_SECONDS = float(os.environ.get("GRACE_SECONDS", "60"))
POLL_SECONDS = float(os.environ.get("POLL_SECONDS", "2"))
CONF = float(os.environ.get("PERSON_CONF", "0.45"))
CONFIRM_FRAMES = int(os.environ.get("CONFIRM_FRAMES", "2"))
COOLDOWN_SECONDS = float(os.environ.get("COOLDOWN_SECONDS", "120"))
PREROLL_SECONDS = 4.0
POSTROLL_SECONDS = 14.0
CLIP_FPS = 2
RETENTION_DAYS = float(os.environ.get("RETENTION_DAYS", "15"))
DARK_MEAN = 12.0  # below this average brightness the frame is treated as "shutter closed / no signal"

BASE = Path(os.environ.get("AWAY_GUARD_DATA", "/mnt/ssd/voice-assistant/away-guard"))
SNAP_DIR = BASE / "snapshots"
CLIP_DIR = BASE / "clips"
SMS_ENV = BASE / "sms.env"
MODEL = Path(__file__).resolve().parent / "models" / "yolov8n.onnx"

NC_CONTAINER = os.environ.get("NC_CONTAINER", "nextcloud_app")
NC_USER = os.environ.get("NC_USER", "your_nextcloud_user")
NC_FOLDER = "Bedroom-Alerts"
NC_DATA = f"/data/nextcloud/{NC_USER}/files/{NC_FOLDER}"

LOG = logging.getLogger("away-guard")


def load_token() -> str:
    for line in TOKEN_FILE.read_text().splitlines():
        if line.startswith("HASS_TOKEN="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("HASS_TOKEN not found in token file")


TOKEN = load_token()


# ---------------------------------------------------------------- HA helpers
def ha_request(method: str, path: str, body: dict | None = None, timeout: float = 20) -> tuple[int, bytes]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(HA_URL + path, data=data, method=method,
                                 headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def ha_state(entity: str) -> str | None:
    code, body = ha_request("GET", f"/api/states/{entity}")
    if code != 200:
        return None
    return json.loads(body).get("state")


def ha_call(domain: str, service: str, data: dict) -> bool:
    code, body = ha_request("POST", f"/api/services/{domain}/{service}", data)
    if code != 200:
        LOG.warning("HA service %s.%s failed: HTTP %s %s", domain, service, code, body[:200])
    return code == 200


def fetch_snapshot() -> bytes | None:
    code, body = ha_request("GET", f"/api/camera_proxy/{CAMERA}", timeout=15)
    if code != 200 or not body.startswith(b"\xff\xd8"):
        LOG.warning("snapshot failed: HTTP %s (%d bytes)", code, len(body))
        return None
    return body


LOCAL_TZ = ZoneInfo("America/Los_Angeles")


def now_local() -> datetime:
    # The Beelink clock runs in UTC; always report Pacific time.
    return datetime.now(LOCAL_TZ)


def fmt_time(dt: datetime) -> str:
    return dt.strftime("%I:%M %p").lstrip("0") + " PT"


# ---------------------------------------------------------------- storage
def ensure_nc_folder() -> bool:
    r = subprocess.run(["docker", "exec", "-u", "www-data", NC_CONTAINER, "mkdir", "-p", NC_DATA],
                       capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        LOG.warning("Nextcloud mkdir failed: %s", r.stderr.strip()[:200])
    return r.returncode == 0


def nc_scan() -> None:
    r = subprocess.run(["docker", "exec", "-u", "www-data", NC_CONTAINER, "php", "occ", "files:scan",
                        f"--path=/{NC_USER}/files/{NC_FOLDER}", "-q"], capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        LOG.warning("Nextcloud files:scan failed: %s", (r.stderr or r.stdout).strip()[:200])
    else:
        LOG.info("Nextcloud Bedroom-Alerts rescanned")


def copy_to_nextcloud(path: Path) -> bool:
    try:
        if not ensure_nc_folder():
            return False
        r = subprocess.run(["docker", "cp", str(path), f"{NC_CONTAINER}:{NC_DATA}/{path.name}"],
                           capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            LOG.warning("docker cp to Nextcloud failed: %s", r.stderr.strip()[:200])
            return False
        subprocess.run(["docker", "exec", "-u", "root", NC_CONTAINER, "chown", "www-data:www-data",
                        f"{NC_DATA}/{path.name}"], capture_output=True, timeout=60)
        subprocess.run(["docker", "exec", "-u", "root", NC_CONTAINER, "chmod", "644",
                        f"{NC_DATA}/{path.name}"], capture_output=True, timeout=60)
        return True
    except Exception as e:  # noqa: BLE001
        LOG.warning("Nextcloud copy error: %s", e)
        return False


def purge_old() -> None:
    cutoff = time.time() - RETENTION_DAYS * 86400
    removed = 0
    for d in (SNAP_DIR, CLIP_DIR):
        if not d.exists():
            continue
        for f in d.iterdir():
            if f.is_file() and f.suffix.lower() in (".jpg", ".mp4") and f.stat().st_mtime < cutoff:
                try:
                    f.unlink()
                    removed += 1
                except OSError as e:
                    LOG.warning("purge %s: %s", f, e)
    nc_removed = 0
    try:
        r = subprocess.run(["docker", "exec", "-u", "www-data", NC_CONTAINER, "sh", "-c",
                            f"test -d '{NC_DATA}' && find '{NC_DATA}' -maxdepth 1 -type f \\( -name '*.jpg' -o -name '*.mp4' \\) -mtime +{int(RETENTION_DAYS)} -print -delete || true"],
                           capture_output=True, text=True, timeout=120)
        nc_removed = len([l for l in r.stdout.splitlines() if l.strip()])
    except Exception as e:  # noqa: BLE001
        LOG.warning("Nextcloud purge error: %s", e)
    if removed or nc_removed:
        LOG.info("retention: removed %d local and %d Nextcloud file(s) older than %d days", removed, nc_removed, int(RETENTION_DAYS))
    if nc_removed:
        nc_scan()


def encode_clip(frames: list[tuple[float, bytes]], out: Path) -> bool:
    """Encode JPEG frames to H.264 mp4. Uses the real capture timing."""
    if not frames:
        return False
    with tempfile.TemporaryDirectory(prefix="awayguard-") as tmp:
        lines = []
        for i, (t, jpg) in enumerate(frames):
            p = Path(tmp) / f"f{i:04d}.jpg"
            p.write_bytes(jpg)
            dur = (frames[i + 1][0] - t) if i + 1 < len(frames) else 1.0 / CLIP_FPS
            dur = min(max(dur, 0.1), 3.0)
            lines.append(f"file '{p}'\nduration {dur:.3f}")
        lines.append(f"file '{Path(tmp) / f'f{len(frames) - 1:04d}.jpg'}'")
        lst = Path(tmp) / "list.txt"
        lst.write_text("\n".join(lines) + "\n")
        tmp_out = out.with_suffix(".tmp.mp4")
        cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0",
               "-i", str(lst), "-vf", f"fps={CLIP_FPS},scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-movflags", "+faststart", str(tmp_out)]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if r.returncode != 0 or not tmp_out.exists():
            LOG.warning("ffmpeg failed: %s", r.stderr.strip()[:300])
            return False
        tmp_out.replace(out)
        return True


# ---------------------------------------------------------------- SMS (optional)
def load_sms_env() -> dict:
    cfg: dict[str, str] = {}
    if SMS_ENV.exists():
        for line in SMS_ENV.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            cfg[k.strip()] = v.strip().strip('"').strip("'")
    return cfg


def send_sms(text: str) -> str:
    cfg = load_sms_env()
    user, pw, to = cfg.get("SMTP_USER", ""), cfg.get("SMTP_APP_PASSWORD", "").replace(" ", ""), cfg.get("SMS_TO", "")
    if not (user and pw and to):
        return "sms: not configured (sms.env missing SMTP_USER/SMTP_APP_PASSWORD/SMS_TO)"
    host = cfg.get("SMTP_HOST", "smtp.gmail.com") or "smtp.gmail.com"
    port = int(cfg.get("SMTP_PORT", "587") or "587")
    msg = EmailMessage()
    msg["From"] = user
    msg["To"] = to
    msg["Subject"] = ""
    msg.set_content(text)
    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=30) as s:
                s.login(user, pw)
                s.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=30) as s:
                s.starttls()
                s.login(user, pw)
                s.send_message(msg)
        return "sms: sent"
    except Exception as e:  # noqa: BLE001
        return f"sms: failed ({type(e).__name__})"


# ---------------------------------------------------------------- guard
class Guard:
    def __init__(self) -> None:
        self.away = False
        self.changed = asyncio.Event()
        self.detector: PersonDetector | None = None
        self.session = 0

    def det(self) -> PersonDetector:
        if self.detector is None:
            t = time.perf_counter()
            self.detector = PersonDetector(MODEL)
            LOG.info("person detector loaded in %.1f s", time.perf_counter() - t)
        return self.detector

    async def ws_loop(self) -> None:
        url = HA_URL.replace("http", "ws", 1) + "/api/websocket"
        while True:
            try:
                async with websockets.connect(url, max_size=2**24, ping_interval=30) as ws:
                    await ws.recv()  # auth_required
                    await ws.send(json.dumps({"type": "auth", "access_token": TOKEN}))
                    res = json.loads(await ws.recv())
                    if res.get("type") != "auth_ok":
                        raise RuntimeError("HA websocket auth failed")
                    await ws.send(json.dumps({"id": 1, "type": "subscribe_events", "event_type": "state_changed"}))
                    await ws.send(json.dumps({"id": 2, "type": "get_states"}))
                    LOG.info("connected to Home Assistant websocket")
                    async for raw in ws:
                        msg = json.loads(raw)
                        if msg.get("id") == 2 and msg.get("type") == "result":
                            for s in msg.get("result") or []:
                                if s.get("entity_id") == AWAY_ENTITY:
                                    self.set_away(s.get("state") == "on")
                        elif msg.get("type") == "event":
                            d = msg["event"].get("data", {})
                            if d.get("entity_id") == AWAY_ENTITY and d.get("new_state"):
                                self.set_away(d["new_state"].get("state") == "on")
            except Exception as e:  # noqa: BLE001
                LOG.warning("HA websocket disconnected (%s); retrying in 10 s", e)
                st = await asyncio.to_thread(ha_state, AWAY_ENTITY)
                if st in ("on", "off"):
                    self.set_away(st == "on")
                await asyncio.sleep(10)

    def set_away(self, on: bool) -> None:
        if on != self.away:
            self.away = on
            LOG.info("Away Mode is now %s", "ON" if on else "OFF")
            self.changed.set()

    async def wait_change(self, timeout: float | None) -> bool:
        try:
            await asyncio.wait_for(self.changed.wait(), timeout)
            self.changed.clear()
            return True
        except asyncio.TimeoutError:
            return False

    async def run(self) -> None:
        SNAP_DIR.mkdir(parents=True, exist_ok=True)
        CLIP_DIR.mkdir(parents=True, exist_ok=True)
        asyncio.create_task(self.ws_loop())
        asyncio.create_task(self.retention_loop())
        await asyncio.sleep(2)
        if ha_state(AWAY_ENTITY) is None:
            LOG.warning("%s not found in Home Assistant yet", AWAY_ENTITY)
        LOG.info("away-guard started; Away Mode is %s", "ON" if self.away else "OFF (idle)")
        while True:
            if not self.away:
                self.changed.clear()
                if not self.away:
                    await self.changed.wait()
                continue
            await self.armed_session()

    async def retention_loop(self) -> None:
        while True:
            try:
                await asyncio.to_thread(purge_old)
            except Exception as e:  # noqa: BLE001
                LOG.warning("retention error: %s", e)
            await asyncio.sleep(6 * 3600)

    async def armed_session(self) -> None:
        self.session += 1
        LOG.info("Away Mode ON: exit grace period of %d s started", int(GRACE_SECONDS))
        end = time.monotonic() + GRACE_SECONDS
        while self.away and time.monotonic() < end:
            self.changed.clear()
            if not self.away:
                break
            await self.wait_change(max(0.1, end - time.monotonic()))
        if not self.away:
            LOG.info("Away Mode turned OFF during grace period; not arming")
            return
        LOG.info("armed: monitoring %s every %.0f s (local person detection)", CAMERA, POLL_SECONDS)
        await asyncio.to_thread(self.det)
        buf: collections.deque = collections.deque()
        streak = 0
        last_alert = 0.0
        dark_logged = False
        frames = 0
        while self.away:
            t0 = time.monotonic()
            jpg = await asyncio.to_thread(fetch_snapshot)
            if jpg is not None:
                frames += 1
                buf.append((time.time(), jpg))
                while buf and buf[0][0] < time.time() - (PREROLL_SECONDS + POLL_SECONDS + 1):
                    buf.popleft()
                try:
                    img = await asyncio.to_thread(decode, jpg)
                    import numpy as np
                    g = np.asarray(img.convert("L"), dtype=np.float32)
                    if float(g.mean()) < DARK_MEAN:
                        if not dark_logged:
                            LOG.info("frame is almost black (mean %.1f) - camera shutter closed or no signal? skipping", float(g.mean()))
                            dark_logged = True
                        streak = 0
                    else:
                        dark_logged = False
                        dets = await asyncio.to_thread(self.det().detect, img, CONF)
                        if dets:
                            streak += 1
                            best = max(s for s, _ in dets)
                            LOG.info("person seen (conf %.2f, %d in a row)", best, streak)
                        else:
                            streak = 0
                        if streak >= CONFIRM_FRAMES and time.time() - last_alert >= COOLDOWN_SECONDS:
                            streak = 0
                            last_alert = time.time()
                            await self.alert(list(buf), img, dets)
                        elif streak >= CONFIRM_FRAMES:
                            streak = 0  # within cooldown
                except Exception as e:  # noqa: BLE001
                    LOG.warning("detection error: %s", e)
            if frames and frames % 450 == 0:
                LOG.info("still monitoring (%d frames checked)", frames)
            delay = POLL_SECONDS - (time.monotonic() - t0)
            if delay > 0 and self.away:
                self.changed.clear()
                if self.away:
                    await self.wait_change(delay)
        LOG.info("Away Mode OFF: monitoring stopped after %d frames", frames)

    async def alert(self, pre: list, img, dets) -> None:
        when = now_local()
        stamp = when.strftime("%Y-%m-%d_%H-%M-%S")
        frames = list(pre)
        best = max(s for s, _ in dets)
        LOG.info("ALERT: person confirmed in bedroom (conf %.2f)", best)
        # 1) snapshot
        snap = SNAP_DIR / f"bedroom_{stamp}.jpg"
        annotate(img, dets, when.strftime("%Y-%m-%d %H:%M:%S")).save(snap, quality=88)
        # 2) notify right away (don't wait for the clip)
        tstr = fmt_time(when)
        push_ok = await asyncio.to_thread(ha_call, "notify", NOTIFY_SERVICE, {
            "title": "Bedroom Alert",
            "message": f"Someone is in your bedroom ({tstr})",
            "data": {"push": {"interruption-level": "time-sensitive", "sound": {"name": "default", "critical": 0, "volume": 1.0}},
                     "ttl": 0, "priority": "high"},
        })
        LOG.info("iPhone push via notify.%s: %s", NOTIFY_SERVICE, "sent" if push_ok else "FAILED")
        sms_res = await asyncio.to_thread(send_sms, f"Bedroom Alert: Someone is in your bedroom ({tstr}). Check Nextcloud Bedroom-Alerts.")
        LOG.info("%s", sms_res)
        await asyncio.to_thread(ha_call, "input_text", "set_value", {
            "entity_id": LAST_ALERT_ENTITY,
            "value": f"{when.strftime('%b %d')} {tstr}: person detected ({best:.0%}). Clip in Nextcloud Bedroom-Alerts"[:255]})
        # 3) event clip: pre-roll + post-roll, only for this event
        end = time.monotonic() + POSTROLL_SECONDS
        while time.monotonic() < end:
            await asyncio.sleep(1.0 / CLIP_FPS)
            jpg = await asyncio.to_thread(fetch_snapshot)
            if jpg:
                frames.append((time.time(), jpg))
        clip = CLIP_DIR / f"bedroom_{stamp}.mp4"
        ok = await asyncio.to_thread(encode_clip, frames, clip)
        LOG.info("event clip %s (%d frames): %s", clip.name, len(frames), "saved" if ok else "FAILED")
        # 4) Nextcloud
        copied = await asyncio.to_thread(copy_to_nextcloud, snap)
        if ok:
            copied = (await asyncio.to_thread(copy_to_nextcloud, clip)) and copied
        if copied:
            await asyncio.to_thread(nc_scan)
            LOG.info("snapshot/clip copied to Nextcloud %s/files/%s", NC_USER, NC_FOLDER)
        await asyncio.to_thread(purge_old)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    logging.Formatter.converter = lambda *a: datetime.now(ZoneInfo("America/Los_Angeles")).timetuple()
    if "--purge-now" in sys.argv:
        purge_old()
        print("purge done")
        return
    if "--test-sms" in sys.argv:
        print(send_sms("Bedroom Alert test"))
        return
    asyncio.run(Guard().run())


if __name__ == "__main__":
    main()
