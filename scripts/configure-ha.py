#!/usr/bin/env python3
"""First-time Home Assistant setup: owner account, local integrations, Jarvis pipeline.

Reads the owner password from ~/pi-setup/homeassistant.txt.
Never prints passwords, tokens, or auth codes.
Idempotent: safe to re-run.
"""
from __future__ import annotations

import json
import os
import re
import socket
import ssl
import struct
import sys
import time
import urllib.error
import urllib.request
from base64 import b64encode
from hashlib import sha1
from pathlib import Path
from typing import Any

BASE = os.environ.get("HASS_URL", "http://127.0.0.1:8123").rstrip("/")
CLIENT_ID = "http://192.168.1.10:8123/"
CRED_FILE = Path(os.environ.get("HASS_CRED_FILE", os.path.expanduser("~/pi-setup/homeassistant.txt")))
MODEL = os.environ.get("OLLAMA_MODEL", "jarvis:latest")
ASSISTANT_NAME = os.environ.get("ASSISTANT_NAME", "Jarvis")
TIMEOUT = 60

# Cloud TTS that core_config onboarding auto-starts; remove it.
REMOVE_DOMAINS = {"google_translate"}


def log(msg: str) -> None:
    print(f"[configure-ha] {msg}", flush=True)


def load_creds() -> tuple[str, str]:
    if not CRED_FILE.is_file():
        sys.exit(f"missing credentials file: {CRED_FILE}")
    if (CRED_FILE.stat().st_mode & 0o077) != 0:
        CRED_FILE.chmod(0o600)
    user = "YOUR_HA_USERNAME"
    password = ""
    for line in CRED_FILE.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k.strip() == "username":
            user = v.strip()
        elif k.strip() == "password":
            password = v.strip()
    if not password:
        sys.exit("credentials file has no password= line")
    return user, password


