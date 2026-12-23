package main

import (
	"os"
	"testing"
	"time"

	"github.com/HuskerMinion/techo5/echod/pkg/addonapi"
)

func TestStateTransitionsAndScreenOffSafety(t *testing.T) {
	st := newState()
	now := time.Date(2026, 12, 20, 9, 15, 0, 0, time.UTC)

	// 1. Initial screenOn is true so home face renders immediately on startup (SetScene never wakes a sleeping screen)
	if !st.shouldAnimate() {
		t.Fatalf("expected shouldAnimate() == true initially so home face renders")
	}

	// Turn screen on via HA event -> defaults to Idle Robot Screensaver
	st.applyHA(addonapi.HAState{Entity: "light.bedroom_jarvis_screen", State: "on"})
	if !st.shouldAnimate() {
		t.Fatalf("expected shouldAnimate() == true when light.bedroom_jarvis_screen is on")
	}
	if got := st.effectiveMode(now); got != modeScreensaver {
		t.Fatalf("expected default modeScreensaver, got %s", got)
	}

	// 2. Enter Work Mode -> switches to modeWork
	st.applyHA(addonapi.HAState{Entity: "input_boolean.jarvis_work_mode_active", State: "on"})
	st.mu.Lock()
	st.vision.Mode = "work"
	st.vision.RemainingS = 1495
	st.vision.TotalS = 1500
	st.vision.FocusState = "FOCUSED"
	st.vision.PersonPresent = true
	st.mu.Unlock()
	if got := st.effectiveMode(now); got != modeWork {
		t.Fatalf("expected modeWork, got %s", got)
	}

	// 3. Forfeit Work Mode -> increments daily forfeit counter & enters forfeit_feedback
	st.applyHA(addonapi.HAState{Entity: "input_boolean.jarvis_work_mode_active", State: "off"})
	st.applyHA(addonapi.HAState{Entity: "input_number.jarvis_work_mode_forfeits_today", State: "1"})
	st.mu.Lock()
	st.vision.Mode = "forfeit_feedback"
	st.vision.ForfeitsToday = 1
	st.mu.Unlock()
	if got := st.effectiveMode(now); got != modeWork {
		t.Fatalf("expected modeWork during forfeit_feedback, got %s", got)
	}
	if st.forfeitsToday != 1 {
		t.Fatalf("expected forfeitsToday == 1, got %d", st.forfeitsToday)
	}

	// 4. Complete 25m -> completedToday increments & enters break
	st.applyHA(addonapi.HAState{Entity: "input_number.jarvis_work_mode_completed_today", State: "1"})
	st.mu.Lock()
	st.vision.Mode = "break"
	st.vision.CompletedToday = 1
	st.vision.BreakRemainingS = 300
	st.mu.Unlock()
	if got := st.effectiveMode(now); got != modeWork {
		t.Fatalf("expected modeWork during break, got %s", got)
	}
	if st.computeEyeOpts(now, modeWork).Mood != MoodHappy {
		t.Fatalf("expected MoodHappy during break")
	}

	// 5. Return to idle -> Idle Robot Screensaver
	st.mu.Lock()
	st.vision.Mode = "idle"
	st.mu.Unlock()
	if got := st.effectiveMode(now); got != modeScreensaver {
		t.Fatalf("expected modeScreensaver when idle, got %s", got)
	}

	// 6. Midnight reset via HA sync -> counters reset to 0
	st.applyHA(addonapi.HAState{Entity: "input_number.jarvis_work_mode_forfeits_today", State: "0"})
	st.applyHA(addonapi.HAState{Entity: "input_number.jarvis_work_mode_completed_today", State: "0"})
	if st.forfeitsToday != 0 || st.completedToday != 0 {
		t.Fatalf("expected 0/0 after midnight reset, got %d/%d", st.forfeitsToday, st.completedToday)
	}

	// 7. Turn screen off -> pauses animation & webcam polling completely
	st.applyHA(addonapi.HAState{Entity: "light.bedroom_jarvis_screen", State: "off"})
	if st.shouldAnimate() {
		t.Fatalf("expected shouldAnimate() == false when screen is off")
	}
}

