"""Render the interface sounds to assets/sounds/desk (run after editing NOTES)."""
import math
import struct
import wave
from pathlib import Path

RATE = 44100
# name: (kind, [(frequency, start seconds, length seconds)])
NOTES = {
    "order": ("mallet", [(880, 0, .14)]),
    "pass": ("mallet", [(784, 0, .18), (1175, .09, .34)]),
    "block": ("buzz", [(233, 0, .17), (175, .2, .17), (233, .4, .26)]),
    "hold": ("mallet", [(587, 0, .15), (587, .17, .2)]),
    "file": ("mallet", [(523, 0, .12), (784, .07, .24)]),
    "done": ("mallet", [(523, 0, .26), (659, .11, .26), (784, .22, .26), (1047, .33, .7)]),
    "click": ("mallet", [(1500, 0, .03)]),
}
PEAK = {"click": .2, "block": .75}


def tone(kind, frequency, t, length):
    fade = min(1, t / .004) * math.exp(-5.5 * t / length)
    if kind == "buzz":
        # Odd harmonics only: harsh, and clearly unlike the mallet sounds.
        body = sum(math.sin(2 * math.pi * frequency * n * t) / n for n in (1, 3, 5, 7))
        return body * min(1, t / .004, (length - t) / .01)
    return (math.sin(2 * math.pi * frequency * t) + .25 * math.sin(8 * math.pi * frequency * t) * math.exp(-14 * t / length)) * fade


def render(name):
    kind, notes = NOTES[name]
    samples = [0.0] * int(RATE * (max(s + d for _, s, d in notes) + .03))
    for frequency, start, length in notes:
        offset = int(start * RATE)
        for i in range(int(length * RATE)):
            samples[offset + i] += tone(kind, frequency, i / RATE, length)
    gain = PEAK.get(name, .6) / max(abs(s) for s in samples)
    return b"".join(struct.pack("<h", int(s * gain * 32767)) for s in samples)


def main():
    target = Path(__file__).resolve().parents[1] / "assets" / "sounds" / "desk"
    target.mkdir(parents=True, exist_ok=True)
    for name in NOTES:
        with wave.open(str(target / f"{name}.wav"), "wb") as file:
            file.setnchannels(1)
            file.setsampwidth(2)
            file.setframerate(RATE)
            file.writeframes(render(name))


if __name__ == "__main__":
    main()
