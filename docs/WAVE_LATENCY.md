# Jarvis Wave Point-to-Point Latency Tracking

`workmode/jarvis-workmode-vision.py` includes lightweight, bounded in-memory instrumentation for the full camera-to-Echo-Show wave pipeline and serves a local zero-CDN latency dashboard at `/latency` (and `/`).

## Tracked Hops

| # | Hop | Measured / Estimated | How it is obtained |
|---|---|---|---|
| 1 | Camera Exposure / Capture | Measured | Monotonic duration of OpenCV `cap.read()` on `/dev/video0` |
| 2 | Preprocess (Resize + Gray) | Measured | Monotonic duration of `640x360 -> 480x270` resize + `BGR2GRAY` |
| 3 | Face Detect (YuNet ONNX) | Measured | Monotonic duration of YuNet `320x180` DNN + landmark yaw (alternate-frame cached when face is locked) |
| 4 | Wave Detect (BlazePalm + Flow) | Measured | Motion-gated OpenCV-Zoo BlazePalm ONNX (`onnxruntime`) + Farneback `96x54` optical-flow fallback |
| 5 | Wave Confirmation Window | Measured | Monotonic elapsed time from 1st horizontal swing to confirmation (1 reversal on BlazePalm track; 2 reversals on Farneback fallback) |
| 6 | State Publish | Measured | Monotonic duration of state lock commit |
| 7 | Echo HTTP Poll Wait | Measured (live) | Monotonic wait from wave publish until the Echo Show's next `GET /state` poll receives `wave_detected: true` |
| 8 | HTTP `/state` Send | Measured (live) | Monotonic duration of JSON serialization + socket write |
| 9 | LAN One-Way (RTT / 2) | Estimated | Half of periodic ICMP ping RTT to the Echo Show LAN IP (avoids cross-machine clock skew) |
| 10 | Echo Pacer & Render | Estimated | `jarvis-ui` `animTicker` (100 ms) + `framePacer` (200 ms cap) + JPEG/`PutImage` (~150 ms typical); `jarvis-ui` does not emit render ACKs |

## Wave Detection Model Benchmark (Dec 30, 2026)

Benchmarked 100% locally on the Beelink CPU (Intel Core i5-8279U, 4c/8t, Python 3.14, no GPU) across 15 FPS wave trajectories (2.0 / 2.2 / 2.5 / 3.5 Hz) and a 4-case false-trigger suite (linear walk, vertical oscillation, diagonal arm lowering, static open palm):

| Candidate | Model Size & Licence | Per-Frame Latency (p50 / p95) | CPU @ 15 FPS | Wave Confirm (2.0–3.5 Hz) | False Triggers (4 cases) | Notes |
|---|---|---:|---:|---:|---:|---|
| **Baseline: Farneback (2-rev)** | 0 B (OpenCV, Apache-2.0) | 1.10 / 1.30 ms | 1.7% | 267–400 ms (avg 317 ms) | 1/4 (vertical bob on textured bg) | Fast CPU, slow confirmation window |
| **BlazePalm ONNX (ORT 2-thr, 1-rev, motion-gated)** *(selected)* | 3.8 MB (OpenCV Zoo, Apache-2.0) | 10.5 / 19.7 ms active (0 ms idle) | 41% active / 0% idle | **133–267 ms (avg 233 ms)** | **0/4** | 100% frame detection on waving hand; zero extra idle CPU; automatic Farneback fallback |
| BlazePalm ONNX (ORT 1-thr, 1-rev) | 3.8 MB (Apache-2.0) | 15.2 / 16.0 ms active | 27.7% active / 0% idle | 133–267 ms (avg 233 ms) | 0/4 | Lower peak CPU, ~5 ms slower active frame |
| BlazePalm + HandPose ONNX (ORT 2-thr) | 7.8 MB (Apache-2.0) | 13.7 / 24.1 ms active | 51.8% active | ~233 ms | 0/4 | HandPose adds +3.2 ms with no confirmation speedup |
| MediaPipe HandLandmarker (VIDEO) | 7.5 MB (Apache-2.0) | 14.8–35.1 / 29.1–80.6 ms | 33–60% | 267–400 ms (avg 333 ms) | 0/4 | Drops tracking lock on fast waves (33–67% det), needs `libEGL`, ~271 MB RSS |
| MediaPipe GestureRecognizer (VIDEO) | 8.0 MB (Apache-2.0) | 13.6–31.0 / 29.1–64.7 ms | 32–62% | 267–400 ms (avg 333 ms) | 0/4 | Same tracking spikes + `libEGL` dependency |

### Implemented Hybrid Pipeline & Config Flags

- **Motion-gated BlazePalm ONNX + Farneback fallback** (`WORKMODE_WAVE_MODEL=hybrid`, default): Farneback (`~1–3 ms`) runs every frame; BlazePalm ONNX (`palm_detection_mediapipe_2023feb.onnx`) only runs when a person is present and upper-frame motion is detected (or within 1.5 s of a tracked palm), confirming waves on **1 clean horizontal reversal** instead of 2. If the model or `onnxruntime` is missing, or `WORKMODE_WAVE_MODEL=farneback` is set, it falls back automatically to pure Farneback.
- **YuNet alternate-frame scheduling** (`WORKMODE_YUNET_SKIP=2`, `WORKMODE_CV_THREADS=2`): runs YuNet every 2nd frame once a face is locked, reducing face-detection CPU while keeping presence detection every frame when searching.
- Install/verify the BlazePalm ONNX model via `./workmode/download_models.sh`.

## Endpoints (Port 8786)

- `GET /` or `GET /latency` — Local HTML/JS/CSS latency dashboard (no external CDNs, no camera image streaming or storage)
- `GET /latency/data` — JSON snapshot of p50/p95/max per hop, recent wave waterfalls (ring buffer of 50), continuous per-frame stats (ring buffer of 300), active `wave_model`, and Echo poll cadence
- `POST /latency/simulate` — Runs a synthetic 15 FPS hand-wave sequence through the local pipeline (`{"dry_run": true}` by default)
- `POST /latency/reset` — Clears in-memory ring buffers

## Exposure & Privacy

- `jarvis-workmode-vision` enforces an RFC1918 / Tailscale CGNAT / loopback IP allowlist.
- To access the dashboard from other devices on your tailnet over HTTPS without exposing it publicly, use tailnet-only Tailscale Serve (never Funnel):

```bash
sudo tailscale serve --bg --https=8786 http://127.0.0.1:8786
tailscale serve status
```
