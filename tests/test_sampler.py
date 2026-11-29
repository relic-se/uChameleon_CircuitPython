# SPDX-FileCopyrightText: 2026 Cooper Dalrymple (@relic-se)
#
# SPDX-License-Identifier: GPLv3

"""Tests of the samples of the sampler program that run on a computer, using the code of
programs/sampler.py that loads them and a copy of how synthio plays a note's waveform.

Set SAMPLER_DEMO_DIR to a folder to also write what each sample sounds like there, held for a few
notes, next to how it sounded when it was played once. For example, from Git Bash:

    SAMPLER_DEMO_DIR=/tmp/sampler pytest tests/test_sampler.py
"""

import array
import ast
import json
import os
from pathlib import Path
import types
import wave

import numpy as np
import pytest

ROOT = Path(__file__).parent.parent
SAMPLES_DIR = ROOT / "samples"
SETTINGS = json.loads((SAMPLES_DIR / "samples.json").read_text())
SAMPLE_FILES = sorted(x.name for x in SAMPLES_DIR.glob("*.wav") if not x.name.startswith((".", "_")))

SAMPLE_RATE = 44100  # of the synthesizer
FREQUENCY_SHIFT = 16  # SYNTHIO_FREQUENCY_SHIFT

# The notes of the demo: frequency in hz and how long it is held in seconds
DEMO = ((220.0, 1.5), (329.63, 1.5), (440.0, 2.5))


class Envelope:
    def __init__(self, attack_time=0.1, decay_time=0.05, release_time=0.2, attack_level=1.0,
                 sustain_level=0.8):
        self.attack_time, self.release_time = attack_time, release_time
        self.decay_time, self.attack_level, self.sustain_level = decay_time, attack_level, sustain_level


class Note:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


def _load_program_code() -> dict:
    """The `Sample` class, `crossfade` and the constants of programs/sampler.py, without running the
    rest of the program, which needs a device."""
    tree = ast.parse((ROOT / "programs" / "sampler.py").read_text())
    nodes = [
        node for node in tree.body
        if (isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.name in ("Sample", "crossfade"))
        or (isinstance(node, ast.Assign) and all(isinstance(x, ast.Name) and x.id.isupper() for x in node.targets)
            and not isinstance(node.value, (ast.Call, ast.Tuple)))
    ]
    namespace = {
        "array": array,
        "adafruit_wave": wave,  # the same interface
        "synthio": types.SimpleNamespace(waveform_max_length=16384, Envelope=Envelope, Note=Note),
        "calculate_frequency": lambda data, sample_rate: None,
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "programs/sampler.py", "exec"), namespace)
    return namespace


PROGRAM = _load_program_code()


def load(filename: str, settings: dict | None = None):
    return PROGRAM["Sample"](str(SAMPLES_DIR / filename), SETTINGS[filename] if settings is None else settings)


