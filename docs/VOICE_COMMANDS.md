# Voice command cheat sheet

Start every command with **"Jarvis"**. You can add polite words such as
"please", "can you", "now" or "for me" - they are ignored.

All commands below are handled **locally** by Home Assistant in milliseconds.
Only questions that match nothing go to the local AI model.

## Device names Jarvis knows

| Say this name... | Device | Type |
|---|---|---|
| "bedroom light 1" / "bedroom light one" | Bedroom light 1 | WiZ bulb |
| "bedroom light 2" / "bedroom light two" | Bedroom light 2 | WiZ bulb |
| "bedroom lights" / "both bedroom lights" / "bedroom light 1 and 2" | Both bedroom bulbs | WiZ |
| "floor lamp 1" / "floor lamp one" | Floor lamp 1 | Govee |
| "floor lamp 2" / "floor lamp two" | Floor lamp 2 | Govee |
| "floor lamps" / "both floor lamps" | Both floor lamps | Govee |
| "TV light" / "TV backlight" | TV light | Govee H6099 (Matter) |
| "all lights" / "every light" / "everything" | All five lights | - |
| "TV" / "TCL TV" / "television" | TCL TV | Android TV |
| "Apple TV" | Apple TV 4K | Apple TV |
| "fan" / "my fan" / "bedroom fan" / "tower fan" | OmniBreeze tower fan | OmniBreeze (Wonderfree, local) |

> The Echo Show's own screen light is never changed by these commands.

## Lights on / off

| Command | Result |
|---|---|
| "Jarvis, turn on bedroom light 1" | Bedroom light 1 on |
| "Jarvis, turn off bedroom light 2" | Bedroom light 2 off |
| "Jarvis, turn on both bedroom lights" | Both bedroom bulbs on |
| "Jarvis, bedroom lights off" | Both bedroom bulbs off |
| "Jarvis, turn on floor lamp 1" | Floor lamp 1 on |
| "Jarvis, turn off floor lamp 2" | Floor lamp 2 off |
| "Jarvis, turn on the floor lamps" | Both floor lamps on |
| "Jarvis, turn on the TV light" | TV light on |
| "Jarvis, turn off the TV light" | TV light off |
| "Jarvis, turn on all lights" / "turn everything on" | All lights on |
| "Jarvis, turn off all the lights" | All lights off |

You can also put "on/off" at the end: "Jarvis, floor lamp 1 on".

## Brightness

Set an exact level (0-100). **0 percent turns the light off.**

| Command | Result |
|---|---|
| "Jarvis, set bedroom light 1 to 50 percent" | Bedroom light 1 at 50% |
| "Jarvis, set bedroom light 2 brightness to 30%" | Bedroom light 2 at 30% |
| "Jarvis, dim both bedroom lights to 20 percent" | Both bedroom bulbs at 20% |
| "Jarvis, set floor lamp 1 to 70 percent" | Floor lamp 1 at 70% |
| "Jarvis, set the TV light to 40 percent" | TV light at 40% |
| "Jarvis, set all lights to 80 percent" | All lights at 80% |

Make it a bit dimmer or brighter (about 20% steps):

| Command | Result |
|---|---|
| "Jarvis, dim bedroom light 1" / "make bedroom light 1 dimmer" | Bedroom light 1 dimmer |
| "Jarvis, brighten bedroom light 2" / "bedroom light 2 brighter" | Bedroom light 2 brighter |
| "Jarvis, dim the bedroom lights" | Both bedroom bulbs dimmer |
| "Jarvis, brighten the floor lamps" | Both floor lamps brighter |
| "Jarvis, dim floor lamp 2" | Floor lamp 2 dimmer |
| "Jarvis, dim the TV light" | TV light dimmer |
| "Jarvis, dim the lights" / "brighten all lights" | All lights |

## Colors

