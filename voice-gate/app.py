#!/usr/bin/env python3
"""voice-gate: a local Wyoming STT proxy for the Jarvis pipeline.

Flow for each voice request from Home Assistant:
  1. buffer the audio (16 kHz mono PCM)
  2. in parallel: speaker embedding (ECAPA-TDNN) and Speech-to-Phrase
  3. lock on and score < threshold -> return the sentinel transcript
     "voice authentication rejected" (HA answers it with a local intent; the
     audio never goes to Whisper or the LLM)
  4. Speech-to-Phrase matched -> return that (fast command path)
  5. otherwise -> faster-whisper, strip a misheard wake word prefix, return it

It also keeps a local interaction log (WAV + JSONL), auto-flags anomalies,
applies retention, and serves an enrollment + log page behind basic auth.
Nothing here talks to the internet except a one-time ECAPA model download.
"""
from __future__ import annotations

import asyncio
import base64
import datetime as dt
import hmac
import io
import json
import logging
import os
import re
import shutil
import time
import uuid
import wave
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import Any

import numpy as np
from aiohttp import ClientSession, WSMsgType, web
from wyoming.asr import Transcribe, Transcript
from wyoming.audio import AudioChunk, AudioChunkConverter, AudioStart, AudioStop
from wyoming.client import AsyncTcpClient
from wyoming.event import Event
from wyoming.info import AsrModel, AsrProgram, Attribution, Describe, Info
from wyoming.server import AsyncEventHandler, AsyncServer

LOG = logging.getLogger("voice-gate")
DATA = Path(os.environ.get("DATA_DIR", "/data"))
LOGS = Path(os.environ.get("LOG_DIR", "/logs"))
STP = (os.environ.get("STP_HOST", "speech-to-phrase"), int(os.environ.get("STP_PORT", "10300")))
WHISPER = (os.environ.get("WHISPER_HOST", "whisper"), int(os.environ.get("WHISPER_PORT", "10300")))
HASS_WS = os.environ.get("HASS_WS", "ws://host.docker.internal:8123/api/websocket")
PIPELINE_NAME = os.environ.get("PIPELINE_NAME", "Jarvis")
SENTINEL = "voice authentication rejected"
RATE, WIDTH, CHANNELS = 16000, 2, 1

DEFAULT_SETTINGS = {
    "lock_enabled": False,          # stays off until Poojith enrolls
    "threshold": float(os.environ.get("VOICE_THRESHOLD", "0.35")),
    "threshold_floor": 0.30,        # self-correction never goes below this
    "threshold_ceiling": 0.60,
    "borderline_margin": 0.05,
    "latency_flag_ms": 5000,
    "repeat_window_s": 30,
    "keep_normal_days": 30,
    "min_normal_days": 20,
    "keep_anomaly_days": 90,
    "size_cap_bytes": 2 * 1024**3,
    "wake_aliases": ["jarvis", "jaffis", "javis", "jarvas", "jervis", "jarvus",
                     "travis", "jarviss", "service"],
    "multi_voice_enabled": True,
    "multi_voice_window_s": 1.40,
    "multi_voice_hop_s": 0.50,
    "multi_voice_max_windows": 14,
    "multi_voice_pad_s": 0.12,
    "multi_voice_rms_min": 0.010,
    "multi_voice_win_margin": 0.11,
    "multi_voice_reembed_margin": 0.08,
}
SORRY_RE = re.compile(
    r"(sorry|couldn.?t understand|didn.?t understand|not aware of|no device|"
    r"unable to|i don.?t know|not sure what|cannot find|can.?t find|no area|"
    r"unexpected error|an error occurred)", re.I)

POOL = ThreadPoolExecutor(max_workers=2)


# ----------------------------------------------------------------- settings
def _ensure_dirs() -> None:
    for d in (DATA, LOGS, LOGS / "audio", LOGS / "jsonl"):
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)


def load_settings() -> dict[str, Any]:
    p = DATA / "settings.json"
    s = dict(DEFAULT_SETTINGS)
    if p.exists():
        try:
            s.update(json.loads(p.read_text()))
        except Exception:
            LOG.exception("bad settings.json, using defaults")
    return s


def save_settings(s: dict[str, Any]) -> None:
    p = DATA / "settings.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=2))
    os.chmod(tmp, 0o600)
    tmp.replace(p)


SETTINGS = {}  # filled in main


def voiceprint() -> np.ndarray | None:
    p = DATA / "voiceprint.npy"
    return np.load(p) if p.exists() else None


# ----------------------------------------------------------------- speaker model
class Speaker:
    def __init__(self) -> None:
        self.model = None

    def load(self) -> None:
        import torch
        torch.set_num_threads(2)
        from speechbrain.inference.speaker import EncoderClassifier
        self.model = EncoderClassifier.from_hparams(
            source="speechbrain/spkrec-ecapa-voxceleb",
            savedir=str(DATA / "models" / "spkrec-ecapa-voxceleb"),
            run_opts={"device": "cpu"},
        )
        LOG.info("ECAPA speaker model loaded")

    def _embed_arr(self, audio: np.ndarray) -> np.ndarray:
        import torch
        if audio.size < RATE // 2:  # pad very short clips to 0.5 s
            audio = np.pad(audio, (0, RATE // 2 - audio.size))
        with torch.no_grad():
            emb = self.model.encode_batch(torch.from_numpy(audio)[None, :])
        v = emb.squeeze().cpu().numpy().astype(np.float32)
        return v / (np.linalg.norm(v) + 1e-9)

    def _embed_batch(self, arrs: list[np.ndarray]) -> np.ndarray:
        import torch
        batch = torch.from_numpy(np.stack(arrs))
        with torch.no_grad():
            emb = self.model.encode_batch(batch)
        v = emb.squeeze(1).cpu().numpy().astype(np.float32)
        return v / (np.linalg.norm(v, axis=1, keepdims=True) + 1e-9)

    def embed(self, pcm16: bytes) -> np.ndarray:
        audio = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32) / 32768.0
        return self._embed_arr(audio)

    def verify_and_extract(
        self, pcm16: bytes, vp: np.ndarray, th: float, settings: dict[str, Any]
    ) -> tuple[bool, float, bytes, dict[str, Any]]:
        """Fast path: whole-clip score >= th -> accept immediately (0 extra ms).
        Multi-voice fallback: when whole-clip score < th on a >= window clip,
        score active sliding windows with batched ECAPA-TDNN, extract only
        segments matching the enrolled speaker, and re-verify the extracted audio."""
        t0 = time.time()
        audio = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32) / 32768.0
        total_s = len(audio) / RATE
        whole_score = cosine(self._embed_arr(audio), vp)
        whole_ms = round((time.time() - t0) * 1000)
        info: dict[str, Any] = {
            "whole_score": round(whole_score, 4),
            "whole_ms": whole_ms,
            "multi_voice": False,
            "win_count": 0,
            "win_max": None,
            "reembed_score": None,
            "kept_s": round(total_s, 2),
            "total_s": round(total_s, 2),
            "extra_ms": 0,
        }
        if whole_score >= th or not settings.get("multi_voice_enabled", True):
            return whole_score >= th, whole_score, pcm16, info

        win_s = float(settings.get("multi_voice_window_s", 1.40))
        hop_s = float(settings.get("multi_voice_hop_s", 0.50))
        max_windows = int(settings.get("multi_voice_max_windows", 14))
        pad_s = float(settings.get("multi_voice_pad_s", 0.12))
        rms_min = float(settings.get("multi_voice_rms_min", 0.010))
        win_margin = float(settings.get("multi_voice_win_margin", 0.11))
        reembed_margin = float(settings.get("multi_voice_reembed_margin", 0.08))

        win_n = int(win_s * RATE)
        if len(audio) < win_n:
            return False, whole_score, pcm16, info

        t1 = time.time()
        hop_n = max(1, int(hop_s * RATE))
        starts = list(range(0, len(audio) - win_n + 1, hop_n))
        if starts[-1] + win_n < len(audio) - int(0.2 * RATE):
            starts.append(len(audio) - win_n)

        active: list[tuple[int, np.ndarray]] = []
        for st in starts:
            seg = audio[st:st + win_n]
            if float(np.sqrt(np.mean(seg * seg))) >= rms_min:
                active.append((st, seg))

        if len(active) > max_windows:
            idxs = np.linspace(0, len(active) - 1, max_windows, dtype=int)
            active = [active[i] for i in idxs]

        info["win_count"] = len(active)
        if not active:
            info["extra_ms"] = round((time.time() - t1) * 1000)
            return False, whole_score, pcm16, info

        embs = self._embed_batch([seg for _, seg in active])
        wscores = (embs @ vp).tolist()
        win_max = float(max(wscores))
        info["win_max"] = round(win_max, 4)

        win_keep_th = max(0.24, th - win_margin)
        extract_th = max(0.27, th - reembed_margin)

        kept_intervals: list[tuple[int, int]] = []
        pad_n = int(pad_s * RATE)
        merge_gap = int(0.25 * RATE)
        for (st, _), sc in zip(active, wscores):
            if sc >= win_keep_th:
                a0 = max(0, st - pad_n)
                a1 = min(len(audio), st + win_n + pad_n)
                if kept_intervals and a0 <= kept_intervals[-1][1] + merge_gap:
                    kept_intervals[-1] = (kept_intervals[-1][0], max(kept_intervals[-1][1], a1))
                else:
                    kept_intervals.append((a0, a1))

        if not kept_intervals:
            info["extra_ms"] = round((time.time() - t1) * 1000)
            return False, whole_score, pcm16, info

        extracted_audio = np.concatenate([audio[a0:a1] for a0, a1 in kept_intervals])
        info["kept_s"] = round(len(extracted_audio) / RATE, 2)
        re_score = cosine(self._embed_arr(extracted_audio), vp)
        info["reembed_score"] = round(re_score, 4)
        info["extra_ms"] = round((time.time() - t1) * 1000)

        if re_score >= extract_th or (win_max >= th and re_score >= win_keep_th):
            info["multi_voice"] = True
            extracted_pcm = b"".join(pcm16[a0 * WIDTH : a1 * WIDTH] for a0, a1 in kept_intervals)
            return True, max(re_score, win_max), extracted_pcm, info

        return False, max(whole_score, re_score), pcm16, info


