#!/usr/bin/env python3
"""Benchmark local Ollama models on a realistic Home Assistant Assist prompt.

Prints timing and token rates only. Does not print credentials or raw prompts.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.request

OLLAMA = "http://127.0.0.1:11434"
MODELS = ["qwen2.5:3b", "qwen2.5:1.5b", "llama3.2:3b", "gemma3:1b"]
USER_Q = "In one short sentence, give me a quick tip for sleeping better."
NUM_THREAD = 4
OPTIONS_LIST = [
    {"num_ctx": 2048, "num_thread": NUM_THREAD, "temperature": 0.3, "num_predict": 80},
    {"num_ctx": 4096, "num_thread": NUM_THREAD, "temperature": 0.3, "num_predict": 80},
]

# Representative Assist-API tools (names + descriptions similar to HA's llm_hass_api).
# These inflate the prompt the same way Home Assistant control does.
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "HassTurnOn",
            "description": "Turns on/opens a device or entity. Use for lights, switches, covers, and similar.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Friendly name of the device"},
                    "area": {"type": "string"},
                    "domain": {"type": "string", "enum": ["light", "switch", "fan", "cover", "media_player", "input_boolean"]},
                    "floor": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "HassTurnOff",
            "description": "Turns off/closes a device or entity.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "area": {"type": "string"},
                    "domain": {"type": "string"},
                    "floor": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "HassGetState",
            "description": "Get the state of any exposed Home Assistant entity, or list entities matching a domain or area.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "domain": {"type": "string"},
                    "area": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "HassLightSet",
            "description": "Sets brightness or color of a light.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "area": {"type": "string"},
                    "brightness": {"type": "integer", "minimum": 0, "maximum": 100},
                    "color": {"type": "string"},
                    "temperature": {"type": "integer"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "HassListAddItem",
            "description": "Add an item to a todo or shopping list.",
            "parameters": {
                "type": "object",
                "properties": {
                    "item": {"type": "string"},
                    "name": {"type": "string", "description": "List name"},
                },
                "required": ["item"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "HassGetCurrentTime",
            "description": "Return the current local time.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "HassGetCurrentDate",
            "description": "Return the current local date.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "HassGetWeather",
            "description": "Get the weather forecast or current conditions.",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "HassSetPosition",
            "description": "Set the position of a cover or valve (0-100).",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "position": {"type": "integer", "minimum": 0, "maximum": 100},
                    "domain": {"type": "string"},
                },
                "required": ["position"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "HassMediaPause",
            "description": "Pause a media player.",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "area": {"type": "string"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "HassMediaUnpause",
            "description": "Resume a media player.",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "area": {"type": "string"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "HassSetVolume",
            "description": "Set media player volume (0-100).",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "volume_level": {"type": "integer", "minimum": 0, "maximum": 100},
                },
            },
        },
    },
]

SYSTEM = """You are a voice assistant for Home Assistant.
Answer the user in one short spoken sentence. Do not ramble.
Current time is Sunday, December 6, 2026. Time zone is America/Los_Angeles.

Exposed entities (name, entity id, state):
- Test light (input_boolean.test_light) is off
- Shopping List (todo.shopping_list)

