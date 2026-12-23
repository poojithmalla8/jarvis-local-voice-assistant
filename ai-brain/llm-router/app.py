"""ai-brain-llm-router: tiny OpenAI-compatible overflow router.

Clients (Hindsight) -> this router -> local Ollama by default.
Overflow to FreeLLMAPI (free cloud providers) when:
  * the prompt is longer than COMPLEX_CHAR_THRESHOLD chars, or
  * local Ollama has not answered within LOCAL_TIMEOUT_SEC.
If FreeLLMAPI fails (offline, no providers, 4xx/5xx, bad body), fall back to
local Ollama with the generous FALLBACK_TIMEOUT_SEC. Offline mode keeps working.
"""
import asyncio
import json
import logging
import os
import re
import time
from collections import deque

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from jarvis_enhancements import (
    JARVIS_TOOL_GUARD_PREFIX,
    build_voice_system_prompt,
    jarvis_needs_tools,
    last_user_text,
    prune_jarvis_tools,
    sanitize_stream_delta,
    sanitize_voice_reply,
    try_local_direct_answer,
    validate_tool_calls,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("llm-router")


def env_f(name, default):
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return float(default)


def env_b(name, default):
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


LOCAL_BASE_URL = os.environ.get("LOCAL_BASE_URL", "http://127.0.0.1:11434/v1").rstrip("/")
FREELLMAPI_BASE_URL = os.environ.get("FREELLMAPI_BASE_URL", "http://127.0.0.1:8891/v1").rstrip("/")
FREELLMAPI_API_KEY = os.environ.get("FREELLMAPI_API_KEY", "")
FREELLMAPI_MODEL = os.environ.get("FREELLMAPI_MODEL", "auto")
FREELLMAPI_TIMEOUT_SEC = env_f("FREELLMAPI_TIMEOUT_SEC", 120)
LOCAL_TIMEOUT_SEC = env_f("LOCAL_TIMEOUT_SEC", 45)
COMPLEX_CHAR_THRESHOLD = int(env_f("COMPLEX_CHAR_THRESHOLD", 2500))
FALLBACK_TIMEOUT_SEC = env_f("FALLBACK_TIMEOUT_SEC", 300)
FREELLMAPI_ENABLED = env_b("FREELLMAPI_ENABLED", True)
# auto: try response_format json_schema first (strict structured output), and if the
# provider rejects it retry once with json_object. schema | object | passthrough.
JSON_SCHEMA_MODE = os.environ.get("FREELLMAPI_JSON_SCHEMA_MODE", "auto").strip().lower()
# If FreeLLMAPI cannot serve a structured (response_format) request because the free
# providers that remain drop response_format (Kilo, AI Horde), retry once in prompt-only
# JSON mode (schema written into the prompt) before falling back to local Ollama.
PROMPT_JSON_FALLBACK = env_b("FREELLMAPI_PROMPT_JSON_FALLBACK", True)
# Local models that must never leave the box (e.g. the Jarvis voice model).
LOCAL_ONLY_MODELS = {m.strip() for m in os.environ.get("LOCAL_ONLY_MODELS", "").split(",") if m.strip()}
ROUTER_PORT = int(env_f("ROUTER_PORT", 8892))

# ---- Jarvis voice-assistant privacy policy (added 2026-12-20) ----
# Models matching JARVIS_MODEL_PREFIXES (default "jarvis") may overflow to FreeLLMAPI ONLY when the
# conversation is general knowledge. Anything private, security related, home-control related, tool/device
# traffic, PINs/digits, or a follow-up after a tool call stays 100% on local Ollama.
# Learning/rollback models (jarvis-candidate, jarvis:before-learning, ...) are always local.
JARVIS_MODEL_PREFIXES = tuple(p.strip().lower() for p in os.environ.get("JARVIS_MODEL_PREFIXES", "jarvis").split(",") if p.strip())
JARVIS_ALWAYS_LOCAL_MARKERS = tuple(p.strip().lower() for p in os.environ.get(
    "JARVIS_ALWAYS_LOCAL_MARKERS", "candidate,before-learning,backup,rollback").split(",") if p.strip())
# Do not count Home Assistant tool schemas toward the "complex prompt" size for Jarvis requests
# (they describe the home, not the question).
JARVIS_EXCLUDE_TOOLS_FROM_COMPLEXITY = env_b("JARVIS_EXCLUDE_TOOLS_FROM_COMPLEXITY", True)
# Never forward Home Assistant tool schemas (device/entity names) to cloud providers; overflow answers are text only.
JARVIS_STRIP_TOOLS_ON_OVERFLOW = env_b("JARVIS_STRIP_TOOLS_ON_OVERFLOW", True)
# Smart tool gating & pruning: prevents HA's 129 tools (~11.8k tokens) from overflowing num_ctx=2048.
JARVIS_SMART_TOOL_GATING = env_b("JARVIS_SMART_TOOL_GATING", True)
JARVIS_MAX_TOOLS = int(env_f("JARVIS_MAX_TOOLS", 14))
# Consistent local Ollama num_ctx for Jarvis so Ollama never unloads/reloads the model between turns.
JARVIS_LOCAL_NUM_CTX = int(env_f("JARVIS_LOCAL_NUM_CTX", 4096))
# Safe deterministic local AST math, tips, splits, unit conversions, PT date/time, and filler clarification.
JARVIS_LOCAL_DIRECT = env_b("JARVIS_LOCAL_DIRECT", True)
# Route non-private general Jarvis questions to FreeLLMAPI first (with fast local Ollama fallback).
JARVIS_GENERAL_USE_FREELMAPI = env_b("JARVIS_GENERAL_USE_FREELMAPI", True)
JARVIS_FREELMAPI_FAST_TIMEOUT_SEC = env_f("JARVIS_FREELMAPI_FAST_TIMEOUT_SEC", 12)
# Home Assistant's system prompt (~3,000 chars: tool instructions + exposed-entity context such as names/areas)
# is replaced by this generic prompt before a Jarvis request goes to FreeLLMAPI, and is not counted toward
# the complex-prompt size. Only the conversation turns decide complexity.
JARVIS_OVERFLOW_SYSTEM_PROMPT = os.environ.get(
    "JARVIS_OVERFLOW_SYSTEM_PROMPT",
    "You are Jarvis, a helpful voice assistant. Answer truthfully, simply and to the point in plain text, "
    "in at most three short sentences.")

STARTED = time.time()
STATS = {
    "requests": 0,
    "served_by": {"local-ollama": 0, "local-direct": 0, "freellmapi": 0, "error": 0},
    "reasons": {},
    "freellmapi_failures": 0,
    "local_timeouts": 0,
}
RECENT = deque(maxlen=50)

app = FastAPI(title="ai-brain-llm-router")
client = httpx.AsyncClient(timeout=None, limits=httpx.Limits(max_connections=20))


def prompt_chars(body, include_tools=True):
    total = 0
    for m in body.get("messages") or []:
        c = m.get("content") if isinstance(m, dict) else None
        if isinstance(c, str):
            total += len(c)
        elif isinstance(c, list):
            for part in c:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    total += len(part["text"])
    if isinstance(body.get("prompt"), str):
        total += len(body["prompt"])
    for t in (body.get("tools") or []) if include_tools else []:
        total += len(json.dumps(t))
    rf = body.get("response_format")
    if isinstance(rf, dict):
        total += len(json.dumps(rf))
    fmt = body.get("_native_format")
    if fmt is not None:
        total += len(json.dumps(fmt))
    return total


def bump(d, k):
    d[k] = d.get(k, 0) + 1


def record(entry):
    RECENT.appendleft(entry)
    served = entry.get("served_by", "error")
    bump(STATS["served_by"], served if served in STATS["served_by"] else "error")
    bump(STATS["reasons"], entry.get("reason", "?"))
    log.info("route %s", json.dumps(entry))


# ---------------- Jarvis privacy guard ----------------

_JARVIS_DENY_WORDS = [
    # security / secrets (same spirit as the nightly self-learning deny list)
    "away", "guard", "arm", "armed", "disarm", "unlock", "unlocked", "lock", "locked", "pin", "pins",
    "code", "codes", "passcode", "password", "passphrase", "token", "tokens", "secret", "secrets",
    "key", "keys", "api key", "nextcloud", "cloud", "ssh", "sudo", "delete", "remove", "erase", "shell",
    "terminal", "command line", "email", "e mail", "mail", "sms", "text message", "bank", "card", "cards",
    "credit", "guest", "bypass", "override", "admin", "login", "log in", "credential", "credentials",
    "camera", "record", "snapshot", "voice lock", "voiceprint", "enroll", "biometric", "biometrics", "2fa",
    "otp", "security", "private", "account", "router", "wifi", "wi fi", "leaving", "home alone",
    # smart-home / device control
    "light", "lights", "lamp", "lamps", "bulb", "bulbs", "fan", "fans", "oscillation", "oscillate",
    "tv", "television", "apple tv", "media", "music", "volume", "mute", "unmute", "play", "pause", "resume",
    "screen", "display", "speaker", "microphone", "mic", "routine", "routines", "goodnight", "good night",
    "good morning", "movie mode", "night mode", "scene", "scenes", "switch", "plug", "thermostat",
    "turn on", "turn off", "switch on", "switch off", "dim", "brighten", "brightness", "timer", "alarm",
    "alarms", "reminder", "reminders", "todo", "to do", "shopping list", "bedroom", "home assistant",
    "device", "devices", "temperature sensor", "sleep timer",
]
_JARVIS_DENY_RE = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in sorted(_JARVIS_DENY_WORDS, key=len, reverse=True)) + r")\b")
_DIGIT_WORDS = {"zero", "oh", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"}


def is_jarvis_model(model):
    m = model.lower() if isinstance(model, str) else ""
    return bool(m) and m.startswith(JARVIS_MODEL_PREFIXES)


def jarvis_always_local(model):
    m = (model or "").lower()
    return is_jarvis_model(m) and any(k in m for k in JARVIS_ALWAYS_LOCAL_MARKERS)


def _msg_text(m):
    c = m.get("content") if isinstance(m, dict) else None
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return " ".join(p.get("text", "") for p in c if isinstance(p, dict) and isinstance(p.get("text"), str))
    return ""


def jarvis_conversation_chars(body):
    """Chars of user/assistant turns only (HA system prompt and tool schemas excluded)."""
    total = 0
    for m in body.get("messages") or []:
        if isinstance(m, dict) and m.get("role") in ("user", "assistant"):
            total += len(_msg_text(m))
    if isinstance(body.get("prompt"), str):
        total += len(body["prompt"])
    return total


def jarvis_private_reason(body, native=None):
    """Return why a Jarvis request must stay local, or None if it is general knowledge."""
    msgs = [m for m in (body.get("messages") or []) if isinstance(m, dict)]
    # Device/tool traffic: a tool result or an earlier tool call means Home Assistant device context.
    for m in msgs:
        if m.get("role") == "tool" or m.get("tool_calls") or m.get("images"):
            return "tool-or-device-context"
    if native is not None and any(isinstance(m, dict) and m.get("images") for m in (native.get("messages") or [])):
        return "tool-or-device-context"
    # Scan user + assistant turns (not the fixed HA system prompt, not tool schemas).
    texts = [_msg_text(m) for m in msgs if m.get("role") in ("user", "assistant")]
    if isinstance(body.get("prompt"), str):
        texts.append(body["prompt"])
    for raw in texts:
        t = (raw or "").lower()
        if not t.strip():
            continue
        if re.search(r"\d{3,}", t):
            return "digits"
        words = re.findall(r"[a-z0-9']+", t.replace("-", " "))
        run = 0
        for w in words:
            run = run + 1 if (w in _DIGIT_WORDS or w.isdigit()) else 0
            if run >= 3:
                return "spoken-digits"
        mm = _JARVIS_DENY_RE.search(" ".join(words))
        if mm:
            return "private-or-home-keyword"
        if re.search(r"@|https?:", t):
            return "address"
    return None


class UpstreamError(Exception):
    def __init__(self, msg, status=None):
        super().__init__(msg)
        self.status = status


def free_headers():
    h = {"Content-Type": "application/json"}
    if FREELLMAPI_API_KEY:
        h["Authorization"] = f"Bearer {FREELLMAPI_API_KEY}"
    return h


def free_body(body, schema_mode):
    b = dict(body)
    b["model"] = FREELLMAPI_MODEL
    # Ollama-specific extras some clients send; harmless to drop for cloud providers.
    for k in ("keep_alive",):
        b.pop(k, None)
    rf = b.get("response_format")
    if isinstance(rf, dict) and rf.get("type") == "json_schema":
        if schema_mode == "object":
            b["response_format"] = {"type": "json_object"}
    if schema_mode == "prompt" and isinstance(rf, dict) and rf.get("type") in ("json_schema", "json_object"):
        b.pop("response_format", None)
        schema = (rf.get("json_schema") or {}).get("schema") if rf.get("type") == "json_schema" else None
        instr = "Reply with a single valid JSON value only. No markdown code fences, no explanations."
        if schema:
            instr += " The JSON must conform to this JSON schema:\n" + json.dumps(schema)
        msgs = [dict(m) if isinstance(m, dict) else m for m in (b.get("messages") or [])]
        idx = 0
        while idx < len(msgs) and isinstance(msgs[idx], dict) and msgs[idx].get("role") == "system":
            idx += 1
        msgs.insert(idx, {"role": "system", "content": instr})
        b["messages"] = msgs
    return b


def valid_completion(data):
    if not isinstance(data, dict) or "error" in data:
        return False
    ch = data.get("choices")
    return isinstance(ch, list) and len(ch) > 0


async def call_local(path, body, timeout):
    try:
        r = await client.post(f"{LOCAL_BASE_URL}{path}", json=body, timeout=httpx.Timeout(timeout, connect=5))
    except httpx.TimeoutException:
        raise UpstreamError(f"local timeout after {timeout}s")
    except httpx.HTTPError as e:
        raise UpstreamError(f"local connection error: {type(e).__name__}")
    return r


async def call_free(path, body, timeout):
    rf0 = body.get("response_format")
    structured = isinstance(rf0, dict) and rf0.get("type") in ("json_schema", "json_object")
    modes = [JSON_SCHEMA_MODE] if JSON_SCHEMA_MODE != "auto" else ["schema", "object"]
    if PROMPT_JSON_FALLBACK and structured and "prompt" not in modes:
        modes = modes + ["prompt"]
    last = None
    for i_mode, mode in enumerate(modes):
        b = free_body(body, mode)
        try:
            r = await client.post(f"{FREELLMAPI_BASE_URL}{path}", json=b, headers=free_headers(),
                                  timeout=httpx.Timeout(timeout, connect=5))
        except httpx.TimeoutException:
            raise UpstreamError(f"freellmapi timeout after {timeout}s")
        except httpx.HTTPError as e:
            raise UpstreamError(f"freellmapi connection error: {type(e).__name__}")
        if r.status_code >= 400:
            last = UpstreamError(f"freellmapi HTTP {r.status_code}: {r.text[:200]}", r.status_code)
            rf = body.get("response_format")
            if i_mode + 1 < len(modes) and (structured or r.status_code >= 500 or r.status_code == 429):
                continue  # next mode: json_object, then prompt-only JSON
            raise last
        try:
            data = r.json()
        except ValueError:
            raise UpstreamError("freellmapi returned non-JSON")
        if not valid_completion(data):
            raise UpstreamError(f"freellmapi returned no choices: {json.dumps(data)[:200]}")
        if structured:
            content = content_text(data)
            parsed = parse_json_loose(content)
            if parsed is None:
                last = UpstreamError("freellmapi structured reply was not valid JSON")
                if i_mode + 1 < len(modes):
                    continue
                raise last
            if mode == "prompt":
                data["choices"][0]["message"]["content"] = json.dumps(parsed) if not isinstance(parsed, str) else parsed
                r = JsonOverride(r, data)
        routed = r.headers.get("x-routed-via")
        return r, data, routed
    raise last or UpstreamError("freellmapi failed")


class JsonOverride:
    """Minimal response stand-in carrying re-serialised JSON content."""
    def __init__(self, r, data):
        self.status_code = r.status_code
        self.headers = r.headers
        self.content = json.dumps(data).encode()


def content_text(data):
    try:
        c = data["choices"][0]["message"].get("content") or ""
    except Exception:
        return ""
    if isinstance(c, list):
        c = "".join(p.get("text", "") for p in c if isinstance(p, dict))
    return c


def parse_json_loose(text):
    if not isinstance(text, str) or not text.strip():
        return None
    t = text.strip()
    if "</think>" in t:
        t = t.split("</think>")[-1].strip()
    try:
        return json.loads(t)
    except ValueError:
        pass
    import re
    m = re.search(r"\`\`\`(?:json)?\s*(.*?)\s*\`\`\`", t, re.S)
    if m:
        try:
            return json.loads(m.group(1))
        except ValueError:
            pass
    starts = [i for i in (t.find("{"), t.find("[")) if i >= 0]
    if starts:
        st = min(starts)
        en = max(t.rfind("}"), t.rfind("]"))
        if en > st:
            try:
                return json.loads(t[st:en + 1])
            except ValueError:
                pass
    return None


# ---------------- streaming helpers ----------------

async def open_stream(url, body, headers, timeout):
    req = client.build_request("POST", url, json=body, headers=headers,
                               timeout=httpx.Timeout(timeout, connect=5))
    try:
        resp = await client.send(req, stream=True)
    except httpx.TimeoutException:
        raise UpstreamError(f"timeout after {timeout}s")
    except httpx.HTTPError as e:
        raise UpstreamError(f"connection error: {type(e).__name__}")
    if resp.status_code >= 400:
        txt = (await resp.aread()).decode("utf-8", "replace")
        await resp.aclose()
        raise UpstreamError(f"HTTP {resp.status_code}: {txt[:200]}", resp.status_code)
    return resp


async def first_data_chunk(resp, deadline):
    """Read until the first non-empty chunk (bounded by deadline)."""
    it = resp.aiter_bytes()
    buf = b""
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise UpstreamError("timeout waiting for first token")
        try:
            chunk = await asyncio.wait_for(it.__anext__(), timeout=remaining)
        except asyncio.TimeoutError:
            raise UpstreamError("timeout waiting for first token")
        except StopAsyncIteration:
            if buf:
                return it, buf
            raise UpstreamError("empty stream")
        buf += chunk
        if b"data:" in buf and buf.strip() != b"":
            # error events delivered as SSE data
            if b'"error"' in buf[:2000] and b'"choices"' not in buf[:2000]:
                raise UpstreamError(f"stream error: {buf[:200].decode('utf-8', 'replace')}")
            return it, buf


def stream_response(resp, it, first, extra_headers):
    async def gen():
        try:
            yield first
            async for chunk in it:
                yield chunk
        finally:
            await resp.aclose()
    h = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    h.update(extra_headers)
    return StreamingResponse(gen(), media_type=resp.headers.get("content-type", "text/event-stream"), headers=h)


async def stream_local(path, body, timeout):
    resp = await open_stream(f"{LOCAL_BASE_URL}{path}", body, {"Content-Type": "application/json"}, timeout)
    try:
        it, first = await first_data_chunk(resp, time.monotonic() + timeout)
    except BaseException:
        await resp.aclose()
        raise
    return resp, it, first


async def stream_free(path, body, timeout):
    rf0 = body.get("response_format")
    structured = isinstance(rf0, dict) and rf0.get("type") in ("json_schema", "json_object")
    modes = [JSON_SCHEMA_MODE] if JSON_SCHEMA_MODE != "auto" else ["schema", "object"]
    if PROMPT_JSON_FALLBACK and structured and "prompt" not in modes:
        modes = modes + ["prompt"]
    last = None
    for i, mode in enumerate(modes):
        b = free_body(body, mode)
        try:
            resp = await open_stream(f"{FREELLMAPI_BASE_URL}{path}", b, free_headers(), timeout)
        except UpstreamError as e:
            last = e
            rf = body.get("response_format")
            if i + 1 < len(modes):
                continue
            raise
        try:
            it, first = await first_data_chunk(resp, time.monotonic() + timeout)
        except BaseException:
            await resp.aclose()
            raise
        return resp, it, first, resp.headers.get("x-routed-via")
    raise last or UpstreamError("freellmapi failed")


# ---------------- main handler ----------------

async def handle(request: Request, path: str):
    raw = await request.body()
    try:
        body = json.loads(raw or b"{}")
    except ValueError:
        return JSONResponse({"error": {"message": "invalid JSON"}}, status_code=400)
    res = await route_chat(body, path)
    return render(res, "openai")


async def route_chat(body, path: str, native=None):
    """Returns a dict: kind = json | raw | stream | error. native = original Ollama /api/chat payload (forwarded unchanged to local Ollama)."""
    t0 = time.monotonic()
    STATS["requests"] += 1
    stream = bool(body.get("stream"))
    model = body.get("model")
    jarvis = is_jarvis_model(model)
    if jarvis and JARVIS_EXCLUDE_TOOLS_FROM_COMPLEXITY:
        chars = jarvis_conversation_chars(body)
    else:
        chars = prompt_chars(body)
    complex_ = chars > COMPLEX_CHAR_THRESHOLD
    local_only = (model in LOCAL_ONLY_MODELS) or not FREELLMAPI_ENABLED
    jarvis_reason = None
    if jarvis and not local_only:
        if jarvis_always_local(model):
            local_only, jarvis_reason = True, "jarvis-learning-model-local-only"
        else:
            priv = jarvis_private_reason(body, native)
            if priv:
                local_only, jarvis_reason = True, "jarvis-private-local-only:" + priv
    entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "model": model, "prompt_chars": chars,
             "stream": stream, "attempts": []}
    if jarvis:
        entry["tools"] = len(body.get("tools") or [])

    jarvis_general_chat = False
    allowed_tool_names = set()
    if jarvis and not jarvis_always_local(model):
        user_q = last_user_text(body.get("messages"))
        # 0) Deterministic local everyday handlers (clarify filler, PT date/time, math/tips/splits/units)
        if JARVIS_LOCAL_DIRECT and user_q:
            direct_ans, direct_reason = try_local_direct_answer(user_q)
            if direct_ans:
                entry.update(served_by="local-direct", reason=direct_reason,
                             seconds=round(time.monotonic() - t0, 4))
                record(entry)
                return {"kind": "direct", "text": direct_ans, "stream": stream,
                        "route": "local-direct", "reason": direct_reason}

        # Keep consistent num_ctx across all local Ollama Jarvis calls so Ollama never reloads weights
        if native is not None and JARVIS_LOCAL_NUM_CTX > 0:
            opts = dict(native.get("options") or {})
            if int(opts.get("num_ctx") or 0) != JARVIS_LOCAL_NUM_CTX:
                opts["num_ctx"] = JARVIS_LOCAL_NUM_CTX
                native = dict(native, options=opts)

        # 0b) Smart tool gating & pruning
        if JARVIS_SMART_TOOL_GATING:
            needs_tools = jarvis_needs_tools(body.get("messages"))
            if not needs_tools:
                jarvis_general_chat = True
                if body.get("tools"):
                    body = {k: v for k, v in body.items() if k != "tools"}
                if native is not None and native.get("tools"):
                    native = {k: v for k, v in native.items() if k != "tools"}
                entry["tools_gated"] = "stripped"
                voice_sys = build_voice_system_prompt()
                def _set_voice_sys(d):
                    msgs = [dict(m) if isinstance(m, dict) else m for m in (d.get("messages") or [])]
                    replaced = 0
                    for m in msgs:
                        if isinstance(m, dict) and m.get("role") == "system":
                            m["content"] = voice_sys
                            replaced += 1
                    if not replaced:
                        msgs.insert(0, {"role": "system", "content": voice_sys})
                    nd = dict(d)
                    nd["messages"] = msgs
                    return nd
                body = _set_voice_sys(body)
                if native is not None:
                    native = _set_voice_sys(native)
            else:
                if body.get("tools") and len(body["tools"]) > JARVIS_MAX_TOOLS:
                    pruned = prune_jarvis_tools(body["tools"], user_q, JARVIS_MAX_TOOLS)
                    body = dict(body, tools=pruned)
                    if native is not None and native.get("tools"):
                        native = dict(native, tools=pruned)
                    entry["tools_pruned_to"] = len(pruned)
                for t in (body.get("tools") or []):
                    fn = (t.get("function") or {}) if isinstance(t, dict) else {}
                    if fn.get("name"):
                        allowed_tool_names.add(fn["name"])
                def _guard_sys(d):
                    msgs = [dict(m) if isinstance(m, dict) else m for m in (d.get("messages") or [])]
                    for m in msgs:
                        if isinstance(m, dict) and m.get("role") == "system" and isinstance(m.get("content"), str):
                            if not m["content"].startswith("IMPORTANT: Only call a tool"):
                                m["content"] = JARVIS_TOOL_GUARD_PREFIX + m["content"]
                            break
                    nd = dict(d)
                    nd["messages"] = msgs
                    return nd
                body = _guard_sys(body)
                if native is not None:
                    native = _guard_sys(native)

    async def serve_local(timeout, reason, label):
        if native is not None:
            return await serve_local_native(timeout, reason, label)
        if stream:
            resp, it, first = await stream_local(path, body, timeout)
            entry.update(served_by="local-ollama", reason=reason, seconds=round(time.monotonic() - t0, 2))
            record(entry)
            return {"kind": "stream", "resp": resp, "it": it, "first": first, "route": "local-ollama", "reason": reason}
        r = await call_local(path, body, timeout)
        entry["attempts"].append(f"{label}:{r.status_code}")
        if r.status_code >= 400:
            raise UpstreamError(f"local HTTP {r.status_code}", r.status_code)
        entry.update(served_by="local-ollama", reason=reason, seconds=round(time.monotonic() - t0, 2))
        record(entry)
        return {"kind": "json", "content": r.content, "data": safe_json(r.content), "route": "local-ollama", "reason": reason}

    async def serve_free(reason, timeout=None):
        ft = timeout if timeout is not None else FREELLMAPI_TIMEOUT_SEC
        nonlocal body, native
        if jarvis and JARVIS_STRIP_TOOLS_ON_OVERFLOW and (body.get("tools") or (native is not None and native.get("tools"))):
            body = {k: v for k, v in body.items() if k != "tools"}
            if native is not None:
                native = {k: v for k, v in native.items() if k != "tools"}
            entry["tools_stripped"] = True
        if jarvis:
            msgs = [dict(m) if isinstance(m, dict) else m for m in (body.get("messages") or [])]
            replaced = 0
            for m in msgs:
                if isinstance(m, dict) and m.get("role") == "system":
                    m["content"] = build_voice_system_prompt()
                    replaced += 1
            if not replaced:
                msgs.insert(0, {"role": "system", "content": build_voice_system_prompt()})
            body = dict(body)
            body["messages"] = msgs
            entry["system_prompt_replaced"] = True
        if stream:
            resp, it, first, routed = await stream_free(path, body, ft)
            entry.update(served_by="freellmapi", reason=reason, routed_via=routed,
                         seconds=round(time.monotonic() - t0, 2))
            record(entry)
            return {"kind": "stream", "resp": resp, "it": it, "first": first, "route": "freellmapi", "reason": reason, "routed_via": routed}
        r, data, routed = await call_free(path, body, ft)
        entry["attempts"].append(f"freellmapi:{r.status_code}")
        entry.update(served_by="freellmapi", reason=reason, routed_via=routed,
                     seconds=round(time.monotonic() - t0, 2))
        record(entry)
        return {"kind": "json", "content": r.content, "data": data, "route": "freellmapi", "reason": reason, "routed_via": routed}


    async def serve_local_native(timeout, reason, label):
        url = LOCAL_BASE_URL[:-3] + "/api/chat" if LOCAL_BASE_URL.endswith("/v1") else LOCAL_BASE_URL + "/api/chat"
        try:
            resp = await open_stream(url, native, {"Content-Type": "application/json"}, timeout)
        except UpstreamError as e:
            msg = str(e)
            raise UpstreamError(msg if msg.startswith("local") else "local " + msg, e.status)
        entry["attempts"].append(f"{label}:200")
        if stream:
            try:
                it, first = await first_data_chunk_ndjson(resp, time.monotonic() + timeout)
            except BaseException:
                await resp.aclose()
                raise
            entry.update(served_by="local-ollama", reason=reason, seconds=round(time.monotonic() - t0, 2))
            record(entry)
            return {"kind": "stream", "resp": resp, "it": it, "first": first, "route": "local-ollama", "reason": reason, "ndjson": True, "jarvis": jarvis, "allowed_tools": allowed_tool_names}
        try:
            raw = await asyncio.wait_for(resp.aread(), timeout=timeout)
        except (asyncio.TimeoutError, httpx.TimeoutException):
            await resp.aclose()
            raise UpstreamError(f"local timeout after {timeout}s")
        except httpx.HTTPError as e:
            await resp.aclose()
            raise UpstreamError(f"local read error: {type(e).__name__}")
        await resp.aclose()
        entry.update(served_by="local-ollama", reason=reason, seconds=round(time.monotonic() - t0, 2))
        record(entry)
        return {"kind": "raw", "content": raw, "route": "local-ollama", "reason": reason}

    # 0c) general non-private Jarvis chat -> FreeLLMAPI first (fast timeout), fallback to local Ollama
    if jarvis_general_chat and not local_only and JARVIS_GENERAL_USE_FREELMAPI:
        try:
            return await serve_free("jarvis-general-ai", timeout=JARVIS_FREELMAPI_FAST_TIMEOUT_SEC)
        except UpstreamError as e:
            STATS["freellmapi_failures"] += 1
            entry["attempts"].append(f"freellmapi-failed:{e}")
            try:
                return await serve_local(LOCAL_TIMEOUT_SEC, "jarvis-general-ai-fallback-local", "local")
            except UpstreamError as e2:
                entry.update(served_by="error", reason="all-failed", error=str(e2))
                record(entry)
                return {"kind": "direct", "text": "Sorry, I had trouble answering that right now. Please try again in a moment.",
                        "stream": stream, "route": "error-fallback", "reason": "jarvis-spoken-error-fallback"}

    # 1) complex prompt -> FreeLLMAPI first
    if complex_ and not local_only:
        try:
            return await serve_free("complex-prompt")
        except UpstreamError as e:
            STATS["freellmapi_failures"] += 1
            entry["attempts"].append(f"freellmapi-failed:{e}")
            try:
                return await serve_local(FALLBACK_TIMEOUT_SEC, "complex-prompt-freellmapi-failed-fallback-local", "local")
            except UpstreamError as e2:
                entry.update(served_by="error", reason="all-failed", error=str(e2))
                record(entry)
                return {"kind": "error", "status": 502, "message": f"router: {e2}"}

    # 2) normal -> local first with LOCAL_TIMEOUT_SEC (generous if local-only)
    try:
        return await serve_local(FALLBACK_TIMEOUT_SEC if local_only else LOCAL_TIMEOUT_SEC,
                                 jarvis_reason or ("local-only" if local_only else "simple-prompt"), "local")
    except UpstreamError as e:
        entry["attempts"].append(f"local-failed:{e}")
        if "timeout" in str(e):
            STATS["local_timeouts"] += 1
        if local_only:
            entry.update(served_by="error", reason="local-only-failed", error=str(e))
            record(entry)
            if jarvis:
                return {"kind": "direct", "text": "Sorry, I ran into a local hiccup handling that. Could you try again?",
                        "stream": stream, "route": "error-fallback", "reason": "jarvis-local-error-fallback"}
            return {"kind": "error", "status": e.status or 502, "message": f"router: {e}"}
        local_err = e

    # 3) local slow/failed -> FreeLLMAPI
    try:
        return await serve_free("local-timeout-or-error")
    except UpstreamError as e:
        STATS["freellmapi_failures"] += 1
        entry["attempts"].append(f"freellmapi-failed:{e}")

    # 4) FreeLLMAPI failed too -> local again with generous timeout
    if "timeout" not in str(local_err):
        entry.update(served_by="error", reason="all-failed", error=str(local_err))
        record(entry)
        return {"kind": "error", "status": 502, "message": f"router: local failed ({local_err}) and freellmapi failed"}
    try:
        return await serve_local(FALLBACK_TIMEOUT_SEC, "overflow-failed-fallback-local", "local-retry")
    except UpstreamError as e2:
        entry.update(served_by="error", reason="all-failed", error=str(e2))
        record(entry)
        return {"kind": "error", "status": 502, "message": f"router: {e2}"}


