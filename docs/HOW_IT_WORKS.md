# How Jarvis works (plain-English guide)

This page explains every part of Jarvis as if you have never seen it before.
Read it top to bottom once, and the diagrams in
[ARCHITECTURE_AND_DIAGRAMS.md](ARCHITECTURE_AND_DIAGRAMS.md) will make complete sense.

![Voice request flow](diagrams/03_voice_request_flow.png)

---

## 1. The big picture

Think of Jarvis like a restaurant:

1. **The Echo Show** is the waiter. It hears you and brings back the answer.
2. **voice-gate** is the doorman. It checks it is really *you* talking.
3. **Speech-to-text** is the note-taker. It writes down what you said.
4. **Home Assistant** is the manager. It decides what to do and tells the lights/TV.
5. **Ollama** is the librarian. Only asked when the manager doesn't know the command.
6. **Piper** is the voice actor. It reads the answer out loud.

Everything happens on the Beelink mini PC in your home.

## 2. Wake word: "Jarvis"

The Echo Show 5 runs **TECHO5**, free community firmware that replaces Amazon's
software. It listens all the time, but only for the wake word **"Jarvis"**
(wake word model *hey_jarvis* / *Jarvis*). Nothing is sent anywhere until the
wake word is heard.

When it hears "Jarvis", the Echo:
- shows the listening animation on its screen,
- streams the microphone audio to Home Assistant over the **ESPHome API**,
- stops recording when you stop talking (a short pause), or at the listening limit.

**Follow-up listening:** the Echo can reopen the microphone after a reply to
catch a follow-up question. This was set to **0 follow-ups**, because the TV or
room chatter was being picked up as commands. So after every reply the mic
closes, and you say "Jarvis" again for the next command.

## 3. voice-gate: the doorman

Home Assistant's **Jarvis** assist pipeline uses `stt.voice_gate` as its
speech-to-text engine. voice-gate is a small Python service
(`voice-gate/app.py`) that sits *in front of* the real speech-to-text engines.

For every request it:

1. Collects the audio (16 kHz mono).
2. **Voice lock:** computes a "voiceprint" of the speaker with a speaker
   recognition model (ECAPA-TDNN from SpeechBrain) and compares it with your
   enrolled voiceprint. The comparison gives a score from -1 to 1.
   - Score **at or above the threshold (0.35)** → accepted.
   - Score **below 0.35** → the speaker is *not verified*. Since 2026-12-20 the
     words are still transcribed, and then:
     - a **guest PIN** phrase ("guest pin 1234") is checked against the private
       4-digit PIN; if it matches, guest mode starts for 4 hours;
     - "lock voice" / "end guest access" ends guest mode;
     - during guest mode every command is allowed;
     - **Away Mode / Bedroom Guard** commands are rejected: voice-gate returns
       `voice authentication rejected`, and Home Assistant answers with an
       **empty** reply, so nothing is spoken and no device is touched;
     - every other (basic) command is passed on normally.
   - If the TV or another person talks over you, *multi-voice mode* looks at
     short pieces of the audio and keeps only the pieces that sound like you.
3. **Fast path:** sends the audio to **Speech-to-Phrase**. If it recognizes a
   known command, that text is returned in about 0.3-0.5 seconds.
4. **Fallback:** if Speech-to-Phrase does not recognize it, voice-gate uses
   **faster-whisper**, which can transcribe any sentence. It also removes a
   misheard wake word at the start (for example "Jaffis,").
5. Writes the request to the **interaction log**.

See [diagram 4](diagrams/04_voice_lock_flow.png).

## 4. Speech-to-text: turning sound into words

| Engine | Good at | Speed | Weakness |
|---|---|---|---|
| **Speech-to-Phrase** | The commands you use every day | ~0.3-0.5 s | Only understands phrases built from known commands |
| **faster-whisper** (`small-int8`, English) | Any sentence, questions, chat | ~1-3 s | Slower |

Speech-to-Phrase learns its list of phrases from Home Assistant (exposed
entities) plus the extra phrases in `speech-to-phrase/custom/en/`.

## 5. Home Assistant: understanding and acting

Home Assistant receives the text and tries to match it against its list of
**intents** (commands). This matching takes **less than 5 milliseconds**.

- The phrases live in `homeassistant/custom_sentences/en/`:
  - `devices.yaml` - lights, brightness, colors, TV, Apple TV, media, routines
  - `jarvis_dashboard.yaml` - steps, sleep, calories, to-dos, alarm puzzle
  - `time.yaml` - extra "what time is it" phrasings
  - `jarvis.yaml` - "that was wrong" and the silent rejection reply
  - `auto_learned.yaml` - phrases learned by the nightly self-correction
- What each intent *does* lives in `homeassistant/packages/`:
  - `jarvis_devices.yaml` - turns lights on/off, sets brightness/color, TV, routines
  - `jarvis_dashboard.yaml` - dashboard helpers, health data, puzzle alarm

