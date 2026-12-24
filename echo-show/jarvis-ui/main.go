package main

import (
	"context"
	"embed"
	"fmt"
	"log"
	"math"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/HuskerMinion/techo5/echod/pkg/addonapi"
)

//go:embed assets/*
var assets embed.FS

type state struct {
	mu sync.Mutex

	temp          string
	condition     string
	todoCount     int
	todoItems     []string
	steps         int
	stepsGoal     int
	calories      int
	caloriesGoal  int
	lastMeal      string
	pushups       bool
	squats        bool
	situps        bool
	run           bool
	alarmEnabled  bool
	alarmRinging  bool
	alarmQ        string
	alarmTime     string
	lightsOn      bool
	healthCompact string

	// Work Mode + Idle Robot Screensaver state
	screenOn           bool
	workActive         bool
	forfeitsToday      int
	completedToday     int
	workStatus         string
	vision             VisionState
	preferredMode      uiMode
	lastDashboardTouch time.Time
	blinkUntil         time.Time
	lastBlinkSeq       int
	nextAutoBlink      time.Time
	prevVisionMode     string
	dispGazeX          float64
	dispGazeY          float64
	lastSceneSig       string

	bgPeriod string
	wmBGSet  bool

	// v0.5.0 in-place voice expressions (voice_turn.go)
	vt voiceTurn
}

func newState() *state {
	return &state{
		temp:          "--",
		condition:     "San Jose",
		stepsGoal:     12000,
		caloriesGoal:  2200,
		lastMeal:      "None logged yet",
		alarmTime:     "08:30",
		healthCompact: "Sleep -- • 0m active",
		screenOn:      true,
		preferredMode: modeScreensaver,
		nextAutoBlink: time.Now().Add(4 * time.Second),
	}
}

func periodFor(t time.Time) string {
	h := t.Hour()
	switch {
	case h >= 5 && h < 12:
		return "morning"
	case h >= 12 && h < 17:
		return "afternoon"
	case h >= 17 && h < 21:
		return "evening"
	default:
		return "night"
	}
}

func bgFileFor(period string) string {
	switch period {
	case "morning":
		return "assets/bg_morning.jpg"
	case "afternoon":
		return "assets/bg_afternoon.jpg"
	case "evening":
		return "assets/bg_evening.jpg"
	default:
		return "assets/bg_night.jpg"
	}
}

func formatInt(n int) string {
	s := strconv.Itoa(n)
	if len(s) <= 3 {
		return s
	}
	var b strings.Builder
	rem := len(s) % 3
	if rem > 0 {
		b.WriteString(s[:rem])
	}
	for i := rem; i < len(s); i += 3 {
		if b.Len() > 0 {
			b.WriteByte(',')
		}
		b.WriteString(s[i : i+3])
	}
	return b.String()
}

func parseNum(s string, fallback int) int {
	s = strings.TrimSpace(s)
	if s == "" || s == "unknown" || s == "unavailable" {
		return fallback
	}
	if f, err := strconv.ParseFloat(s, 64); err == nil {
		return int(math.Round(f))
	}
	return fallback
}

func formatAlarmTime(s string) string {
	s = strings.TrimSpace(s)
	if s == "" || s == "unknown" || s == "unavailable" {
		return "8:30 AM"
	}
	parts := strings.Split(s, ":")
	if len(parts) < 2 {
		return s
	}
	h, err1 := strconv.Atoi(parts[0])
	m, err2 := strconv.Atoi(parts[1])
	if err1 != nil || err2 != nil {
		return s
	}
	ampm := "AM"
	if h >= 12 {
		ampm = "PM"
		if h > 12 {
			h -= 12
		}
	}
	if h == 0 {
		h = 12
	}
	return fmt.Sprintf("%d:%02d %s", h, m, ampm)
}

