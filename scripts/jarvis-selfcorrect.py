#!/usr/bin/env python3
"""Nightly Jarvis self-correction (local only, runs as root from a systemd timer).

Reads the interaction log, then applies only SAFE fixes:
  1. learned phrasings: a phrase that failed (went to the LLM or got a "sorry"
     reply) at least twice, each time followed within 30 s by a retry that a
     local intent handled. If HA's matcher confirms the retry's intent and the
     failed phrase does not match anything yet, the failed phrase is added as a
     custom sentence for that intent (no-slot intents, or a fixed entity name)
     in HA and in Speech-to-Phrase, which is then retrained.
  2. wake-word aliases: a first word that sounds like "jarvis" (and was not
     stripped) seen at least twice is added to voice-gate's alias list.
  3. voice-lock threshold: once enrolled with >= 20 accepted voice samples,
     nudges the threshold toward (5th percentile of genuine scores - 0.10),
     at most 0.03 per night, never below the floor (0.30) or above 0.60.
Everything else goes to suggestions.md. Each change is backed up first and
written to changelog.md; undo with jarvis-selfcorrect-revert.sh. No model
fine-tuning happens here.
"""
from __future__ import annotations

import datetime as dt
import difflib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

HOME = Path("/home/YOUR_USER")
VA = Path("/mnt/ssd/voice-assistant")
LOGS = VA / "logs"
SC = VA / "selfcorrect"
HA_SENT = VA / "hass/custom_sentences/en/auto_learned.yaml"
STP_SENT = VA / "speech-to-phrase/custom/en/auto_learned.yaml"
GATE_SETTINGS = VA / "voice-gate/settings.json"
DAYS = int(os.environ.get("SELFCORRECT_DAYS", "14"))
MIN_REPEATS = 2
SAFE_WORDS = re.compile(r"^[a-z][a-z' ]{1,80}$")
NO_SLOT_OK = None  # any intent with no slots is fine
SLOT_OK = {"name"}  # a single fixed entity name is fine
DRY = "--dry-run" in sys.argv

spec = importlib.util.spec_from_file_location("cfg", HOME / "src/voice-assistant/scripts/configure-ha.py")
cfg = importlib.util.module_from_spec(spec)


def log(msg: str) -> None:
    print(f"[selfcorrect {dt.datetime.now():%F %T}] {msg}")


def norm(s: str | None) -> str:
    s = re.sub(r"[^a-z' ]+", " ", (s or "").lower())
    return re.sub(r"\s+", " ", s).strip()


def load_records() -> list[dict]:
    rows = []
    cutoff = time.time() - DAYS * 86400
    for p in sorted((LOGS / "jsonl").glob("*.jsonl")):
        for line in p.read_text().splitlines():
            try:
                r = json.loads(line)
            except Exception:
                continue
            if r.get("ts", 0) >= cutoff:
                rows.append(r)
    return sorted(rows, key=lambda r: r["ts"])


def load_flags() -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = defaultdict(list)
    p = LOGS / "flags.jsonl"
    if p.exists():
        for line in p.read_text().splitlines():
            try:
                f = json.loads(line); out[f["id"]].append(f)
            except Exception:
                pass
    return out


def failed(r: dict) -> bool:
    return "not_understood" in (r.get("anomalies") or []) or (
        r.get("processed_locally") is False and r.get("source") == "voice")


def ha_ws():
    token = None
    for line in (HOME / "pi-setup/voice-gate-token.txt").read_text().splitlines():
        if line.startswith("HASS_TOKEN="):
            token = line.split("=", 1)[1].strip()
    spec.loader.exec_module(cfg)
    return cfg.HassWS(cfg.BASE, token)


def read_yaml_sentences(path: Path) -> dict[str, list[dict]]:
    """Tiny reader for the auto_learned files we write ourselves (JSON in YAML)."""
    if not path.exists():
        return {}
    txt = path.read_text()
    m = re.search(r"^# DATA (.*)$", txt, re.M)
    return json.loads(m.group(1)) if m else {}


def write_sentences(path: Path, data: dict[str, list[dict]], stp: bool) -> None:
    lines = ["# Written by jarvis-selfcorrect.py. Edit or delete freely; revert with",
             "# jarvis-selfcorrect-revert.sh. The DATA line is what the job reads back.",
             "# DATA " + json.dumps(data), 'language: "en"', "intents:"]
    for intent, items in sorted(data.items()):
        lines.append(f"  {intent}:")
        lines.append("    data:")
        for it in items:
            lines.append("      - sentences:")
            lines.append(f'          - "{it["sentence"]}"')
            if it.get("slots"):
                lines.append("        slots:")
                for k, v in it["slots"].items():
                    lines.append(f'          {k}: "{v}"')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")
    os.chmod(path, 0o644)


