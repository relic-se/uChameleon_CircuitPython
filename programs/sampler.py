# SPDX-FileCopyrightText: 2026 Cooper Dalrymple (@relic-se)
#
# SPDX-License-Identifier: GPLv3
# SPDX-FileCopyrightText: Copyright (c) 2026 Tod Kurt
# SPDX-License-Identifier: MIT

"""Sampler

Plays a sample for each note it hears in the input.

knobs: MIX, SENSE, LEVEL
modes: PIANO, CELLO, VOICE, MEOW
footswitches: HOLD, BYPASS
"""

import adafruit_wave
import array
from audiomixer import Mixer
import audiotap
import gc
import json
import math
import os
import synthio
import time

import programs
from relic_audiodetect.frequency import calculate_frequency
from relic_audiodetect.note import Note
from uchameleon import uChameleon

# Constants
# Samples per update of the note detector. It finds notes from about A2 (110 Hz) up with 1024
# samples, and from about B3 up with 512.
BUFFER_SIZE = 1024

DIR = "/samples"
SETTINGS_PATH = DIR + "/samples.json"  # the root, loop and envelope of each sample, by file name
DEFAULT_ROOT = 440.0  # hz, used for samples without a root or a detectable frequency
DEFAULT_ENVELOPE = {"attack_time": 0.005, "release_time": 0.2}

MIN_SENSITIVITY = 0.75
MAX_SENSITIVITY = 1.0

# The furthest a note is bent to follow the pitch of the input, in octaves. A frequency that is
# further from the one of the attack is taken to be the detector finding a harmonic, and ignored.
MAX_BEND = 0.5

# The bend glides to each new value over the average time between updates of the detector. The time
# between two updates alternates as the input arrives in blocks, so the average is used: a glide
# that ends before the next update holds still until then, while one that is cut short by the next
# update continues from where it is. Each time is weighed by GLIDE_SMOOTHING in the average, and
# held to MAX_GLIDE seconds so that a loop that was held up does not slow the glides that follow.
MAX_GLIDE = 0.1
GLIDE_SMOOTHING = 0.1

# The output level follows the level of the input while a note is held. The level at the attack sets
# the velocity: an input at VELOCITY_LEVEL or above plays the sample at its full level. After that,
# the output follows the input relative to the loudest it has been since the attack. It glides to
# each new value over the same time as the bend, so that it does not step at every update of the
# detector.
VELOCITY_LEVEL = 0.05

# A sample without a loop is played once, then loops over this many frames of silence
SILENCE = 64

class Sample:
    """A ".wav" file loaded into memory to be played by synthio. Playback starts at the beginning of
    the file, and then repeats the frames from `loop_start` to `loop_end` until the note is released.
    The end of the loop is crossfaded into the frames before its start, so that the jump back is
    smooth. The settings of each sample are explained in, and found by, build/loop_samples.py."""

    def __init__(self, path: str, settings: dict):
        loop_end = settings.get("loop_end")
        with adafruit_wave.open(path, "rb") as wave:
            if wave.getsampwidth() != 2:
                raise ValueError("Only 16-bit samples are supported")
            channels = wave.getnchannels()
            frames = min(wave.getnframes(), synthio.waveform_max_length - SILENCE)
            if loop_end:
                frames = min(frames, loop_end)  # nothing after the loop is ever played
            self.sample_rate = wave.getframerate()
            data = array.array("h", wave.readframes(frames))
        if channels > 1:
            data = array.array("h", (data[i] for i in range(0, len(data), channels)))

        if loop_end:
            self.loop_start = min(max(settings.get("loop_start", 0), 0), len(data) - 2)
            self.loop_end = len(data)
            crossfade(data, self.loop_start, self.loop_end, settings.get("crossfade", 0))
        else:
            data.extend(array.array("h", [0] * SILENCE))
            self.loop_start, self.loop_end = len(data) - SILENCE, len(data)
        self.data = data

        self.root = settings.get("root") or calculate_frequency(data[:4096], self.sample_rate) or DEFAULT_ROOT
        envelope = DEFAULT_ENVELOPE.copy()
        envelope.update(settings.get("envelope", {}))
        self.envelope = synthio.Envelope(**envelope)

    def note(self, frequency: float) -> synthio.Note:
        """A note that plays the sample at `frequency`."""
        # synthio plays the whole loop once per cycle of the note's frequency, at the sample rate of
        # the synthesizer. The frequency that plays the frames at their own rate is the sample rate
        # of the file divided by the length of the loop.
        return synthio.Note(
            frequency=min(frequency / self.root * self.sample_rate / (self.loop_end - self.loop_start), 32767),
            waveform=self.data,
            waveform_loop_start=self.loop_start,
            waveform_loop_end=self.loop_end,
            envelope=self.envelope,
        )