func (st *state) applyHA(ev addonapi.HAState) bool {
	st.mu.Lock()
	defer st.mu.Unlock()

	v := strings.TrimSpace(ev.State)
	switch {
	case ev.Entity == "sensor.san_jose_temperature":
		if v != "" && v != "unknown" && v != "unavailable" {
			if f, err := strconv.ParseFloat(v, 64); err == nil {
				st.temp = strconv.Itoa(int(math.Round(f)))
			} else {
				st.temp = v
			}
			return true
		}
	case ev.Entity == "sensor.san_jose_weather_condition":
		if v != "" && v != "unknown" && v != "unavailable" {
			st.condition = v
			return true
		}
	case ev.Entity == "sensor.jarvis_todo_summary" && ev.Attribute == "":
		st.todoCount = parseNum(v, 0)
		return true
	case ev.Entity == "sensor.jarvis_todo_summary" && ev.Attribute == "items_pipe":
		if v == "" || v == "unknown" || v == "unavailable" {
			st.todoItems = nil
		} else {
			parts := strings.Split(v, "||")
			out := make([]string, 0, len(parts))
			for _, p := range parts {
				p = strings.TrimSpace(p)
				if p != "" {
					out = append(out, p)
				}
			}
			st.todoItems = out
		}
		return true
	case ev.Entity == "input_number.jarvis_steps":
		st.steps = parseNum(v, 0)
		return true
	case ev.Entity == "input_number.jarvis_steps_goal":
		g := parseNum(v, 12000)
		if g > 0 {
			st.stepsGoal = g
		}
		return true
	case ev.Entity == "input_number.jarvis_calories":
		st.calories = parseNum(v, 0)
		return true
	case ev.Entity == "input_number.jarvis_calories_goal":
		g := parseNum(v, 2200)
		if g > 0 {
			st.caloriesGoal = g
		}
		return true
	case ev.Entity == "input_text.jarvis_last_meal":
		if v != "" && v != "unknown" && v != "unavailable" {
			st.lastMeal = v
		}
		return true
	case ev.Entity == "input_boolean.jarvis_quest_pushups":
		st.pushups = (v == "on")
		return true
	case ev.Entity == "input_boolean.jarvis_quest_squats":
		st.squats = (v == "on")
		return true
	case ev.Entity == "input_boolean.jarvis_quest_situps":
		st.situps = (v == "on")
		return true
	case ev.Entity == "input_boolean.jarvis_quest_run":
		st.run = (v == "on")
		return true
	case ev.Entity == "input_boolean.jarvis_alarm_enabled":
		st.alarmEnabled = (v == "on")
		return true
	case ev.Entity == "input_boolean.jarvis_alarm_ringing":
		st.alarmRinging = (v == "on")
		return true
	case ev.Entity == "input_text.jarvis_alarm_question":
		st.alarmQ = v
		return true
	case ev.Entity == "input_datetime.jarvis_alarm_time":
		if v != "" && v != "unknown" && v != "unavailable" {
			st.alarmTime = v
		}
		return true
	case ev.Entity == "binary_sensor.jarvis_bedroom_lights_on":
		st.lightsOn = (v == "on")
		return true
	case ev.Entity == "sensor.jarvis_health_compact":
		if v != "" && v != "unknown" && v != "unavailable" {
			st.healthCompact = v
			return true
		}
	case ev.Entity == "light.bedroom_jarvis_screen":
		st.screenOn = (v == "on")
		return true
	case ev.Entity == "input_boolean.jarvis_work_mode_active":
		st.workActive = (v == "on")
		return true
	case ev.Entity == "input_number.jarvis_work_mode_forfeits_today":
		st.forfeitsToday = parseNum(v, 0)
		return true
	case ev.Entity == "input_number.jarvis_work_mode_completed_today":
		st.completedToday = parseNum(v, 0)
		return true
	case ev.Entity == "input_text.jarvis_work_mode_status":
		if v != "" && v != "unknown" && v != "unavailable" {
			st.workStatus = v
			return true
		}
	}
	return false
}

func truncate(s string, maxChars int) string {
	r := []rune(s)
	if len(r) <= maxChars {
		return s
	}
	return string(r[:maxChars-1]) + "…"
}

func (st *state) buildScene(now time.Time) addonapi.Block {
	switch st.effectiveMode(now) {
	case modeWork:
		return st.buildWorkModeScene(now)
	case modeScreensaver:
		return st.buildScreensaverScene(now)
	default:
		return st.buildDashboardScene(now)
	}
}

