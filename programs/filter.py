# SPDX-FileCopyrightText: 2026 Cooper Dalrymple (@relic-se)
#
# SPDX-License-Identifier: GPLv3

"""Filter

Filter with an adjustable frequency and resonance, one or two poles, and an LFO or an auto sweep.

knobs: FREQ, RES, RATE
left switch: POLES, 1, 2
right switch: LFO, OFF, ON
footswitches: AUTO, BYPASS
"""

import time

import synthio

from uchameleon import uChameleon
import programs

# Constants
MIN_Q       = 0.7
MAX_Q       = 8.0

MIN_FILTER  = 120  # hz
MAX_FILTER  = 4000  # hz

MIN_SPEED   = 0.2  # hz
MAX_SPEED   = 8.0  # hz

MAX_DEPTH   = (MAX_FILTER - MIN_FILTER) / 4  # hz

MIN_POLES   = 1
MAX_POLES   = 2

# A band-pass filter is quiet, more so with resonance. The gain is applied by the codec after the
# filter, where it clips at full scale.
MIN_GAIN    = 10.0  # dB
MAX_GAIN    = 20.0  # dB

# A filter is only written to the codec when it has moved by this much, so that the noise of the
# knobs doesn't keep the I2C bus busy
FREQ_STEP   = 0.005  # of the frequency
Q_STEP      = 0.05

# Initialize Hardware
pedal = uChameleon()

LOWEST      = 20  # hz
HIGHEST     = min(20000, pedal.max_frequency)  # hz

# Filters
filters = [
    synthio.Biquad(
        synthio.FilterMode.BAND_PASS,
        MIN_FILTER,
        MIN_Q,
    )
    for i in range(MAX_POLES)
]

def get_filters() -> tuple:
    return tuple(filters[:MIN_POLES if pedal.left_switch.value else MAX_POLES])

# Audio Chain: the codec filters its input and plays it itself, so nothing is processed here
pedal.input_filter = get_filters()
pedal.loopback = True

auto = False
phase = 0.0  # of the LFO, 0.0 to 1.0
lfo = 0.0  # -1.0 to 1.0
last = time.monotonic_ns()
while True:
    pedal.update()
    programs.update(pedal)

    pots = pedal.pots
    q = pow(pots[1], 2) * (MAX_Q - MIN_Q) + MIN_Q
    rate = (pow(pots[2], 2) * (MAX_SPEED - MIN_SPEED) + MIN_SPEED) * (1 + (not pedal.left_switch.value and auto))

    # Triangle LFO (auto-wah). Nothing is played that would run a synthio.LFO.
    now = time.monotonic_ns()
    if not pedal.right_switch.value or auto:
        phase = (phase + rate * (now - last) / 1e9) % 1.0
        lfo = 1.0 - abs((phase + 0.25) % 1.0 * 4.0 - 2.0)
    else:
        phase = lfo = 0.0
    last = now

    frequency = pots[0] * (MAX_FILTER - MIN_FILTER) + MIN_FILTER + lfo * MAX_DEPTH
    frequency = min(max(frequency, LOWEST), HIGHEST)
    if abs(frequency - filters[0].frequency) > filters[0].frequency * FREQ_STEP:
        for x in filters:
            x.frequency = frequency
    if abs(q - filters[0].Q) > Q_STEP:
        for x in filters:
            x.Q = q
    pedal.input_volume = pots[1] * (MAX_GAIN - MIN_GAIN) + MIN_GAIN

    if pedal.left_switch.rose or pedal.left_switch.fell:
        pedal.input_filter = get_filters()

    if pedal.left_button.pressed:
        auto = True
    elif pedal.left_button.released:
        auto = False

    if pedal.right_button.released:
        pedal.bypass = not pedal.bypass
        pedal.mix = not pedal.bypass

    pedal.leds = (lfo + 1) / 2 * (not pedal.bypass)
