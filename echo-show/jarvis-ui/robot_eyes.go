package main

import (
	"bytes"
	"image"
	"image/color"
	"image/jpeg"
	"image/png"
	"math"
	"sync"
)

type RobotMood string

const (
	MoodIdle       RobotMood = "idle"
	MoodFocused    RobotMood = "focused"
	MoodDistracted RobotMood = "distracted"
	MoodHappy      RobotMood = "happy"
	MoodSad        RobotMood = "sad"
	MoodAway       RobotMood = "away"
)

// EyeOpts controls one frame of the full-body Jarvis robot renderer.
type EyeOpts struct {
	Width         int
	Height        int
	GazeX         float64 // -1 (viewer left) .. +1 (viewer right)
	GazeY         float64 // -1 (up) .. +1 (down)
	Blink         float64 // 0 (open) .. 1 (closed)
	Mood          RobotMood
	Waving        bool
	WaveSide      string  // "left" or "right"
	Phase         float64 // monotonic seconds for breathing & wave oscillation
	WorkBanner    bool
	TransparentBG bool       // true for TECHO5 turn-pack overlay PNGs
	Voice         VoiceState // non-empty renders Concept B voice-state poses
	VoiceStyle    string     // "expressive" (Concept B default)
	Loud          float64    // 0..1 loudness accent for voice frames
}

func clampf(v, lo, hi float64) float64 {
	if v < lo {
		return lo
	}
	if v > hi {
		return hi
	}
	return v
}

// blendPx blends c over img(x,y) using straight-alpha Porter-Duff "over" when
// the destination pixel is transparent/semi-transparent, or a fast integer lerp
// when the destination pixel is opaque (all live screensaver / work-mode frames).
func blendPx(img *image.RGBA, x, y int, c color.RGBA, alpha float64) {
	if alpha <= 0 {
		return
	}
	b := img.Bounds()
	if x < 0 || y < 0 || x >= b.Dx() || y >= b.Dy() {
		return
	}
	if alpha > 1 {
		alpha = 1
	}
	i := img.PixOffset(x, y)
	dstA := img.Pix[i+3]
	if dstA == 255 {
		a := uint32(alpha*256.0 + 0.5)
		if a >= 256 {
			img.Pix[i+0] = c.R
			img.Pix[i+1] = c.G
			img.Pix[i+2] = c.B
			return
		}
		inv := 256 - a
		img.Pix[i+0] = uint8((uint32(img.Pix[i+0])*inv + uint32(c.R)*a) >> 8)
		img.Pix[i+1] = uint8((uint32(img.Pix[i+1])*inv + uint32(c.G)*a) >> 8)
		img.Pix[i+2] = uint8((uint32(img.Pix[i+2])*inv + uint32(c.B)*a) >> 8)
		return
	}
	// Transparent/semi-transparent destination (turn-pack PNG overlays):
	// convert premultiplied RGBA correctly as Go's image.RGBA expects.
	sa := alpha
	da := float64(dstA) / 255.0
	outA := sa + da*(1.0-sa)
	if outA <= 1e-6 {
		return
	}
	invS := 1.0 - sa
	// image.RGBA stores premultiplied RGB channels
	img.Pix[i+0] = uint8(clampf(float64(c.R)*sa+float64(img.Pix[i+0])*invS, 0, 255))
	img.Pix[i+1] = uint8(clampf(float64(c.G)*sa+float64(img.Pix[i+1])*invS, 0, 255))
	img.Pix[i+2] = uint8(clampf(float64(c.B)*sa+float64(img.Pix[i+2])*invS, 0, 255))
	img.Pix[i+3] = uint8(clampf(outA*255.0+0.5, 0, 255))
}