func TestAllScenesValidTECHO5(t *testing.T) {
	st := newState()
	now := time.Date(2026, 12, 20, 10, 30, 0, 0, time.UTC)

	scenes := map[string]addonapi.Block{
		"screensaver": st.buildScreensaverScene(now),
		"dashboard":   st.buildDashboardScene(now),
		"work_active": func() addonapi.Block {
			st.vision.Mode = "work"
			st.vision.RemainingS = 1480
			st.vision.TotalS = 1500
			st.vision.FocusState = "FOCUSED"
			st.vision.ForfeitsToday = 2
			st.vision.CompletedToday = 1
			return st.buildWorkModeScene(now)
		}(),
		"work_break": func() addonapi.Block {
			st.vision.Mode = "break"
			st.vision.BreakRemainingS = 295
			return st.buildWorkModeScene(now)
		}(),
		"work_forfeit": func() addonapi.Block {
			st.vision.Mode = "forfeit_feedback"
			return st.buildWorkModeScene(now)
		}(),
	}

	for name, sc := range scenes {
		if err := addonapi.ValidScene(addonapi.OnPage, sc, nil); err != nil {
			t.Errorf("scene %q failed TECHO5 ValidScene: %v", name, err)
		}
	}
}

func TestRenderRobotEyesAndSaveSamples(t *testing.T) {
	samples := []struct {
		name string
		opts EyeOpts
	}{
		{"idle", EyeOpts{Width: 480, Height: 240, GazeX: 0.45, GazeY: -0.15, Mood: MoodIdle}},
		{"focused", EyeOpts{Width: 360, Height: 240, GazeX: 0.0, GazeY: 0.0, Mood: MoodFocused, WorkBanner: true}},
		{"distracted", EyeOpts{Width: 360, Height: 240, GazeX: -0.7, GazeY: 0.1, Mood: MoodDistracted, WorkBanner: true}},
		{"happy", EyeOpts{Width: 360, Height: 240, Mood: MoodHappy, WorkBanner: true}},
		{"sad", EyeOpts{Width: 360, Height: 240, Mood: MoodSad, WorkBanner: true}},
	}
	for _, s := range samples {
		jpg, err := RenderRobotEyesJPEG(s.opts)
		if err != nil {
			t.Fatalf("RenderRobotEyesJPEG(%s): %v", s.name, err)
		}
		if len(jpg) < 1000 || len(jpg) > addonapi.MaxImage {
			t.Fatalf("unexpected JPEG size for %s: %d bytes", s.name, len(jpg))
		}
		pngBytes, err := RenderRobotEyesPNG(s.opts)
		if err != nil {
			t.Fatalf("RenderRobotEyesPNG(%s): %v", s.name, err)
		}
		_ = os.WriteFile("/tmp/robot_eyes_"+s.name+".png", pngBytes, 0644)
	}
	bg, err := RenderWorkModeBG()
	if err != nil || len(bg) < 1000 {
		t.Fatalf("RenderWorkModeBG failed: len=%d err=%v", len(bg), err)
	}
}


