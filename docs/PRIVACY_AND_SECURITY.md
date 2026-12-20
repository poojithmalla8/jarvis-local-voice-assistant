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
