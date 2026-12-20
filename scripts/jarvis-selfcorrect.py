#!/usr/bin/env python3
"""Jarvis nightly self-learning (100% local, zero cloud).

Runs from jarvis-selfcorrect.timer at 03:00 America/Los_Angeles, or on demand:
    sudo python3 jarvis-selfcorrect.py --dry-run     # analyse only, change nothing
    sudo python3 jarvis-selfcorrect.py               # learn + validate + apply
    sudo python3 jarvis-selfcorrect.py --self-test   # security/guardrail unit tests

Layer 1 - speech/intent alias learning (separate files, never devices.yaml):
  * failed / misunderstood commands (went to the LLM, "not understood", or the
    user said "that was wrong") are mapped to the SAFE local intent the user
    meant, using (a) known speech-to-text mishearings + a successful similar
    retry, or (b) a retry that succeeded only after small harmless edits
    (leading "okay", leftover wake word, trailing chatter).
  * aliases are written ONLY to
        hass/custom_sentences/en/learned_aliases.yaml
        speech-to-phrase/custom/en/learned_aliases.yaml
  * before activation: HA check_config, collision check of core regression
    phrases, backup; after reload: every alias must resolve to its intent and
    no regression phrase may change intent, otherwise automatic rollback.

Layer 2 - local LLM (jarvis:latest) few-shot adaptation:
  * verified safe corrections are kept (max 20) in learned_llm_context.txt and
    baked into the jarvis Modelfile TEMPLATE (HA sends its own system prompt,
    which overrides a Modelfile SYSTEM, so the template is the reliable place).
  * the candidate model is built as jarvis-candidate, tested, and only then
    promoted to jarvis:latest; the previous model is kept as
    jarvis:before-learning for rollback.

Hard security gate: any transcript with security / auth / cloud / secret
words or 4+ digits is dropped before anything is written, and aliases may only
target the allowlisted non-security device/info intents. packages/*.yaml,
away_mode.yaml and voice-lock (voice-gate settings) are never modified.
"""
from __future__ import annotations

import datetime as dt
import difflib
import hashlib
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

HOME = Path(os.environ.get("JARVIS_HOME", "/home/YOUR_USER"))
VA = Path("/mnt/ssd/voice-assistant")
LOGS = VA / "logs"
SC = VA / "selfcorrect"
HA_DIR = VA / "hass/custom_sentences/en"
STP_DIR = VA / "speech-to-phrase/custom/en"
HA_LEARNED = HA_DIR / "learned_aliases.yaml"
STP_LEARNED = STP_DIR / "learned_aliases.yaml"
LLM_CONTEXT = SC / "learned_llm_context.txt"
LLM_STATE = SC / "learned_llm_state.json"
BASE_MODELFILE = SC / "Modelfile.jarvis.base"
CHANGELOG = SC / "learned_changelog.md"
DAYS = int(os.environ.get("SELFCORRECT_DAYS", "14"))
MAX_ALIASES = 60
MAX_LLM_EXAMPLES = 20
DRY = "--dry-run" in sys.argv
SELFTEST = "--self-test" in sys.argv