def http(
    method: str,
    path: str,
    body: Any | None = None,
    token: str | None = None,
    form: dict[str, str] | None = None,
    timeout: int = TIMEOUT,
) -> tuple[int, Any]:
    data: bytes | None = None
    headers = {"User-Agent": "configure-ha/1.0"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if form is not None:
        from urllib.parse import urlencode

        data = urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            if not raw:
                return resp.status, {}
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError:
                return resp.status, raw.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raw = e.read()
        parsed: Any
        try:
            parsed = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            parsed = raw.decode("utf-8", "replace")
        return e.code, parsed


def wait_for_ha(seconds: int = 300) -> None:
    log(f"waiting for Home Assistant at {BASE}")
    deadline = time.time() + seconds
    last = ""
    while time.time() < deadline:
        try:
            code, body = http("GET", "/api/onboarding", timeout=5)
            if code == 200 and isinstance(body, list):
                log("Home Assistant is up")
                return
            last = f"status {code}"
        except Exception as exc:  # noqa: BLE001
            last = type(exc).__name__
        time.sleep(2)
    sys.exit(f"Home Assistant did not become ready ({last})")


def onboarded_steps() -> dict[str, bool]:
    code, body = http("GET", "/api/onboarding")
    if code != 200 or not isinstance(body, list):
        sys.exit(f"could not read onboarding status ({code})")
    return {item["step"]: bool(item.get("done")) for item in body}


def exchange_code(auth_code: str) -> str:
    code, body = http(
        "POST",
        "/auth/token",
        form={
            "grant_type": "authorization_code",
            "code": auth_code,
            "client_id": CLIENT_ID,
        },
    )
    if code != 200 or not isinstance(body, dict) or "access_token" not in body:
        sys.exit(f"token exchange failed ({code})")
    return body["access_token"]


def login(username: str, password: str) -> str:
    """Obtain an access token for an already-onboarded instance."""
    code, body = http("GET", "/auth/providers")
    # Fallback: create a login flow
    code, body = http(
        "POST",
        "/auth/login_flow",
        body={
            "client_id": CLIENT_ID,
            "handler": ["homeassistant", None],
            "redirect_uri": CLIENT_ID,
        },
    )
    if code != 200 or not isinstance(body, dict) or "flow_id" not in body:
        sys.exit(f"login flow failed ({code})")
    flow_id = body["flow_id"]
    code, body = http(
        "POST",
        f"/auth/login_flow/{flow_id}",
        body={"username": username, "password": password, "client_id": CLIENT_ID},
    )
    if code != 200 or not isinstance(body, dict) or "result" not in body:
        sys.exit(f"login rejected ({code})")
    return exchange_code(body["result"])


class HassWS:
    def __init__(self, url: str, token: str) -> None:
        from urllib.parse import urlparse

        u = urlparse(url)
        self._id = 0
        host = u.hostname or "127.0.0.1"
        port = u.port or (443 if u.scheme == "wss" else 80)
        is_ssl = u.scheme in {"https", "wss"}
        raw = socket.create_connection((host, port), timeout=60)
        if is_ssl:
            ctx = ssl.create_default_context()
            raw = ctx.wrap_socket(raw, server_hostname=host)
        self.sock = raw
        key = b64encode(os.urandom(16)).decode()
        path = "/api/websocket"
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "\r\n"
        )
        self.sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("websocket handshake closed")
            buf += chunk
        header, rest = buf.split(b"\r\n\r\n", 1)
        if b"101" not in header.split(b"\r\n", 1)[0]:
            raise RuntimeError("websocket handshake failed")
        self._pending = rest
        hello = self.recv()
        if hello.get("type") != "auth_required":
            raise RuntimeError("expected auth_required")
        self.send_raw({"type": "auth", "access_token": token})
        ok = self.recv()
        if ok.get("type") != "auth_ok":
            raise RuntimeError("websocket auth failed")

    def send_raw(self, obj: dict[str, Any]) -> None:
        payload = json.dumps(obj).encode()
        frame = _ws_frame(payload)
        self.sock.sendall(frame)

    def send(self, obj: dict[str, Any]) -> int:
        self._id += 1
        obj = dict(obj)
        obj["id"] = self._id
        self.send_raw(obj)
        return self._id

    def recv(self, timeout: float = 120) -> dict[str, Any]:
        self.sock.settimeout(timeout)
        while True:
            while True:
                msg, self._pending = _ws_unframe(self._pending)
                if msg is None:
                    break
                if msg:
                    return json.loads(msg)
            chunk = self.sock.recv(65536)
            if not chunk:
                raise RuntimeError("websocket closed")
            self._pending += chunk

    def call(self, obj: dict[str, Any], timeout: float = 120, collect_events: bool = False) -> dict[str, Any]:
        mid = self.send(obj)
        deadline = time.time() + timeout
        events: list[Any] = []
        result_holder: Any = None
        got_result = False
        while time.time() < deadline:
            msg = self.recv(timeout=max(1, deadline - time.time()))
            if msg.get("id") != mid:
                continue
            typ = msg.get("type")
            if typ == "result":
                if not msg.get("success"):
                    err = msg.get("error") or {}
                    raise RuntimeError(f"ws {obj.get('type')} failed: {err.get('code')} {err.get('message')}")
                result_holder = msg.get("result")
                got_result = True
                if not collect_events:
                    return result_holder if isinstance(result_holder, dict) or result_holder is not None else {}
                # subscribe-style commands (assist_pipeline/run) send result first, then events
                continue
            if typ == "event":
                ev = msg.get("event")
                events.append(ev)
                typ_ev = ev.get("type") if isinstance(ev, dict) else None
                if typ_ev in {"run-end", "error"} and (got_result or collect_events):
                    return {"result": result_holder, "events": events}
        if collect_events and events:
            return {"result": result_holder, "events": events}
        if got_result:
            return result_holder if isinstance(result_holder, dict) or result_holder is not None else {}
        raise TimeoutError(f"ws {obj.get('type')} timed out")

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def _ws_frame(payload: bytes) -> bytes:
    # masked client frame, opcode text
    mask = os.urandom(4)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    n = len(payload)
    if n < 126:
        header = bytes([0x81, 0x80 | n])
    elif n < 65536:
        header = bytes([0x81, 0x80 | 126]) + struct.pack("!H", n)
    else:
        header = bytes([0x81, 0x80 | 127]) + struct.pack("!Q", n)
    return header + mask + masked


