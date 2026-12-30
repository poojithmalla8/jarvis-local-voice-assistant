# Jarvis Wave Point-to-Point Latency Tracking

`workmode/jarvis-workmode-vision.py` includes lightweight, bounded in-memory instrumentation for the full camera-to-Echo-Show wave pipeline and serves a local zero-CDN latency dashboard at `/latency` (and `/`).

## Tracked Hops

| # | Hop | Measured / Estimated | How it is obtained |
|---|---|---|---|
| 1 | Camera Exposure / Capture | Measured | Monotonic duration of OpenCV `cap.read()` on `/dev/video0` |
| 2 | Preprocess (Resize + Gray) | Measured | Monotonic duration of `640x360 -> 480x270` resize + `BGR2GRAY` |
| 3 | Face Detect (YuNet ONNX) | Measured | Monotonic duration of YuNet `320x180` DNN + landmark yaw |
| 4 | Wave Optical Flow | Measured | Monotonic duration of Farneback `96x54` optical flow + oscillation check |
| 5 | Multi-Frame Wave Window | Measured | Monotonic elapsed time from 1st horizontal swing to 2nd reversal (`>= 2` flips, `>= 80 ms` apart) |
| 6 | State Publish | Measured | Monotonic duration of state lock commit |
| 7 | Echo HTTP Poll Wait | Measured (live) | Monotonic wait from wave publish until the Echo Show's next `GET /state` poll receives `wave_detected: true` |
| 8 | HTTP `/state` Send | Measured (live) | Monotonic duration of JSON serialization + socket write |
| 9 | LAN One-Way (RTT / 2) | Estimated | Half of periodic ICMP ping RTT to the Echo Show LAN IP (avoids cross-machine clock skew) |
| 10 | Echo Pacer & Render | Estimated | `jarvis-ui` `animTicker` (100 ms) + `framePacer` (200 ms cap) + JPEG/`PutImage` (~150 ms typical); `jarvis-ui` does not emit render ACKs |

## Endpoints (Port 8786)

- `GET /` or `GET /latency` — Local HTML/JS/CSS latency dashboard (no external CDNs, no camera image streaming or storage)
- `GET /latency/data` — JSON snapshot of p50/p95/max per hop, recent wave waterfalls (ring buffer of 50), continuous per-frame stats (ring buffer of 300), and Echo poll cadence
- `POST /latency/simulate` — Runs a synthetic 15 FPS hand-wave sequence through the local OpenCV/YuNet/Farneback pipeline (`{"dry_run": true}` by default)
- `POST /latency/reset` — Clears in-memory ring buffers

## Exposure & Privacy

- `jarvis-workmode-vision` enforces an RFC1918 / Tailscale CGNAT / loopback IP allowlist.
- To access the dashboard from other devices on your tailnet over HTTPS without exposing it publicly, use tailnet-only Tailscale Serve (never Funnel):

```bash
sudo tailscale serve --bg --https=8786 http://127.0.0.1:8786
tailscale serve status
```
