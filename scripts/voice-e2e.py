#!/usr/bin/env python3
"""Voice end-to-end timing: synthesize phrases with local Piper, feed them to the
Jarvis pipeline as microphone audio (stt -> intent), and time each stage.
Never prints credentials. Usage: voice-e2e.py [--voice en_US-lessac-medium] [phrases...]
"""
from __future__ import annotations
import asyncio, importlib.util, json, socket, struct, sys, time, wave, io, os
from pathlib import Path

spec = importlib.util.spec_from_file_location("cfg", Path.home() / "src/voice-assistant/scripts/configure-ha.py")
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)

PHRASES = ["what is the time right now", "turn on the test light", "turn off the test light",
           "give me a quick tip for sleeping better"]


def wy_piper(text: str, voice: str | None) -> tuple[bytes, int]:
    """Synthesize via Wyoming Piper on 127.0.0.1:10200. Returns (pcm16 mono, rate)."""
    s = socket.create_connection(("127.0.0.1", 10200), timeout=30)
    data = {"text": text}
    if voice:
        data["voice"] = {"name": voice}
    payload = json.dumps(data).encode()
    s.sendall(json.dumps({"type": "synthesize", "data_length": len(payload)}).encode() + b"\n" + payload)
    f = s.makefile("rb"); pcm = bytearray(); rate = 22050
    while True:
        hdr = json.loads(f.readline())
        d = {}
        if hdr.get("data_length"):
            d = json.loads(f.read(hdr["data_length"]))
        d.update(hdr.get("data") or {})
        pl = f.read(hdr["payload_length"]) if hdr.get("payload_length") else b""
        if hdr["type"] == "audio-start":
            rate = d.get("rate", rate)
        elif hdr["type"] == "audio-chunk":
            pcm.extend(pl)
        elif hdr["type"] == "audio-stop":
            break
    s.close()
    return bytes(pcm), rate


def resample16k(pcm: bytes, rate: int) -> bytes:
    import array
    src = array.array("h"); src.frombytes(pcm)
    n = int(len(src) * 16000 / rate); out = array.array("h", [0]) * n
    for i in range(n):
        x = i * rate / 16000; j = int(x); fr = x - j
        a = src[j] if j < len(src) else 0; b = src[j + 1] if j + 1 < len(src) else a
        out[i] = int(a + (b - a) * fr)
    # 0.3 s lead + 0.8 s trailing silence so VAD ends the utterance
    sil = array.array("h", [0]) * 4800; tail = array.array("h", [0]) * 12800
    return (sil + out + tail).tobytes()


def ws_binary(ws, payload: bytes) -> None:
    mask = os.urandom(4); n = len(payload)
    head = bytes([0x82])
    head += bytes([0x80 | n]) if n < 126 else (bytes([0x80 | 126]) + struct.pack("!H", n) if n < 65536 else bytes([0x80 | 127]) + struct.pack("!Q", n))
    ws.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))


def run(ws, pipeline_id: str, pcm: bytes) -> dict:
    mid = ws.send({"type": "assist_pipeline/run", "start_stage": "stt", "end_stage": "intent",
                   "input": {"sample_rate": 16000}, "pipeline": pipeline_id, "timeout": 180})
    events, handler, t_send_done = [], None, None
    t0 = time.time()
    while True:
        msg = ws.recv(timeout=180)
        if msg.get("id") != mid:
            continue
        if msg.get("type") == "result":
            continue
        ev = msg["event"]; ev["_t"] = time.time(); events.append(ev)
        if ev["type"] == "run-start":
            handler = ev["data"]["runner_data"]["stt_binary_handler_id"]
            # stream at real-time pace (100 ms per 100 ms chunk), like a microphone
            for i in range(0, len(pcm), 3200):
                ws_binary(ws, bytes([handler]) + pcm[i:i + 3200]); time.sleep(0.1)
            ws_binary(ws, bytes([handler])); t_send_done = time.time()
        if ev["type"] in ("run-end", "error"):
            break
    def at(t):
        return next((e["_t"] for e in events if e["type"] == t), None)
    stt_end, i_end = at("stt-end"), at("intent-end")
    out = next((e["data"] for e in events if e["type"] == "intent-end"), {}) or {}
    speech = (((out.get("intent_output") or {}).get("response") or {}).get("speech") or {}).get("plain", {}).get("speech")
    text = next(((e["data"].get("stt_output") or {}).get("text") for e in events if e["type"] == "stt-end"), None)
    err = next((e["data"] for e in events if e["type"] == "error"), None)
    return {"heard": text, "reply": speech, "local": out.get("processed_locally"),
            "stt_s": round(stt_end - t_send_done, 2) if stt_end and t_send_done else None,
            "intent_s": round(i_end - stt_end, 2) if i_end and stt_end else None,
            "after_speech_s": round(i_end - t_send_done, 2) if i_end and t_send_done else None,
            "error": err}


def main() -> int:
    args = sys.argv[1:]; voice = None
    if args[:1] == ["--voice"]:
        voice = args[1]; args = args[2:]
    phrases = args or PHRASES
    u, p = mod.load_creds(); tok = mod.login(u, p); del p
    ws = mod.HassWS(mod.BASE, tok)
    try:
        pipes = ws.call({"type": "assist_pipeline/pipeline/list"})
        jarvis = next(x for x in pipes["pipelines"] if x["name"] == "Jarvis")
        print("pipeline stt:", jarvis.get("stt_engine"))
        for ph in phrases:
            pcm, rate = wy_piper(ph, voice)
            r = run(ws, jarvis["id"], resample16k(pcm, rate))
            print(json.dumps({"said": ph, **r}))
    finally:
        ws.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
