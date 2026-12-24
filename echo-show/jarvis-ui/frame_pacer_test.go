package main

import (
	"context"
	"errors"
	"os"
	"strings"
	"testing"
	"time"
)

// simulate drives the pacer like the main loop: attempts every tick, draws when allowed and changed.
func simulate(p *framePacer, start time.Time, dur, tick time.Duration, interval time.Duration, opts func(t time.Time) EyeOpts) []time.Time {
	var drawn []time.Time
	for t := time.Duration(0); t < dur; t += tick {
		now := start.Add(t)
		if !p.ready(now, interval) {
			continue
		}
		k := robotKeyFor(opts(now))
		if !p.changed(k) {
			continue
		}
		p.note(now, k)
		drawn = append(drawn, now)
	}
	return drawn
}

func assertMinGap(t *testing.T, drawn []time.Time, min time.Duration) {
	t.Helper()
	for i := 1; i < len(drawn); i++ {
		if g := drawn[i].Sub(drawn[i-1]); g < min {
			t.Fatalf("frames %d and %d only %s apart, cap is %s", i-1, i, g, min)
		}
	}
}

func TestFramePacerCapsTrackingAt5Hz(t *testing.T) {
	if got := robotPaceInterval(false, true, false); got != 200*time.Millisecond {
		t.Fatalf("tracking interval = %s, want 200ms", got)
	}
	if got := robotPaceInterval(false, false, true); got != 200*time.Millisecond {
		t.Fatalf("waving interval = %s, want 200ms", got)
	}
	p := &framePacer{}
	start := time.Now()
	// Continuously moving gaze, attempted every 10 ms (bursty dirty/poll/voice pushes included).
	drawn := simulate(p, start, 4*time.Second, 10*time.Millisecond, paceTracking, func(now time.Time) EyeOpts {
		s := now.Sub(start).Seconds()
		return EyeOpts{Width: 480, Height: 240, GazeX: 0.9 * (s/4*2 - 1), Mood: MoodIdle, Phase: s}
	})
	assertMinGap(t, drawn, paceTracking)
	if n := len(drawn); n > 21 || n < 18 {
		t.Fatalf("tracking drew %d frames in 4s, want ~20 (5 Hz)", n)
	}
}

func TestFramePacerCapsVoiceAt6Hz(t *testing.T) {
	if got := robotPaceInterval(true, true, false); got != 165*time.Millisecond {
		t.Fatalf("voice interval = %s, want 165ms", got)
	}
	if got := robotPaceInterval(true, false, false); got != paceVoice {
		t.Fatalf("voice interval while away = %s, want %s", got, paceVoice)
	}
	p := &framePacer{}
	start := time.Now()
	drawn := simulate(p, start, 3300*time.Millisecond, 5*time.Millisecond, paceVoice, func(now time.Time) EyeOpts {
		return EyeOpts{Width: 480, Height: 240, Mood: MoodIdle, Voice: VoiceListening, Phase: now.Sub(start).Seconds()}
	})
	assertMinGap(t, drawn, paceVoice)
	if n := len(drawn); n > 21 || n < 19 {
		t.Fatalf("voice drew %d frames in 3.3s, want ~20 (6 Hz)", n)
	}
}

func TestFramePacerAwayAt1Hz(t *testing.T) {
	if got := robotPaceInterval(false, false, false); got != time.Second {
		t.Fatalf("away interval = %s, want 1s", got)
	}
	p := &framePacer{}
	start := time.Now()
	drawn := simulate(p, start, 10*time.Second, 100*time.Millisecond, paceAway, func(now time.Time) EyeOpts {
		return EyeOpts{Width: 480, Height: 240, Mood: MoodAway, Phase: now.Sub(start).Seconds()}
	})
	assertMinGap(t, drawn, paceAway)
	if n := len(drawn); n > 10 {
		t.Fatalf("away drew %d frames in 10s, want <= 10", n)
	}
}

