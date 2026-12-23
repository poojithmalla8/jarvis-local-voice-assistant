package main

import (
	"fmt"
	"image"
	"image/color"
	"math"

	"github.com/HuskerMinion/techo5/echod/pkg/addonapi"
)

type VoiceState string

const (
	VoiceNone      VoiceState = ""
	VoiceIdle      VoiceState = "idle"
	VoiceListening VoiceState = "listening"
	VoiceThinking  VoiceState = "thinking"
	VoiceSpeaking  VoiceState = "speaking"
	VoiceDone      VoiceState = "done"
	VoiceFailed    VoiceState = "failed"
)

// turnOverlayMode selects how TECHO5 displays spoken captions during voice turns:
//   - addonapi.TurnOverCaptions -> keeps spoken captions visible at the bottom (default)
//   - addonapi.TurnOverPage     -> robot-only over the page with no captions
const turnOverlayMode = addonapi.TurnOverCaptions

// Turn pack geometry: 36 transparent 240x240 RGBA frames = 8,294,400 B (7.91 MiB)
// decoded RAM, safely below TECHO5's MaxTurnBudget (12 MiB) and MaxTurnFrames (120).
const (
	turnFrameSize = 240
	turnPackFPS   = 10
)

type voicePose struct {
	active    bool
	state     VoiceState
	style     string
	t         float64
	loud      float64
	bob       float64
	gx, gy    float64
	accent    color.RGBA
	glow      color.RGBA
	earPulse  float64
	corePulse float64

	poseArms                               bool
	elx, ely, hlx, hly, erx, ery, hrx, hry float64

	eyeOpen   float64
	eyeWide   float64
	happyEyes bool
	sadEyes   bool
}

var (
	voiceListenAccent = color.RGBA{105, 240, 255, 255}
	voiceListenGlow   = color.RGBA{22, 175, 235, 255}
	voiceThinkAccent  = color.RGBA{186, 170, 255, 255}
	voiceThinkGlow    = color.RGBA{120, 95, 235, 255}
	voiceSpeakAccent  = color.RGBA{118, 255, 216, 255}
	voiceSpeakGlow    = color.RGBA{20, 210, 175, 255}
	voiceDoneAccent   = color.RGBA{110, 252, 200, 255}
	voiceDoneGlow     = color.RGBA{18, 195, 145, 255}
	voiceFailAccent   = color.RGBA{255, 194, 96, 255}
	voiceFailGlow     = color.RGBA{217, 119, 6, 255}
)

func voicePoseFor(o EyeOpts, s float64) voicePose {
	vp := voicePose{}
	if o.Voice == VoiceNone || o.Voice == VoiceIdle {
		return vp
	}
	vp.active = true
	vp.state = o.Voice
	vp.style = o.VoiceStyle
	if vp.style == "" {
		vp.style = "expressive"
	}
	t := o.Phase
	vp.t = t
	vp.loud = clampf(o.Loud, 0, 1)
	expr := vp.style == "expressive"
	// Phase t in [0, 1) loops cleanly over 2*pi multiples so every cycle is seamless.
	w := 2.0 * math.Pi * t

	switch o.Voice {
	case VoiceListening:
		vp.accent, vp.glow = voiceListenAccent, voiceListenGlow
		vp.bob = math.Sin(w)*2.2*s + math.Sin(2*w)*0.8*s
		if expr {
			vp.bob += 3.0 * s
		}
		vp.gx = o.GazeX * 0.25
		vp.gy = 0.14
		vp.earPulse = 0.5 + 0.5*math.Sin(w)
		vp.corePulse = 0.55 + 0.45*(0.5+0.5*math.Sin(w))*(0.5+0.5*vp.loud)
		vp.eyeOpen, vp.eyeWide = 1.22+0.06*vp.loud, 1.20+0.05*vp.loud
	case VoiceThinking:
		vp.accent, vp.glow = voiceThinkAccent, voiceThinkGlow
		vp.bob = math.Sin(w) * 1.6 * s
		vp.gx = 0.72 * math.Sin(w)
		vp.gy = -0.72
		vp.earPulse = 0.35 + 0.35*math.Sin(w)
		vp.corePulse = 0.5 + 0.5*math.Sin(w)
		vp.eyeOpen, vp.eyeWide = 0.92, 1.0
	case VoiceSpeaking:
		vp.accent, vp.glow = voiceSpeakAccent, voiceSpeakGlow
		vp.bob = math.Sin(2*w) * (2.0 + 1.0*vp.loud) * s
		vp.gx = o.GazeX * 0.25
		vp.gy = 0.05 + 0.10*math.Sin(2*w)
		vp.earPulse = 0.45 + 0.55*vp.loud
		vp.corePulse = 0.55 + 0.45*vp.loud
		vp.happyEyes = true
	case VoiceDone:
		vp.accent, vp.glow = voiceDoneAccent, voiceDoneGlow
		vp.bob = -1.5 * s * math.Sin(w)
		vp.gx = 0
		vp.gy = 0.04
		vp.earPulse = 0.75
		vp.corePulse = 0.85
		vp.happyEyes = true
	case VoiceFailed:
		vp.accent, vp.glow = voiceFailAccent, voiceFailGlow
		vp.bob = 2.0*s + 0.8*s*math.Sin(w)
		vp.gx = -0.18
		vp.gy = 0.22
		vp.earPulse = 0.25
		vp.corePulse = 0.35
		vp.eyeOpen, vp.eyeWide = 0.82, 0.96
		vp.sadEyes = true
	}
	return vp
}

