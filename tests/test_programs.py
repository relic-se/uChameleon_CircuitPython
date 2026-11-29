# SPDX-FileCopyrightText: 2026 Cooper Dalrymple (@relic-se)
#
# SPDX-License-Identifier: GPLv3

"""Tests of switching programs with the footswitches that run on a computer. See
tests/hil/device_switching.py for the same check with the debouncer library on a device."""

import pytest

import programs


class Button:
    """The state of a footswitch after an update of its debouncer. The pins are pulled up."""

    value_when_pressed = False

    def __init__(self, held=False):
        self.value = not held
        self.long_press = False
        self.released = False


class Device:
    leds = False
    bypass = False

    def __init__(self, held=False):
        self.left_button = Button(held)
        self.right_button = Button(held)

    def update(self):
        pass

    def step(self, held=None, long_press=False, released=False):
        for button in (self.left_button, self.right_button):
            if held is not None:
                button.value = not held
            button.long_press = long_press
            button.released = released


@pytest.fixture
def switches(monkeypatch):
    """Starts a program and counts how often it asks for the next one."""
    calls = []
    monkeypatch.setattr(programs, "load_next", lambda save=True: calls.append(save))
    monkeypatch.setattr(programs, "_first_update", False)
    monkeypatch.setattr(programs, "_armed", False, raising=False)
    monkeypatch.setattr(programs, "_left_long_press", False)
    monkeypatch.setattr(programs, "_right_long_press", False)
    return calls


def test_long_press_of_both_footswitches_switches(switches):
    device = Device()
    programs.update(device)
    device.step(held=True)
    programs.update(device)
    assert switches == []
    device.step(long_press=True)
    programs.update(device)
    assert switches == [True]


def test_long_press_of_one_footswitch_does_not_switch(switches):
    device = Device()
    programs.update(device)
    device.left_button.value = False
    device.left_button.long_press = True
    programs.update(device)
    assert switches == []


def test_footswitches_held_from_the_switch_do_not_switch_again(switches):
    # The debouncer reports a long press of a button that was held when it was created
    device = Device(held=True)
    programs.update(device)
    device.step(long_press=True)
    programs.update(device)
    device.step()
    for _ in range(10):
        programs.update(device)
    assert switches == []

    # Letting go and holding both again switches
    device.step(held=False, released=True)
    programs.update(device)
    device.step(held=True)
    programs.update(device)
    device.step(long_press=True)
    programs.update(device)
    assert switches == [True]
