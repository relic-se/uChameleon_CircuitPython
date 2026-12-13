# SPDX-FileCopyrightText: Copyright (c) 2026 Cooper Dalrymple
#
# SPDX-License-Identifier: GPLv3

import microcontroller
import os
import supervisor
import sys
import time

import settings
import updater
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

# The labels of a program are in the docstring at the top of its file. They are read from the text,
# without importing the program, and only as far as the end of the docstring.
INFO_LINES = 40  # most lines read from a file
INFO_TEXT = 40  # most characters of a title, a description or a label
INFO_KEYS = {
    # the key of a line in the docstring: (name in the info, most values, a number)
    "knobs": ("knobs", 3, False),
    "left switch": ("left_switch", 3, False),
    "right switch": ("right_switch", 3, False),
    "modes": ("modes", 4, False),
    "footswitches": ("footswitches", 2, False),
    "knob steps": ("knob_steps", 1, True),
}
_info = {}

def parse_info(lines) -> dict:
    """Reads the title, the description and the labels from the lines of a program. A line of the
    docstring is "key: value, value", after a title line and a description paragraph. Whatever
    can't be read is left out, and a file without a docstring gives an empty dict."""
    quotes = '"' * 3
    i = 0
    while i < len(lines) and (lines[i].strip() == "" or lines[i].startswith("#")):
        i += 1
    if i >= len(lines) or not lines[i].startswith(quotes):
        return {}

    # Everything up to the closing quotes
    body = []
    for line in lines[i:]:
        if len(body) == 0:
            line = line[len(quotes):]
        end = line.find(quotes)
        body.append(line if end < 0 else line[:end])
        if end >= 0:
            break
    else:
        return {}  # not closed within the lines that were read

    info = {}
    title = body[0].strip()[:INFO_TEXT]
    if title:
        info["title"] = title
    j = 1
    while j < len(body) and body[j].strip() == "":
        j += 1
    description = []
    while j < len(body) and body[j].strip() != "":
        description.append(body[j].strip())
        j += 1
    if description:
        info["description"] = " ".join(description)[:INFO_TEXT * 4]
    for line in body[j:]:
        key, colon, value = line.partition(":")
        key = key.strip().lower()
        if not colon or key not in INFO_KEYS:
            continue
        name, count, number = INFO_KEYS[key]
        values = [x.strip()[:INFO_TEXT] for x in value.split(",") if x.strip()][:count]
        if not values:
            continue
        if number:
            try:
                info[name] = int(values[0])
            except ValueError:
                pass
        else:
            info[name] = values
    return info

def get_info(filename: str) -> dict:
    """The info of a program (see parse_info). It is read once from the file."""
    if filename not in _info:
        info = {}
        if _valid(filename):
            try:
                lines = []
                with open("/".join((DIR, filename)), "r") as f:
                    while len(lines) < INFO_LINES:
                        line = f.readline()
                        if not line:
                            break
                        lines.append(line.rstrip("\r\n"))
                info = parse_info(lines)
            except (OSError, ValueError):
                pass  # an unreadable program is listed without labels
        _info[filename] = info
    return _info[filename]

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
        reload_on_error=updater.on_trial(),  # code.py then sees the error and takes the update back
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

_trial_check = None  # when the files of an update are kept, if they are on trial
def _update_trial() -> None:
    """Keeps the files of an update once the pedal has run well for a while, which frees the backup."""
    global _trial_check
    now = time.monotonic()
    if _trial_check is None:
        _trial_check = now + updater.HEALTHY
    elif _trial_check is not False and now >= _trial_check:
        try:
            _trial_check = False if not updater.on_trial() or updater.confirm() else now + updater.HEALTHY
        except Exception:
            _trial_check = now + updater.HEALTHY  # the drive is in use, try again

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
    _update_trial()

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
    