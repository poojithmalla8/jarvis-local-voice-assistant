# Troubleshooting

Start with the logs:

```bash
docker ps                                   # are all containers running?
docker logs --tail 100 voice-gate           # voice lock decisions, STT engine used
docker logs --tail 100 homeassistant        # Home Assistant errors
docker logs --tail 50 wyoming-speech-to-phrase
journalctl -u jarvis-selfcorrect.service    # nightly job (runs as a systemd service)
```

The interaction log page (enrollment page → log) shows each request with the
transcript, voice score, which engine handled it, the reply and timings.

---

## Jarvis talks by itself / "random listening"

**Symptom:** the Echo starts listening or speaks when nobody talked to it,
sometimes after TV noise.

**Cause:** follow-up listening. After a reply the Echo reopened its microphone
without a wake word and picked up TV or room chatter.

**Fix:** on the Echo's device page in Home Assistant set
**Follow-ups in a row = 0**. Rejected voices are answered silently, so chatter
does not make Jarvis talk.

## A brightness request turned the light off

**Symptom:** asking to lower the brightness switched the light off.

**Cause:** the phrase was not matched by a local intent, so it went to the
local AI model. The model guessed a tool call (it even printed a JSON function
call out loud) and did the wrong thing.

**Fix:** brightness and color phrases for every light are now local intents
(`custom_sentences/en/devices.yaml` + `packages/jarvis_devices.yaml`), so they
never reach the AI model. If a new phrasing still falls through:
1. Look at the transcript in the interaction log.
2. Add that phrasing to the right intent in `devices.yaml`.
3. Reload: **Developer tools → YAML → Conversation** (or say the command again after reload).
4. Or say **"Jarvis, that was wrong"** and let the nightly job learn it if the pattern repeats.

## Commands are slow (10-20 seconds)

- Check the log: was the request handled **locally** or by the **LLM**?
  LLM answers are slow on a CPU.
- Make sure **Prefer handling commands locally** is on in the Jarvis pipeline.
- Everyday phrases should be in `custom_sentences/en/`. Add missing ones.
- The AI model prompt gets large when many devices/tools are exposed to it.
  Expose only what the assistant needs.
- Keep the Ollama model loaded (`OLLAMA_KEEP_ALIVE=-1`, already in compose).
- For faster replies, switch the pipeline TTS voice from `en_GB-jarvis-high`
  to `en_GB-jarvis-medium` (saves ~0.65 s).

## Wrong light turns on or off

**Cause:** entity IDs don't match the device names. In the original setup the
bedroom bulbs are swapped: *Bedroom light 1* = `light.bedroom_bedroom_light_2`,
*Bedroom light 2* = `light.bedroom_bedroom_light_1`.

**Fix:** check **Developer tools → States**, then fix the `entity_id` lists in
`packages/jarvis_devices.yaml` and reload the YAML configuration.

## "Bedroom lights" also touches the Echo screen

The Echo Show screen is a `light` entity (`light.bedroom_jarvis_screen`).
The Jarvis intents list exact entity IDs and never include it. If you build
area-based commands, exclude it (see `jarvis_toggle_bedroom_devices` in
`packages/jarvis_dashboard.yaml`).

## Voice lock rejects me / accepts other people

- Your own commands scored about 0.35-0.54, TV/chatter about -0.12 to 0.14.
- If you get rejected, re-enroll in a quiet room with your normal voice.
- Check `scores.log` to see your scores.
- The nightly job adjusts the threshold only slightly (0.30-0.60).
- If other voices get through, raise the threshold a little on the enroll page.

## Speech-to-Phrase does not recognize a command

- It only knows phrases built from **exposed** entities plus
  `speech-to-phrase/custom/en/`.
- After adding phrases restart it so it retrains:
  `docker restart wyoming-speech-to-phrase`.
- Check its token file (`secrets/speech-to-phrase.env`) is valid.

## A light shows as unavailable

- Check the device is powered and on Wi-Fi.
- Govee: "LAN Control" must be enabled in the Govee app.
- Matter TV light: check `docker logs matter-server`.
- WiZ: bulbs must be on the same network as the server.

## "Turn on the TV" does nothing

The TCL TV is woken with a Wake-on-LAN packet. Make sure the MAC placeholder in
`packages/jarvis_devices.yaml` (`AABBCCDDEEFF`) is replaced with your TV's MAC,
and enable network/remote wake options on the TV.

## Home Assistant fails to start after a YAML change

```bash
docker exec homeassistant python -m homeassistant --script check_config -c /config
docker logs --tail 100 homeassistant
```
Restore the previous file from a backup (`.bak-*` files or
`selfcorrect/backups/`).

## Undo a nightly self-correction

```bash
scripts/jarvis-selfcorrect-revert.sh list
scripts/jarvis-selfcorrect-revert.sh last
```

## USB storage / drives disappear (Beelink)

If the USB SSD or external drives drop off, Home Assistant data and models can
become unavailable. The optional **beelink-healer** timer
(`maintenance/`) checks mounts, the mergerfs pool and containers every
2 minutes and remounts what it safely can. It never deletes or formats files.

```bash
sudo tail -50 /var/log/beelink-healer.log
systemctl list-timers beelink-healer.timer
```

## voice-gate container keeps restarting

- It needs the ECAPA speaker model, downloaded once on first start (needs internet once).
- Check memory: it is limited to 1.5 GB in compose.
- Check `secrets/voice-gate.env` exists.