SPK = Speaker()


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b) / ((np.linalg.norm(a) * np.linalg.norm(b)) + 1e-9))


# ----------------------------------------------------------------- wyoming clients
async def transcribe(host_port: tuple[str, int], pcm: bytes, language: str = "en", timeout: float = 60) -> str:
    async def _run() -> str:
        async with AsyncTcpClient(*host_port) as client:
            await client.write_event(Transcribe(language=language).event())
            await client.write_event(AudioStart(rate=RATE, width=WIDTH, channels=CHANNELS).event())
            step = RATE * WIDTH // 10  # 100 ms chunks
            for i in range(0, len(pcm), step):
                await client.write_event(
                    AudioChunk(rate=RATE, width=WIDTH, channels=CHANNELS, audio=pcm[i:i + step]).event()
                )
            await client.write_event(AudioStop().event())
            while True:
                ev = await client.read_event()
                if ev is None:
                    return ""
                if Transcript.is_type(ev.type):
                    return Transcript.from_event(ev).text or ""
    return await asyncio.wait_for(_run(), timeout)


def strip_wake(text: str) -> tuple[str, str | None]:
    """Remove a leading greeting and/or a jarvis-like wake word (Whisper keeps
    "Jaffis, ..."; Speech-to-Phrase sometimes adds "hey")."""
    aliases = {a.lower() for a in SETTINGS.get("wake_aliases", [])}
    words = re.findall(r"[A-Za-z0-9']+|[^A-Za-z0-9'\s]+", text.strip())
    removed = []
    while words:
        w = words[0].lower().strip("'")
        if w in {"hey", "hi", "okay", "ok"} or w in aliases or not re.match(r"[a-z0-9]", w):
            removed.append(words.pop(0))
            continue
        break
    rest = re.sub(r"\s+([,.!?;:])", r"\1", " ".join(words)).strip()
    wake = " ".join(x for x in removed if re.match(r"[A-Za-z]", x)) or None
    return (rest, wake) if rest else (text.strip(), None)


def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", (text or "").lower()).strip()


# --- PPB-11: silence hallucinations + Speech-to-Phrase fan cross-check -------
# faster-whisper invents stock phrases on clips that contain no speech
# (e.g. "Thank you for watching!", "Okay, one last time."). Returning "" makes
# HA raise stt-no-text-recognized, so the silent sentinel is returned instead:
# HA answers "voice authentication rejected" with empty speech (no TTS).
HALLUCINATION_PHRASES = {
    "thank you for watching", "thanks for watching", "thank you for watching please subscribe",
    "please subscribe", "one last time", "okay one last time",
    "subtitles by", "the end", "silence", "music",
}
# Short stock phrases Whisper also writes for silence, but which a verified
# speaker can genuinely say ("thank you", "bye"). Dropped only when the speaker
# was not verified (PPB-13).
SHORT_HALLUCINATION_PHRASES = {"bye", "you", "thank you", "thanks", "so"}


def is_hallucination_phrase(text: str, verified: bool = False) -> bool:
    t = norm(text)
    if t in HALLUCINATION_PHRASES:
        return True
    if not verified and t in SHORT_HALLUCINATION_PHRASES:
        return True
    return t.startswith("subtitles by") or t.startswith("subtitlesby")


_FAN_WORD = re.compile(r"\b(fan|fans)\b")
_FAN_UP = re.compile(r"\b(raise|increase|higher|faster|up|speed up|more)\b")
_FAN_DOWN = re.compile(r"\b(reduce|decrease|lower|slower|down|slow|less|quieter)\b")
_FAN_ON = re.compile(r"\b(turn on|switch on|start|fan on|on)\b")
_FAN_OFF = re.compile(r"\b(turn off|switch off|stop|off)\b")


def fan_intent(text: str) -> str | None:
    """Classify a fan command as up/down/on/off (None = not a confusable fan phrase)."""
    t = norm(text)
    if not _FAN_WORD.search(t):
        return None
    if _FAN_DOWN.search(t):
        return "down"
    if _FAN_UP.search(t):
        return "up"
    if _FAN_OFF.search(t):
        return "off"
    if _FAN_ON.search(t):
        return "on"
    return None


def is_confusable_fan_phrase(text: str) -> bool:
    return fan_intent(text) is not None


def fan_cross_check(stp_text: str, whisper_text: str) -> tuple[str, str | None]:
    """Speech-to-Phrase matched a fan command. Compare with faster-whisper.
    Returns (text, note). Whisper wins when it disagrees, because STP maps
    out-of-grammar speech onto its closest sentence ("reduce" -> "raise",
    "Then I'm fine." -> "turn on fan")."""
    w = (whisper_text or "").strip()
    if not w or is_hallucination_phrase(w):
        return "", "fan-crosscheck: whisper heard no command"
    if norm(w) == norm(stp_text):
        return stp_text, None
    si, wi = fan_intent(stp_text), fan_intent(w)
    if si is not None and si == wi:
        return stp_text, None
    if not _FAN_WORD.search(norm(w)) and wi is None:
        # Whisper heard something unrelated to the fan: do not act on the fan.
        return w, "fan-crosscheck: whisper disagrees"
    return w, "fan-crosscheck: whisper disagrees"



class StpStream:
    """Streams microphone chunks to Speech-to-Phrase while the user is still
    talking, so its answer is ready ~0.3-0.8 s after they stop."""

    def __init__(self, language: str) -> None:
        self.language = language
        self.client: AsyncTcpClient | None = None
        self.ok = False
        self.q: asyncio.Queue = asyncio.Queue()
        self.task = asyncio.create_task(self._run())

    async def _run(self) -> str:
        try:
            self.client = AsyncTcpClient(*STP)
            await asyncio.wait_for(self.client.connect(), 3)
            await self.client.write_event(Transcribe(language=self.language).event())
            await self.client.write_event(AudioStart(rate=RATE, width=WIDTH, channels=CHANNELS).event())
            while True:
                chunk = await self.q.get()
                if chunk is None:
                    break
                await self.client.write_event(
                    AudioChunk(rate=RATE, width=WIDTH, channels=CHANNELS, audio=chunk).event())
            await self.client.write_event(AudioStop().event())
            while True:
                ev = await asyncio.wait_for(self.client.read_event(), 20)
                if ev is None:
                    return ""
                if Transcript.is_type(ev.type):
                    return (Transcript.from_event(ev).text or "").strip()
        except Exception as e:
            LOG.warning("speech-to-phrase stream failed: %s", e)
            return ""
        finally:
            try:
                if self.client:
                    await self.client.disconnect()
            except Exception:
                pass

    def feed(self, chunk: bytes) -> None:
        self.q.put_nowait(chunk)

    async def finish(self) -> str:
        self.q.put_nowait(None)
        return await self.task


