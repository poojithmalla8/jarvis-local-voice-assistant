package main

import (
	"bytes"
	"image"
	"image/color"
	"image/jpeg"
	"image/png"
	"math"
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
	Width      int
	Height     int
	GazeX      float64 // -1 (viewer left) .. +1 (viewer right)
	GazeY      float64 // -1 (up) .. +1 (down)
	Blink      float64 // 0 (open) .. 1 (closed)
	Mood       RobotMood
	Waving     bool
	WaveSide   string  // "left" or "right"
	Phase      float64 // monotonic seconds for breathing & wave oscillation
	WorkBanner bool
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

func blendPx(img *image.RGBA, x, y int, c color.RGBA, alpha float64) {
	if alpha <= 0 || x < 0 || y < 0 || x >= img.Bounds().Dx() || y >= img.Bounds().Dy() {
		return
	}
	if alpha > 1 {
		alpha = 1
	}
	i := img.PixOffset(x, y)
	inv := 1.0 - alpha
	img.Pix[i+0] = uint8(float64(img.Pix[i+0])*inv + float64(c.R)*alpha)
	img.Pix[i+1] = uint8(float64(img.Pix[i+1])*inv + float64(c.G)*alpha)
	img.Pix[i+2] = uint8(float64(img.Pix[i+2])*inv + float64(c.B)*alpha)
	img.Pix[i+3] = 255
}

func fillCircle(img *image.RGBA, cx, cy, r float64, c color.RGBA, maxA float64) {
	minX := int(math.Floor(cx - r - 2))
	maxX := int(math.Ceil(cx + r + 2))
	minY := int(math.Floor(cy - r - 2))
	maxY := int(math.Ceil(cy + r + 2))
	for y := minY; y <= maxY; y++ {
		for x := minX; x <= maxX; x++ {
			d := math.Hypot(float64(x)-cx, float64(y)-cy)
			if d < r+1.0 {
				a := clampf(r+0.5-d, 0, 1) * maxA
				blendPx(img, x, y, c, a)
			}
		}
	}
}

func fillEllipse(img *image.RGBA, cx, cy, rx, ry float64, c color.RGBA, maxA float64) {
	if rx <= 0 || ry <= 0 {
		return
	}
	minX := int(math.Floor(cx - rx - 2))
	maxX := int(math.Ceil(cx + rx + 2))
	minY := int(math.Floor(cy - ry - 2))
	maxY := int(math.Ceil(cy + ry + 2))
	for y := minY; y <= maxY; y++ {
		for x := minX; x <= maxX; x++ {
			nx := (float64(x) - cx) / rx
			ny := (float64(y) - cy) / ry
			d := math.Hypot(nx, ny)
			if d < 1.0+1.5/math.Min(rx, ry) {
				edge := (1.0 - d) * math.Min(rx, ry)
				a := clampf(edge+0.5, 0, 1) * maxA
				blendPx(img, x, y, c, a)
			}
		}
	}
}

// fillRoundRect draws an anti-aliased rounded rectangle centered at (cx, cy).
func fillRoundRect(img *image.RGBA, cx, cy, w, h, r float64, c color.RGBA, maxA float64) {
	hw := w * 0.5
	hh := h * 0.5
	if r > hw {
		r = hw
	}
	if r > hh {
		r = hh
	}
	minX := int(math.Floor(cx - hw - 2))
	maxX := int(math.Ceil(cx + hw + 2))
	minY := int(math.Floor(cy - hh - 2))
	maxY := int(math.Ceil(cy + hh + 2))
	for y := minY; y <= maxY; y++ {
		for x := minX; x <= maxX; x++ {
			qx := math.Abs(float64(x)-cx) - (hw - r)
			qy := math.Abs(float64(y)-cy) - (hh - r)
			d := math.Hypot(math.Max(qx, 0), math.Max(qy, 0)) + math.Min(math.Max(qx, qy), 0) - r
			if d < 1.0 {
				a := clampf(0.5-d, 0, 1) * maxA
				blendPx(img, x, y, c, a)
			}
		}
	}
}

// drawCapsule draws a smooth anti-aliased rounded limb segment from (x1,y1) to (x2,y2) with radius r.
func drawCapsule(img *image.RGBA, x1, y1, x2, y2, r float64, c color.RGBA, shade color.RGBA) {
	minX := int(math.Floor(math.Min(x1, x2) - r - 2))
	maxX := int(math.Ceil(math.Max(x1, x2) + r + 2))
	minY := int(math.Floor(math.Min(y1, y2) - r - 2))
	maxY := int(math.Ceil(math.Max(y1, y2) + r + 2))
	dx := x2 - x1
	dy := y2 - y1
	l2 := dx*dx + dy*dy
	for y := minY; y <= maxY; y++ {
		for x := minX; x <= maxX; x++ {
			px := float64(x) - x1
			py := float64(y) - y1
			t := 0.0
			if l2 > 1e-6 {
				t = clampf((px*dx+py*dy)/l2, 0, 1)
			}
			cx := x1 + t*dx
			cy := y1 + t*dy
			d := math.Hypot(float64(x)-cx, float64(y)-cy)
			if d < r+1.0 {
				a := clampf(r+0.5-d, 0, 1)
				// Subtle 3D top-left lighting
				lit := clampf(0.55-((float64(y)-cy)/r)*0.35-((float64(x)-cx)/r)*0.20, 0, 1)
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
}

// drawArcStroke draws a crisp anti-aliased circular arc (used for wave motion lines & happy eyes).
func drawArcStroke(img *image.RGBA, cx, cy, r, a0, a1, thickness float64, c color.RGBA, maxA float64) {
	halfT := thickness * 0.5
	minX := int(math.Floor(cx - r - halfT - 2))
	maxX := int(math.Ceil(cx + r + halfT + 2))
	minY := int(math.Floor(cy - r - halfT - 2))
	maxY := int(math.Ceil(cy + r + halfT + 2))
	for y := minY; y <= maxY; y++ {
		for x := minX; x <= maxX; x++ {
			vx := float64(x) - cx
			vy := float64(y) - cy
			dist := math.Hypot(vx, vy)
			rd := math.Abs(dist - r)
			if rd > halfT+1.2 {
				continue
			}
			ang := math.Atan2(vy, vx)
			if ang < a0 || ang > a1 {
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

// RenderRobotEyesPNG draws the full-body cute animated Jarvis robot (head/visor, torso, arms, legs)
// with responsive gaze tracking and wave-back animation, and encodes it as PNG.
func renderRobotImage(opts EyeOpts) *image.RGBA {
	w, h := opts.Width, opts.Height
	if w <= 0 {
		w = 480
	}
	if h <= 0 {
		h = 240
	}

	img := image.NewRGBA(image.Rect(0, 0, w, h))

	// Deep obsidian-navy background with subtle ambient studio vignette
	bgR, bgG, bgB := 7.0, 11.0, 20.0
	cx0 := float64(w) * 0.5
	cy0 := float64(h) * 0.48
	for y := 0; y < h; y++ {
		for x := 0; x < w; x++ {
			dx := (float64(x) - cx0) / (float64(w) * 0.55)
			dy := (float64(y) - cy0) / (float64(h) * 0.65)
			vign := math.Exp(-(dx*dx + dy*dy) * 1.1)
			i := img.PixOffset(x, y)
			img.Pix[i+0] = uint8(bgR + 10*vign)
			img.Pix[i+1] = uint8(bgG + 18*vign)
			img.Pix[i+2] = uint8(bgB + 32*vign)
			img.Pix[i+3] = 255
		}
	}

	gx := clampf(opts.GazeX, -1, 1)
	gy := clampf(opts.GazeY, -1, 1)
	blink := clampf(opts.Blink, 0, 1)
	eyeCore, eyeGlow := moodEyeColors(opts.Mood, opts.Waving)

	// Unified scale factor so full-body robot fits nicely in both 480x240 and 360x240
	s := float64(h) / 240.0
	bob := math.Sin(opts.Phase*2.1) * 2.4 * s
	if opts.Waving || opts.Mood == MoodHappy {
		bob = math.Abs(math.Sin(opts.Phase*5.2)) * -4.0 * s
	}

	// Base center & subtle whole-body lean toward viewer's real position
	centerX := float64(w) * 0.5
	bodyX := centerX + gx*5.5*s
	headX := centerX + gx*11.0*s
	headY := 88.0*s + gy*4.0*s + bob
	torsoY := 163.0*s + bob*0.65
	floorY := 219.0 * s

	// Shell colors (glossy pearl-white helmet & cool slate body like the Beep robot)
	shellLight := color.RGBA{236, 242, 249, 255}
	shellMid := color.RGBA{186, 198, 214, 255}
	shellDark := color.RGBA{98, 114, 136, 255}
	jointCol := color.RGBA{56, 70, 90, 255}
	visorBg := color.RGBA{9, 14, 24, 255}

	// 1. Soft glowing floor shadow beneath feet
	fillEllipse(img, bodyX, floorY, 52*s, 11*s, eyeGlow, 0.22)
	fillEllipse(img, bodyX, floorY, 36*s, 7*s, color.RGBA{3, 6, 12, 255}, 0.72)

	// 2. Cute stubby rounded legs & boots
	legSpread := 16.5 * s
	legTopY := torsoY + 23*s
	footY := floorY - 6*s
	drawCapsule(img, bodyX-legSpread, legTopY, bodyX-legSpread-1.5*s, footY, 9.2*s, shellLight, shellDark)
	drawCapsule(img, bodyX+legSpread, legTopY, bodyX+legSpread+1.5*s, footY, 9.2*s, shellLight, shellDark)
	// Little dark shoe soles
	fillEllipse(img, bodyX-legSpread-2*s, footY+4*s, 11*s, 5.5*s, jointCol, 1.0)
	fillEllipse(img, bodyX+legSpread+2*s, footY+4*s, 11*s, 5.5*s, jointCol, 1.0)

	// 3. Articulated Left & Right Arms (drawn behind torso edge, hands in front!)
	shL_x, shL_y := bodyX-32*s, torsoY-12*s
	shR_x, shR_y := bodyX+32*s, torsoY-12*s
	armSwing := math.Sin(opts.Phase*2.1) * 3.0 * s

	// Default relaxed arms
	handL_x, handL_y := shL_x-13*s, torsoY+16*s+armSwing
	handR_x, handR_y := shR_x+13*s, torsoY+16*s-armSwing
	elbowL_x, elbowL_y := (shL_x+handL_x)*0.5-3*s, (shL_y+handL_y)*0.5+2*s
	elbowR_x, elbowR_y := (shR_x+handR_x)*0.5+3*s, (shR_y+handR_y)*0.5+2*s

	if opts.Waving {
		// Enthusiastic back-and-forth wave!
		waveOsc := math.Sin(opts.Phase * 12.5)
		if opts.WaveSide == "left" {
			elbowL_x, elbowL_y = shL_x-22*s, shL_y-14*s
			handL_x = elbowL_x - 10*s + waveOsc*18*s
			handL_y = elbowL_y - 26*s - math.Abs(waveOsc)*4*s
			// Other arm slightly perked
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
		// Cheering! Both arms raised high!
		cheer := math.Sin(opts.Phase*9.0) * 6.0 * s
		elbowL_x, elbowL_y = shL_x-18*s, shL_y-12*s
		handL_x, handL_y = elbowL_x-12*s, elbowL_y-26*s+cheer
		elbowR_x, elbowR_y = shR_x+18*s, shR_y-12*s
		handR_x, handR_y = elbowR_x+12*s, elbowR_y-26*s-cheer
	} else if opts.Mood == MoodSad {
		// Droopy arms
		handL_x, handL_y = shL_x-6*s, torsoY+26*s
		handR_x, handR_y = shR_x+6*s, torsoY+26*s
		elbowL_x, elbowL_y = shL_x-7*s, torsoY+8*s
		elbowR_x, elbowR_y = shR_x+7*s, torsoY+8*s
	}

	// Shoulder joints
	fillCircle(img, shL_x, shL_y, 7.5*s, jointCol, 1.0)
	fillCircle(img, shR_x, shR_y, 7.5*s, jointCol, 1.0)
	// Upper + lower arms
	drawCapsule(img, shL_x, shL_y, elbowL_x, elbowL_y, 7.2*s, shellLight, shellDark)
	drawCapsule(img, elbowL_x, elbowL_y, handL_x, handL_y, 6.8*s, shellLight, shellDark)
	drawCapsule(img, shR_x, shR_y, elbowR_x, elbowR_y, 7.2*s, shellLight, shellDark)
	drawCapsule(img, elbowR_x, elbowR_y, handR_x, handR_y, 6.8*s, shellLight, shellDark)
	// Cute rounded mittens
	fillCircle(img, handL_x, handL_y, 8.8*s, shellLight, 1.0)
	fillCircle(img, handL_x-1*s, handL_y-1.5*s, 4.0*s, color.RGBA{255, 255, 255, 255}, 0.45)
	fillCircle(img, handR_x, handR_y, 8.8*s, shellLight, 1.0)
	fillCircle(img, handR_x-1*s, handR_y-1.5*s, 4.0*s, color.RGBA{255, 255, 255, 255}, 0.45)

	// Cute wave motion arcs beside the waving hand!
	if opts.Waving {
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

	// 4. Compact Rounded Torso (cute hoodie/chest shell)
	fillRoundRect(img, bodyX, torsoY, 68*s, 56*s, 24*s, shellDark, 1.0)
	fillRoundRect(img, bodyX-1.5*s, torsoY-2*s, 62*s, 50*s, 21*s, shellLight, 1.0)
	// Subtle chest plate inset + glowing status core
	fillRoundRect(img, bodyX, torsoY+2*s, 36*s, 20*s, 10*s, jointCol, 0.85)
	corePulse := 0.72 + 0.28*math.Sin(opts.Phase*3.0)
	fillCircle(img, bodyX, torsoY+2*s, 10.5*s, eyeGlow, 0.32*corePulse)
	fillCircle(img, bodyX, torsoY+2*s, 5.2*s, eyeCore, 0.95)
	// Neck connector
	fillRoundRect(img, (bodyX+headX)*0.5, torsoY-30*s, 22*s, 14*s, 6*s, jointCol, 1.0)

	// 5. Oversized Cute Glossy Round Helmet Head
	headW, headH := 128*s, 106*s
	// Side ear-pods (like Beep!)
	fillRoundRect(img, headX-headW*0.5-3*s, headY+2*s, 12*s, 30*s, 6*s, shellMid, 1.0)
	fillRoundRect(img, headX+headW*0.5+3*s, headY+2*s, 12*s, 30*s, 6*s, shellMid, 1.0)
	fillCircle(img, headX-headW*0.5-3*s, headY+2*s, 3.2*s, eyeCore, 0.80)
	fillCircle(img, headX+headW*0.5+3*s, headY+2*s, 3.2*s, eyeCore, 0.80)

	// Outer helmet shell with 3D rim shading
	fillRoundRect(img, headX, headY+2*s, headW+4*s, headH+4*s, 48*s, shellDark, 1.0)
	fillRoundRect(img, headX, headY, headW, headH, 46*s, shellLight, 1.0)
	// Subtle top gloss highlight on helmet
	fillEllipse(img, headX-14*s, headY-39*s, 34*s, 9*s, color.RGBA{255, 255, 255, 255}, 0.55)

	// Deep glossy dark glass visor
	visorW, visorH := 102*s, 74*s
	visorX := headX + gx*3.0*s
	visorY := headY + 3*s + gy*2.0*s
	fillRoundRect(img, visorX, visorY, visorW+4*s, visorH+4*s, 34*s, color.RGBA{34, 46, 66, 255}, 1.0)
	fillRoundRect(img, visorX, visorY, visorW, visorH, 32*s, visorBg, 1.0)
	// Visor glass reflection highlight
	fillEllipse(img, visorX-16*s, visorY-24*s, 26*s, 6*s, color.RGBA{180, 215, 255, 255}, 0.14)

	// 6. Expressive Glowing Eyes Inside Visor (responsive to real GazeX, GazeY!)
	eyeShiftX := gx * 16.0 * s
	eyeShiftY := gy * 9.5 * s
	eyeSpread := 21.5 * s
	lEx := visorX - eyeSpread + eyeShiftX
	rEx := visorX + eyeSpread + eyeShiftX
	eY := visorY + 2*s + eyeShiftY

	if opts.Waving || opts.Mood == MoodHappy {
		// Super cute happy curved ^ ^ eyes!
		for _, ex := range []float64{lEx, rEx} {
			// Soft bloom behind happy arc
			fillCircle(img, ex, eY+2*s, 18*s, eyeGlow, 0.24)
			drawArcStroke(img, ex, eY+9*s, 13.5*s, -2.55, -0.59, 6.2*s, eyeCore, 0.98)
			drawArcStroke(img, ex, eY+9*s, 13.5*s, -2.45, -0.69, 2.5*s, color.RGBA{235, 255, 255, 255}, 0.70)
		}
	} else {
		// Expressive glowing rounded-oval eyes with blink & mood lids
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
			// Soft outer bloom
			fillEllipse(img, ex, eY, eyeW*0.95, curH*0.85, eyeGlow, 0.28)
			// Crisp glowing eye body
			fillRoundRect(img, ex, eY, eyeW, curH, math.Min(eyeW, curH)*0.48, eyeCore, 0.98)
			// Bright white specular catchlight
			if blink < 0.55 {
				fillCircle(img, ex-4.0*s, eY-curH*0.22, 3.6*s, color.RGBA{255, 255, 255, 255}, 0.88)
				fillCircle(img, ex+3.5*s, eY+curH*0.18, 1.8*s, color.RGBA{255, 255, 255, 255}, 0.55)
			}
			// Mood-specific subtle brow/eyelid masks
			if opts.Mood == MoodFocused && blink < 0.5 {
				fillRoundRect(img, ex, eY-curH*0.48, eyeW+4*s, 6.5*s, 3*s, visorBg, 0.92)
			} else if opts.Mood == MoodSad && blink < 0.5 {
				// Angled sad upper lid
				dir := 1.0
				if idx == 1 {
					dir = -1.0
				}
				fillEllipse(img, ex-dir*5*s, eY-curH*0.42, 16*s, 8*s, visorBg, 0.95)
			}
		}
	}

	// Cute tiny glowing smile dot/arc when waving or happy
	if opts.Waving || opts.Mood == MoodHappy {
		drawArcStroke(img, visorX+eyeShiftX*0.65, visorY+16*s+eyeShiftY*0.6, 8.5*s, 0.35, math.Pi-0.35, 2.8*s, eyeCore, 0.85)
	}

	return img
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

// RenderRobotEyesJPEG renders the full-body animated Jarvis robot and encodes as JPEG (fast on Echo Show 5 ARM).
func RenderRobotEyesJPEG(opts EyeOpts) ([]byte, error) {
	img := renderRobotImage(opts)
	var buf bytes.Buffer
	if err := jpeg.Encode(&buf, img, &jpeg.Options{Quality: 88}); err != nil {
		return nil, err
	}
	return buf.Bytes(), nil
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

