package main

import (
	"bytes"
	"image"
	"image/color"
	"image/jpeg"
	"image/png"
	"math"
)

// EyeMood represents the robot companion's facial expression.
type EyeMood string

const (
	MoodIdle       EyeMood = "idle"
	MoodFocused    EyeMood = "focused"
	MoodDistracted EyeMood = "distracted"
	MoodAway       EyeMood = "away"
	MoodHappy      EyeMood = "happy"
	MoodSad        EyeMood = "sad"
)

// EyeOpts controls the rendered robot companion face.
type EyeOpts struct {
	Width      int
	Height     int
	GazeX      float64 // [-1.0, +1.0]
	GazeY      float64 // [-1.0, +1.0]
	Blink      float64 // [0.0 open .. 1.0 closed]
	Mood       EyeMood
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

func eyePalette(m EyeMood) (core color.RGBA, glow color.RGBA) {
	switch m {
	case MoodFocused:
		return color.RGBA{125, 232, 255, 255}, color.RGBA{14, 165, 233, 255}
	case MoodDistracted:
		return color.RGBA{253, 211, 77, 255}, color.RGBA{245, 158, 11, 255}
	case MoodHappy:
		return color.RGBA{110, 245, 185, 255}, color.RGBA{16, 185, 129, 255}
	case MoodSad:
		return color.RGBA{253, 145, 165, 255}, color.RGBA{244, 63, 94, 255}
	case MoodAway:
		return color.RGBA{95, 175, 215, 255}, color.RGBA{30, 90, 130, 255}
	default:
		return color.RGBA{110, 224, 255, 255}, color.RGBA{56, 189, 248, 255}
	}
}

func blendPix(bg, fg color.RGBA, alpha float64) color.RGBA {
	a := clampf(alpha, 0, 1)
	inv := 1.0 - a
	return color.RGBA{
		R: uint8(float64(bg.R)*inv + float64(fg.R)*a),
		G: uint8(float64(bg.G)*inv + float64(fg.G)*a),
		B: uint8(float64(bg.B)*inv + float64(fg.B)*a),
		A: 255,
	}
}

func signedDistRoundedBox(px, py, hx, hy, r float64) float64 {
	qx := math.Abs(px) - (hx - r)
	qy := math.Abs(py) - (hy - r)
	ox := math.Max(qx, 0)
	oy := math.Max(qy, 0)
	outside := math.Hypot(ox, oy)
	inside := math.Min(math.Max(qx, qy), 0)
	return outside + inside - r
}

// RenderRobotEyesImage renders expressive "Beep"-inspired glowing robot eyes.
func RenderRobotEyesImage(opts EyeOpts) *image.RGBA {
	w, h := opts.Width, opts.Height
	if w <= 0 {
		w = 480
	}
	if h <= 0 {
		h = 240
	}
	img := image.NewRGBA(image.Rect(0, 0, w, h))

	bg := color.RGBA{6, 9, 19, 255}
	coreCol, glowCol := eyePalette(opts.Mood)
	gx := clampf(opts.GazeX, -1, 1)
	gy := clampf(opts.GazeY, -1, 1)
	blink := clampf(opts.Blink, 0, 1)

	fw, fh := float64(w), float64(h)
	shiftX := gx * fw * 0.085
	shiftY := gy * fh * 0.075

	eyeSpacing := fw * 0.165
	if opts.WorkBanner {
		eyeSpacing = fw * 0.195
	}
	baseY := fh * 0.50
	leftCX := fw*0.5 - eyeSpacing + shiftX
	rightCX := fw*0.5 + eyeSpacing + shiftX
	eyeCY := baseY + shiftY

	hx := fw * 0.088
	hy := fh * 0.215
	if opts.WorkBanner {
		hx = fw * 0.112
		hy = fh * 0.245
	}
	if opts.Mood == MoodAway {
		hy *= 0.72
	}
	hyEff := hy * (1.0 - 0.90*blink)
	if hyEff < 3.0 {
		hyEff = 3.0
	}
	rad := math.Min(hx*0.78, hyEff*0.95)
	glowSpread := math.Max(fw, fh) * 0.095

	specDX := hx * 0.32
	specDY := -hyEff * 0.34
	specR := math.Max(3.0, math.Min(hx, hyEff)*0.22)

	for y := 0; y < h; y++ {
		fy := float64(y)
		for x := 0; x < w; x++ {
			fx := float64(x)
			nx := (fx - fw*0.5) / (fw * 0.5)
			ny := (fy - fh*0.5) / (fh * 0.5)
			vig := clampf(1.0-0.25*(nx*nx+ny*ny), 0.7, 1.0)
			c := color.RGBA{
				R: uint8(float64(bg.R) * vig),
				G: uint8(float64(bg.G) * vig),
				B: uint8(float64(bg.B) * vig),
				A: 255,
			}

			for side := 0; side < 2; side++ {
				cx := leftCX
				sign := -1.0
				if side == 1 {
					cx = rightCX
					sign = 1.0
				}
				px := fx - cx
				py := fy - eyeCY

				if opts.Mood == MoodHappy && blink < 0.7 {
					arcR := hx * 0.95
					arcY := py + arcR*0.25
					distRing := math.Abs(math.Hypot(px, arcY) - arcR)
					thick := math.Max(5.0, hx*0.26)
					if arcY <= 4.0 {
						d := distRing - thick*0.5
						if d < glowSpread {
							if d <= 0 {
								c = coreCol
							} else if d < 1.5 {
								c = blendPix(c, coreCol, 1.0-d/1.5)
							} else {
								g := math.Exp(-d / (glowSpread * 0.32))
								c = blendPix(c, glowCol, g*0.42)
							}
						}
					}
					continue
				}

				lidCut := -1e9
				if opts.Mood == MoodDistracted && blink < 0.7 {
					lidCut = (-py) - (hyEff*0.35 + sign*px*0.38)
				} else if opts.Mood == MoodSad && blink < 0.7 {
					lidCut = (-py) - (hyEff*0.32 - sign*px*0.36)
				}

				d := signedDistRoundedBox(px, py, hx, hyEff, rad)
				if lidCut > d {
					d = lidCut
				}

				if d <= 0 {
					c = coreCol
					if blink < 0.45 && opts.Mood != MoodAway {
						sd := math.Hypot(px-specDX, py-specDY)
						if sd < specR {
							a := (1.0 - sd/specR) * 0.55
							c = blendPix(c, color.RGBA{255, 255, 255, 255}, a)
						}
					}
				} else if d < 1.5 {
					c = blendPix(c, coreCol, 1.0-d/1.5)
				} else if d < glowSpread {
					g := math.Exp(-d / (glowSpread * 0.34))
					c = blendPix(c, glowCol, g*0.40)
				}
			}
			img.SetRGBA(x, y, c)
		}
	}
	return img
}

// RenderRobotEyesJPEG encodes the robot face as a compact JPEG (~4-10 KB).
func RenderRobotEyesJPEG(opts EyeOpts) ([]byte, error) {
	img := RenderRobotEyesImage(opts)
	var buf bytes.Buffer
	if err := jpeg.Encode(&buf, img, &jpeg.Options{Quality: 84}); err != nil {
		return nil, err
	}
	return buf.Bytes(), nil
}

// RenderRobotEyesPNG encodes the robot face as a lossless PNG.
func RenderRobotEyesPNG(opts EyeOpts) ([]byte, error) {
	img := RenderRobotEyesImage(opts)
	var buf bytes.Buffer
	if err := png.Encode(&buf, img); err != nil {
		return nil, err
	}
	return buf.Bytes(), nil
}

// RenderWorkModeBG generates the dark sleek 480x240 background for Work Mode.
func RenderWorkModeBG() ([]byte, error) {
	w, h := 480, 240
	img := image.NewRGBA(image.Rect(0, 0, w, h))
	bg := color.RGBA{7, 11, 22, 255}
	panel := color.RGBA{13, 20, 36, 255}
	border := color.RGBA{34, 48, 78, 255}

	for y := 0; y < h; y++ {
		for x := 0; x < w; x++ {
			img.SetRGBA(x, y, bg)
		}
	}
	drawBox := func(x0, y0, x1, y1 int) {
		for y := y0; y <= y1; y++ {
			for x := x0; x <= x1; x++ {
				if x == x0 || x == x1 || y == y0 || y == y1 {
					img.SetRGBA(x, y, border)
				} else {
					img.SetRGBA(x, y, panel)
				}
			}
		}
	}
	drawBox(8, 30, 246, 202)
	drawBox(256, 30, 471, 122)
	drawBox(256, 128, 471, 202)
	drawBox(8, 208, 471, 234)

	var buf bytes.Buffer
	if err := jpeg.Encode(&buf, img, &jpeg.Options{Quality: 86}); err != nil {
		return nil, err
	}
	return buf.Bytes(), nil
}