func applyVoiceArms(vp *voicePose, o EyeOpts, s, bodyX, torsoY, headX, headY float64) {
	if !vp.active || vp.style != "expressive" || o.Waving {
		return
	}
	shL_x, shL_y := bodyX-32*s, torsoY-12*s
	shR_x, shR_y := bodyX+32*s, torsoY-12*s
	w := 2.0 * math.Pi * vp.t
	switch vp.state {
	case VoiceListening:
		// Concept B: leaning in with hands brought attentively forward/up
		vp.poseArms = true
		lift := (2.0*math.Sin(w) + 3.0*vp.loud) * s
		vp.hlx, vp.hly = shL_x-9*s, torsoY+11*s-lift
		vp.hrx, vp.hry = shR_x+9*s, torsoY+11*s-lift
		vp.elx, vp.ely = shL_x-10*s, shL_y+12*s
		vp.erx, vp.ery = shR_x+10*s, shR_y+12*s
	case VoiceThinking:
		// Concept B: right hand raised to chin, left arm folded across torso
		vp.poseArms = true
		chin := math.Sin(w) * 1.2 * s
		vp.hrx, vp.hry = headX+42*s, headY+38*s+chin
		vp.erx, vp.ery = shR_x+22*s, torsoY+6*s
		vp.hlx, vp.hly = bodyX+6*s, torsoY+12*s
		vp.elx, vp.ely = shL_x-8*s, torsoY+14*s
	case VoiceSpeaking:
		// Concept B: lively alternating waving/gesturing arms
		vp.poseArms = true
		g := math.Sin(w) * (1.0 + 0.35*vp.loud)
		vp.hrx, vp.hry = shR_x+23*s, torsoY-3*s-g*10*s
		vp.erx, vp.ery = shR_x+14*s, torsoY+8*s-g*3*s
		vp.hlx, vp.hly = shL_x-20*s, torsoY+2*s+g*8*s
		vp.elx, vp.ely = shL_x-12*s, torsoY+9*s+g*2*s
	case VoiceDone:
		// Settled cheerful pose
		vp.poseArms = true
		vp.hlx, vp.hly = shL_x-15*s, torsoY+9*s
		vp.hrx, vp.hry = shR_x+15*s, torsoY+9*s
		vp.elx, vp.ely = shL_x-10*s, torsoY+4*s
		vp.erx, vp.ery = shR_x+10*s, torsoY+4*s
	case VoiceFailed:
		// Sympathetic droopy arms
		vp.poseArms = true
		vp.hlx, vp.hly = shL_x-6*s, torsoY+25*s
		vp.hrx, vp.hry = shR_x+6*s, torsoY+25*s
		vp.elx, vp.ely = shL_x-7*s, torsoY+9*s
		vp.erx, vp.ery = shR_x+7*s, torsoY+9*s
	}
}

func drawVoiceEyes(img *image.RGBA, vp voicePose, lEx, rEx, eY, s, blink float64, visorBg color.RGBA) {
	if vp.happyEyes {
		for _, ex := range []float64{lEx, rEx} {
			fillCircle(img, ex, eY+2*s, 18*s, vp.glow, 0.28)
			drawArcStroke(img, ex, eY+9*s, 13.5*s, -2.55, -0.59, 6.2*s, vp.accent, 0.98)
			drawArcStroke(img, ex, eY+9*s, 13.5*s, -2.45, -0.69, 2.5*s, color.RGBA{235, 255, 255, 255}, 0.72)
		}
		return
	}
	eyeW := 22.0 * s * vp.eyeWide
	eyeH := 30.0 * s * vp.eyeOpen * (1.0 - 0.88*blink)
	if eyeH < 3.5*s {
		eyeH = 3.5 * s
	}
	for idx, ex := range []float64{lEx, rEx} {
		fillEllipse(img, ex, eY, eyeW*0.95, eyeH*0.85, vp.glow, 0.34)
		fillRoundRect(img, ex, eY, eyeW, eyeH, math.Min(eyeW, eyeH)*0.48, vp.accent, 0.98)
		if blink < 0.55 {
			fillCircle(img, ex-4.0*s, eY-eyeH*0.22, 3.6*s, color.RGBA{255, 255, 255, 255}, 0.88)
			fillCircle(img, ex+3.5*s, eY+eyeH*0.18, 1.8*s, color.RGBA{255, 255, 255, 255}, 0.55)
		}
		if vp.state == VoiceThinking && blink < 0.5 {
			fillRoundRect(img, ex, eY-eyeH*0.50, eyeW+4*s, 7*s, 3*s, visorBg, 0.9)
		} else if vp.sadEyes && blink < 0.5 {
			dir := 1.0
			if idx == 1 {
				dir = -1.0
			}
			fillEllipse(img, ex-dir*5*s, eY-eyeH*0.42, 16*s, 8*s, visorBg, 0.95)
		}
	}
}

