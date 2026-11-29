# SPDX-FileCopyrightText: 2026 Cooper Dalrymple (@relic-se)
#
# SPDX-License-Identifier: GPLv3

# Device side of the hardware-in-the-loop measurement of the reverb program. This file is sent to the
# REPL by run.py. A looped tone is played through the effects of programs/reverb.py instead of the
# input, fully wet, and the output is recorded through the ADC (the output jack must be patched to
# the input jack). The dry passthrough of the codec is muted, so the patch cable does not close a loop.

import array
import binascii
import gc
import json
import math
import time

import board
import digitalio
from audiocore import RawSample
from audiodelays import GranularPitchShift
from audiofreeverb import Freeverb
from synthio import Biquad, FilterMode

import uchameleon

uchameleon.uChameleon.usb_connected = property(lambda self: False)  # use the analog path

# The codec may not respond until it has been reset
_reset = digitalio.DigitalInOut(board.GP4)
_reset.switch_to_output(False)
time.sleep(0.01)
_reset.value = True
time.sleep(0.02)
_reset.deinit()

pedal = uchameleon.uChameleon(mix=1.0, level=1.0, bypass=False)
pedal.update()
_ARGS = pedal.audiosample_args


def _tone(cycles, length, amplitude):
    scale = amplitude * 32767
    return array.array(
        "h", [int(round(math.sin(2 * math.pi * cycles * i / length) * scale)) for i in range(length)]
    )


def measure(cfg):
    """Record a tone played through the effects that are named in cfg."""
    chain = [RawSample(_tone(cfg["cycles"], cfg["length"], cfg["amplitude"]), sample_rate=44100)]
    if cfg.get("pitch"):  # as in the program with the right switch off
        effect = GranularPitchShift(
            semitones=24.0, mix=0.0, grain_size=2048, density=8, spread=1.0, buffer_size=1024, **_ARGS
        )
        effect.play(chain[-1], loop=True)
        chain.append(effect)
    if cfg.get("reverb"):
        effect = Freeverb(
            roomsize=cfg["roomsize"],
            damp=cfg["damp"],
            mix=cfg["mix"],
            pre_filter=(
                (Biquad(FilterMode.LOW_PASS, 16000), Biquad(FilterMode.HIGH_PASS, 200))
                if cfg.get("pre")
                else None
            ),
            buffer_size=1024,
            **_ARGS,
        )
        effect.play(chain[-1], loop=True)
        chain.append(effect)
    pedal._audio_out.play(chain[-1], loop=True)
    time.sleep(cfg["settle"])

    count = cfg["capture_samples"]
    gc.collect()
    recording = array.array("h", (0,)) * count
    pedal.audio_in.record(recording, count)
    pedal._audio_out.stop()
    for effect in chain[1:]:
        effect.deinit()

    print("HIL-META " + json.dumps({"label": cfg["label"]}))
    print("HIL-DATA-BEGIN")
    view = memoryview(recording)
    for start in range(0, count, 384):
        print(str(binascii.b2a_base64(view[start : start + 384]), "ascii"), end="")
    print("HIL-DATA-END")
    del recording, chain
    gc.collect()


def finish():
    pedal.bypass = True
    pedal.update()
