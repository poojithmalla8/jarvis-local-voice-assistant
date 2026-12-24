package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"math"
	"net/http"
	"os"
	"strings"
	"time"

	"github.com/HuskerMinion/techo5/echod/pkg/addonapi"
)

type uiMode string

const (
	modeScreensaver uiMode = "screensaver"
	modeDashboard   uiMode = "dashboard"
	modeWork        uiMode = "work"
)

// VisionState mirrors GET http://192.168.1.10:8786/state from jarvis-workmode-vision.service.
type VisionState struct {
	GazeX             float64 `json:"gaze_x"`
	GazeY             float64 `json:"gaze_y"`
	FocusState        string  `json:"focus_state"`
	PersonPresent     bool    `json:"person_present"`
	TrackerSource     string  `json:"tracker_source"`
	WaveDetected      bool    `json:"wave_detected"`
	WaveSide          string  `json:"wave_side"`
	WaveTS            float64 `json:"wave_ts"`
	BlinkSeq          int     `json:"blink_seq"`
	CameraOK          bool    `json:"camera_ok"`
	CameraActive      bool    `json:"camera_active"`
	ScreenOn          bool    `json:"screen_on"`
	FPS               float64 `json:"fps"`
	Mode              string  `json:"mode"`
	RemainingS        int     `json:"remaining_s"`
	TotalS            int     `json:"total_s"`
	BreakRemainingS   int     `json:"break_remaining_s"`
	ForfeitsToday     int     `json:"forfeits_today"`
	CompletedToday    int     `json:"completed_today"`
	FocusSecondsToday int     `json:"focus_seconds_today"`
	TodayDate         string  `json:"today_date"`
	LastEvent         string  `json:"last_event"`
}

// defaultVisionURL can be overridden at build time via -ldflags "-X main.defaultVisionURL=http://<host>:8786".
var defaultVisionURL = "http://192.168.1.10:8786"

func visionBaseURL() string {
	if u := strings.TrimSpace(os.Getenv("JARVIS_VISION_URL")); u != "" {
		return strings.TrimRight(u, "/")
	}
	return strings.TrimRight(defaultVisionURL, "/")
}

func newVisionHTTPClient() *http.Client {
	tr := &http.Transport{
		MaxIdleConns:        4,
		MaxIdleConnsPerHost: 2,
		IdleConnTimeout:     60 * time.Second,
	}
	return &http.Client{
		Transport: tr,
		Timeout:   800 * time.Millisecond,
	}
}

func fetchVisionState(ctx context.Context, hc *http.Client, base string) (VisionState, error) {
	var vs VisionState
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, base+"/state", nil)
	if err != nil {
		return vs, err
	}
	resp, err := hc.Do(req)
	if err != nil {
		return vs, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return vs, fmt.Errorf("vision state HTTP %d", resp.StatusCode)
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, 32<<10)).Decode(&vs); err != nil {
		return vs, err
	}
	return vs, nil
}

func fetchVisionPreview(ctx context.Context, hc *http.Client, base string) ([]byte, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, base+"/preview.jpg", nil)
	if err != nil {
		return nil, err
	}
	resp, err := hc.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("vision preview HTTP %d", resp.StatusCode)
	}
	b, err := io.ReadAll(io.LimitReader(resp.Body, 200<<10))
	if err != nil {
		return nil, err
	}
	if len(b) < 200 {
		return nil, fmt.Errorf("preview too small (%d bytes)", len(b))
	}
	return b, nil
}

func postVisionAction(ctx context.Context, hc *http.Client, base, path string) error {
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, base+path, strings.NewReader("{}"))
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", "application/json")
	resp, err := hc.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	_, _ = io.Copy(io.Discard, resp.Body)
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return fmt.Errorf("vision %s HTTP %d", path, resp.StatusCode)
	}
	return nil
}

func formatMMSS(sec int) string {
	if sec < 0 {
		sec = 0
	}
	return fmt.Sprintf("%02d:%02d", sec/60, sec%60)
}

func (st *state) effectiveMode(now time.Time) uiMode {
	st.mu.Lock()
	defer st.mu.Unlock()
	return st.effectiveModeLocked(now)
}

