# SPDX-FileCopyrightText: Copyright (c) 2026 Cooper Dalrymple
#
# SPDX-License-Identifier: GPLv3

"""EQ

Three band equalizer with a high cut, a low cut and a clean boost.

knobs: BASS, MID, TREBLE
left switch: HIGH CUT, OFF, ON
right switch: LOW CUT, OFF, ON
footswitches: BOOST, BYPASS
"""

import synthio
from audiofilters import Distortion, DistortionMode, Filter

import programs
from uchameleon import uChameleon

# Constants
MAX_GAIN    = 12.0  # dB of cut or boost of each band

BASS_FREQ   = 120  # hz, corner of the low shelf
MID_FREQ    = 800  # hz, center of the peaking band
MID_Q       = 0.9
TREBLE_FREQ = 3200  # hz, corner of the high shelf

LOW_CUT     = 100  # hz, high-pass filter of the right toggle switch
HIGH_CUT    = 5000  # hz, low-pass filter of the left toggle switch

BOOST_GAIN  = 6.0  # dB, clean boost of the left footswitch

# Initialize Hardware
pedal = uChameleon(
    mix=1.0,
)

# Audio Objects
def pot_to_a(value: float) -> float:
    """Converts the position of a pot to the gain of a shelving or peaking filter. The center of the
    pot is flat, the ends cut or boost by MAX_GAIN."""
    return pow(10, (value * 2 - 1) * MAX_GAIN / 40)  # A = 10^(dBgain/40)

bass = synthio.Biquad(synthio.FilterMode.LOW_SHELF, BASS_FREQ, A=1.0)
mid = synthio.Biquad(synthio.FilterMode.PEAKING_EQ, MID_FREQ, MID_Q, A=1.0)
treble = synthio.Biquad(synthio.FilterMode.HIGH_SHELF, TREBLE_FREQ, A=1.0)

high_cut = synthio.Biquad(synthio.FilterMode.LOW_PASS, HIGH_CUT)
low_cut = synthio.Biquad(synthio.FilterMode.HIGH_PASS, LOW_CUT)

def get_filters() -> tuple:
    # The toggle switches are pulled up, so a switch that is on reads False
    filters = [bass, mid, treble]
    if not pedal.left_switch.value:
        filters.append(high_cut)
    if not pedal.right_switch.value:
        filters.append(low_cut)
    return tuple(filters)

eq_effect = Filter(
    filter=get_filters(),
    mix=not pedal.usb_connected,
    **pedal.audiosample_args,
)

# Clean gain stage for the boost: clipping without drive only limits peaks above full scale
boost_effect = Distortion(
    mode=DistortionMode.CLIP,
    drive=0.0,
    pre_gain=0.0,
    soft_clip=True,
    mix=not pedal.usb_connected,
    **pedal.audiosample_args,
)

# Audio Chain
pedal.play(
    boost_effect.play(
        eq_effect.play(
            pedal.audio_in
        )
    )
)

boost = False
while True:
    pedal.update()
    programs.update(pedal)

    if pedal.right_button.pressed:
        pedal.bypass = not pedal.bypass
        if pedal.usb_connected:
            eq_effect.mix = not pedal.bypass
            boost_effect.mix = not pedal.bypass

    if pedal.left_button.pressed:
        boost = not boost
        boost_effect.pre_gain = BOOST_GAIN * boost

    if pedal.left_switch.rose or pedal.left_switch.fell or pedal.right_switch.rose or pedal.right_switch.fell:
        eq_effect.filter = get_filters()

    bass.A, mid.A, treble.A = [pot_to_a(x) for x in pedal.pots]

    # Full brightness while boosted, dimmed otherwise
    pedal.leds = (not pedal.bypass) / (1 + (not boost) * 3)