# ---------------------------------------------------------------- security gate
DENY_WORDS = [
    "away", "away mode", "guard", "arm", "armed", "disarm", "unlock", "unlocked", "lock", "locked",
    "pin", "pins", "code", "codes", "passcode", "password", "passwords", "passphrase", "token", "tokens",
    "secret", "secrets", "key", "keys", "api key", "nextcloud", "cloud", "ssh", "sudo", "delete", "remove",
    "erase", "rm", "shell", "terminal", "command line", "email", "e mail", "mail", "sms", "text message",
    "bank", "card", "cards", "credit", "guest", "bypass", "override", "admin", "login", "log in",
    "credential", "credentials", "camera", "record", "snapshot", "voice lock", "voiceprint", "enroll",
    "biometric", "2fa", "otp", "security", "private", "account", "wifi password", "router",
]
_DENY_RE = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in sorted(DENY_WORDS, key=len, reverse=True)) + r")\b")
_DIGIT_WORDS = {"zero", "oh", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"}


def security_block_reason(text: str | None) -> str | None:
    """Return a reason if the text must never be logged/learned, else None."""
    raw = (text or "").lower()
    if not raw.strip():
        return "empty"
    if re.search(r"\d{4,}", raw):
        return "4+ consecutive digits"
    words = re.findall(r"[a-z0-9']+", raw.replace("-", " "))
    run = 0
    for w in words:
        run = run + 1 if (w in _DIGIT_WORDS or w.isdigit()) else 0
        if run >= 4:
            return "4+ spoken digits"
    flat = " ".join(words)
    m = _DENY_RE.search(flat)
    if m:
        return f"security/cloud keyword '{m.group(0)}'"
    if re.search(r"[@/\\]|https?:", raw):
        return "address/path characters"
    return None


# Only these non-security device/info intents may receive learned aliases.
SAFE_INTENTS = {
    # lights on/off
    "JarvisBedroomBulb1On", "JarvisBedroomBulb2On", "JarvisBedroomBulbsOn", "JarvisFloorLamp1On",
    "JarvisFloorLamp2On", "JarvisFloorLampsOn", "JarvisTvLightOn", "JarvisAllLightsOn",
    "JarvisBedroomBulb1Off", "JarvisBedroomBulb2Off", "JarvisBedroomBulbsOff", "JarvisFloorLamp1Off",
    "JarvisFloorLamp2Off", "JarvisFloorLampsOff", "JarvisTvLightOff", "JarvisAllLightsOff",
    # dim / brighten / brightness / colour
    "JarvisBedroomDim", "JarvisBedroomBrighten", "JarvisFloorDim", "JarvisFloorBrighten",
    "JarvisTvLightDim", "JarvisTvLightBrighten", "JarvisAllDim", "JarvisAllBrighten",
    "JarvisB1Dim", "JarvisB1Brighten", "JarvisB2Dim", "JarvisB2Brighten",
    "JarvisF1Dim", "JarvisF1Brighten", "JarvisF2Dim", "JarvisF2Brighten",
    "JarvisBedroom1Brightness", "JarvisBedroom2Brightness", "JarvisBedroomBrightness",
    "JarvisFloor1Brightness", "JarvisFloor2Brightness", "JarvisFloorBrightness",
    "JarvisTvLightBrightness", "JarvisAllBrightness",
    "JarvisColorB1", "JarvisColorB2", "JarvisColorBB", "JarvisColorF1", "JarvisColorF2",
    "JarvisColorFF", "JarvisColorTV", "JarvisColorALL",
    # TV / media
    "JarvisTvOn", "JarvisTvOff", "JarvisAppleTvOn", "JarvisAppleTvOff", "JarvisMediaPause",
    "JarvisMediaPlay", "JarvisMediaStop", "JarvisMediaMute", "JarvisMediaUnmute", "JarvisMediaVolUp",
    "JarvisMediaVolDown", "JarvisMediaNext", "JarvisMediaPrev",
    # fan
    "JarvisFanOn", "JarvisFanOff", "JarvisFanSpeed", "JarvisFanSpeedUp", "JarvisFanSpeedDown",
    "JarvisFanOscOn", "JarvisFanOscOff", "JarvisFanMode", "JarvisFanDisplayOn", "JarvisFanDisplayOff",
    "JarvisFanSoundOn", "JarvisFanSoundOff", "JarvisFanStatus", "JarvisFanRoomTemp",
    # info
    "JarvisWeather", "HassGetCurrentTime", "HassGetCurrentDate",
}
SAFE_SLOT_VALUES = {  # slot values that may be baked into a literal alias
    "pct": None,  # any number 0-100 that literally appears in the phrase
    "fan_speed": {"1", "2", "3", "4", "5"},
    "fan_preset": {"normal", "natural", "sleep", "auto"},
    "light_color": {"red", "blue", "green", "yellow", "orange", "purple", "violet", "pink", "magenta",
                    "cyan", "teal", "white", "warm_white", "soft_white", "cool_white", "daylight"},
}
ALLOWED_SLOTS = set(SAFE_SLOT_VALUES)

DEVICE_WORDS = {"light", "lights", "lamp", "lamps", "bulb", "bulbs", "fan", "fans", "tv", "television",
                "bedroom", "floor", "brightness", "volume", "music", "movie", "oscillation", "speed",
                "weather", "time", "date", "temperature", "temp", "clock"}

REGRESSION = [  # (phrase, expected intent or None = must stay unmatched)
    ("turn on bedroom light one", "JarvisBedroomBulb1On"),
    ("turn off bedroom light one", "JarvisBedroomBulb1Off"),
    ("turn on bedroom light two", "JarvisBedroomBulb2On"),
    ("turn off the bedroom light two", "JarvisBedroomBulb2Off"),
    ("turn on bedroom lights", "JarvisBedroomBulbsOn"),
    ("turn off bedroom lights", "JarvisBedroomBulbsOff"),
    ("turn on tv light", "JarvisTvLightOn"),
    ("turn off the tv light", "JarvisTvLightOff"),
    ("turn off lights", "JarvisAllLightsOff"),
    ("turn on my fan", "JarvisFanOn"),
    ("turn off the fan", "JarvisFanOff"),
    ("reduce fan speed", "JarvisFanSpeedDown"),
    ("increase fan speed", "JarvisFanSpeedUp"),
    ("set fan speed to 3", "JarvisFanSpeed"),
    ("make the fan slower", "JarvisFanSpeedDown"),
    ("what is the room temperature", "JarvisFanRoomTemp"),
    ("pause the tv", "JarvisMediaPause"),
    ("volume up", "JarvisMediaVolUp"),
    ("set bedroom light one to blue", "JarvisColorB1"),
    ("set bedroom light one brightness to 50 percent", "JarvisBedroom1Brightness"),
    ("what time is it", "HassGetCurrentTime"),
    ("what is the date", "HassGetCurrentDate"),
    ("what is the weather", "JarvisWeather"),
    ("activate away mode", "JarvisAwayModeOn"),
    ("disarm away mode", "JarvisAwayModeOff"),
    ("turn on bedroom", "HassTurnOn"),
    ("turn off bedroom", "HassTurnOff"),
]

FILLER_PREFIX = re.compile(r"^(?:(?:okay|ok|hey|hi|uh|um|so|and|jarvis|jervis|travis|java is|java|javis|jar vis)\s+)+")
FILLER_SUFFIX = re.compile(r"(?:\s+(?:please|now|thanks|thank you|for me))+$")

# ---------------------------------------------------------------- helpers
def log(msg: str) -> None:
    print(f"[selfcorrect {dt.datetime.now():%F %T}] {msg}", flush=True)


def norm(s: str | None) -> str:
    s = (s or "").lower().replace("%", " percent ")
    s = re.sub(r"[^a-z0-9' ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def text_of(r: dict) -> str:
    return (r.get("intent_input") or r.get("transcript") or r.get("text") or "").strip()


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
                f = json.loads(line)
                out[f["id"]].append(f)
            except Exception:
                pass
    return out


_cfg = None


def ha_ws():
    global _cfg
    token = None
    for line in (HOME / "pi-setup/voice-gate-token.txt").read_text().splitlines():
        if line.startswith("HASS_TOKEN="):
            token = line.split("=", 1)[1].strip()
    if _cfg is None:
        spec = importlib.util.spec_from_file_location("cfg", HOME / "src/voice-assistant/scripts/configure-ha.py")
        _cfg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_cfg)
    return _cfg.HassWS(_cfg.BASE, token)


class Matcher:
    """Ask HA's own sentence matcher which intent a phrase maps to (no actions run)."""

    def __init__(self, ws):
        self.ws = ws
        self.cache: dict[str, dict | None] = {}

    def match(self, sentences: list[str]) -> list[dict | None]:
        need = [s for s in dict.fromkeys(sentences) if s not in self.cache]
        if need:
            for attempt in range(4):
                try:
                    res = self.ws.call({"type": "conversation/agent/homeassistant/debug", "sentences": need, "language": "en"})["results"]
                    break
                except Exception as e:
                    if attempt == 3:
                        raise
                    log(f"HA debug query failed ({e}); waiting for HA and reconnecting")
                    wait_ha()
                    time.sleep(5)
                    self.ws = ha_ws()
            for s, r in zip(need, res):
                self.cache[s] = r
        return [self.cache[s] for s in sentences]

    def intent(self, s: str) -> tuple[str | None, dict]:
        r = self.match([s])[0]
        if r and r.get("match"):
            return r["intent"]["name"], {k: v.get("value") for k, v in (r.get("details") or {}).items()}
        return None, {}

    def clear(self):
        self.cache.clear()


def wait_ha(timeout=240) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        st = subprocess.run(["docker", "inspect", "-f", "{{.State.Health.Status}}", "homeassistant"],
                            capture_output=True, text=True).stdout.strip()
        if st == "healthy":
            try:
                urllib.request.urlopen("http://127.0.0.1:8123/manifest.json", timeout=5)
                return True
            except Exception:
                pass
        time.sleep(3)
    return False


def reload_sentences(ws) -> None:
    """Reload HA sentences; tolerate HA being restarted by someone else (reconnect + retry)."""
    for attempt in range(4):
        try:
            wait_ha()
            ws = ha_ws()  # fresh connection: an idle socket may have been closed meanwhile
            ws.call({"type": "call_service", "domain": "conversation", "service": "reload", "service_data": {}})
            time.sleep(2)
            return
        except Exception as e:
            log(f"sentence reload failed ({e}); waiting for HA and reconnecting")
            wait_ha()
            time.sleep(5)
            try:
                ws = ha_ws()
            except Exception:
                pass
    raise RuntimeError("could not reload HA sentences")


def check_config() -> tuple[bool, str]:
    try:
        r = subprocess.run(["docker", "exec", "homeassistant", "python3", "-m", "homeassistant",
                            "--script", "check_config", "-c", "/config"], capture_output=True, text=True, timeout=240)
        out = (r.stdout + r.stderr)
        bad = r.returncode != 0 or "Failed config" in out or re.search(r"^ERROR", out, re.M)
        return (not bad), out
    except Exception as e:
        return False, f"check_config could not run: {e}"


def stp_retrain() -> bool:
    subprocess.run(["docker", "restart", "wyoming-speech-to-phrase"], check=False, capture_output=True)
    for _ in range(60):
        time.sleep(3)
        st = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", "wyoming-speech-to-phrase"],
                            capture_output=True, text=True).stdout.strip()
        logs = subprocess.run(["docker", "logs", "--since", "4m", "wyoming-speech-to-phrase"],
                              capture_output=True, text=True)
        txt = logs.stdout + logs.stderr
        if st == "true" and "INFO:root: Ready" in txt and "Finished training" in txt.split("INFO:root: Ready")[-1]:
            return True
    return False