func (st *state) effectiveModeLocked(now time.Time) uiMode {
	if st.voiceForcesRobotLocked(now) {
		return modeScreensaver
	}
	if st.workActive || st.vision.Mode == "work" || st.vision.Mode == "break" || st.vision.Mode == "forfeit_feedback" {
		return modeWork
	}
	if st.alarmRinging {
		return modeDashboard
	}
	if st.preferredMode == modeDashboard {
		if !st.lastDashboardTouch.IsZero() && now.Sub(st.lastDashboardTouch) > 45*time.Second {
			st.preferredMode = modeScreensaver
			return modeScreensaver
		}
		return modeDashboard
	}
	return modeScreensaver
}

func (st *state) shouldAnimate() bool {
	st.mu.Lock()
	defer st.mu.Unlock()
	// STRICT SLEEP/BEDTIME RULE: never render or poll webcam when Echo Show screen is off!
	return st.screenOn
}

func (st *state) computeEyeOpts(now time.Time, m uiMode) EyeOpts {
	st.mu.Lock()
	defer st.mu.Unlock()

	phase := float64(now.UnixMilli()) / 1000.0
	targetX, targetY := st.vision.GazeX, st.vision.GazeY
	if !st.vision.PersonPresent {
		// Calmly centered when nobody is in frame (NO erratic random wandering)
		targetX = 0
		targetY = 0
	}
	// v0.5.1: robot frames are paced to <=5 Hz while tracking, so interpolate a little more per
	// drawn frame (0.68 instead of 0.58 at 10 Hz) to keep gaze motion snappy.
	const gazeLerp = 0.68
	st.dispGazeX += (targetX - st.dispGazeX) * gazeLerp
	st.dispGazeY += (targetY - st.dispGazeY) * gazeLerp
	if math.Abs(targetX-st.dispGazeX) < 0.004 {
		st.dispGazeX = targetX
	}
	if math.Abs(targetY-st.dispGazeY) < 0.004 {
		st.dispGazeY = targetY
	}
	gx, gy := st.dispGazeX, st.dispGazeY
	waving := st.vision.WaveDetected
	waveSide := st.vision.WaveSide
	if waveSide != "left" && waveSide != "right" {
		waveSide = "right"
	}

	blink := 0.0
	if !st.blinkUntil.IsZero() && now.Before(st.blinkUntil) {
		rem := st.blinkUntil.Sub(now).Seconds()
		p := 1.0 - math.Abs(rem-0.11)/0.11
		blink = clampf(p, 0, 1)
	}

	mood := MoodIdle
	if m == modeScreensaver {
		if v := st.voiceDisplayLocked(now); v != VoiceIdle {
			return EyeOpts{
				Width:      480,
				Height:     240,
				GazeX:      gx,
				GazeY:      gy,
				Blink:      blink,
				Mood:       mood,
				Phase:      phase,
				Voice:      v,
				VoiceStyle: "expressive",
				Loud:       0.35,
			}
		}
	}
	if m == modeWork {
		switch st.vision.Mode {
		case "break":
			mood = MoodHappy
		case "forfeit_feedback":
			mood = MoodSad
		default:
			switch st.vision.FocusState {
			case "FOCUSED":
				mood = MoodFocused
			case "LOOKING_AWAY", "MOVEMENT":
				mood = MoodDistracted
			default:
				mood = MoodAway
			}
		}
	} else {
		if !st.vision.PersonPresent {
			mood = MoodAway
		} else {
			mood = MoodIdle
		}
	}

	if m == modeWork {
		return EyeOpts{
			Width:      320,
			Height:     240,
			GazeX:      gx,
			GazeY:      gy,
			Blink:      blink,
			Mood:       mood,
			Waving:     waving,
			WaveSide:   waveSide,
			Phase:      phase,
			WorkBanner: true,
		}
	}
	return EyeOpts{
		Width:    480,
		Height:   240,
		GazeX:    gx,
		GazeY:    gy,
		Blink:    blink,
		Mood:     mood,
		Waving:   waving,
		WaveSide: waveSide,
		Phase:    phase,
	}
}