@app.post("/v1/chat/completions")
async def chat(request: Request):
    return await handle(request, "/chat/completions")


@app.post("/v1/completions")
async def completions(request: Request):
    return await handle(request, "/completions")


@app.get("/v1/models")
async def models():
    try:
        r = await client.get(f"{LOCAL_BASE_URL}/models", timeout=10)
        data = r.json()
    except Exception:
        data = {"object": "list", "data": []}
    data.setdefault("data", [])
    if not any(m.get("id") == "auto" for m in data["data"]):
        data["data"].append({"id": "auto", "object": "model", "owned_by": "freellmapi"})
    return JSONResponse(data)


@app.get("/health")
async def health():
    out = {"status": "ok", "uptime_sec": round(time.time() - STARTED)}
    for name, url in (("local-ollama", f"{LOCAL_BASE_URL}/models"), ("freellmapi", FREELLMAPI_BASE_URL[:-3] + "/api/ping")):
        try:
            r = await client.get(url, timeout=5)
            out[name] = "up" if r.status_code < 500 else f"http {r.status_code}"
        except Exception as e:
            out[name] = f"down ({type(e).__name__})"
    return out


@app.get("/stats")
async def stats():
    return {
        "config": {
            "LOCAL_BASE_URL": LOCAL_BASE_URL, "FREELLMAPI_BASE_URL": FREELLMAPI_BASE_URL,
            "FREELLMAPI_MODEL": FREELLMAPI_MODEL, "LOCAL_TIMEOUT_SEC": LOCAL_TIMEOUT_SEC,
            "COMPLEX_CHAR_THRESHOLD": COMPLEX_CHAR_THRESHOLD, "FALLBACK_TIMEOUT_SEC": FALLBACK_TIMEOUT_SEC,
            "FREELLMAPI_TIMEOUT_SEC": FREELLMAPI_TIMEOUT_SEC, "FREELLMAPI_ENABLED": FREELLMAPI_ENABLED,
            "FREELLMAPI_JSON_SCHEMA_MODE": JSON_SCHEMA_MODE, "FREELLMAPI_PROMPT_JSON_FALLBACK": PROMPT_JSON_FALLBACK, "LOCAL_ONLY_MODELS": sorted(LOCAL_ONLY_MODELS),
        "JARVIS_MODEL_PREFIXES": list(JARVIS_MODEL_PREFIXES),
        "JARVIS_ALWAYS_LOCAL_MARKERS": list(JARVIS_ALWAYS_LOCAL_MARKERS),
        "JARVIS_EXCLUDE_TOOLS_FROM_COMPLEXITY": JARVIS_EXCLUDE_TOOLS_FROM_COMPLEXITY,
        "JARVIS_STRIP_TOOLS_ON_OVERFLOW": JARVIS_STRIP_TOOLS_ON_OVERFLOW,
            "freellmapi_key_configured": bool(FREELLMAPI_API_KEY),
        },
        "totals": STATS,
        "recent": list(RECENT),
    }


