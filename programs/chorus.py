# SPDX-FileCopyrightText: 2026 Cooper Dalrymple (@relic-se)
#
# SPDX-License-Identifier: GPLv3

"""Chorus

Chorus with two or four voices and an optional filter.

knobs: MIX, RATE, DEPTH
left switch: FILTER, OFF, ON
right switch: VOICES, 2, 4
footswitches: FAST, BYPASS
"""

from audiodelays import Chorus
from audiofilters import Filter
from synthio import LFO, Biquad, FilterMode

from uchameleon import uChameleon
import programs

# Constants
MIN_DELAY   = 4  # ms
MAX_DELAY   = 40  # ms

MIN_SPEED   = 0.05  # hz
MAX_SPEED   = 4.0  # hz

MIN_VOICES  = 2
MAX_VOICES  = 4

FILTER_FREQ = 4000  # hz

# The delay time is only updated once per buffer, so every buffer boundary is a jump in the delay of
# the chorus which is heard as a click. The size of the jump is proportional to the buffer size.
BUFFER_SIZE = 256  # bytes

# Initialize Hardware
pedal = uChameleon()

# Audio Objects
lfo = LFO(
    offset=MIN_DELAY,
    scale=0,
)

chorus_effect = Chorus(
    max_delay_ms=MAX_DELAY,
    delay_ms=lfo,
    voices=(MIN_VOICES if pedal.right_switch.value else MAX_VOICES),
    mix=1.0,

    buffer_size=BUFFER_SIZE,
    **pedal.audiosample_args,
)

filter_effect = Filter(
    filter=Biquad(FilterMode.LOW_PASS, FILTER_FREQ),
    mix=(not pedal.left_switch.value),

    buffer_size=BUFFER_SIZE,
    **pedal.audiosample_args,
)

# Audio Chain
pedal.play(
    filter_effect.play(
        chorus_effect.play(
            pedal.audio_in
        )
    )
)

double = False
while True:
    pedal.update()
    programs.update(pedal)

    if pedal.right_button.released:
        pedal.bypass = not pedal.bypass

    pots = pedal.pots
    pedal.mix = pots[0]
    if pedal.usb_connected:
        chorus_effect.mix = pots[0] * (not pedal.bypass)
    lfo.rate = (pots[1] * (MAX_SPEED - MIN_SPEED) + MIN_SPEED) * (1 + int(double))
    lfo.offset = pots[2] * (MAX_DELAY - MIN_DELAY) + MIN_DELAY
    lfo.scale = lfo.offset / 2

    filter_effect.mix = not pedal.bypass and not pedal.left_switch.value
    if pedal.right_switch.rose or pedal.right_switch.fell:
        chorus_effect.voices = MIN_VOICES if pedal.right_switch.value else MAX_VOICES

    if pedal.left_button.pressed:
        double = True
    elif pedal.left_button.released:
        double = False

    pedal.leds = ((lfo.value - lfo.offset) / lfo.scale * pots[2] + 1) / 2 * (not pedal.bypass)