func fillCircle(img *image.RGBA, cx, cy, r float64, c color.RGBA, maxA float64) {
	if r <= 0 || maxA <= 0 {
		return
	}
	bw, bh := img.Bounds().Dx(), img.Bounds().Dy()
	minX := max(0, int(math.Floor(cx-r-1.5)))
	maxX := min(bw-1, int(math.Ceil(cx+r+1.5)))
	minY := max(0, int(math.Floor(cy-r-1.5)))
	maxY := min(bh-1, int(math.Ceil(cy+r+1.5)))
	rLim := r + 1.0
	rLim2 := rLim * rLim
	rIn := r - 0.5
	rIn2 := 0.0
	if rIn > 0 {
		rIn2 = rIn * rIn
	}
	for y := minY; y <= maxY; y++ {
		dy := float64(y) - cy
		dy2 := dy * dy
		for x := minX; x <= maxX; x++ {
			dx := float64(x) - cx
			d2 := dx*dx + dy2
			if d2 >= rLim2 {
				continue
			}
			if d2 <= rIn2 {
				blendPx(img, x, y, c, maxA)
				continue
			}
			d := math.Sqrt(d2)
			a := clampf(r+0.5-d, 0, 1) * maxA
			blendPx(img, x, y, c, a)
		}
	}
}

func fillEllipse(img *image.RGBA, cx, cy, rx, ry float64, c color.RGBA, maxA float64) {
	if rx <= 0 || ry <= 0 || maxA <= 0 {
		return
	}
	bw, bh := img.Bounds().Dx(), img.Bounds().Dy()
	minX := max(0, int(math.Floor(cx-rx-1.5)))
	maxX := min(bw-1, int(math.Ceil(cx+rx+1.5)))
	minY := max(0, int(math.Floor(cy-ry-1.5)))
	maxY := min(bh-1, int(math.Ceil(cy+ry+1.5)))
	invRx := 1.0 / rx
	invRy := 1.0 / ry
	minR := math.Min(rx, ry)
	lim := 1.0 + 1.5/minR
	lim2 := lim * lim
	for y := minY; y <= maxY; y++ {
		ny := (float64(y) - cy) * invRy
		ny2 := ny * ny
		for x := minX; x <= maxX; x++ {
			nx := (float64(x) - cx) * invRx
			d2 := nx*nx + ny2
			if d2 >= lim2 {
				continue
			}
			d := math.Sqrt(d2)
			edge := (1.0 - d) * minR
			a := clampf(edge+0.5, 0, 1) * maxA
			blendPx(img, x, y, c, a)
		}
	}
}

// fillRoundRect draws an anti-aliased rounded rectangle centered at (cx, cy).
func fillRoundRect(img *image.RGBA, cx, cy, w, h, r float64, c color.RGBA, maxA float64) {
	if w <= 0 || h <= 0 || maxA <= 0 {
		return
	}
	hw := w * 0.5
	hh := h * 0.5
	if r > hw {
		r = hw
	}
	if r > hh {
		r = hh
	}
	bw, bh := img.Bounds().Dx(), img.Bounds().Dy()
	minX := max(0, int(math.Floor(cx-hw-1.5)))
	maxX := min(bw-1, int(math.Ceil(cx+hw+1.5)))
	minY := max(0, int(math.Floor(cy-hh-1.5)))
	maxY := min(bh-1, int(math.Ceil(cy+hh+1.5)))
	ix := hw - r
	iy := hh - r
	rLim := r + 1.0
	rLim2 := rLim * rLim
	for y := minY; y <= maxY; y++ {
		qy := math.Abs(float64(y)-cy) - iy
		for x := minX; x <= maxX; x++ {
			qx := math.Abs(float64(x)-cx) - ix
			if qx <= 0 && qy <= 0 {
				d := math.Max(qx, qy) - r
				if d < -0.5 {
					blendPx(img, x, y, c, maxA)
				} else if d < 1.0 {
					blendPx(img, x, y, c, clampf(0.5-d, 0, 1)*maxA)
				}
				continue
			}
			mx := math.Max(qx, 0)
			my := math.Max(qy, 0)
			d2 := mx*mx + my*my
			if d2 >= rLim2 {
				continue
			}
			d := math.Sqrt(d2) - r
			if d < 1.0 {
				blendPx(img, x, y, c, clampf(0.5-d, 0, 1)*maxA)
			}
		}
	}
}