# ----------------------------------------------------------------- interaction log
class InteractionLog:
    def __init__(self) -> None:
        self.pending: deque[dict[str, Any]] = deque(maxlen=50)  # gate records awaiting HA run
        self.recent: deque[dict[str, Any]] = deque(maxlen=20)   # for repeat detection
        self.seen_runs: set[str] = set()
        self.lock = asyncio.Lock()
        self.last_id: str | None = None

    @staticmethod
    def day_file(ts: float) -> Path:
        return LOGS / "jsonl" / (dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d") + ".jsonl")

    def save_audio(self, rid: str, ts: float, pcm: bytes) -> str:
        day = dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
        d = LOGS / "audio" / day
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
        p = d / f"{rid}.wav"
        with wave.open(str(p), "wb") as w:
            w.setnchannels(CHANNELS); w.setsampwidth(WIDTH); w.setframerate(RATE)
            w.writeframes(pcm)
        os.chmod(p, 0o600)
        return f"audio/{day}/{rid}.wav"

    async def write(self, rec: dict[str, Any]) -> None:
        rec["anomalies"] = self.anomalies(rec)
        rec["anomalous"] = bool(rec["anomalies"])
        async with self.lock:
            p = self.day_file(rec["ts"])
            with open(p, "a") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            os.chmod(p, 0o600)
            self.last_id = rec["id"]
            # repeat detection: flag the earlier one too
            n = norm(rec.get("transcript") or rec.get("text") or "")
            for prev in list(self.recent):
                if n and norm(prev.get("transcript") or prev.get("text") or "") == n and \
                        rec["ts"] - prev["ts"] <= SETTINGS["repeat_window_s"] and prev["id"] != rec["id"]:
                    await self._add_flag_locked(prev["id"], "auto", "repeated within %ss (retry)" % SETTINGS["repeat_window_s"])
            self.recent.append(rec)

    def anomalies(self, r: dict[str, Any]) -> list[str]:
        out = []
        if r.get("decision") == "rejected":
            out.append("voice_rejected")
        sc, th = r.get("score"), r.get("threshold")
        if sc is not None and th is not None and abs(sc - th) < SETTINGS["borderline_margin"]:
            out.append("borderline_score")
        resp = r.get("response") or ""
        if r.get("decision") != "rejected" and (SORRY_RE.search(resp) or r.get("response_type") == "error" or r.get("error")):
            out.append("not_understood")
        if r.get("source") == "voice" and not (r.get("transcript") or "").strip() and r.get("decision") != "rejected":
            out.append("empty_transcript")
        if (r.get("latency_ms") or {}).get("total", 0) > SETTINGS["latency_flag_ms"]:
            out.append("slow")
        n = norm(r.get("transcript") or r.get("text") or "")
        for prev in self.recent:
            if n and norm(prev.get("transcript") or prev.get("text") or "") == n and \
                    0 <= r["ts"] - prev["ts"] <= SETTINGS["repeat_window_s"]:
                out.append("repeat_of_" + prev["id"])
                break
        return out

    async def _add_flag_locked(self, rid: str, kind: str, note: str) -> None:
        p = LOGS / "flags.jsonl"
        with open(p, "a") as f:
            f.write(json.dumps({"id": rid, "kind": kind, "note": note, "at": time.time()}) + "\n")
        os.chmod(p, 0o600)

    async def add_flag(self, rid: str, kind: str, note: str) -> None:
        async with self.lock:
            await self._add_flag_locked(rid, kind, note)

    def read_flags(self) -> dict[str, list[dict[str, Any]]]:
        p = LOGS / "flags.jsonl"
        out: dict[str, list[dict[str, Any]]] = {}
        if p.exists():
            for line in p.read_text().splitlines():
                try:
                    f = json.loads(line)
                    out.setdefault(f["id"], []).append(f)
                except Exception:
                    pass
        return out

    def read_records(self, days: int = 7, limit: int = 300) -> list[dict[str, Any]]:
        files = sorted((LOGS / "jsonl").glob("*.jsonl"), reverse=True)[:days]
        rows: list[dict[str, Any]] = []
        for p in files:
            for line in reversed(p.read_text().splitlines()):
                try:
                    rows.append(json.loads(line))
                except Exception:
                    pass
                if len(rows) >= limit:
                    return rows
        return rows

    # -- retention --
    def retention(self) -> dict[str, Any]:
        s = SETTINGS
        now = time.time()
        flags = self.read_flags()
        def is_anom(r: dict[str, Any]) -> bool:
            fl = flags.get(r["id"], [])
            if any(f["kind"] == "resolved" for f in fl):
                return False
            return bool(r.get("anomalous")) or any(f["kind"] in ("manual", "auto") for f in fl)
        def size() -> int:
            return sum(f.stat().st_size for f in LOGS.rglob("*") if f.is_file())
        removed = 0
        normal_days = s["keep_normal_days"]
        while True:
            for p in sorted((LOGS / "jsonl").glob("*.jsonl")):
                keep, changed = [], False
                for line in p.read_text().splitlines():
                    try:
                        r = json.loads(line)
                    except Exception:
                        continue
                    age_d = (now - r["ts"]) / 86400
                    limit = s["keep_anomaly_days"] if is_anom(r) else normal_days
                    if age_d > limit:
                        changed = True; removed += 1
                        if r.get("audio"):
                            (LOGS / r["audio"]).unlink(missing_ok=True)
                    else:
                        keep.append(line)
                if changed:
                    if keep:
                        p.write_text("\n".join(keep) + "\n")
                    else:
                        p.unlink()
            for d in (LOGS / "audio").iterdir():
                if d.is_dir() and not any(d.iterdir()):
                    d.rmdir()
            if size() <= s["size_cap_bytes"] or normal_days <= s["min_normal_days"]:
                break
            normal_days -= 2
        return {"removed": removed, "normal_days_used": normal_days, "bytes": size()}


ILOG = InteractionLog()


# ----------------------------------------------------------------- guest PIN + per-command voice lock
# Since 2026-12-20 the speaker check is no longer all-or-nothing:
#   * basic commands (lights, fan, time/date/weather/temperature, TV/media,
#     room scenes, general questions) run for ANY speaker in the room;
#   * only sensitive home-security commands (Away Mode / Bedroom Guard) still
#     need Poojith's enrolled voice, and unverified speakers still get the
#     silent "voice authentication rejected" sentinel for those;
#   * a 4-digit guest PIN (private file, see GUEST_PIN_FILE) lets a visitor use
#     every command for GUEST_PIN_TTL_MINUTES (default 240 = 4 h).
GUEST_PIN_FILE = Path(os.environ.get("GUEST_PIN_FILE", "/voice-lock/guest_pin.env"))
GUEST_STATE_FILE = DATA / "guest_mode.json"
GUEST_DEFAULT_TTL_MIN = 240
GUEST_MAX_FAILS = 5
GUEST_LOCKOUT_S = 300

GUEST_ON_SENTINEL = "guest access enabled"          # answered by HA intent JarvisGuestAccessOn
GUEST_OFF_SENTINEL = "guest access ended"           # answered by HA intent JarvisGuestAccessOff
GUEST_BAD_SENTINEL = "guest code not accepted"      # answered by HA intent JarvisGuestAccessDenied
GUEST_NONE_SENTINEL = "guest access not active"     # answered by HA intent JarvisGuestAccessInactive

# Whisper spellings seen for the PIN keywords in synthetic tests.
_PIN_KW = (r"(?:guest|guess|gassed|guests|gas|just)\s*(?:pin|pim|pen|been|bin|code|codes|passcode|pass code)"
           r"|(?:unlock|and knock|unlocked|on lock)\s*(?:the\s+)?voice(?:\s+lock)?"
           r"|voice\s+(?:bypass|unlock)\s*(?:code|pin)?"
           r"|bypass\s+code|guest\s+access\s+code")
PIN_KW_RE = re.compile(r"\b(?:" + _PIN_KW + r")\b", re.I)
PIN_LOOSE_RE = re.compile(r"(guest|guess|gas|gasp|spin|escode|pin|code)", re.I)
LOCK_RE = re.compile(
    r"^(?:please\s+)?(?:(?P<end>end|and|in|stop|cancel|close)\s+(?:the\s+)?guest\s+(?:access|mode)"
    r"|(?:re\s*)?lock\s+(?:the\s+)?(?:voice(?:\s+lock)?|guest\s+(?:access|mode))"
    r"|(?:disable|turn\s+off)\s+(?:the\s+)?guest\s+(?:access|mode)"
    r"|guest\s+(?:access|mode)\s+(?:off|end|ended|over)"
    r"|end\s+(?:the\s+)?guest\s+access\s+mode)(?:\s+(?:now|please|jarvis))*[\s.!]*$", re.I)

# Sensitive home-security commands: still require the enrolled voice.
SECURITY_RE = re.compile(
    r"\baway\b|\bguard\b|bedroom\s+(?:monitor|security|camera\s+guard)|\b(?:arm|armed|disarm|disarmed)\b"
    r"|\b(?:i\s*am|i'?m)\s+(?:leaving|going\s+out|heading\s+out|home|back)\b"
    r"|\b(?:leaving|going\s+out|heading\s+out)\s+(?:now|the\s+house|home)\b", re.I)

_NUM_UNITS = {"zero": 0, "oh": 0, "o": 0, "nought": 0, "one": 1, "two": 2, "three": 3, "four": 4,
              "for": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9}
_NUM_TEENS = {"ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
              "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19}
_NUM_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fourty": 40, "fifty": 50, "sixty": 60,
             "seventy": 70, "eighty": 80, "ninety": 90}


def spoken_digits(text: str) -> str:
    """Turn the number part of a PIN phrase into a digit string.
    'one two three four' -> '1234', 'twelve thirty four' -> '1234',
    'forty eight twenty nine' -> '4829', '1, 2, 3, 4' / '1-2-3-4' -> '1234'."""
    t = (text or "").lower().replace("-", " ")
    t = re.sub(r"(?<=\d)[,.](?=\d)", "", t)          # 1,234 / 9.012 -> 1234 / 9012
    toks = re.findall(r"\d+|[a-z]+", t)
    out: list[str] = []
    i = 0
    while i < len(toks):
        w = toks[i]
        if w.isdigit():
            out.append(w)
        elif w in _NUM_TEENS:
            out.append(str(_NUM_TEENS[w]))
        elif w in _NUM_TENS:
            v = _NUM_TENS[w]
            if i + 1 < len(toks) and toks[i + 1] in _NUM_UNITS and _NUM_UNITS[toks[i + 1]] != 0:
                v += _NUM_UNITS[toks[i + 1]]; i += 1
            out.append(str(v))
        elif w in _NUM_UNITS:
            if w in ("o", "for") and not out and not any(
                    x.isdigit() or x in _NUM_UNITS or x in _NUM_TEENS or x in _NUM_TENS for x in toks[i + 1:]):
                pass
            out.append(str(_NUM_UNITS[w]))
        elif w == "double" and i + 1 < len(toks) and toks[i + 1] in _NUM_UNITS:
            out.append(str(_NUM_UNITS[toks[i + 1]]) * 2); i += 1
        elif w == "hundred" and out:
            pass  # "twelve hundred ..." is not expected; ignore
        i += 1
    return "".join(out)


def _clean_phrase(text: str) -> str:
    t, _ = strip_wake(text or "")
    t = t.lower().replace("\u2019", "'")
    t = re.sub(r"[^a-z0-9',.\- ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def parse_guest_pin(text: str) -> tuple[bool, str]:
    """Return (is_pin_attempt, digits). digits is '' when no/garbled digits."""
    t = _clean_phrase(text)
    m = PIN_KW_RE.search(t)
    if m:
        rest = (t[:m.start()] + " " + t[m.end():])
        rest = re.sub(r"\b(?:is|code|pin|number)\b", " ", rest)
        return True, spoken_digits(rest)
    # Garbled keyword but exactly the digits of a PIN attempt ("SPIN 1234").
    if PIN_LOOSE_RE.search(t):
        d = spoken_digits(t)
        if len(d) == 4 and len(t.split()) <= 6:
            return True, d
    return False, ""


def is_guest_lock_phrase(text: str) -> str | None:
    """'end' for phrases that end guest access, None otherwise."""
    t = _clean_phrase(text)
    if parse_guest_pin(text)[0]:
        return None
    return "end" if LOCK_RE.match(t) else None


def is_security_command(text: str) -> bool:
    return bool(SECURITY_RE.search(_clean_phrase(text)))


def load_guest_pin() -> tuple[str | None, int]:
    """Read the 4-digit PIN and TTL from the private file on every request, so a
    changed PIN applies immediately. Never logs the value."""
    pin, ttl = None, GUEST_DEFAULT_TTL_MIN
    try:
        for line in GUEST_PIN_FILE.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k == "GUEST_PIN" and re.fullmatch(r"\d{4}", v):
                pin = v
            elif k == "GUEST_PIN_TTL_MINUTES":
                try:
                    ttl = max(1, min(24 * 60, int(float(v))))
                except ValueError:
                    pass
    except FileNotFoundError:
        pass
    except Exception:
        LOG.warning("guest PIN file unreadable")
    return pin, ttl


class GuestMode:
    def __init__(self) -> None:
        self.fails: deque[float] = deque()

    def _read(self) -> dict[str, Any]:
        try:
            return json.loads(GUEST_STATE_FILE.read_text())
        except Exception:
            return {}

    def _write(self, d: dict[str, Any]) -> None:
        tmp = GUEST_STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(d))
        os.chmod(tmp, 0o600)
        tmp.replace(GUEST_STATE_FILE)

    def active_until(self) -> float:
        return float(self._read().get("until", 0) or 0)

    def active(self) -> bool:
        return self.active_until() > time.time()

    def enable(self, ttl_min: int) -> float:
        until = time.time() + ttl_min * 60
        self._write({"until": until, "enabled_at": time.time()})
        self.fails.clear()
        return until

    def disable(self) -> bool:
        was = self.active()
        self._write({"until": 0})
        return was

    def locked_out(self) -> bool:
        now = time.time()
        while self.fails and now - self.fails[0] > GUEST_LOCKOUT_S:
            self.fails.popleft()
        return len(self.fails) >= GUEST_MAX_FAILS

    def fail(self) -> None:
        self.fails.append(time.time())


GUEST = GuestMode()


def redact_pin(text: str | None) -> str | None:
    """Hide digits of anything that looks like a guest PIN phrase before logging."""
    if not text:
        return text
    if PIN_KW_RE.search(text) or (PIN_LOOSE_RE.search(text) and len(spoken_digits(text)) >= 3):
        return re.sub(r"\d", "#", text)
    return text


# --- PPB-13: TV voice guard -------------------------------------------------
# On Dec 29-30, 2026 every false wake happened while the Apple TV
# (media_player.bedroom_bedroom) was "playing": TV dialogue woke the Echo Show,
# and voice-gate passed the unverified TV voice on as "accepted-basic", so the
# TV's words reached the LLM / local intents and opened follow-up turns.
# While the TV is playing, a turn whose speaker was not verified is rejected
# silently (the same sentinel HA answers with empty speech). Follow-up turns go
# through the same STT path, so they need a verified speaker too.
TV_GUARD_ENABLED = os.environ.get("TV_GUARD", "1") != "0"
TV_GUARD_ENTITIES = [e.strip() for e in os.environ.get(
    "TV_GUARD_ENTITIES", "media_player.bedroom_bedroom,media_player.bedroom_my_room_tv").split(",") if e.strip()]
# "Verified" is the gate's own verdict (decision "accepted"), not a raw score
# cut: genuine verified turns scored as low as 0.272 (multi-voice), while two
# TV turns on Dec 29 (one wake and one follow-up) were accepted at 0.325 and 0.338. A score cut at 0.30
# would reject the genuine 0.272 turn and still pass those TV turns, and 0.35
# would reject genuine turns at 0.272-0.347. Unverified TV turns on Dec 29-30
# scored <= 0.136 and were "accepted-basic".
TV_PLAYING_STATES = {"playing"}
HASS_HTTP = os.environ.get("HASS_HTTP", "http://host.docker.internal:8123")


class TvState:
    """Latest state of the TV media players, refreshed from HA in the background."""

    def __init__(self) -> None:
        self.states: dict[str, str] = {}
        self.updated = 0.0
        self.ok = False

    def playing(self) -> tuple[bool, str]:
        for e in TV_GUARD_ENTITIES:
            st = self.states.get(e)
            if st in TV_PLAYING_STATES:
                return True, f"{e}={st}"
        return False, ",".join(f"{e}={self.states.get(e)}" for e in TV_GUARD_ENTITIES)

    async def run_forever(self, token: str) -> None:
        headers = {"Authorization": "Bearer " + token}
        last_err = 0.0
        async with ClientSession() as sess:
            while True:
                try:
                    new: dict[str, str] = {}
                    for e in TV_GUARD_ENTITIES:
                        async with sess.get(f"{HASS_HTTP}/api/states/{e}", headers=headers, timeout=5) as r:
                            if r.status == 200:
                                new[e] = str((await r.json()).get("state"))
                            elif r.status == 404:
                                new[e] = "missing"
                            else:
                                raise RuntimeError(f"HTTP {r.status}")
                    self.states, self.updated, self.ok = new, time.time(), True
                except Exception as ex:
                    self.ok = False
                    if time.time() - last_err > 300:
                        LOG.warning("TV guard: cannot read TV state from HA: %s", ex)
                        last_err = time.time()
                await asyncio.sleep(2)


TV = TvState()


def tv_guard_blocks(lock: bool, accepted: bool, score: float | None, tv_playing: bool,
                    guest_active: bool) -> bool:
    """True when a turn must be rejected silently because the TV is playing and
    the speaker was not verified in a TV-guarded turn."""
    if not TV_GUARD_ENABLED or not tv_playing or not lock or guest_active:
        return False
    # The gate's own verdict decides: multi-voice verification can accept
    # Poojith below 0.30 (0.272 on Dec 23), so the score is only logged.
    return not accepted


# ----------------------------------------------------------------- wyoming handler
INFO = Info(asr=[AsrProgram(
    name="voice-gate", description="Voice lock + Speech-to-Phrase, Whisper fallback",
    attribution=Attribution(name="local", url="http://127.0.0.1"), installed=True, version="1.0",
    models=[AsrModel(name="voice-gate", description="voice-gate", languages=["en"],
                     attribution=Attribution(name="local", url="http://127.0.0.1"),
                     installed=True, version="1.0")])])


class GateHandler(AsyncEventHandler):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.conv = AudioChunkConverter(rate=RATE, width=WIDTH, channels=CHANNELS)
        self.buf = bytearray()
        self.lang = "en"
        self.t_start = 0.0
        self.stp: StpStream | None = None

    async def handle_event(self, event: Event) -> bool:
        if Describe.is_type(event.type):
            await self.write_event(INFO.event())
            return True
        if Transcribe.is_type(event.type):
            self.lang = (Transcribe.from_event(event).language or "en")[:2]
            return True
        if AudioStart.is_type(event.type):
            self.buf.clear(); self.t_start = time.time()
            self.stp = StpStream(self.lang)
            return True
        if AudioChunk.is_type(event.type):
            audio = self.conv.convert(AudioChunk.from_event(event)).audio
            self.buf.extend(audio)
            if self.stp:
                self.stp.feed(audio)
            return True
        if AudioStop.is_type(event.type):
            text = await self.process(bytes(self.buf))
            await self.write_event(Transcript(text=text).event())
            return False
        return True

    async def process(self, pcm: bytes) -> str:
        t0 = time.time()
        loop = asyncio.get_running_loop()
        rid = dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        lock = bool(SETTINGS.get("lock_enabled")) and voiceprint() is not None
        th = float(SETTINGS["threshold"])
        rec: dict[str, Any] = {"id": rid, "ts": t0, "source": "voice", "lock_enabled": lock,
                               "threshold": th, "audio_s": round(len(pcm) / (RATE * WIDTH), 2)}
        lat: dict[str, float] = {}

        async def do_verify() -> tuple[bool, float | None, bytes, dict[str, Any] | None]:
            vp = voiceprint()
            if vp is None or SPK.model is None:
                return (not lock), None, pcm, None
            t = time.time()
            ok, sc, out_pcm, mv = await loop.run_in_executor(
                POOL, SPK.verify_and_extract, pcm, vp, th, SETTINGS
            )
            lat["embed"] = mv["whole_ms"]
            if mv["extra_ms"]:
                lat["multi_voice"] = mv["extra_ms"]
            lat["verify_total"] = round((time.time() - t) * 1000)
            return ok, sc, out_pcm, mv

        async def do_stp() -> str:
            t = time.time()
            if self.stp is None:
                self.stp = StpStream(self.lang); self.stp.feed(pcm)
            txt = await self.stp.finish()
            lat["stp"] = round((time.time() - t) * 1000)
            return txt

        async def do_stp_pcm(audio_pcm: bytes) -> str:
            t = time.time()
            try:
                txt = (await transcribe(STP, audio_pcm, self.lang, timeout=20)).strip()
            except Exception as e:
                LOG.warning("speech-to-phrase (extracted) failed: %s", e)
                txt = ""
            lat["stp_extracted"] = round((time.time() - t) * 1000)
            return txt

        async def do_whisper(audio_pcm: bytes = pcm) -> str:
            t = time.time()
            try:
                raw = await transcribe(WHISPER, audio_pcm, self.lang, timeout=60)
            except Exception as e:
                LOG.error("whisper failed: %s", e)
                raw, rec["error"] = "", f"whisper: {e}"
            lat["whisper"] = round((time.time() - t) * 1000)
            return raw

        stp_task = asyncio.create_task(do_stp())
        whisper_task: asyncio.Task | None = None
        score: float | None = None
        accepted = True
        target_pcm = pcm
        mv_info: dict[str, Any] | None = None

        if lock:
            # verify first so rejected audio is never sent to Whisper
            accepted, score, target_pcm, mv_info = await do_verify()
        elif voiceprint() is not None:
            # lock off: still score in the background for the log / tuning
            whisper_task = asyncio.create_task(do_whisper(pcm))
            _, score, _, mv_info = await do_verify()

        used_mv = bool(mv_info and mv_info.get("multi_voice"))
        if not used_mv and whisper_task is None:
            # fast path: speculative Whisper in parallel with STP's last bit.
            # Also for unverified speakers, whose words are now needed to tell
            # basic commands from security commands / the guest PIN.
            whisper_task = asyncio.create_task(do_whisper(pcm))

        if used_mv:
            # Discard raw mixed STP stream and transcribe ONLY target speaker's extracted audio
            if not stp_task.done():
                stp_task.cancel()
            stp_raw = await do_stp_pcm(target_pcm)
        else:
            stp_raw = await stp_task

        stp_text, _ = strip_wake(stp_raw) if stp_raw else ("", None)
        rec["score"] = None if score is None else round(score, 4)
        rec["stp_text"] = redact_pin(stp_raw)
        if mv_info is not None:
            rec["whole_score"] = mv_info["whole_score"]
            if mv_info["win_count"]:
                rec["multi_voice"] = {
                    "used": used_mv,
                    "win_count": mv_info["win_count"],
                    "win_max": mv_info["win_max"],
                    "reembed_score": mv_info["reembed_score"],
                    "kept_s": mv_info["kept_s"],
                    "total_s": mv_info["total_s"],
                }

        if lock and not accepted:
            # Unverified speaker: still transcribe (STP already ran; Whisper only
            # if STP had no match) so basic commands and the guest PIN work.
            cand, cand_engine = stp_text, "speech-to-phrase"
            if cand and is_confusable_fan_phrase(cand):
                raw = await whisper_task if whisper_task else await do_whisper(pcm)
                wtext, wake = strip_wake(raw)
                rec.update(whisper_raw=raw.strip(), stripped_wake=wake)
                whisper_task = None
                new_cand, note = fan_cross_check(cand, wtext)
                if note:
                    rec["crosscheck"] = note
                    rec["heard"] = redact_pin(cand)
                    cand, cand_engine = new_cand, "faster-whisper"
            if not cand and cand_engine == "speech-to-phrase":
                raw = await whisper_task if whisper_task else await do_whisper(pcm)
                cand, wake = strip_wake(raw)
                cand_engine = "faster-whisper"
                rec.update(whisper_raw=raw.strip(), stripped_wake=wake)
            text, decision, guest_event = self.unverified_decision(cand, rec)
            rec.update(decision=decision, stt_engine=cand_engine, transcript=text)
            if text != cand:
                rec["heard"] = redact_pin(cand)
            if stp_text and whisper_task and not whisper_task.done():
                whisper_task.cancel()
            if guest_event:
                rec["guest"] = guest_event
        else:
            rec["decision"] = "accepted" if lock else "pass-through"
            if stp_text and is_confusable_fan_phrase(stp_text):
                raw = await whisper_task if whisper_task else await do_whisper(target_pcm)
                wtext, wake = strip_wake(raw)
                rec.update(stt_engine="speech-to-phrase", whisper_raw=raw.strip(),
                           stripped_wake=wake, transcript=stp_text)
                text = stp_text
                new_text, note = fan_cross_check(stp_text, wtext)
                if note:
                    rec.update(crosscheck=note, heard=redact_pin(stp_text),
                               stt_engine="faster-whisper", transcript=new_text)
                    text = new_text
            elif stp_text:
                rec.update(stt_engine="speech-to-phrase", transcript=stp_text)
                text = stp_text
                if whisper_task and not whisper_task.done():
                    whisper_task.cancel()
            else:
                raw = await whisper_task if whisper_task else await do_whisper(target_pcm)
                text, wake = strip_wake(raw)
                rec.update(stt_engine="faster-whisper", whisper_raw=raw.strip(), transcript=text,
                           stripped_wake=wake)
            g = self.guest_phrase(text, rec)
            if g is not None:
                text, ev = g
                rec.update(heard=redact_pin(rec.get("transcript")), transcript=text, guest=ev, decision=rec["decision"] + " (guest-mode phrase)")
        speaker_verified = bool(lock and accepted)
        if text and text != SENTINEL and is_hallucination_phrase(text, verified=speaker_verified):
            rec.update(heard=redact_pin(text), transcript=SENTINEL,
                       decision=str(rec.get("decision", "")) + " (dropped whisper silence hallucination)")
            text = SENTINEL
        elif not (text or "").strip() and "crosscheck" in rec:
            rec.update(transcript=SENTINEL,
                       decision=str(rec.get("decision", "")) + " (dropped: no command heard)")
            text = SENTINEL
        tv_playing, tv_desc = TV.playing()
        rec["tv"] = tv_desc
        if text != SENTINEL and tv_guard_blocks(lock, accepted, score, tv_playing, GUEST.active()):
            rec.update(heard=redact_pin(text) if text else rec.get("heard"), transcript=SENTINEL,
                       decision=str(rec.get("decision", "")) + " (rejected: TV playing, speaker not verified)")
            text = SENTINEL
        if "whisper_raw" in rec:
            rec["whisper_raw"] = redact_pin(rec["whisper_raw"])
        lat["gate"] = round((time.time() - t0) * 1000)
        lat["listen"] = round((t0 - self.t_start) * 1000) if self.t_start else None
        rec["latency_ms"] = lat
        rec["audio"] = await loop.run_in_executor(POOL, ILOG.save_audio, rid, t0, pcm)
        if score is not None:
            mv_tag = ""
            if mv_info and mv_info["win_count"]:
                mv_tag = (f" whole={mv_info['whole_score']:.4f} win_max={mv_info['win_max']} "
                          f"kept={mv_info['kept_s']}/{mv_info['total_s']}s mv={used_mv}")
            with open(LOGS / "scores.log", "a") as f:
                f.write(f"{dt.datetime.now().isoformat(timespec='seconds')} {rid} score={score:.4f} "
                        f"threshold={th:.2f} lock={lock} decision={rec['decision']}{mv_tag}\n")
        if mv_info and mv_info["win_count"]:
            LOG.info(
                "req %s decision=%s engine=%s score=%s whole_score=%s win_max=%s kept_sec=%s/%s mv=%s gate_ms=%s text=%r",
                rid, rec["decision"], rec.get("stt_engine"), rec["score"],
                mv_info["whole_score"], mv_info["win_max"], mv_info["kept_s"], mv_info["total_s"],
                used_mv, lat["gate"], text,
            )
        else:
            LOG.info("req %s decision=%s engine=%s score=%s gate_ms=%s text=%r", rid, rec["decision"],
                     rec.get("stt_engine"), rec["score"], lat["gate"], text)
        ILOG.pending.append(rec)
        return text


    # -- guest PIN / command-class policy ---------------------------------
    def guest_phrase(self, text: str, rec: dict[str, Any]) -> tuple[str, str] | None:
        """Handle PIN / re-lock phrases. Returns (reply sentinel, event) or None."""
        attempt, digits = parse_guest_pin(text)
        if attempt:
            pin, ttl = load_guest_pin()
            if GUEST.locked_out():
                return GUEST_BAD_SENTINEL, "pin_locked_out"
            if pin is not None and len(digits) == 4 and hmac.compare_digest(digits, pin):
                GUEST.enable(ttl)
                rec["guest_ttl_min"] = ttl
                return GUEST_ON_SENTINEL, "pin_ok"
            GUEST.fail()
            return GUEST_BAD_SENTINEL, "pin_wrong"
        if is_guest_lock_phrase(text):
            was = GUEST.disable()
            return (GUEST_OFF_SENTINEL, "locked") if was else (GUEST_NONE_SENTINEL, "lock_noop")
        return None

    def unverified_decision(self, cand: str, rec: dict[str, Any]) -> tuple[str, str, str | None]:
        g = self.guest_phrase(cand, rec)
        if g is not None:
            return g[0], "guest-" + g[1], g[1]
        if GUEST.active():
            return cand, "guest-mode", None
        if is_security_command(cand):
            return SENTINEL, "rejected", None
        if not cand.strip():
            return SENTINEL, "rejected", None
        return cand, "accepted-basic (speaker not verified)", None


# ----------------------------------------------------------------- HA pipeline poller
class HassPoller:
    """Joins HA pipeline debug runs with gate records and logs typed runs too."""

    def __init__(self, token: str) -> None:
        self.token = token
        self.mid = 0

    async def call(self, ws, payload: dict[str, Any]) -> Any:
        self.mid += 1
        payload = {"id": self.mid, **payload}
        await ws.send_json(payload)
        while True:
            msg = await ws.receive(timeout=30)
            if msg.type != WSMsgType.TEXT:
                raise RuntimeError("ws closed")
            data = json.loads(msg.data)
            if data.get("id") == payload["id"] and data.get("type") == "result":
                if not data.get("success"):
                    raise RuntimeError(str(data.get("error")))
                return data.get("result")

    async def run_forever(self) -> None:
        while True:
            try:
                async with ClientSession() as s, s.ws_connect(HASS_WS, heartbeat=30) as ws:
                    await ws.receive_json()
                    await ws.send_json({"type": "auth", "access_token": self.token})
                    ok = await ws.receive_json()
                    if ok.get("type") != "auth_ok":
                        LOG.error("HA auth failed; poller sleeping")
                        await asyncio.sleep(300); continue
                    LOG.info("connected to HA websocket")
                    first = True
                    while True:
                        await self.tick(ws, mark_only=first)
                        first = False
                        await asyncio.sleep(3)
            except Exception as e:
                LOG.warning("HA poller: %s", e)
                await asyncio.sleep(10)

    async def tick(self, ws, mark_only: bool) -> None:
        pipes = await self.call(ws, {"type": "assist_pipeline/pipeline/list"})
        pid = next((p["id"] for p in pipes.get("pipelines", []) if p.get("name") == PIPELINE_NAME), None)
        if not pid:
            return
        runs = (await self.call(ws, {"type": "assist_pipeline/pipeline_debug/list", "pipeline_id": pid})).get("pipeline_runs", [])
        for run in runs:
            rid = run.get("pipeline_run_id")
            if not rid or rid in ILOG.seen_runs:
                continue
            if mark_only:  # do not re-log runs from before a restart
                ILOG.seen_runs.add(rid); continue
            got = await self.call(ws, {"type": "assist_pipeline/pipeline_debug/get",
                                       "pipeline_id": pid, "pipeline_run_id": rid})
            events = got.get("events", [])
            types = [e.get("type") for e in events]
            started = _ts(events[0]["timestamp"]) if events else time.time()
            if "run-end" not in types and "error" not in types and time.time() - started < 240:
                continue  # still running
            ILOG.seen_runs.add(rid)
            await self.log_run(rid, events)
        # flush gate records that never matched a run (e.g. HA error)
        now = time.time()
        for rec in list(ILOG.pending):
            if now - rec["ts"] > 240:
                ILOG.pending.remove(rec)
                rec["note"] = "no matching HA pipeline run"
                await ILOG.write(rec)

    async def log_run(self, run_id: str, events: list[dict[str, Any]]) -> None:
        ev = {}
        for e in events:
            ev.setdefault(e["type"], e)
        stage = {}
        for a, b, name in (("stt-start", "stt-end", "stt"), ("intent-start", "intent-end", "intent"),
                           ("tts-start", "tts-end", "tts"), ("run-start", "run-end", "pipeline")):
            if a in ev and b in ev:
                stage[name] = round((_ts(ev[b]["timestamp"]) - _ts(ev[a]["timestamp"])) * 1000)
        prog = [e for e in events if e["type"] == "intent-progress"]
        if prog and "intent-start" in ev:
            stage["llm_first_token"] = round((_ts(prog[0]["timestamp"]) - _ts(ev["intent-start"]["timestamp"])) * 1000)
        idata = (ev.get("intent-start") or {}).get("data") or {}
        edata = (ev.get("intent-end") or {}).get("data") or {}
        out = edata.get("intent_output") or {}
        resp = out.get("response") or {}
        speech = (((resp.get("speech") or {}).get("plain") or {}).get("speech")) or ""
        stt_text = (((ev.get("stt-end") or {}).get("data") or {}).get("stt_output") or {}).get("text")
        local = edata.get("processed_locally")
        handled = ("local intents" if local else f"LLM ({idata.get('engine')})") if "intent-end" in ev else None
        err = (ev.get("error") or {}).get("data")
        rec = None
        if stt_text is not None:  # voice: find the gate record
            for cand in list(ILOG.pending):
                if norm(cand.get("transcript")) == norm(stt_text):
                    rec = cand; ILOG.pending.remove(cand); break
            if rec is None:
                rec = {"id": dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6],
                       "ts": _ts(events[0]["timestamp"]), "source": "voice (not via voice-gate)",
                       "transcript": redact_pin(stt_text)}
        else:
            rec = {"id": dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6],
                   "ts": _ts(events[0]["timestamp"]) if events else time.time(),
                   "source": "typed", "text": redact_pin(idata.get("intent_input")), "stt_engine": None,
                   "decision": "typed (login + 2FA, not voice-verified)"}
        rec.update(pipeline_run_id=run_id, intent_input=redact_pin(idata.get("intent_input")),
                   handled_by=handled, processed_locally=local, response=speech,
                   response_type=resp.get("response_type"),
                   targets=[t.get("name") for t in ((resp.get("data") or {}).get("success") or [])],
                   error=rec.get("error") or (err and f"{err.get('code')}: {err.get('message')}"))
        lat = rec.setdefault("latency_ms", {})
        lat.update({f"ha_{k}": v for k, v in stage.items()})
        # end-to-end from end of speech (or typed submit) to response ready
        lat["total"] = (lat.get("gate") or 0) + (stage.get("intent") or 0) + (stage.get("tts") or 0) \
            if rec.get("source") == "voice" else stage.get("pipeline") or stage.get("intent") or 0
        await ILOG.write(rec)