func (st *state) buildDashboardScene(now time.Time) addonapi.Block {
	st.mu.Lock()
	defer st.mu.Unlock()

	timeStr := now.Format("3:04 PM")
	dateStr := strings.ToUpper(now.Format("Mon, Jan 2"))

	tempStr := st.temp + "°F"
	if st.temp == "--" {
		tempStr = "--°F"
	}
	weatherStr := "San Jose • " + st.condition

	todoBlocks := make([]addonapi.Block, 0, 5)
	shown := len(st.todoItems)
	if shown > 4 {
		shown = 4
	}
	for i := 0; i < shown; i++ {
		todoBlocks = append(todoBlocks, addonapi.Block{
			Type:  addonapi.BlockButton,
			ID:    fmt.Sprintf("todo_%d", i),
			Label: truncate(st.todoItems[i], 28),
			Icon:  "mdi:checkbox-blank-circle-outline",
		})
	}
	if len(st.todoItems) == 0 {
		todoBlocks = append(todoBlocks, addonapi.Block{
			Type:  addonapi.BlockText,
			Size:  "body",
			Align: "center",
			Text:  "All clear for today!",
		})
	} else if st.todoCount > shown {
		todoBlocks = append(todoBlocks, addonapi.Block{
			Type:  addonapi.BlockText,
			Size:  "small",
			Align: "center",
			Text:  fmt.Sprintf("+%d more tasks", st.todoCount-shown),
		})
	}

	todoHeader := fmt.Sprintf("DAILY TO-DO (%d)", st.todoCount)

	stepsRatio := clampf(float64(st.steps)/float64(max(1, st.stepsGoal)), 0, 1)
	doneQuests := 0
	for _, b := range []bool{st.pushups, st.squats, st.situps, st.run} {
		if b {
			doneQuests++
		}
	}
	questHeader := fmt.Sprintf("DAILY QUEST (%d/4)", doneQuests)
	stepsGoalStr := formatInt(st.stepsGoal)
	if st.stepsGoal%1000 == 0 {
		stepsGoalStr = fmt.Sprintf("%dk", st.stepsGoal/1000)
	}
	stepsLabel := fmt.Sprintf("%s / %s steps", formatInt(st.steps), stepsGoalStr)

	calRatio := clampf(float64(st.calories)/float64(max(1, st.caloriesGoal)), 0, 1)
	calLabel := fmt.Sprintf("%s / %s kcal", formatInt(st.calories), formatInt(st.caloriesGoal))
	mealText := "Last: " + truncate(st.lastMeal, 34)

	alarmLabel := "Alarm " + formatAlarmTime(st.alarmTime)
	if !st.alarmEnabled && !st.alarmRinging {
		alarmLabel += " (Off)"
	}
	if st.alarmRinging {
		q := st.alarmQ
		if q == "" {
			q = "Solve"
		}
		alarmLabel = "ALARM: " + q + " = ?"
	}

	lightsLabel := "Lights"
	if st.lightsOn {
		lightsLabel = "Lights: ON"
	}

	slots := []addonapi.Slot{
		addonapi.CanvasSlot("clock_time", 0.025, 0.025, 0.240, 0.100, addonapi.Block{
			Type:  addonapi.BlockText,
			Size:  "title",
			Bold:  true,
			Align: "start",
			Text:  timeStr,
		}, "#f8fafc"),
		addonapi.CanvasSlot("clock_date", 0.025, 0.125, 0.31, 0.060, addonapi.Block{
			Type:  addonapi.BlockText,
			Size:  "small",
			Align: "start",
			Text:  dateStr,
		}, "#cbd5e1"),
		addonapi.CanvasSlot("weather_temp", 0.735, 0.025, 0.240, 0.100, addonapi.Block{
			Type:  addonapi.BlockText,
			Size:  "title",
			Bold:  true,
			Align: "end",
			Text:  tempStr,
		}, "#38bdf8"),
		addonapi.CanvasSlot("weather_cond", 0.665, 0.125, 0.31, 0.060, addonapi.Block{
			Type:  addonapi.BlockText,
			Size:  "small",
			Align: "end",
			Text:  weatherStr,
		}, "#cbd5e1"),
		addonapi.CanvasSlot("todo_hdr", 0.030, 0.225, 0.345, 0.062, addonapi.Block{
			Type:  addonapi.BlockText,
			Size:  "small",
			Bold:  true,
			Align: "start",
			Text:  todoHeader,
		}, "#38bdf8"),
		addonapi.CanvasSlot("todo_list", 0.026, 0.292, 0.354, 0.545, addonapi.Block{
			Type:    addonapi.BlockList,
			Spacing: "small",
			Sections: []addonapi.Section{
				{Items: todoBlocks},
			},
		}),
		addonapi.CanvasSlot("quest_hdr", 0.415, 0.225, 0.260, 0.062, addonapi.Block{
			Type:  addonapi.BlockText,
			Size:  "small",
			Bold:  true,
			Align: "start",
			Text:  questHeader,
		}, "#a78bfa"),
		addonapi.CanvasSlot("steps_txt", 0.415, 0.292, 0.260, 0.070, addonapi.Block{
			Type:  addonapi.BlockText,
			Size:  "body",
			Bold:  true,
			Align: "start",
			Text:  stepsLabel,
		}, "#f8fafc"),
		addonapi.CanvasSlot("steps_bar", 0.415, 0.365, 0.260, 0.046, addonapi.Block{
			Type:  addonapi.BlockProgress,
			Value: &stepsRatio,
		}),
		addonapi.CanvasSlot("health_txt", 0.415, 0.422, 0.260, 0.056, addonapi.Block{
			Type:  addonapi.BlockText,
			Size:  "small",
			Align: "start",
			Text:  st.healthCompact,
		}, "#cbd5e1"),
		addonapi.CanvasSlot("q_pushups", 0.414, 0.495, 0.126, 0.142, addonapi.Block{
			Type:     addonapi.BlockChip,
			ID:       "q_pushups",
			Label:    "Push",
			Selected: st.pushups,
		}),
		addonapi.CanvasSlot("q_squats", 0.549, 0.495, 0.126, 0.142, addonapi.Block{
			Type:     addonapi.BlockChip,
			ID:       "q_squats",
			Label:    "Squat",
			Selected: st.squats,
		}),
		addonapi.CanvasSlot("q_situps", 0.414, 0.665, 0.126, 0.142, addonapi.Block{
			Type:     addonapi.BlockChip,
			ID:       "q_situps",
			Label:    "Sit-up",
			Selected: st.situps,
		}),
		addonapi.CanvasSlot("q_run", 0.549, 0.665, 0.126, 0.142, addonapi.Block{
			Type:     addonapi.BlockChip,
			ID:       "q_run",
			Label:    "Run",
			Selected: st.run,
		}),
		addonapi.CanvasSlot("cal_hdr", 0.713, 0.225, 0.258, 0.062, addonapi.Block{
			Type:  addonapi.BlockText,
			Size:  "small",
			Bold:  true,
			Align: "start",
			Text:  "FOOD & CALORIES",
		}, "#fb923c"),
		addonapi.CanvasSlot("cal_txt", 0.713, 0.292, 0.258, 0.070, addonapi.Block{
			Type:  addonapi.BlockText,
			Size:  "body",
			Bold:  true,
			Align: "start",
			Text:  calLabel,
		}, "#f8fafc"),
		addonapi.CanvasSlot("cal_bar", 0.713, 0.368, 0.258, 0.048, addonapi.Block{
			Type:  addonapi.BlockProgress,
			Value: &calRatio,
		}),
		addonapi.CanvasSlot("meal_txt", 0.713, 0.440, 0.258, 0.175, addonapi.Block{
			Type:     addonapi.BlockText,
			Size:     "small",
			Align:    "start",
			MaxLines: 2,
			Text:     mealText,
		}, "#cbd5e1"),
		addonapi.CanvasSlot("cal_250", 0.713, 0.655, 0.123, 0.155, addonapi.Block{
			Type:  addonapi.BlockButton,
			ID:    "cal_250",
			Label: "+250",
		}),
		addonapi.CanvasSlot("cal_500", 0.846, 0.655, 0.123, 0.155, addonapi.Block{
			Type:  addonapi.BlockButton,
			ID:    "cal_500",
			Label: "+500",
		}),
		// Bottom Quick Controls Strip
		addonapi.CanvasSlot("btn_lights", 0.018, 0.870, 0.210, 0.115, addonapi.Block{
			Type:     addonapi.BlockChip,
			ID:       "btn_lights",
			Label:    lightsLabel,
			Icon:     "mdi:lightbulb",
			Selected: st.lightsOn,
		}),
		addonapi.CanvasSlot("btn_work_start", 0.240, 0.870, 0.210, 0.115, addonapi.Block{
			Type:  addonapi.BlockButton,
			ID:    "btn_work_start",
			Label: "Work Mode",
			Icon:  "mdi:timer-outline",
		}),
		addonapi.CanvasSlot("btn_screensaver", 0.462, 0.870, 0.175, 0.115, addonapi.Block{
			Type:  addonapi.BlockChip,
			ID:    "btn_screensaver",
			Label: "Robot",
			Icon:  "mdi:robot-happy-outline",
		}),
		addonapi.CanvasSlot("btn_alarm", 0.650, 0.870, 0.332, 0.115, addonapi.Block{
			Type:     addonapi.BlockChip,
			ID:       "btn_alarm",
			Label:    alarmLabel,
			Icon:     "mdi:alarm",
			Selected: st.alarmEnabled || st.alarmRinging,
		}),
	}

	return addonapi.Canvas("bg", "saira", slots...)
}