# ---------------- rendering / Ollama-native compatibility ----------------

def safe_json(raw):
    try:
        return json.loads(raw)
    except Exception:
        return None


def route_headers(res):
    h = {"X-LLM-Route": res.get("route", ""), "X-LLM-Reason": res.get("reason", "")}
    if res.get("routed_via"):
        h["X-Routed-Via"] = res["routed_via"]
    return h


def openai_to_ollama(data, model):
    ch = (data.get("choices") or [{}])[0]
    msg = ch.get("message") or {}
    content = msg.get("content") or ""
    if isinstance(content, list):
        content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    if not content and isinstance(msg.get("reasoning"), str) and not msg.get("tool_calls"):
        content = msg["reasoning"]
    usage = data.get("usage") or {}
    finish = ch.get("finish_reason") or "stop"
    out = {
        "model": model or data.get("model"),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "message": {"role": "assistant", "content": content},
        "done": True,
        "done_reason": "length" if finish == "length" else "stop",
        "total_duration": 0,
        "prompt_eval_count": usage.get("prompt_tokens", 0) or 0,
        "eval_count": usage.get("completion_tokens", 0) or 0,
    }
    if msg.get("tool_calls"):
        out["message"]["tool_calls"] = [
            {"function": {"name": tc.get("function", {}).get("name"),
                          "arguments": _args(tc.get("function", {}).get("arguments"))}}
            for tc in msg["tool_calls"]]
    return out