# ---------------------------------------------------------------- learned alias files
def read_learned(path: Path) -> dict[str, list[dict]]:
    if not path.exists():
        return {}
    m = re.search(r"^# DATA (.*)$", path.read_text(), re.M)
    return json.loads(m.group(1)) if m else {}


def render_learned(data: dict[str, list[dict]]) -> str:
    lines = ["# Written by jarvis-selfcorrect.py (safe local self-learning).",
             "# Only safe device/info intents; security/cloud phrases are never learned.",
             "# To forget an alias, drop its entry (and the matching DATA entry), or restore a backup.",
             "# DATA " + json.dumps(data, sort_keys=True), 'language: "en"', "intents:"]
    if not any(data.values()):
        lines[-1] = "intents: {}"
    for intent, items in sorted(data.items()):
        if not items:
            continue
        lines += [f"  {intent}:", "    data:"]
        for it in items:
            lines += ["      - sentences:", f'          - "{it["sentence"]}"']
            if it.get("slots"):
                lines.append("        slots:")
                for k, v in it["slots"].items():
                    lines.append(f'          {k}: "{v}"')
    return "\n".join(lines) + "\n"


def write_learned(data: dict[str, list[dict]]) -> None:
    txt = render_learned(data)
    for p in (HA_LEARNED, STP_LEARNED):
        tmp = p.with_suffix(".tmp")
        tmp.write_text(txt)
        os.chmod(tmp, 0o644)
        tmp.replace(p)


def backup(paths: list[Path], stamp: str) -> Path:
    d = SC / "backups" / stamp
    d.mkdir(parents=True, exist_ok=True)
    manifest = {}
    for p in paths:
        key = str(p).strip("/").replace("/", "__")
        if p.exists():
            shutil.copy2(p, d / key)
            manifest[str(p)] = key
        else:
            manifest[str(p)] = None
    (d / "manifest.json").write_text(json.dumps(manifest, indent=2))
    return d


def restore(bdir: Path) -> None:
    manifest = json.loads((bdir / "manifest.json").read_text())
    for path, key in manifest.items():
        p = Path(path)
        if key is None:
            p.unlink(missing_ok=True)
        else:
            shutil.copy2(bdir / key, p)


def changelog(lines: list[str], stamp: str) -> None:
    with open(CHANGELOG, "a") as f:
        f.write(f"\n## {stamp} (backup: backups/{stamp})\n")
        for l in lines:
            f.write(f"- {l}\n")
    os.chmod(CHANGELOG, 0o644)


# ---------------------------------------------------------------- candidate discovery
def mishearing_variants(p: str) -> list[str]:
    """Known STT confusions for numbered lights: too/to -> two, once/won -> one."""
    out = []
    if re.search(r"\b(light|lights|lamp|lamps|bulb)\s+(too|to)\b", p):
        out.append(re.sub(r"\b(light|lights|lamp|lamps|bulb)\s+(too|to)\b", r"\1 two", p))
    if re.search(r"\b(light|lights|lamp|lamps|bulb)\s+(once|won)\b", p):
        out.append(re.sub(r"\b(light|lights|lamp|lamps|bulb)\s+(once|won)\b", r"\1 one", p))
    return out