def play(note: Note, frames: int, state: dict) -> np.ndarray:
    """The waveform of a note for `frames` frames, as synth_note_into_buffer of synthio plays it.
    `state` keeps the position in the waveform between calls."""
    waveform = np.asarray(note.waveform, dtype=np.int16)
    start = min(max(note.waveform_loop_start, 0), len(waveform) - 1)
    end = min(max(note.waveform_loop_end, start + 1), len(waveform))
    frequency_scaled = round(note.frequency * (1 << FREQUENCY_SHIFT))
    rate = (SAMPLE_RATE // 2 + frequency_scaled * (end - start)) // SAMPLE_RATE
    offset, limit = start << FREQUENCY_SHIFT, end << FREQUENCY_SHIFT
    assert rate <= (limit - offset) // 2, "beyond nyquist, synthio would not play the note"
    accum = state.get("accum", 0)
    out = np.empty(frames, dtype=np.float64)
    for i in range(frames):
        accum += rate
        if accum >= limit:
            accum = accum - limit + offset
        out[i] = waveform[accum >> FREQUENCY_SHIFT]
    state["accum"] = accum
    return out


def render(sample, notes=DEMO) -> np.ndarray:
    """Each note pressed for its time and then released, mixed as the synthesizer mixes them: a
    new note starts while the last one fades out with its release."""
    release = sample.envelope.release_time
    attack = sample.envelope.attack_time
    total = int(SAMPLE_RATE * (sum(x[1] for x in notes) + release + 0.1))
    out = np.zeros(total)
    time = 0
    for frequency, duration in notes:
        held = int(duration * SAMPLE_RATE)
        tail = int(release * SAMPLE_RATE)
        wave_ = play(sample.note(frequency), held + tail, {})
        level = np.concatenate((
            np.minimum(np.arange(held) / max(attack * SAMPLE_RATE, 1), 1.0),
            np.linspace(1.0, 0.0, tail),
        ))
        position = int(time * SAMPLE_RATE)
        out[position : position + held + tail] += (wave_ * level)[: total - position]
        time += duration
    return out


def write(path: Path, data: np.ndarray) -> None:
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(SAMPLE_RATE)
        f.writeframes(np.clip(np.round(data), -32768, 32767).astype(np.int16).tobytes())


@pytest.mark.parametrize("filename", SAMPLE_FILES)
def test_sample_has_settings(filename):
    settings = SETTINGS.get(filename)
    assert settings, f"{filename} is not in samples/samples.json, run build/loop_samples.py"
    assert settings["root"] > 0
    assert settings["crossfade"] <= settings["loop_start"] < settings["loop_end"]
    assert settings["loop_end"] <= 16384  # synthio.waveform_max_length


@pytest.mark.parametrize("filename", SAMPLE_FILES)
def test_loop_is_smooth(filename):
    """The jump from the end of the loop back to its start is no larger than the steps between the
    frames of the sample itself."""
    sample = load(filename)
    data = np.asarray(sample.data, dtype=np.float64)
    loop = data[sample.loop_start : sample.loop_end]
    steps = np.abs(np.diff(loop))
    jump = abs(loop[0] - loop[-1])
    assert jump <= steps.max(), f"jump of {jump:.0f}, steps up to {steps.max():.0f}"


@pytest.mark.parametrize("filename", SAMPLE_FILES)
def test_note_sustains_while_held(filename):
    """A note keeps sounding until it is released, at about the level of the loop."""
    sample = load(filename)
    frequency, duration = DEMO[-1]
    data = play(sample.note(frequency), int(duration * SAMPLE_RATE), {})
    loop = np.asarray(sample.data[sample.loop_start : sample.loop_end], dtype=np.float64)
    end = data[-SAMPLE_RATE // 4 :]
    assert np.sqrt(np.mean(end**2)) > 0.5 * np.sqrt(np.mean(loop**2))


@pytest.mark.parametrize("filename", SAMPLE_FILES)
def test_note_plays_at_frequency(filename):
    """The loop repeats at the rate that plays the sample at the frequency of the note."""
    sample = load(filename)
    frequency = 440.0
    note = sample.note(frequency)
    played = note.frequency * (sample.loop_end - sample.loop_start)  # frames of the sample per second
    assert played == pytest.approx(sample.sample_rate * frequency / sample.root)


@pytest.mark.skipif(not os.getenv("SAMPLER_DEMO_DIR"), reason="SAMPLER_DEMO_DIR is not set")
@pytest.mark.parametrize("filename", SAMPLE_FILES)
def test_demo(filename):
    """Writes the demo notes played with the loop, and played once as without one."""
    folder = Path(os.environ["SAMPLER_DEMO_DIR"])
    folder.mkdir(parents=True, exist_ok=True)
    name = Path(filename).stem
    write(folder / f"{name}_looped.wav", render(load(filename)))
    once = {"root": SETTINGS[filename]["root"]}  # no loop, but at the same pitch
    write(folder / f"{name}_once.wav", render(load(filename, once)))