Colors: **red, blue, green, yellow, orange, purple, violet, pink, magenta,
cyan, teal, white, warm white, soft white, cool white, daylight**.

| Command | Result |
|---|---|
| "Jarvis, set bedroom light 1 to blue" | Bedroom light 1 blue |
| "Jarvis, change bedroom light 2 color to red" | Bedroom light 2 red |
| "Jarvis, make the bedroom lights warm white" | Both bedroom bulbs warm white |
| "Jarvis, set floor lamp 1 to purple" | Floor lamp 1 purple |
| "Jarvis, floor lamp 2 to green" | Floor lamp 2 green |
| "Jarvis, make the TV light orange" | TV light orange |
| "Jarvis, set all lights to pink" | All lights pink |

If a light can't show colors (only white shades), Jarvis picks the closest
white shade instead.

## TV and Apple TV

| Command | Result |
|---|---|
| "Jarvis, turn on the TV" / "turn on the TCL TV" | Wakes and turns on the TCL TV |
| "Jarvis, turn off the TV" | TCL TV off |
| "Jarvis, turn on the Apple TV" | Apple TV on |
| "Jarvis, turn off the Apple TV" | Apple TV off |

## Playback controls

Add "on the TV" or "on the Apple TV" to pick one. Without it, Jarvis picks the
device that is playing or paused.

| Command | Result |
|---|---|
| "Jarvis, pause" / "pause the movie" | Pause |
| "Jarvis, play" / "resume" | Play |
| "Jarvis, stop" | Stop |
| "Jarvis, mute" / "unmute" | Mute / unmute |
| "Jarvis, volume up" / "louder" | Volume up |
| "Jarvis, volume down" / "quieter" | Volume down |
| "Jarvis, next episode" / "skip" | Next |
| "Jarvis, previous track" | Previous |

## Routines

| Command | What happens |
|---|---|
| "Jarvis, goodnight" / "I'm going to bed" / "bedtime" | All lights off, Apple TV off |
| "Jarvis, movie mode" / "movie time" | Bedroom lights and floor lamps off, TV light on at 40% |
| "Jarvis, good morning" / "I'm up" | Bedroom lights and floor lamps on |

## Away Mode (bedroom guard)

| Command | What happens |
|---|---|
| "Jarvis, activate away mode" / "turn on away mode" / "enable away mode" / "I'm leaving" / "arm bedroom guard" | Turns Away Mode on. Replies "Away mode activated. Monitoring starts in 60 seconds." |
| "Jarvis, deactivate away mode" / "turn off away mode" / "disable away mode" / "I'm home" / "I'm back" / "disarm bedroom guard" | Turns Away Mode off. Replies "Away mode off." |
| "Jarvis, is away mode on?" / "away mode status" | Says whether Away Mode is on or off, plus the last alert if there was one |

While Away Mode is on, the Beelink watches the Echo Show camera locally. If a person
is seen, your iPhone gets a "Bedroom Alert" push notification and a snapshot plus a
short video clip are saved to Nextcloud `Bedroom-Alerts/`. Details: [../away-guard/README.md](../away-guard/README.md).

## Time, date and weather

| Command | Answer |
|---|---|
| "Jarvis, what time is it?" / "what is the time right now?" | Current time |
| "Jarvis, what does the clock say?" | Current time (learned automatically) |
| "Jarvis, what's the date?" / "what day is it?" | Today's date |
| "Jarvis, what's the weather?" / "is it cold outside?" | Current conditions and temperature |

## Health, fitness and dashboard

| Command | Answer / action |
|---|---|
| "Jarvis, how many steps do I have today?" | Steps and how many are left to the goal |
| "Jarvis, how did I sleep last night?" | Sleep summary (total, deep, REM) |
| "Jarvis, what's my workout progress today?" | Active zone minutes and quests |
| "Jarvis, what's my Fitbit battery?" | Fitbit Air battery level |
| "Jarvis, log 500 calories for lunch" | Adds calories to today's total |
| "Jarvis, add 1000 steps" | Adds steps to today's total |
| "Jarvis, mark my pushups as done" | Completes a daily quest |
| "Jarvis, add buy milk to my daily to-do list" | Adds an item to the Daily To-Do list |
| "Jarvis, the answer is 12" | Retired: says the math puzzle alarm was replaced by the chess alarm |