def _ts(s: str) -> float:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


# ----------------------------------------------------------------- web (enroll + log)
ENROLL_SESSION: dict[str, Any] = {"embs": []}
PHRASES = [
    "Hey Jarvis, what time is it?",
    "Turn on the test light in the living room.",
    "Add milk, eggs, and bread to my shopping list.",
    "What's the weather going to be like tomorrow morning?",
    "Set a timer for ten minutes.",
    "Jarvis, give me a quick tip for sleeping better.",
    "Turn off all the lights in the house.",
    "Remind me to call my mother on Sunday evening.",
    "Play some relaxing music in the bedroom.",
    "My voice is my password, please verify me.",
    "The quick brown fox jumps over the lazy dog.",
    "How long will it take to drive to work today?",
]


def check_auth(request: web.Request) -> bool:
    user, pw = os.environ.get("ENROLL_USER", ""), os.environ.get("ENROLL_PASSWORD", "")
    if not user or not pw:
        return False
    h = request.headers.get("Authorization", "")
    if not h.startswith("Basic "):
        return False
    try:
        u, _, p = base64.b64decode(h[6:]).decode().partition(":")
    except Exception:
        return False
    return hmac.compare_digest(u, user) and hmac.compare_digest(p, pw)


@web.middleware
async def auth_mw(request: web.Request, handler):
    if not check_auth(request):
        await asyncio.sleep(1)
        return web.Response(status=401, headers={"WWW-Authenticate": 'Basic realm="Jarvis voice"'})
    return await handler(request)