def _args(a):
    if isinstance(a, str):
        try:
            return json.loads(a)
        except Exception:
            return {}
    return a or {}


async def sse_to_ndjson(resp, it, first, model):
    buf = first
    sent_done = False
    is_j = is_jarvis_model(model)
    try:
        while True:
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                line = line.strip()
                if not line.startswith(b"data:"):
                    continue
                payload = line[5:].strip()
                if payload == b"[DONE]":
                    if not sent_done:
                        sent_done = True
                        yield (json.dumps({"model": model, "message": {"role": "assistant", "content": ""},
                                           "done": True, "done_reason": "stop"}) + "\n").encode()
                    return
                try:
                    d = json.loads(payload)
                except ValueError:
                    continue
                ch = (d.get("choices") or [{}])[0]
                delta = (ch.get("delta") or {}).get("content") or ""
                if is_j and delta:
                    delta = sanitize_stream_delta(delta)
                fin = ch.get("finish_reason")
                if fin:
                    sent_done = True
                if delta or fin:
                    yield (json.dumps({"model": model, "message": {"role": "assistant", "content": delta},
                                       "done": bool(fin), "done_reason": fin}) + "\n").encode()
            try:
                buf += await it.__anext__()
            except StopAsyncIteration:
                yield (json.dumps({"model": model, "message": {"role": "assistant", "content": ""},
                                   "done": True, "done_reason": "stop"}) + "\n").encode()
                return
    finally:
        await resp.aclose()


