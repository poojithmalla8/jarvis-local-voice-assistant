import importlib.util, os, sys, tempfile, time, json
from pathlib import Path
T = Path(tempfile.mkdtemp()); (T / "data").mkdir()
os.environ["DATA_DIR"]=str(T/"data"); os.environ["LOG_DIR"]=str(T/"logs"); os.environ["GUEST_PIN_FILE"]=str(T/"guest_pin.env")
spec=importlib.util.spec_from_file_location("vg", sys.argv[1]); vg=importlib.util.module_from_spec(spec); spec.loader.exec_module(vg)
vg.SETTINGS.update(vg.load_settings()); vg.SETTINGS["wake_aliases"]=vg.DEFAULT_SETTINGS["wake_aliases"]
DUMMY="7391"  # dummy test PIN, not the real one
Path(os.environ["GUEST_PIN_FILE"]).write_text(f"GUEST_PIN={DUMMY}\nGUEST_PIN_TTL_MINUTES=240\n")
fails=0; n=0
def chk(cond, msg):
    global fails, n
    n+=1
    if not cond: fails+=1; print("FAIL", msg)
pin_cases = {
 "guest pin 7391": "7391", "Guest pin 7391.": "7391", "guest code 7391": "7391", "unlock voice 7391": "7391",
 "guest pin seven three nine one": "7391", "guest pin seventy three ninety one": "7391", "guest pin seven three ninety one": "7391",
 "Jarvis guest pin 7 3 9 1": "7391", "Guest pin 7-3-9-1": "7391", "Unlock voice 7, 3, 9, 1.": "7391",
 "Guess code 7391.": "7391", "Guest Pim 7-3-9-1": "7391", "SPIN 7391": "7391", "and knock voice 7, 3, 9, 1.": "7391",
 "guest pin zero zero seven one": "0071", "guest pin 0071": "0071", "Hey Jarvis, guest pin seventy three nine one": "7391",
 "guest pin seventy three nine one": "7391",
}
for t, want in pin_cases.items():
    a, d = vg.parse_guest_pin(t); chk(a and d == want, f"pin parse {t!r} -> {a} {d!r}")
for t in ["turn on my fan", "set fan speed to four", "what time is it", "set the bedroom lights to 50 percent",
          "turn on bedroom light one", "play music", "fan speed 3", "goodnight", "tell me a joke about 1234"]:
    a, d = vg.parse_guest_pin(t); chk(not a, f"false pin attempt {t!r} -> {d!r}")
for t in ["lock voice", "Lock voice.", "Jarvis lock voice", "end guest access", "End guest access.", "and guest access.",
          "Jarvis and guest access.", "lock guest access", "guest access off", "disable guest mode", "please lock voice now"]:
    chk(vg.is_guest_lock_phrase(t) == "end", f"lock phrase {t!r}")
for t in ["turn off the lights", "lock the door", "fan off", "guest pin 7391", "end the movie"]:
    chk(vg.is_guest_lock_phrase(t) is None, f"false lock phrase {t!r}")
sec_yes = ["activate away mode", "turn on away mode", "Jarvis I'm leaving", "i am leaving now", "deactivate away mode",
           "turn off the bedroom guard", "arm the bedroom guard", "disarm away guard", "is away mode on", "I'm home", "I'm back",
           "away mode status", "enable away guard"]
sec_no = ["turn on my fan", "turn off the bedroom light one", "set the tv light to warm white", "what time is it",
          "what is the bedroom temperature", "pause the tv", "goodnight", "movie mode", "good morning", "reduce fan speed",
          "increase fan speed", "alarm answer is 5", "solve the alarm 12", "what is the weather", "stop the alarm", "is the fan on"]
for t in sec_yes: chk(vg.is_security_command(t), f"security missed {t!r}")
for t in sec_no: chk(not vg.is_security_command(t), f"security false positive {t!r}")
# decisions
h = vg.GateHandler.__new__(vg.GateHandler)
vg.GUEST.disable()
def dec(t): return h.unverified_decision(t, {})[0]
chk(dec("turn on my fan") == "turn on my fan", "basic fan unverified")
chk(dec("activate away mode") == vg.SENTINEL, "away unverified rejected")
chk(dec("") == vg.SENTINEL, "empty unverified rejected")
chk(dec("guest pin 1 2 3 4") == vg.GUEST_BAD_SENTINEL, "wrong pin")
chk(not vg.GUEST.active(), "wrong pin does not enable")
chk(dec("guest pin seven three nine one") == vg.GUEST_ON_SENTINEL, "correct spoken pin")
chk(vg.GUEST.active(), "guest active after pin")
left = vg.GUEST.active_until() - time.time(); chk(239*60 < left <= 240*60, f"ttl {left}")
chk(dec("activate away mode") == "activate away mode", "away allowed in guest mode")
chk(dec("lock voice") == vg.GUEST_OFF_SENTINEL, "lock voice ends guest")
chk(not vg.GUEST.active(), "guest inactive after lock")
chk(dec("end guest access") == vg.GUEST_NONE_SENTINEL, "lock when inactive")
chk(dec("activate away mode") == vg.SENTINEL, "away rejected after relock")
# expiry
vg.GUEST.enable(240); st = vg.GUEST._read(); st["until"] = time.time() - 1; vg.GUEST._write(st)
chk(not vg.GUEST.active() and dec("disarm away mode") == vg.SENTINEL, "expired guest mode")
# lockout after 5 wrong
vg.GUEST.fails.clear()
for i in range(5): dec("guest pin 0000")
chk(dec("guest pin 7391") == vg.GUEST_BAD_SENTINEL and not vg.GUEST.active(), "lockout blocks even correct pin")
vg.GUEST.fails.clear()
# verified speaker path helper
r = h.guest_phrase("turn on the fan", {}); chk(r is None, "normal phrase not guest phrase")
# redaction
for t in ["Guest pin 7391", "guest pin seven three nine one", "Unlock voice 7, 3, 9, 1."]:
    red = vg.redact_pin(t); chk("7391" not in red and "7, 3" not in red, f"redact {t!r} -> {red!r}")
chk(vg.redact_pin("set fan speed to 3") == "set fan speed to 3", "redact leaves normal")
mode = oct(vg.GUEST_STATE_FILE.stat().st_mode & 0o777)
print(f"unit checks: {n}, failures: {fails}; guest state file mode {mode}")