func TestFramePacerSkipsUnchangedFrames(t *testing.T) {
	p := &framePacer{}
	t0 := time.Now()
	base := EyeOpts{Width: 480, Height: 240, GazeX: 0.30, GazeY: -0.10, Mood: MoodIdle, Phase: 1.00}
	k0 := robotKeyFor(base)
	if !p.changed(k0) {
		t.Fatal("first frame must be drawn")
	}
	p.note(t0, k0)

	// Tiny gaze jitter (< 0.025) inside the same phase bucket: unchanged.
	jit := base
	jit.GazeX += 0.01
	jit.GazeY -= 0.02
	jit.Phase = 1.05
	if p.changed(robotKeyFor(jit)) {
		t.Fatal("sub-threshold gaze jitter should be treated as unchanged")
	}
	// Visible gaze move.
	mv := base
	mv.GazeX += 0.05
	if !p.changed(robotKeyFor(mv)) {
		t.Fatal("gaze move of 0.05 should be a change")
	}
	// Blink, mood, voice, wave changes.
	for name, f := range map[string]func(o *EyeOpts){
		"blink": func(o *EyeOpts) { o.Blink = 1 },
		"mood":  func(o *EyeOpts) { o.Mood = MoodHappy },
		"voice": func(o *EyeOpts) { o.Voice = VoiceThinking },
		"wave":  func(o *EyeOpts) { o.Waving = true },
	} {
		o := base
		f(&o)
		if !p.changed(robotKeyFor(o)) {
			t.Fatalf("%s change should be a change", name)
		}
	}
	// Next breathing bucket.
	nb := base
	nb.Phase = 1.30
	if !p.changed(robotKeyFor(nb)) {
		t.Fatal("advancing to the next phase bucket should be a change")
	}

	// A completely static robot (phase frozen) is never redrawn, however often it is attempted.
	frozen := &framePacer{}
	drawn := simulate(frozen, t0, 5*time.Second, 50*time.Millisecond, paceTracking, func(time.Time) EyeOpts { return base })
	if len(drawn) != 1 {
		t.Fatalf("static robot drawn %d times, want 1", len(drawn))
	}

	// reset forces the next frame.
	p.reset()
	if !p.changed(k0) || !p.ready(t0, paceAway) {
		t.Fatal("reset should force the next frame")
	}
}

func TestRPCTimeoutHelper(t *testing.T) {
	if rpcTimeout != 5*time.Second {
		t.Fatalf("rpcTimeout = %s, want 5s", rpcTimeout)
	}
	ctx, cancel := rpcCtx(context.Background())
	defer cancel()
	dl, ok := ctx.Deadline()
	if !ok {
		t.Fatal("rpcCtx must set a deadline")
	}
	if d := time.Until(dl); d <= 4*time.Second || d > 5*time.Second {
		t.Fatalf("rpcCtx deadline in %s, want ~5s", d)
	}
	// Parent cancellation still propagates.
	parent, pcancel := context.WithCancel(context.Background())
	child, ccancel := rpcCtx(parent)
	defer ccancel()
	pcancel()
	select {
	case <-child.Done():
		if !errors.Is(child.Err(), context.Canceled) {
			t.Fatalf("child err = %v", child.Err())
		}
	case <-time.After(time.Second):
		t.Fatal("child context not cancelled with parent")
	}

	// Every PutImage / SetScene / ClearTurnPack in main.go goes through the timeout wrappers.
	b, err := os.ReadFile("main.go")
	if err != nil {
		t.Fatal(err)
	}
	src := string(b)
	for _, bad := range []string{"c.PutImage(ctx", "c.SetScene(ctx", "c.ClearTurnPack(ctx"} {
		if strings.Contains(src, bad) {
			t.Fatalf("main.go still calls %s without a timeout", bad)
		}
	}
	if !strings.Contains(src, "putImageT(ctx, c,") || !strings.Contains(src, "setSceneT(ctx, c,") || !strings.Contains(src, "clearTurnPackT(ctx, c)") {
		t.Fatal("main.go must use the timeout wrappers")
	}
}
