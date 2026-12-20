#!/usr/bin/env python3
"""Apply faster local Assist options, expose only useful entities, and time
typed pipeline runs. Never prints credentials or tokens.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import time
from pathlib import Path

# Defaults; override with --model if we picked a smaller one after the bench.
MODEL = "jarvis:latest"
NUM_CTX = 2048
MAX_HISTORY = 4
KEEP_ALIVE = -1
KEEP_LLM_HASS_API = True  # local intents cover devices; API helps unmatched phrasing
EXPOSE_ON = ["input_boolean.test_light", "todo.shopping_list"]
# Anything else currently known will be unexposed if present.

spec = importlib.util.spec_from_file_location(
    "cfg", Path.home() / "src/voice-assistant/scripts/configure-ha.py"
)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def parse_args(argv: list[str]) -> dict:
    out = {"model": MODEL, "num_ctx": NUM_CTX, "llm_hass_api": KEEP_LLM_HASS_API, "verify_only": False}
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--model":
            out["model"] = argv[i + 1]
            i += 2
        elif a == "--num-ctx":
            out["num_ctx"] = int(argv[i + 1])
            i += 2
        elif a == "--no-hass-api":
            out["llm_hass_api"] = False
            i += 1
        elif a == "--verify-only":
            out["verify_only"] = True
            i += 1
        else:
            sys.exit(f"unknown arg {a}")
    return out


def walk_reconfigure(token: str, entry_id: str, subentry_id: str, answers: list[dict]) -> dict:
    start_path = "/api/config/config_entries/subentries/flow"
    start_body = {
        "handler": [entry_id, "conversation"],
        "subentry_id": subentry_id,
        "show_advanced_options": True,
    }
    code, body = mod.http("POST", start_path, body=start_body, token=token)
    if code != 200 or not isinstance(body, dict):
        # never dump body (may include defaults)
        sys.exit(f"reconfigure start failed ({code})")
    step = 0
    for _ in range(20):
        typ = body.get("type")
        reason = body.get("reason")
        if typ == "create_entry" or typ == "abort" and reason in {
            "already_configured",
            "already_in_progress",
            "reconfigure_successful",
        }:
            return body
        if typ == "abort":
            mod.log(f"reconfigure aborted: {reason}")
            return body
        if typ == "form":
            payload = answers[step] if step < len(answers) else {}
            step += 1
            fid = body["flow_id"]
            code, body = mod.http(
                "POST",
                f"/api/config/config_entries/subentries/flow/{fid}",
                body=payload,
                token=token,
                timeout=180,
            )
            if code != 200 or not isinstance(body, dict):
                sys.exit(f"reconfigure form failed ({code})")
            continue
        if typ in {"progress", "progress_wait"}:
            fid = body["flow_id"]
            time.sleep(2)
            code, body = mod.http(
                "POST",
                f"/api/config/config_entries/subentries/flow/{fid}",
                body={},
                token=token,
                timeout=180,
            )
            if code != 200 or not isinstance(body, dict):
                sys.exit(f"reconfigure progress failed ({code})")
            continue
        mod.log(f"reconfigure unexpected type: {typ}")
        return body
    sys.exit("reconfigure did not finish")


def run_pipeline(ws, pipeline_id: str, text: str, timeout: float = 180) -> dict:
    t0 = time.time()
    result = ws.call(
        {
            "type": "assist_pipeline/run",
            "start_stage": "intent",
            "end_stage": "intent",
            "input": {"text": text},
            "pipeline": pipeline_id,
            "timeout": int(timeout),
        },
        timeout=timeout,
        collect_events=True,
    )
    elapsed = time.time() - t0
    events = result.get("events") if isinstance(result, dict) else []
    speech = ""
    processed_locally = None
    engine = None
    error = None
    t_intent = None
    t_first_progress = None
    t_end = None
    n_progress = 0
    t_run = None
    for ev in events or []:
        typ = ev.get("type")
        data = ev.get("data") or {}
        ts = ev.get("timestamp")
        if typ == "run-start":
            t_run = ts
        if typ == "intent-start":
            engine = data.get("engine")
            t_intent = ts
        if typ == "intent-progress":
            n_progress += 1
            if t_first_progress is None:
                t_first_progress = ts
        if typ == "intent-end":
            processed_locally = data.get("processed_locally")
            t_end = ts
            out = data.get("intent_output") or {}
            speech = (
                ((out.get("response") or {}).get("speech") or {}).get("plain") or {}
            ).get("speech") or speech
        if typ == "error":
            error = data.get("message") or data.get("code")
    return {
        "seconds": round(elapsed, 2),
        "speech": (speech or "")[:300],
        "processed_locally": processed_locally,
        "engine": engine,
        "error": error,
        "progress_events": n_progress,
        "intent_start": t_intent,
        "first_progress": t_first_progress,
        "intent_end": t_end,
    }


def main() -> int:
    args = parse_args(sys.argv)
    user, password = mod.load_creds()
    token = mod.login(user, password)
    del password
    ws = mod.HassWS(mod.BASE, token)
    try:
        pipes = ws.call({"type": "assist_pipeline/pipeline/list"})
        jarvis = next(
            (p for p in (pipes or {}).get("pipelines") or [] if p.get("name") == "Jarvis"),
            None,
        )
        if not jarvis:
            sys.exit("Jarvis pipeline not found")
        pipeline_id = jarvis["id"]
        pref = jarvis.get("prefer_local_intents")
        mod.log(f"Jarvis prefer_local_intents={pref} engine={jarvis.get('conversation_engine')}")
        if pref is not True:
            ws.call(
                {
                    "type": "assist_pipeline/pipeline/update",
                    "pipeline_id": pipeline_id,
                    "prefer_local_intents": True,
                    "conversation_engine": jarvis.get("conversation_engine"),
                    "conversation_language": jarvis.get("conversation_language") or "*",
                    "language": jarvis.get("language") or "en",
                    "name": "Jarvis",
                    "stt_engine": jarvis.get("stt_engine"),
                    "stt_language": jarvis.get("stt_language") or "en",
                    "tts_engine": jarvis.get("tts_engine"),
                    "tts_language": jarvis.get("tts_language") or "en_US",
                    "tts_voice": jarvis.get("tts_voice"),
                    "wake_word_entity": jarvis.get("wake_word_entity"),
                    "wake_word_id": jarvis.get("wake_word_id"),
                }
            )
            mod.log("enabled prefer_local_intents on Jarvis")

        entries = mod.list_entries(token)
        ollama_entry = next((e for e in entries if e.get("domain") == "ollama"), None)
        if not ollama_entry:
            sys.exit("ollama config entry missing")
        entry_id = ollama_entry["entry_id"]
        subs = ws.call({"type": "config_entries/subentries/list", "entry_id": entry_id})
        convo = next(
            (s for s in (subs or []) if s.get("subentry_type") == "conversation"),
            None,
        )
        if not convo:
            sys.exit("ollama conversation subentry missing")
        sub_id = convo["subentry_id"]
        mod.log(f"conversation subentry title={convo.get('title')}")

        if not args["verify_only"]:
            # Reload custom sentences and input_boolean if already in yaml
            for domain in ("conversation", "input_boolean"):
                try:
                    ws.call(
                        {
                            "type": "call_service",
                            "domain": domain if domain != "conversation" else "homeassistant",
                            "service": "reload" if domain == "input_boolean" else "reload_all",
                            "service_data": {},
                        }
                    )
                except Exception as e:
                    mod.log(f"reload {domain}: {e}")
            # Prefer the official conversation reload
            try:
                ws.call(
                    {
                        "type": "call_service",
                        "domain": "conversation",
                        "service": "reload",
                        "service_data": {},
                    }
                )
                mod.log("reloaded conversation sentences")
            except Exception as e:
                mod.log(f"conversation.reload: {e}")

            payload = {
                "model": args["model"],
                "llm_hass_api": ["assist"] if args["llm_hass_api"] else [],
                "num_ctx": args["num_ctx"],
                "max_history": MAX_HISTORY,
                "keep_alive": KEEP_ALIVE,
                "think": False,
            }
            result = walk_reconfigure(token, entry_id, sub_id, [payload])
            mod.log(
                f"reconfigure -> {result.get('type')} {result.get('reason') or result.get('title') or ''} model={args['model']} ctx={args['num_ctx']} api={args['llm_hass_api']}"
            )
            time.sleep(2)

            # Expose only useful entities
            states = ws.call({"type": "get_states"}) or []
            all_ids = [s.get("entity_id") for s in states if s.get("entity_id")]
            listed = ws.call({"type": "homeassistant/expose_entity/list"}) or {}
            raw = listed.get("exposed_entities") if isinstance(listed, dict) else {}
            # Unexpose everything that should not stay on, expose the keep list
            unexpose = [e for e in all_ids if e not in EXPOSE_ON]
            # Also include any keys already stored
            if isinstance(raw, dict):
                for k in raw:
                    if k not in EXPOSE_ON and k not in unexpose:
                        unexpose.append(k)
            if unexpose:
                res = ws.call(
                    {
                        "type": "homeassistant/expose_entity",
                        "assistants": ["conversation"],
                        "entity_ids": unexpose,
                        "should_expose": False,
                    }
                )
                changed = (res or {}).get("changed_entity_ids") or []
                mod.log(f"unexposed {len(changed)} entities (of {len(unexpose)} considered)")
            present_on = [e for e in EXPOSE_ON if e in all_ids]
            missing = [e for e in EXPOSE_ON if e not in all_ids]
            if missing:
                mod.log(f"not yet present, skip expose: {missing}")
            if present_on:
                res = ws.call(
                    {
                        "type": "homeassistant/expose_entity",
                        "assistants": ["conversation"],
                        "entity_ids": present_on,
                        "should_expose": True,
                    }
                )
                mod.log(f"exposed {present_on} changed={(res or {}).get('changed_entity_ids')}")

        # Report current exposure (by checking each entity)
        states = ws.call({"type": "get_states"}) or []
        all_ids = [s.get("entity_id") for s in states if s.get("entity_id")]
        listed = ws.call({"type": "homeassistant/expose_entity/list"}) or {}
        raw = listed.get("exposed_entities") if isinstance(listed, dict) else {}
        exposed = []
        if isinstance(raw, dict):
            for eid, meta in raw.items():
                flag = None
                if meta is True:
                    flag = True
                elif isinstance(meta, dict):
                    flag = meta.get("should_expose")
                    if flag is None:
                        flag = meta.get("conversation")
                    if flag is None:
                        conv = (meta.get("assistants") or {}).get("conversation") or {}
                        if isinstance(conv, dict):
                            flag = conv.get("should_expose")
                        elif conv is True:
                            flag = True
                if flag is True:
                    exposed.append(eid)
        mod.log(f"explicitly exposed: {exposed or '(none)'}")
        # default-exposed domains that we did not unexpose would also appear; after unexpose all others should be false

        # End-to-end typed tests
        tests = [
            ("time_plain", "what time is it"),
            ("time_right_now", "what is the time right now"),
            ("time_wake_prefix", "Jaffis, what is the time right now?"),
        ]
        if "input_boolean.test_light" in all_ids:
            tests.append(("turn_on", "turn on the test light"))
            tests.append(("turn_off", "turn off the test light"))
        tests.append(("open_ended", "give me a quick tip for sleeping better"))
        results = []
        for name, phrase in tests:
            timeout = 90 if name.startswith("time") or name.startswith("turn") else 180
            row = run_pipeline(ws, pipeline_id, phrase, timeout=timeout)
            results.append({"name": name, "phrase": phrase, **row})
            mod.log(
                f"TEST {name}: local={row['processed_locally']} {row['seconds']}s "
                f"progress={row['progress_events']} reply={row['speech']!r} error={row['error']}"
            )
        Path("/tmp/assist-e2e.json").write_text(json.dumps(results, indent=2))
        mod.log("wrote /tmp/assist-e2e.json")
    finally:
        ws.close()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
