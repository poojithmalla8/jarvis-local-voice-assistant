# Safe local self-learning

`scripts/jarvis-selfcorrect.py` runs every night at 03:00 America/Los_Angeles
(`jarvis-selfcorrect.timer`) and can be run on demand. Everything stays on the
Beelink: it reads the local interaction log (`/mnt/ssd/voice-assistant/logs/jsonl`),
asks Home Assistant's own sentence matcher which intent a phrase maps to (a debug
query that runs no actions), and never contacts any cloud service.

## Layer 1: speech and intent aliases

A command counts as failed when it went to the LLM, came back "not understood",
errored, or you said "that was wrong". For each failed command the job looks for
the safe local intent you meant, using:

- known speech-to-text mix-ups for numbered lights (`bedroom light too/to` -> `two`,
  `bedroom light once/won` -> `one`), confirmed by a similar successful retry when
  there was one;
- a retry within 2 minutes that worked and differs only by harmless edits;
- harmless edits of the failed phrase itself (a leading "okay", a leftover wake
  word such as "java is", trailing "please").

The alias is the exact phrase you said, so it only ever triggers that one intent.
Aliases go into two dedicated files, never into `devices.yaml`:

- `homeassistant/custom_sentences/en/learned_aliases.yaml`
- `speech-to-phrase/custom/en/learned_aliases.yaml`

## Layer 2: local LLM (jarvis:latest) few-shot notes

Verified safe corrections (heard -> meant) are kept, at most 20, in
`/mnt/ssd/voice-assistant/selfcorrect/learned_llm_context.txt`. When new ones
appear, the job rebuilds the Modelfile from the saved base
(`selfcorrect/Modelfile.jarvis.base`, `FROM qwen2.5:1.5b`) and adds the notes to
the chat TEMPLATE. Home Assistant sends its own system prompt, which replaces a
Modelfile `SYSTEM` line, so the template is the reliable place. The candidate is
built as `jarvis-candidate`, tested, and only then promoted to `jarvis:latest`;
the previous model is kept as `jarvis:before-learning`.

This is prompt/few-shot adaptation, not weight fine-tuning. LoRA training is not
practical on the CPU-only i5 Beelink, and almost all real Jarvis mistakes are
speech-recognition or phrasing misses, which Layer 1 fixes directly with no
added latency.

## Security and privacy guardrails

- **Denylist / redactor.** Any transcript (or its retry) containing security,
  auth, guest or cloud words is dropped before anything is written and is never
  quoted in logs or suggestions: away, guard, arm, disarm, lock, unlock, pin,
  code, passcode, password, token, secret, key, nextcloud, cloud, ssh, sudo,
  delete, rm, shell, email, sms, bank, card, guest, bypass, camera, voice lock,
  and similar, plus any 4+ consecutive digits or 4+ spoken digit words.
- **Intent allowlist.** Aliases may only target safe device/info intents: lights
  on/off/dim/brighten/brightness/colour, fan on/off/speed/oscillation/mode/
  display/sound/status/room temperature, TV and media, weather, time and date.
  Away Mode, voice-lock/guest PIN, dashboard logging and generic `HassTurnOn`/
  `HassTurnOff` are never targets. Slot values are only baked in when they appear
  literally in the phrase.
- **Never modified:** `packages/*.yaml`, `devices.yaml`, `away_mode.yaml`,
  `voice_lock.yaml`, and voice-gate/voice-lock settings. No new actions are created.
- **Validation and rollback.** Before activating, the job checks for collisions
  with core phrases and runs `check_config`, and backs up the previous learned
  files. After reloading sentences it checks that every alias resolves to its
  intent and that no core regression phrase changed intent; otherwise it restores
  the backup. Speech-to-Phrase must come back healthy after retraining, or the
  change is rolled back.
- **Audit log:** `/mnt/ssd/voice-assistant/selfcorrect/learned_changelog.md`.
  Anything outside the safe allowlist goes to `selfcorrect/suggestions.md` for
  manual review.

## Commands

```bash
sudo python3 scripts/jarvis-selfcorrect.py --dry-run    # analyse only
sudo python3 scripts/jarvis-selfcorrect.py              # learn, validate, apply
sudo python3 scripts/jarvis-selfcorrect.py --self-test  # security filter unit tests
sudo python3 scripts/jarvis-selfcorrect.py --exercise   # apply/rollback/Layer 2 test, restores live files
sudo systemctl start jarvis-selfcorrect.service         # run the nightly job now
scripts/jarvis-selfcorrect-revert.sh list               # backups; "last" undoes a run
docker exec ollama ollama cp jarvis:before-learning jarvis:latest   # undo a Layer 2 model change
```