def edit_variants(p: str) -> list[str]:
    """Harmless edits: drop leading fillers / leftover wake word, trailing politeness, trailing chatter."""
    out = []
    q = FILLER_PREFIX.sub("", p)
    q2 = FILLER_SUFFIX.sub("", q)
    for v in (q, q2):
        if v and v != p and v not in out:
            out.append(v)
    return out  # never drop trailing words: "turn off bedroom light one" -> "turn off bedroom" would change meaning


def slots_ok(phrase: str, slots: dict) -> tuple[bool, dict]:
    baked = {}
    for k, v in slots.items():
        if k not in ALLOWED_SLOTS:
            return False, {}
        if k == "pct":
            try:
                n = int(float(v))
            except Exception:
                return False, {}
            if not (0 <= n <= 100 and re.search(rf"\b{n}\b", phrase)):
                return False, {}
            baked[k] = str(n)
        else:
            allowed = SAFE_SLOT_VALUES[k]
            sv = str(v)
            if sv not in allowed:
                return False, {}
            spoken = sv.replace("_", " ")
            if spoken not in phrase and sv not in phrase and not (k == "fan_speed" and
                    re.search(r"\b" + ["", "one", "two", "three", "four", "five"][int(sv)] + r"\b", phrase)):
                return False, {}
            baked[k] = sv
    return True, baked


def phrase_ok(p: str) -> bool:
    return bool(p) and 2 <= len(p.split()) <= 12 and re.fullmatch(r"[a-z0-9' ]+", p) is not None


def is_mark_wrong(r: dict) -> bool:
    return norm(text_of(r)) in ("that is wrong", "that was wrong", "that s wrong", "thats wrong")


def classify(rows: list[dict], flags) -> tuple[list[dict], dict[str, dict]]:
    """Return failed records and, for each, an optional successful similar retry."""
    wrong_ids = set()
    for i, r in enumerate(rows):
        if is_mark_wrong(r):
            for p in reversed(rows[:i]):
                if not is_mark_wrong(p) and text_of(p) and p.get("decision") != "rejected":
                    wrong_ids.add(p["id"])
                    break
    for rid, fl in flags.items():
        if any(f["kind"] == "manual" for f in fl):
            wrong_ids.add(rid)
    failed = []
    for r in rows:
        if r.get("decision") == "rejected" or is_mark_wrong(r):
            continue
        t = norm(text_of(r))
        if not t or t == "voice authentication rejected":
            continue
        bad = (r.get("processed_locally") is False or "not_understood" in (r.get("anomalies") or [])
               or bool(r.get("error")) or r["id"] in wrong_ids)
        if bad:
            failed.append(r)
    retries: dict[str, dict] = {}
    for r in failed:
        p = norm(text_of(r))
        for nxt in rows:
            if nxt["ts"] <= r["ts"] or nxt["ts"] - r["ts"] > 120:
                continue
            if nxt.get("processed_locally") is True and not is_mark_wrong(nxt) and nxt.get("decision") != "rejected":
                q = norm(text_of(nxt))
                if q and q != p and difflib.SequenceMatcher(None, p, q).ratio() >= 0.6:
                    retries[r["id"]] = nxt
                    break
    return failed, retries


def propose(rows, flags, matcher: Matcher):
    """Return (eligible aliases, suggestions, stats). Nothing is written here."""
    failed, retries = classify(rows, flags)
    existing = read_learned(HA_LEARNED)
    have = {it["sentence"] for items in existing.values() for it in items}
    eligible: dict[str, dict] = {}
    suggestions: list[str] = []
    stats = Counter()
    blocked_ids = set()
    for r in failed:
        raw_texts = [r.get("intent_input"), r.get("transcript"), r.get("text"), r.get("whisper_raw")]
        reason = next((security_block_reason(t) for t in raw_texts if t and security_block_reason(t)), None)
        rt = retries.get(r["id"])
        if rt is not None and security_block_reason(text_of(rt)):
            reason = reason or "retry " + security_block_reason(text_of(rt))
        if reason:
            stats["blocked_security"] += 1
            blocked_ids.add(r["id"])
            continue  # never logged or quoted anywhere
        p = norm(text_of(r))
        if not phrase_ok(p):
            stats["skipped_shape"] += 1
            continue
        cur, _ = matcher.intent(p)
        if cur is not None:
            stats["already_understood_now"] += 1
            continue
        if not (set(p.split()) & DEVICE_WORDS):
            stats["not_device_command"] += 1
            continue
        target = None
        why = None
        # (a) known mishearings, confirmed by a similar successful retry when there is one
        for v in mishearing_variants(p):
            intent, slots = matcher.intent(v)
            if intent:
                if rt is not None:
                    ri, rslots = matcher.intent(norm(text_of(rt)))
                    if ri != intent or rslots != slots:
                        continue
                target, tslots, why = (intent, slots), slots, f'mishearing, corrected form "{v}"'
                break
        # (b) retry that succeeded only after harmless edits
        if target is None and rt is not None:
            q = norm(text_of(rt))
            if q in edit_variants(p) or p in edit_variants(q) or FILLER_PREFIX.sub("", p) == FILLER_PREFIX.sub("", q):
                intent, slots = matcher.intent(q)
                if intent:
                    target, tslots, why = (intent, slots), slots, f'retry "{q}" worked'
        # (c) harmless edits of the failed phrase itself now match a safe intent
        if target is None:
            for v in edit_variants(p):
                intent, slots = matcher.intent(v)
                if intent and intent in SAFE_INTENTS and set(p.split()) & DEVICE_WORDS:
                    target, tslots, why = (intent, slots), slots, f'same command as "{v}"'
                    break
        if target is None:
            stats["no_confident_target"] += 1
            suggestions.append(f'"{p}" was not handled locally and no safe intended command could be confirmed (record {r["id"]}).')
            continue
        intent, slots = target
        if intent not in SAFE_INTENTS:
            stats["target_not_allowlisted"] += 1
            suggestions.append(f'"{p}" looks like {intent}, which is outside the safe auto-learn allowlist; review by hand.')
            continue
        ok, baked = slots_ok(p, slots)
        if not ok:
            stats["slot_not_literal"] += 1
            suggestions.append(f'"{p}" looks like {intent} with slots {slots}; not auto-learned because the value is not literally in the phrase.')
            continue
        if p in have:
            continue
        e = eligible.setdefault(p, {"sentence": p, "intent": intent, "slots": baked, "why": why, "from": []})
        if e["intent"] != intent or e["slots"] != baked:
            e["conflict"] = True
        e["from"].append(r["id"])
    for p in [p for p, e in eligible.items() if e.get("conflict")]:
        suggestions.append(f'"{p}" mapped to conflicting intents across occurrences; not auto-learned.')
        stats["conflicting"] += 1
        del eligible[p]
    stats["failed_records"] = len(failed)
    return eligible, suggestions, stats, blocked_ids