@web.middleware
async def prefix_mw(request: web.Request, handler):
    return await handler(request)


def pcm_from_request(body: bytes) -> bytes:
    if body[:4] == b"RIFF":
        with wave.open(io.BytesIO(body)) as w:
            if w.getframerate() != RATE or w.getsampwidth() != 2 or w.getnchannels() != 1:
                raise web.HTTPBadRequest(text="need 16 kHz mono 16-bit")
            return w.readframes(w.getnframes())
    return body


async def api_enroll_sample(request: web.Request) -> web.Response:
    pcm = pcm_from_request(await request.read())
    secs = len(pcm) / (RATE * WIDTH)
    if secs < 1.0:
        return web.json_response({"ok": False, "error": "too short, try again"})
    emb = await asyncio.get_running_loop().run_in_executor(POOL, SPK.embed, pcm)
    del pcm  # raw enrollment audio is never written to disk
    ENROLL_SESSION["embs"].append(emb)
    return web.json_response({"ok": True, "count": len(ENROLL_SESSION["embs"]), "seconds": round(secs, 1)})


async def api_enroll_reset(request: web.Request) -> web.Response:
    ENROLL_SESSION["embs"] = []
    return web.json_response({"ok": True})


async def api_enroll_finish(request: web.Request) -> web.Response:
    body = await request.json()
    embs = ENROLL_SESSION["embs"]
    if len(embs) < 6:
        return web.json_response({"ok": False, "error": "record at least 6 phrases"})
    E = np.stack(embs)
    mean = E.mean(axis=0); mean /= np.linalg.norm(mean)
    loo = []
    for i in range(len(E)):
        m = np.delete(E, i, axis=0).mean(axis=0)
        loo.append(cosine(E[i], m))
    np.save(DATA / "voiceprint.npy", mean)
    np.save(DATA / "voiceprint_samples.npy", E)
    os.chmod(DATA / "voiceprint.npy", 0o600); os.chmod(DATA / "voiceprint_samples.npy", 0o600)
    s = SETTINGS
    suggested = max(s["threshold_floor"], min(s["threshold_ceiling"], round(min(loo) - 0.15, 2)))
    s["threshold"] = max(s["threshold"], s["threshold_floor"]) if not body.get("use_suggested") else suggested
    s["lock_enabled"] = bool(body.get("enable_lock", True))
    s["enrolled_at"] = time.time()
    s["enroll_samples"] = len(E)
    save_settings(s)
    ENROLL_SESSION["embs"] = []
    LOG.info("enrolled %d samples, loo min=%.3f mean=%.3f, lock=%s threshold=%.2f",
             len(E), min(loo), float(np.mean(loo)), s["lock_enabled"], s["threshold"])
    return web.json_response({"ok": True, "samples": len(E), "self_scores_min": round(min(loo), 3),
                              "self_scores_mean": round(float(np.mean(loo)), 3),
                              "suggested_threshold": suggested, "threshold": s["threshold"],
                              "lock_enabled": s["lock_enabled"]})


