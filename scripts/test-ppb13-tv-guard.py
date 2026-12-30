"""PPB-13: TV voice guard + verified-aware Whisper hallucination drop (unit tests).

Loads the relevant pure functions straight out of voice-gate/app.py, so it runs
without torch / wyoming installed.
"""
import os, re, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = open(os.path.join(ROOT, "voice-gate", "app.py")).read()
fails = 0


def chk(name, cond):
    global fails
    print(("PASS " if cond else "FAIL ") + name)
    fails += not cond


def block(start_marker, end_marker):
    a = SRC.index(start_marker)
    b = SRC.index(end_marker, a)
    return SRC[a:b]


ns = {"re": re, "os": os, "time": __import__("time"), "asyncio": None, "ClientSession": None,
      "LOG": __import__("logging").getLogger("t"), "Any": object,
      "norm": lambda t: re.sub(r"[^a-z0-9 ]+", "", (t or "").lower()).strip()}
exec(block("# --- PPB-11", "\n\nclass StpStream:"), ns)
exec(block("# --- PPB-13: TV voice guard", "# ----------------------------------------------------------------- wyoming handler"), ns)
H = ns["is_hallucination_phrase"]
G = ns["tv_guard_blocks"]
TV = ns["TvState"]

# Hallucination drop: long stock phrases always dropped
for t in ["Thank you for watching!", "thanks for watching", "Okay, one last time.", "one last time.",
          "Subtitles by the Amara.org community", "The end.", "[Music]"]:
    chk("always hallucination: " + repr(t), H(t, verified=False) and H(t, verified=True))
# Short phrases: dropped only when unverified
for t in ["Thank you.", "Thanks.", "Bye.", "You", "So"]:
    chk("short dropped when unverified: " + repr(t), H(t, verified=False))
    chk("short kept when verified: " + repr(t), not H(t, verified=True))
chk("default (no flag) keeps old behaviour for short phrases", H("Thank you."))
for t in ["what is the temperature", "turn on fan", "thank you jarvis turn off the light"]:
    chk("not hallucination: " + repr(t), not H(t) and not H(t, verified=True))

# TV guard: (lock, accepted, score, tv_playing, guest_active)
chk("TV playing + unverified TV speech (0.08) -> blocked", G(True, False, 0.08, True, False))
chk("TV playing + unverified (-0.09) -> blocked", G(True, False, -0.09, True, False))
chk("TV playing + unverified but score 0.309 -> blocked (not verified)", G(True, False, 0.309, True, False))
chk("TV playing + verified 0.309 (genuine, Dec 23) -> allowed", not G(True, True, 0.309, True, False))
chk("TV playing + verified 0.483 -> allowed", not G(True, True, 0.483, True, False))
chk("TV playing + verified 0.272 (genuine multi-voice, Dec 23) -> allowed", not G(True, True, 0.272, True, False))
chk("TV off + unverified -> allowed (accepted-basic as before)", not G(True, False, 0.05, False, False))
chk("TV off + verified -> allowed", not G(True, True, 0.29, False, False))
chk("TV playing + guest mode active -> allowed", not G(True, False, 0.05, True, True))
chk("lock off -> guard inactive", not G(False, True, None, True, False))
chk("TV playing + follow-up unverified -> blocked", G(True, False, 0.065, True, False))

tv = TV()
tv.states = {"media_player.bedroom_bedroom": "playing", "media_player.bedroom_my_room_tv": "on"}
chk("apple tv playing -> playing", tv.playing()[0])
tv.states = {"media_player.bedroom_bedroom": "paused", "media_player.bedroom_my_room_tv": "on"}
chk("apple tv paused, tcl on -> not playing", not tv.playing()[0])
tv.states = {"media_player.bedroom_bedroom": "off", "media_player.bedroom_my_room_tv": "unavailable"}
chk("apple tv off -> not playing", not tv.playing()[0])
tv.states = {"media_player.bedroom_bedroom": "off", "media_player.bedroom_my_room_tv": "playing"}
chk("tcl tv playing -> playing", tv.playing()[0])
tv.states = {}
chk("unknown TV state -> not playing (fail open)", not tv.playing()[0])

chk("guard applied in process()", "tv_guard_blocks(lock, accepted, score, tv_playing, GUEST.active())" in SRC)
chk("tv poller started in main()", "TV.run_forever(token)" in SRC)
chk("verified flag passed to hallucination check", "is_hallucination_phrase(text, verified=speaker_verified)" in SRC)

print("FAILS", fails)
sys.exit(1 if fails else 0)
