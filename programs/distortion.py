# SPDX-FileCopyrightText: Copyright (c) 2026 Cooper Dalrymple
#
# SPDX-License-Identifier: GPLv3

import audiotap
from audiofilters import Distortion, Filter, DistortionMode
from audiomixer import Mixer
import synthio
import time

from uchameleon import uChameleon
import programs

# Constants
INPUT_FILTER = 40  # hz

MIN_FILTER = 600
MAX_FILTER = 12000

BOOST_GAIN = 24  # dB
# Part of the boost is applied to the analog gain of the input, before the ADC, where it adds less
# noise than after it: with 16 dB of it, the noise of the boost is about 6 dB lower. More does not
# lower it further, because the noise of the preamp before the codec is then larger, and it would
# leave less headroom before the ADC clips.
BOOST_ANALOG_GAIN = 16  # dB

OVERDRIVE_GAIN = 24

# Noise gate: the noise of the input is amplified by the boost and the distortion, so it is muted
# while there is no note. The thresholds are the rms level of the input in dBFS, the open
# threshold is above the noise of an input without a signal (-79 dBFS at 8 dB of input gain). They
# are raised by the analog part of the boost, which raises the level of the input as well.
GATE_OPEN = 10 ** (-60 / 20)
GATE_CLOSE = 10 ** (-66 / 20)  # lower than the open threshold, so that the gate does not flutter
GATE_HOLD = 0.05  # seconds that the gate stays open after the level fell below the close threshold
GATE_ATTACK = 0.005  # seconds to open
GATE_RELEASE = 0.15  # seconds to close
GATE_SETTLE = 0.05  # seconds that the gate is held after the analog gain changed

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
input_gain = pedal.input_gain  # dB, from the INPUT_GAIN setting

# Audio Objects

# The level of the input is measured through a tap after the input filter, because the level
# includes the DC offset of the ADC, which is about as loud as a quiet note. The gate is the level
# of a mixer voice.
tap = audiotap.Tap(capacity=0)
levels = audiotap.LevelReader(tap)
gate_mixer = Mixer(
    voice_count=1,
    **pedal.audiosample_args,
)
gate_mixer.voice[0].level = 0.0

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
            gate_mixer.play(
                tap.play(
                    input_filter.play(
                        pedal.audio_in
                    )
                )
            )
        )
    )
)

boost = False
gate = 0.0
level = 0.0
gate_open = False
gate_until = 0.0
gate_settle = 0.0
gate_time = time.monotonic()
while True:
    pedal.update()
    programs.update(pedal)

    # The part of the boost that is applied to the analog gain of the input, in dB
    analog_boost = pedal.input_gain - input_gain
    gate_scale = 10 ** (analog_boost / 20)

    now = time.monotonic()
    # Of the audio since it was last read. It is 0 when no audio has arrived since then, which the
    # noise of the input never is, and the previous level is kept.
    level = levels.rms or level
    if now < gate_settle:
        # The level was measured partly at the previous analog gain, which would open or close
        # the gate on the noise
        pass
    elif level >= (GATE_CLOSE if gate_open else GATE_OPEN) * gate_scale:
        gate_open = True
        gate_until = now + GATE_HOLD
    elif now >= gate_until:
        gate_open = False
    if gate_open:
        gate = min(gate + (now - gate_time) / GATE_ATTACK, 1.0)
    else:
        gate = max(gate - (now - gate_time) / GATE_RELEASE, 0.0)
    gate_time = now
    gate_mixer.voice[0].level = gate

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

    # Without the analog boost while bypassed, as the input is then heard without the distortion
    # over USB
    gain = min(input_gain + BOOST_ANALOG_GAIN * (boost and not pedal.bypass), 47.5)
    if gain != pedal.input_gain:
        pedal.input_gain = gain
        level = 0.0
        gate_settle = time.monotonic() + GATE_SETTLE
    boost_gain = BOOST_GAIN * boost - (pedal.input_gain - input_gain)  # the rest of the boost

    if distortion_effect.mode == DistortionMode.OVERDRIVE:
        distortion_effect.pre_gain = boost_gain + OVERDRIVE_GAIN * pots[2]
        distortion_effect.drive = 0.0
    else:
        distortion_effect.pre_gain = boost_gain
        distortion_effect.drive = pots[2]