// drawCapsule draws a smooth anti-aliased rounded limb segment from (x1,y1) to (x2,y2) with radius r.
func drawCapsule(img *image.RGBA, x1, y1, x2, y2, r float64, c color.RGBA, shade color.RGBA) {
	if r <= 0 {
		return
	}
	bw, bh := img.Bounds().Dx(), img.Bounds().Dy()
	minX := max(0, int(math.Floor(math.Min(x1, x2)-r-1.5)))
	maxX := min(bw-1, int(math.Ceil(math.Max(x1, x2)+r+1.5)))
	minY := max(0, int(math.Floor(math.Min(y1, y2)-r-1.5)))
	maxY := min(bh-1, int(math.Ceil(math.Max(y1, y2)+r+1.5)))
	dx := x2 - x1
	dy := y2 - y1
	l2 := dx*dx + dy*dy
	invL2 := 0.0
	if l2 > 1e-6 {
		invL2 = 1.0 / l2
	}
	rLim := r + 1.0
	rLim2 := rLim * rLim
	invR := 1.0 / r
	for y := minY; y <= maxY; y++ {
		py := float64(y) - y1
		for x := minX; x <= maxX; x++ {
			px := float64(x) - x1
			t := clampf((px*dx+py*dy)*invL2, 0, 1)
			cx := x1 + t*dx
			cy := y1 + t*dy
			ex := float64(x) - cx
			ey := float64(y) - cy
			d2 := ex*ex + ey*ey
			if d2 >= rLim2 {
				continue
			}
			d := math.Sqrt(d2)
			a := clampf(r+0.5-d, 0, 1)
			lit := clampf(0.55-(ey*invR)*0.35-(ex*invR)*0.20, 0, 1)
			col := color.RGBA{
				R: uint8(float64(shade.R)*(1-lit) + float64(c.R)*lit),
				G: uint8(float64(shade.G)*(1-lit) + float64(c.G)*lit),
				B: uint8(float64(shade.B)*(1-lit) + float64(c.B)*lit),
				A: 255,
			}
			blendPx(img, x, y, col, a)
		}
	}
}

// drawArcStroke draws a crisp anti-aliased circular arc (used for wave motion lines & happy eyes).
func drawArcStroke(img *image.RGBA, cx, cy, r, a0, a1, thickness float64, c color.RGBA, maxA float64) {
	if r <= 0 || thickness <= 0 || maxA <= 0 {
		return
	}
	halfT := thickness * 0.5
	bw, bh := img.Bounds().Dx(), img.Bounds().Dy()
	minX := max(0, int(math.Floor(cx-r-halfT-1.5)))
	maxX := min(bw-1, int(math.Ceil(cx+r+halfT+1.5)))
	minY := max(0, int(math.Floor(cy-r-halfT-1.5)))
	maxY := min(bh-1, int(math.Ceil(cy+r+halfT+1.5)))
	rMin := r - halfT - 1.2
	if rMin < 0 {
		rMin = 0
	}
	rMax := r + halfT + 1.2
	rMin2 := rMin * rMin
	rMax2 := rMax * rMax
	for y := minY; y <= maxY; y++ {
		vy := float64(y) - cy
		vy2 := vy * vy
		for x := minX; x <= maxX; x++ {
			vx := float64(x) - cx
			d2 := vx*vx + vy2
			if d2 < rMin2 || d2 > rMax2 {
				continue
			}
			ang := math.Atan2(vy, vx)
			if ang < a0 || ang > a1 {
				continue
			}
			rd := math.Abs(math.Sqrt(d2) - r)
			if rd > halfT+1.2 {
				continue
			}
			a := clampf(halfT+0.5-rd, 0, 1) * maxA
			blendPx(img, x, y, c, a)
		}
	}
}

func moodEyeColors(m RobotMood, waving bool) (core color.RGBA, glow color.RGBA) {
	if waving {
		return color.RGBA{125, 255, 232, 255}, color.RGBA{24, 210, 195, 255}
	}
	switch m {
	case MoodFocused:
		return color.RGBA{105, 252, 200, 255}, color.RGBA{16, 185, 135, 255}
	case MoodDistracted:
		return color.RGBA{255, 214, 102, 255}, color.RGBA{234, 150, 20, 255}
	case MoodHappy:
		return color.RGBA{118, 255, 216, 255}, color.RGBA{20, 210, 175, 255}
	case MoodSad:
		return color.RGBA{255, 132, 158, 255}, color.RGBA{220, 56, 98, 255}
	case MoodAway:
		return color.RGBA{115, 180, 215, 255}, color.RGBA{40, 105, 150, 255}
	default:
		return color.RGBA{105, 240, 255, 255}, color.RGBA{22, 175, 235, 255}
	}
}

