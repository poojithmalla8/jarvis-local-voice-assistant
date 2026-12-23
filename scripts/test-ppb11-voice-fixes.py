import sys, re, os
sys.path.insert(0, os.path.join(os.getcwd(), "ai-brain/llm-router"))
import jarvis_enhancements as je
fails=0
def chk(name, cond):
    global fails
    print(("PASS " if cond else "FAIL ")+name); fails += (not cond)
for t in ["one last time.", "Okay, one last time.", "Hey Jarvis, one last time", "Thank you for watching!", "um", ""]:
    chk("unclear: "+repr(t), je.is_filler_or_unclear(t))
for t in ["what is the temperature", "turn on the fan", "one last time what is the weather", "set a timer for one minute"]:
    chk("clear: "+repr(t), not je.is_filler_or_unclear(t))
src=open("voice-gate/app.py").read()
start=src.index("# --- PPB-11"); end=src.index("\n\nclass StpStream:", start)
ns={"re":re,"norm":lambda t: re.sub(r"[^a-z0-9 ]+","",(t or "").lower()).strip()}
exec(src[start:end], ns)
H=ns["is_hallucination_phrase"]; C=ns["fan_cross_check"]; F=ns["is_confusable_fan_phrase"]
for t in ["Thank you for watching!","thanks for watching","Okay, one last time.","one last time.","Bye.","You","Subtitles by the Amara.org community"]:
    chk("hallucination: "+repr(t), H(t))
for t in ["what is the temperature","turn on fan","reduce fan speed","thank you jarvis turn off the light"]:
    chk("not hallucination: "+repr(t), not H(t))
for t in ["can you raise fan speed","reduce fan speed","turn on fan","fan on","lower the fan speed","increase fan speed"]:
    chk("confusable: "+repr(t), F(t))
for t in ["what time is it","turn on bedroom light one","fan speed 3"]:
    chk("not confusable: "+repr(t), not F(t))
chk("reduce vs raise -> whisper", C("can you raise fan speed","reduce fan speed")[0]=="reduce fan speed")
chk("Then I'm fine vs turn on fan -> whisper", C("turn on fan","Then I'm fine.")[0]=="Then I'm fine.")
chk("real turn on fan allowed", C("turn on fan","Turn on the fan.")[0]=="turn on fan")
chk("real raise allowed", C("can you raise fan speed","Can you raise the fan speed?")[0]=="can you raise fan speed")
chk("whisper silence hallucination -> drop", C("turn on fan","Thank you for watching!")[0]=="")
chk("whisper empty -> drop", C("raise fan speed","")[0]=="")
chk("same direction wording kept", C("increase fan speed","make the fan faster")[0]=="increase fan speed")
print("FAILS", fails)
sys.exit(1 if fails else 0)
