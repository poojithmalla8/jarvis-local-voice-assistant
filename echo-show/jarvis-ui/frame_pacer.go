package main

import (
	"context"
	"errors"
	"log"
	"math"
	"sync"
	"time"

	"github.com/HuskerMinion/techo5/echod/pkg/addonapi"
)

// v0.5.1 unified robot frame pacer.
//
// v0.5.0 redrew the robot on every 100 ms animation tick while a person was present (10 Hz), and
// voice events / HA-state pushes could add extra PutImage calls right next to a tick. Every robot
// image upload now goes through one pacer:
//   - it enforces a minimum interval between robot PutImage calls (the cap cannot be burst past),
//   - it skips rendering + uploading when nothing visible changed since the last uploaded frame.
const (
	// Person present, idle voice: max ~5 Hz.
	paceTracking = 200 * time.Millisecond
	// Active voice turn (listening / thinking / replying / done smile): max ~6 Hz.
	paceVoice = 165 * time.Millisecond
	// Nobody in frame: max 1 Hz.
	paceAway = 1000 * time.Millisecond

	// Gaze must move at least this much (normalised -1..1) to count as a visible change.
	gazeChangeMin = 0.025

	// Phase buckets: the robot's idle breathing cycle is 2*pi/2.1 ~= 3.0 s, so 250 ms buckets give
	// ~12 steps per breath; waves / happy bobs / voice poses oscillate faster and use finer buckets.
	phaseBucketIdle = 0.25
	phaseBucketFast = 0.125

	// addonapi RPC timeout: a stalled TECHO5 reply can never lock the main loop forever.
	rpcTimeout   = 5 * time.Second
	rpcWarnEvery = 30 * time.Second
)

// robotPaceInterval returns the minimum spacing between robot frames for the current situation.
func robotPaceInterval(voiceActive, personPresent, waving bool) time.Duration {
	switch {
	case voiceActive:
		return paceVoice
	case personPresent || waving:
		return paceTracking
	default:
		return paceAway
	}
}

// robotFrameKey is the visible state of one rendered robot frame.
type robotFrameKey struct {
	valid    bool
	width    int
	height   int
	gazeX    float64
	gazeY    float64
	blink    int // blink amount quantised to 1/4 steps
	mood     RobotMood
	voice    VoiceState
	waving   bool
	waveSide string
	phase    int // phase bucket
	banner   bool
}

func robotKeyFor(o EyeOpts) robotFrameKey {
	bucket := phaseBucketIdle
	if o.Waving || o.Mood == MoodHappy || (o.Voice != VoiceNone && o.Voice != VoiceIdle) {
		bucket = phaseBucketFast
	}
	return robotFrameKey{
		valid:    true,
		width:    o.Width,
		height:   o.Height,
		gazeX:    o.GazeX,
		gazeY:    o.GazeY,
		blink:    int(math.Round(clampf(o.Blink, 0, 1) * 4)),
		mood:     o.Mood,
		voice:    o.Voice,
		waving:   o.Waving,
		waveSide: o.WaveSide,
		phase:    int(math.Floor(o.Phase / bucket)),
		banner:   o.WorkBanner,
	}
}

// sameVisible reports whether two frames would look the same on screen.
func (k robotFrameKey) sameVisible(o robotFrameKey) bool {
	if !k.valid || !o.valid {
		return false
	}
	if math.Abs(k.gazeX-o.gazeX) >= gazeChangeMin || math.Abs(k.gazeY-o.gazeY) >= gazeChangeMin {
		return false
	}
	return k.width == o.width && k.height == o.height && k.blink == o.blink && k.mood == o.mood &&
		k.voice == o.voice && k.waving == o.waving && k.waveSide == o.waveSide && k.phase == o.phase &&
		k.banner == o.banner
}

// framePacer serialises robot frame decisions. Only the main loop uses it.
type framePacer struct {
	haveLast bool
	lastAt   time.Time
	lastKey  robotFrameKey

	drawn   int
	skipped int
	paced   int
}

// ready reports whether the minimum interval since the last uploaded robot frame has elapsed.
func (p *framePacer) ready(now time.Time, interval time.Duration) bool {
	if !p.haveLast {
		return true
	}
	// A clock that jumped backwards must not stall drawing.
	if d := now.Sub(p.lastAt); d >= 0 && d < interval {
		return false
	}
	return true
}

// changed reports whether key differs visibly from the last uploaded frame.
func (p *framePacer) changed(key robotFrameKey) bool {
	return !p.haveLast || !p.lastKey.sameVisible(key)
}

// note records an uploaded frame.
func (p *framePacer) note(now time.Time, key robotFrameKey) {
	p.haveLast = true
	p.lastAt = now
	p.lastKey = key
	p.drawn++
}

// reset forgets the last frame so the next robot frame is always drawn (e.g. after the screen
// turns back on or the page changes).
func (p *framePacer) reset() {
	p.haveLast = false
	p.lastKey = robotFrameKey{}
}

// ---- addonapi RPC timeouts ----

var rpcWarn struct {
	sync.Mutex
	last map[string]time.Time
	n    map[string]int
}

func rpcWarnf(op string, err error) {
	rpcWarn.Lock()
	defer rpcWarn.Unlock()
	if rpcWarn.last == nil {
		rpcWarn.last = map[string]time.Time{}
		rpcWarn.n = map[string]int{}
	}
	now := time.Now()
	if t, ok := rpcWarn.last[op]; ok && now.Sub(t) < rpcWarnEvery {
		rpcWarn.n[op]++
		return
	}
	suppressed := rpcWarn.n[op]
	rpcWarn.n[op] = 0
	rpcWarn.last[op] = now
	if errors.Is(err, context.DeadlineExceeded) {
		log.Printf("warning: %s timed out after %s (TECHO5 did not reply; skipping this update, %d similar suppressed)", op, rpcTimeout, suppressed)
	} else {
		log.Printf("warning: %s failed: %v (%d similar suppressed)", op, err, suppressed)
	}
}

// rpcCtx returns a child context bounded by rpcTimeout.
func rpcCtx(ctx context.Context) (context.Context, context.CancelFunc) {
	return context.WithTimeout(ctx, rpcTimeout)
}

func putImageT(ctx context.Context, c *addonapi.Client, name string, b []byte) (addonapi.ImageBudget, error) {
	cctx, cancel := rpcCtx(ctx)
	defer cancel()
	return c.PutImage(cctx, name, b)
}

func setSceneT(ctx context.Context, c *addonapi.Client, on string, root addonapi.Block) error {
	cctx, cancel := rpcCtx(ctx)
	defer cancel()
	return c.SetScene(cctx, on, root)
}

func clearTurnPackT(ctx context.Context, c *addonapi.Client) error {
	cctx, cancel := rpcCtx(ctx)
	defer cancel()
	return c.ClearTurnPack(cctx)
}
