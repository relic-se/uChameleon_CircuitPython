# SPDX-FileCopyrightText: Copyright (c) 2026 Cooper Dalrymple
#
# SPDX-License-Identifier: GPLv3

"""Distortion

Clip, overdrive, waveshape or lo-fi distortion with a boost and a noise gate.

knobs: TONE, LEVEL, DRIVE
modes: CLIP, OVERDRIVE, WAVESHAPE, LOFI
footswitches: BOOST, BYPASS
"""

from audiofilters import Distortion, Filter, DistortionMode
import synthio

from gate import Gate
from uchameleon import uChameleon
import programs

# Constants
INPUT_FILTER = 40  # hz

MIN_FILTER = 600
MAX_FILTER = 12000

# The boost is applied to the analog gain of the input, before the ADC, where it adds about 6 dB
# less noise than digital gain after it. The ADC clips 24 dB sooner while it is on.
BOOST_GAIN = 24  # dB

OVERDRIVE_GAIN = 24

# Noise gate: the noise of the input is amplified by the boost and the distortion, so it is muted
# while there is no note. The threshold is the rms level of the input in dBFS, above the noise of
# an input without a signal (-79 dBFS at 8 dB of input gain). It is raised by the boost, which
# raises the level of the input as well.
GATE_THRESHOLD = -60  # dB
GATE_SETTLE = 0.05  # seconds that the gate is held after the gain of the input changed

MODES = (
    DistortionMode.CLIP,
    DistortionMode.OVERDRIVE,
    DistortionMode.WAVESHAPE,
    DistortionMode.LOFI,
)

# Initialize Hardware
pedal = uChameleon(
    mix=1.0,
)

# Audio Objects

# After the input filter, as the level that the gate measures includes the DC offset of the ADC
gate = Gate(
    threshold=GATE_THRESHOLD,
    **pedal.audiosample_args,
)

# Removes the DC offset of the ADC, which would otherwise be amplified by the boost and make the
# distortion clip asymmetrically
input_filter = Filter(
    filter=synthio.Biquad(synthio.FilterMode.HIGH_PASS, INPUT_FILTER),
    **pedal.audiosample_args,
)

distortion_args = dict(
    soft_clip=True,
    mix=not pedal.usb_connected,
    **pedal.audiosample_args,
)
try:
    # Keeps the harmonics of the clipping above half of the sample rate from folding back into the
    # audible range. Older firmware has no antialias argument and raises TypeError.
    distortion_effect = Distortion(antialias=True, **distortion_args)
except TypeError:
    distortion_effect = Distortion(**distortion_args)

filter_effect = Filter(
    filter=synthio.Biquad(synthio.FilterMode.LOW_PASS, MAX_FILTER),
    mix=not pedal.usb_connected,
    **pedal.audiosample_args,
)

# Audio Chain
pedal.play(
    filter_effect.play(
        distortion_effect.play(
            gate.play(
                input_filter.play(
                    pedal.audio_in
                )
            )
        )
    )
)

boost = False
boosted = False  # whether the boost is applied to the input gain
while True:
    pedal.update()
    programs.update(pedal)
    gate.update()

    if pedal.right_button.pressed:
        pedal.bypass = not pedal.bypass
        if pedal.usb_connected:
            distortion_effect.mix = not pedal.bypass
            filter_effect.mix = not pedal.bypass

    pedal.leds = (not pedal.bypass) / (1 + (not boost) * 3)

    mode_index = (int(not pedal.left_switch.value) << 1) | int(not pedal.right_switch.value)
    distortion_effect.mode = MODES[mode_index]

    pots = pedal.pots
    filter_effect.filter.frequency = pots[0] * (MAX_FILTER - MIN_FILTER) + MIN_FILTER
    pedal.level = pots[1]

    if pedal.left_button.pressed:
        boost = not boost

    # Not while bypassed, as the input is then heard without the distortion over USB
    if (boost and not pedal.bypass) != boosted:
        boosted = boost and not pedal.bypass
        pedal.input_gain = BOOST_GAIN * boosted
        gate.threshold = GATE_THRESHOLD + pedal.input_gain
        gate.ignore(GATE_SETTLE)  # the level was measured partly at the previous gain
    # Digitally, what the codec could not apply: none, unless INPUT_GAIN is set above 23.5 dB
    boost_gain = BOOST_GAIN * boosted - pedal.input_gain

    if distortion_effect.mode == DistortionMode.OVERDRIVE:
        distortion_effect.pre_gain = boost_gain + OVERDRIVE_GAIN * pots[2]
        distortion_effect.drive = 0.0
    else:
        distortion_effect.pre_gain = boost_gain
        distortion_effect.drive = pots[2]
