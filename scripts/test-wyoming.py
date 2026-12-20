#!/usr/bin/env python3
"""Smoke-test Piper TTS and Whisper STT over the Wyoming protocol on localhost."""
from __future__ import annotations

import asyncio
import sys
import time

TEXT = "The voice assistant is ready."


async def main() -> int:
    from wyoming.audio import AudioChunk, AudioStart, AudioStop  # type: ignore
    from wyoming.client import AsyncTcpClient  # type: ignore
    from wyoming.tts import Synthesize, SynthesizeVoice  # type: ignore
    from wyoming.asr import Transcribe, Transcript  # type: ignore
    # --- Piper ---
    t0 = time.time()
    audio = bytearray()
    rate = 22050
    width = 2
    channels = 1
    async with AsyncTcpClient("127.0.0.1", 10200) as client:
        await client.write_event(Synthesize(text=TEXT).event())
        while True:
            ev = await client.read_event()
            if ev is None:
                break
            if AudioStart.is_type(ev.type):
                start = AudioStart.from_event(ev)
                rate, width, channels = start.rate, start.width, start.channels
            elif AudioChunk.is_type(ev.type):
                audio.extend(AudioChunk.from_event(ev).audio)
            elif AudioStop.is_type(ev.type):
                break
    piper_s = time.time() - t0
    if not audio:
        print(f"TEST piper: FAIL no audio in {piper_s:.2f}s")
        return 1
    print(f"TEST piper: ok {piper_s:.2f}s {len(audio)} bytes {rate}Hz")

    # --- Whisper ---
    t0 = time.time()
    transcript = ""
    async with AsyncTcpClient("127.0.0.1", 10300) as client:
        await client.write_event(Transcribe(language="en").event())
        await client.write_event(AudioStart(rate=rate, width=width, channels=channels).event())
        # send in ~200ms chunks
        frame = rate * width * channels // 5
        for i in range(0, len(audio), frame or 4096):
            chunk = bytes(audio[i : i + (frame or 4096)])
            await client.write_event(
                AudioChunk(audio=chunk, rate=rate, width=width, channels=channels).event()
            )
        await client.write_event(AudioStop().event())
        while True:
            ev = await asyncio.wait_for(client.read_event(), timeout=120)
            if ev is None:
                break
            if Transcript.is_type(ev.type):
                transcript = Transcript.from_event(ev).text
                break
    whisper_s = time.time() - t0
    print(f"TEST whisper: {whisper_s:.2f}s transcript={transcript!r}")
    if not transcript:
        print("TEST whisper: FAIL empty transcript")
        return 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except ModuleNotFoundError:
        print("wyoming package missing; install with: pip install --user wyoming", file=sys.stderr)
        raise SystemExit(2)
