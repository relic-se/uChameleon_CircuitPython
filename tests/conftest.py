# SPDX-FileCopyrightText: 2026 Cooper Dalrymple (@relic-se)
#
# SPDX-License-Identifier: GPLv3

"""Stand-ins for the CircuitPython modules that only exist on a device, so that the modules of this
repository can be imported on a computer."""

import os
import sys
import types

# Stand-ins for the modules that only exist on a device
for name, attributes in {
    "analogio": ("AnalogIn",),
    "audiobusio": ("I2SOut",),
    "audioi2sin": ("I2SIn",),
    "audiomixer": ("Mixer",),
    "board": (),
    "busio": ("I2C", "UART"),
    "digitalio": ("DigitalInOut", "Pull"),
    "microcontroller": ("cpu",),
    "pwmio": ("PWMOut",),
    "supervisor": (),
    "usb_audio": ("usb_microphone",),
    "usb_midi": (),
    "adafruit_debouncer": ("Button", "Debouncer"),
    "adafruit_midi": ("MIDI", "MIDIMessage"),
    "relic_tlv320aic3204": ("TLV320AIC3204", "INPUT_2", "INPUT_3", "IMPEDANCE_10K", "IMPEDANCE_20K", "IMPEDANCE_40K"),
}.items():
    module = types.ModuleType(name)
    for attribute in attributes:
        # Classes must be real types, since annotations like `I2C|None` are evaluated on import before
        # Python 3.14. Constants such as INPUT_2 have an underscore, class names such as I2C do not.
        is_class = attribute[0].isupper() and "_" not in attribute
        setattr(module, attribute, type(attribute, (), {}) if is_class else None)
    sys.modules[name] = module
sys.modules["board"].__getattr__ = lambda name: name  # any pin name
sys.modules["supervisor"].get_setting = lambda key, default=None: False  # no USB audio

# Appended, since code.py of the repository would hide the module of the same name that pytest uses
sys.path.append(os.path.join(os.path.dirname(__file__), ".."))