def _ws_unframe(buf: bytes) -> tuple[bytes | None, bytes]:
    if len(buf) < 2:
        return None, buf
    b1, b2 = buf[0], buf[1]
    opcode = b1 & 0x0F
    masked = b2 & 0x80
    n = b2 & 0x7F
    i = 2
    if n == 126:
        if len(buf) < 4:
            return None, buf
        n = struct.unpack("!H", buf[2:4])[0]
        i = 4
    elif n == 127:
        if len(buf) < 10:
            return None, buf
        n = struct.unpack("!Q", buf[2:10])[0]
        i = 10
    if masked:
        if len(buf) < i + 4:
            return None, buf
        mask = buf[i : i + 4]
        i += 4
    if len(buf) < i + n:
        return None, buf
    data = buf[i : i + n]
    rest = buf[i + n :]
    if masked:
        data = bytes(b ^ mask[j % 4] for j, b in enumerate(data))
    if opcode in (0x8, 0x9, 0xA):  # close/ping/pong
        return b"", rest
    return data, rest


def walk_flow(token: str, handler: str, answers: list[dict[str, Any]], kind: str = "entry") -> dict[str, Any]:
    """Drive a config entry or subentry flow, answering each form from answers in order."""
    if kind == "entry":
        start_path = "/api/config/config_entries/flow"
        start_body: Any = {"handler": handler, "show_advanced_options": False}
        cont = lambda fid: f"/api/config/config_entries/flow/{fid}"
    else:
        start_path = "/api/config/config_entries/subentries/flow"
        start_body = {"handler": handler}
        cont = lambda fid: f"/api/config/config_entries/subentries/flow/{fid}"

    code, body = http("POST", start_path, body=start_body, token=token)
    if code != 200 or not isinstance(body, dict):
        sys.exit(f"{handler} flow start failed ({code})")
    step = 0
    # Handle progress / form / create_entry / abort
    for _ in range(20):
        typ = body.get("type")
        if typ == "create_entry" or typ == "abort" and body.get("reason") in {
            "already_configured",
            "already_in_progress",
        }:
            return body
        if typ == "abort":
            log(f"{handler} flow aborted: {body.get('reason')}")
            return body
        if typ == "form":
            payload = answers[step] if step < len(answers) else {}
            step += 1
            fid = body["flow_id"]
            code, body = http("POST", cont(fid), body=payload, token=token, timeout=180)
            if code != 200 or not isinstance(body, dict):
                # print schema field names only, never values
                fields = [x.get("name") for x in (body if isinstance(body, dict) else {}).get("data_schema") or []]
                log(f"{handler} form submit status={code} fields={fields}")
                sys.exit(f"{handler} flow form failed ({code})")
            continue
        if typ == "progress" or typ == "progress_wait":
            fid = body["flow_id"]
            time.sleep(2)
            code, body = http("POST", cont(fid), body={}, token=token, timeout=180)
            if code != 200 or not isinstance(body, dict):
                sys.exit(f"{handler} progress poll failed ({code})")
            continue
        log(f"{handler} unexpected flow type: {typ}")
        return body
    sys.exit(f"{handler} flow did not finish")


def list_entries(token: str) -> list[dict[str, Any]]:
    code, body = http("GET", "/api/config/config_entries/entry", token=token)
    if code != 200 or not isinstance(body, list):
        sys.exit(f"could not list config entries ({code})")
    return body


