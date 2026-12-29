# SPDX-FileCopyrightText: 2026 Cooper Dalrymple (@relic-se)
#
# SPDX-License-Identifier: GPLv3

"""Reverb

Reverb with an optional filter and shimmer.

knobs: SIZE, DAMP, MIX
left switch: FILTER, OFF, ON
right switch: SHIMMER, OFF, ON
footswitches: INFINITE, BYPASS
"""

from audiodelays import GranularPitchShift
from audiofreeverb import Freeverb
from synthio import Biquad, FilterMode

from uchameleon import uChameleon
import programs

# Constants
FILTER_FREQ = 3000  # hz

PITCH_MIX = 0.5  # 0.0 to 1.0

# The I2S input only holds 40 ms of audio and drops it all when it overflows. Every effect reads a
# whole buffer at once, so smaller buffers leave more room for the main loop to be late.
BUFFER_SIZE     = 1024  # bytes

# Initialize Hardware
pedal = uChameleon()

# Audio Objects

effect_pitch = GranularPitchShift(
    semitones=24.0,
    mix=0.0,
    grain_size=2048,
    density=8,
    spread=1.0,
    buffer_size=BUFFER_SIZE,
    
    **pedal.audiosample_args,
)

# The filters of the reverb. On analog only the reverb is played, the dry signal being mixed in by
# the codec, so the codec applies them to its DAC: filtering the reverb afterwards is the same as
# filtering what goes into it. Over USB the reverb mixes in the dry signal itself, which must not
# be filtered, so the filters stay in the reverb.
CODEC_FILTERS = not pedal.usb_connected
PRE_FILTERS = (
    Biquad(FilterMode.LOW_PASS, min(16000, pedal.max_frequency)),
    Biquad(FilterMode.HIGH_PASS, 200),
)
lpf = Biquad(FilterMode.LOW_PASS, FILTER_FREQ)

effect_reverb = Freeverb(
    roomsize=0.0,
    damp=0.0,
    pre_filter=None if CODEC_FILTERS else PRE_FILTERS,
    # Wet only: the codec mixes in the dry signal. The default mix of 0.5 also plays a delayed copy
    # of the dry signal at full level next to the reverb, which clips loud notes.
    mix=1.0,

    buffer_size=BUFFER_SIZE,
    **pedal.audiosample_args,
)

def set_filter() -> None:
    post_filter = None if pedal.left_switch.value else lpf
    if CODEC_FILTERS:
        pedal.output_filter = PRE_FILTERS if post_filter is None else PRE_FILTERS + (post_filter,)
    else:
        effect_reverb.post_filter = post_filter
set_filter()

# Audio Chain
pedal.play(
    effect_reverb.play(
        effect_pitch.play(
            pedal.audio_in
        )
    )
)

infinite = False
while True:
    pedal.update()
    programs.update(pedal)

    pots = pedal.pots
    roomsize, effect_reverb.damp, pedal.mix = pots
    if pedal.usb_connected:
        effect_reverb.mix = pots[2] * (not pedal.bypass)

    if pedal.left_switch.rose or pedal.left_switch.fell:
        set_filter()
    
    if pedal.right_switch.rose or pedal.right_switch.fell:
        effect_pitch.mix = PITCH_MIX * (not pedal.right_switch.value) * (not pedal.bypass)

    if pedal.left_button.pressed:
        infinite = True
    elif pedal.left_button.released:
        infinite = False
    
    effect_reverb.roomsize = 1.0 if infinite else roomsize

    if pedal.right_button.released:
        pedal.bypass = not pedal.bypass
        pedal.leds = not pedal.bypass
        effect_pitch.mix = PITCH_MIX * (not pedal.right_switch.value) * (not pedal.bypass)