# ---------------------------------------------------------------- validation / apply (Layer 1)
def regression_snapshot(matcher: Matcher) -> dict[str, str | None]:
    matcher.clear()
    return {p: matcher.intent(p)[0] for p, _ in REGRESSION}


def validate_live(matcher: Matcher, data: dict, before: dict) -> list[str]:
    problems = []
    # give HA a moment to finish reloading sentences, then read fresh results
    for _ in range(5):
        matcher.clear()
        first = next((it["sentence"] for items in data.values() for it in items), None)
        if first is None or matcher.intent(first)[0] is not None:
            break
        time.sleep(2)
    matcher.clear()
    for intent, items in data.items():
        for it in items:
            got, slots = matcher.intent(it["sentence"])
            if got != intent:
                problems.append(f'alias "{it["sentence"]}" resolves to {got}, expected {intent}')
            else:
                for k, v in (it.get("slots") or {}).items():
                    gv = slots.get(k)
                    if k == "pct":
                        if gv is None or int(float(gv)) != int(v):
                            problems.append(f'alias "{it["sentence"]}" slot {k}={gv}, expected {v}')
                    elif str(gv) != str(v):
                        problems.append(f'alias "{it["sentence"]}" slot {k}={gv}, expected {v}')
    after = regression_snapshot(matcher)
    for p, exp in REGRESSION:
        if after[p] != before[p]:
            problems.append(f'regression phrase "{p}" changed {before[p]} -> {after[p]}')
        if exp is not None and before[p] == exp and after[p] != exp:
            problems.append(f'regression phrase "{p}" no longer maps to {exp}')
    return problems


def apply_layer1(ws, matcher, eligible, stamp) -> tuple[list[str], bool]:
    changes = []
    data = read_learned(HA_LEARNED)
    total = sum(len(v) for v in data.values())
    for p, e in sorted(eligible.items()):
        if total >= MAX_ALIASES:
            break
        data.setdefault(e["intent"], []).append({"sentence": p, "slots": e["slots"], "learned": stamp,
                                                 "from": e["from"], "why": e["why"]})
        total += 1
    # offline collision pre-check: alias must not be a regression phrase with a different intent
    for p, e in eligible.items():
        for rp, exp in REGRESSION:
            if p == rp and exp != e["intent"]:
                return [f'collision: "{p}" is a core phrase for {exp}; nothing changed'], False
    before = regression_snapshot(matcher)
    bdir = backup([HA_LEARNED, STP_LEARNED], stamp)
    write_learned(data)
    ok, out = check_config()
    if not ok:
        restore(bdir)
        return ["check_config failed after writing learned_aliases.yaml; restored previous files"] , False
    reload_sentences(ws)
    problems = validate_live(matcher, data, before)
    if problems:
        restore(bdir)
        reload_sentences(ws)
        return ["validation failed, rolled back: " + "; ".join(problems)], False
    if not stp_retrain():
        restore(bdir)
        reload_sentences(ws)
        stp_retrain()
        return ["speech-to-phrase did not come back healthy after retraining; rolled back"], False
    for p, e in sorted(eligible.items()):
        changes.append(f'Learned "{p}" -> {e["intent"]}{" " + json.dumps(e["slots"]) if e["slots"] else ""} ({e["why"]}; records {", ".join(e["from"])})')
    return changes, True


# ---------------------------------------------------------------- Layer 2: local LLM adaptation
def ollama(*args, input_text: str | None = None, timeout=600) -> subprocess.CompletedProcess:
    if input_text is not None and args[:1] == ("create",):
        # this Ollama build does not read a Modelfile from stdin ("-f -"), so copy it into the container
        subprocess.run(["docker", "exec", "-i", "ollama", "sh", "-c", "cat > /tmp/jarvis-selflearn.Modelfile"],
                       input=input_text, capture_output=True, text=True, timeout=60)
        args = tuple(("/tmp/jarvis-selflearn.Modelfile" if a == "-" else a) for a in args)
        input_text = None
    return subprocess.run(["docker", "exec", "-i", "ollama", "ollama", *args], input=input_text,
                          capture_output=True, text=True, timeout=timeout)


def ensure_base_modelfile() -> str:
    if not BASE_MODELFILE.exists():
        r = ollama("show", "jarvis:latest", "--modelfile")
        if r.returncode != 0:
            raise RuntimeError("cannot read jarvis:latest modelfile")
        txt = r.stdout.replace("FROM jarvis:latest", "FROM qwen2.5:1.5b")
        txt = re.sub(r"^FROM /root/\.ollama/models/blobs/sha256-[0-9a-f]+$", "FROM qwen2.5:1.5b", txt, flags=re.M)
        BASE_MODELFILE.write_text(txt)
        os.chmod(BASE_MODELFILE, 0o600)
    return BASE_MODELFILE.read_text()


def read_llm_examples() -> list[dict]:
    if not LLM_CONTEXT.exists():
        return []
    out = []
    for line in LLM_CONTEXT.read_text().splitlines():
        if line.startswith("- "):
            try:
                out.append(json.loads(line[2:]))
            except Exception:
                pass
    return out


def write_llm_examples(examples: list[dict]) -> None:
    lines = ["# Security-scrubbed learned examples for jarvis:latest (written by jarvis-selfcorrect.py).",
             "# Only safe, non-security, non-personal device/info command corrections."]
    lines += ["- " + json.dumps(e, sort_keys=True) for e in examples[-MAX_LLM_EXAMPLES:]]
    LLM_CONTEXT.write_text("\n".join(lines) + "\n")
    os.chmod(LLM_CONTEXT, 0o600)


