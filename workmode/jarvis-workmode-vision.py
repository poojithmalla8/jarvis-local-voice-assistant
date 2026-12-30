#!/usr/bin/env python3
"""
Jarvis Work Mode & Idle Robot Companion - Local Vision + Pomodoro Service.

100% local, zero cloud APIs:
  - Reads USB webcam (/dev/video0, NexiGo N60 FHD) via OpenCV V4L2 at low CPU (~7 FPS)
  - Tracks face position (frontal + profile Haar cascades), blink hints, and motion centroid
  - Smoothes (gaze_x, gaze_y) in [-1.0, +1.0] for natural robot eye tracking
  - Generates annotated 280x168 JPEG preview for Jarvis Work Mode on Echo Show 5
  - Manages 25-minute Pomodoro timer, 5-minute break, and daily forfeit/completion analytics
    persisted to /mnt/ssd/voice-assistant/workmode/stats.json (auto-resets midnight PT)
  - Strictly respects Echo Show screen-off (light.bedroom_jarvis_screen == off): releases
    /dev/video0 when screen is off & Work Mode is idle so webcam LED stays off and CPU ~0%.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import json
import logging
import math
import os
import re
import signal
import subprocess
from collections import deque
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import cv2
cv2.setNumThreads(2)
import numpy as np

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
LOG = logging.getLogger("jarvis-workmode-vision")

TZ = ZoneInfo(os.environ.get("WORKMODE_TZ", "America/Los_Angeles"))
BIND_HOST = os.environ.get("WORKMODE_HOST", "0.0.0.0")
BIND_PORT = int(os.environ.get("WORKMODE_PORT", "8786"))
CAMERA_DEVICE = os.environ.get("WORKMODE_CAMERA", "/dev/video0")
YUNET_MODEL = os.environ.get("WORKMODE_YUNET_MODEL", "/mnt/ssd/voice-assistant/workmode/models/face_detection_yunet_2023mar.onnx")
WAVE_MODEL = os.environ.get("WORKMODE_WAVE_MODEL", "hybrid").strip().lower()
PALM_MODEL = os.environ.get("WORKMODE_PALM_MODEL", "/mnt/ssd/voice-assistant/workmode/models/palm_detection_mediapipe_2023feb.onnx")
PALM_THREADS = max(1, int(os.environ.get("WORKMODE_PALM_THREADS", "2")))
PALM_SCORE_THRESH = float(os.environ.get("WORKMODE_PALM_SCORE", "0.55"))
YUNET_SKIP = max(1, int(os.environ.get("WORKMODE_YUNET_SKIP", "2")))
CV_THREADS = max(1, int(os.environ.get("WORKMODE_CV_THREADS", "2")))
try:
    cv2.setNumThreads(CV_THREADS)
except Exception:
    pass
CAPTURE_W = int(os.environ.get("WORKMODE_CAPTURE_W", "640"))
CAPTURE_H = int(os.environ.get("WORKMODE_CAPTURE_H", "360"))
PROC_W = 480
PROC_H = 270
YUNET_W = 320
YUNET_H = 180
PREVIEW_W = 280
PREVIEW_H = 168
TARGET_FPS = float(os.environ.get("WORKMODE_FPS", "15.0"))
# Request 30 FPS from the UVC webcam so dark-room auto-exposure halving yields ~15 FPS instead of 7.5 FPS.
CAMERA_FPS = int(os.environ.get("WORKMODE_CAMERA_FPS", "30"))
# Wave-back recede timing: hold is refreshed only while the hand keeps oscillating, so the robot
# lowers its arm ~0.6-0.8 s after the user stops waving / lowers their hand.
WAVE_HOLD_S = float(os.environ.get("WORKMODE_WAVE_HOLD_S", "0.8"))
WAVE_REARM_S = float(os.environ.get("WORKMODE_WAVE_REARM_S", "0.6"))
AWAY_TIMEOUT_S = float(os.environ.get("WORKMODE_AWAY_TIMEOUT_S", "4.0"))
POMODORO_SECONDS = int(os.environ.get("WORKMODE_POMODORO_S", "1500"))
BREAK_SECONDS = int(os.environ.get("WORKMODE_BREAK_S", "300"))
FORFEIT_FEEDBACK_SECONDS = int(os.environ.get("WORKMODE_FORFEIT_FEEDBACK_S", "6"))

DATA_DIR = Path(os.environ.get("WORKMODE_DATA_DIR", "/mnt/ssd/voice-assistant/workmode"))
STATS_FILE = DATA_DIR / "stats.json"

HA_URL = os.environ.get("HA_URL", "http://127.0.0.1:8123").rstrip("/")
HA_TOKEN_FILE = Path(os.environ.get("HA_TOKEN_FILE", str(Path.home() / "pi-setup/voice-gate-token.txt")))
HA_SCREEN_ENTITY = os.environ.get("HA_SCREEN_ENTITY", "light.bedroom_jarvis_screen")
ECHO_SHOW_IP = os.environ.get("WORKMODE_ECHO_IP", "").strip()
DASHBOARD_HTML_PATH = Path(__file__).resolve().parent / "latency_dashboard.html"
ECHO_PACER_RENDER_EST_MS = float(os.environ.get("WORKMODE_ECHO_RENDER_EST_MS", "150.0"))

ALLOWED_NETS = [
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
]


def client_allowed(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr)
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        return any(ip in net for net in ALLOWED_NETS)
    except ValueError:
        return False


def load_ha_token() -> str:
    env_tok = os.environ.get("HA_TOKEN", "").strip()
    if env_tok:
        return env_tok
    try:
        raw = HA_TOKEN_FILE.read_text(encoding="utf-8").strip()
        if "=" in raw:
            return raw.split("=", 1)[1].strip()
        return raw.splitlines()[0].strip()
    except Exception:
        return ""


class HAClient:
    """Best-effort local Home Assistant client (never blocks vision loop)."""

    def __init__(self, base_url: str, token: str):
        self.base_url = base_url
        self.token = token

    def _req(self, method: str, path: str, payload: dict[str, Any] | None = None, timeout: float = 3.0) -> tuple[int, Any]:
        if not self.token:
            return 0, None
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Authorization": f"Bearer {self.token}"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                try:
                    return resp.status, json.loads(body) if body else None
                except json.JSONDecodeError:
                    return resp.status, body
        except urllib.error.HTTPError as e:
            return e.code, None
        except Exception:
            return 0, None

    def get_screen_on(self) -> bool | None:
        code, body = self._req("GET", f"/api/states/{HA_SCREEN_ENTITY}", timeout=2.5)
        if code == 200 and isinstance(body, dict):
            return str(body.get("state", "")).lower() == "on"
        return None

    def call_service(self, domain: str, service: str, data: dict[str, Any]) -> bool:
        code, _ = self._req("POST", f"/api/services/{domain}/{service}", data, timeout=3.0)
        return 200 <= code < 300


class WorkModeEngine:
    """Manages Pomodoro timer, break, forfeit counter, midnight PT rollover, and HA sync."""

    def __init__(self, stats_path: Path, ha: HAClient | None = None, tz: ZoneInfo = TZ):
        self.stats_path = stats_path
        self.ha = ha
        self.tz = tz
        self.lock = threading.Lock()

        self.mode: str = "idle"  # idle | work | break | forfeit_feedback
        self.total_s: int = POMODORO_SECONDS
        self.remaining_s: int = 0
        self.break_remaining_s: int = 0
        self.feedback_until: float = 0.0
        self.session_end_mono: float = 0.0
        self.break_end_mono: float = 0.0
        self.last_event: str = ""
        self.silent_test: bool = False

        self.history: dict[str, dict[str, int]] = {}
        self.today_date: str = self._now_date()
        self._load_stats()
        self._ensure_today_locked()

    def _now_date(self, now: dt.datetime | None = None) -> str:
        t = now or dt.datetime.now(self.tz)
        if t.tzinfo is None:
            t = t.replace(tzinfo=self.tz)
        return t.astimezone(self.tz).strftime("%Y-%m-%d")

    def _load_stats(self) -> None:
        try:
            if self.stats_path.exists():
                raw = json.loads(self.stats_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("days"), dict):
                    self.history = raw["days"]
        except Exception as e:
            LOG.warning("failed to load stats.json: %s", e)

    def _save_stats_locked(self) -> None:
        try:
            self.stats_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.stats_path.with_suffix(".tmp")
            payload = {
                "updated_at": dt.datetime.now(self.tz).isoformat(timespec="seconds"),
                "days": self.history,
            }
            tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            tmp.replace(self.stats_path)
        except Exception as e:
            LOG.warning("failed to save stats.json: %s", e)

    def _ensure_today_locked(self, now: dt.datetime | None = None) -> bool:
        d = self._now_date(now)
        changed = d != self.today_date
        self.today_date = d
        if d not in self.history:
            self.history[d] = {"forfeits": 0, "completed": 0, "focus_seconds": 0}
            self._save_stats_locked()
            changed = True
        return changed

    def _today_entry_locked(self) -> dict[str, int]:
        self._ensure_today_locked()
        return self.history[self.today_date]

    def _sync_ha_async(self, active: bool, forfeits: int, completed: int, status: str, trigger_complete: bool = False) -> None:
        if not self.ha or self.silent_test:
            return

        def _work() -> None:
            self.ha.call_service("input_boolean", "turn_on" if active else "turn_off",
                                 {"entity_id": "input_boolean.jarvis_work_mode_active"})
            self.ha.call_service("input_number", "set_value",
                                 {"entity_id": "input_number.jarvis_work_mode_forfeits_today", "value": forfeits})
            self.ha.call_service("input_number", "set_value",
                                 {"entity_id": "input_number.jarvis_work_mode_completed_today", "value": completed})
            self.ha.call_service("input_text", "set_value",
                                 {"entity_id": "input_text.jarvis_work_mode_status", "value": status})
            if trigger_complete:
                self.ha.call_service("script", "turn_on", {"entity_id": "script.jarvis_work_mode_completed"})

        threading.Thread(target=_work, daemon=True).start()

    def start(self, duration_s: int = POMODORO_SECONDS, now_mono: float | None = None) -> dict[str, Any]:
        dur = max(1, min(int(duration_s), 7200))
        mono = time.monotonic() if now_mono is None else now_mono
        with self.lock:
            entry = self._today_entry_locked()
            self.mode = "work"
            self.total_s = dur
            self.remaining_s = dur
            self.break_remaining_s = 0
            self.session_end_mono = mono + dur
            self.last_event = "started"
            forfeits = entry["forfeits"]
            completed = entry["completed"]
            snap = self._snapshot_locked()
        self._sync_ha_async(True, forfeits, completed, "work")
        return snap

    def forfeit(self, now_mono: float | None = None) -> dict[str, Any]:
        mono = time.monotonic() if now_mono is None else now_mono
        with self.lock:
            entry = self._today_entry_locked()
            was_work = self.mode == "work" and self.remaining_s > 0
            if was_work:
                elapsed = max(0, self.total_s - self.remaining_s)
                entry["forfeits"] += 1
                entry["focus_seconds"] = entry.get("focus_seconds", 0) + elapsed
                self._save_stats_locked()
                self.mode = "forfeit_feedback"
                self.remaining_s = 0
                self.break_remaining_s = 0
                self.feedback_until = mono + FORFEIT_FEEDBACK_SECONDS
                self.last_event = "forfeited"
            else:
                self.mode = "idle"
                self.remaining_s = 0
                self.break_remaining_s = 0
                self.last_event = "already_idle"
            forfeits = entry["forfeits"]
            completed = entry["completed"]
            status = "forfeit" if was_work else "idle"
            snap = self._snapshot_locked()
            snap["forfeited"] = was_work
        self._sync_ha_async(False, forfeits, completed, status)
        return snap

    def start_break(self, duration_s: int = BREAK_SECONDS, now_mono: float | None = None) -> dict[str, Any]:
        dur = max(1, min(int(duration_s), 1800))
        mono = time.monotonic() if now_mono is None else now_mono
        with self.lock:
            entry = self._today_entry_locked()
            self.mode = "break"
            self.remaining_s = 0
            self.break_remaining_s = dur
            self.break_end_mono = mono + dur
            self.last_event = "break"
            forfeits = entry["forfeits"]
            completed = entry["completed"]
            snap = self._snapshot_locked()
        self._sync_ha_async(False, forfeits, completed, "break")
        return snap

    def dismiss(self) -> dict[str, Any]:
        with self.lock:
            entry = self._today_entry_locked()
            self.mode = "idle"
            self.remaining_s = 0
            self.break_remaining_s = 0
            self.last_event = "dismissed"
            forfeits = entry["forfeits"]
            completed = entry["completed"]
            snap = self._snapshot_locked()
        self._sync_ha_async(False, forfeits, completed, "idle")
        return snap

    def tick(self, now_mono: float | None = None, now_dt: dt.datetime | None = None) -> None:
        mono = time.monotonic() if now_mono is None else now_mono
        trigger_sync: tuple[bool, int, int, str, bool] | None = None
        with self.lock:
            rolled = self._ensure_today_locked(now_dt)
            entry = self.history[self.today_date]
            if rolled:
                trigger_sync = (self.mode == "work", entry["forfeits"], entry["completed"], self.mode, False)

            if self.mode == "work":
                rem = int(math.ceil(self.session_end_mono - mono))
                if rem <= 0:
                    self.remaining_s = 0
                    entry["completed"] += 1
                    entry["focus_seconds"] = entry.get("focus_seconds", 0) + self.total_s
                    self._save_stats_locked()
                    self.mode = "break"
                    self.break_remaining_s = BREAK_SECONDS
                    self.break_end_mono = mono + BREAK_SECONDS
                    self.last_event = "completed"
                    trigger_sync = (False, entry["forfeits"], entry["completed"], "break", True)
                else:
                    self.remaining_s = rem
            elif self.mode == "break":
                rem = int(math.ceil(self.break_end_mono - mono))
                if rem <= 0:
                    self.break_remaining_s = 0
                    self.mode = "idle"
                    self.last_event = "break_done"
                    trigger_sync = (False, entry["forfeits"], entry["completed"], "idle", False)
                else:
                    self.break_remaining_s = rem
            elif self.mode == "forfeit_feedback":
                if mono >= self.feedback_until:
                    self.mode = "idle"
                    trigger_sync = (False, entry["forfeits"], entry["completed"], "idle", False)

        if trigger_sync is not None:
            self._sync_ha_async(*trigger_sync)

    def _snapshot_locked(self) -> dict[str, Any]:
        entry = self.history.get(self.today_date, {"forfeits": 0, "completed": 0, "focus_seconds": 0})
        return {
            "mode": self.mode,
            "remaining_s": self.remaining_s,
            "total_s": self.total_s,
            "break_remaining_s": self.break_remaining_s,
            "forfeits_today": int(entry.get("forfeits", 0)),
            "completed_today": int(entry.get("completed", 0)),
            "focus_seconds_today": int(entry.get("focus_seconds", 0)),
            "today_date": self.today_date,
            "last_event": self.last_event,
        }

    def snapshot(self, now_dt: dt.datetime | None = None) -> dict[str, Any]:
        with self.lock:
            self._ensure_today_locked(now_dt)
            return self._snapshot_locked()


def make_placeholder_jpeg(text: str = "CAMERA STANDBY") -> bytes:
    img = np.zeros((PREVIEW_H, PREVIEW_W, 3), dtype=np.uint8)
    img[:] = (22, 16, 12)
    cv2.rectangle(img, (4, 4), (PREVIEW_W - 5, PREVIEW_H - 5), (60, 50, 40), 1)
    cv2.putText(img, text, (48, PREVIEW_H // 2 + 4), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (180, 190, 200), 1, cv2.LINE_AA)
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
    return buf.tobytes() if ok else b""


def _pct_stats(vals: list[float]) -> dict[str, Any]:
    if not vals:
        return {"p50": None, "p95": None, "max": None, "last": None, "count": 0}
    s = sorted(vals)
    n = len(s)
    def _p(q: float) -> float:
        idx = (n - 1) * q
        lo = int(math.floor(idx))
        hi = int(math.ceil(idx))
        if lo == hi:
            return s[lo]
        return s[lo] + (s[hi] - s[lo]) * (idx - lo)
    return {
        "p50": round(_p(0.50), 3),
        "p95": round(_p(0.95), 3),
        "max": round(s[-1], 3),
        "last": round(vals[-1], 3),
        "count": n,
    }


def _is_loopback_ip(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr)
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        return ip.is_loopback
    except ValueError:
        return False


def _ping_rtt_avg_ms(ip_str: str) -> float | None:
    try:
        ip = ipaddress.ip_address(ip_str)
        if not (ip.is_private and not ip.is_loopback):
            return None
    except ValueError:
        return None
    try:
        res = subprocess.run(
            ["ping", "-c", "3", "-W", "1", "-i", "0.2", str(ip)],
            capture_output=True,
            text=True,
            timeout=4.0,
            check=False,
        )
        m = re.search(r"=\s*[\d.]+/([\d.]+)/[\d.]+", res.stdout)
        if m:
            return round(float(m.group(1)), 3)
    except Exception:
        pass
    return None


class LatencyTracker:
    """Bounded in-memory ring-buffer latency tracker for camera -> Beelink -> Echo Show wave path."""

    def __init__(self, max_frames: int = 300, max_waves: int = 50, max_polls: int = 200):
        self.lock = threading.Lock()
        self.frames: deque[dict[str, Any]] = deque(maxlen=max_frames)
        self.waves: deque[dict[str, Any]] = deque(maxlen=max_waves)
        self.echo_poll_intervals: deque[float] = deque(maxlen=max_polls)
        self._wave_seq = 0
        self._frame_seq = 0
        self.echo_ip: str = ECHO_SHOW_IP
        self._last_echo_poll_mono_ns: int = 0
        self.last_echo_poll_ts: float = 0.0
        self.echo_rtt_ms: float | None = None
        self.echo_rtt_updated_ts: float = 0.0

    def reset(self) -> None:
        with self.lock:
            self.frames.clear()
            self.waves.clear()
            self.echo_poll_intervals.clear()

    def record_frame(
        self,
        *,
        ts: float,
        capture_ms: float,
        preprocess_ms: float,
        face_detect_ms: float,
        wave_flow_ms: float,
        preview_ms: float,
        state_publish_ms: float,
        total_proc_ms: float,
        loop_total_ms: float,
        fps: float,
    ) -> None:
        with self.lock:
            self._frame_seq += 1
            self.frames.append({
                "seq": self._frame_seq,
                "ts": round(ts, 3),
                "capture_ms": round(capture_ms, 3),
                "preprocess_ms": round(preprocess_ms, 3),
                "face_detect_ms": round(face_detect_ms, 3),
                "wave_flow_ms": round(wave_flow_ms, 3),
                "preview_ms": round(preview_ms, 3),
                "state_publish_ms": round(state_publish_ms, 3),
                "total_proc_ms": round(total_proc_ms, 3),
                "loop_total_ms": round(loop_total_ms, 3),
                "fps": round(fps, 1),
            })

    def _recompute_wave_totals_locked(self, ev: dict[str, Any]) -> None:
        measured_keys = (
            "capture_ms",
            "preprocess_ms",
            "face_detect_ms",
            "wave_flow_ms",
            "wave_decision_ms",
            "state_publish_ms",
        )
        meas_sum = sum(float(ev[k]) for k in measured_keys if ev.get(k) is not None)
        if ev.get("echo_delivered"):
            if ev.get("echo_poll_wait_ms") is not None:
                meas_sum += float(ev["echo_poll_wait_ms"])
            if ev.get("http_send_ms") is not None:
                meas_sum += float(ev["http_send_ms"])
        ev["measured_total_ms"] = round(meas_sum, 3)

        e2e = meas_sum
        if not ev.get("echo_delivered") and ev.get("echo_poll_wait_ms") is not None:
            e2e += float(ev["echo_poll_wait_ms"])
        if not ev.get("echo_delivered") and ev.get("http_send_ms") is not None:
            e2e += float(ev["http_send_ms"])
        if ev.get("net_one_way_ms") is not None:
            e2e += float(ev["net_one_way_ms"])
        if ev.get("echo_pacer_render_ms") is not None:
            e2e += float(ev["echo_pacer_render_ms"])
        ev["e2e_estimated_ms"] = round(e2e, 3)

    def record_wave_onset(
        self,
        *,
        ts: float,
        onset_mono_ns: int,
        side: str,
        source: str,
        camera_fps: float,
        capture_ms: float | None,
        preprocess_ms: float,
        face_detect_ms: float,
        wave_flow_ms: float,
        wave_decision_ms: float,
        state_publish_ms: float,
        expect_echo_poll: bool = True,
        method: str = "farneback",
    ) -> dict[str, Any]:
        with self.lock:
            self._wave_seq += 1
            rtt_half = round(self.echo_rtt_ms / 2.0, 3) if self.echo_rtt_ms is not None else None
            est_poll_wait = None
            if not expect_echo_poll and self.echo_poll_intervals:
                # For dry-run synthetic tests, estimate poll wait as half of observed Echo poll p50.
                p50_poll = _pct_stats(list(self.echo_poll_intervals))["p50"]
                if p50_poll is not None:
                    est_poll_wait = round(p50_poll / 2.0, 3)
            ev: dict[str, Any] = {
                "id": self._wave_seq,
                "ts": round(ts, 3),
                "onset_mono_ns": onset_mono_ns,
                "side": side,
                "source": source,
                "method": method,
                "camera_fps": round(camera_fps, 1),
                "capture_ms": round(capture_ms, 3) if capture_ms is not None else None,
                "preprocess_ms": round(preprocess_ms, 3),
                "face_detect_ms": round(face_detect_ms, 3),
                "wave_flow_ms": round(wave_flow_ms, 3),
                "wave_decision_ms": round(wave_decision_ms, 3),
                "state_publish_ms": round(state_publish_ms, 3),
                "echo_poll_wait_ms": est_poll_wait,
                "http_send_ms": None if expect_echo_poll else 0.5,
                "net_one_way_ms": rtt_half,
                "echo_pacer_render_ms": round(ECHO_PACER_RENDER_EST_MS, 3),
                "echo_delivered": False,
                "expect_echo_poll": expect_echo_poll,
            }
            self._recompute_wave_totals_locked(ev)
            self.waves.append(ev)
            return {k: v for k, v in ev.items() if k not in ("onset_mono_ns", "expect_echo_poll")}

    def record_echo_poll(
        self,
        client_ip: str,
        req_mono_ns: int,
        http_send_ms: float,
        wave_detected: bool,
    ) -> None:
        if _is_loopback_ip(client_ip):
            return
        now_ts = time.time()
        with self.lock:
            if not self.echo_ip or client_ip == self.echo_ip:
                self.echo_ip = client_ip
            if self._last_echo_poll_mono_ns > 0:
                gap_ms = (req_mono_ns - self._last_echo_poll_mono_ns) / 1e6
                if 5.0 <= gap_ms <= 5000.0:
                    self.echo_poll_intervals.append(round(gap_ms, 3))
            self._last_echo_poll_mono_ns = req_mono_ns
            self.last_echo_poll_ts = now_ts

            if wave_detected:
                for ev in reversed(self.waves):
                    if ev.get("echo_delivered") or not ev.get("expect_echo_poll"):
                        continue
                    age_ns = req_mono_ns - int(ev["onset_mono_ns"])
                    if 0 <= age_ns <= 5_000_000_000:
                        ev["echo_poll_wait_ms"] = round(age_ns / 1e6, 3)
                        ev["http_send_ms"] = round(http_send_ms, 3)
                        ev["echo_delivered"] = True
                        if ev.get("net_one_way_ms") is None and self.echo_rtt_ms is not None:
                            ev["net_one_way_ms"] = round(self.echo_rtt_ms / 2.0, 3)
                        self._recompute_wave_totals_locked(ev)
                        break

    def start_rtt_probe(self, stop_event: threading.Event) -> None:
        def _loop() -> None:
            while not stop_event.is_set():
                with self.lock:
                    ip = self.echo_ip
                if ip:
                    rtt = _ping_rtt_avg_ms(ip)
                    if rtt is not None:
                        with self.lock:
                            self.echo_rtt_ms = rtt
                            self.echo_rtt_updated_ts = time.time()
                stop_event.wait(30.0)
        threading.Thread(target=_loop, name="echo-rtt-probe", daemon=True).start()

    def snapshot(self, state: dict[str, Any]) -> dict[str, Any]:
        now_ts = time.time()
        with self.lock:
            frames_list = list(self.frames)
            waves_list = list(self.waves)
            poll_list = list(self.echo_poll_intervals)
            echo_ip = self.echo_ip
            last_poll_ts = self.last_echo_poll_ts
            echo_rtt_ms = self.echo_rtt_ms

        frame_keys = (
            "capture_ms", "preprocess_ms", "face_detect_ms", "wave_flow_ms",
            "preview_ms", "state_publish_ms", "total_proc_ms", "loop_total_ms",
        )
        pipeline_stats = {
            k: _pct_stats([float(f[k]) for f in frames_list if f.get(k) is not None])
            for k in frame_keys
        }

        wave_hop_meta = {
            "capture_ms": True,
            "preprocess_ms": True,
            "face_detect_ms": True,
            "wave_flow_ms": True,
            "wave_decision_ms": True,
            "state_publish_ms": True,
            "echo_poll_wait_ms": any(w.get("echo_delivered") for w in waves_list),
            "http_send_ms": any(w.get("echo_delivered") for w in waves_list),
            "net_one_way_ms": False,
            "echo_pacer_render_ms": False,
            "measured_total_ms": True,
            "e2e_estimated_ms": False,
        }
        wave_stats: dict[str, Any] = {}
        for k, is_meas in wave_hop_meta.items():
            st = _pct_stats([float(w[k]) for w in waves_list if w.get(k) is not None])
            st["measured"] = is_meas
            wave_stats[k] = st

        recent_waves = [
            {k: v for k, v in w.items() if k not in ("onset_mono_ns", "expect_echo_poll")}
            for w in reversed(waves_list)
        ]
        last_poll_ago_ms = round((now_ts - last_poll_ts) * 1000.0, 1) if last_poll_ts > 0 else None
        echo_connected = (last_poll_ago_ms is not None and last_poll_ago_ms <= 5000.0)

        return {
            "now_ts": round(now_ts, 3),
            "tz": str(TZ),
            "frame_count": len(frames_list),
            "status": {
                "camera_ok": state.get("camera_ok", False),
                "camera_active": state.get("camera_active", False),
                "camera_device": CAMERA_DEVICE,
                "screen_on": state.get("screen_on", False),
                "fps": state.get("fps", 0.0),
                "mode": state.get("mode", "idle"),
                "focus_state": state.get("focus_state", "AWAY"),
                "person_present": state.get("person_present", False),
                "wave_detected": state.get("wave_detected", False),
                "wave_side": state.get("wave_side", "right"),
                "wave_model": state.get("wave_model", "farneback"),
                "palm_model_loaded": state.get("palm_model_loaded", False),
                "echo_connected": echo_connected,
                "echo_last_poll_ago_ms": last_poll_ago_ms,
                "echo_poll_stats": _pct_stats(poll_list),
                "echo_rtt_ms": echo_rtt_ms,
                "echo_detected": bool(echo_ip),
            },
            "pipeline_stats": pipeline_stats,
            "wave_stats": wave_stats,
            "recent_waves": recent_waves,
            "recent_frames": frames_list[-60:],
        }


def _generate_blazepalm_anchors() -> np.ndarray:
    """Generate 2016 BlazePalm 192x192 SSD anchors (24x24x2 + 12x12x6)."""
    anchors: list[tuple[float, float]] = []
    for y in range(24):
        for x in range(24):
            cx = (x + 0.5) / 24.0
            cy = (y + 0.5) / 24.0
            anchors.append((cx, cy))
            anchors.append((cx, cy))
    for y in range(12):
        for x in range(12):
            cx = (x + 0.5) / 12.0
            cy = (y + 0.5) / 12.0
            for _ in range(6):
                anchors.append((cx, cy))
    return np.array(anchors, dtype=np.float32)


class BlazePalmDetector:
    """Local CPU OpenCV-Zoo BlazePalm ONNX detector via onnxruntime (Apache-2.0)."""

    def __init__(self, model_path: str, threads: int = PALM_THREADS):
        self.model_path = model_path
        self.available = False
        self._sess = None
        self._in_name = ""
        self._anchors = _generate_blazepalm_anchors()
        if not model_path or not os.path.exists(model_path):
            LOG.info("BlazePalm model not found at %s; using Farneback optical-flow fallback", model_path)
            return
        try:
            import onnxruntime as ort  # type: ignore

            so = ort.SessionOptions()
            so.intra_op_num_threads = max(1, int(threads))
            so.inter_op_num_threads = 1
            so.log_severity_level = 3
            self._sess = ort.InferenceSession(model_path, sess_options=so, providers=["CPUExecutionProvider"])
            self._in_name = self._sess.get_inputs()[0].name
            self.available = True
            LOG.info("loaded BlazePalm ONNX detector: %s (threads=%d)", model_path, threads)
        except Exception as e:
            LOG.warning("BlazePalm ONNX init failed (%s); falling back to Farneback optical flow", e)

    def detect(
        self,
        bgr_frame: np.ndarray,
        score_thresh: float = PALM_SCORE_THRESH,
        max_palms: int = 4,
    ) -> list[tuple[float, float, float]]:
        """Return up to max_palms detected palm centers as (ox_norm, oy_norm, score)."""
        if not self.available or self._sess is None or bgr_frame is None or bgr_frame.size == 0:
            return []
        h0, w0 = bgr_frame.shape[:2]
        scale = 192.0 / float(max(w0, h0))
        nw = max(1, int(round(w0 * scale)))
        nh = max(1, int(round(h0 * scale)))
        resized = cv2.resize(bgr_frame, (nw, nh), interpolation=cv2.INTER_AREA)
        pad_x = (192 - nw) // 2
        pad_y = (192 - nh) // 2
        canvas = np.zeros((192, 192, 3), dtype=np.uint8)
        canvas[pad_y : pad_y + nh, pad_x : pad_x + nw] = resized
        rgb = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB).astype(np.float32) * (1.0 / 255.0)
        outs = self._sess.run(None, {self._in_name: rgb[None, ...]})
        regs, scores_raw = (outs[0], outs[1]) if outs[0].shape[-1] == 18 else (outs[1], outs[0])
        logits = scores_raw[0, :, 0]
        # Fast pre-filter in logit space before sigmoid
        min_logit = math.log(max(1e-4, score_thresh) / max(1e-4, 1.0 - score_thresh))
        cand_idx = np.flatnonzero(logits >= min_logit)
        if cand_idx.size == 0:
            return []
        order = cand_idx[np.argsort(logits[cand_idx])[::-1]]
        palms: list[tuple[float, float, float]] = []
        for idx in order[:24]:
            sc = float(1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, float(logits[idx]))))))
            dx = float(regs[0, idx, 0]) / 192.0
            dy = float(regs[0, idx, 1]) / 192.0
            cx = float(self._anchors[idx, 0]) + dx
            cy = float(self._anchors[idx, 1]) + dy
            ox = (cx * 192.0 - pad_x) / float(nw)
            oy = (cy * 192.0 - pad_y) / float(nh)
            if not (0.0 <= ox <= 1.0 and 0.0 <= oy <= 1.0):
                continue
            # Simple center-distance NMS
            if any(((ox - px) ** 2 + (oy - py) ** 2) < 0.0064 for px, py, _ in palms):
                continue
            palms.append((ox, oy, sc))
            if len(palms) >= max_palms:
                break
        return palms


class WaveDetector:
    """Hybrid local hand-wave detector: motion-gated BlazePalm ONNX (1-reversal) + Farneback flow fallback."""

    def __init__(self, width: int, height: int, palm_detector: BlazePalmDetector | None = None):
        self.w = width
        self.h = height
        self.fw = 96
        self.fh = 54
        self.palm_detector = palm_detector
        self._events: deque[tuple[float, int, float]] = deque(maxlen=24)  # (t, dir, cx_norm)
        self._palm_pts: deque[tuple[float, float, float]] = deque(maxlen=24)  # (t, ox, oy)
        self._last_palm_seen: float = -1e9
        self.wave_until: float = 0.0
        self.cooldown_until: float = 0.0
        self.wave_side: str = "right"
        self.wave_ts: float = 0.0
        self.wave_active: bool = False
        self._wave_last_osc: float = -1e9
        self._wave_ended: float = -1e9
        self._osc_first_t: float = 0.0
        self._osc_cx: float = 0.5
        self._palm_osc_first_t: float = 0.0
        self._palm_osc_cx: float = 0.5
        self.last_wave_first_motion_mono: float = 0.0
        self.last_wave_method: str = "farneback"

    def _oscillating(self, now_mono: float, since: float) -> bool:
        """True if localized left-right hand oscillation (>= 2 direction reversals) happened after 'since'."""
        ev = [e for e in self._events if e[0] > since]
        if len(ev) < 3:
            return False
        reversals = 0
        last_dir = ev[0][1]
        last_flip_t = ev[0][0]
        for t_ev, d, _ in ev[1:]:
            if d != last_dir and (t_ev - last_flip_t) >= 0.08:
                reversals += 1
                last_dir = d
                last_flip_t = t_ev
        cxs = [e[2] for e in ev]
        if reversals >= 2 and (max(cxs) - min(cxs)) <= 0.42:
            self._osc_cx = sum(cxs) / len(cxs)
            self._osc_first_t = ev[0][0]
            return True
        return False

    def _palm_oscillating(self, now_mono: float, since: float) -> bool:
        """True if a tracked palm completed >= 1 clean localized horizontal reversal after 'since'."""
        pts = [p for p in self._palm_pts if p[0] > since]
        if len(pts) < 3:
            return False
        min_travel = 0.032
        min_flip_dt = 0.075
        max_flip_dt = 0.55
        anchor_t, anchor_x, anchor_y = pts[0]
        cur_dir = 0
        peak_t, peak_x, peak_y = anchor_t, anchor_x, anchor_y
        first_motion_t = anchor_t
        for t, x, y in pts[1:]:
            if cur_dir == 0:
                dx0 = x - anchor_x
                dy0 = y - anchor_y
                if abs(dx0) >= min_travel and abs(dx0) >= abs(dy0) * 1.15:
                    cur_dir = 1 if dx0 > 0 else -1
                    peak_t, peak_x, peak_y = t, x, y
                    first_motion_t = anchor_t
                elif abs(dy0) > abs(dx0) * 1.5 and abs(dy0) >= min_travel:
                    anchor_t, anchor_x, anchor_y = t, x, y
            else:
                if (cur_dir > 0 and x > peak_x) or (cur_dir < 0 and x < peak_x):
                    peak_t, peak_x, peak_y = t, x, y
                else:
                    ret_dx = x - peak_x
                    ret_dy = y - peak_y
                    if (
                        ((cur_dir > 0 and ret_dx <= -min_travel) or (cur_dir < 0 and ret_dx >= min_travel))
                        and abs(ret_dx) >= abs(ret_dy) * 1.15
                        and (t - first_motion_t) >= min_flip_dt
                        and (t - peak_t) <= max_flip_dt
                    ):
                        xs = [p[1] for p in pts]
                        if (max(xs) - min(xs)) <= 0.42:
                            self._palm_osc_cx = sum(xs) / len(xs)
                            self._palm_osc_first_t = first_motion_t
                            return True
        return False

    def _select_palm(
        self,
        palms: list[tuple[float, float, float]],
        face_box: tuple[int, int, int, int] | None,
    ) -> tuple[float, float, float] | None:
        """Pick the tracked palm outside the core face box, preferring continuity."""
        filtered: list[tuple[float, float, float]] = []
        for ox, oy, sc in palms:
            if oy > 0.85:
                continue
            if face_box is not None:
                fx, fy, fw, fh = face_box
                px, py = ox * self.w, oy * self.h
                if fx <= px <= (fx + fw) and fy <= py <= (fy + fh):
                    continue
            filtered.append((ox, oy, sc))
        if not filtered:
            return None
        if self._palm_pts:
            _, lx, ly = self._palm_pts[-1]
            nearest = min(filtered, key=lambda p: (p[0] - lx) ** 2 + (p[1] - ly) ** 2)
            if abs(nearest[0] - lx) <= 0.25 and abs(nearest[1] - ly) <= 0.25:
                return nearest
        return filtered[0]

    def update(
        self,
        prev_gray: np.ndarray,
        cur_gray: np.ndarray,
        face_box: tuple[int, int, int, int] | None,
        now_mono: float,
        bgr_frame: np.ndarray | None = None,
        person_present: bool = True,
    ) -> tuple[bool, str]:
        roi_h = int(self.h * 0.82)
        p_small = cv2.resize(prev_gray[:roi_h, :], (self.fw, self.fh), interpolation=cv2.INTER_AREA)
        c_small = cv2.resize(cur_gray[:roi_h, :], (self.fw, self.fh), interpolation=cv2.INTER_AREA)

        flow = cv2.calcOpticalFlowFarneback(
            p_small, c_small, None,
            pyr_scale=0.5, levels=2, winsize=9, iterations=2, poly_n=5, poly_sigma=1.1, flags=0,
        )
        vx = flow[..., 0]
        vy = flow[..., 1]

        # Mask out the core face box so head nods / talking don't false-trigger waves
        valid = np.ones((self.fh, self.fw), dtype=bool)
        if face_box is not None:
            fx, fy, fw, fh = face_box
            sx = self.fw / float(self.w)
            sy = self.fh / float(roi_h)
            x0 = max(0, int((fx - fw * 0.05) * sx))
            y0 = max(0, int((fy - fh * 0.05) * sy))
            x1 = min(self.fw, int((fx + fw * 1.05) * sx))
            y1 = min(self.fh, int((fy + fh * 1.05) * sy))
            if x1 > x0 and y1 > y0:
                valid[y0:y1, x0:x1] = False

        # Active horizontal/arc motion pixels (allows natural curved hand waves while rejecting vertical nods)
        active = valid & (np.abs(vx) >= 0.75) & (np.abs(vx) >= np.abs(vy) * 1.0)
        cnt = int(np.count_nonzero(active))
        min_px = 8
        max_px = int(self.fw * self.fh * 0.45)

        recorded = False
        if min_px <= cnt <= max_px:
            mean_vx = float(np.mean(vx[active]))
            if abs(mean_vx) >= 0.80:
                ys, xs = np.nonzero(active)
                cx_norm = float(np.mean(xs)) / float(self.fw)
                direction = 1 if mean_vx > 0 else -1
                self._events.append((now_mono, direction, cx_norm))
                recorded = True

        # Fast-swing fallback: if hand moved faster than Farneback pyramid range, compare leading vs trailing edge X
        if not recorded:
            sdiff = c_small.astype(np.int16) - p_small.astype(np.int16)
            pos_mask = valid & (sdiff >= 24)
            neg_mask = valid & (sdiff <= -24)
            pcnt = int(np.count_nonzero(pos_mask))
            ncnt = int(np.count_nonzero(neg_mask))
            if min_px <= pcnt <= max_px and min_px <= ncnt <= max_px:
                _, pxs = np.nonzero(pos_mask)
                _, nxs = np.nonzero(neg_mask)
                px_mean = float(np.mean(pxs)) / float(self.fw)
                nx_mean = float(np.mean(nxs)) / float(self.fw)
                dx = px_mean - nx_mean
                if abs(dx) >= 0.03:
                    cx_norm = 0.5 * (px_mean + nx_mean)
                    direction = 1 if dx > 0 else -1
                    self._events.append((now_mono, direction, cx_norm))
                    recorded = True

        # Motion-gated BlazePalm ONNX fast-path (0 ms CPU when idle/still; 1-reversal confirmation when waving)
        had_motion = recorded or (cnt >= min_px)
        if (
            self.palm_detector is not None
            and self.palm_detector.available
            and bgr_frame is not None
            and WAVE_MODEL != "farneback"
            and (person_present or self.wave_active or had_motion)
            and (had_motion or self.wave_active or (now_mono - self._last_palm_seen) <= 1.5)
        ):
            palms = self.palm_detector.detect(bgr_frame)
            chosen = self._select_palm(palms, face_box)
            if chosen is not None:
                ox, oy, _ = chosen
                if self._palm_pts and abs(ox - self._palm_pts[-1][1]) > 0.25:
                    self._palm_pts.clear()
                self._palm_pts.append((now_mono, ox, oy))
                self._last_palm_seen = now_mono

        # Prune stale samples
        while self._events and (now_mono - self._events[0][0]) > 1.6:
            self._events.popleft()
        while self._palm_pts and (now_mono - self._palm_pts[0][0]) > 1.0:
            self._palm_pts.popleft()

        if self.wave_active:
            # Keep waving only while fresh oscillation keeps arriving; otherwise recede promptly.
            if self._palm_oscillating(now_mono, self._wave_last_osc) or self._oscillating(now_mono, self._wave_last_osc):
                self._wave_last_osc = now_mono
                self.wave_until = now_mono + WAVE_HOLD_S
            if now_mono >= self.wave_until:
                self.wave_active = False
                self._wave_ended = now_mono
                self._events.clear()
                self._palm_pts.clear()
        elif now_mono >= self.cooldown_until and (now_mono - self._wave_ended) >= WAVE_REARM_S:
            if self._palm_oscillating(now_mono, -1e18):
                self.wave_side = "left" if self._palm_osc_cx > 0.5 else "right"
                self.wave_active = True
                self._wave_last_osc = now_mono
                self.wave_until = now_mono + WAVE_HOLD_S
                self.wave_ts = time.time()
                self.last_wave_first_motion_mono = self._palm_osc_first_t
                self.last_wave_method = "blazepalm"
                self._events.clear()
                self._palm_pts.clear()
            elif self._oscillating(now_mono, -1e18):
                # Viewer-POV side: camera right (cx > 0.5) is viewer's left
                self.wave_side = "left" if self._osc_cx > 0.5 else "right"
                self.wave_active = True
                self._wave_last_osc = now_mono
                self.wave_until = now_mono + WAVE_HOLD_S
                self.wave_ts = time.time()
                self.last_wave_first_motion_mono = self._osc_first_t
                self.last_wave_method = "farneback"
                self._events.clear()
                self._palm_pts.clear()

        return self.wave_active, self.wave_side


class VisionTracker:
    """Local OpenCV YuNet DNN face + wave + sustained-motion tracker."""

    def __init__(self, engine: WorkModeEngine, ha: HAClient):
        self.engine = engine
        self.ha = ha
        self.lock = threading.Lock()
        self.stop_event = threading.Event()

        self.yunet = None
        if os.path.exists(YUNET_MODEL) and hasattr(cv2, "FaceDetectorYN"):
            try:
                self.yunet = cv2.FaceDetectorYN.create(
                    YUNET_MODEL, "", (YUNET_W, YUNET_H),
                    score_threshold=0.45, nms_threshold=0.3, top_k=5,
                )
                LOG.info("loaded YuNet face detector: %s", YUNET_MODEL)
            except Exception as e:
                LOG.warning("YuNet init failed, falling back to Haar: %s", e)

        cascade_dir = cv2.data.haarcascades
        self.face_frontal = cv2.CascadeClassifier(os.path.join(cascade_dir, "haarcascade_frontalface_default.xml"))
        self.face_profile = cv2.CascadeClassifier(os.path.join(cascade_dir, "haarcascade_profileface.xml"))
        self.eye_cascade = cv2.CascadeClassifier(os.path.join(cascade_dir, "haarcascade_eye.xml"))
        self.palm_detector = BlazePalmDetector(PALM_MODEL, threads=PALM_THREADS) if WAVE_MODEL != "farneback" else None
        self.wave_model_active = "hybrid:blazepalm+farneback" if (self.palm_detector is not None and self.palm_detector.available) else "farneback"
        self.wave_detector = WaveDetector(PROC_W, PROC_H, palm_detector=self.palm_detector)
        self._last_face_box: tuple[int, int, int, int] | None = None
        self._last_face_kind: str = "none"
        self._last_face_turned_away: bool = False
        self.latency = LatencyTracker()
        self._prev_wave_active = False

        self.gaze_x: float = 0.0
        self.gaze_y: float = 0.0
        self.focus_state: str = "AWAY"
        self.person_present: bool = False
        self.tracker_source: str = "none"
        self.wave_detected: bool = False
        self.wave_side: str = "right"
        self.wave_ts: float = 0.0
        self.blink_seq: int = 0
        self.camera_ok: bool = False
        self.camera_active: bool = False
        self.screen_on: bool = False
        self.fps: float = 0.0
        self.updated_at: float = time.time()
        self.preview_jpg: bytes = make_placeholder_jpeg("CAMERA STANDBY")

        self._prev_gray: np.ndarray | None = None
        self._prev_blur: np.ndarray | None = None
        self._last_seen_mono: float = 0.0
        self._motion_streak: int = 0
        self._prev_eyes_open: bool = True
        self._last_blink_mono: float = 0.0
        self._last_screen_poll: float = 0.0
        self._force_probe_until: float = 0.0
        self._preview_demand_until: float = 0.0
        self._frame_idx: int = 0
        self._cap: cv2.VideoCapture | None = None

    def trigger_probe(self, seconds: float = 3.0) -> None:
        with self.lock:
            self._force_probe_until = max(self._force_probe_until, time.monotonic() + seconds)

    def _open_camera(self) -> bool:
        if self._cap is not None and self._cap.isOpened():
            return True
        dev: Any = CAMERA_DEVICE
        if isinstance(dev, str) and dev.startswith("/dev/video"):
            try:
                dev = int(dev.replace("/dev/video", ""))
            except ValueError:
                pass
        cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
        if not cap.isOpened():
            cap.release()
            return False
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, CAPTURE_W)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, CAPTURE_H)
        cap.set(cv2.CAP_PROP_FPS, CAMERA_FPS)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        self._cap = cap
        self._prev_gray = None
        self._prev_blur = None
        self._motion_streak = 0
        got_fps = cap.get(cv2.CAP_PROP_FPS)
        LOG.info("opened camera %s (%dx%d, req_fps=%d, got_fps=%.1f)", CAMERA_DEVICE, CAPTURE_W, CAPTURE_H, CAMERA_FPS, got_fps)
        return True

    def _close_camera(self) -> None:
        if self._cap is not None:
            try:
                self._cap.release()
            except Exception:
                pass
            self._cap = None
            self._prev_gray = None
            self._prev_blur = None
            self._motion_streak = 0
            LOG.info("released camera %s (screen off / standby)", CAMERA_DEVICE)

    def process_frame(
        self,
        frame: np.ndarray,
        now_mono: float,
        capture_ms: float | None = None,
        source_tag: str = "live",
    ) -> None:
        t0_ns = time.monotonic_ns()
        small = cv2.resize(frame, (PROC_W, PROC_H), interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        t_pre_ns = time.monotonic_ns()
        gray_eq: np.ndarray | None = None

        box: tuple[int, int, int, int] | None = None
        kind = "none"
        source = "none"
        turned_away = False

        self._frame_idx += 1
        # 1. Primary: YuNet DNN face detector at 320x180 (alternate-frame cache when face is locked)
        run_yunet = self.yunet is not None and (
            self._last_face_box is None or YUNET_SKIP <= 1 or (self._frame_idx % YUNET_SKIP) == 0
        )
        if self.yunet is not None and not run_yunet and self._last_face_box is not None:
            box = self._last_face_box
            kind = self._last_face_kind
            turned_away = self._last_face_turned_away
            source = "yunet_cached"
        elif run_yunet:
            yn_in = cv2.resize(small, (YUNET_W, YUNET_H), interpolation=cv2.INTER_AREA)
            self.yunet.setInputSize((YUNET_W, YUNET_H))
            _, yfaces = self.yunet.detect(yn_in)
            if yfaces is not None and len(yfaces) > 0:
                best = max(yfaces, key=lambda r: float(r[2]) * float(r[3]))
                scale_x = PROC_W / float(YUNET_W)
                scale_y = PROC_H / float(YUNET_H)
                x = int(best[0] * scale_x)
                y = int(best[1] * scale_y)
                w = int(best[2] * scale_x)
                h = int(best[3] * scale_y)
                x = max(0, min(PROC_W - 1, x))
                y = max(0, min(PROC_H - 1, y))
                w = max(1, min(PROC_W - x, w))
                h = max(1, min(PROC_H - y, h))
                box = (x, y, w, h)
                source = "yunet"
                # Estimate head yaw from eye-to-nose landmark symmetry
                re_x = float(best[4]) * scale_x
                le_x = float(best[6]) * scale_x
                nose_x = float(best[8]) * scale_x
                eye_dist = abs(le_x - re_x)
                eye_mid = 0.5 * (re_x + le_x)
                if eye_dist > 4.0 and abs(nose_x - eye_mid) / eye_dist > 0.36:
                    turned_away = True
                    kind = "profile"
                else:
                    kind = "frontal"
                self._last_face_box = box
                self._last_face_kind = kind
                self._last_face_turned_away = turned_away
            else:
                self._last_face_box = None

        # 2. Fallback: Haar frontal/profile if YuNet unavailable or missed
        if box is None and self.yunet is None:
            gray_eq = cv2.equalizeHist(gray)
            faces = self.face_frontal.detectMultiScale(gray_eq, scaleFactor=1.15, minNeighbors=4, minSize=(36, 36))
            if len(faces) > 0:
                x, y, w, h = max(faces, key=lambda r: r[2] * r[3])
                box = (int(x), int(y), int(w), int(h))
                kind = "frontal"
                source = "haar"
            else:
                prof = self.face_profile.detectMultiScale(gray_eq, scaleFactor=1.18, minNeighbors=4, minSize=(36, 36))
                if len(prof) > 0:
                    x, y, w, h = max(prof, key=lambda r: r[2] * r[3])
                    box = (int(x), int(y), int(w), int(h))
                    kind = "profile"
                    source = "haar"

        # 3. Sustained-motion fallback ONLY when >= 2 consecutive frames have real body motion
        if box is None and self._prev_gray is not None:
            blur_cur = cv2.GaussianBlur(gray, (15, 15), 0)
            blur_prev = self._prev_blur if self._prev_blur is not None else cv2.GaussianBlur(self._prev_gray, (15, 15), 0)
            self._prev_blur = blur_cur
            diff = cv2.absdiff(blur_cur, blur_prev)
            _, thresh = cv2.threshold(diff, 26, 255, cv2.THRESH_BINARY)
            thresh = cv2.dilate(thresh, None, iterations=2)
            contours, _ = cv2.findContours(thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            big = max(contours, key=cv2.contourArea) if contours else None
            if big is not None and cv2.contourArea(big) >= 950:
                self._motion_streak += 1
                if self._motion_streak >= 2:
                    x, y, w, h = cv2.boundingRect(big)
                    box = (int(x), int(y), int(w), int(h))
                    kind = "motion"
                    source = "motion"
            else:
                self._motion_streak = 0
        elif box is not None:
            self._motion_streak = 0
            self._prev_blur = None

        # 4. Local Wave Detection (uses previous gray frame before overwriting)
        t_face_ns = time.monotonic_ns()
        prev_wave_active = self.wave_detector.wave_active
        wave_active = False
        wave_side = self.wave_side
        if self._prev_gray is not None:
            wave_active, wave_side = self.wave_detector.update(
                self._prev_gray,
                gray,
                box if kind != "motion" else None,
                now_mono,
                bgr_frame=small,
                person_present=(self.person_present or box is not None),
            )
        t_wave_ns = time.monotonic_ns()

        self._prev_gray = gray

        target_x = self.gaze_x
        target_y = self.gaze_y
        new_blink = False

        if box is not None:
            x, y, w, h = box
            cx = (x + w * 0.5) / PROC_W
            cy = (y + h * 0.5) / PROC_H
            # Viewer-POV horizontal mirroring:
            # When viewer moves to their left, they move right in raw camera image (cx > 0.5) -> raw_x < 0 (robot looks left)
            raw_x = max(-1.0, min(1.0, (0.5 - cx) * 2.15))
            raw_y = max(-1.0, min(1.0, (cy - 0.48) * 2.0))
            alpha = 0.68 if kind != "motion" else 0.42
            target_x = self.gaze_x + alpha * (raw_x - self.gaze_x)
            target_y = self.gaze_y + alpha * (raw_y - self.gaze_y)
            self._last_seen_mono = now_mono

            if kind == "frontal":
                if (self._frame_idx & 1) == 0 and w >= 50:
                    if gray_eq is None:
                        gray_eq = cv2.equalizeHist(gray)
                    roi = gray_eq[y : y + max(1, int(h * 0.6)), x : x + w]
                    if roi.size > 0:
                        eyes = self.eye_cascade.detectMultiScale(roi, scaleFactor=1.15, minNeighbors=3, minSize=(12, 10))
                        eyes_open = len(eyes) >= 1
                        if self._prev_eyes_open and not eyes_open and (now_mono - self._last_blink_mono) > 0.65:
                            new_blink = True
                            self._last_blink_mono = now_mono
                        self._prev_eyes_open = eyes_open
                focus = "FOCUSED" if (not turned_away and abs(raw_x) < 0.78) else "LOOKING_AWAY"
            elif kind == "profile":
                focus = "LOOKING_AWAY"
            else:
                focus = "MOVEMENT"
            present = True
        else:
            if (now_mono - self._last_seen_mono) >= AWAY_TIMEOUT_S:
                focus = "AWAY"
                present = False
                # Smoothly return to calm center (NO random wandering)
                target_x = self.gaze_x * 0.82
                target_y = self.gaze_y * 0.82
                if abs(target_x) < 0.01:
                    target_x = 0.0
                if abs(target_y) < 0.01:
                    target_y = 0.0
            else:
                focus = self.focus_state
                present = self.person_present

        need_preview = (
            self.engine.mode != "idle"
            or now_mono < self._preview_demand_until
            or len(self.preview_jpg) < 1000
            or (self._frame_idx % 15) == 1
        )
        jpg = self.preview_jpg
        if need_preview:
            prev = cv2.resize(small, (PREVIEW_W, PREVIEW_H), interpolation=cv2.INTER_AREA)
            sx = PREVIEW_W / PROC_W
            sy = PREVIEW_H / PROC_H
            badge_colors = {
                "FOCUSED": (110, 210, 50),
                "LOOKING_AWAY": (30, 180, 250),
                "MOVEMENT": (245, 185, 65),
                "AWAY": (95, 85, 240),
            }
            col = badge_colors.get(focus, (180, 180, 180))

            if box is not None:
                bx, by, bw, bh = int(box[0] * sx), int(box[1] * sy), int(box[2] * sx), int(box[3] * sy)
                cv2.rectangle(prev, (bx, by), (bx + bw, by + bh), col, 2)
                cv2.circle(prev, (bx + bw // 2, by + bh // 2), 3, col, -1)

            label = "WAVE!" if wave_active else focus.replace("_", " ")
            label_col = (255, 230, 70) if wave_active else col
            (tw, _), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.44, 1)
            cv2.rectangle(prev, (6, 6), (18 + tw, 24), (18, 14, 12), -1)
            cv2.rectangle(prev, (6, 6), (18 + tw, 24), label_col, 1)
            cv2.putText(prev, label, (12, 19), cv2.FONT_HERSHEY_SIMPLEX, 0.44, label_col, 1, cv2.LINE_AA)

            ok, enc = cv2.imencode(".jpg", prev, [int(cv2.IMWRITE_JPEG_QUALITY), 78])
            if ok:
                jpg = enc.tobytes()

        t_prev_ns = time.monotonic_ns()
        now_wall = time.time()
        with self.lock:
            self.gaze_x = round(float(target_x), 4)
            self.gaze_y = round(float(target_y), 4)
            self.focus_state = focus
            self.person_present = present
            self.tracker_source = source
            self.wave_detected = wave_active
            self.wave_side = wave_side
            self.wave_ts = round(self.wave_detector.wave_ts, 3)
            if new_blink:
                self.blink_seq += 1
            if source_tag == "live":
                self.camera_ok = True
                self.camera_active = True
            self.updated_at = now_wall
            self.preview_jpg = jpg
            cur_fps = self.fps
        t_pub_ns = time.monotonic_ns()

        preprocess_ms = (t_pre_ns - t0_ns) / 1e6
        face_detect_ms = (t_face_ns - t_pre_ns) / 1e6
        wave_flow_ms = (t_wave_ns - t_face_ns) / 1e6
        preview_ms = (t_prev_ns - t_wave_ns) / 1e6
        state_publish_ms = (t_pub_ns - t_prev_ns) / 1e6
        total_proc_ms = (t_pub_ns - t0_ns) / 1e6
        cap_val = float(capture_ms) if capture_ms is not None else 0.0
        self.latency.record_frame(
            ts=now_wall,
            capture_ms=cap_val,
            preprocess_ms=preprocess_ms,
            face_detect_ms=face_detect_ms,
            wave_flow_ms=wave_flow_ms,
            preview_ms=preview_ms,
            state_publish_ms=state_publish_ms,
            total_proc_ms=total_proc_ms,
            loop_total_ms=cap_val + total_proc_ms,
            fps=cur_fps,
        )
        if wave_active and not prev_wave_active:
            first_t = self.wave_detector.last_wave_first_motion_mono
            wave_decision_ms = max(0.0, (now_mono - first_t) * 1000.0) if first_t > 0 else 0.0
            self.latency.record_wave_onset(
                ts=now_wall,
                onset_mono_ns=t_pub_ns,
                side=wave_side,
                source=source_tag,
                camera_fps=cur_fps,
                capture_ms=capture_ms,
                preprocess_ms=preprocess_ms,
                face_detect_ms=face_detect_ms,
                wave_flow_ms=wave_flow_ms,
                wave_decision_ms=wave_decision_ms,
                state_publish_ms=state_publish_ms,
                expect_echo_poll=True,
                method=self.wave_detector.last_wave_method,
            )

    def _screen_poll_loop(self) -> None:
        while not self.stop_event.is_set():
            st = self.ha.get_screen_on()
            if st is not None:
                with self.lock:
                    self.screen_on = st
            self.stop_event.wait(3.0)

    def run_loop(self) -> None:
        # Initial synchronous check so camera obeys screen-off immediately on boot, then async thread
        init_st = self.ha.get_screen_on()
        if init_st is not None:
            with self.lock:
                self.screen_on = init_st
        threading.Thread(target=self._screen_poll_loop, name="ha-screen-poll", daemon=True).start()
        self.latency.start_rtt_probe(self.stop_event)

        frame_interval = 1.0 / max(1.0, TARGET_FPS)
        fps_count = 0
        fps_t0 = time.monotonic()

        while not self.stop_event.is_set():
            now_mono = time.monotonic()
            self.engine.tick(now_mono)

            wm = self.engine.snapshot()
            with self.lock:
                need_cam = self.screen_on or wm["mode"] in ("work", "break", "forfeit_feedback") or (now_mono < self._force_probe_until)

            if not need_cam:
                self._close_camera()
                with self.lock:
                    self.camera_active = False
                    self.fps = 0.0
                    self.updated_at = time.time()
                self.stop_event.wait(0.5)
                continue

            if not self._open_camera():
                with self.lock:
                    self.camera_ok = False
                    self.camera_active = False
                    self.focus_state = "AWAY"
                    self.person_present = False
                    self.wave_detected = False
                    self.gaze_x = 0.0
                    self.gaze_y = 0.0
                    self.fps = 0.0
                    self.updated_at = time.time()
                    self.preview_jpg = make_placeholder_jpeg("NO WEBCAM")
                self.stop_event.wait(1.5)
                continue

            t0 = time.monotonic()
            t_cap0 = time.monotonic_ns()
            ok, frame = self._cap.read()
            t_cap1 = time.monotonic_ns()
            if not ok or frame is None:
                LOG.warning("camera read failed, reopening")
                self._close_camera()
                self.stop_event.wait(0.5)
                continue

            self.process_frame(frame, t0, capture_ms=(t_cap1 - t_cap0) / 1e6, source_tag="live")
            fps_count += 1
            if (t0 - fps_t0) >= 2.0:
                with self.lock:
                    self.fps = round(fps_count / (t0 - fps_t0), 1)
                fps_count = 0
                fps_t0 = t0

            elapsed = time.monotonic() - t0
            sleep_s = frame_interval - elapsed
            if sleep_s > 0.005:
                self.stop_event.wait(sleep_s)

        self._close_camera()

    def state_dict(self) -> dict[str, Any]:
        wm = self.engine.snapshot()
        with self.lock:
            return {
                "gaze_x": self.gaze_x,
                "gaze_y": self.gaze_y,
                "focus_state": self.focus_state,
                "person_present": self.person_present,
                "tracker_source": self.tracker_source,
                "wave_detected": self.wave_detected,
                "wave_side": self.wave_side,
                "wave_ts": self.wave_ts,
                "wave_model": self.wave_model_active,
                "palm_model_loaded": bool(self.palm_detector is not None and self.palm_detector.available),
                "blink_seq": self.blink_seq,
                "camera_ok": self.camera_ok,
                "camera_active": self.camera_active,
                "screen_on": self.screen_on,
                "fps": self.fps,
                "updated_at": round(self.updated_at, 3),
                **wm,
            }

    def get_preview(self) -> bytes:
        with self.lock:
            self._preview_demand_until = time.monotonic() + 5.0
            return self.preview_jpg

    def run_synthetic_wave(self, dry_run: bool = True, fps: float = 15.0) -> dict[str, Any]:
        """Run a synthetic 15-FPS hand-wave sequence through real OpenCV/YuNet/Farneback pipeline."""
        dt_s = 1.0 / max(5.0, fps)
        n_frames = int(round(1.0 * fps))

        def _make_wave_frame(t: float) -> np.ndarray:
            img = np.full((CAPTURE_H, CAPTURE_W, 3), 24, dtype=np.uint8)
            cx = int(round(440 + 48 * math.sin(2.0 * math.pi * 2.5 * t)))
            cy = int(round(155 - 12 * math.cos(2.0 * math.pi * 2.5 * t)))
            cv2.circle(img, (cx, cy), 22, (235, 235, 235), -1)
            return img

        if dry_run:
            wd = WaveDetector(PROC_W, PROC_H)
            prev_gray = None
            t_sim = 100.0
            wave_ev: dict[str, Any] | None = None
            for i in range(n_frames):
                frame = _make_wave_frame(i * dt_s)
                t0_ns = time.monotonic_ns()
                small = cv2.resize(frame, (PROC_W, PROC_H), interpolation=cv2.INTER_AREA)
                gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
                t_pre_ns = time.monotonic_ns()
                if self.yunet is not None:
                    yn_in = cv2.resize(small, (YUNET_W, YUNET_H), interpolation=cv2.INTER_AREA)
                    self.yunet.setInputSize((YUNET_W, YUNET_H))
                    self.yunet.detect(yn_in)
                t_face_ns = time.monotonic_ns()
                prev_active = wd.wave_active
                active, side = (False, "right")
                if prev_gray is not None:
                    active, side = wd.update(prev_gray, gray, None, t_sim)
                t_wave_ns = time.monotonic_ns()
                prev_gray = gray

                preprocess_ms = (t_pre_ns - t0_ns) / 1e6
                face_detect_ms = (t_face_ns - t_pre_ns) / 1e6
                wave_flow_ms = (t_wave_ns - t_face_ns) / 1e6
                total_proc_ms = (t_wave_ns - t0_ns) / 1e6
                self.latency.record_frame(
                    ts=time.time(),
                    capture_ms=0.0,
                    preprocess_ms=preprocess_ms,
                    face_detect_ms=face_detect_ms,
                    wave_flow_ms=wave_flow_ms,
                    preview_ms=0.0,
                    state_publish_ms=0.02,
                    total_proc_ms=total_proc_ms,
                    loop_total_ms=total_proc_ms,
                    fps=fps,
                )
                if active and not prev_active and wave_ev is None:
                    wave_decision_ms = max(0.0, (t_sim - wd.last_wave_first_motion_mono) * 1000.0)
                    wave_ev = self.latency.record_wave_onset(
                        ts=time.time(),
                        onset_mono_ns=t_wave_ns,
                        side=side,
                        source="synthetic",
                        camera_fps=fps,
                        capture_ms=None,
                        preprocess_ms=preprocess_ms,
                        face_detect_ms=face_detect_ms,
                        wave_flow_ms=wave_flow_ms,
                        wave_decision_ms=wave_decision_ms,
                        state_publish_ms=0.02,
                        expect_echo_poll=False,
                    )
                    break
                t_sim += dt_s
            return {"ok": wave_ev is not None, "dry_run": True, "wave": wave_ev}

        # Live synthetic trigger: feeds frames through live tracker so Echo Show picks up wave_detected=True.
        triggered_id_before = self.latency._wave_seq
        for i in range(n_frames):
            frame = _make_wave_frame(i * dt_s)
            self.process_frame(frame, time.monotonic(), capture_ms=None, source_tag="synthetic")
            if self.latency._wave_seq > triggered_id_before:
                break
            time.sleep(dt_s)
        # Wait briefly so Echo Show can poll /state and record real echo_poll_wait_ms
        time.sleep(0.35)
        snap = self.latency.snapshot(self.state_dict())
        latest = snap["recent_waves"][0] if snap["recent_waves"] else None
        return {"ok": latest is not None and latest["id"] > triggered_id_before, "dry_run": False, "wave": latest}



def make_handler(tracker: VisionTracker, engine: WorkModeEngine):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            pass

        def _check_access(self) -> bool:
            if not client_allowed(self.client_address[0]):
                self.send_error(403, "Forbidden")
                return False
            return True

        def _send_json(self, code: int, data: dict[str, Any]) -> None:
            body = json.dumps(data).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> dict[str, Any]:
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 65536:
                    return {}
                return json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                return {}

        def do_GET(self) -> None:
            if not self._check_access():
                return
            path = self.path.split("?", 1)[0]
            query = self.path.split("?", 1)[1] if "?" in self.path else ""
            if "probe=1" in query:
                tracker.trigger_probe(3.0)

            if path == "/health":
                st = tracker.state_dict()
                self._send_json(200, {
                    "ok": True,
                    "camera_ok": st["camera_ok"],
                    "camera_active": st["camera_active"],
                    "screen_on": st["screen_on"],
                    "mode": st["mode"],
                    "fps": st["fps"],
                })
            elif path in ("/", "/latency"):
                try:
                    html_bytes = DASHBOARD_HTML_PATH.read_bytes()
                except Exception:
                    html_bytes = b"<h1>Jarvis Wave Latency Tracker</h1><p>Dashboard file missing.</p>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html_bytes)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(html_bytes)
            elif path == "/latency/data":
                self._send_json(200, tracker.latency.snapshot(tracker.state_dict()))
            elif path == "/state":
                t_req_ns = time.monotonic_ns()
                st = tracker.state_dict()
                self._send_json(200, st)
                http_send_ms = (time.monotonic_ns() - t_req_ns) / 1e6
                tracker.latency.record_echo_poll(
                    self.client_address[0],
                    t_req_ns,
                    http_send_ms,
                    bool(st.get("wave_detected")),
                )
            elif path == "/workmode/stats":
                self._send_json(200, engine.snapshot())
            elif path == "/preview.jpg":
                jpg = tracker.get_preview()
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(jpg)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(jpg)
            else:
                self._send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            if not self._check_access():
                return
            path = self.path.split("?", 1)[0]
            body = self._read_json_body()
            if path == "/workmode/start":
                dur = int(body.get("duration_s", POMODORO_SECONDS))
                self._send_json(200, engine.start(dur))
            elif path == "/workmode/forfeit":
                self._send_json(200, engine.forfeit())
            elif path == "/workmode/break":
                dur = int(body.get("duration_s", BREAK_SECONDS))
                self._send_json(200, engine.start_break(dur))
            elif path == "/workmode/dismiss":
                self._send_json(200, engine.dismiss())
            elif path == "/latency/simulate":
                dry = bool(body.get("dry_run", True))
                self._send_json(200, tracker.run_synthetic_wave(dry_run=dry))
            elif path == "/latency/reset":
                tracker.latency.reset()
                self._send_json(200, {"ok": True})
            else:
                self._send_json(404, {"error": "not_found"})

    return Handler


def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    ha = HAClient(HA_URL, load_ha_token())
    engine = WorkModeEngine(STATS_FILE, ha=ha, tz=TZ)
    tracker = VisionTracker(engine, ha)

    t = threading.Thread(target=tracker.run_loop, name="vision-loop", daemon=True)
    t.start()

    server = ThreadingHTTPServer((BIND_HOST, BIND_PORT), make_handler(tracker, engine))
    server.daemon_threads = True

    def _shutdown(signum: int, _frame: Any) -> None:
        LOG.info("received signal %d, shutting down", signum)
        tracker.stop_event.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    LOG.info("jarvis-workmode-vision listening on %s:%d (camera=%s)", BIND_HOST, BIND_PORT, CAMERA_DEVICE)
    try:
        server.serve_forever()
    finally:
        tracker.stop_event.set()
        t.join(timeout=3.0)
        server.server_close()


if __name__ == "__main__":
    main()