func seedHA(ctx context.Context, c *addonapi.Client, st *state) {
	refs := [][2]string{
		{"sensor.san_jose_temperature", ""},
		{"sensor.san_jose_weather_condition", ""},
		{"sensor.jarvis_todo_summary", ""},
		{"sensor.jarvis_todo_summary", "items_pipe"},
		{"input_number.jarvis_steps", ""},
		{"input_number.jarvis_steps_goal", ""},
		{"input_number.jarvis_calories", ""},
		{"input_number.jarvis_calories_goal", ""},
		{"input_text.jarvis_last_meal", ""},
		{"input_boolean.jarvis_quest_pushups", ""},
		{"input_boolean.jarvis_quest_squats", ""},
		{"input_boolean.jarvis_quest_situps", ""},
		{"input_boolean.jarvis_quest_run", ""},
		{"input_boolean.jarvis_alarm_enabled", ""},
		{"input_boolean.jarvis_alarm_ringing", ""},
		{"input_text.jarvis_alarm_question", ""},
		{"input_datetime.jarvis_alarm_time", ""},
		{"binary_sensor.jarvis_bedroom_lights_on", ""},
		{"sensor.jarvis_health_compact", ""},
		{"light.bedroom_jarvis_screen", ""},
		{"input_boolean.jarvis_work_mode_active", ""},
		{"input_number.jarvis_work_mode_forfeits_today", ""},
		{"input_number.jarvis_work_mode_completed_today", ""},
		{"input_text.jarvis_work_mode_status", ""},
	}
	for _, r := range refs {
		hs, err := c.HAGet(ctx, r[0], r[1])
		if err != nil {
			log.Printf("HAGet(%s,%s): %v", r[0], r[1], err)
			continue
		}
		if hs.Known {
			st.applyHA(hs)
		}
	}
}