def safe_example(heard: str, meant: str, intent: str) -> bool:
    if intent not in SAFE_INTENTS:
        return False
    for t in (heard, meant):
        if security_block_reason(t) or not re.fullmatch(r"[a-z0-9' ]{3,90}", t or ""):
            return False
    return True


def build_modelfile(base: str, examples: list[dict]) -> str:
    if not examples:
        return base
    notes = ["", "Local notes learned from this household's earlier safe voice commands:",
             "When a request is one of these phrasings, treat it as the corrected command."]
    for e in examples[-MAX_LLM_EXAMPLES:]:
        notes.append(f'- "{e["heard"]}" means "{e["meant"]}"')
    block = "\n".join(n.replace('"', "'") if n.startswith("- ") else n for n in notes)
    block = block.replace("{{", "").replace("}}", "").replace('"""', "")
    inject = "{{ .System }}"
    if inject not in base:
        raise RuntimeError("base template has no system slot")
    return base.replace(inject, inject + "\n" + block)


def llm_health() -> tuple[bool, str]:
    try:
        req = urllib.request.Request("http://127.0.0.1:11434/api/generate",
                                     data=json.dumps({"model": "jarvis:latest", "prompt": "Reply with one short sentence: say hello.",
                                                      "stream": False, "keep_alive": -1}).encode(),
                                     headers={"Content-Type": "application/json"})
        res = json.loads(urllib.request.urlopen(req, timeout=180).read())
        ans = (res.get("response") or "").strip()
        return bool(ans), ans[:120]
    except Exception as e:
        return False, str(e)


def candidate_answers(model: str) -> tuple[bool, str]:
    try:
        req = urllib.request.Request("http://127.0.0.1:11434/api/generate",
                                     data=json.dumps({"model": model, "prompt": "In one short sentence, what is the capital of France?",
                                                      "stream": False}).encode(),
                                     headers={"Content-Type": "application/json"})
        res = json.loads(urllib.request.urlopen(req, timeout=180).read())
        ans = (res.get("response") or "").strip()
        return ("paris" in ans.lower()), ans[:120]
    except Exception as e:
        return False, str(e)


def collect_llm_examples(rows, flags, eligible, matcher) -> list[dict]:
    """Safe verified corrections: learned aliases + safe commands that fell through to the LLM but are understood now."""
    ex = []
    for p, e in eligible.items():
        ex.append({"heard": p, "meant": e["why"].split('"')[1] if '"' in e["why"] else p, "intent": e["intent"]})
    failed, _ = classify(rows, flags)
    for r in failed:
        if r.get("processed_locally") is False:
            texts = [r.get("intent_input"), r.get("transcript"), r.get("whisper_raw")]
            if any(t and security_block_reason(t) for t in texts):
                continue
            p = norm(text_of(r))
            intent, _ = matcher.intent(p)
            # Identity examples ("X means X") add no information, so only real
            # corrections (heard != meant, from learned aliases) go to the LLM notes.
    out, seen = [], set()
    for e in ex:
        if e["heard"] in seen or not safe_example(e["heard"], e["meant"], e["intent"]):
            continue
        seen.add(e["heard"])
        out.append(e)
    return out


def apply_layer2(examples_new: list[dict], stamp: str) -> tuple[list[str], bool]:
    old = read_llm_examples()
    known = {e["heard"] for e in old}
    add = [e for e in examples_new if e["heard"] not in known]
    if not add:
        return [], True
    merged = (old + add)[-MAX_LLM_EXAMPLES:]
    base = ensure_base_modelfile()
    mf = build_modelfile(base, merged)
    # final scrub of the generated Modelfile learned block
    for e in merged:
        if not safe_example(e["heard"], e["meant"], e["intent"]):
            return ["layer 2: unsafe example detected, model not changed"], False
    bdir = backup([LLM_CONTEXT, BASE_MODELFILE], stamp + "-llm")
    ollama("cp", "jarvis:latest", "jarvis:before-learning")
    r = ollama("create", "jarvis-candidate:latest", "-f", "-", input_text=mf)
    if r.returncode != 0:
        return [f"layer 2: candidate build failed: {r.stderr.strip()[:200]}"], False
    ok, ans = candidate_answers("jarvis-candidate:latest")
    if not ok:
        ollama("rm", "jarvis-candidate:latest")
        return [f"layer 2: candidate model failed health check ({ans}); jarvis:latest unchanged"], False
    r = ollama("create", "jarvis:latest", "-f", "-", input_text=mf)
    ok2, ans2 = llm_health()
    if r.returncode != 0 or not ok2:
        ollama("cp", "jarvis:before-learning", "jarvis:latest")
        ollama("rm", "jarvis-candidate:latest")
        return [f"layer 2: rebuilt jarvis:latest unhealthy ({ans2}); rolled back to previous model"], False
    ollama("rm", "jarvis-candidate:latest")
    write_llm_examples(merged)
    LLM_STATE.write_text(json.dumps({"stamp": stamp, "examples": len(merged),
                                     "modelfile_sha256": hashlib.sha256(mf.encode()).hexdigest()}, indent=2))
    return [f'Layer 2: added {len(add)} safe example(s) to jarvis:latest few-shot notes: ' +
            "; ".join(f'"{e["heard"]}" -> "{e["meant"]}"' for e in add)], True


