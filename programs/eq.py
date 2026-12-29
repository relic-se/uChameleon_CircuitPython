# SPDX-FileCopyrightText: Copyright (c) 2026 Cooper Dalrymple
#
# SPDX-License-Identifier: GPLv3

"""EQ

Three band equalizer with a high cut, a low cut and a clean boost.

knobs: BASS, MID, TREBLE
left switch: LOW CUT, OFF, ON
right switch: HIGH CUT, OFF, ON
footswitches: BOOST, BYPASS
"""

import synthio

import programs
from uchameleon import uChameleon

# Constants
MAX_GAIN    = 12.0  # dB of cut or boost of each band

BASS_FREQ   = 120  # hz, corner of the low shelf
MID_FREQ    = 800  # hz, center of the peaking band
MID_Q       = 0.9
TREBLE_FREQ = 3200  # hz, corner of the high shelf

LOW_CUT     = 100  # hz, high-pass filter of the left toggle switch
HIGH_CUT    = 5000  # hz, low-pass filter of the right toggle switch

# The boost is applied to the analog gain of the input, before the ADC, where it adds less noise
# than digital gain after it
BOOST_GAIN  = 6.0  # dB, clean boost of the left footswitch

GAIN_STEP   = 0.25  # dB, a band is only written to the codec when its knob has moved by this much

# Initialize Hardware
pedal = uChameleon(
    mix=1.0,
)

# Filters
bass = synthio.Biquad(synthio.FilterMode.LOW_SHELF, BASS_FREQ, A=1.0)
mid = synthio.Biquad(synthio.FilterMode.PEAKING_EQ, MID_FREQ, MID_Q, A=1.0)
treble = synthio.Biquad(synthio.FilterMode.HIGH_SHELF, TREBLE_FREQ, A=1.0)

high_cut = synthio.Biquad(synthio.FilterMode.LOW_PASS, min(HIGH_CUT, pedal.max_frequency))
low_cut = synthio.Biquad(synthio.FilterMode.HIGH_PASS, LOW_CUT)

def get_filters() -> tuple:
    # The toggle switches are pulled up, so a switch that is on reads False
    filters = [bass, mid, treble]
    if not pedal.left_switch.value:
        filters.append(low_cut)
    if not pedal.right_switch.value:
        filters.append(high_cut)
    return tuple(filters)

bands = (bass, mid, treble)
gains = [0.0] * len(bands)  # dB

# Audio Chain: the codec filters its input and plays it itself, so nothing is processed here
pedal.input_filter = get_filters()
pedal.loopback = True

boost = False
boosted = False  # whether the boost is applied to the input gain
while True:
    pedal.update()
    programs.update(pedal)

    if pedal.right_button.pressed:
        pedal.bypass = not pedal.bypass

    if pedal.left_button.pressed:
        boost = not boost

    # Not while bypassed, as the input is then heard without the EQ over USB
    if (boost and not pedal.bypass) != boosted:
        boosted = boost and not pedal.bypass
        pedal.input_gain = BOOST_GAIN * boosted
        # Digitally, what the codec could not apply: none, unless INPUT_GAIN is set above 41.5 dB
        pedal.input_volume = BOOST_GAIN * boosted - pedal.input_gain

    if pedal.left_switch.rose or pedal.left_switch.fell or pedal.right_switch.rose or pedal.right_switch.fell:
        pedal.input_filter = get_filters()

    # The center of a pot is flat, the ends cut or boost by MAX_GAIN
    for i, value in enumerate(pedal.pots):
        gain = (value * 2 - 1) * MAX_GAIN
        if abs(gain - gains[i]) >= GAIN_STEP:
            gains[i] = gain
            bands[i].A = pow(10, gain / 40)  # A = 10^(dBgain/40)

    # Full brightness while boosted, dimmed otherwise
    pedal.leds = (not pedal.bypass) / (1 + (not boost) * 3)