func (st *state) buildScreensaverScene(now time.Time) addonapi.Block {
	st.mu.Lock()
	defer st.mu.Unlock()

	timeStr := now.Format("3:04 PM")
	forfeits := max(st.forfeitsToday, st.vision.ForfeitsToday)
	completed := max(st.completedToday, st.vision.CompletedToday)

	pill := fmt.Sprintf("%d forfeits", forfeits)
	if forfeits == 1 {
		pill = "1 forfeit"
	}
	if completed > 0 {
		pill = fmt.Sprintf("%d done • %s", completed, pill)
	}

	slots := []addonapi.Slot{
		addonapi.CanvasSlot("ss_clock", 0.025, 0.025, 0.240, 0.095, addonapi.Block{
			Type:  addonapi.BlockText,
			Size:  "body",
			Bold:  true,
			Align: "start",
			Text:  timeStr,
		}, "#94a3b8"),
		addonapi.CanvasSlot("ss_stats", 0.735, 0.025, 0.240, 0.095, addonapi.Block{
			Type:  addonapi.BlockText,
			Size:  "small",
			Align: "end",
			Text:  pill,
		}, "#64748b"),
		addonapi.CanvasSlot("btn_dashboard", 0.025, 0.865, 0.220, 0.110, addonapi.Block{
			Type:  addonapi.BlockChip,
			ID:    "btn_dashboard",
			Label: "Dashboard",
			Icon:  "mdi:view-dashboard",
		}),
		addonapi.CanvasSlot("btn_work_start", 0.735, 0.865, 0.240, 0.110, addonapi.Block{
			Type:  addonapi.BlockChip,
			ID:    "btn_work_start",
			Label: "Work Mode",
			Icon:  "mdi:timer-outline",
		}),
	}
	return addonapi.Canvas("robot_bg", "saira", slots...)
}

func (st *state) buildWorkModeScene(now time.Time) addonapi.Block {
	st.mu.Lock()
	defer st.mu.Unlock()

	timeStr := now.Format("3:04 PM")
	forfeits := max(st.forfeitsToday, st.vision.ForfeitsToday)
	completed := max(st.completedToday, st.vision.CompletedToday)
	wmMode := st.vision.Mode
	if wmMode == "" || wmMode == "idle" {
		if st.workActive {
			wmMode = "work"
		}
	}

	focusLabel := "FOCUSED"
	focusColor := "#34d399"
	switch wmMode {
	case "break":
		focusLabel = "SESSION COMPLETE!"
		focusColor = "#34d399"
	case "forfeit_feedback":
		focusLabel = "FORFEITED EARLY"
		focusColor = "#fb7185"
	default:
		switch st.vision.FocusState {
		case "FOCUSED":
			focusLabel = "FOCUSED"
			focusColor = "#34d399"
		case "LOOKING_AWAY":
			focusLabel = "LOOKING AWAY"
			focusColor = "#fbbf24"
		case "MOVEMENT":
			focusLabel = "MOVEMENT"
			focusColor = "#38bdf8"
		default:
			focusLabel = "AWAY"
			focusColor = "#fb7185"
		}
	}

	totalS := st.vision.TotalS
	if totalS <= 0 {
		totalS = 1500
	}
	remS := st.vision.RemainingS
	if wmMode == "work" && remS == 0 && st.vision.LastEvent == "" {
		remS = totalS
	}
	timerStr := formatMMSS(remS)
	progress := 1.0 - float64(remS)/float64(totalS)
	if wmMode == "break" {
		timerStr = "BREAK " + formatMMSS(st.vision.BreakRemainingS)
		progress = 1.0 - float64(st.vision.BreakRemainingS)/300.0
	} else if wmMode == "forfeit_feedback" {
		timerStr = "EXITED"
		progress = 0
	}
	progress = clampf(progress, 0, 1)

	forfeitWord := "times"
	if forfeits == 1 {
		forfeitWord = "time"
	}
	footerText := fmt.Sprintf("Forfeited work mode %d %s today  •  %d completed", forfeits, forfeitWord, completed)

	actionBlock := addonapi.Block{
		Type:  addonapi.BlockButton,
		ID:    "btn_work_forfeit",
		Label: "Exit / Forfeit",
		Icon:  "mdi:stop-circle-outline",
	}
	if wmMode == "break" || wmMode == "forfeit_feedback" {
		actionBlock = addonapi.Block{
			Type:  addonapi.BlockButton,
			ID:    "btn_work_start",
			Label: "Another 25m",
			Icon:  "mdi:play-circle-outline",
		}
	}

	slots := []addonapi.Slot{
		addonapi.CanvasSlot("wm_title", 0.025, 0.025, 0.240, 0.085, addonapi.Block{
			Type:  addonapi.BlockText,
			Size:  "body",
			Bold:  true,
			Align: "start",
			Text:  "WORK MODE",
		}, "#38bdf8"),
		addonapi.CanvasSlot("wm_focus", 0.025, 0.125, 0.480, 0.065, addonapi.Block{
			Type:  addonapi.BlockText,
			Size:  "small",
			Bold:  true,
			Align: "center",
			Text:  focusLabel,
		}, focusColor),
		addonapi.CanvasSlot("wm_clock", 0.735, 0.025, 0.240, 0.085, addonapi.Block{
			Type:  addonapi.BlockText,
			Size:  "body",
			Align: "end",
			Text:  timeStr,
		}, "#94a3b8"),
		addonapi.CanvasSlot("wm_eyes", 0.025, 0.195, 0.480, 0.640, addonapi.Block{
			Type: addonapi.BlockImage,
			Name: "wm_eyes",
			Fit:  "contain",
		}),
		addonapi.CanvasSlot("wm_preview", 0.545, 0.140, 0.430, 0.360, addonapi.Block{
			Type: addonapi.BlockImage,
			Name: "wm_preview",
			Fit:  "cover",
		}),
		addonapi.CanvasSlot("wm_timer", 0.545, 0.535, 0.430, 0.125, addonapi.Block{
			Type:  addonapi.BlockText,
			Size:  "title",
			Bold:  true,
			Align: "center",
			Text:  timerStr,
		}, "#f8fafc"),
		addonapi.CanvasSlot("wm_progress", 0.555, 0.665, 0.410, 0.042, addonapi.Block{
			Type:  addonapi.BlockProgress,
			Value: &progress,
		}),
		addonapi.CanvasSlot("wm_action", 0.575, 0.722, 0.370, 0.105, actionBlock),
		addonapi.CanvasSlot("wm_footer", 0.025, 0.875, 0.950, 0.095, addonapi.Block{
			Type:  addonapi.BlockText,
			Size:  "small",
			Bold:  true,
			Align: "center",
			Text:  footerText,
		}, "#cbd5e1"),
	}

	return addonapi.Canvas("wm_bg", "saira", slots...)
}