func main() {
	log.SetFlags(log.LstdFlags | log.Lshortfile)
	sock := os.Getenv("TECHO5_ADDON_API")
	if sock == "" {
		sock = os.Getenv("TECHO5_API")
	}
	if sock == "" {
		log.Fatal("TECHO5_ADDON_API not set")
	}

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	if loc, err := time.LoadLocation("America/Los_Angeles"); err == nil {
		time.Local = loc
	}

	for {
		if err := run(ctx, sock); err != nil {
			log.Printf("session ended: %v", err)
		}
		select {
		case <-ctx.Done():
			return
		case <-time.After(3 * time.Second):
		}
	}
}

func run(ctx context.Context, sock string) error {
	c, err := addonapi.Dial(ctx, sock)
	if err != nil {
		return fmt.Errorf("dial: %w", err)
	}
	defer c.Close()

	st := newState()
	screenCh := c.WatchScreen()
	vBase := visionBaseURL()
	hc := newVisionHTTPClient()

	seedHA(ctx, c, st)

	putBG := func(now time.Time) error {
		p := periodFor(now)
		st.mu.Lock()
		same := (st.bgPeriod == p)
		st.mu.Unlock()
		if same {
			return nil
		}
		b, err := assets.ReadFile(bgFileFor(p))
		if err != nil {
			return err
		}
		if _, err := putImageT(ctx, c, "bg", b); err != nil {
			return err
		}
		st.mu.Lock()
		st.bgPeriod = p
		st.mu.Unlock()
		return nil
	}

	ensureWorkBG := func() error {
		st.mu.Lock()
		done := st.wmBGSet
		st.mu.Unlock()
		if done {
			return nil
		}
		b, err := RenderWorkModeBG()
		if err != nil {
			return err
		}
		if _, err := putImageT(ctx, c, "wm_bg", b); err != nil {
			return err
		}
		// Seed initial placeholder preview so wm_preview slot is always valid
		if initEyes, err := RenderRobotEyesJPEG(EyeOpts{Width: 360, Height: 240, Mood: MoodFocused, WorkBanner: true}); err == nil {
			_, _ = putImageT(ctx, c, "wm_eyes", initEyes)
		}
		if prev, err := fetchVisionPreview(ctx, hc, vBase); err == nil {
			_, _ = putImageT(ctx, c, "wm_preview", prev)
		} else if ph, err := RenderRobotEyesJPEG(EyeOpts{Width: 280, Height: 168, Mood: MoodAway}); err == nil {
			_, _ = putImageT(ctx, c, "wm_preview", ph)
		}
		st.mu.Lock()
		st.wmBGSet = true
		st.mu.Unlock()
		return nil
	}

	// Keep-awake hold manager for Work Mode
	var awakeHandle string
	var awakeRenewAt time.Time
	syncAwake := func(need bool) {
		now := time.Now()
		if need {
			if awakeHandle == "" {
				if aw, err := c.HoldAwake(ctx, 15*time.Minute); err == nil {
					awakeHandle = aw.Handle
					awakeRenewAt = now.Add(10 * time.Minute)
				}
			} else if now.After(awakeRenewAt) {
				if aw, err := c.RenewAwake(ctx, awakeHandle, 15*time.Minute); err == nil {
					awakeHandle = aw.Handle
					awakeRenewAt = now.Add(10 * time.Minute)
				}
			}
		} else if awakeHandle != "" {
			_ = c.ReleaseAwake(ctx, awakeHandle)
			awakeHandle = ""
		}
	}
	defer syncAwake(false)

	// v0.5.1: one pacer for every robot image upload (see frame_pacer.go).
	pacer := &framePacer{}
	var paceLogAt time.Time

	// robotPaceNow picks the cap for the current situation.
	robotPaceNow := func(now time.Time) time.Duration {
		st.mu.Lock()
		defer st.mu.Unlock()
		return robotPaceInterval(st.voiceBusyLocked(now), st.vision.PersonPresent, st.vision.WaveDetected)
	}

	// drawRobot renders and uploads one robot frame for the screensaver / Work Mode robot, subject
	// to the unified pacer. It returns false when the frame was deferred (cap) or skipped (unchanged).
	drawRobot := func(now time.Time, mode uiMode) bool {
		if !pacer.ready(now, robotPaceNow(now)) {
			pacer.paced++
			return false
		}
		opts := st.computeEyeOpts(now, mode)
		key := robotKeyFor(opts)
		if !pacer.changed(key) {
			pacer.skipped++
			return false
		}
		img, err := RenderRobotEyesJPEG(opts)
		if err != nil {
			return false
		}
		slot := "robot_bg"
		if mode == modeWork {
			slot = "wm_eyes"
		}
		if _, err := putImageT(ctx, c, slot, img); err != nil {
			rpcWarnf("PutImage "+slot, err)
			return false
		}
		pacer.note(now, key)
		if now.Sub(paceLogAt) >= 10*time.Minute {
			if !paceLogAt.IsZero() {
				log.Printf("robot frames: drawn=%d skipped_unchanged=%d deferred_by_cap=%d", pacer.drawn, pacer.skipped, pacer.paced)
			}
			paceLogAt = now
		}
		return true
	}

	pushScene := func(forceScene bool) {
		if !st.shouldAnimate() {
			syncAwake(false)
			return
		}
		now := time.Now()
		mode := st.effectiveMode(now)
		syncAwake(mode == modeWork)

		switch mode {
		case modeDashboard:
			if err := putBG(now); err != nil {
				log.Printf("putBG error: %v", err)
			}
			pacer.reset() // robot is not on screen; redraw it fresh when it returns
		case modeWork:
			if err := ensureWorkBG(); err != nil {
				log.Printf("ensureWorkBG error: %v", err)
			}
			drawRobot(now, modeWork)
		case modeScreensaver:
			drawRobot(now, modeScreensaver)
		}

		sig := st.sceneSignature(now, mode)
		st.mu.Lock()
		needScene := forceScene || st.lastSceneSig != sig
		st.mu.Unlock()
		if needScene {
			scene := st.buildScene(now)
			if err := setSceneT(ctx, c, addonapi.OnPage, scene); err != nil {
				rpcWarnf("SetScene", err)
			} else {
				st.mu.Lock()
				st.lastSceneSig = sig
				st.mu.Unlock()
			}
		}
	}

	// Only push initial scene if Echo Show screen is already on!
	if st.shouldAnimate() {
		pushScene(true)
	}

	// v0.5.0: no turn-pack upload. Drop the v0.4.0 Concept B pack (frees ~7.9 MiB of TECHO5 RAM)
	// so TECHO5 draws only its own top cue band + captions over the live home-page robot.
	if err := clearTurnPackT(ctx, c); err != nil {
		rpcWarnf("ClearTurnPack", err)
	} else {
		log.Printf("cleared old turn-style pack (in-place robot expressions via voice.events)")
	}

	voiceCh := c.WatchVoice()
	if vs, err := c.VoiceStatus(ctx); err != nil {
		log.Printf("VoiceStatus: %v", err)
	} else {
		log.Printf("voice.events watching (current phase: %s)", vs.State)
		if isVoicePhaseActive(vs.State) {
			st.onVoiceEvent(vs.State, time.Now())
		}
	}

	// Decoupled background vision-state poller so LAN HTTP latency never stalls animation ticks.
	// Polls at ~12.5 Hz (80ms) while active, 4 Hz (250ms) when away, and 0.33 Hz (3s) when screen off.
	go func() {
		for {
			var wait time.Duration
			if !st.shouldAnimate() {
				wait = 3 * time.Second
			} else if st.isAnimActive(time.Now(), st.effectiveMode(time.Now())) {
				wait = 80 * time.Millisecond
			} else {
				wait = 250 * time.Millisecond
			}

			vs, err := fetchVisionState(ctx, hc, vBase)
			if err == nil {
				now := time.Now()
				playDone := false
				st.mu.Lock()
				if !st.screenOn && vs.ScreenOn {
					st.screenOn = true
					st.lastSceneSig = ""
				}
				if st.prevVisionMode == "work" && vs.Mode == "break" {
					playDone = true
				}
				st.prevVisionMode = vs.Mode
				st.vision = vs
				if !vs.ScreenOn && vs.Mode == "idle" {
					st.screenOn = false
				}
				if vs.BlinkSeq > st.lastBlinkSeq {
					st.lastBlinkSeq = vs.BlinkSeq
					st.blinkUntil = now.Add(220 * time.Millisecond)
				}
				st.mu.Unlock()
				if playDone {
					_ = c.PlaySound(ctx, "done")
				}
			}

			select {
			case <-ctx.Done():
				return
			case <-c.Done():
				return
			case <-time.After(wait):
			}
		}
	}()

	// Adaptive robot animation ticker: 10 Hz (100ms, matching TECHO5 SceneUpdatesPerSecond=10)
	// when active, throttled to 2.5 Hz (400ms) when away & centered to keep ARM CPU cool.
	animTicker := time.NewTicker(100 * time.Millisecond)
	defer animTicker.Stop()
	idleTicks := 0

	// Webcam preview ticker (~2.5 Hz ONLY during Work Mode while screen is on)
	previewTicker := time.NewTicker(400 * time.Millisecond)
	defer previewTicker.Stop()

	clockTicker := time.NewTicker(15 * time.Second)
	defer clockTicker.Stop()

	dirty := false
	debounce := time.NewTicker(250 * time.Millisecond)
	defer debounce.Stop()

	for {
		select {
		case <-ctx.Done():
			return nil
		case <-c.Done():
			return c.Err()

		case vev, ok := <-voiceCh:
			if !ok {
				return c.Err()
			}
			if st.onVoiceEvent(vev.State, time.Now()) {
				log.Printf("voice phase: %s", vev.State)
				pacer.lastKey.valid = false // new pose must be drawn (still subject to the frame cap)
				if st.shouldAnimate() {
					pushScene(true)
				}
			}

		case <-animTicker.C:
			st.mu.Lock()
			vChanged := st.voiceTickLocked(time.Now())
			st.mu.Unlock()
			if vChanged {
				pacer.lastKey.valid = false // done smile ended / page restored: redraw
				if st.shouldAnimate() {
					pushScene(true)
				}
			}
			if !st.shouldAnimate() {
				syncAwake(false)
				pacer.reset() // screen off: draw the robot fresh when the screen comes back
				continue
			}
			now := time.Now()
			st.mu.Lock()
			if now.After(st.nextAutoBlink) {
				st.blinkUntil = now.Add(220 * time.Millisecond)
				st.nextAutoBlink = now.Add(4200 * time.Millisecond)
			}
			st.mu.Unlock()

			mode := st.effectiveMode(now)
			if mode == modeScreensaver || mode == modeWork {
				if !st.isAnimActive(now, mode) {
					idleTicks++
					if idleTicks < 4 {
						continue
					}
				}
				idleTicks = 0
				pushScene(false)
			}

		case <-previewTicker.C:
			if !st.shouldAnimate() || st.effectiveMode(time.Now()) != modeWork {
				continue
			}
			if jpg, err := fetchVisionPreview(ctx, hc, vBase); err == nil {
				_, _ = putImageT(ctx, c, "wm_preview", jpg)
			}

		case <-clockTicker.C:
			if st.shouldAnimate() {
				pushScene(false)
			}

		case <-debounce.C:
			if dirty {
				dirty = false
				if st.shouldAnimate() {
					pushScene(true)
				} else {
					syncAwake(false)
				}
			}

		case ev, ok := <-c.Events():
			if !ok {
				return c.Err()
			}
			if ev.Event == addonapi.EventHAState {
				var hs addonapi.HAState
				if err := ev.Decode(&hs); err == nil {
					if st.applyHA(hs) {
						dirty = true
					}
				}
			}

		case sev, ok := <-screenCh:
			if !ok {
				return c.Err()
			}
			if sev.Event == addonapi.EventTouch {
				handleTouch(ctx, c, hc, vBase, st, sev.Touch.ID)
				dirty = true
			}
		}
	}
}

