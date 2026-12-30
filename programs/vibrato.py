# SPDX-FileCopyrightText: Copyright (c) 2026 Cooper Dalrymple
#
# SPDX-License-Identifier: GPLv3

"""Vibrato

Vibrato with five waveforms.

knobs: RATE, WAVE, DEPTH
knob steps: 5
modes: SPEED x2, SPEED x4, SPEED /2, SPEED /4
footswitches: MOD, BYPASS
"""

from audiodelays import PitchShift
import synthio
import ulab.numpy as np

from uchameleon import uChameleon
import programs

# Constants
MAX_DEPTH = 1.0  # semitones to each side of the played note

MIN_RATE  = 0.1  # hz
MAX_RATE  = 8.0  # hz

SPEED_MOD = (
    1.0,
    -0.5,
    3.0,
    -0.75
)

# Create Waveforms
SAMPLE_SIZE = 1024
SAMPLE_VOLUME = 32767
waveforms = (
    np.concatenate(( # Triangle
        np.linspace(-SAMPLE_VOLUME, SAMPLE_VOLUME, num=SAMPLE_SIZE//2, dtype=np.int16),
        np.linspace(SAMPLE_VOLUME, -SAMPLE_VOLUME, num=SAMPLE_SIZE//2, dtype=np.int16)
    )),
    np.array(np.sin(np.linspace(0, 2 * np.pi, SAMPLE_SIZE, endpoint=False)) * SAMPLE_VOLUME, dtype=np.int16), # Sine
    np.linspace(-SAMPLE_VOLUME, SAMPLE_VOLUME, SAMPLE_SIZE, endpoint=False, dtype=np.int16), # Ramp Up
    np.linspace(SAMPLE_VOLUME, -SAMPLE_VOLUME, SAMPLE_SIZE, endpoint=False, dtype=np.int16), # Ramp Down
    np.concatenate(( # Square
        np.full(SAMPLE_SIZE//2, SAMPLE_VOLUME, dtype=np.int16),
        np.full(SAMPLE_SIZE//2, -SAMPLE_VOLUME, dtype=np.int16)
    )),
)

# Initialize Hardware
pedal = uChameleon(
    mix=1.0,
)

# Audio Objects
lfo = synthio.Math(
    synthio.MathOperation.SCALE_OFFSET,
    synthio.LFO(
        waveform=np.zeros(SAMPLE_SIZE, dtype=np.int16),
        rate=MIN_RATE,
        scale=1.0,
        offset=0.0,
    ),
    0.0,  # Semitones
    0.0  # Offset
)

effect = PitchShift(
    semitones=lfo,
    window=2048,
    overlap=512,
    buffer_size=2048,
    mix=0.0,
    
    **pedal.audiosample_args,
)

# Audio Chain
pedal.play(
    effect.play(
        pedal.audio_in
    )
)

# Assign controls
waveform = -1
def set_waveform(index: int):
    global waveform
    if index != waveform:
        waveform = index % len(waveforms)
        # waveform must be updated by element
        for i in range(SAMPLE_SIZE):
            lfo.a.waveform[i] = waveforms[waveform][i]
set_waveform(0)

mod = False
while True:
    pedal.update()
    programs.update(pedal)

    pots = pedal.pots
    mod_index = int(not pedal.left_switch.value) | (int(not pedal.right_switch.value) << 1)
    lfo.a.rate = (pow(pots[0], 2) * (MAX_RATE - MIN_RATE) + MIN_RATE) * (1 + SPEED_MOD[mod_index] * mod)
    set_waveform(round(pots[1] * (len(waveforms) - 1)))
    lfo.b = MAX_DEPTH * pots[2]  # depth

    if pedal.left_button.pressed:
        mod = True
    elif pedal.left_button.released:
        mod = False

    if pedal.right_button.pressed:
        pedal.bypass = not pedal.bypass
        effect.mix = not pedal.bypass

    pedal.leds = (lfo.value / MAX_DEPTH / 2 + 0.5) * (not pedal.bypass)
