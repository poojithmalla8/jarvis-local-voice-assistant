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
