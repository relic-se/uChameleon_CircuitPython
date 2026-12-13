# SPDX-FileCopyrightText: Copyright (c) 2026 Cooper Dalrymple
#
# SPDX-License-Identifier: GPLv3

"""Phaser

Phaser with 8 to 32 stages and tap tempo.

knobs: RATE, DEPTH, FEEDBACK
modes: 8 STAGES, 16 STAGES, 24 STAGES, 32 STAGES
footswitches: TAP, BYPASS
"""

from audiofilters import Phaser
import synthio
import time

from uchameleon import uChameleon
import programs

# Constants
STAGES_INCREMENT = 8

MIN_FREQUENCY    = 200  # hz
MAX_FREQUENCY    = 2000  # hz
MIN_DEPTH        = 0.25

MIN_RATE         = 0.05  # hz
MAX_RATE         = 4.0  # hz

MIN_FEEDBACK     = 0.5
MAX_FEEDBACK     = 1.0

# Left switch is the high bit, so the switches select 8 / 16 / 24 / 32 stages in binary order
def stage_count() -> int:
    return (((int(not pedal.left_switch.value) << 1) | int(not pedal.right_switch.value)) + 1) * STAGES_INCREMENT

# Initialize Hardware
pedal = uChameleon(
    mix=1.0,
)

# Audio Objects
lfo = synthio.LFO(
    offset=(MIN_FREQUENCY + MAX_FREQUENCY) / 2,
)

effect = Phaser(
    frequency=lfo,
    stages=stage_count(),
    mix=1.0,

    **pedal.audiosample_args,
)

# Audio Chain
pedal.play(
    effect.play(
        pedal.audio_in
    )
)

tap_start_timestamp = None
tap_last_timestamp = None
tap_count = 0
tap_pot_lock = None
while True:
    pedal.update()
    programs.update(pedal)
    pots = pedal.pots

    pedal.leds = (lfo.value - MIN_FREQUENCY) / (MAX_FREQUENCY - MIN_FREQUENCY) * (not pedal.bypass)

    if tap_pot_lock is not None and abs(tap_pot_lock - pots[0]) >= 0.05:
        tap_pot_lock = None
    if tap_pot_lock is None:
        lfo.rate = pow(pots[0], 2) * (MAX_RATE - MIN_RATE) + MIN_RATE
    
    lfo.scale = (pots[1] * (1 - MIN_DEPTH) + MIN_DEPTH) * (MAX_FREQUENCY - MIN_FREQUENCY) / 2
    effect.feedback = pots[2] * (MAX_FEEDBACK - MIN_FEEDBACK) + MIN_FEEDBACK
    
    if pedal.left_switch.rose or pedal.left_switch.fell or pedal.right_switch.rose or pedal.right_switch.fell:
        effect.stages = stage_count()

    if pedal.left_button.pressed:
        now = time.monotonic()
        if tap_start_timestamp is None or now - tap_last_timestamp > (max(1 / MIN_RATE, 5)):
            tap_start_timestamp = tap_last_timestamp = now
            tap_count = 0
        else:
            tap_last_timestamp = now
            tap_count += 1
            tap_pot_lock = pots[0]
            lfo.rate = tap_count / (now - tap_start_timestamp)
    elif pedal.left_button.long_press:
        tap_start_timestamp = None

    if pedal.right_button.pressed:
        pedal.bypass = not pedal.bypass
