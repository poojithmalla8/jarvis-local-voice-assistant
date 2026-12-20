#!/usr/bin/env python3
"""Self-test of the voice lock using two synthetic Piper voices.
Enrolls a TEMPORARY voiceprint from voice A, checks that A is accepted and B is
rejected end to end, then restores the previous state (lock off, no voiceprint
unless one existed). Never prints credentials."""
import base64, importlib.util, json, shutil, subprocess, time, urllib.request
from pathlib import Path
H = Path.home()
spec = importlib.util.spec_from_file_location("v", H / "src/voice-assistant/scripts/voice-e2e.py")
v = importlib.util.module_from_spec(spec); spec.loader.exec_module(v)
creds = dict(l.split("=", 1) for l in (H / "pi-setup/voice-enroll.txt").read_text().splitlines() if "=" in l and not l.startswith("#"))
AUTH = "Basic " + base64.b64encode(f"{creds['ENROLL_USER']}:{creds['ENROLL_PASSWORD']}".encode()).decode()
BASE = "http://127.0.0.1:10311/enroll/"
DATA = Path("/mnt/ssd/voice-assistant/voice-gate")

def req(path, body=None, js=True):
    data = json.dumps(body).encode() if js and body is not None else body
    r = urllib.request.Request(BASE + path, data=data, method="POST" if body is not None else "GET",
                               headers={"Authorization": AUTH, "Content-Type": "application/json" if js else "application/octet-stream"})
    return json.loads(urllib.request.urlopen(r, timeout=60).read())

A, B, C = "en_US-lessac-medium", "en_US-ryan-medium", "en_GB-alan-medium"
backup = DATA / "selftest-backup"; backup.mkdir(exist_ok=True)
for f in ("voiceprint.npy", "voiceprint_samples.npy", "settings.json"):
    if (DATA / f).exists(): shutil.copy2(DATA / f, backup / f)
try:
    req("api/enroll-reset", {})
    enroll = ["Hey Jarvis, what time is it?", "Add milk, eggs, and bread to my shopping list.",
              "What's the weather going to be like tomorrow morning?", "Set a timer for ten minutes.",
              "Remind me to call my mother on Sunday evening.", "Play some relaxing music in the bedroom.",
              "My voice is my password, please verify me.", "The quick brown fox jumps over the lazy dog."]
    for ph in enroll:
        pcm, rate = v.wy_piper(ph, A); req("api/enroll-sample", v.resample16k(pcm, rate), js=False)
    fin = req("api/enroll-finish", {"enable_lock": True})
    print("enrolled:", {k: fin.get(k) for k in ("samples", "self_scores_min", "self_scores_mean", "threshold", "lock_enabled")})
    subprocess.run(["curl", "-s", "-XPOST", "http://127.0.0.1:10312/reload"], capture_output=True)
    for voice in (A, B, C):
        pcm, rate = v.wy_piper("turn on the test light", voice)
        t = time.time(); r = req("api/test", v.resample16k(pcm, rate), js=False)
        print("direct score", voice, r)
    # end to end through HA
    u, p = v.mod.load_creds(); tok = v.mod.login(u, p); del p
    ws = v.mod.HassWS(v.mod.BASE, tok)
    j = next(x for x in ws.call({"type": "assist_pipeline/pipeline/list"})["pipelines"] if x["name"] == "Jarvis")
    for voice, phrase in ((A, "turn off the test light"), (B, "turn on the test light"),
                          (C, "give me a quick tip for sleeping better"), (A, "what time is it")):
        pcm, rate = v.wy_piper(phrase, voice)
        print("e2e", voice, json.dumps(v.run(ws, j["id"], v.resample16k(pcm, rate))))
    ws.close()
finally:
    # restore previous state
    for f in ("voiceprint.npy", "voiceprint_samples.npy"):
        (DATA / f).unlink(missing_ok=True)
        if (backup / f).exists(): shutil.copy2(backup / f, DATA / f)
    if (backup / "settings.json").exists(): shutil.copy2(backup / "settings.json", DATA / "settings.json")
    shutil.rmtree(backup)
    subprocess.run(["curl", "-s", "-XPOST", "http://127.0.0.1:10312/reload"], capture_output=True)
    print("restored:", urllib.request.urlopen("http://127.0.0.1:10312/status").read().decode())