When the user asks to control a device, call the matching tool instead of saying you cannot.
For chit-chat, general knowledge, or tips, reply directly with no tool call.
"""


def post(path: str, payload: dict, timeout: int = 300, stream: bool = False):
    req = urllib.request.Request(
        OLLAMA + path,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    return urllib.request.urlopen(req, timeout=timeout)


def load_model(model: str, num_ctx: int) -> float:
    t0 = time.time()
    with post(
        "/api/chat",
        {
            "model": model,
            "messages": [{"role": "user", "content": "hi"}],
            "stream": False,
            "keep_alive": -1,
            "options": {"num_ctx": num_ctx, "num_thread": NUM_THREAD, "num_predict": 1},
        },
        timeout=300,
    ) as r:
        r.read()
    return time.time() - t0


def run_once(model: str, options: dict, use_tools: bool, warmup: bool = False) -> dict:
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": USER_Q},
        ],
        "stream": True,
        "keep_alive": -1,
        "options": options,
    }
    if use_tools:
        payload["tools"] = TOOLS
    t0 = time.time()
    ttft = None
    last = None
    text_parts: list[str] = []
    with post("/api/chat", payload, timeout=300) as resp:
        for raw in resp:
            now = time.time()
            if not raw:
                continue
            try:
                ev = json.loads(raw.decode())
            except Exception:
                continue
            last = ev
            msg = ev.get("message") or {}
            chunk = msg.get("content") or ""
            if chunk and ttft is None:
                ttft = now - t0
            if chunk:
                text_parts.append(chunk)
            if ev.get("done"):
                break
    elapsed = time.time() - t0
    last = last or {}
    prompt_n = last.get("prompt_eval_count") or 0
    prompt_ns = last.get("prompt_eval_duration") or 0
    gen_n = last.get("eval_count") or 0
    gen_ns = last.get("eval_duration") or 0
    load_ns = last.get("load_duration") or 0
    total_ns = last.get("total_duration") or 0
    prompt_tps = (prompt_n / (prompt_ns / 1e9)) if prompt_ns else 0
    gen_tps = (gen_n / (gen_ns / 1e9)) if gen_ns else 0
    reply = "".join(text_parts).strip().replace("\n", " ")
    if len(reply) > 180:
        reply = reply[:177] + "..."
    return {
        "model": model,
        "num_ctx": options.get("num_ctx"),
        "tools": use_tools,
        "warmup": warmup,
        "wall_s": round(elapsed, 2),
        "ttft_s": round(ttft, 2) if ttft is not None else None,
        "prompt_tokens": prompt_n,
        "prompt_tps": round(prompt_tps, 1),
        "gen_tokens": gen_n,
        "gen_tps": round(gen_tps, 1),
        "load_s": round(load_ns / 1e9, 2),
        "ollama_total_s": round(total_ns / 1e9, 2),
        "reply": reply,
    }


def main() -> int:
    print("num_thread", NUM_THREAD)
    results = []
    for model in MODELS:
        for opts in OPTIONS_LIST:
            # Only run tools=True at 2048 and 4096; skip a second warmup per combo
            print(f"--- loading {model} ctx={opts['num_ctx']} ---", flush=True)
            try:
                load_s = load_model(model, opts["num_ctx"])
                print(f"loaded in {load_s:.1f}s", flush=True)
            except Exception as e:
                print(f"LOAD FAIL {model}: {e}", flush=True)
                continue
            # Warmup (discard) then measured run with tools
            try:
                run_once(model, opts, use_tools=True, warmup=True)
                row = run_once(model, opts, use_tools=True, warmup=False)
                results.append(row)
                print(
                    f"{row['model']:16} ctx={row['num_ctx']} tools=yes "
                    f"prompt={row['prompt_tokens']}tok {row['prompt_tps']}t/s "
                    f"ttft={row['ttft_s']}s gen={row['gen_tokens']}tok {row['gen_tps']}t/s "
                    f"wall={row['wall_s']}s | {row['reply']}",
                    flush=True,
                )
            except Exception as e:
                print(f"RUN FAIL {model} ctx={opts['num_ctx']}: {e}", flush=True)
            # one no-tools run at 2048 only, for comparison
            if opts["num_ctx"] == 2048:
                try:
                    row = run_once(model, opts, use_tools=False, warmup=False)
                    results.append(row)
                    print(
                        f"{row['model']:16} ctx={row['num_ctx']} tools=no  "
                        f"prompt={row['prompt_tokens']}tok {row['prompt_tps']}t/s "
                        f"ttft={row['ttft_s']}s gen={row['gen_tokens']}tok {row['gen_tps']}t/s "
                        f"wall={row['wall_s']}s | {row['reply']}",
                        flush=True,
                    )
                except Exception as e:
                    print(f"RUN FAIL notools {model}: {e}", flush=True)
    out = "/tmp/ollama-bench.json"
    with open(out, "w") as f:
        json.dump(results, f, indent=2)
    print("wrote", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