type bgKey struct {
	w, h int
}

var (
	bgCacheMu sync.Mutex
	bgCache   = map[bgKey][]byte{}
)

func cachedBackgroundPix(w, h int) []byte {
	k := bgKey{w: w, h: h}
	bgCacheMu.Lock()
	if pix, ok := bgCache[k]; ok {
		bgCacheMu.Unlock()
		return pix
	}
	bgCacheMu.Unlock()

	pix := make([]byte, w*h*4)
	bgR, bgG, bgB := 7.0, 11.0, 20.0
	cx0 := float64(w) * 0.5
	cy0 := float64(h) * 0.48
	invW := 1.0 / (float64(w) * 0.55)
	invH := 1.0 / (float64(h) * 0.65)
	for y := 0; y < h; y++ {
		dy := (float64(y) - cy0) * invH
		dy2 := dy * dy
		row := y * w * 4
		for x := 0; x < w; x++ {
			dx := (float64(x) - cx0) * invW
			vign := math.Exp(-(dx*dx + dy2) * 1.1)
			i := row + x*4
			pix[i+0] = uint8(bgR + 10*vign)
			pix[i+1] = uint8(bgG + 18*vign)
			pix[i+2] = uint8(bgB + 32*vign)
			pix[i+3] = 255
		}
	}
	bgCacheMu.Lock()
	bgCache[k] = pix
	bgCacheMu.Unlock()
	return pix
}

// renderRobotInto draws the full-body cute animated Jarvis robot into dst (allocating if nil or mismatched).
// voiceHomeScale / voiceHomeLift shrink and raise the live 480x240 home-page robot while it shows a
// Concept B voice pose, keeping it above TECHO5's bottom caption strip.
const (
	voiceHomeScale = 0.80
	voiceHomeLift  = 0.075
)

