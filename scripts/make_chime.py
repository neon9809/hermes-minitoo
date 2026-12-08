#!/usr/bin/env python3
"""make_chime.py — generate a short, gentle two-note chime as 16-bit PCM WAV using only the stdlib.

Usage: python make_chime.py [out.wav] [--volume 0.25] [--rate 44100]
Output: ~1.6 s, 44.1 kHz, mono, 16-bit. --volume is the peak amplitude (0..1); keep it low for
late-night tests and rely on the speaker's own volume (0x09 scale 0-15, set via `raw bd 34 <vol>`).
"""
import argparse
import math
import struct
import wave


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", nargs="?", default="chime.wav")
    ap.add_argument("--volume", type=float, default=0.25)
    ap.add_argument("--rate", type=int, default=44100)
    a = ap.parse_args()

    rate = a.rate
    # (start_s, duration_s, frequency_Hz)
    notes = [(0.00, 0.70, 660.0),   # E5
             (0.35, 0.90, 880.0)]   # A5, overlapping, slightly longer
    total = 1.6
    samples = []
    for i in range(int(total * rate)):
        t = i / rate
        v = 0.0
        for start, dur, f in notes:
            if start <= t < start + dur:
                lt = (t - start) / dur
                # smooth attack/release envelope (raised cosine), plus a soft 2nd harmonic
                env = 0.5 - 0.5 * math.cos(2 * math.pi * lt)
                env *= min(1.0, lt * 12)  # quick fade-in
                v += env * (math.sin(2 * math.pi * f * t) + 0.25 * math.sin(2 * math.pi * 2 * f * t))
        samples.append(v)
    peak = max(abs(s) for s in samples) or 1.0
    scale = max(0.0, min(1.0, a.volume)) / peak * 0.5 * 2  # two notes may overlap -> stay headroom-safe
    with wave.open(a.out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<h", int(max(-1.0, min(1.0, s * scale)) * 32767)) for s in samples))
    print(f"wrote {a.out}: {total}s mono {rate} Hz 16-bit, peak amplitude {a.volume}")


if __name__ == "__main__":
    main()