async def api_test(request: web.Request) -> web.Response:
    vp = voiceprint()
    if vp is None:
        return web.json_response({"ok": False, "error": "not enrolled yet"})
    pcm = pcm_from_request(await request.read())
    t = time.time()
    emb = await asyncio.get_running_loop().run_in_executor(POOL, SPK.embed, pcm)
    sc = cosine(emb, vp)
    return web.json_response({"ok": True, "score": round(sc, 3), "threshold": SETTINGS["threshold"],
                              "match": sc >= SETTINGS["threshold"], "ms": round((time.time() - t) * 1000)})


async def api_settings(request: web.Request) -> web.Response:
    s = SETTINGS
    if request.method == "POST":
        body = await request.json()
        if "lock_enabled" in body:
            if body["lock_enabled"] and voiceprint() is None:
                return web.json_response({"ok": False, "error": "enroll first"})
            s["lock_enabled"] = bool(body["lock_enabled"])
        if "threshold" in body:
            s["threshold"] = max(0.1, min(0.9, float(body["threshold"])))
        save_settings(s)
    return web.json_response({"ok": True, "lock_enabled": s["lock_enabled"], "threshold": s["threshold"],
                              "enrolled": voiceprint() is not None,
                              "enroll_samples": s.get("enroll_samples", 0)})


