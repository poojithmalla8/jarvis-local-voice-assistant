package main

import (
	"context"
	"embed"
	"fmt"
	"log"
	"math"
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

	temp         string
	condition    string
	todoCount    int
	todoItems    []string
	steps        int
	stepsGoal    int
	calories     int
	caloriesGoal int
	lastMeal     string
	pushups      bool
	squats       bool
	situps       bool
	run          bool
	alarmEnabled bool
	alarmRinging bool
	alarmQ       string
	alarmTime    string
	lightsOn      bool
	healthCompact string

	bgPeriod string
}

func newState() *state {
	return &state{
		temp:         "--",
		condition:    "San Jose",
		stepsGoal:    12000,
		caloriesGoal: 2200,
		lastMeal:     "None logged yet",
		alarmTime:     "08:30",
		healthCompact: "Sleep -- • 0m active",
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

func formatAlarmTime(raw string) string {
	parts := strings.Split(strings.TrimSpace(raw), ":")
	if len(parts) < 2 {
		return "8:30 AM"
	}
	h, err1 := strconv.Atoi(parts[0])
	m, err2 := strconv.Atoi(parts[1])
	if err1 != nil || err2 != nil {
		return "8:30 AM"
	}
	ampm := "AM"
	if h >= 12 {
		ampm = "PM"
	}
	h12 := h % 12
	if h12 == 0 {
		h12 = 12
	}
	return fmt.Sprintf("%d:%02d %s", h12, m, ampm)
}

func parseNum(s string, def int) int {
	s = strings.TrimSpace(s)
	if s == "" || s == "unknown" || s == "unavailable" {
		return def
	}
	f, err := strconv.ParseFloat(s, 64)
	if err != nil || math.IsNaN(f) || math.IsInf(f, 0) {
		return def
	}
	return int(math.Round(f))
}

func (st *state) applyHA(ev addonapi.HAState) bool {
	if !ev.Known {
		return false
	}
	v := strings.TrimSpace(ev.State)
	st.mu.Lock()
	defer st.mu.Unlock()

	switch {
	case ev.Entity == "sensor.san_jose_temperature" && ev.Attribute == "":
		if v != "" && v != "unknown" && v != "unavailable" {
			st.temp = v
			return true
		}
	case ev.Entity == "sensor.san_jose_weather_condition" && ev.Attribute == "":
		if v != "" && v != "unknown" && v != "unavailable" {
			st.condition = v
			return true
		}
	case ev.Entity == "sensor.jarvis_todo_summary" && ev.Attribute == "":
		st.todoCount = parseNum(v, 0)
		return true
	case ev.Entity == "sensor.jarvis_todo_summary" && ev.Attribute == "items_pipe":
		if v == "" || v == "None" || v == "unknown" || v == "unavailable" {
			st.todoItems = nil
		} else {
			raw := strings.Split(v, "||")
			items := make([]string, 0, len(raw))
			for _, it := range raw {
				it = strings.TrimSpace(it)
				if it != "" {
					items = append(items, it)
				}
			}
			st.todoItems = items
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
	st.mu.Lock()
	defer st.mu.Unlock()

	timeStr := now.Format("3:04 PM")
	dateStr := strings.ToUpper(now.Format("Mon, Jan 2"))

	tempStr := st.temp + "°F"
	if st.temp == "--" {
		tempStr = "--°F"
	}
	weatherStr := "San Jose • " + st.condition

	// Build Daily To-Do list items (top 4 tappable buttons + overflow indicator)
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

	// Solo Leveling Steps progress
	stepsRatio := float64(st.steps) / float64(max(1, st.stepsGoal))
	if stepsRatio > 1 {
		stepsRatio = 1
	}
	if stepsRatio < 0 {
		stepsRatio = 0
	}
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

	// Calories progress
	calRatio := float64(st.calories) / float64(max(1, st.caloriesGoal))
	if calRatio > 1 {
		calRatio = 1
	}
	if calRatio < 0 {
		calRatio = 0
	}
	calLabel := fmt.Sprintf("%s / %s kcal", formatInt(st.calories), formatInt(st.caloriesGoal))
	mealText := "Last: " + truncate(st.lastMeal, 34)

	// Bottom alarm chip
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

	lightsLabel := "Bedroom Lights"
	if st.lightsOn {
		lightsLabel = "Lights: ON"
	}

	slots := []addonapi.Slot{
		// Top-left: Time & Date (clears top-center status pill)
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

		// Top-right: San Jose Temperature & Weather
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

		// Left Card: Daily To-Do List (x: 16..374 -> 0.017..0.390, y: 102..410 -> 0.212..0.854)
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

		// Middle Card: Solo Leveling Daily Quest & Steps (x: 386..660 -> 0.402..0.687)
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

		// Right Card: Daily Food & Calories (x: 672..944 -> 0.700..0.983)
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

		// Bottom Quick Controls Strip (y: 0.870..0.985)
		addonapi.CanvasSlot("btn_lights", 0.018, 0.870, 0.310, 0.115, addonapi.Block{
			Type:     addonapi.BlockChip,
			ID:       "btn_lights",
			Label:    lightsLabel,
			Icon:     "mdi:lightbulb",
			Selected: st.lightsOn,
		}),
		addonapi.CanvasSlot("btn_steps", 0.345, 0.870, 0.235, 0.115, addonapi.Block{
			Type:  addonapi.BlockButton,
			ID:    "btn_steps",
			Label: "+1k Steps",
			Icon:  "mdi:walk",
		}),
		addonapi.CanvasSlot("btn_alarm", 0.598, 0.870, 0.384, 0.115, addonapi.Block{
			Type:     addonapi.BlockChip,
			ID:       "btn_alarm",
			Label:    alarmLabel,
			Icon:     "mdi:alarm",
			Selected: st.alarmEnabled || st.alarmRinging,
		}),
	}

	return addonapi.Canvas("bg", "saira", slots...)
}

func uploadTurnPack(ctx context.Context, c *addonapi.Client) error {
	frames := []struct {
		name string
		file string
	}{
		{"wave_listen_0", "assets/wave_listen_0.png"},
		{"wave_listen_1", "assets/wave_listen_1.png"},
		{"wave_listen_2", "assets/wave_listen_2.png"},
		{"wave_listen_3", "assets/wave_listen_3.png"},
		{"wave_listen_4", "assets/wave_listen_4.png"},
		{"wave_listen_5", "assets/wave_listen_5.png"},
		{"wave_loud_0", "assets/wave_loud_0.png"},
		{"wave_loud_1", "assets/wave_loud_1.png"},
		{"wave_loud_2", "assets/wave_loud_2.png"},
		{"wave_loud_3", "assets/wave_loud_3.png"},
		{"wave_think_0", "assets/wave_think_0.png"},
		{"wave_think_1", "assets/wave_think_1.png"},
		{"wave_think_2", "assets/wave_think_2.png"},
		{"wave_think_3", "assets/wave_think_3.png"},
		{"wave_think_4", "assets/wave_think_4.png"},
		{"wave_think_5", "assets/wave_think_5.png"},
		{"wave_reply_0", "assets/wave_reply_0.png"},
		{"wave_reply_1", "assets/wave_reply_1.png"},
		{"wave_reply_2", "assets/wave_reply_2.png"},
		{"wave_reply_3", "assets/wave_reply_3.png"},
		{"wave_reply_4", "assets/wave_reply_4.png"},
		{"wave_reply_5", "assets/wave_reply_5.png"},
		{"wave_done_0", "assets/wave_done_0.png"},
		{"wave_fail_0", "assets/wave_fail_0.png"},
	}

	for _, f := range frames {
		b, err := assets.ReadFile(f.file)
		if err != nil {
			return err
		}
		if _, err := c.PutTurnFrame(ctx, f.name, b); err != nil {
			return fmt.Errorf("put turn frame %s: %w", f.name, err)
		}
		time.Sleep(110 * time.Millisecond) // stay well under 20 req/s rate limit
	}

	shade := 0.45
	pack := addonapi.TurnPack{
		Place: "above",
		Over:  "captions",
		Shade: &shade,
		At:    &addonapi.TurnAt{X: 0.5, Y: 0.91, Size: 0.62},
		Phases: map[string]addonapi.TurnPhase{
			"listening": {
				Frames: []string{"wave_listen_0", "wave_listen_1", "wave_listen_2", "wave_listen_3", "wave_listen_4", "wave_listen_5"},
				FPS:    10,
				Loud:   []string{"wave_loud_0", "wave_loud_1", "wave_loud_2", "wave_loud_3"},
			},
			"thinking": {
				Frames: []string{"wave_think_0", "wave_think_1", "wave_think_2", "wave_think_3", "wave_think_4", "wave_think_5"},
				FPS:    12,
			},
			"replying": {
				Frames: []string{"wave_reply_0", "wave_reply_1", "wave_reply_2", "wave_reply_3", "wave_reply_4", "wave_reply_5"},
				FPS:    10,
				Loud:   []string{"wave_loud_0", "wave_loud_1", "wave_loud_2", "wave_loud_3"},
			},
			"done": {
				Frames: []string{"wave_done_0"},
				FPS:    2,
				Once:   true,
			},
			"failed": {
				Frames: []string{"wave_fail_0"},
				FPS:    2,
			},
		},
	}
	return c.SetTurnPack(ctx, pack)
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
	}
	for _, r := range refs {
		if v, err := c.HAGet(ctx, r[0], r[1]); err == nil {
			st.applyHA(v)
		}
	}
}

func main() {
	sock := os.Getenv("TECHO5_ADDON_API")
	if sock == "" {
		log.Fatal("TECHO5_ADDON_API is not set")
	}

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	// Ensure Pacific time matches the user's zone even if device TZ defaults to UTC.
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
		if _, err := c.PutImage(ctx, "bg", b); err != nil {
			return err
		}
		st.mu.Lock()
		st.bgPeriod = p
		st.mu.Unlock()
		log.Printf("loaded %s wallpaper", p)
		return nil
	}

	pushScene := func() {
		now := time.Now()
		if err := putBG(now); err != nil {
			log.Printf("putBG error: %v", err)
		}
		scene := st.buildScene(now)
		if err := c.SetScene(ctx, addonapi.OnPage, scene); err != nil {
			log.Printf("SetScene error: %v", err)
		}
	}

	// Push initial home face immediately
	pushScene()

	// Upload animated voice waveform turn pack in background so face shows instantly
	go func() {
		if err := uploadTurnPack(ctx, c); err != nil {
			log.Printf("uploadTurnPack error: %v", err)
		} else {
			log.Printf("turn pack uploaded cleanly")
		}
	}()

	// Refresh clock every 15 seconds (and swap wallpaper when period changes)
	ticker := time.NewTicker(15 * time.Second)
	defer ticker.Stop()

	// Debounce rapid HA updates
	dirty := false
	debounce := time.NewTicker(350 * time.Millisecond)
	defer debounce.Stop()

	for {
		select {
		case <-ctx.Done():
			return nil
		case <-c.Done():
			return c.Err()
		case <-ticker.C:
			pushScene()
		case <-debounce.C:
			if dirty {
				dirty = false
				pushScene()
			}
		case ev, ok := <-c.Events():
			if !ok {
				return c.Err()
			}
			if ha, ok := addonapi.HAStateOf(ev); ok {
				if st.applyHA(ha) {
					dirty = true
				}
			}
		case sev, ok := <-screenCh:
			if !ok {
				return c.Err()
			}
			if sev.Event == addonapi.EventTouch {
				handleTouch(ctx, c, st, sev.Touch.ID)
			}
		}
	}
}

func handleTouch(ctx context.Context, c *addonapi.Client, st *state, id string) {
	log.Printf("touch: %s", id)
	var err error
	switch {
	case strings.HasPrefix(id, "todo_"):
		idx, convErr := strconv.Atoi(strings.TrimPrefix(id, "todo_"))
		if convErr == nil {
			st.mu.Lock()
			var summary string
			if idx >= 0 && idx < len(st.todoItems) {
				summary = st.todoItems[idx]
			}
			st.mu.Unlock()
			if summary != "" {
				err = c.HACall(ctx, "script.jarvis_complete_todo", nil, map[string]any{"item": summary})
			}
		}
	case id == "q_pushups":
		err = c.HACall(ctx, "input_boolean.toggle", []string{"input_boolean.jarvis_quest_pushups"}, nil)
	case id == "q_squats":
		err = c.HACall(ctx, "input_boolean.toggle", []string{"input_boolean.jarvis_quest_squats"}, nil)
	case id == "q_situps":
		err = c.HACall(ctx, "input_boolean.toggle", []string{"input_boolean.jarvis_quest_situps"}, nil)
	case id == "q_run":
		err = c.HACall(ctx, "input_boolean.toggle", []string{"input_boolean.jarvis_quest_run"}, nil)
	case id == "cal_250":
		err = c.HACall(ctx, "script.jarvis_add_calories", nil, map[string]any{"amount": 250})
	case id == "cal_500":
		err = c.HACall(ctx, "script.jarvis_add_calories", nil, map[string]any{"amount": 500})
	case id == "btn_steps":
		err = c.HACall(ctx, "script.jarvis_add_steps", nil, map[string]any{"amount": 1000})
	case id == "btn_lights":
		err = c.HACall(ctx, "script.jarvis_toggle_bedroom_devices", nil, nil)
	case id == "btn_alarm":
		st.mu.Lock()
		ringing := st.alarmRinging
		st.mu.Unlock()
		if ringing {
			// Tap does not bypass puzzle; remind user via HA or keep ringing — only voice solves it!
			log.Printf("alarm ringing: say 'Hey Jarvis, the answer is ...' to solve")
		} else {
			err = c.HACall(ctx, "input_boolean.toggle", []string{"input_boolean.jarvis_alarm_enabled"}, nil)
		}
	}
	if err != nil {
		log.Printf("handleTouch(%s) error: %v", id, err)
	}
}
