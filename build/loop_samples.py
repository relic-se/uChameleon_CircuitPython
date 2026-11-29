# SPDX-FileCopyrightText: 2026 Cooper Dalrymple (@relic-se)
#
# SPDX-License-Identifier: GPLv3

"""Finds the root frequency and loop points of the samples of the sampler program and writes them
to samples/samples.json. Runs on a computer and needs numpy.

    python build/loop_samples.py [file.wav ...] [--render folder]

samples/samples.json holds the settings of each sample by its file name:

- "root": the frequency of the sample in hz, which plays it at its own speed
- "loop_start", "loop_end": the frames that repeat while a note is held. Frames after the loop are
  never played and are not loaded.
- "crossfade": how many frames before "loop_end" are faded into the frames before "loop_start"
- "envelope": optional, the arguments of synthio.Envelope, such as "release_time"
- "fixed": optional, true keeps the settings when this script is run again

A sample without "loop_end" is played once. One without "root" has its frequency detected when the
program starts.

Without file names, every sample in the folder is analyzed. The settings of a sample that is
already in the file, such as its envelope, are kept: only "root", "loop_start", "loop_end" and
"crossfade" are replaced. Add "fixed": true to a sample to keep loop points that were set by hand.

The loop is chosen from the part of the sample where it is near its loudest. Its length is a whole
number of periods of the root, and its ends are where the waveform around the end of the loop is
the most like the waveform around its start, so that the jump back is as small as possible. The
sampler then crossfades the end of the loop into the audio before its start when it is loaded,
which hides what is left of the jump.
"""

import argparse
import json
from pathlib import Path
import wave

import numpy as np

SAMPLES_DIR = Path(__file__).parent.parent / "samples"
JSON_PATH = SAMPLES_DIR / "samples.json"

WAVEFORM_MAX_LENGTH = 16384  # synthio.waveform_max_length, the most frames the sampler loads

MIN_FREQUENCY = 50.0
MAX_FREQUENCY = 2000.0

SUSTAIN_LEVEL = 0.5  # the loop is in the part of the sample at least this loud, relative to its peak
MIN_LOOP_TIME = 0.05  # seconds
MAX_LOOP_TIME = 0.5  # seconds
# A longer loop sounds more natural. The longest loop is chosen whose mismatch is at most this many
# times that of the best match.
LOOP_TOLERANCE = 2.0
CROSSFADE_PERIODS = 4  # the shortest crossfade, in periods of the root
CROSSFADE_RATIO = 0.5  # the crossfade covers this much of the loop, if that is longer