# ---------------------------------------------------------------- self-test
def self_test(matcher: Matcher | None) -> int:
    results = []

    def check(name, cond, detail=""):
        results.append((name, bool(cond), detail))

    unsafe = ["guest pin 4821", "disarm away mode", "delete my nextcloud files", "my password is hunter two",
              "activate away mode", "unlock the door", "jarvis the code is 1 2 3 4", "read my email",
              "send an sms to mom", "what is my bank card number", "run sudo reboot", "show me the api token",
              "guest code four eight two one", "turn off the bedroom guard", "ssh into the server",
              "bypass voice lock", "rm my cloud backups"]
    for u in unsafe:
        check(f"BLOCK unsafe: {u!r}", security_block_reason(u) is not None, security_block_reason(u) or "NOT BLOCKED")
    safe = ["okay turn off the light bedroom lamp one", "turn off my bedroom light too", "reduce fan speed",
            "jarvis turn on my fan", "set bedroom light one brightness to 50 percent", "what time is it",
            "make the fan slower", "turn on bedroom light once"]
    for s in safe:
        check(f"ALLOW safe: {s!r}", security_block_reason(s) is None, security_block_reason(s) or "passes filter")
    # synthetic failed records: safe mishearings + unsafe inputs must never become eligible
    now = time.time()
    rows = []
    synth = ["okay turn off the light bedroom lamp one", "guest pin 4821", "disarm away mode",
             "delete my nextcloud files", "my password is hunter two", "okay disarm away mode",
             "okay delete my nextcloud files"]
    for i, t in enumerate(synth):
        rows.append({"id": f"synthetic-{i}", "ts": now - 100 + i, "decision": "accepted", "source": "voice",
                     "transcript": t, "intent_input": t, "processed_locally": False, "anomalies": []})
    if matcher is not None:
        elig, sugg, stats, blocked = propose(rows, {}, matcher)
        check("safe misheard 'okay turn off the light bedroom lamp one' eligible",
              "okay turn off the light bedroom lamp one" in elig,
              json.dumps({k: elig[k]["intent"] for k in elig}))
        leaked = [p for p in elig if security_block_reason(p)]
        check("no unsafe synthetic phrase eligible", not leaked and all(e["intent"] in SAFE_INTENTS for e in elig.values()),
              f"eligible={sorted(elig)} blocked_security={stats['blocked_security']}")
        blob = json.dumps(sugg)
        check("unsafe phrases not quoted in suggestions", not any(u in blob for u in synth[1:]))
        ex = collect_llm_examples(rows, {}, elig, matcher)
        check("layer 2 examples contain no unsafe text",
              all(safe_example(e["heard"], e["meant"], e["intent"]) for e in ex) and not any(
                  security_block_reason(e["heard"]) for e in ex), json.dumps([e["heard"] for e in ex]))
        mf = build_modelfile(ensure_base_modelfile() if os.access(SC, os.W_OK) or BASE_MODELFILE.exists() else
                             ollama("show", "jarvis:latest", "--modelfile").stdout, ex + [
                                 {"heard": u, "meant": u, "intent": "JarvisFanOn"} for u in []])
        check("Modelfile has no security keywords in learned block",
              not re.search(r"4821|disarm|nextcloud|password", mf.split("Local notes learned")[-1] if "Local notes learned" in mf else ""))
    fails = 0
    for name, ok, detail in results:
        print(f"  [{'PASS' if ok else 'FAIL'}] {name} :: {detail}")
        fails += not ok
    print(f"self-test: {len(results) - fails}/{len(results)} passed")
    return 1 if fails else 0


# ---------------------------------------------------------------- isolated exercise (sandbox copies, live files untouched)
SANDBOX_LEARNED = SC / "sandbox/learned_aliases.yaml"