func handleTouch(ctx context.Context, c *addonapi.Client, hc *http.Client, vBase string, st *state, id string) {
	log.Printf("touch: %s", id)
	st.mu.Lock()
	st.noteVoiceTapLocked(time.Now())
	st.mu.Unlock()
	var err error
	now := time.Now()
	switch {
	case id == "btn_dashboard":
		st.mu.Lock()
		st.preferredMode = modeDashboard
		st.lastDashboardTouch = now
		st.mu.Unlock()
	case id == "btn_screensaver":
		st.mu.Lock()
		st.preferredMode = modeScreensaver
		st.mu.Unlock()
	case id == "btn_work_start":
		_ = postVisionAction(ctx, hc, vBase, "/workmode/start")
		err = c.HACall(ctx, "script.jarvis_work_mode_start", nil, nil)
	case id == "btn_work_forfeit":
		_ = postVisionAction(ctx, hc, vBase, "/workmode/forfeit")
		err = c.HACall(ctx, "script.jarvis_work_mode_forfeit", nil, nil)
	case strings.HasPrefix(id, "todo_"):
		st.mu.Lock()
		st.lastDashboardTouch = now
		idx, convErr := strconv.Atoi(strings.TrimPrefix(id, "todo_"))
		var summary string
		if convErr == nil && idx >= 0 && idx < len(st.todoItems) {
			summary = st.todoItems[idx]
		}
		st.mu.Unlock()
		if summary != "" {
			err = c.HACall(ctx, "script.jarvis_complete_todo", nil, map[string]any{"item": summary})
		}
	case id == "q_pushups":
		st.mu.Lock()
		st.lastDashboardTouch = now
		st.mu.Unlock()
		err = c.HACall(ctx, "input_boolean.toggle", []string{"input_boolean.jarvis_quest_pushups"}, nil)
	case id == "q_squats":
		st.mu.Lock()
		st.lastDashboardTouch = now
		st.mu.Unlock()
		err = c.HACall(ctx, "input_boolean.toggle", []string{"input_boolean.jarvis_quest_squats"}, nil)
	case id == "q_situps":
		st.mu.Lock()
		st.lastDashboardTouch = now
		st.mu.Unlock()
		err = c.HACall(ctx, "input_boolean.toggle", []string{"input_boolean.jarvis_quest_situps"}, nil)
	case id == "q_run":
		st.mu.Lock()
		st.lastDashboardTouch = now
		st.mu.Unlock()
		err = c.HACall(ctx, "input_boolean.toggle", []string{"input_boolean.jarvis_quest_run"}, nil)
	case id == "cal_250":
		st.mu.Lock()
		st.lastDashboardTouch = now
		st.mu.Unlock()
		err = c.HACall(ctx, "script.jarvis_add_calories", nil, map[string]any{"amount": 250})
	case id == "cal_500":
		st.mu.Lock()
		st.lastDashboardTouch = now
		st.mu.Unlock()
		err = c.HACall(ctx, "script.jarvis_add_calories", nil, map[string]any{"amount": 500})
	case id == "btn_steps":
		st.mu.Lock()
		st.lastDashboardTouch = now
		st.mu.Unlock()
		err = c.HACall(ctx, "script.jarvis_add_steps", nil, map[string]any{"amount": 1000})
	case id == "btn_lights":
		st.mu.Lock()
		st.lastDashboardTouch = now
		st.mu.Unlock()
		err = c.HACall(ctx, "script.jarvis_toggle_bedroom_devices", nil, nil)
	case id == "btn_alarm":
		st.mu.Lock()
		st.lastDashboardTouch = now
		ringing := st.alarmRinging
		st.mu.Unlock()
		if !ringing {
			err = c.HACall(ctx, "input_boolean.toggle", []string{"input_boolean.jarvis_alarm_enabled"}, nil)
		}
	}
	if err != nil {
		log.Printf("handleTouch(%s) error: %v", id, err)
	}
}
