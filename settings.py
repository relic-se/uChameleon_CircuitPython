# SPDX-FileCopyrightText: Copyright (c) 2026 Cooper Dalrymple (@relic-se)
#
# SPDX-License-Identifier: GPLv3

"""The settings of the pedal in settings.toml: what values each one accepts, and how to write them
back to the file. Used by the remote control (remote.py) and the footswitch program switch
(programs/__init__.py)."""

import supervisor

try:
    from typing import Any
except ImportError:
    pass

PATH = "/settings.toml"

# How a change of a setting is applied: "live" is heard at once, "program" loads the program, and
# "restart" needs the pedal to boot again (boot.py configures USB audio from these).
SCHEMA = {
    "PROGRAM": {"type": "choice", "apply": "program"},
    "INPUT_GAIN": {"type": "float", "min": 0.0, "max": 47.5, "step": 0.5, "default": 0.0, "apply": "live"},
    "OUTPUT_GAIN": {"type": "int", "min": -6, "max": 29, "step": 1, "default": 0, "apply": "live"},
    "INPUT_IMPEDANCE": {"type": "choice", "choices": (10, 20, 40), "default": 40, "apply": "live"},  # kΩ
    "SAMPLE_RATE": {
        "type": "choice",
        "choices": (8000, 11025, 16000, 22050, 32000, 44100, 48000),
        "default": 44100,
        "apply": "restart",
    },
    "MONO": {"type": "bool", "default": True, "apply": "restart"},
    "USB_AUDIO": {"type": "bool", "default": True, "apply": "restart"},
}


def get(key: str, default: Any = None) -> Any:
    """The value of a key of settings.toml, which is read from the file every time."""
    spec = SCHEMA.get(key)
    if spec is not None and default is None:
        default = spec.get("default")
    return supervisor.get_setting(key, default)


def validate(key: str, value: Any, programs: tuple|list|None = None) -> Any:
    """Returns the value in the form that is stored for the key, or raises ValueError with a message
    that can be shown to the user. The programs are the ones that can be chosen."""
    spec = SCHEMA.get(key)
    if spec is None:
        raise ValueError("Unknown setting {}".format(key))
    kind = spec["type"]

    if kind == "bool":
        if type(value) is not bool:
            raise ValueError("{} must be on or off".format(key))
        return value

    if kind == "choice":
        choices = programs if key == "PROGRAM" else spec["choices"]
        if choices is not None and value not in choices:
            raise ValueError("{} isn't one of the choices".format(key))
        if key == "PROGRAM" and type(value) is not str:
            raise ValueError("{} must be a program".format(key))
        if choices is not None and type(value) is not str:
            if type(value) is bool:
                raise ValueError("{} isn't one of the choices".format(key))
            value = choices[list(choices).index(value)]  # 40.0 is stored as 40
        return value

    if type(value) not in (int, float):  # also rejects bool
        raise ValueError("{} must be a number".format(key))
    if value < spec["min"] or value > spec["max"]:
        raise ValueError("{} must be {} to {}".format(key, spec["min"], spec["max"]))
    value = round(value / spec["step"]) * spec["step"]
    return int(value) if kind == "int" else float(value)


def describe(programs: tuple|list|None = None) -> dict:
    """The schema in a form that can be sent as JSON."""
    result = {}
    for key, spec in SCHEMA.items():
        entry = {name: (list(field) if type(field) is tuple else field) for name, field in spec.items()}
        if key == "PROGRAM":
            entry["choices"] = list(programs or ())
        result[key] = entry
    return result


def save(values: dict, path: str = PATH) -> None:
    """Writes the values to settings.toml, where None removes a key. Raises OSError if the file can't
    be written, which is when the computer has the drive open for writing over USB. The file is
    written again as a whole, so the comments in it are lost."""
    try:
        import toml
    except ImportError:
        raise OSError("The toml library isn't installed")

    with open(path, "r") as f:
        data = toml.load(f)
    for key, value in values.items():
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value

    try:
        import storage
    except ImportError:
        storage = None

    remounted = False
    if storage is not None:
        try:
            storage.remount("/", readonly=False)
            remounted = True
        except RuntimeError:
            pass  # already writable, or the computer has the drive

    try:
        with open(path, "w") as f:
            toml.dump(data, f)
    finally:
        if remounted:
            try:
                storage.remount("/", readonly=True)
            except RuntimeError:
                pass