def crossfade(data: array.array, start: int, end: int, length: int) -> None:
    """Fade the end of the loop into the frames before its start, so that the loop continues from
    its end into its start as it would from the frames before it."""
    length = min(length, start, end - start)
    if length < 1:
        return

    # How alike the two are, from 0 to 1. Audio that is not alike partly cancels out when it is
    # blended, so it is made louder by as much to keep the level from dipping at every loop.
    xy = xx = yy = 0.0
    for i in range(length):
        x, y = float(data[end - length + i]), float(data[start - length + i])
        xy += x * y
        xx += x * x
        yy += y * y
    alike = max(xy / ((xx * yy) ** 0.5 + 1), 0.0)

    for i in range(length):
        position = (i + 1) / (length + 1)
        gain = ((1 - position) ** 2 + position ** 2 + 2 * alike * (1 - position) * position) ** -0.5
        j = end - length + i
        value = (data[j] * (1 - position) + data[start - length + i] * position) * gain
        data[j] = int(min(max(value, -32768), 32767))

# Read available samples
def valid_sample(filename: str) -> bool:
    return type(filename) is str and filename and not filename.startswith(".") and not filename.startswith("_") and filename.endswith(".wav")
SAMPLE_FILES = tuple(sorted(list(filter(lambda x: valid_sample(x), os.listdir(DIR))))[:4])

try:
    with open(SETTINGS_PATH, "r") as f:
        SETTINGS = json.load(f)
except (OSError, ValueError):
    SETTINGS = {}

SAMPLES = tuple([Sample(DIR + "/" + x, SETTINGS.get(x, {})) for x in SAMPLE_FILES])
del SETTINGS
gc.collect()  # loading grows the heap, give the memory back for the audio buffers

# Initialize Hardware
pedal = uChameleon(
    mix=1.0,
)

# Setup frequency detector
tap = audiotap.Tap(capacity=4 * BUFFER_SIZE / pedal.sample_rate)
detect = Note(BUFFER_SIZE, pedal.sample_rate, tap=tap)

# Setup audio objects
mixer = Mixer(
    voice_count=2,  # the synthesizer and the input
    **pedal.audiosample_args,
)

synth = synthio.Synthesizer(
    sample_rate=pedal.sample_rate,
    channel_count=pedal.channel_count,
)

# Create audio chain
pedal.play(
    mixer.play(
        synth
    )
)

# The input is played through a tap, which keeps a copy of it for the frequency detector. It is
# played at a level of 0, so that it is not heard.
mixer.voice[1].level = 0.0
mixer.voice[1].play(tap.play(pedal.audio_in))

# The output level of the sample is the amplitude of its note. Like the bend, it glides from where it
# is to each new value with a ramp from 0 to 1 that is played once.
level_position = synthio.LFO(waveform=array.array("h", (0, 32767)), rate=1.0, once=True)
level = synthio.Math(synthio.MathOperation.CONSTRAINED_LERP, 1.0, 1.0, level_position)
synth.blocks.append(level)  # keeps its value current when no note uses it
velocity = 1.0
level_peak = 0.0  # the loudest input level since the attack of the note
def reset_level(value: float) -> None:
    level.a = level.b = value
def glide_level(value: float, seconds: float) -> None:
    level.a = level.value
    level_position.rate = 1 / seconds
    level_position.retrigger()  # the output is `a` until `b` is changed
    level.b = value