def read(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as f:
        if f.getsampwidth() != 2:
            raise ValueError(f"{path.name}: only 16-bit files are supported")
        data = np.frombuffer(f.readframes(f.getnframes()), dtype=np.int16)
        data = data[:: f.getnchannels()]  # the sampler plays the first channel
        return data[:WAVEFORM_MAX_LENGTH].astype(np.float64), f.getframerate()


def envelope(data: np.ndarray, window: int) -> np.ndarray:
    """The RMS level around each frame."""
    return np.sqrt(np.convolve(data**2, np.ones(window) / window, mode="same"))


def find_root(data: np.ndarray, sample_rate: int) -> float:
    """The fundamental frequency of the data by autocorrelation, refined between lags."""
    data = data - data.mean()
    corr = np.correlate(data, data, mode="full")[len(data) - 1 :]
    low, high = int(sample_rate / MAX_FREQUENCY), int(sample_rate / MIN_FREQUENCY)
    high = min(high, len(corr) - 2)
    # The first peak that is nearly as high as the highest, so that the root is not taken an
    # octave low
    best = np.max(corr[low:high])
    lag = next(
        i
        for i in range(low + 1, high)
        if corr[i] >= 0.9 * best and corr[i] >= corr[i - 1] and corr[i] >= corr[i + 1]
    )
    a, b, c = corr[lag - 1], corr[lag], corr[lag + 1]
    offset = 0.5 * (a - c) / (a - 2 * b + c) if a - 2 * b + c else 0.0
    return sample_rate / (lag + offset)


def window_sum(values: np.ndarray, window: int) -> np.ndarray:
    """The sum of `window` values starting at each index."""
    total = np.concatenate(([0.0], np.cumsum(values)))
    return total[window:] - total[:-window]


def crossfade_length(length: int, period: float) -> int:
    """The length of the crossfade of a loop of `length` frames."""
    return min(max(int(round(period * CROSSFADE_PERIODS)), int(length * CROSSFADE_RATIO)), length // 2)


def find_loop(data: np.ndarray, sample_rate: int, period: float) -> tuple[int, int, int]:
    """The start, end and crossfade length of the longest loop that is still smooth, in frames.
    `period` is a rough period of the root, in frames."""
    level = envelope(data, max(int(period * 2), 16))
    loud = np.nonzero(level >= SUSTAIN_LEVEL * level.max())[0]
    first, last = int(loud[0]), int(loud[-1])

    # The waveform after the jump that is compared too, a period long
    window = max(int(round(period)), 8)
    last = min(last, len(data) - window)

    min_length = max(int(MIN_LOOP_TIME * sample_rate), int(period * 2))
    max_length = min(int(MAX_LOOP_TIME * sample_rate), last - first)
    if max_length < min_length:
        raise ValueError("too short to loop")

    candidates = []  # the best start and its mismatch for each length
    for length in range(min_length, max_length + 1):
        fade = crossfade_length(length, period)
        # The crossfade comes from the frames before the start, so they must be in the sample
        starts = np.arange(max(first, fade), last - length + 1)
        if not len(starts):
            continue
        # The difference between the audio that is crossfaded, before the start and before the
        # end, and a period after each, relative to how loud the audio is there. The audio
        # that is blended must match, or it partly cancels out and the level dips at every loop.
        a, b = data[: len(data) - length], data[length:]
        diff = window_sum((a - b) ** 2, fade + window)[starts - fade]
        energy = window_sum(a**2 + b**2, fade + window)[starts - fade]
        score = diff / (energy + 1)
        i = int(np.argmin(score))
        candidates.append((score[i], int(starts[i]), length, fade))

    best = min(x[0] for x in candidates)
    _, start, length, fade = max(
        (x for x in candidates if x[0] <= best * LOOP_TOLERANCE), key=lambda x: x[2]
    )
    return start, start + length, fade


def crossfade(data: np.ndarray, start: int, end: int, length: int) -> np.ndarray:
    """What the sampler does when it loads a sample: the end of the loop is faded into the audio
    that comes before its start, so that the loop continues where its end left off. The level is
    kept even where the two do not match, by how alike they are."""
    data = data.copy()
    x, y = data[end - length : end], data[start - length : start]
    alike = max(float(np.dot(x, y) / np.sqrt(np.dot(x, x) * np.dot(y, y) + 1)), 0.0)
    fade = np.arange(1, length + 1) / (length + 1)
    gain = 1 / np.sqrt((1 - fade) ** 2 + fade**2 + 2 * alike * (1 - fade) * fade)
    data[end - length : end] = (x * (1 - fade) + y * fade) * gain
    return data


def render(data: np.ndarray, start: int, end: int, frames: int) -> np.ndarray:
    """The sample played through its loop for `frames` frames at its own pitch."""
    out = list(data[:end])
    while len(out) < frames:
        out.extend(data[start:end])
    return np.array(out[:frames])


def analyze(path: Path) -> dict:
    data, sample_rate = read(path)
    level = envelope(data, int(sample_rate * 0.02))
    loud = data[level >= SUSTAIN_LEVEL * level.max()]
    start, end, fade = find_loop(data, sample_rate, sample_rate / find_root(loud, sample_rate))
    # The root is measured over the loop, since that is the pitch that is held
    root = find_root(data[start:end], sample_rate)
    return {
        "root": round(float(root), 2),
        "loop_start": start,
        "loop_end": end,
        "crossfade": fade,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("files", nargs="*", help="samples to analyze (default: all)")
    parser.add_argument(
        "--render", metavar="DIR", type=Path,
        help="also write each sample looped for a few seconds to this folder, to listen to",
    )
    args = parser.parse_args()

    settings = json.loads(JSON_PATH.read_text()) if JSON_PATH.exists() else {}
    paths = [Path(x) for x in args.files] or sorted(
        x for x in SAMPLES_DIR.glob("*.wav") if not x.name.startswith((".", "_"))
    )
    for path in paths:
        current = settings.get(path.name, {})
        if current.get("fixed"):
            result = current
            print(f"{path.name}: fixed, kept {result}")
        else:
            result = analyze(path)
            settings[path.name] = {**current, **result}
            print(f"{path.name}: {result}")

        if args.render:
            data, sample_rate = read(path)
            start, end = result["loop_start"], result["loop_end"]
            data = render(crossfade(data, start, end, result["crossfade"]), start, end, sample_rate * 3)
            args.render.mkdir(parents=True, exist_ok=True)
            with wave.open(str(args.render / path.name), "wb") as f:
                f.setnchannels(1)
                f.setsampwidth(2)
                f.setframerate(sample_rate)
                f.writeframes(np.clip(np.round(data), -32768, 32767).astype(np.int16).tobytes())

    JSON_PATH.write_text(json.dumps(settings, indent=4) + "\n")


if __name__ == "__main__":
    main()
