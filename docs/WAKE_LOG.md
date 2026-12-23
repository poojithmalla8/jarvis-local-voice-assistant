# Jarvis wake log (missed wake-up logging)

`scripts/jarvis-wake-log.py` keeps a small, local, bounded log on the Beelink of
Echo Show (TECHO5) wake events, including **near misses**, together with what
happened to each voice turn. It only reads data; it never changes Home
Assistant, the Echo Show, or any device.

## What it records

Every 2 minutes (`systemd/jarvis-wake-log.timer`) the script:

- lists the wake clips TECHO5 keeps on the Echo Show through Home Assistant's
  `esphome.jarvis_wake_clips` action. This needs
  `switch.bedroom_jarvis_microphone_keep_wake_clips` to be **on**. Clip kinds:
  `wake`, `nearmiss`, `mistake`, `noise`.
- writes each new clip once to `wake-events.jsonl` with its time (UTC and PT),
  slot, wake-word model, peak score and the cutoff it was judged against.
- adds context from Home Assistant history at that moment: room floor dBFS,
  Apple TV / TCL TV state, Echo speaker state, wake thresholds, noise
  reduction, mic mute and follow-up time.
- matches the voice-gate decision and transcript, plus the TECHO5 turn report
  (`esphome.techo5_voice`: trigger, how the turn ended, reason, what was heard,
  the reply). Together these are the **merged outcomes**.
- logs voice-gate turns that no clip matched, and TECHO5 turns that ended
  `no_speech` / `error` / rejected as separate `turn_*` rows (for example
  follow-ups, or turns while clips were off).

Files in `/mnt/ssd/voice-assistant/wake-log/` (directory mode 700, files 600):

| File | Purpose |
|---|---|
| `wake-events.jsonl` | one JSON row per event |
| `summary.txt` | readable table of the latest events, newest first |
| `state.json` | ids already logged, so nothing is logged twice |

## Coverage and limits

- **Near misses (score >= 0.5):** TECHO5 saves a `nearmiss` clip when the wake
  word scored at least 0.5 but stayed under the active threshold. These are
  logged as `near_miss`, with the score and the cutoff.
- **Gap (score < 0.5):** attempts that never reached 0.5 are not reported or
  saved by the device at all, so this log cannot show them.
- **Device flash cap:** the Echo Show keeps the newest **100 clips per kind** on
  its local flash (about **51 MB** at most across all kinds). Older clips are
  overwritten on the device. Once the logger has written a clip, it stays in
  the JSONL log.
- **Log cap:** `wake-events.jsonl` is capped at **5 MB**. When it goes over,
  it is trimmed to the newest **4 MB**. `state.json` keeps at most 3000 ids
  per list.

## Privacy

While **Keep wake clips** is on, the Echo Show stores short **4-second bedroom
audio clips** on its own local flash. The logger copies only the clip metadata
(kind, time, score, cutoff), never the audio. The JSONL log and summary do
contain transcripts of what was said, so they stay on the Beelink (mode 600)
and must never be committed. The Home Assistant token is read at runtime from
`~/pi-setup/voice-gate-token.txt` and is never logged.

## Install

```
sudo install -d -m 700 /mnt/ssd/voice-assistant/wake-log
sudo install -m 755 scripts/jarvis-wake-log.py /mnt/ssd/voice-assistant/wake-log/jarvis-wake-log.py
sudo cp systemd/jarvis-wake-log.service systemd/jarvis-wake-log.timer /etc/systemd/system/
# edit User=YOUR_USER in the service to your Linux user
sudo systemctl daemon-reload
sudo systemctl enable --now jarvis-wake-log.timer
```

Turn on **Keep wake clips** on the Echo Show microphone device in Home
Assistant (`switch.bedroom_jarvis_microphone_keep_wake_clips`).

## How to view

```
cat /mnt/ssd/voice-assistant/wake-log/summary.txt
tail -n 20 /mnt/ssd/voice-assistant/wake-log/wake-events.jsonl
journalctl -u jarvis-wake-log.service --no-pager -n 15
systemctl list-timers jarvis-wake-log.timer
```

In `summary.txt`, the last column shows the voice-gate result and, after
`||`, the merged TECHO5 turn (`turn <trigger>/<ended>`). It is cut to 70
characters, so read the JSONL row for the full turn details.

## How to undo

```
sudo systemctl disable --now jarvis-wake-log.timer
sudo rm /etc/systemd/system/jarvis-wake-log.service /etc/systemd/system/jarvis-wake-log.timer
sudo systemctl daemon-reload
```

Then turn **Keep wake clips** off in Home Assistant so the Echo Show stops
keeping audio clips. The log files can be removed if you no longer want them,
but keep them unless you mean to delete them.