## Feedback for learning

| Command | Result |
|---|---|
| "Jarvis, that was wrong" / "you got that wrong" | Marks the previous request in the log so the nightly review can look at it |

## Open questions

Anything else ("Jarvis, tell me a joke", "why is the sky blue?") is answered by
the local AI model. These answers take longer than commands.

## Fan (OmniBreeze tower fan)

The Costco **OmniBreeze** bedroom tower fan (Wonderfree app, model DC2313R) is connected
locally through the **OmniBreeze Wonderfree** custom integration. It has 5 speeds.

| Command | Result |
|---|---|
| "Jarvis, turn on my fan" / "turn on the fan" / "fan on" / "start the fan" | Fan on |
| "Jarvis, turn off my fan" / "turn off the fan" / "fan off" / "stop the fan" | Fan off |
| "Jarvis, set my fan to speed 3" / "set fan speed to five" / "fan speed 2" | Exact speed 1-5 (digits or words) |
| "Jarvis, put the fan on low / medium / high" (also max, full) | Speed 1 / 3 / 5 |
| "Jarvis, increase fan speed" / "turn my fan up" / "fan faster" | One speed up (stops at 5) |
| "Jarvis, reduce fan speed" / "decrease my fan speed" / "turn the fan down" / "fan slower" | One speed down (stops at 1, never turns the fan off) |
| "Jarvis, turn on fan oscillation" / "oscillate the fan" / "make my fan oscillate" | Oscillation on |
| "Jarvis, turn off fan oscillation" / "stop the fan oscillating" | Oscillation off |
| "Jarvis, set fan to sleep mode" / "fan natural mode" / "set my fan mode to auto" | Mode normal / natural / sleep / auto |
| "Jarvis, turn off fan display" / "turn on the fan light" / "turn off the fan screen" | Fan LED display on/off |
| "Jarvis, mute the fan" / "turn off fan beep" / "unmute the fan" | Fan beep sound off/on |
| "Jarvis, is my fan on" / "fan status" | Says on/off, speed, mode and oscillation |
| "Jarvis, what is the bedroom temperature" / "what's the temperature in my room" | Room temperature from the fan's sensor |

## Voice lock, basic commands and guest PIN (since 2026-12-20)

| Who is speaking | Works without your voice | Still needs your enrolled voice |
|---|---|---|
| Anyone in the room | Lights (on/off, brightness, dim/brighten, colors, warm/cool), fan (on/off, speed 1-5, reduce/increase, oscillation, modes, display, sound, status), time, date, weather, room/bedroom temperature, TV / Apple TV / playback (play, pause, volume, mute, TV on/off), routines (goodnight, good morning, movie mode), dashboard questions and general questions | Away Mode / Bedroom Guard on, off and status ("activate away mode", "I'm leaving", "disarm bedroom guard", "I'm back", ...) |
| Visitor with the guest PIN | Everything, including Away Mode, for 4 hours (GUEST_PIN_TTL_MINUTES) | - |

Guest PIN commands (the PIN is 4 digits; say the digits any way you like):

- Start guest access: "guest pin 1 2 3 4", "guest code one two three four", "unlock voice twelve thirty four"
- End guest access early: "lock voice" or "end guest access"

Speech-to-Phrase does not know these phrases, so they are transcribed by faster-whisper (about 4-5 s).
The PIN is stored only in `/mnt/ssd/voice-assistant/voice-lock/guest_pin.env` on the Beelink (mode 600).
Five wrong PINs within 5 minutes block further PIN attempts for 5 minutes.
