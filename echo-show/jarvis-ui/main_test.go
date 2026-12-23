package main

import (
	"os"
	"strings"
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

func TestNoTurnPackUploadInSource(t *testing.T) {
	// v0.5.0 renders Concept B poses on the live home-page robot; no turn pack is built or uploaded.
	for _, f := range []string{"main.go", "robot_voice.go"} {
		b, err := os.ReadFile(f)
		if err != nil {
			t.Fatal(err)
		}
		for _, bad := range []string{"PutTurnFrame", "SetTurnPack", "buildConceptBTurnPack", "uploadTurnPack"} {
			if strings.Contains(string(b), bad) {
				t.Fatalf("%s still references %s", f, bad)
			}
		}
	}
	b, _ := os.ReadFile("main.go")
	if !strings.Contains(string(b), "ClearTurnPack") || !strings.Contains(string(b), "WatchVoice()") {
		t.Fatal("main.go must clear the old turn pack and watch voice.events")
	}
	m, _ := os.ReadFile("addon.json")
	if !strings.Contains(string(m), `"voice.events"`) || !strings.Contains(string(m), `"version": "0.5.0"`) {
		t.Fatal("addon.json must be 0.5.0 with voice.events")
	}
	if strings.Contains(string(m), "voice.transcripts") {
		t.Fatal("voice.transcripts is not needed: TECHO5 draws captions itself")
	}
}

func TestVoiceEventTransitions(t *testing.T) {
	st := newState()
	now := time.Now()
	disp := func(at time.Time) VoiceState {
		st.mu.Lock()
		defer st.mu.Unlock()
		return st.voiceDisplayLocked(at)
	}
	if disp(now) != VoiceIdle {
		t.Fatal("start idle")
	}
	st.onVoiceEvent(addonapi.VoiceListening, now)
	if disp(now) != VoiceListening {
		t.Fatalf("listening: got %s", disp(now))
	}
	if !st.isAnimActive(now, modeScreensaver) {
		t.Fatal("isAnimActive must be true during listening (even with nobody in frame)")
	}
	if o := st.computeEyeOpts(now, modeScreensaver); o.Voice != VoiceListening || o.VoiceStyle != "expressive" {
		t.Fatalf("home robot opts should carry Concept B listening pose, got %+v", o)
	}
	st.onVoiceEvent(addonapi.VoiceThinking, now.Add(2*time.Second))
	if disp(now.Add(2*time.Second)) != VoiceThinking {
		t.Fatal("thinking")
	}
	st.onVoiceEvent(addonapi.VoiceReplying, now.Add(4*time.Second))
	if disp(now.Add(4*time.Second)) != VoiceSpeaking {
		t.Fatal("replying -> speaking")
	}
	end := now.Add(9 * time.Second)
	st.onVoiceEvent(addonapi.VoiceIdle, end)
	if disp(end.Add(500*time.Millisecond)) != VoiceDone {
		t.Fatal("expected brief done smile after reply")
	}
	if !st.isAnimActive(end.Add(500*time.Millisecond), modeScreensaver) {
		t.Fatal("isAnimActive during done smile")
	}
	st.mu.Lock()
	st.voiceTickLocked(end.Add(1300 * time.Millisecond))
	st.mu.Unlock()
	if disp(end.Add(1300*time.Millisecond)) != VoiceIdle {
		t.Fatal("done smile should end after ~1.2 s")
	}

	// Cancelled while listening: straight back to idle, no done smile.
	t2 := end.Add(5 * time.Second)
	st.onVoiceEvent(addonapi.VoiceListening, t2)
	st.onVoiceEvent(addonapi.VoiceIdle, t2.Add(time.Second))
	if disp(t2.Add(time.Second)) != VoiceIdle {
		t.Fatal("cancelled listening should return to idle")
	}
}

func TestVoiceAutoSwitchAndRestore(t *testing.T) {
	now := time.Now()

	// From Dashboard -> robot home page -> back to Dashboard after done smile.
	st := newState()
	st.preferredMode = modeDashboard
	st.lastDashboardTouch = now
	st.onVoiceEvent(addonapi.VoiceListening, now)
	if m := st.effectiveMode(now); m != modeScreensaver {
		t.Fatalf("expected robot home page during turn, got %s", m)
	}
	st.onVoiceEvent(addonapi.VoiceThinking, now.Add(time.Second))
	st.onVoiceEvent(addonapi.VoiceReplying, now.Add(2*time.Second))
	end := now.Add(6 * time.Second)
	st.onVoiceEvent(addonapi.VoiceIdle, end)
	if m := st.effectiveMode(end.Add(300 * time.Millisecond)); m != modeScreensaver {
		t.Fatalf("robot should stay through done smile, got %s", m)
	}
	st.mu.Lock()
	st.voiceTickLocked(end.Add(1300 * time.Millisecond))
	st.mu.Unlock()
	if m := st.effectiveMode(end.Add(1300 * time.Millisecond)); m != modeDashboard {
		t.Fatalf("expected Dashboard restored after turn, got %s", m)
	}

	// From Work Mode -> robot home page -> back to Work Mode.
	st = newState()
	st.workActive = true
	st.onVoiceEvent(addonapi.VoiceListening, now)
	if m := st.effectiveMode(now); m != modeScreensaver {
		t.Fatalf("expected robot home page during turn from Work Mode, got %s", m)
	}
	st.onVoiceEvent(addonapi.VoiceIdle, now.Add(2*time.Second)) // cancelled: no smile
	if m := st.effectiveMode(now.Add(2 * time.Second)); m != modeWork {
		t.Fatalf("expected Work Mode restored, got %s", m)
	}

	// User taps Dashboard during the turn: respect the tap, stay on Dashboard afterwards.
	st = newState()
	st.onVoiceEvent(addonapi.VoiceListening, now) // woke on robot page
	st.mu.Lock()
	st.noteVoiceTapLocked(now.Add(time.Second))
	st.preferredMode = modeDashboard
	st.lastDashboardTouch = now.Add(time.Second)
	st.mu.Unlock()
	if m := st.effectiveMode(now.Add(time.Second)); m != modeDashboard {
		t.Fatalf("a tap during the turn should show the tapped page right away, got %s", m)
	}
	st.onVoiceEvent(addonapi.VoiceReplying, now.Add(2*time.Second))
	st.onVoiceEvent(addonapi.VoiceIdle, now.Add(3*time.Second))
	st.mu.Lock()
	st.voiceTickLocked(now.Add(5 * time.Second))
	st.mu.Unlock()
	if m := st.effectiveMode(now.Add(5 * time.Second)); m != modeDashboard {
		t.Fatalf("tap should be respected after turn, got %s", m)
	}

	// Tap during a turn that began on Dashboard, choosing the robot page: stay on robot.
	st = newState()
	st.preferredMode = modeDashboard
	st.lastDashboardTouch = now
	st.onVoiceEvent(addonapi.VoiceListening, now)
	st.mu.Lock()
	st.noteVoiceTapLocked(now.Add(time.Second))
	st.preferredMode = modeScreensaver
	st.mu.Unlock()
	st.onVoiceEvent(addonapi.VoiceReplying, now.Add(2*time.Second))
	st.onVoiceEvent(addonapi.VoiceIdle, now.Add(3*time.Second))
	st.mu.Lock()
	st.voiceTickLocked(now.Add(5 * time.Second))
	st.mu.Unlock()
	if m := st.effectiveMode(now.Add(5 * time.Second)); m != modeScreensaver {
		t.Fatalf("tap to robot should be respected, got %s", m)
	}

	// Already on robot page: stays there.
	st = newState()
	st.onVoiceEvent(addonapi.VoiceListening, now)
	st.onVoiceEvent(addonapi.VoiceReplying, now.Add(time.Second))
	st.onVoiceEvent(addonapi.VoiceIdle, now.Add(2*time.Second))
	st.mu.Lock()
	st.voiceTickLocked(now.Add(4 * time.Second))
	st.mu.Unlock()
	if m := st.effectiveMode(now.Add(4 * time.Second)); m != modeScreensaver {
		t.Fatalf("robot page should stay, got %s", m)
	}
}

func TestVoiceMoodRenderSpeed(t *testing.T) {
	for _, v := range []VoiceState{VoiceIdle, VoiceListening, VoiceThinking, VoiceSpeaking, VoiceDone, VoiceFailed} {
		opts := EyeOpts{Width: 480, Height: 240, GazeX: 0.3, GazeY: -0.1, Mood: MoodIdle, Phase: 0.8, Voice: v, VoiceStyle: "expressive", Loud: 0.35}
		_, _ = RenderRobotEyesJPEG(opts)
		t0 := time.Now()
		const n = 20
		for i := 0; i < n; i++ {
			if b, err := RenderRobotEyesJPEG(opts); err != nil || len(b) < 1000 {
				t.Fatalf("render %s failed: %v", v, err)
			}
		}
		per := time.Since(t0) / n
		t.Logf("RenderRobotEyesJPEG 480x240 voice=%-9q %s/frame (amd64)", v, per.Round(time.Microsecond))
		if per > 60*time.Millisecond {
			t.Fatalf("render %s too slow: %s", v, per)
		}
	}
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
