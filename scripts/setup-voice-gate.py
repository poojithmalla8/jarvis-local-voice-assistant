#!/usr/bin/env python3
"""Add the voice-gate Wyoming STT to HA and make Jarvis use it. Idempotent.
Never prints credentials. --revert puts Jarvis back on plain faster-whisper."""
import importlib.util, sys, time
from pathlib import Path
spec = importlib.util.spec_from_file_location("cfg", Path.home() / "src/voice-assistant/scripts/configure-ha.py")
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)

u, p = mod.load_creds(); tok = mod.login(u, p); del p
code, cfg = mod.http("GET", "/api/config", token=tok)
print("HA state:", cfg.get("state"), "recovery_mode:", cfg.get("recovery_mode"), "version:", cfg.get("version"))
entries = mod.list_entries(tok)
wy = [e for e in entries if e.get("domain") == "wyoming"]
print("wyoming entries:", [e.get("title") for e in wy])
if not any("voice-gate" in (e.get("title") or "") for e in wy):
    r = mod.walk_flow(tok, "wyoming", [{"host": "127.0.0.1", "port": 10310}])
    print("add voice-gate ->", r.get("type"), r.get("title") or r.get("reason"))
    time.sleep(4)
ws = mod.HassWS(mod.BASE, tok)
try:
    states = ws.call({"type": "get_states"})
    stts = [s["entity_id"] for s in states if s["entity_id"].startswith("stt.")]
    print("stt entities:", stts)
    gate = next((e for e in stts if "voice_gate" in e), None)
    target = "stt.faster_whisper" if "--revert" in sys.argv else gate
    if not target:
        sys.exit("voice-gate stt entity not found")
    pipes = ws.call({"type": "assist_pipeline/pipeline/list"})
    j = next(x for x in pipes["pipelines"] if x["name"] == "Jarvis")
    keys = ["conversation_engine", "conversation_language", "language", "name", "stt_engine", "stt_language",
            "tts_engine", "tts_language", "tts_voice", "wake_word_entity", "wake_word_id", "prefer_local_intents"]
    upd = {k: j.get(k) for k in keys}
    upd["stt_engine"] = target; upd["stt_language"] = "en"; upd["prefer_local_intents"] = True
    ws.call({"type": "assist_pipeline/pipeline/update", "pipeline_id": j["id"], **upd})
    j = next(x for x in ws.call({"type": "assist_pipeline/pipeline/list"})["pipelines"] if x["name"] == "Jarvis")
    print("Jarvis stt:", j["stt_engine"], "prefer_local:", j["prefer_local_intents"], "wake:", j.get("wake_word_id"))
finally:
    ws.close()