func TestConceptBTurnPackValidAndWithinBudget(t *testing.T) {
	t0 := time.Now()
	frames, pack, err := buildConceptBTurnPack()
	dur := time.Since(t0)
	if err != nil {
		t.Fatalf("buildConceptBTurnPack failed: %v", err)
	}
	if len(frames) != 36 {
		t.Fatalf("expected 36 frames, got %d", len(frames))
	}
	if len(frames) > addonapi.MaxTurnFrames {
		t.Fatalf("frame count %d exceeds MaxTurnFrames %d", len(frames), addonapi.MaxTurnFrames)
	}
	if pack.Over != addonapi.TurnOverCaptions {
		t.Fatalf("expected default Over=%q, got %q", addonapi.TurnOverCaptions, pack.Over)
	}
	if pack.Place != addonapi.TurnAbove || pack.At != nil {
		t.Fatalf("expected Place=above and At=nil for safe caption clearance, got Place=%q At=%+v", pack.Place, pack.At)
	}
	if err := addonapi.ValidTurnPack(&pack, nil); err != nil {
		t.Fatalf("ValidTurnPack failed: %v", err)
	}

	totalPNG := 0
	totalRAM := 0
	for _, f := range frames {
		w, h, err := addonapi.TurnFrameDimensions(f.png)
		if err != nil {
			t.Fatalf("TurnFrameDimensions(%s): %v", f.name, err)
		}
		if w != turnFrameSize || h != turnFrameSize {
			t.Fatalf("frame %s expected %dx%d, got %dx%d", f.name, turnFrameSize, turnFrameSize, w, h)
		}
		if w > addonapi.MaxTurnFrameSide || h > addonapi.MaxTurnFrameSide {
			t.Fatalf("frame %s exceeds MaxTurnFrameSide %d", f.name, addonapi.MaxTurnFrameSide)
		}
		totalPNG += len(f.png)
		totalRAM += w * h * 4
	}
	if totalRAM > addonapi.MaxTurnBudget {
		t.Fatalf("decoded RAM %d exceeds MaxTurnBudget %d", totalRAM, addonapi.MaxTurnBudget)
	}
	t.Logf("Concept B pack OK: %d frames (%dx%d), png=%d B (%.1f KiB), decodedRAM=%.2f MiB / 12 MiB, render=%s",
		len(frames), turnFrameSize, turnFrameSize, totalPNG, float64(totalPNG)/1024, float64(totalRAM)/(1024*1024), dur.Round(time.Millisecond))
}

func TestGazeInterpolationAndIdleThrottle(t *testing.T) {
	st := newState()
	now := time.Now()

	// Away & centered -> not active (idle 2.5 Hz throttle)
	st.vision = VisionState{PersonPresent: false, GazeX: 0, GazeY: 0}
	if st.isAnimActive(now, modeScreensaver) {
		t.Fatal("expected isAnimActive=false when away and centered")
	}

	// Person appears at GazeX=0.8 -> active (10 Hz) and smoothly converges
	st.vision = VisionState{PersonPresent: true, GazeX: 0.8, GazeY: -0.4}
	if !st.isAnimActive(now, modeScreensaver) {
		t.Fatal("expected isAnimActive=true when person is present")
	}
	sig1 := st.sceneSignature(now, modeScreensaver)
	o1 := st.computeEyeOpts(now, modeScreensaver)
	o2 := st.computeEyeOpts(now.Add(100*time.Millisecond), modeScreensaver)
	o3 := st.computeEyeOpts(now.Add(200*time.Millisecond), modeScreensaver)
	if !(o1.GazeX > 0.3 && o1.GazeX < o2.GazeX && o2.GazeX < o3.GazeX && o3.GazeX <= 0.8) {
		t.Fatalf("expected smooth monotonic gaze convergence toward 0.8, got %.3f -> %.3f -> %.3f", o1.GazeX, o2.GazeX, o3.GazeX)
	}
	// Scene signature must stay unchanged when only gaze moves (PutImage-only fast path)
	sig2 := st.sceneSignature(now.Add(200*time.Millisecond), modeScreensaver)
	if sig1 != sig2 {
		t.Fatalf("expected stable sceneSignature during pure gaze motion, got %q vs %q", sig1, sig2)
	}
}

func TestRenderRobotEyesJPEGPerformance(t *testing.T) {
	opts := EyeOpts{Width: 480, Height: 240, GazeX: 0.35, GazeY: -0.1, Mood: MoodIdle, Phase: 1.2}
	// warmup background cache
	b, err := RenderRobotEyesJPEG(opts)
	if err != nil || len(b) < 500 {
		t.Fatalf("RenderRobotEyesJPEG failed: len=%d err=%v", len(b), err)
	}
	t0 := time.Now()
	const N = 30
	for i := 0; i < N; i++ {
		opts.Phase += 0.1
		if _, err := RenderRobotEyesJPEG(opts); err != nil {
			t.Fatal(err)
		}
	}
	avg := time.Since(t0) / N
	t.Logf("RenderRobotEyesJPEG avg=%s (%.1f max FPS on host), jpeg=%d B", avg, float64(time.Second)/float64(avg), len(b))
}