def track_level(value: float, seconds: float) -> None:
    """Follow the input level `value`, relative to the loudest it has been since the attack."""
    global level_peak
    level_peak = max(level_peak, value)
    glide_level(velocity * (min(value / level_peak, 1.0) if level_peak > 0 else 1.0), seconds)

# Monophonic note handling. Every press is a new note, so that the sample starts from its beginning
# while the previous note fades out with its release.
note = None
note_frequency = None
def release() -> None:
    global note, note_frequency
    if note is not None:
        # the next note resets the bend and the level, the release keeps the pitch and level it has
        note.bend = bend.value
        note.amplitude = level.value
        synth.release(note)
        note = note_frequency = None
def press(frequency: float, input_level: float) -> None:
    global note, note_frequency, velocity, level_peak
    release()
    reset_bend()
    velocity = min(input_level / VELOCITY_LEVEL, 1.0)
    level_peak = input_level
    reset_level(velocity)  # no glide into the attack
    note, note_frequency = sample.note(frequency), frequency
    note.bend = bend
    note.amplitude = level
    synth.press(note)
def follow(frequency: float|None, seconds: float) -> None:
    """Bend the note by as much as the input has moved away from the frequency of its attack, over
    `seconds`."""
    if note is not None and frequency:
        value = math.log(frequency / note_frequency, 2)
        if abs(value) <= MAX_BEND:
            glide_bend(value, seconds)

# The bend glides from where it is to each new value, so that it does not step at every update of
# the detector. Its position is a ramp from 0 to 1 that is played once.
bend_position = synthio.LFO(waveform=array.array("h", (0, 32767)), rate=1.0, once=True)
bend = synthio.Math(synthio.MathOperation.CONSTRAINED_LERP, 0.0, 0.0, bend_position)
synth.blocks.append(bend)  # keeps its value current when no note uses it
def reset_bend() -> None:
    bend.a = bend.b = 0.0
def glide_bend(value: float, seconds: float) -> None:
    bend.a = bend.value
    bend_position.rate = 1 / seconds
    bend_position.retrigger()  # the output is `a` until `b` is changed
    bend.b = value

# Assign sample
sample_index = -1
sample = None
def set_sample(index: int):
    global sample_index, sample
    if index != sample_index:
        sample_index = index % len(SAMPLES)
        sample = SAMPLES[sample_index]
        release()

set_sample(0)

# Hold: while the left footswitch is down, a note that ends is kept sounding until it is released
hold = False
held_release = False

last_update = time.monotonic_ns()  # of the detector
interval = BUFFER_SIZE / pedal.sample_rate  # the average time between updates, in seconds
while True:
    pedal.update()
    programs.update(pedal)

    pedal.leds = (not pedal.bypass) / (1 + (note is None))

    pots = pedal.pots
    pedal.mix, pedal.level = pots[0], pots[2]
    detect.sensitivity = (1 - pow(1 - pots[1], 2)) * (MAX_SENSITIVITY - MIN_SENSITIVITY) + MIN_SENSITIVITY

    set_sample((int(not pedal.left_switch.value) << 1) | int(not pedal.right_switch.value))

    if pedal.right_button.released:
        pedal.bypass = not pedal.bypass
        if pedal.bypass:
            detect.reset()
            release()
            held_release = False

    if pedal.left_button.pressed:
        hold = True
    elif pedal.left_button.released:
        hold = False
        if held_release:
            held_release = False
            release()

    if not pedal.bypass:
        if tap.overflow:
            tap.clear()  # the tap was not read in time, what it holds is old
        elif tap.available >= BUFFER_SIZE:
            state = detect.update()  # reads the level and the audio from the tap
            now = time.monotonic_ns()
            interval += (min((now - last_update) / 1e9, MAX_GLIDE) - interval) * GLIDE_SMOOTHING
            last_update = now
            if state is synthio.EnvelopeState.ATTACK:
                held_release = False
                press(detect.frequency, detect.level)
            elif state is synthio.EnvelopeState.RELEASE:
                if hold:
                    held_release = True
                else:
                    release()
            elif detect.active:
                follow(detect.frequency, interval)
            if note is not None:
                track_level(detect.level, interval)
