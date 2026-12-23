#!/usr/bin/env python3
"""Silent unit tests for jarvis-workmode-vision (no live HA/screen/sound side effects)."""

import datetime as dt
import importlib.util
import json
import tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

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

if __name__ == "__main__":
    test_engine_lifecycle_and_midnight_rollover()
    test_motion_tracking_and_preview()
    test_ip_allowlist()
    test_wave_detector_triggers_on_oscillation_and_ignores_linear_motion()
    print("ALL PYTHON WORKMODE VISION TESTS PASSED")