func drawVoiceFace(img *image.RGBA, vp voicePose, mx, visorY, eyeShiftY, s float64) {
	my := visorY + 21*s + eyeShiftY*0.6
	w := 2.0 * math.Pi * vp.t
	switch vp.state {
	case VoiceListening:
		r := (3.6 + 2.6*vp.loud + 0.7*math.Sin(w)) * s
		fillCircle(img, mx, my, r+2.2*s, vp.glow, 0.38)
		fillCircle(img, mx, my, r, vp.accent, 0.95)
	case VoiceSpeaking:
		n := 7
		gap := 5.2 * s
		for i := 0; i < n; i++ {
			x := mx + (float64(i)-float64(n-1)/2)*gap
			env := math.Sin(math.Pi * (float64(i) + 0.5) / float64(n))
			wob := 0.5 + 0.5*math.Sin(2*w+float64(i)*1.3)
			hh := (3.2 + 13.5*env*(0.28+0.72*wob)*(0.50+0.50*vp.loud)) * s
			fillRoundRect(img, x, my, 3.4*s, hh+3*s, 1.7*s, vp.glow, 0.38)
			fillRoundRect(img, x, my, 2.4*s, hh, 1.2*s, vp.accent, 0.98)
		}
	case VoiceDone:
		drawArcStroke(img, mx, visorY+16*s+eyeShiftY*0.6, 8.8*s, 0.35, math.Pi-0.35, 3.0*s, vp.accent, 0.92)
	case VoiceFailed:
		// Small sympathetic flat/droop mouth
		fillRoundRect(img, mx, my+1*s, 11*s, 2.8*s, 1.4*s, vp.accent, 0.80)
	}
}

func drawVoiceExtras(img *image.RGBA, vp voicePose, headX, headY, s float64) {
	w := 2.0 * math.Pi * vp.t
	switch vp.state {
	case VoiceListening:
		for _, side := range []float64{-1, 1} {
			ex := headX + side*(70*s)
			for k := 0; k < 2; k++ {
				p := math.Mod(vp.t+float64(k)*0.5, 1.0)
				rr := (8 + (16+4*vp.loud)*p) * s
				a0, a1 := -0.9, 0.9
				if side < 0 {
					a0, a1 = math.Pi-0.9, math.Pi+0.9
				}
				drawArcStroke(img, ex-side*4*s, headY+2*s, rr, a0, a1, (3.0+0.8*vp.loud)*s, vp.accent, (0.95)*(1-p*0.78))
			}
		}
	case VoiceThinking:
		cx, cy := headX+34*s, headY-62*s
		if cy < 16*s {
			cy = 16 * s
		}
		for i := 0; i < 3; i++ {
			a := w + float64(i)*2*math.Pi/3
			x := cx + math.Cos(a)*17*s
			y := cy + math.Sin(a)*6.5*s
			pulse := 0.55 + 0.45*math.Sin(w+float64(i)*2.1)
			rr := (3.2 + 1.8*pulse) * s
			fillCircle(img, x, y, rr+3*s, vp.glow, 0.35*pulse)
			fillCircle(img, x, y, rr, vp.accent, 0.95)
		}
		fillCircle(img, cx-16*s, cy+11*s, 2.2*s, vp.accent, 0.80)
		fillCircle(img, cx-22*s, cy+17*s, 1.5*s, vp.accent, 0.60)
	case VoiceSpeaking:
		for i, p := range [][2]float64{{80, -30}, {90, -6}, {-84, -22}} {
			pulse := 0.5 + 0.5*math.Sin(w+float64(i)*2.1)
			x, y := headX+p[0]*s, headY+p[1]*s
			sz := (3.0 + (3.2+1.2*vp.loud)*pulse) * s
			fillRoundRect(img, x, y, 1.9*s, sz*2, 0.95*s, vp.accent, 0.85*pulse)
			fillRoundRect(img, x, y, sz*2, 1.9*s, 0.95*s, vp.accent, 0.85*pulse)
		}
	case VoiceDone:
		for i, p := range [][2]float64{{76, -28}, {-76, -24}} {
			x, y := headX+p[0]*s, headY+p[1]*s
			sz := (4.8 - float64(i)*0.8) * s
			fillRoundRect(img, x, y, 1.9*s, sz*2, 0.95*s, vp.accent, 0.82)
			fillRoundRect(img, x, y, sz*2, 1.9*s, 0.95*s, vp.accent, 0.82)
		}
	case VoiceFailed:
		// Subtle sympathetic '?' dot/arc above head
		qx, qy := headX+44*s, headY-54*s
		drawArcStroke(img, qx, qy, 7.5*s, -2.6, 0.7, 2.8*s, vp.accent, 0.88)
		fillCircle(img, qx, qy+13*s, 2.4*s, vp.accent, 0.90)
	}
}

