#!/usr/bin/env python3
"""Silent unit tests for jarvis-workmode-vision (no live HA/screen/sound side effects)."""

import datetime as dt
import importlib.util
import json
import math
import tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

import cv2
import numpy as np

SPEC = importlib.util.spec_from_file_location(
    "wm", str(Path(__file__).resolve().parent / "jarvis-workmode-vision.py")
)
wm = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(wm)

TZ = ZoneInfo("America/Los_Angeles")


def test_engine_lifecycle_and_midnight_rollover():
    with tempfile.TemporaryDirectory() as td:
        stats_path = Path(td) / "stats.json"
        eng = wm.WorkModeEngine(stats_path, ha=None, tz=TZ)
        eng.silent_test = True

        assert eng.snapshot()["mode"] == "idle"
        assert eng.snapshot()["forfeits_today"] == 0
        assert eng.snapshot()["completed_today"] == 0

        # 1) Start Work Mode -> Forfeit early -> forfeits_today == 1
        s = eng.start(duration_s=1500, now_mono=100.0)
        assert s["mode"] == "work" and s["remaining_s"] == 1500
        eng.tick(now_mono=120.0)
        assert eng.snapshot()["remaining_s"] == 1480

        f = eng.forfeit(now_mono=120.0)
        assert f["forfeited"] is True
        assert f["forfeits_today"] == 1
        assert f["mode"] == "forfeit_feedback"

        # After feedback window -> idle
        eng.tick(now_mono=130.0)
        assert eng.snapshot()["mode"] == "idle"

        # 2) Start Work Mode -> Complete full 25m -> completed_today == 1 & enters break
        eng.start(duration_s=1500, now_mono=200.0)
        eng.tick(now_mono=1700.0)
        snap = eng.snapshot()
        assert snap["completed_today"] == 1
        assert snap["mode"] == "break"
        assert snap["break_remaining_s"] == wm.BREAK_SECONDS

        # Break finishes -> idle
        eng.tick(now_mono=1700.0 + wm.BREAK_SECONDS + 1.0)
        assert eng.snapshot()["mode"] == "idle"

        # 3) Persistence across restart
        eng2 = wm.WorkModeEngine(stats_path, ha=None, tz=TZ)
        eng2.silent_test = True
        assert eng2.snapshot()["forfeits_today"] == 1
        assert eng2.snapshot()["completed_today"] == 1

        # 4) Midnight PT rollover resets today's counters while preserving history
        tomorrow = dt.datetime.now(TZ) + dt.timedelta(days=1)
        eng2.tick(now_mono=3000.0, now_dt=tomorrow)
        snap2 = eng2.snapshot(now_dt=tomorrow)
        assert snap2["forfeits_today"] == 0
        assert snap2["completed_today"] == 0
        saved = json.loads(stats_path.read_text())
        assert len(saved["days"]) >= 2


def test_motion_tracking_and_preview():
    with tempfile.TemporaryDirectory() as td:
        eng = wm.WorkModeEngine(Path(td) / "stats.json", ha=None, tz=TZ)
        eng.silent_test = True
        tr = wm.VisionTracker(eng, wm.HAClient("http://127.0.0.1:8123", ""))

        # Frame 1: dark room
        f1 = np.zeros((360, 640, 3), dtype=np.uint8)
        tr.process_frame(f1, now_mono=10.0)
        assert tr.focus_state == "AWAY"

        # Frame 2: bright moving object on right side of frame (x=480..580)
        f2 = np.zeros((360, 640, 3), dtype=np.uint8)
        f2[120:240, 460:580] = 240
        tr.process_frame(f2, now_mono=10.2)
        f3 = np.zeros((360, 640, 3), dtype=np.uint8)
        f3[120:240, 490:610] = 240
        tr.process_frame(f3, now_mono=10.35)
        assert tr.focus_state == "MOVEMENT"
        assert tr.person_present is True
        assert tr.gaze_x < 0.0  # mirrored X tracks the right-side motion
        assert len(tr.get_preview()) > 1000

        # After AWAY_TIMEOUT_S with static frames -> AWAY
        tr.process_frame(f3, now_mono=10.35 + wm.AWAY_TIMEOUT_S + 1.0)
        assert tr.focus_state == "AWAY"
        assert tr.person_present is False


def test_ip_allowlist():
    assert wm.client_allowed("127.0.0.1")
    assert wm.client_allowed("192.168.1.50")
    assert wm.client_allowed("100.85.39.62")
    assert not wm.client_allowed("8.8.8.8")