def backup(paths: list[Path], stamp: str) -> Path:
    d = SC / "backups" / stamp
    d.mkdir(parents=True, exist_ok=True)
    manifest = {}
    for p in paths:
        key = str(p).strip("/").replace("/", "__")
        if p.exists():
            shutil.copy2(p, d / key); manifest[str(p)] = key
        else:
            manifest[str(p)] = None  # did not exist: revert deletes it
    (d / "manifest.json").write_text(json.dumps(manifest, indent=2))
    return d


def changelog(lines: list[str], stamp: str) -> None:
    p = SC / "changelog.md"
    with open(p, "a") as f:
        f.write(f"\n## {stamp} (backup: backups/{stamp})\n")
        for l in lines:
            f.write(f"- {l}\n")


def main() -> int:
    SC.mkdir(parents=True, exist_ok=True)
    os.chmod(SC, 0o700)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    rows = load_records()
    flags = load_flags()
    settings = json.loads(GATE_SETTINGS.read_text()) if GATE_SETTINGS.exists() else {}
    enrolled_at = settings.get("enrolled_at") or 1e18
    applied: list[str] = []
    suggestions: list[str] = []
    resolved = {i for i, fl in flags.items() if any(f["kind"] == "resolved" for f in fl)}

    def flagged(r):  # anomaly or manual/auto flag, not resolved
        return r["id"] not in resolved and (r.get("anomalous") or any(f["kind"] in ("manual", "auto") for f in flags.get(r["id"], [])))

    pool = [r for r in rows if flagged(r)]
    counts = Counter(a.split("_of_")[0] for r in pool for a in (r.get("anomalies") or []))
    counts.update("manual_flag" for r in pool if any(f["kind"] == "manual" for f in flags.get(r["id"], [])))
    log(f"{len(rows)} records in {DAYS} days, {len(pool)} flagged: {dict(counts)}")

    ws = None
    try:
        ws = ha_ws()
    except Exception as e:
        log(f"HA not reachable ({e}); phrase learning skipped")

    # ---- 1. learned phrasings ------------------------------------------------
    pairs: dict[str, list[tuple[dict, dict]]] = defaultdict(list)
    for i, r in enumerate(rows):
        if not failed(r) or r.get("decision") == "rejected" or r["id"] in resolved:
            continue
        for nxt in rows[i + 1:]:
            if nxt["ts"] - r["ts"] > 30:
                break
            if "wrong" in norm(nxt.get("transcript") or nxt.get("text")) or (nxt.get("response") or "").startswith("Okay, I marked"):
                continue  # a "that was wrong" flag is not a successful retry
            if nxt.get("processed_locally") and "not_understood" not in (nxt.get("anomalies") or []):
                pairs[norm(r.get("transcript") or r.get("text"))].append((r, nxt))
                break
    ha_data = read_yaml_sentences(HA_SENT)
    new_items: list[tuple[str, dict, str]] = []
    for phrase, prs in pairs.items():
        good = norm(prs[-1][1].get("intent_input"))
        if not phrase or not good:
            continue
        if len(prs) < MIN_REPEATS:
            suggestions.append(f'"{phrase}" failed once and the retry "{good}" worked. Waiting for a second time before learning it.')
            continue
        if not SAFE_WORDS.match(phrase) or len(phrase.split()) > 12:
            suggestions.append(f'"{phrase}" -> "{good}": phrase has unusual characters/length, not auto-added.')
            continue
        if ws is None:
            continue
        res = ws.call({"type": "conversation/agent/homeassistant/debug", "sentences": [phrase, good], "language": "en"})["results"]
        cur, tgt = res[0], res[1]
        if cur and cur.get("match"):
            suggestions.append(f'"{phrase}" already matches {cur["intent"]["name"]} now; no change needed.')
            continue
        if not (tgt and tgt.get("match")):
            suggestions.append(f'"{phrase}": retry "{good}" no longer matches a local intent; review by hand.')
            continue
        intent = tgt["intent"]["name"]
        slots = {k: v.get("value") for k, v in (tgt.get("details") or {}).items()}
        if slots and (set(slots) - SLOT_OK or not all(isinstance(v, str) for v in slots.values())):
            suggestions.append(f'"{phrase}" looks like {intent} with slots {slots}; slot phrasing is not auto-learned. Add it in HA by hand if right.')
            continue
        if intent.startswith("Jarvis"):
            suggestions.append(f'"{phrase}" maps to helper intent {intent}; not auto-learned.')
            continue
        if any(it["sentence"] == phrase for it in ha_data.get(intent, [])):
            continue
        item = {"sentence": phrase, "slots": slots, "learned": stamp, "from": [p[0]["id"] for p in prs]}
        new_items.append((intent, item, good))

    # ---- 1b. repeated LLM fallthroughs (report only) ------------------------
    llm_counts: Counter = Counter()
    for r in rows:
        if r.get("processed_locally") is False and r.get("decision") != "rejected" and r["id"] not in resolved:
            ph = norm(r.get("transcript") or r.get("text") or r.get("intent_input"))
            if ph and ph not in pairs and ph != "voice authentication rejected":
                llm_counts[ph] += 1
    for ph, n in llm_counts.most_common():
        if n < MIN_REPEATS:
            continue
        cur = None
        if ws is not None:
            try:
                cur = ws.call({"type": "conversation/agent/homeassistant/debug", "sentences": [ph], "language": "en"})["results"][0]
            except Exception:
                cur = None
        if cur and cur.get("match"):
            suggestions.append(f'"{ph}" went to the LLM {n}x but now matches local intent {cur["intent"]["name"]}; no change needed.')
        else:
            suggestions.append(f'"{ph}" went to the LLM {n}x and still has no local intent. If it is a device command, add a local sentence + intent script; open questions stay with the LLM.')

    # ---- 2. wake-word aliases ----------------------------------------------
    aliases = set(a.lower() for a in settings.get("wake_aliases", []))
    firsts = Counter()
    for r in rows:
        raw = r.get("whisper_raw") or ""
        if r.get("stripped_wake") or not raw:
            continue
        w = norm(raw).split(" ")[:2]
        w = w[1] if w and w[0] in ("hey", "hi", "ok", "okay") and len(w) > 1 else (w[0] if w else "")
        if 4 <= len(w) <= 8 and w not in aliases and difflib.SequenceMatcher(None, w, "jarvis").ratio() >= 0.6:
            firsts[w] += 1
    new_aliases = [w for w, n in firsts.items() if n >= MIN_REPEATS]
    for w, n in firsts.items():
        if n < MIN_REPEATS:
            suggestions.append(f'Possible wake-word mishearing "{w}" seen once; will add after a second time.')

    # ---- 3. threshold -------------------------------------------------------
    new_threshold = None
    th = float(settings.get("threshold", 0.35))
    floor, ceil = float(settings.get("threshold_floor", 0.30)), float(settings.get("threshold_ceiling", 0.60))
    voice = [r for r in rows if r.get("source") == "voice" and r.get("score") is not None and r["ts"] > enrolled_at]
    genuine = sorted(r["score"] for r in voice if r.get("decision") in ("accepted", "pass-through")
                     and not any(f["kind"] == "manual" for f in flags.get(r["id"], [])))
    impostor_flags = [r for r in voice if r.get("decision") == "accepted" and any(
        re.search(r"not me|someone else|stranger|impostor", f.get("note", ""), re.I) for f in flags.get(r["id"], []))]
    if impostor_flags:
        suggestions.append(f"{len(impostor_flags)} accepted request(s) were flagged as not your voice. Consider raising the threshold (now {th}); the job never lowers it in this case.")
    elif len(genuine) >= 20:
        p5 = genuine[max(0, int(len(genuine) * 0.05) - 1)]
        target = max(floor, min(ceil, round(p5 - 0.10, 2)))
        step = max(-0.03, min(0.03, target - th))
        if abs(step) >= 0.01:
            new_threshold = round(max(floor, min(ceil, th + step)), 2)
        rej = [r["score"] for r in voice if r.get("decision") == "rejected"]
        log(f"threshold: genuine n={len(genuine)} p5={p5:.3f} target={target} current={th} rejected n={len(rej)}")
    elif settings.get("enrolled_at"):
        suggestions.append(f"Only {len(genuine)} accepted voice samples since enrollment; threshold tuning starts at 20.")

    # ---- other anomalies -> suggestions ---------------------------------------
    slow = [r for r in pool if "slow" in (r.get("anomalies") or [])]
    if slow:
        llm = sum(1 for r in slow if r.get("processed_locally") is False)
        suggestions.append(f"{len(slow)} slow request(s) (>5 s), {llm} of them LLM answers. Shorter answers or a smaller model help; not auto-changed.")
    rejected = [r for r in pool if "voice_rejected" in (r.get("anomalies") or [])]
    if rejected:
        suggestions.append(f"{len(rejected)} voice-lock rejection(s). Listen to them in the log page; mark 'resolved' if they were not you, or re-enroll if they were.")
    manual = [r for r in pool if any(f["kind"] == "manual" for f in flags.get(r["id"], []))]
    for r in manual[-10:]:
        notes = "; ".join(f.get("note", "") for f in flags[r["id"]] if f["kind"] == "manual")
        suggestions.append(f'Marked wrong: {r["id"]} heard "{r.get("transcript") or r.get("text")}" -> "{(r.get("response") or "")[:80]}" ({notes})')

    # ---- apply ----------------------------------------------------------------
    changes: list[str] = []
    if (new_items or new_aliases or new_threshold is not None) and not DRY:
        bdir = backup([HA_SENT, STP_SENT, GATE_SETTINGS], stamp)
        if new_items:
            stp_data = read_yaml_sentences(STP_SENT)
            for intent, item, good in new_items:
                ha_data.setdefault(intent, []).append(item)
                stp_data.setdefault(intent, []).append(item)
                changes.append(f'Learned "{item["sentence"]}" -> {intent}{" " + json.dumps(item["slots"]) if item["slots"] else ""} '
                               f'(failed {len(item["from"])}x, retry "{good}" worked; records {", ".join(item["from"])})')
            write_sentences(HA_SENT, ha_data, stp=False)
            write_sentences(STP_SENT, stp_data, stp=True)
        if new_aliases or new_threshold is not None:
            s = json.loads(GATE_SETTINGS.read_text())
            if new_aliases:
                s["wake_aliases"] = sorted(set(s.get("wake_aliases", [])) | set(new_aliases))
                changes.append(f"Added wake-word aliases {new_aliases} (each heard >= {MIN_REPEATS}x as the first word)")
            if new_threshold is not None:
                changes.append(f"Voice-lock threshold {th} -> {new_threshold} (bounded step 0.03, floor {floor}, ceiling {ceil}; from {len(genuine)} genuine scores)")
                s["threshold"] = new_threshold
            tmp = GATE_SETTINGS.with_suffix(".tmp"); tmp.write_text(json.dumps(s, indent=2)); os.chown(tmp, 1000, 1000); os.chmod(tmp, 0o600); tmp.replace(GATE_SETTINGS)
        if new_items and not check_config():
            # revert the sentence files from the backup taken above and skip learning
            manifest = json.loads((bdir / "manifest.json").read_text())
            for pth in (HA_SENT, STP_SENT):
                key = manifest.get(str(pth))
                if key:
                    shutil.copy2(bdir / key, pth)
                elif pth.exists():
                    pth.unlink()
            log("check_config failed after writing learned sentences; restored previous files, nothing reloaded")
            suggestions.append("Learned sentences failed HA check_config; rolled back. Review by hand.")
            new_items = []
            changes = [c for c in changes if not c.startswith("Learned ")]
        if new_items:  # so a later revert is not undone by re-learning the same records
            with open(LOGS / "flags.jsonl", "a") as f:
                for intent, item, good in new_items:
                    for rid in item["from"]:
                        f.write(json.dumps({"id": rid, "kind": "resolved", "note": f"auto-learned as {intent} ({stamp})", "at": time.time()}) + "\n")
        changelog(changes, stamp)
        reload_all(ws, sentences=bool(new_items), gate=bool(new_aliases or new_threshold is not None))
        applied = changes
    elif DRY:
        log(f"dry run: would apply {len(new_items)} phrase(s), aliases {new_aliases}, threshold {new_threshold}")
    if ws:
        ws.close()

    sp = SC / "suggestions.md"
    sp.write_text(f"# Jarvis suggestions ({stamp})\n\nNothing below was changed automatically.\n\n"
                  + ("\n".join(f"- {s}" for s in suggestions) if suggestions else "- none") + "\n")
    os.chmod(sp, 0o600)
    log(f"applied {len(applied)} change(s); {len(suggestions)} suggestion(s) in {sp}")
    for c in applied:
        log("  " + c)
    return 0


def check_config() -> bool:
    """Validate HA config (incl. custom sentences) before any reload."""
    try:
        r = subprocess.run(["docker", "exec", "homeassistant", "python3", "-m", "homeassistant",
                            "--script", "check_config", "-c", "/config"], capture_output=True, text=True, timeout=180)
        return r.returncode == 0
    except Exception as e:
        log(f"check_config could not run: {e}")
        return False


def reload_all(ws, sentences: bool, gate: bool) -> None:
    if sentences:
        if ws:
            ws.call({"type": "call_service", "domain": "conversation", "service": "reload", "service_data": {}})
        subprocess.run(["docker", "restart", "wyoming-speech-to-phrase"], check=False, capture_output=True)  # retrain on start
    if gate:
        urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:10312/reload", data=b"{}", method="POST"), timeout=10)


if __name__ == "__main__":
    raise SystemExit(main())