Example: "Jarvis, set bedroom light 1 to 50 percent" matches the intent
`JarvisBedroom1Brightness` with `pct = 50`. The intent script calls
`light.turn_on` with `brightness_pct: 50` and replies
"Bedroom light 1 at 50 percent."

> **Heads-up:** the Home Assistant entity IDs of the two bedroom bulbs are
> swapped compared with their names. *Bedroom light 1* is
> `light.bedroom_bedroom_light_2` and *Bedroom light 2* is
> `light.bedroom_bedroom_light_1`. The intent scripts already account for this.

### When nothing matches: the local AI model

If no intent matches, Home Assistant sends the text to the local AI model
**`jarvis`** (based on `qwen2.5:1.5b`) running in **Ollama** on the CPU.
This is the slow path (many seconds), so the goal is that all everyday commands
are handled by local intents and never reach the AI model.

## 6. Piper: the J.A.R.V.I.S. voice

The reply text goes to **Piper**, a local text-to-speech engine, using the
voice `en_GB-jarvis-high` (about 1.4 s to generate). A faster
`en_GB-jarvis-medium` voice is also installed (about 0.75 s) if you want
snappier replies. The audio is played on the Echo Show speaker.

## 7. The interaction log

voice-gate keeps a local log of every request in
`/mnt/ssd/voice-assistant/logs`:

- `jsonl/YYYY-MM-DD.jsonl` - one line per request: transcript, which
  speech-to-text engine, voice score, local intent or AI model, reply, timings
- `audio/YYYY-MM-DD/<id>.wav` - the recorded audio
- `flags.jsonl` - requests marked as problems
- `scores.log` - voice-match scores

Requests are **auto-flagged** when: the voice was rejected, the score was close
to the threshold, the reply was a "sorry", the transcript was empty, it took
more than 5 seconds, or the same request was repeated within 30 seconds.

You can flag a mistake yourself by saying **"Jarvis, that was wrong"**.

Retention: normal entries 30 days (down to 20 if logs exceed 2 GB),
flagged entries 90 days until marked resolved.

## 8. Nightly self-correction

Every night at **3:00 AM Pacific**, `jarvis-selfcorrect.timer` runs
`scripts/jarvis-selfcorrect.py`. It only makes **safe, small** changes:

1. **Learned phrasings:** if a phrase failed twice and each time you repeated
   yourself within 30 seconds with a phrase that worked, the failed phrase is
   added as a new sentence for that command.
2. **Wake-word aliases:** misheard versions of "Jarvis" seen twice are added to
   the list that gets stripped from the start of a sentence.
3. **Voice threshold:** small adjustments (at most 0.03 per night, always
   between 0.30 and 0.60).

Everything else is written to `suggestions.md` for a person to look at.
Every change is backed up first and written to `changelog.md`.
Undo with `scripts/jarvis-selfcorrect-revert.sh`.

See [diagram 5](diagrams/05_self_correction_flow.png).

## 9. The Echo Show screen

A small Go add-on, `echo-show/jarvis-ui/`, draws the Jarvis screen on the Echo
Show: time-of-day backgrounds, weather, to-dos, steps/calories, and animations
for listening, thinking, replying and errors.

## 10. How long does it take?

| Step | Typical time |
|---|---|
| Wake word detection | ~0.3 s |
| Speaking your command | as long as you talk |
| Voice check | ~0.2-0.6 s |
| Speech-to-text | 0.3-0.5 s (Speech-to-Phrase) or 1-3 s (Whisper) |
| Intent matching | < 5 ms |
| Doing the action | < 0.5 s |
| Voice reply (Piper) | ~0.75-1.4 s |

Everyday local commands: **about 3-5 seconds** from the end of your sentence to
the end of the reply. Questions that fall through to the AI model take longer.

## 11. Away Mode bedroom guard

`jarvis-away-guard.service` (folder `away-guard/`) is a separate small program on the
Beelink. It listens to Home Assistant for changes to `input_boolean.jarvis_away_mode`.

```text
"activate away mode" -> input_boolean.jarvis_away_mode = on
        |
   wait 60 s (exit grace; cancelled if turned off)
        |
   every ~2 s: snapshot from Echo Show camera via Home Assistant (local)
        |
   YOLOv8n person detector on the CPU (~60 ms per frame)
        |
   person in 2 frames in a row?
        | yes (and not within the 120 s cooldown)
        +--> snapshot .jpg + ~18 s .mp4 event clip (with ~4 s pre-roll)
        +--> copy both to Nextcloud Bedroom-Alerts/ and rescan
        +--> iPhone push via notify.mobile_app_<your_iphone>
        +--> optional T-Mobile email-to-SMS (sms.env)
        +--> update input_text.jarvis_away_last_alert

"deactivate away mode" -> monitoring stops immediately
```

Nothing is recorded continuously: clips are only created for a confirmed person
event while Away Mode is on. Files older than 15 days are deleted automatically
from the Beelink and from Nextcloud. All processing stays on the Beelink.