def test_wave_detector_triggers_on_oscillation_and_ignores_linear_motion():
    import numpy as np, cv2
    wd = wm.WaveDetector(480, 270)
    prev = np.zeros((270, 480), dtype=np.uint8)
    # 1. Linear walk across screen should NOT trigger wave
    triggered_linear = False
    for i in range(10):
        cur = np.zeros((270, 480), dtype=np.uint8)
        cv2.circle(cur, (80 + i * 28, 120), 22, 240, -1)
        w, _ = wd.update(prev, cur, None, 100.0 + i * 0.1)
        triggered_linear = triggered_linear or w
        prev = cur
    assert not triggered_linear, "Linear walk should not false-trigger wave"

    # 2. Rapid left-right hand oscillation MUST trigger wave
    wd2 = wm.WaveDetector(480, 270)
    prev = np.zeros((270, 480), dtype=np.uint8)
    xs = [320, 365, 315, 370, 310, 365, 315, 365]
    triggered_wave = False
    side = ""
    for i, x in enumerate(xs):
        cur = np.zeros((270, 480), dtype=np.uint8)
        cv2.circle(cur, (x, 110), 22, 245, -1)
        w, side = wd2.update(prev, cur, (180, 60, 80, 90), 200.0 + i * 0.12)
        if w:
            triggered_wave = True
        prev = cur
    assert triggered_wave, "Horizontal hand oscillation should trigger wave"
    assert side == "left", f"Expected viewer-POV left side for x>240, got {side}"


# --- Wave-back recede timing tests (synthetic hand: wave, then lower hand) ---
_FB = (190, 70, 80, 95)