// isAnimActive reports whether the robot needs full 10 Hz updates (person present, waving,
// blinking, gaze still settling, or Work Mode active) vs calm 2.5 Hz away breathing.
func (st *state) isAnimActive(now time.Time, m uiMode) bool {
	st.mu.Lock()
	defer st.mu.Unlock()
	if m == modeWork || st.vision.PersonPresent || st.vision.WaveDetected {
		return true
	}
	if st.voiceBusyLocked(now) {
		return true
	}
	if !st.blinkUntil.IsZero() && now.Before(st.blinkUntil) {
		return true
	}
	if math.Abs(st.dispGazeX) >= 0.005 || math.Abs(st.dispGazeY) >= 0.005 {
		return true
	}
	return false
}

// sceneSignature captures the non-image Canvas text/layout fields so PutImage frames can
// skip redundant SetScene RPCs when only the robot image pixels changed.
func (st *state) sceneSignature(now time.Time, m uiMode) string {
	st.mu.Lock()
	defer st.mu.Unlock()
	minStr := now.Format("15:04")
	switch m {
	case modeScreensaver:
		forfeits := max(st.forfeitsToday, st.vision.ForfeitsToday)
		completed := max(st.completedToday, st.vision.CompletedToday)
		return fmt.Sprintf("ss|%s|%d|%d", minStr, forfeits, completed)
	case modeWork:
		forfeits := max(st.forfeitsToday, st.vision.ForfeitsToday)
		completed := max(st.completedToday, st.vision.CompletedToday)
		return fmt.Sprintf("wm|%s|%s|%s|%d|%d|%d|%d", minStr, st.vision.Mode, st.vision.FocusState, st.vision.RemainingS, st.vision.BreakRemainingS, forfeits, completed)
	default:
		return fmt.Sprintf("db|%s|%s|%s|%d|%d|%d|%t|%t", minStr, st.temp, st.condition, st.steps, st.calories, st.todoCount, st.lightsOn, st.alarmRinging)
	}
}