async def api_flag(request: web.Request) -> web.Response:
    body = await request.json()
    kind = "resolved" if body.get("resolve") else "manual"
    await ILOG.add_flag(str(body["id"]), kind, str(body.get("note", ""))[:500])
    return web.json_response({"ok": True})


async def api_log(request: web.Request) -> web.Response:
    flags = ILOG.read_flags()
    rows = ILOG.read_records(days=int(request.query.get("days", 7)))
    only = request.query.get("only")
    out = []
    for r in rows:
        fl = flags.get(r["id"], [])
        r["flags"] = fl
        r["resolved"] = any(f["kind"] == "resolved" for f in fl)
        if only == "flagged" and not (r.get("anomalous") or any(f["kind"] != "resolved" for f in fl)):
            continue
        out.append(r)
    return web.json_response(out)


async def audio(request: web.Request) -> web.Response:
    day, name = request.match_info["day"], request.match_info["name"]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) or not re.fullmatch(r"[\w-]+\.wav", name):
        raise web.HTTPNotFound()
    p = LOGS / "audio" / day / name
    if not p.exists():
        raise web.HTTPNotFound()
    return web.FileResponse(p, headers={"Content-Type": "audio/wav"})


async def page(request: web.Request) -> web.Response:
    return web.Response(text=PAGE.replace("__PHRASES__", json.dumps(PHRASES)), content_type="text/html")


async def log_page(request: web.Request) -> web.Response:
    return web.Response(text=LOG_PAGE, content_type="text/html")