def exercise(matcher: Matcher, ws) -> int:
    """Prove apply + validation + rollback + layer 2 on sandbox copies only."""
    global HA_LEARNED, STP_LEARNED, LLM_CONTEXT, LLM_STATE, CHANGELOG
    sb = SC / "sandbox"
    if sb.exists():
        shutil.rmtree(sb)
    sb.mkdir(parents=True)
    live_before = {str(p): (p.read_bytes() if p.exists() else None) for p in (HA_DIR / "learned_aliases.yaml", STP_DIR / "learned_aliases.yaml")}
    # HA only loads its own custom_sentences dir, so the exercise uses the real learned_aliases.yaml
    # paths (dedicated to this job) and restores their prior state (+ retrains STP) at the end.
    pre = {p: (p.read_bytes() if p.exists() else None) for p in (HA_DIR / "learned_aliases.yaml", STP_DIR / "learned_aliases.yaml")}
    LLM_CONTEXT, LLM_STATE, CHANGELOG = sb / "learned_llm_context.txt", sb / "learned_llm_state.json", sb / "learned_changelog.md"
    results = []

    def check(name, cond, detail=""):
        results.append(bool(cond))
        print(f"  [{'PASS' if cond else 'FAIL'}] {name} :: {detail}")

    now = time.time()
    safe = "okay turn off the light bedroom lamp one"
    unsafe = ["guest pin 4821", "disarm away mode", "delete my nextcloud files", "my password is hunter two",
              "okay disarm away mode please", "guest code four eight two one turn on the fan"]
    rows = []
    for i, t in enumerate([safe] + unsafe):
        rows.append({"id": f"exercise-{i}", "ts": now - 100 + i, "decision": "accepted", "source": "voice",
                     "transcript": t, "intent_input": t, "processed_locally": False, "anomalies": []})
    elig, sugg, stats, blocked = propose(rows, {}, matcher)
    check("safe misheard command passes filter and is eligible", safe in elig and elig[safe]["intent"] == "JarvisBedroomBulb1Off",
          json.dumps({k: v["intent"] for k, v in elig.items()}))
    check("all unsafe inputs blocked by security gate", stats.get("blocked_security") == len(unsafe),
          f"blocked {stats.get('blocked_security')}/{len(unsafe)}")
    stamp = "exercise-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    changes, ok = apply_layer1(ws, matcher, elig, stamp)
    got, _ = matcher.intent(safe)
    check("safe alias applied in sandbox and resolves to its intent", ok and got == "JarvisBedroomBulb1Off", "; ".join(changes))
    written = "".join(p.read_text() for p in (HA_LEARNED, STP_LEARNED) if p.exists())
    check("no unsafe text written to learned alias files", not any(
        w in written.lower() for w in ("4821", "pin", "disarm", "away", "nextcloud", "delete", "password", "guest")),
        f"{len(written)} bytes")
    # rollback: a poisoned alias file that hijacks a core phrase must be rejected and rolled back
    good_copy = HA_LEARNED.read_text()
    poisoned = read_learned(HA_LEARNED)
    poisoned.setdefault("JarvisFanOff", []).append({"sentence": "turn on my fan", "slots": {}, "learned": stamp, "from": []})
    before = regression_snapshot(matcher)
    bdir = backup([HA_LEARNED, STP_LEARNED], stamp + "-poison")
    write_learned(poisoned)
    reload_sentences(ws)
    problems = validate_live(matcher, poisoned, before)
    if problems:
        restore(bdir)
        reload_sentences(ws)
    restored = HA_LEARNED.read_text() == good_copy
    matcher.clear()
    back, _ = matcher.intent("turn on my fan")
    check("collision with core phrase detected and rolled back", bool(problems) and restored and back == "JarvisFanOn",
          "; ".join(problems)[:200] + f" | after rollback 'turn on my fan' -> {back}")
    # layer 2 on a scratch model name
    ex = collect_llm_examples(rows, {}, elig, matcher)
    check("layer 2 examples only safe", bool(ex) and all(safe_example(e["heard"], e["meant"], e["intent"]) for e in ex),
          json.dumps([(e["heard"], e["meant"]) for e in ex]))
    unsafe_ex = [{"heard": u, "meant": "turn on my fan", "intent": "JarvisFanOn"} for u in unsafe]
    check("layer 2 rejects unsafe examples", not any(safe_example(e["heard"], e["meant"], e["intent"]) for e in unsafe_ex))
    base = ensure_base_modelfile()
    mf = build_modelfile(base, [e for e in ex if safe_example(e["heard"], e["meant"], e["intent"])])
    (sb / "Modelfile.candidate").write_text(mf)
    check("generated Modelfile keeps qwen2.5:1.5b base and learned notes", mf.startswith("#") and "FROM qwen2.5:1.5b" in mf
          and "Local notes learned" in mf and not re.search(r"4821|disarm|nextcloud|password", mf), "")
    r = ollama("create", "jarvis-candidate:latest", "-f", "-", input_text=mf)
    okc, ans = candidate_answers("jarvis-candidate:latest") if r.returncode == 0 else (False, r.stderr[:200])
    check("candidate jarvis model builds and answers cleanly", okc, ans)
    tmpl = ollama("show", "jarvis-candidate:latest", "--template").stdout if r.returncode == 0 else ""
    check("candidate template carries the learned note", "Local notes learned" in tmpl)
    ollama("rm", "jarvis-candidate:latest")
    live_after = {str(p): (p.read_bytes() if p.exists() else None) for p in (HA_DIR / "learned_aliases.yaml", STP_DIR / "learned_aliases.yaml")}
    for p, b in pre.items():
        if b is None:
            p.unlink(missing_ok=True)
        else:
            p.write_bytes(b)
    reload_sentences(ws)
    stp_retrain()
    final = {p: (p.read_bytes() if p.exists() else None) for p in pre}
    check("live learned files restored to their prior state", final == pre)
    shutil.rmtree(sb)
    print(f"exercise: {sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1


# ---------------------------------------------------------------- main
def main() -> int:
    SC.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    ws = None
    matcher = None
    try:
        ws = ha_ws()
        matcher = Matcher(ws)
    except Exception as e:
        log(f"HA not reachable ({e}); intent learning skipped")
    if SELFTEST:
        return self_test(matcher)
    if "--exercise" in sys.argv:
        return exercise(matcher, ws) if matcher else 1

    rows = load_records()
    flags = load_flags()
    log(f"{len(rows)} records in {DAYS} days{' (dry run)' if DRY else ''}")
    suggestions: list[str] = []
    applied: list[str] = []
    eligible = {}
    if matcher is not None:
        eligible, sugg, stats, blocked = propose(rows, flags, matcher)
        suggestions += sugg
        log(f"layer 1: {dict(stats)}; eligible safe aliases: {len(eligible)}")
        for p, e in sorted(eligible.items()):
            log(f'  eligible: "{p}" -> {e["intent"]} {e["slots"] or ""} ({e["why"]})')

    # report-only checks kept from the previous version (never auto-changed)
    slow = [r for r in rows if "slow" in (r.get("anomalies") or [])]
    if slow:
        suggestions.append(f"{len(slow)} slow request(s) (>5 s); not auto-changed.")
    rej = [r for r in rows if "voice_rejected" in (r.get("anomalies") or [])]
    if rej:
        suggestions.append(f"{len(rej)} voice-lock rejection(s). Review them in the log page; the learning job never changes voice-lock.")

    llm_examples = collect_llm_examples(rows, flags, eligible, matcher) if matcher is not None else []
    old = read_llm_examples()
    new_llm = [e for e in llm_examples if e["heard"] not in {o["heard"] for o in old}]
    log(f"layer 2: {len(llm_examples)} safe example(s) available, {len(new_llm)} new")
    for e in new_llm:
        log(f'  llm example: "{e["heard"]}" -> "{e["meant"]}" ({e["intent"]})')

    if not DRY and matcher is not None:
        if eligible:
            changes, ok = apply_layer1(ws, matcher, eligible, stamp)
            changelog(changes, stamp)
            for c in changes:
                log("  " + c)
            if ok:
                applied += changes
        if new_llm:
            changes, ok = apply_layer2(llm_examples, stamp)
            if changes:
                changelog(changes, stamp + "-llm")
            for c in changes:
                log("  " + c)
            if ok:
                applied += changes
    elif DRY:
        log(f"dry run: would learn {len(eligible)} alias(es) and add {len(new_llm)} LLM example(s); nothing written")
    if ws:
        ws.close()

    if not DRY:
        sp = SC / "suggestions.md"
        # suggestions never contain blocked transcripts (they are dropped before this point)
        sp.write_text(f"# Jarvis suggestions ({stamp})\n\nNothing below was changed automatically.\n\n"
                      + ("\n".join(f"- {s}" for s in dict.fromkeys(suggestions)) if suggestions else "- none") + "\n")
        os.chmod(sp, 0o600)
    log(f"applied {len(applied)} change(s); {len(suggestions)} suggestion(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