def delete_entry(token: str, entry_id: str) -> None:
    code, _ = http("DELETE", f"/api/config/config_entries/entry/{entry_id}", token=token)
    log(f"deleted config entry {entry_id[:8]}… status={code}")


def already_has(entries: list[dict[str, Any]], domain: str, **match: Any) -> dict[str, Any] | None:
    for e in entries:
        if e.get("domain") != domain:
            continue
        data = e.get("data") or {}
        if all(str(data.get(k)) == str(v) or data.get(k) == v for k, v in match.items()):
            return e
        # wyoming stores host/port
        if not match:
            return e
    return None


def wyoming_exists(entries: list[dict[str, Any]], port: int) -> bool:
    for e in entries:
        if e.get("domain") != "wyoming":
            continue
        data = e.get("data") or {}
        if int(data.get("port") or 0) == port:
            return True
    return False


def main() -> int:
    username, password = load_creds()
    wait_for_ha()
    steps = onboarded_steps()
    token: str | None = None

    if not steps.get("user"):
        log("creating owner account")
        code, body = http(
            "POST",
            "/api/onboarding/users",
            body={
                "client_id": CLIENT_ID,
                "name": "Poojith",
                "username": username,
                "password": password,
                "language": "en",
            },
        )
        if code != 200 or not isinstance(body, dict) or "auth_code" not in body:
            sys.exit(f"onboarding user step failed ({code})")
        token = exchange_code(body["auth_code"])
        log("owner account created")
    else:
        log("owner account already exists, logging in")
        token = login(username, password)
        log("logged in")

    # Forget password now that we have a token
    del password
    del username

    steps = onboarded_steps()
    if not steps.get("core_config"):
        code, _ = http("POST", "/api/onboarding/core_config", body={}, token=token)
        log(f"core_config step status={code}")
        time.sleep(2)
    if not steps.get("analytics"):
        # Completing this step does not opt in; sharing stays off by default.
        code, _ = http("POST", "/api/onboarding/analytics", body={}, token=token)
        log(f"analytics step (opted out) status={code}")
    if not steps.get("integration"):
        code, body = http(
            "POST",
            "/api/onboarding/integration",
            body={"client_id": CLIENT_ID, "redirect_uri": CLIENT_ID},
            token=token,
        )
        log(f"integration onboarding step status={code}")

    # Explicitly disable all analytics categories over the websocket
    ws = HassWS(BASE, token)
    try:
        try:
            ws.call(
                {
                    "type": "analytics",
                    "base": False,
                    "diagnostics": False,
                    "usage": False,
                    "statistics": False,
                }
            )
            log("analytics preferences set to off")
        except Exception as exc:  # noqa: BLE001
            log(f"analytics preference call skipped: {exc}")

        entries = list_entries(token)
        for e in list(entries):
            if e.get("domain") in REMOVE_DOMAINS or e.get("domain") == "cloud":
                log(f"removing cloud integration: {e.get('domain')}")
                delete_entry(token, e["entry_id"])
        entries = list_entries(token)

        # Wyoming: whisper 10300, piper 10200, openwakeword 10400
        for port, label in ((10300, "whisper"), (10200, "piper"), (10400, "openwakeword")):
            if wyoming_exists(entries, port):
                log(f"wyoming {label} already configured on {port}")
                continue
            log(f"adding wyoming {label} at 127.0.0.1:{port}")
            result = walk_flow(token, "wyoming", [{"host": "127.0.0.1", "port": port}])
            typ = result.get("type")
            log(f"wyoming {label} flow -> {typ} {result.get('title') or result.get('reason') or ''}")
            time.sleep(1)
        entries = list_entries(token)

        ollama_entry = next((e for e in entries if e.get("domain") == "ollama"), None)
        if not ollama_entry:
            log("adding Ollama integration")
            result = walk_flow(token, "ollama", [{"url": "http://127.0.0.1:11434"}])
            typ = result.get("type")
            log(f"ollama flow -> {typ}")
            time.sleep(2)
            entries = list_entries(token)
            ollama_entry = next((e for e in entries if e.get("domain") == "ollama"), None)
        else:
            log("Ollama integration already present")

        if not ollama_entry:
            sys.exit("Ollama config entry was not created")

        # Conversation subentry (model + HA control)
        subentries = ollama_entry.get("subentries") or ollama_entry.get("disabled_by")  # placeholder
        # The REST list may include subentries under a different key; use WS
        entries_ws = ws.call({"type": "config_entries/get", "entry_id": ollama_entry["entry_id"]}) if False else None

        has_convo = False
        # config entries list in recent HA includes "pref_disable_new_entities" etc.
        # Fetch via WS config_entries/get or inspect states later.
        code, detailed = http(
            "GET",
            f"/api/config/config_entries/entry/{ollama_entry['entry_id']}",
            token=token,
        )
        sub = []
        if isinstance(detailed, dict):
            sub = detailed.get("subentries") or detailed.get("subentry") or []
        # Some versions only show subentries on the list payload
        if not sub:
            # look at list item
            for key in ("subentries", "subentry_ids"):
                if ollama_entry.get(key):
                    sub = ollama_entry[key]
                    break
        if isinstance(sub, dict):
            sub = list(sub.values())
        for item in sub or []:
            if isinstance(item, dict) and item.get("subentry_type") == "conversation":
                has_convo = True
            if isinstance(item, str) and item:
                has_convo = True  # ids only; assume present, we'll still try and accept abort

        if not has_convo:
            log(f"adding Ollama conversation agent '{ASSISTANT_NAME}' with model {MODEL}")
            result = walk_flow(
                token,
                [ollama_entry["entry_id"], "conversation"],
                [
                    {
                        "name": ASSISTANT_NAME,
                        "model": MODEL,
                        "llm_hass_api": ["assist"],
                        "num_ctx": 2048,
                        "max_history": 4,
                        "keep_alive": -1,
                        "think": False,
                    }
                ],
                kind="subentry",
            )
            typ = result.get("type")
            log(f"ollama conversation subentry -> {typ} {result.get('title') or result.get('reason') or ''}")
            time.sleep(3)
        else:
            log("Ollama conversation subentry already present")

        # Wait for entities
        conversation_engine = None
        stt_engine = None
        tts_engine = None
        tts_voice = None
        tts_language = None
        wake_entity = None
        wake_id = "hey_jarvis"
        for attempt in range(30):
            states = ws.call({"type": "get_states"})
            # get_states returns a list
            entities = states if isinstance(states, list) else (states.get("result") if isinstance(states, dict) else [])
            if not isinstance(entities, list):
                entities = []
            for st in entities:
                eid = st.get("entity_id", "")
                if eid.startswith("conversation.") and "home_assistant" not in eid:
                    conversation_engine = eid
                if eid.startswith("stt."):
                    stt_engine = eid
                if eid.startswith("tts.") and "google" not in eid:
                    tts_engine = eid
                    attrs = st.get("attributes") or {}
                    voices = attrs.get("voices") or attrs.get("supported_voices") or []
                    # voices may be list of dicts or strings
                    if voices and not tts_voice:
                        v0 = voices[0]
                        if isinstance(v0, dict):
                            tts_voice = v0.get("voice_id") or v0.get("id") or v0.get("name")
                        else:
                            tts_voice = str(v0)
                    tts_language = attrs.get("language") or (attrs.get("supported_languages") or ["en_US"])[0]
                if eid.startswith("wake_word."):
                    wake_entity = eid
                    attrs = st.get("attributes") or {}
                    wws = attrs.get("wake_words") or attrs.get("available_wake_words") or []
                    for w in wws:
                        wid = w.get("id") if isinstance(w, dict) else str(w)
                        if "jarvis" in str(wid).lower():
                            wake_id = wid
                            break
            if conversation_engine and stt_engine and tts_engine:
                break
            time.sleep(2)

        log(
            "engines: "
            f"conversation={conversation_engine} stt={stt_engine} "
            f"tts={tts_engine} wake={wake_entity}"
        )
        if not (conversation_engine and stt_engine and tts_engine):
            sys.exit("required Assist engines did not appear")

        if not tts_voice:
            tts_voice = "en_US-lessac-medium"
        if not tts_language:
            tts_language = "en_US"

        pipelines = ws.call({"type": "assist_pipeline/pipeline/list"})
        # result: {pipelines: [...], preferred_pipeline: ...}
        if isinstance(pipelines, dict) and "pipelines" not in pipelines and "result" in pipelines:
            pipelines = pipelines["result"]
        existing = (pipelines or {}).get("pipelines") or []
        preferred = (pipelines or {}).get("preferred_pipeline")
        jarvis = next((p for p in existing if p.get("name") == ASSISTANT_NAME), None)
        params = {
            "name": ASSISTANT_NAME,
            "language": "en",
            "conversation_engine": conversation_engine,
            "conversation_language": "*",
            "prefer_local_intents": True,
            "stt_engine": stt_engine,
            "stt_language": "en",
            "tts_engine": tts_engine,
            "tts_language": tts_language,
            "tts_voice": tts_voice,
            "wake_word_entity": wake_entity,
            "wake_word_id": wake_id if wake_entity else None,
        }
        if jarvis:
            log(f"updating existing '{ASSISTANT_NAME}' pipeline")
            ws.call({"type": "assist_pipeline/pipeline/update", "pipeline_id": jarvis["id"], **params})
            pipeline_id = jarvis["id"]
        else:
            log(f"creating '{ASSISTANT_NAME}' pipeline")
            created = ws.call({"type": "assist_pipeline/pipeline/create", **params})
            pipeline_id = created.get("id") if isinstance(created, dict) else None
            if not pipeline_id:
                # list again
                pipelines = ws.call({"type": "assist_pipeline/pipeline/list"})
                existing = (pipelines or {}).get("pipelines") or []
                jarvis = next((p for p in existing if p.get("name") == ASSISTANT_NAME), None)
                pipeline_id = jarvis["id"] if jarvis else None
        if not pipeline_id:
            sys.exit("failed to create Assist pipeline")
        ws.call({"type": "assist_pipeline/pipeline/set_preferred", "pipeline_id": pipeline_id})
        log(f"preferred pipeline is {ASSISTANT_NAME}")

        # --- tests (print answers, never tokens) ---
        def run_intent(text: str, timeout: float = 180) -> dict[str, Any]:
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
            for ev in events or []:
                typ = ev.get("type")
                data = ev.get("data") or {}
                if typ == "intent-end":
                    processed_locally = data.get("processed_locally")
                    out = data.get("intent_output") or {}
                    speech = (
                        ((out.get("response") or {}).get("speech") or {}).get("plain") or {}
                    ).get("speech") or speech
                    # alternate shapes
                    if not speech:
                        speech = str(out)[:500]
                if typ == "intent-start":
                    engine = data.get("engine")
                if typ == "error":
                    error = data.get("message") or data.get("code")
            return {
                "seconds": round(elapsed, 2),
                "speech": speech,
                "processed_locally": processed_locally,
                "engine": engine,
                "error": error,
            }

        time_test = run_intent("what time is it", timeout=60)
        log(
            f"TEST time: local={time_test['processed_locally']} "
            f"{time_test['seconds']}s engine={time_test['engine']} "
            f"reply={time_test['speech']!r} error={time_test['error']}"
        )

        # free-form through Ollama (may be slow on CPU, first call includes load)
        free_test = run_intent(
            "In one short sentence, what is the capital of France?",
            timeout=180,
        )
        log(
            f"TEST ollama: local={free_test['processed_locally']} "
            f"{free_test['seconds']}s engine={free_test['engine']} "
            f"reply={free_test['speech']!r} error={free_test['error']}"
        )
    finally:
        ws.close()

    log("done")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