type renderedTurnFrame struct {
	name string
	png  []byte
}

// buildConceptBTurnPack pre-renders all Concept B (Expressive Full-Body) voice-state
// frames once at startup and builds the validated TECHO5 TurnPack manifest.
func buildConceptBTurnPack() ([]renderedTurnFrame, addonapi.TurnPack, error) {
	var frames []renderedTurnFrame

	addSeries := func(prefix string, count int, vs VoiceState, loud float64) ([]string, error) {
		names := make([]string, 0, count)
		for i := 0; i < count; i++ {
			name := fmt.Sprintf("%s_%d", prefix, i)
			t := float64(i) / float64(count)
			pngBytes, err := RenderRobotEyesPNG(EyeOpts{
				Width:         turnFrameSize,
				Height:        turnFrameSize,
				Phase:         t,
				TransparentBG: true,
				Voice:         vs,
				VoiceStyle:    "expressive",
				Loud:          loud,
			})
			if err != nil {
				return nil, fmt.Errorf("render %s: %w", name, err)
			}
			frames = append(frames, renderedTurnFrame{name: name, png: pngBytes})
			names = append(names, name)
		}
		return names, nil
	}

	listenF, err := addSeries("bot_listen", 8, VoiceListening, 0.25)
	if err != nil {
		return nil, addonapi.TurnPack{}, err
	}
	listenLoudF, err := addSeries("bot_listen_loud", 4, VoiceListening, 0.95)
	if err != nil {
		return nil, addonapi.TurnPack{}, err
	}
	thinkF, err := addSeries("bot_think", 8, VoiceThinking, 0.35)
	if err != nil {
		return nil, addonapi.TurnPack{}, err
	}
	replyF, err := addSeries("bot_reply", 8, VoiceSpeaking, 0.35)
	if err != nil {
		return nil, addonapi.TurnPack{}, err
	}
	replyLoudF, err := addSeries("bot_reply_loud", 4, VoiceSpeaking, 0.95)
	if err != nil {
		return nil, addonapi.TurnPack{}, err
	}
	doneF, err := addSeries("bot_done", 2, VoiceDone, 0.5)
	if err != nil {
		return nil, addonapi.TurnPack{}, err
	}
	failF, err := addSeries("bot_fail", 2, VoiceFailed, 0.2)
	if err != nil {
		return nil, addonapi.TurnPack{}, err
	}

	shade := 0.55
	// At is intentionally nil with Place: TurnAbove so TECHO5 automatically centers the
	// 240x240 robot in the safe square between the top amber mic-open strip (y=60) and
	// the bottom 2-line caption band (y=368 on 960x480), preventing any caption overlap.
	pack := addonapi.TurnPack{
		Place: addonapi.TurnAbove,
		Over:  turnOverlayMode,
		Shade: &shade,
		Phases: map[string]addonapi.TurnPhase{
			addonapi.TurnListening: {
				Frames: listenF,
				FPS:    turnPackFPS,
				Loud:   listenLoudF,
			},
			addonapi.TurnThinking: {
				Frames: thinkF,
				FPS:    turnPackFPS,
			},
			addonapi.TurnReplying: {
				Frames: replyF,
				FPS:    turnPackFPS,
				Loud:   replyLoudF,
			},
			addonapi.TurnDone: {
				Frames: doneF,
				FPS:    4,
				Once:   true,
			},
			addonapi.TurnFailed: {
				Frames: failF,
				FPS:    2,
			},
		},
	}
	if err := addonapi.ValidTurnPack(&pack, nil); err != nil {
		return nil, addonapi.TurnPack{}, fmt.Errorf("invalid Concept B turn pack: %w", err)
	}
	return frames, pack, nil
}