func renderRobotInto(dst *image.RGBA, opts EyeOpts) *image.RGBA {
	w, h := opts.Width, opts.Height
	if w <= 0 {
		w = 480
	}
	if h <= 0 {
		h = 240
	}
	if dst == nil || dst.Bounds().Dx() != w || dst.Bounds().Dy() != h {
		dst = image.NewRGBA(image.Rect(0, 0, w, h))
	}
	if opts.TransparentBG {
		clear(dst.Pix)
	} else {
		copy(dst.Pix, cachedBackgroundPix(w, h))
	}
	img := dst

	gx := clampf(opts.GazeX, -1, 1)
	gy := clampf(opts.GazeY, -1, 1)
	blink := clampf(opts.Blink, 0, 1)
	eyeCore, eyeGlow := moodEyeColors(opts.Mood, opts.Waving)

	// Unified scale factor so full-body robot fits nicely in 480x240, 320x240, and 240x240 turn frames.
	// For square transparent turn frames, scale slightly (0.86) so orbiting thinking dots and wide
	// speaking gestures + sparkles stay comfortably inside the 240x240 square with zero clipping.
	s := float64(h) / 240.0
	yOff := 0.0
	if opts.TransparentBG && w == h {
		s = (float64(h) / 240.0) * 0.86
		yOff = float64(h) * 0.09
	} else if vp0 := opts.Voice; (vp0 != VoiceNone && vp0 != VoiceIdle) && w == 2*h {
		// Live home-page robot (480x240) during a voice turn: TECHO5 lays its spoken captions over
		// the foot of the page (2 lines start at ~80% of the height). Draw the same Concept B robot a
		// little smaller and higher so its feet, hands and floor shadow stay clear of the captions.
		s = (float64(h) / 240.0) * voiceHomeScale
		yOff = -float64(h) * voiceHomeLift
	}

	vp := voicePoseFor(opts, s)
	bob := math.Sin(opts.Phase*2.1) * 2.4 * s
	if opts.Waving || opts.Mood == MoodHappy {
		bob = math.Abs(math.Sin(opts.Phase*5.2)) * -4.0 * s
	}
	if vp.active {
		eyeCore, eyeGlow = vp.accent, vp.glow
		bob = vp.bob
		gx = vp.gx
		gy = vp.gy
	}

	// Base center & subtle whole-body lean toward viewer's real position
	centerX := float64(w) * 0.5
	bodyX := centerX + gx*5.5*s
	headX := centerX + gx*11.0*s
	headY := yOff + 88.0*s + gy*4.0*s + bob
	torsoY := yOff + 163.0*s + bob*0.65
	floorY := yOff + 219.0*s

	// Shell colors (glossy pearl-white helmet & cool slate body)
	shellLight := color.RGBA{236, 242, 249, 255}
	shellMid := color.RGBA{186, 198, 214, 255}
	shellDark := color.RGBA{98, 114, 136, 255}
	jointCol := color.RGBA{56, 70, 90, 255}
	visorBg := color.RGBA{9, 14, 24, 255}

	// 1. Soft glowing floor shadow beneath feet
	if !opts.TransparentBG {
		fillEllipse(img, bodyX, floorY, 52*s, 11*s, eyeGlow, 0.22)
		fillEllipse(img, bodyX, floorY, 36*s, 7*s, color.RGBA{3, 6, 12, 255}, 0.72)
	} else {
		fillEllipse(img, bodyX, floorY, 46*s, 9*s, eyeGlow, 0.28)
		fillEllipse(img, bodyX, floorY, 32*s, 6*s, color.RGBA{4, 8, 16, 255}, 0.55)
	}

	// 2. Cute stubby rounded legs & boots
	legSpread := 16.5 * s
	legTopY := torsoY + 23*s
	footY := floorY - 6*s
	drawCapsule(img, bodyX-legSpread, legTopY, bodyX-legSpread-1.5*s, footY, 9.2*s, shellLight, shellDark)
	drawCapsule(img, bodyX+legSpread, legTopY, bodyX+legSpread+1.5*s, footY, 9.2*s, shellLight, shellDark)
	fillEllipse(img, bodyX-legSpread-2*s, footY+4*s, 11*s, 5.5*s, jointCol, 1.0)
	fillEllipse(img, bodyX+legSpread+2*s, footY+4*s, 11*s, 5.5*s, jointCol, 1.0)

	// 3. Articulated Left & Right Arms
	shL_x, shL_y := bodyX-32*s, torsoY-12*s
	shR_x, shR_y := bodyX+32*s, torsoY-12*s
	armSwing := math.Sin(opts.Phase*2.1) * 3.0 * s

	handL_x, handL_y := shL_x-13*s, torsoY+16*s+armSwing
	handR_x, handR_y := shR_x+13*s, torsoY+16*s-armSwing
	elbowL_x, elbowL_y := (shL_x+handL_x)*0.5-3*s, (shL_y+handL_y)*0.5+2*s
	elbowR_x, elbowR_y := (shR_x+handR_x)*0.5+3*s, (shR_y+handR_y)*0.5+2*s

	applyVoiceArms(&vp, opts, s, bodyX, torsoY, headX, headY)

	if vp.poseArms {
		elbowL_x, elbowL_y = vp.elx, vp.ely
		handL_x, handL_y = vp.hlx, vp.hly
		elbowR_x, elbowR_y = vp.erx, vp.ery
		handR_x, handR_y = vp.hrx, vp.hry
	} else if opts.Waving {
		waveOsc := math.Sin(opts.Phase * 12.5)
		if opts.WaveSide == "left" {
			elbowL_x, elbowL_y = shL_x-22*s, shL_y-14*s
			handL_x = elbowL_x - 10*s + waveOsc*18*s
			handL_y = elbowL_y - 26*s - math.Abs(waveOsc)*4*s
			handR_x, handR_y = shR_x+16*s, torsoY+10*s
			elbowR_x, elbowR_y = (shR_x+handR_x)*0.5+2*s, (shR_y+handR_y)*0.5
		} else {
			elbowR_x, elbowR_y = shR_x+22*s, shR_y-14*s
			handR_x = elbowR_x + 10*s + waveOsc*18*s
			handR_y = elbowR_y - 26*s - math.Abs(waveOsc)*4*s
			handL_x, handL_y = shL_x-16*s, torsoY+10*s
			elbowL_x, elbowL_y = (shL_x+handL_x)*0.5-2*s, (shL_y+handL_y)*0.5
		}
	} else if opts.Mood == MoodHappy {
		cheer := math.Sin(opts.Phase*9.0) * 6.0 * s
		elbowL_x, elbowL_y = shL_x-18*s, shL_y-12*s
		handL_x, handL_y = elbowL_x-12*s, elbowL_y-26*s+cheer
		elbowR_x, elbowR_y = shR_x+18*s, shR_y-12*s
		handR_x, handR_y = elbowR_x+12*s, elbowR_y-26*s-cheer
	} else if opts.Mood == MoodSad {
		handL_x, handL_y = shL_x-6*s, torsoY+26*s
		handR_x, handR_y = shR_x+6*s, torsoY+26*s
		elbowL_x, elbowL_y = shL_x-7*s, torsoY+8*s
		elbowR_x, elbowR_y = shR_x+7*s, torsoY+8*s
	}

	// Shoulder joints
	fillCircle(img, shL_x, shL_y, 7.5*s, jointCol, 1.0)
	fillCircle(img, shR_x, shR_y, 7.5*s, jointCol, 1.0)

	// Draw arms behind torso unless thinking (chin hand drawn after head/torso!)
	thinkingHandInFront := vp.active && vp.state == VoiceThinking && vp.poseArms
	drawCapsule(img, shL_x, shL_y, elbowL_x, elbowL_y, 7.2*s, shellLight, shellDark)
	drawCapsule(img, elbowL_x, elbowL_y, handL_x, handL_y, 6.8*s, shellLight, shellDark)
	if !thinkingHandInFront {
		drawCapsule(img, shR_x, shR_y, elbowR_x, elbowR_y, 7.2*s, shellLight, shellDark)
		drawCapsule(img, elbowR_x, elbowR_y, handR_x, handR_y, 6.8*s, shellLight, shellDark)
	}
	fillCircle(img, handL_x, handL_y, 8.8*s, shellLight, 1.0)
	fillCircle(img, handL_x-1*s, handL_y-1.5*s, 4.0*s, color.RGBA{255, 255, 255, 255}, 0.45)
	if !thinkingHandInFront {
		fillCircle(img, handR_x, handR_y, 8.8*s, shellLight, 1.0)
		fillCircle(img, handR_x-1*s, handR_y-1.5*s, 4.0*s, color.RGBA{255, 255, 255, 255}, 0.45)
	}

	// Cute wave motion arcs beside the waving hand!
	if opts.Waving && !vp.active {
		wx, wy := handR_x, handR_y
		a0, a1 := -0.95, 0.35
		if opts.WaveSide == "left" {
			wx, wy = handL_x, handL_y
			a0, a1 = math.Pi-0.35, math.Pi+0.95
		}
		pulse := 0.55 + 0.45*math.Abs(math.Sin(opts.Phase*12.5))
		drawArcStroke(img, wx, wy, 17*s, a0, a1, 2.6*s, eyeCore, 0.85*pulse)
		drawArcStroke(img, wx, wy, 25*s, a0+0.12, a1-0.12, 2.2*s, eyeGlow, 0.60*pulse)
	}

	// 4. Compact Rounded Torso
	fillRoundRect(img, bodyX, torsoY, 68*s, 56*s, 24*s, shellDark, 1.0)
	fillRoundRect(img, bodyX-1.5*s, torsoY-2*s, 62*s, 50*s, 21*s, shellLight, 1.0)
	fillRoundRect(img, bodyX, torsoY+2*s, 36*s, 20*s, 10*s, jointCol, 0.85)
	corePulse := 0.72 + 0.28*math.Sin(opts.Phase*3.0)
	if vp.active {
		corePulse = vp.corePulse
	}
	fillCircle(img, bodyX, torsoY+2*s, 10.5*s, eyeGlow, 0.32*corePulse)
	fillCircle(img, bodyX, torsoY+2*s, 5.2*s, eyeCore, 0.95)
	fillRoundRect(img, (bodyX+headX)*0.5, torsoY-30*s, 22*s, 14*s, 6*s, jointCol, 1.0)

	// 5. Oversized Cute Glossy Round Helmet Head
	headW, headH := 128*s, 106*s
	earAlpha := 0.80
	if vp.active {
		earAlpha = 0.55 + 0.45*vp.earPulse
	}
	fillRoundRect(img, headX-headW*0.5-3*s, headY+2*s, 12*s, 30*s, 6*s, shellMid, 1.0)
	fillRoundRect(img, headX+headW*0.5+3*s, headY+2*s, 12*s, 30*s, 6*s, shellMid, 1.0)
	fillCircle(img, headX-headW*0.5-3*s, headY+2*s, 3.2*s, eyeCore, earAlpha)
	fillCircle(img, headX+headW*0.5+3*s, headY+2*s, 3.2*s, eyeCore, earAlpha)

	fillRoundRect(img, headX, headY+2*s, headW+4*s, headH+4*s, 48*s, shellDark, 1.0)
	fillRoundRect(img, headX, headY, headW, headH, 46*s, shellLight, 1.0)
	fillEllipse(img, headX-14*s, headY-39*s, 34*s, 9*s, color.RGBA{255, 255, 255, 255}, 0.55)

	// Deep glossy dark glass visor
	visorW, visorH := 102*s, 74*s
	visorX := headX + gx*3.0*s
	visorY := headY + 3*s + gy*2.0*s
	fillRoundRect(img, visorX, visorY, visorW+4*s, visorH+4*s, 34*s, color.RGBA{34, 46, 66, 255}, 1.0)
	fillRoundRect(img, visorX, visorY, visorW, visorH, 32*s, visorBg, 1.0)
	fillEllipse(img, visorX-16*s, visorY-24*s, 26*s, 6*s, color.RGBA{180, 215, 255, 255}, 0.14)

	// 6. Expressive Glowing Eyes Inside Visor
	eyeShiftX := gx * 16.0 * s
	eyeShiftY := gy * 9.5 * s
	eyeSpread := 21.5 * s
	lEx := visorX - eyeSpread + eyeShiftX
	rEx := visorX + eyeSpread + eyeShiftX
	eY := visorY + 2*s + eyeShiftY

	if vp.active {
		drawVoiceEyes(img, vp, lEx, rEx, eY, s, blink, visorBg)
		drawVoiceFace(img, vp, visorX+eyeShiftX*0.65, visorY, eyeShiftY, s)
	} else if opts.Waving || opts.Mood == MoodHappy {
		for _, ex := range []float64{lEx, rEx} {
			fillCircle(img, ex, eY+2*s, 18*s, eyeGlow, 0.24)
			drawArcStroke(img, ex, eY+9*s, 13.5*s, -2.55, -0.59, 6.2*s, eyeCore, 0.98)
			drawArcStroke(img, ex, eY+9*s, 13.5*s, -2.45, -0.69, 2.5*s, color.RGBA{235, 255, 255, 255}, 0.70)
		}
		drawArcStroke(img, visorX+eyeShiftX*0.65, visorY+16*s+eyeShiftY*0.6, 8.5*s, 0.35, math.Pi-0.35, 2.8*s, eyeCore, 0.85)
	} else {
		eyeW := 22.0 * s
		eyeH := 30.0 * s * (1.0 - 0.88*blink)
		if eyeH < 3.5*s {
			eyeH = 3.5 * s
		}
		for idx, ex := range []float64{lEx, rEx} {
			curH := eyeH
			if opts.Mood == MoodDistracted && idx == 1 {
				curH *= 0.80
			}
			fillEllipse(img, ex, eY, eyeW*0.95, curH*0.85, eyeGlow, 0.28)
			fillRoundRect(img, ex, eY, eyeW, curH, math.Min(eyeW, curH)*0.48, eyeCore, 0.98)
			if blink < 0.55 {
				fillCircle(img, ex-4.0*s, eY-curH*0.22, 3.6*s, color.RGBA{255, 255, 255, 255}, 0.88)
				fillCircle(img, ex+3.5*s, eY+curH*0.18, 1.8*s, color.RGBA{255, 255, 255, 255}, 0.55)
			}
			if opts.Mood == MoodFocused && blink < 0.5 {
				fillRoundRect(img, ex, eY-curH*0.48, eyeW+4*s, 6.5*s, 3*s, visorBg, 0.92)
			} else if opts.Mood == MoodSad && blink < 0.5 {
				dir := 1.0
				if idx == 1 {
					dir = -1.0
				}
				fillEllipse(img, ex-dir*5*s, eY-curH*0.42, 16*s, 8*s, visorBg, 0.95)
			}
		}
	}

	// Thinking hand drawn in front of helmet chin so it visibly rests on the chin
	if thinkingHandInFront {
		drawCapsule(img, shR_x, shR_y, elbowR_x, elbowR_y, 7.2*s, shellLight, shellDark)
		drawCapsule(img, elbowR_x, elbowR_y, handR_x, handR_y, 6.8*s, shellLight, shellDark)
		fillCircle(img, handR_x, handR_y, 8.8*s, shellLight, 1.0)
		fillCircle(img, handR_x-1*s, handR_y-1.5*s, 4.0*s, color.RGBA{255, 255, 255, 255}, 0.45)
	}

	if vp.active {
		drawVoiceExtras(img, vp, headX, headY, s)
	}

	return img
}

