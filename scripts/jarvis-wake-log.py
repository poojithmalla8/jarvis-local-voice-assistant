#!/usr/bin/env python3
"""jarvis-wake-log: local, bounded log of Echo Show (TECHO5) wake events, including near misses.

Reads (never changes) the TECHO5 wake clips kept on the Echo Show through Home Assistant's
esphome.jarvis_wake_clips action (needs switch.bedroom_jarvis_microphone_keep_wake_clips on),
plus voice-gate's interaction log. Each new clip is written once to a JSONL log with:
  - clip kind: wake | nearmiss (scored >= 0.5 but under the threshold) | mistake | noise
  - time (UTC and PT), slot, wake word model, peak score, cutoff it was judged against
  - context at that moment from HA history: room floor dBFS, Apple TV / TCL TV state,
    Echo speaker state, wake thresholds, noise reduction, mute, follow-up time
  - the matching voice-gate turn, if any (decision, transcript, speaker score)
Also logs voice-gate turns that no clip matched.

Gap: attempts that never scored 0.5 are not reported by TECHO5 at all, so they cannot appear here.

Outputs (all under LOG_DIR, mode 700/600):
  wake-events.jsonl   capped at MAX_BYTES, keeps the newest KEEP_BYTES when trimmed
  state.json          clip ids / voice-gate ids already logged (bounded)
  summary.txt         human-readable table of the latest events (newest first)
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

PT = ZoneInfo("America/Los_Angeles")
LOG_DIR = Path(os.environ.get("WAKE_LOG_DIR", "/mnt/ssd/voice-assistant/wake-log"))
VG_DIR = Path("/mnt/ssd/voice-assistant/logs/jsonl")
HA_DB = "file:/mnt/ssd/voice-assistant/hass/home-assistant_v2.db?mode=ro"
TOKEN_FILE = Path.home() / "pi-setup" / "voice-gate-token.txt"
MAX_BYTES = 5 * 1024 * 1024
KEEP_BYTES = 4 * 1024 * 1024
MAX_SEEN = 3000
KINDS = ["nearmiss", "wake", "mistake", "noise"]

CONTEXT = {
    "room_floor_dbfs": "sensor.bedroom_jarvis_microphone_room_floor",
    "apple_tv": "media_player.bedroom_bedroom",
    "tcl_tv": "media_player.bedroom_my_room_tv",
    "echo_speaker": "media_player.bedroom_jarvis_speaker",
    "thr_hey_jarvis": "number.bedroom_jarvis_assistant_1_wake_word_threshold",
    "thr_hey_jarvis_playing": "number.bedroom_jarvis_assistant_1_wake_word_threshold_playing",
    "thr_jarvis": "number.bedroom_jarvis_assistant_2_wake_word_threshold",
    "thr_jarvis_playing": "number.bedroom_jarvis_assistant_2_wake_word_threshold_playing",
    "noise_reduction": "switch.bedroom_jarvis_microphone_microphone_noise_reduction",
    "mic_mute": "switch.bedroom_jarvis_microphone_microphone_mute",
    "follow_up_1": "number.bedroom_jarvis_assistant_1_follow_up_time",
    "follow_up_2": "number.bedroom_jarvis_assistant_2_follow_up_time",
}


def token() -> str:
    tok = None
    for line in TOKEN_FILE.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            if k.strip() == "HASS_TOKEN" or tok is None:
                tok = v.strip().strip('"').strip("'")
            if k.strip() == "HASS_TOKEN":
                break
        else:
            tok = line
    return tok or ""


def ha_get(path: str):
    req = urllib.request.Request("http://127.0.0.1:8123" + path, headers={"Authorization": "Bearer " + token()})
    return json.load(urllib.request.urlopen(req, timeout=20))


def list_clips(kind: str) -> list[dict]:
    out, page = [], 0
    while True:
        req = urllib.request.Request(
            "http://127.0.0.1:8123/api/services/esphome/jarvis_wake_clips?return_response",
            data=json.dumps({"kind": kind, "page": page}).encode(),
            headers={"Authorization": "Bearer " + token(), "Content-Type": "application/json"},
            method="POST",
        )
        resp = json.load(urllib.request.urlopen(req, timeout=30)).get("service_response", {})
        out.extend(resp.get("clips", []))
        page += 1
        if page >= int(resp.get("pages", 1) or 1) or page > 10:
            return out


def parse_utc(s: str) -> float | None:
    if not s:
        return None
    try:
        s = s.replace("Z", "+00:00")
        d = datetime.fromisoformat(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.timestamp()
    except ValueError:
        return None


def pt(ts: float) -> str:
    return datetime.fromtimestamp(ts, PT).strftime("%Y-%m-%d %I:%M:%S %p PT")


class History:
    def __init__(self):
        self.db = None
        try:
            self.db = sqlite3.connect(HA_DB, uri=True, timeout=5)
            cols = [r[1] for r in self.db.execute("pragma table_info(states)")]
            self.has_meta = "metadata_id" in cols and self.db.execute(
                "select 1 from states where entity_id is not null limit 1").fetchone() is None
        except sqlite3.Error:
            self.db = None

    def at(self, entity: str, ts: float):
        if self.db is None:
            return None
        try:
            if self.has_meta:
                q = ("select s.state from states s join states_meta m on s.metadata_id=m.metadata_id "
                     "where m.entity_id=? and s.last_updated_ts<=? order by s.last_updated_ts desc limit 1")
            else:
                q = "select state from states where entity_id=? and last_updated_ts<=? order by last_updated_ts desc limit 1"
            r = self.db.execute(q, (entity, ts)).fetchone()
            return r[0] if r else None
        except sqlite3.Error:
            return None


def load_turns(self_since: float) -> list[tuple[float, dict]]:
    """TECHO5's esphome.techo5_voice turn reports from HA's recorder (read-only)."""
    out = []
    try:
        db = sqlite3.connect(HA_DB, uri=True, timeout=5)
        q = ("select e.time_fired_ts, d.shared_data from events e "
             "join event_types t on e.event_type_id=t.event_type_id "
             "left join event_data d on e.data_id=d.data_id "
             "where t.event_type='esphome.techo5_voice' and e.time_fired_ts>=? order by e.time_fired_ts")
        for ts, data in db.execute(q, (self_since,)):
            try:
                out.append((float(ts), json.loads(data or "{}")))
            except (TypeError, ValueError):
                pass
        db.close()
    except sqlite3.Error:
        pass
    return out


def turn_view(ts: float, j: dict) -> dict:
    return {
        "id": j.get("id"),
        "trigger": j.get("trigger"),
        "wake_word": j.get("wake_word"),
        "wake_score": j.get("wake_score"),
        "ended": j.get("ended"),
        "reason": j.get("reason"),
        "error": (j.get("error") or "")[:120] or None,
        "heard": (j.get("heard") or "")[:120],
        "reply": (j.get("reply") or "")[:120],
        "ended_at_pt": pt(ts),
    }


def turn_is_problem(j: dict) -> bool:
    heard = (j.get("heard") or "").strip().lower()
    reply = (j.get("reply") or "").lower()
    return (j.get("ended") in ("no_speech", "error")
            or j.get("reason") == "wake_rejected"
            or "voice authentication rejected" in heard
            or "voice authentication rejected" in reply)


def rnd(ctx: dict) -> dict:
    try:
        ctx["room_floor_dbfs"] = round(float(ctx["room_floor_dbfs"]), 1)
    except (TypeError, ValueError, KeyError):
        pass
    return ctx


def load_vg() -> list[dict]:
    rows = []
    for f in sorted(VG_DIR.glob("*.jsonl"))[-3:]:
        try:
            for line in f.read_text().splitlines():
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("source") == "voice":
                    rows.append(r)
        except OSError:
            pass
    return rows


def vg_view(r: dict) -> dict:
    t = (r.get("transcript") or "")
    return {
        "id": r.get("id"),
        "decision": r.get("decision"),
        "engine": r.get("stt_engine"),
        "transcript": t[:120],
        "speaker_score": r.get("score"),
        "audio_s": r.get("audio_s"),
    }


def main() -> int:
    LOG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(LOG_DIR, 0o700)
    state_p = LOG_DIR / "state.json"
    log_p = LOG_DIR / "wake-events.jsonl"
    try:
        state = json.loads(state_p.read_text())
    except (OSError, ValueError):
        state = {"clips": [], "vg": [], "turns": [], "started": datetime.now(PT).isoformat()}
    seen_clips, seen_vg = set(state.get("clips", [])), set(state.get("vg", []))
    seen_turns = set(state.get("turns", []))

    try:
        keep = ha_get("/api/states/switch.bedroom_jarvis_microphone_keep_wake_clips").get("state")
    except Exception as e:  # HA down
        print("HA not reachable:", type(e).__name__)
        return 0

    clips = []
    if keep == "on":
        for k in KINDS:
            try:
                clips.extend(list_clips(k))
            except Exception as e:
                print("wake_clips", k, "failed:", type(e).__name__)
    else:
        print("Keep wake clips is", keep, "- no device clips to read")

    vg = load_vg()
    hist = History()
    new = []
    matched_vg = set()

    for c in clips:
        cid = c.get("id")
        ts = parse_utc(c.get("at", ""))
        if not cid or ts is None:
            continue
        # match a voice-gate voice turn that started within -1..+20 s of the clip
        best = None
        for r in vg:
            d = float(r.get("ts", 0)) - ts
            if -1.0 <= d <= 20.0 and (best is None or abs(d) < abs(float(best.get("ts", 0)) - ts)):
                best = r
        if best is not None:
            matched_vg.add(best.get("id"))
        if cid in seen_clips:
            continue
        ctx = {k: hist.at(e, ts + 0.5) for k, e in CONTEXT.items()}
        rnd(ctx)
        new.append({
            "event": "near_miss" if c.get("kind") == "nearmiss" else "wake_clip_" + str(c.get("kind")),
            "clip_id": cid,
            "kind": c.get("kind"),
            "at_utc": c.get("at"),
            "at_pt": pt(ts),
            "ts": ts,
            "slot": c.get("slot"),
            "model": c.get("model"),
            "score": c.get("score"),
            "cutoff": c.get("cutoff"),
            "context": ctx,
            "voice_gate": vg_view(best) if best else None,
        })
        seen_clips.add(cid)

    # TECHO5 turn reports: attach to the clip/voice-gate rows, and log failed / empty / rejected turns
    started = parse_utc(state.get("started", "")) or 0
    turns = load_turns(started - 3600)
    clip_rows = [e for e in new if e.get("clip_id")]
    if log_p.exists():
        for line in log_p.read_text().splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("clip_id"):
                clip_rows.append(e)
    turn_by_clip = {}
    matched_turns = set()
    for c in sorted(clip_rows, key=lambda x: float(x.get("ts", 0))):
        if c.get("kind") == "nearmiss":
            continue  # a near miss opens no turn
        for ts, j in turns:
            d = ts - float(c.get("ts", 0))
            if j.get("trigger") == "follow_up":
                continue
            if 0.0 <= d <= 90.0 and j.get("id") and j.get("id") not in matched_turns:
                turn_by_clip.setdefault(c["clip_id"], turn_view(ts, j))
                matched_turns.add(j.get("id"))
                break
    for e in new:
        if e.get("clip_id") and e["clip_id"] in turn_by_clip:
            e["turn"] = turn_by_clip[e["clip_id"]]
    # rows logged earlier, before their turn had finished: fill the turn in once
    backfill = False
    if log_p.exists():
        rows_all = []
        for line in log_p.read_text().splitlines():
            try:
                rows_all.append(json.loads(line))
            except ValueError:
                pass
        for e in rows_all:
            if e.get("clip_id") and not e.get("turn") and e["clip_id"] in turn_by_clip:
                e["turn"] = turn_by_clip[e["clip_id"]]
                backfill = True
            rnd(e.setdefault("context", {}))
        if backfill:
            tmp = log_p.with_suffix(".tmp")
            tmp.write_text("".join(json.dumps(e) + "\n" for e in rows_all))
            os.chmod(tmp, 0o600)
            os.replace(tmp, log_p)

    # voice-gate turns not tied to any clip (e.g. clips off, or follow-ups)
    for r in vg:
        rid = r.get("id")
        ts = float(r.get("ts", 0))
        ts0 = ts
        if not rid or rid in seen_vg or rid in matched_vg or ts < started:
            continue
        new.append({
            "event": "voice_gate_turn",
            "at_utc": datetime.fromtimestamp(ts, timezone.utc).isoformat(),
            "at_pt": pt(ts),
            "ts": ts,
            "context": rnd({k: hist.at(e, ts) for k, e in (("room_floor_dbfs", CONTEXT["room_floor_dbfs"]), ("apple_tv", CONTEXT["apple_tv"]))}),
            "voice_gate": vg_view(r),
        })
        for ts, j in turns:
            if -2.0 <= ts - ts0 <= 90.0 and j.get("id"):
                new[-1]["turn"] = turn_view(ts, j)
                matched_turns.add(j.get("id"))
                break
    # failed / empty / rejected TECHO5 turns not tied to a logged row (follow-ups, clips off)
    for ts, j in turns:
        tid = j.get("id")
        if not tid or tid in seen_turns or tid in matched_turns or ts < started or not turn_is_problem(j):
            continue
        new.append({
            "event": "turn_" + str(j.get("ended") or "unknown"),
            "at_utc": datetime.fromtimestamp(ts, timezone.utc).isoformat(),
            "at_pt": pt(ts),
            "ts": ts,
            "model": j.get("wake_word"),
            "score": float(j["wake_score"]) if str(j.get("wake_score") or "").replace(".", "", 1).isdigit() else None,
            "context": rnd({k: hist.at(e, ts) for k, e in (("room_floor_dbfs", CONTEXT["room_floor_dbfs"]), ("apple_tv", CONTEXT["apple_tv"]))}),
            "turn": turn_view(ts, j),
        })
    for _, j in turns:
        if j.get("id"):
            seen_turns.add(j.get("id"))
    for r in vg:
        if r.get("id"):
            seen_vg.add(r["id"])

    if new:
        new.sort(key=lambda x: x["ts"])
        with open(log_p, "a") as f:
            for e in new:
                f.write(json.dumps(e) + "\n")
        os.chmod(log_p, 0o600)

    if log_p.exists() and log_p.stat().st_size > MAX_BYTES:
        data = log_p.read_bytes()[-KEEP_BYTES:]
        data = data[data.find(b"\n") + 1:]
        log_p.write_bytes(data)
        os.chmod(log_p, 0o600)

    state["clips"] = sorted(seen_clips)[-MAX_SEEN:]
    state["vg"] = sorted(seen_vg)[-MAX_SEEN:]
    state["turns"] = sorted(seen_turns)[-MAX_SEEN:]
    state["keep_wake_clips"] = keep
    state["last_run_pt"] = datetime.now(PT).strftime("%Y-%m-%d %I:%M:%S %p PT")
    state_p.write_text(json.dumps(state))
    os.chmod(state_p, 0o600)

    # summary
    rows = []
    if log_p.exists():
        for line in log_p.read_text().splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass
    rows.sort(key=lambda x: x.get("ts", 0), reverse=True)
    lines = [
        "Jarvis wake log (Echo Show TECHO5 wake clips + voice-gate). Updated " + state["last_run_pt"],
        "Keep wake clips: " + str(keep) + ". Near miss = wake word scored >= 0.5 but stayed under the threshold.",
        "Attempts that never reached 0.5 are not reported by the device and cannot be logged.",
        "turn_* rows = TECHO5 turns that ended no_speech/error/rejected (woke or followed up, but nothing usable heard).",
        "",
        f"{'time (PT)':<26} {'event':<18} {'word':<11} {'score':>6} {'cutoff':>6} {'floor dBFS':>10} {'apple tv':<9} voice-gate result",
    ]
    for e in rows[:200]:
        ctx = e.get("context") or {}
        v = e.get("voice_gate") or {}
        t = e.get("turn") or {}
        vg_txt = (str(v.get("decision", "")) + " | " + str(v.get("transcript", ""))) if v else ""
        if t:
            vg_txt = (vg_txt + " || " if vg_txt else "") + "turn " + str(t.get("trigger")) + "/" + str(t.get("ended")) + (("/" + str(t.get("reason"))) if t.get("reason") else "") + " | " + str(t.get("heard", ""))
        sc = e.get("score")
        co = e.get("cutoff")
        lines.append(
            f"{e.get('at_pt',''):<26} {e.get('event',''):<18} {str(e.get('model') or ''):<11} "
            f"{(f'{sc:.3f}' if isinstance(sc,(int,float)) else ''):>6} {(f'{co:.2f}' if isinstance(co,(int,float)) else ''):>6} "
            f"{str(ctx.get('room_floor_dbfs','')):>10} {str(ctx.get('apple_tv','')):<9} {vg_txt[:70]}"
        )
    (LOG_DIR / "summary.txt").write_text("\n".join(lines) + "\n")
    os.chmod(LOG_DIR / "summary.txt", 0o600)
    print(state["last_run_pt"], "new events:", len(new), "clips on device:", len(clips))
    return 0


if __name__ == "__main__":
    sys.exit(main())
