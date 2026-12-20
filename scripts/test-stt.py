#!/usr/bin/env python3
"""Send Piper-synthesized phrases straight to a Wyoming STT port and time it."""
import importlib.util, json, socket, sys, time
from pathlib import Path
spec = importlib.util.spec_from_file_location("v", Path(__file__).with_name("voice-e2e.py"))
v = importlib.util.module_from_spec(spec); spec.loader.exec_module(v)

def send(f, s, typ, data=None, payload=b""):
    d = json.dumps(data or {}).encode()
    hdr = {"type": typ, "data_length": len(d)}
    if payload: hdr["payload_length"] = len(payload)
    s.sendall(json.dumps(hdr).encode() + b"\n" + d + payload)

def stt(port, pcm):
    s = socket.create_connection(("127.0.0.1", port), timeout=60); f = s.makefile("rb")
    send(f, s, "transcribe", {"language": "en"})
    send(f, s, "audio-start", {"rate": 16000, "width": 2, "channels": 1})
    for i in range(0, len(pcm), 3200):
        send(f, s, "audio-chunk", {"rate": 16000, "width": 2, "channels": 1}, pcm[i:i+3200]); time.sleep(0.1 if PACE else 0)
    t = time.time(); send(f, s, "audio-stop")
    while True:
        h = json.loads(f.readline()); d = json.loads(f.read(h["data_length"])) if h.get("data_length") else {}
        d.update(h.get("data") or {})
        if h.get("payload_length"): f.read(h["payload_length"])
        if h["type"] == "transcript":
            s.close(); return d.get("text"), round(time.time() - t, 3)

PACE = "--realtime" in sys.argv; sys.argv = [a for a in sys.argv if a != "--realtime"]
port = int(sys.argv[1]); voice = None; args = sys.argv[2:]
if args[:1] == ["--voice"]: voice = args[1]; args = args[2:]
for ph in args:
    pcm, rate = v.wy_piper(ph, voice)
    print(json.dumps({"said": ph, "heard_s": stt(port, v.resample16k(pcm, rate))}))