def _hand_frame(hand=None, noise=3, seed=0):
    rng = np.random.default_rng(seed)
    cur = np.full((270, 480), 40, dtype=np.uint8)
    fx, fy, fw, fh = _FB
    cv2.ellipse(cur, (fx + fw // 2, fy + fh // 2), (fw // 2, fh // 2), 0, 0, 360, 170, -1)
    if hand is not None:
        hx, hy, r = hand
        cv2.circle(cur, (int(hx), int(hy)), r, 210, -1)
        cv2.line(cur, (int(hx), int(hy) + r), (int(hx), 269), 190, 10)
    if noise:
        cur = np.clip(cur.astype(np.int16) + rng.integers(-noise, noise + 1, cur.shape), 0, 255).astype(np.uint8)
    return cur


def _wave_motion(hz=2.5, amp=32, r=14, cx=330):
    return lambda t: (cx + amp * math.sin(2 * math.pi * hz * t), 125 - 14 * math.cos(2 * math.pi * hz * t), r)


def _lower_motion(dur=0.6, sway=25):
    def f(t):
        p = min(1.0, t / dur)
        return (330 + sway * p, 125 + (265 - 125) * p, 14)
    return f


def _no_hand(t):
    return None


def _run_segments(fps, segs):
    wd = wm.WaveDetector(480, 270)
    dt = 1.0 / fps
    prev = _hand_frame(seed=0)
    t, k, out = 0.0, 1, []
    total = sum(d for d, _ in segs)
    while t < total - 1e-9:
        acc = 0.0
        for d, fn in segs:
            if t < acc + d - 1e-9:
                hand = fn(t - acc)
                break
            acc += d
        cur = _hand_frame(hand, 3, k)
        w, side = wd.update(prev, cur, _FB, 100.0 + t)
        out.append((t, w, side))
        prev = cur
        t += dt
        k += 1
    return out, dt


def test_wave_recede_timing_after_hand_lowered():
    import math as _m  # noqa: F401
    for fps in (7.5, 15.0):
        # (a) continuous waving stays active without dropouts
        out, dt = _run_segments(fps, [(6.0, _wave_motion()), (2.0, _no_hand)])
        seg = [w for t, w, _ in out if 1.0 <= t < 6.0]
        frac = sum(seg) / len(seg)
        gap = run = 0
        for w in seg:
            run = 0 if w else run + 1
            gap = max(gap, run)
        assert frac >= 0.95 and gap * dt <= 0.3, f"fps{fps}: continuous wave dropped (frac={frac:.2f}, gap={gap * dt:.2f}s)"

        # (b) lowering the hand makes the robot stop waving within ~1.0 s, no re-trigger
        for ws in (1.0, 1.5, 2.5, 4.0):
            out, dt = _run_segments(fps, [(ws, _wave_motion()), (0.6, _lower_motion()), (6.0, _no_hand)])
            stop = ws + 0.6
            assert any(w for _, w, _ in out), f"fps{fps}: wave {ws}s never triggered"
            last = max(t for t, w, _ in out if w)
            recede = max(0.0, last + dt - stop)
            retriggers = sum(1 for i in range(1, len(out)) if out[i][1] and not out[i - 1][1] and out[i][0] >= stop - 1e-6)
            assert recede <= 1.0, f"fps{fps}: wave {ws}s receded {recede:.2f}s after hand lowered (>1.0s)"
            assert retriggers == 0, f"fps{fps}: lowering hand re-triggered wave {retriggers}x"

        # (c) diagonal arm lowering (large sideways sway) must not re-trigger
        out, dt = _run_segments(fps, [(2.0, _wave_motion()), (0.6, _lower_motion(0.6, 60)), (6.0, _no_hand)])
        last = max(t for t, w, _ in out if w)
        assert max(0.0, last + dt - 2.6) <= 1.0
        assert not any(out[i][1] and not out[i - 1][1] and out[i][0] >= 2.6 - 1e-6 for i in range(1, len(out)))

        # (d) realistic arc waves still trigger fast (<0.8 s) on the correct side
        for hz, amp, r in ((2.5, 32, 14), (3.5, 38, 16), (2.0, 26, 10), (2.2, 34, 16)):
            out, dt = _run_segments(fps, [(1.6, _wave_motion(hz, amp, r)), (1.0, _no_hand)])
            first = next(((t, s) for t, w, s in out if w), None)
            assert first is not None and first[0] <= 0.8, f"fps{fps}: arc wave {hz}Hz first={first}"
            assert first[1] == "left", f"fps{fps}: expected viewer-left side, got {first[1]}"

        # vertical up/down motion must not be read as a wave
        out, _ = _run_segments(fps, [(3.0, lambda t: (330, 125 + 28 * math.sin(2 * math.pi * 2.5 * t), 16)), (1.0, _no_hand)])
        assert not any(w for _, w, _ in out), f"fps{fps}: vertical oscillation false-triggered wave"


def test_camera_fps_config_and_blur_cache():
    assert wm.CAMERA_FPS >= 30, f"expected CAMERA_FPS>=30 to prevent dark-room 7.5 FPS drop, got {wm.CAMERA_FPS}"
    with tempfile.TemporaryDirectory() as td:
        eng = wm.WorkModeEngine(Path(td) / "stats.json", ha=None)
        tr = wm.VisionTracker(eng, ha=None)
        f1 = np.zeros((360, 640, 3), dtype=np.uint8)
        f2 = np.zeros((360, 640, 3), dtype=np.uint8)
        tr.process_frame(f1, 10.0)
        assert tr._prev_blur is None
        tr.process_frame(f2, 10.07)
        assert tr._prev_blur is not None, "expected _prev_blur to be cached on motion-fallback frame"



def test_latency_tracker_and_synthetic_wave():
    with tempfile.TemporaryDirectory() as td:
        eng = wm.WorkModeEngine(Path(td) / "stats.json", ha=None, tz=TZ)
        eng.silent_test = True
        tr = wm.VisionTracker(eng, ha=None)

        # Simulate Echo Show polls on private LAN IP (loopback must be ignored)
        t0 = 1_000_000_000
        tr.latency.record_echo_poll("127.0.0.1", t0, 0.2, False)
        assert tr.latency.echo_ip == ""
        tr.latency.record_echo_poll("192.168.1.50", t0, 0.4, False)
        tr.latency.record_echo_poll("192.168.1.50", t0 + 250_000_000, 0.5, False)
        assert tr.latency.echo_ip == "192.168.1.50"
        assert len(tr.latency.echo_poll_intervals) == 1
        assert abs(tr.latency.echo_poll_intervals[0] - 250.0) < 0.5

        # Dry-run synthetic wave records frame + wave stats without flipping live wave_detected
        res = tr.run_synthetic_wave(dry_run=True, fps=15.0)
        assert res["ok"] is True and res["dry_run"] is True
        assert tr.wave_detected is False
        w = res["wave"]
        assert w["source"] == "synthetic"
        assert w["wave_decision_ms"] >= 100.0
        assert w["preprocess_ms"] >= 0.0 and w["wave_flow_ms"] >= 0.0

        # Live wave onset + Echo poll pickup measures exact echo_poll_wait_ms
        ev = tr.latency.record_wave_onset(
            ts=1700000000.0,
            onset_mono_ns=t0 + 300_000_000,
            side="left",
            source="live",
            camera_fps=15.0,
            capture_ms=33.0,
            preprocess_ms=1.0,
            face_detect_ms=4.0,
            wave_flow_ms=2.0,
            wave_decision_ms=266.0,
            state_publish_ms=0.1,
            expect_echo_poll=True,
        )
        tr.latency.record_echo_poll("192.168.1.50", t0 + 380_000_000, 0.6, True)
        snap = tr.latency.snapshot(tr.state_dict())
        latest = snap["recent_waves"][0]
        assert latest["id"] == ev["id"]
        assert latest["echo_delivered"] is True
        assert abs(latest["echo_poll_wait_ms"] - 80.0) < 0.5
        assert latest["http_send_ms"] == 0.6
        assert snap["frame_count"] >= 3



def test_blazepalm_anchors_and_one_reversal_wave_tracker():
    anchors = wm._generate_blazepalm_anchors()
    assert anchors.shape == (2016, 2), f"expected (2016, 2) anchors, got {anchors.shape}"

    class MockPalm:
        available = True
        def __init__(self, fn):
            self.fn = fn
        def detect(self, bgr, score_thresh=0.55, max_palms=4):
            return self.fn()

    # 1. 1-reversal wave triggers fast (<= 0.35s) on viewer-left side and recedes <= 1.0s with 0 retriggers
    cur_t = [0.0]
    def wave_then_lower():
        t = cur_t[0]
        if t < 1.5:
            ox = 0.68 + 0.08 * math.sin(2 * math.pi * 2.5 * t)
            oy = 0.45 - 0.03 * math.cos(2 * math.pi * 2.5 * t)
            return [(ox, oy, 0.9)]
        elif t < 2.1:
            p = (t - 1.5) / 0.6
            return [(0.68 + 0.06 * p, 0.45 + 0.45 * p, 0.85)]
        return []

    wd = wm.WaveDetector(480, 270, palm_detector=MockPalm(wave_then_lower))
    blank_g = np.zeros((270, 480), dtype=np.uint8)
    blank_bgr = np.zeros((270, 480, 3), dtype=np.uint8)
    # Seed motion on frame 0 so palm detector activates immediately
    prev_g = blank_g.copy()
    prev_g[100:140, 300:340] = 200
    first_t = None
    last_t = None
    retriggers = 0
    prev_w = False
    for i in range(60):
        t = i / 15.0
        cur_t[0] = t
        cur_g = blank_g.copy()
        if i == 0:
            cur_g[100:140, 315:355] = 200
        w, side = wd.update(prev_g, cur_g, _FB, 100.0 + t, bgr_frame=blank_bgr, person_present=True)
        if w and first_t is None:
            first_t = (t, side, wd.last_wave_method)
        if w:
            last_t = t
        if w and not prev_w and t >= 2.1:
            retriggers += 1
        prev_w = w
        prev_g = cur_g
    assert first_t is not None and first_t[0] <= 0.35, f"expected fast 1-rev palm wave <=0.35s, got {first_t}"
    assert first_t[1] == "left" and first_t[2] == "blazepalm", f"unexpected side/method: {first_t}"
    assert last_t is not None and (last_t - 2.1) <= 1.0, f"palm wave receded too late: {last_t - 2.1:.2f}s"
    assert retriggers == 0, f"lowering palm re-triggered wave {retriggers}x"

    # 2. False triggers: linear walk, vertical oscillation, static palm, and two-hand teleport must NOT trigger
    for name, fn in [
        ("linear", lambda t: [(0.2 + 0.35 * t, 0.45, 0.9)]),
        ("vertical", lambda t: [(0.68, 0.45 + 0.12 * math.sin(2 * math.pi * 2.5 * t), 0.9)]),
        ("static", lambda t: [(0.68, 0.45, 0.9)]),
        ("two_hand_jump", lambda t: [(0.25 if int(t * 15) % 2 == 0 else 0.78, 0.45, 0.9)]),
    ]:
        cur_t[0] = 0.0
        wd_ft = wm.WaveDetector(480, 270, palm_detector=MockPalm(lambda f=fn: f(cur_t[0])))
        prev_g = blank_g.copy()
        prev_g[100:140, 300:340] = 200
        for i in range(30):
            cur_t[0] = i / 15.0
            cur_g = blank_g.copy()
            if i == 0:
                cur_g[100:140, 315:355] = 200
            w, _ = wd_ft.update(prev_g, cur_g, _FB, 200.0 + cur_t[0], bgr_frame=blank_bgr, person_present=True)
            assert not w, f"MockPalm false-triggered on {name} at t={cur_t[0]:.2f}s"
            prev_g = cur_g


if __name__ == "__main__":
    test_engine_lifecycle_and_midnight_rollover()
    test_motion_tracking_and_preview()
    test_ip_allowlist()
    test_wave_detector_triggers_on_oscillation_and_ignores_linear_motion()
    test_wave_recede_timing_after_hand_lowered()
    test_camera_fps_config_and_blur_cache()
    test_latency_tracker_and_synthetic_wave()
    test_blazepalm_anchors_and_one_reversal_wave_tracker()
    print("ALL PYTHON WORKMODE VISION TESTS PASSED")
