# SPDX-FileCopyrightText: Copyright (c) 2026 Cooper Dalrymple
#
# SPDX-License-Identifier: GPLv3

import microcontroller
import os
import supervisor
import sys
import time

import settings
from uchameleon import uChameleon

KEY = "PROGRAM"
DIR = "/programs"

_programs = None

def _save(value: str) -> None:
    try:
        settings.save({KEY: value})
    except (OSError, RuntimeError):
        pass  # the program still loads, it just isn't remembered after a restart

def _valid(filename: str) -> bool:
    if type(filename) is not str or not filename or filename.startswith(".") or filename.startswith("_") or not filename.endswith(".py"):
        return False
    if _programs is not None and filename not in _programs:
        return False
    return True

def get_all() -> tuple:
    global _programs
    if _programs is None:
        _programs = tuple(sorted(list(filter(lambda x: _valid(x), os.listdir(DIR)))))
    return _programs

def get_default() -> str|None:
    programs = get_all()
    return programs[0] if programs else None

def get_current() -> str|None:
    program = os.getenv(KEY)
    return program if _valid(program) else get_default()

def get_next() -> str|None:
    program = get_current()
    if program is None:
        return None
    programs = get_all()
    return programs[(programs.index(program) + 1) % len(programs)]

def load(program: str|None = None, save: bool = True) -> None:
    if program is None:
        program = get_current()
    if not _valid(program):
        raise OSError("Invalid program")
        
    if save:
        _save(program)

    supervisor.set_next_code_file(
        filename="/".join((DIR, program)),
        reload_on_success=False,
        reload_on_error=False,
        sticky_on_success=False,
        sticky_on_error=False,
        sticky_on_reload=False,
    )
    supervisor.reload()

def load_next(save: bool = True) -> None:
    load(get_next(), save)

_remote = None  # the remote control, or False if the pedal doesn't have one
def _update_remote(device: uChameleon) -> None:
    global _remote
    if _remote is False:
        return
    try:
        if _remote is None:
            import remote
            _remote = remote.start(device, sys.modules[__name__]) or False
        if _remote:
            _remote.update()
    except Exception:
        # Without wifi, or when it fails, the pedal still has to play
        _remote = False
        try:
            device.hold_leds(None)
        except Exception:
            pass

_first_update = True
_armed = False
_left_long_press = False
_right_long_press = False
def update(device: uChameleon) -> None:
    global _first_update, _armed, _left_long_press, _right_long_press

    if _first_update:
        _first_update = False
        # Two short blinks to indicate program is ready
        for i in range(2):
            device.leds = True
            time.sleep(0.2)
            device.leds = False
            time.sleep(0.2)

    # Before the footswitches are looked at, as the one that confirms the setup of the remote control
    # restarts the pedal and must not be taken for anything else
    _update_remote(device)

    if not _armed:
        # The footswitches are usually still held from the long press that loaded this program. A
        # button that is held when it is created reports a long press once it has been held for the
        # long press duration, which would load the next program again. Wait until both are let go.
        if any(button.value == button.value_when_pressed for button in (device.left_button, device.right_button)):
            return
        _armed = True

    if device.left_button.long_press:
        _left_long_press = True
    elif device.left_button.released:
        _left_long_press = False

    if device.right_button.long_press:
        _right_long_press = True
    elif device.right_button.released:
        _right_long_press = False

    if _left_long_press and _right_long_press:
        device.bypass = True
        device.update()
        
        try:
            load_next()
        except OSError:
            # Reset the device in safe mode unable to load program
            microcontroller.on_next_reset(microcontroller.RunMode.SAFE_MODE)
            microcontroller.reset()
    