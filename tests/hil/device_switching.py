# SPDX-FileCopyrightText: 2026 Cooper Dalrymple (@relic-se)
#
# SPDX-License-Identifier: GPLv3

# Device side of the hardware-in-the-loop checks of switching programs. This file is sent to the
# REPL by run.py. The footswitches are replaced by buttons whose state is set by the check, using the
# debouncer library that is on the device.

import json
import time

from adafruit_debouncer import Button

import programs


class _Device:
    """Stands in for the pedal in programs.update with two footswitches that are held or not."""

    leds = False
    bypass = False

    def __init__(self, held):
        self.held = held  # the footswitches are pulled up, so held reads as False
        self.left_button = Button(lambda: not self.held)
        self.right_button = Button(lambda: not self.held)

    def update(self):
        self.left_button.update()
        self.right_button.update()


def held_footswitches(cfg):
    """Count how often programs.update asks for the next program in each step of a schedule.

    A step is [seconds, held]: both footswitches are held or released for that long. The first step
    starts the moment the program starts, as it does after a switch."""
    calls = []
    original = programs.load_next
    programs.load_next = lambda save=True: calls.append(time.monotonic())
    programs._first_update = False  # do not blink the LEDs
    programs._armed = False
    programs._left_long_press = False
    programs._right_long_press = False
    try:
        device = _Device(cfg["schedule"][0][1])
        counts = []
        for seconds, held in cfg["schedule"]:
            device.held = held
            start = len(calls)
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                device.update()
                programs.update(device)
                time.sleep(0.005)
            counts.append(len(calls) - start)
    finally:
        programs.load_next = original
    print("HIL-META " + json.dumps({"counts": counts}))
