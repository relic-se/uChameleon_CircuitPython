# SPDX-FileCopyrightText: 2026 Cooper Dalrymple (@relic-se)
#
# SPDX-License-Identifier: GPLv3

# Device side of the hardware-in-the-loop check of the sampler program. This file is sent to the REPL
# by run.py after SAMPLER_SOURCE, which is the part of programs/sampler.py that loads the samples,
# and CAPTURE_SAMPLES, the length of each recording.
# A note of each sample is held through the output and recorded through the input (the output jack
# must be patched to the input jack). The dry passthrough of the codec is muted at a mix of 1, so
# the patch cable does not close a loop.

import array
import binascii
import gc
import json
import time

import board
import digitalio
import synthio

import uchameleon

uchameleon.uChameleon.usb_connected = property(lambda self: False)  # use the analog path

# The codec may not respond until it has been reset
_reset = digitalio.DigitalInOut(board.GP4)
_reset.switch_to_output(False)
time.sleep(0.01)
_reset.value = True
time.sleep(0.02)
_reset.deinit()

gc.collect()
_free = gc.mem_free()
_start = time.monotonic()
exec(SAMPLER_SOURCE)  # noqa: F821, defines SAMPLE_FILES and SAMPLES
_load_seconds = time.monotonic() - _start
gc.collect()
print(
    "HIL-LOAD "
    + json.dumps(
        {
            "seconds": _load_seconds,
            "bytes": _free - gc.mem_free(),
            "free": gc.mem_free(),
            "samples": [
                {
                    "name": name,
                    "root": sample.root,
                    "sample_rate": sample.sample_rate,
                    "loop_start": sample.loop_start,
                    "loop_end": sample.loop_end,
                }
                for name, sample in zip(SAMPLE_FILES, SAMPLES)  # noqa: F821
            ],
        }
    )
)

pedal = uchameleon.uChameleon(mix=1.0, level=1.0, bypass=False)
pedal.update()
synth = synthio.Synthesizer(sample_rate=pedal.sample_rate, channel_count=pedal.channel_count)
pedal._audio_out.play(synth)

# One recording for every note, as a large block of memory may not be found again later. It is
# made last, so that the program has the memory it has on the pedal while it starts.
gc.collect()
_recording = array.array("h", (0,)) * CAPTURE_SAMPLES  # noqa: F821


def measure(cfg):
    """Hold a note of a sample for cfg["held"] seconds, then record it while it is still held."""
    note = SAMPLES[cfg["index"]].note(cfg["frequency"])  # noqa: F821
    count = len(_recording)
    synth.press(note)
    time.sleep(cfg["held"])
    pedal.audio_in.record(_recording, count)
    synth.release(note)
    time.sleep(0.5)  # the release

    print("HIL-META " + json.dumps({"label": cfg["label"]}))
    print("HIL-DATA-BEGIN")
    view = memoryview(_recording)
    for start in range(0, count, 384):
        print(str(binascii.b2a_base64(view[start : start + 384]), "ascii"), end="")
    print("HIL-DATA-END")
    gc.collect()


def finish():
    pedal._audio_out.stop()
    pedal.bypass = True
    pedal.update()
