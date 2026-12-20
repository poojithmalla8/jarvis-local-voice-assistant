# Privacy and security

## What stays at home

- Microphone audio from the Echo Show goes only to the Beelink.
- Speech-to-text (Speech-to-Phrase, faster-whisper), the AI model (Ollama) and
  text-to-speech (Piper) all run locally.
- The voiceprint used by the voice lock is stored only on the server.

## What uses the internet

| What | Why | Data sent |
|---|---|---|
| Open-Meteo | Weather answers | Only city coordinates, every 10 minutes |
| Tailscale Funnel (optional) | Remote access to HA and the enroll page | Encrypted HTTPS via Tailscale |
| Google Health integration | Fitbit steps/sleep | Normal Google Health sync |
| First start | Downloading container images and models | Downloads only |
| FreeLLMAPI overflow (via ai-brain-llm-router) | Answers slow (>45 s) or very long (>2,500 chars) **general-knowledge** questions | Only the general conversation turns. Home Assistant tools and system prompt are removed first; device control, Away Mode, voice lock / guest PIN, digits and private questions never overflow (see [AI_BRAIN_AND_OVERFLOW.md](AI_BRAIN_AND_OVERFLOW.md)) |

## Secrets

- Real passwords and tokens live in `secrets/` or `~/pi-setup/` on the server
  with file mode 600, never in git.
- `.env.example` shows the required variable names with placeholder values.
- `.gitignore` excludes env files, tokens, keys, voiceprints, logs and audio.
- Run `gitleaks detect --source . --verbose` before every push.

## Recorded audio

voice-gate stores request audio locally for debugging and learning
(`/mnt/ssd/voice-assistant/logs`, mode 700). Normal entries are deleted after
30 days, flagged ones after 90 days. Delete the folder contents any time to
erase them.

## Remote access

If you enable Funnel, the Home Assistant login page is on the internet. Use a
strong password and turn on two-factor authentication
(**Profile → Security**). The enrollment page has its own basic-auth login.

## Guest PIN

- The 4-digit guest PIN lives only in `/mnt/ssd/voice-assistant/voice-lock/guest_pin.env`
  (directory mode 700, file mode 600), mounted read-only into voice-gate. It is
  git-ignored (`guest_pin.env`); only `voice-lock/guest_pin.env.example` is committed.
- voice-gate never returns or logs the spoken PIN: PIN phrases are replaced by a
  fixed reply ("guest access enabled" / "guest code not accepted"), and digits in
  anything that looks like a PIN phrase are masked in the interaction log.
- Guest mode state (expiry time only) is kept in `voice-gate/guest_mode.json`.