# internal API on 127.0.0.1 only (for HA rest_command)
async def int_flag_last(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:
        body = {}
    # skip the "that was wrong" request itself: newest record that is not a flag command
    rows = ILOG.read_records(days=2, limit=20)
    target = next((r for r in rows if "wrong" not in norm(r.get("transcript") or r.get("text") or "")), None)
    if not target:
        return web.json_response({"ok": False})
    await ILOG.add_flag(target["id"], "manual", str(body.get("note") or "marked wrong from HA")[:500])
    return web.json_response({"ok": True, "id": target["id"]})


async def int_status(request: web.Request) -> web.Response:
    pin, ttl = load_guest_pin()
    until = GUEST.active_until()
    return web.json_response({"lock_enabled": SETTINGS["lock_enabled"], "threshold": SETTINGS["threshold"],
                              "enrolled": voiceprint() is not None, "model_loaded": SPK.model is not None,
                              "guest_pin_configured": pin is not None, "guest_ttl_min": ttl,
                              "guest_mode_active": until > time.time(),
                              "tv_guard": {"enabled": TV_GUARD_ENABLED, "ok": TV.ok, "states": TV.states,
                                           "playing": TV.playing()[0],
                                           "age_s": round(time.time() - TV.updated, 1) if TV.updated else None},
                              "guest_mode_until": dt.datetime.fromtimestamp(until).isoformat(timespec="seconds") if until > time.time() else None})


async def int_reload(request: web.Request) -> web.Response:
    SETTINGS.clear(); SETTINGS.update(load_settings())
    return web.json_response({"ok": True})


def make_web() -> web.Application:
    app = web.Application(middlewares=[auth_mw], client_max_size=20 * 1024**2)
    for prefix in ("", "/enroll"):
        app.router.add_get(prefix + "/", page)
        app.router.add_get(prefix + "/log", log_page)
        app.router.add_post(prefix + "/api/enroll-sample", api_enroll_sample)
        app.router.add_post(prefix + "/api/enroll-reset", api_enroll_reset)
        app.router.add_post(prefix + "/api/enroll-finish", api_enroll_finish)
        app.router.add_post(prefix + "/api/test", api_test)
        app.router.add_route("*", prefix + "/api/settings", api_settings)
        app.router.add_post(prefix + "/api/flag", api_flag)
        app.router.add_get(prefix + "/api/log", api_log)
        app.router.add_get(prefix + "/audio/{day}/{name}", audio)
    return app


def make_internal() -> web.Application:
    app = web.Application()
    app.router.add_post("/flag-last", int_flag_last)
    app.router.add_get("/status", int_status)
    app.router.add_post("/reload", int_reload)
    return app


async def retention_loop() -> None:
    while True:
        try:
            res = await asyncio.get_running_loop().run_in_executor(POOL, ILOG.retention)
            LOG.info("retention: %s", res)
        except Exception:
            LOG.exception("retention failed")
        await asyncio.sleep(86400)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    _ensure_dirs()
    SETTINGS.update(load_settings())
    save_settings(SETTINGS)
    await asyncio.get_running_loop().run_in_executor(None, SPK.load)
    # warm-up so the first real request is not slow
    await asyncio.get_running_loop().run_in_executor(POOL, SPK.embed, b"\x00\x00" * RATE)

    runners = []
    for app, host, port in ((make_web(), "0.0.0.0", 10311), (make_internal(), "0.0.0.0", 10312)):
        r = web.AppRunner(app, access_log=None); await r.setup()
        await web.TCPSite(r, host, port).start(); runners.append(r)
    token = os.environ.get("HASS_TOKEN", "")
    tasks = [asyncio.create_task(retention_loop())]
    if token:
        tasks.append(asyncio.create_task(HassPoller(token).run_forever()))
        if TV_GUARD_ENABLED:
            tasks.append(asyncio.create_task(TV.run_forever(token)))
    else:
        LOG.warning("no HASS_TOKEN; HA run details will not be logged")
    server = AsyncServer.from_uri("tcp://0.0.0.0:10310")
    LOG.info("voice-gate ready lock=%s threshold=%.2f enrolled=%s", SETTINGS["lock_enabled"],
             SETTINGS["threshold"], voiceprint() is not None)
    await server.run(partial(GateHandler))


PAGE = r"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Jarvis voice enrollment</title>
<style>body{font-family:system-ui,sans-serif;max-width:720px;margin:2rem auto;padding:0 1rem;background:#111;color:#eee}
button{font-size:1rem;padding:.6rem 1rem;margin:.3rem;border-radius:8px;border:0;background:#2d6cdf;color:#fff}
button.rec{background:#c0392b}button:disabled{opacity:.4}.ph{font-size:1.4rem;margin:1rem 0;padding:1rem;background:#222;border-radius:8px}
.ok{color:#5c5}.bad{color:#e55}small{color:#999}a{color:#8af}</style></head><body>
<h1>Jarvis voice enrollment</h1>
<p>Read each phrase in your normal voice, from where you usually talk to Jarvis.
Audio is turned into a voiceprint on the Beelink and then thrown away.</p>
<div id="st"></div>
<div class="ph" id="ph"></div>
<button id="rec">Hold to record</button> <button id="skip">Skip phrase</button>
<p><small id="info"></small></p>
<p><label><input type="checkbox" id="lock" checked> Turn on the voice lock after saving</label></p>
<button id="fin" disabled>Save voiceprint</button> <button id="reset">Start over</button>
<h2>Test my voice</h2><button id="test">Hold to test</button> <span id="tres"></span>
<h2>Settings</h2><p>Lock: <b id="lk"></b> · Threshold <input id="th" type="number" step="0.01" min="0.1" max="0.9" style="width:5em">
<button id="save">Save</button> <button id="toggle"></button></p>
<p><a href="log">Interaction log</a></p>
<script>
const PH=__PHRASES__;let i=0,count=0,ctx,src,proc,chunks=[],stream;
const $=id=>document.getElementById(id);
function show(){ $('ph').textContent=i<PH.length?`${i+1}/${PH.length}: "${PH[i]}"`:'All phrases done. Save the voiceprint.';
 $('st').textContent=`Recorded ${count} phrase(s). At least 8 recommended.`; $('fin').disabled=count<6;}
async function start(){ stream=await navigator.mediaDevices.getUserMedia({audio:true});
 ctx=new AudioContext(); src=ctx.createMediaStreamSource(stream); proc=ctx.createScriptProcessor(4096,1,1);
 chunks=[]; proc.onaudioprocess=e=>chunks.push(new Float32Array(e.inputBuffer.getChannelData(0)));
 src.connect(proc); proc.connect(ctx.destination);}
function stop(){ proc.disconnect(); src.disconnect(); stream.getTracks().forEach(t=>t.stop());
 const rate=ctx.sampleRate; ctx.close(); let n=chunks.reduce((a,c)=>a+c.length,0),all=new Float32Array(n),o=0;
 chunks.forEach(c=>{all.set(c,o);o+=c.length}); const r=rate/16000,m=Math.floor(n/r),pcm=new Int16Array(m);
 for(let k=0;k<m;k++){let s=all[Math.floor(k*r)];s=Math.max(-1,Math.min(1,s));pcm[k]=s<0?s*0x8000:s*0x7fff}
 return pcm.buffer;}
function hold(btn,onDone){ const go=async e=>{e.preventDefault();btn.classList.add('rec');btn.textContent='Recording… release to stop';await start()};
 const end=async e=>{e.preventDefault();if(!proc)return;btn.classList.remove('rec');btn.textContent=btn.dataset.l;const b=stop();proc=null;await onDone(b)};
 btn.dataset.l=btn.textContent; btn.addEventListener('mousedown',go);btn.addEventListener('touchstart',go);
 btn.addEventListener('mouseup',end);btn.addEventListener('touchend',end);}
const post=(u,b,j)=>fetch(u,{method:'POST',body:j?JSON.stringify(b):b,headers:j?{'Content-Type':'application/json'}:{'Content-Type':'application/octet-stream'}}).then(r=>r.json());
hold($('rec'),async b=>{const r=await post('api/enroll-sample',b);$('info').textContent=r.ok?`Saved (${r.seconds}s).`:r.error;
 if(r.ok){count=r.count;i++;} show();});
$('skip').onclick=()=>{i++;show()};
$('reset').onclick=async()=>{await post('api/enroll-reset',{},true);i=0;count=0;show()};
$('fin').onclick=async()=>{const r=await post('api/enroll-finish',{enable_lock:$('lock').checked},true);
 $('info').textContent=r.ok?`Voiceprint saved from ${r.samples} phrases. Your self-match: min ${r.self_scores_min}, avg ${r.self_scores_mean}. Threshold ${r.threshold} (suggested ${r.suggested_threshold}). Lock ${r.lock_enabled?'ON':'OFF'}.`:r.error; load();};
hold($('test'),async b=>{const r=await post('api/test',b);$('tres').innerHTML=r.ok?`score <b>${r.score}</b> vs ${r.threshold}: <span class="${r.match?'ok':'bad'}">${r.match?'match':'rejected'}</span> (${r.ms} ms)`:r.error});
async function load(){const s=await fetch('api/settings').then(r=>r.json());$('lk').textContent=s.lock_enabled?'ON':'OFF (pass-through)'+(s.enrolled?'':' · not enrolled');
 $('th').value=s.threshold;$('toggle').textContent=s.lock_enabled?'Turn lock off':'Turn lock on';$('toggle').onclick=async()=>{const r=await post('api/settings',{lock_enabled:!s.lock_enabled},true);if(!r.ok)alert(r.error);load()}}
$('save').onclick=async()=>{await post('api/settings',{threshold:parseFloat($('th').value)},true);load()};
show();load();
</script></body></html>"""

LOG_PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Jarvis interaction log</title><style>body{font-family:system-ui,sans-serif;margin:1rem;background:#111;color:#eee;font-size:14px}
table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid #333;padding:.35rem;vertical-align:top;text-align:left}
.a{color:#f96}.r{color:#5c5}button{font-size:.8rem}a{color:#8af}audio{height:28px;width:180px}</style></head><body>
<h1>Jarvis interaction log</h1><p><a href="./">Enrollment & settings</a> ·
<label><input type="checkbox" id="only"> flagged only</label> · days <input id="days" type="number" value="7" style="width:4em"> <button onclick="load()">Refresh</button></p>
<table><thead><tr><th>Time</th><th>Source / STT</th><th>Heard</th><th>Voice</th><th>Handled by → reply</th><th>Latency ms</th><th>Flags</th><th>Audio</th></tr></thead><tbody id="b"></tbody></table>
<script>
const esc=s=>(s==null?'':String(s)).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
async function flag(id,resolve){const note=resolve?'':prompt('What was wrong? (optional)')||'';await fetch('api/flag',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id,note,resolve})});load()}
async function load(){const rows=await fetch(`api/log?days=${days.value}${only.checked?'&only=flagged':''}`).then(r=>r.json());
b.innerHTML=rows.map(r=>{const l=r.latency_ms||{};const fl=(r.anomalies||[]).concat((r.flags||[]).map(f=>f.kind+(f.note?': '+f.note:'')));
return `<tr><td>${new Date(r.ts*1000).toLocaleString()}<br><small>${esc(r.id)}</small></td><td>${esc(r.source)}<br>${esc(r.stt_engine||'')}</td>
<td>${esc(r.transcript||r.text)}${r.whisper_raw&&r.whisper_raw!==r.transcript?'<br><small>raw: '+esc(r.whisper_raw)+'</small>':''}</td>
<td>${esc(r.decision)}${r.score!=null?'<br>score '+r.score+' / '+r.threshold:''}</td>
<td>${esc(r.handled_by)}<br>${esc(r.response)}</td><td>total ${l.total??''}<br><small>${esc(JSON.stringify(l))}</small></td>
<td class="${r.resolved?'r':'a'}">${esc(fl.join(', '))}<br><button onclick="flag('${r.id}',false)">mark wrong</button>${fl.length?` <button onclick="flag('${r.id}',true)">resolved</button>`:''}</td>
<td>${r.audio?`<audio controls preload="none" src="${esc(r.audio)}"></audio>`:''}</td></tr>`}).join('')}
load();</script></body></html>"""

if __name__ == "__main__":
    asyncio.run(main())