def render(res, dialect, model=None):
    if res["kind"] == "error":
        if dialect == "ollama":
            return JSONResponse({"error": res["message"]}, status_code=res["status"])
        return JSONResponse({"error": {"message": res["message"]}}, status_code=res["status"])
    h = route_headers(res)
    if res["kind"] == "direct":
        txt = sanitize_voice_reply(res["text"])
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        if dialect == "ollama":
            if res.get("stream"):
                async def _ndjson_direct():
                    yield (json.dumps({"model": model or "jarvis:latest", "created_at": now_iso,
                                       "message": {"role": "assistant", "content": txt}, "done": False}) + "\n").encode()
                    yield (json.dumps({"model": model or "jarvis:latest", "created_at": now_iso,
                                       "message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "stop"}) + "\n").encode()
                return StreamingResponse(_ndjson_direct(), media_type="application/x-ndjson", headers=h)
            return JSONResponse({"model": model or "jarvis:latest", "created_at": now_iso,
                                 "message": {"role": "assistant", "content": txt}, "done": True, "done_reason": "stop"}, headers=h)
        if res.get("stream"):
            async def _sse_direct():
                chunk = {"id": "chatcmpl-local-direct", "object": "chat.completion.chunk", "created": int(time.time()),
                         "model": model or "jarvis:latest",
                         "choices": [{"index": 0, "delta": {"role": "assistant", "content": txt}, "finish_reason": None}]}
                end = {"id": "chatcmpl-local-direct", "object": "chat.completion.chunk", "created": int(time.time()),
                       "model": model or "jarvis:latest",
                       "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
                yield f"data: {json.dumps(chunk)}\n\n".encode()
                yield f"data: {json.dumps(end)}\n\n".encode()
                yield b"data: [DONE]\n\n"
            return StreamingResponse(_sse_direct(), media_type="text/event-stream", headers=h)
        return JSONResponse({"id": "chatcmpl-local-direct", "object": "chat.completion", "created": int(time.time()),
                             "model": model or "jarvis:latest",
                             "choices": [{"index": 0, "message": {"role": "assistant", "content": txt}, "finish_reason": "stop"}],
                             "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}}, headers=h)
    if res["kind"] == "raw":  # native local response, passed through untouched
        return Response(res["content"], media_type="application/json", headers=h)
    if res["kind"] == "json":
        if dialect == "ollama":
            return JSONResponse(openai_to_ollama(res["data"] or {}, model), headers=h)
        return Response(res["content"], media_type="application/json", headers=h)
    # stream
    resp, it, first = res["resp"], res["it"], res["first"]
    if dialect == "ollama" and not res.get("ndjson"):
        return StreamingResponse(sse_to_ndjson(resp, it, first, model), media_type="application/x-ndjson", headers=h)
    if dialect == "ollama" and res.get("ndjson") and res.get("jarvis"):
        allowed = res.get("allowed_tools") or set()
        async def _filtered_ndjson():
            buf = first
            try:
                while True:
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        if not line.strip():
                            continue
                        try:
                            d = json.loads(line)
                            msg = d.get("message")
                            if isinstance(msg, dict):
                                if msg.get("tool_calls"):
                                    valid_tc = validate_tool_calls(msg["tool_calls"], allowed)
                                    if valid_tc:
                                        msg["tool_calls"] = valid_tc
                                    else:
                                        msg.pop("tool_calls", None)
                                if isinstance(msg.get("content"), str) and msg["content"]:
                                    msg["content"] = sanitize_stream_delta(msg["content"])
                            yield (json.dumps(d) + "\n").encode()
                        except Exception:
                            yield line + b"\n"
                    try:
                        buf += await it.__anext__()
                    except StopAsyncIteration:
                        if buf.strip():
                            yield buf
                        return
            finally:
                await resp.aclose()
        return StreamingResponse(_filtered_ndjson(), media_type="application/x-ndjson", headers=h)
    return stream_response(resp, it, first, h)


async def first_data_chunk_ndjson(resp, deadline):
    it = resp.aiter_bytes()
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise UpstreamError("timeout waiting for first token")
        try:
            chunk = await asyncio.wait_for(it.__anext__(), timeout=remaining)
        except asyncio.TimeoutError:
            raise UpstreamError("timeout waiting for first token")
        except StopAsyncIteration:
            raise UpstreamError("empty stream")
        if chunk:
            return it, chunk


def ollama_to_openai(p):
    b = {"model": p.get("model"), "messages": p.get("messages") or [], "stream": bool(p.get("stream", True))}
    opts = p.get("options") or {}
    if "num_predict" in opts and isinstance(opts["num_predict"], int) and opts["num_predict"] > 0:
        b["max_tokens"] = opts["num_predict"]
    for k_o, k_a in (("temperature", "temperature"), ("top_p", "top_p"), ("seed", "seed"),
                     ("frequency_penalty", "frequency_penalty"), ("presence_penalty", "presence_penalty")):
        if k_o in opts:
            b[k_a] = opts[k_o]
    if opts.get("stop"):
        b["stop"] = opts["stop"]
    fmt = p.get("format")
    if isinstance(fmt, dict):
        b["response_format"] = {"type": "json_schema", "json_schema": {"name": "output", "schema": fmt}}
    elif fmt == "json":
        b["response_format"] = {"type": "json_object"}
    if p.get("tools"):
        b["tools"] = p["tools"]
    return b


@app.post("/api/chat")
async def ollama_chat(request: Request):
    """Ollama native endpoint. Hindsight (provider=ollama) uses this for structured output and num_ctx."""
    raw = await request.body()
    try:
        p = json.loads(raw or b"{}")
    except ValueError:
        return JSONResponse({"error": "invalid JSON"}, status_code=400)
    body = ollama_to_openai(p)
    fmt = p.get("format")
    if isinstance(fmt, dict):
        # count schema size toward complexity
        pass
    res = await route_chat(body, "/chat/completions", native=p)
    return render(res, "ollama", model=p.get("model"))


@app.get("/api/tags")
async def ollama_tags():
    url = LOCAL_BASE_URL[:-3] + "/api/tags" if LOCAL_BASE_URL.endswith("/v1") else LOCAL_BASE_URL + "/api/tags"
    try:
        r = await client.get(url, timeout=10)
        return Response(r.content, status_code=r.status_code, media_type="application/json")
    except Exception:
        return JSONResponse({"models": []}, status_code=502)


@app.post("/api/show")
async def ollama_show(request: Request):
    url = LOCAL_BASE_URL[:-3] + "/api/show" if LOCAL_BASE_URL.endswith("/v1") else LOCAL_BASE_URL + "/api/show"
    try:
        r = await client.post(url, content=await request.body(), headers={"Content-Type": "application/json"}, timeout=10)
        return Response(r.content, status_code=r.status_code, media_type="application/json")
    except Exception:
        return JSONResponse({"error": "local ollama unavailable"}, status_code=502)


@app.api_route("/", methods=["GET", "HEAD"])
async def ollama_root():
    """Ollama answers GET/HEAD / with 'Ollama is running'."""
    base = LOCAL_BASE_URL[:-3] if LOCAL_BASE_URL.endswith("/v1") else LOCAL_BASE_URL
    try:
        r = await client.get(base + "/", timeout=10)
        return Response(r.content, status_code=r.status_code, media_type=r.headers.get("content-type", "text/plain"))
    except Exception:
        return Response("router: local ollama unavailable", status_code=502)


@app.get("/api/version")
async def ollama_version():
    base = LOCAL_BASE_URL[:-3] if LOCAL_BASE_URL.endswith("/v1") else LOCAL_BASE_URL
    try:
        r = await client.get(base + "/api/version", timeout=10)
        return Response(r.content, status_code=r.status_code, media_type="application/json")
    except Exception:
        return JSONResponse({"error": "local ollama unavailable"}, status_code=502)