func renderRobotImage(opts EyeOpts) *image.RGBA {
	return renderRobotInto(nil, opts)
}

func RenderRobotEyesPNG(opts EyeOpts) ([]byte, error) {
	img := renderRobotImage(opts)
	var buf bytes.Buffer
	enc := png.Encoder{CompressionLevel: png.BestSpeed}
	if err := enc.Encode(&buf, img); err != nil {
		return nil, err
	}
	return buf.Bytes(), nil
}

var (
	liveRenderMu  sync.Mutex
	liveRenderImg *image.RGBA
	liveRenderBuf bytes.Buffer
)

// RenderRobotEyesJPEG renders the full-body animated Jarvis robot and encodes as JPEG,
// reusing scratch buffers to eliminate 460 KB/frame allocations on Echo Show 5 ARM.
func RenderRobotEyesJPEG(opts EyeOpts) ([]byte, error) {
	liveRenderMu.Lock()
	defer liveRenderMu.Unlock()
	liveRenderImg = renderRobotInto(liveRenderImg, opts)
	liveRenderBuf.Reset()
	if err := jpeg.Encode(&liveRenderBuf, liveRenderImg, &jpeg.Options{Quality: 75}); err != nil {
		return nil, err
	}
	out := make([]byte, liveRenderBuf.Len())
	copy(out, liveRenderBuf.Bytes())
	return out, nil
}

// RenderWorkModeBG renders the clean deep-navy studio background for the Work Mode scene.
func RenderWorkModeBG() ([]byte, error) {
	w, h := 480, 240
	img := image.NewRGBA(image.Rect(0, 0, w, h))
	cx0 := float64(w) * 0.35
	cy0 := float64(h) * 0.50
	for y := 0; y < h; y++ {
		for x := 0; x < w; x++ {
			dx := (float64(x) - cx0) / (float64(w) * 0.65)
			dy := (float64(y) - cy0) / (float64(h) * 0.70)
			vign := math.Exp(-(dx*dx + dy*dy) * 1.1)
			i := img.PixOffset(x, y)
			img.Pix[i+0] = uint8(7 + 9*vign)
			img.Pix[i+1] = uint8(11 + 16*vign)
			img.Pix[i+2] = uint8(20 + 28*vign)
			img.Pix[i+3] = 255
		}
	}
	var buf bytes.Buffer
	if err := jpeg.Encode(&buf, img, &jpeg.Options{Quality: 86}); err != nil {
		return nil, err
	}
	return buf.Bytes(), nil
}
