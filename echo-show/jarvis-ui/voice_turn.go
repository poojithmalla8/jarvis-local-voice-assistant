package main

import (
	"time"

	"github.com/HuskerMinion/techo5/echod/pkg/addonapi"
)

// v0.5.0 in-place voice expressions.
//
// TECHO5 sends the device's voice phases (voice.events: listening, thinking, replying, idle) to
// jarvis-ui. The single robot already on the home page (modeScreensaver) switches into the matching
// Concept B pose right where it stands; nothing is drawn over it except TECHO5's own thin top cue
// band and its bottom captions (turn screen "Cue and captions").
//
// If Jarvis wakes while jarvis-ui shows its Dashboard or Work Mode, the robot home page is shown for
// the turn and the previous page comes back after the turn (unless the user tapped meanwhile).

const (
	voiceDoneHold = 1200 * time.Millisecond // happy "done" smile after a finished reply
	// Safety net: if TECHO5 never reports idle again (lost event), stop showing a voice pose.
	voiceMaxTurn = 4 * time.Minute
)

// voiceTurn is the add-on's view of the current voice turn. All fields are guarded by state.mu.
type voiceTurn struct {
	phase      string    // last TECHO5 phase: listening / thinking / replying / idle ("" = idle)
	replied    bool      // the current turn reached replying
	doneUntil  time.Time // show VoiceDone until this time
	phaseSince time.Time

	showing  bool   // robot home page forced for this turn (woke from Dashboard / Work Mode)
	prior    uiMode // page that was showing when the turn began
	tapped   bool   // user touched the screen during the turn
	turnSeen bool   // a turn is in progress (from first non-idle phase)
}

func isVoicePhaseActive(p string) bool {
	return p == addonapi.VoiceListening || p == addonapi.VoiceThinking || p == addonapi.VoiceReplying
}

// onVoiceEvent applies one TECHO5 voice phase. It reports whether the screen should be redrawn now.
func (st *state) onVoiceEvent(phase string, now time.Time) bool {
	st.mu.Lock()
	defer st.mu.Unlock()
	vt := &st.vt
	prev := vt.phase
	if prev == "" {
		prev = addonapi.VoiceIdle
	}
	if !isVoicePhaseActive(phase) {
		phase = addonapi.VoiceIdle
	}
	if phase == prev {
		return false
	}
	vt.phase = phase
	vt.phaseSince = now

	if phase != addonapi.VoiceIdle {
		vt.doneUntil = time.Time{}
		if !vt.turnSeen {
			// Turn begins: remember what was showing and switch to the robot home page.
			vt.turnSeen = true
			vt.replied = false
			vt.tapped = false
			cur := st.effectiveModeLocked(now)
			vt.prior = cur
			if cur != modeScreensaver {
				vt.showing = true
			}
		}
		if phase == addonapi.VoiceReplying {
			vt.replied = true
		}
		return true
	}

	// Turn ended.
	if vt.replied && prev == addonapi.VoiceReplying {
		vt.doneUntil = now.Add(voiceDoneHold)
	} else {
		vt.doneUntil = time.Time{}
	}
	vt.replied = false
	vt.turnSeen = false
	st.finishVoiceShowLocked(now)
	return true
}

// finishVoiceShowLocked ends the forced robot page once the turn and the done smile are over.
func (st *state) finishVoiceShowLocked(now time.Time) {
	vt := &st.vt
	if !vt.showing || vt.turnSeen || now.Before(vt.doneUntil) {
		return
	}
	vt.showing = false
	if vt.tapped {
		return // respect what the user chose by tapping
	}
	if vt.prior == modeDashboard {
		st.preferredMode = modeDashboard
		st.lastDashboardTouch = now // full dashboard timeout from now
	}
	// prior Work Mode: work mode is driven by HA/vision, so it simply shows again.
}

// voiceTickLocked advances timers (done smile, stuck-turn safety). Reports whether anything changed.
func (st *state) voiceTickLocked(now time.Time) bool {
	vt := &st.vt
	changed := false
	if vt.turnSeen && !vt.phaseSince.IsZero() && now.Sub(vt.phaseSince) > voiceMaxTurn {
		vt.phase = addonapi.VoiceIdle
		vt.turnSeen = false
		vt.replied = false
		vt.doneUntil = time.Time{}
		changed = true
	}
	if !vt.doneUntil.IsZero() && !now.Before(vt.doneUntil) {
		vt.doneUntil = time.Time{}
		changed = true
	}
	before := vt.showing
	st.finishVoiceShowLocked(now)
	return changed || before != vt.showing
}

// voiceDisplayLocked is the Concept B pose the home-page robot shows now.
func (st *state) voiceDisplayLocked(now time.Time) VoiceState {
	vt := &st.vt
	switch vt.phase {
	case addonapi.VoiceListening:
		return VoiceListening
	case addonapi.VoiceThinking:
		return VoiceThinking
	case addonapi.VoiceReplying:
		return VoiceSpeaking
	}
	if !vt.doneUntil.IsZero() && now.Before(vt.doneUntil) {
		return VoiceDone
	}
	return VoiceIdle
}

// voiceBusyLocked is true while a voice pose (including the done smile) is showing.
func (st *state) voiceBusyLocked(now time.Time) bool {
	return st.voiceDisplayLocked(now) != VoiceIdle
}

// voiceForcesRobotLocked is true while the robot home page is held for a voice turn.
func (st *state) voiceForcesRobotLocked(now time.Time) bool {
	vt := &st.vt
	return vt.showing && (vt.turnSeen || (!vt.doneUntil.IsZero() && now.Before(vt.doneUntil)))
}

// noteVoiceTapLocked records a user touch during a voice turn.
func (st *state) noteVoiceTapLocked(now time.Time) {
	if st.vt.turnSeen || st.voiceForcesRobotLocked(now) {
		st.vt.tapped = true
		// Let the user's choice show right away instead of holding the robot page.
		st.vt.showing = false
	}
}
