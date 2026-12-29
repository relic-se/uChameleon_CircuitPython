# SPDX-FileCopyrightText: Copyright (c) 2026 Cooper Dalrymple
#
# SPDX-License-Identifier: GPLv3

import digitalio
import microcontroller
import storage
import supervisor
import time
import usb_audio
import usb_cdc
import usb_hid
import usb_midi

from uchameleon import _PIN_BTN0, _PIN_BTN1, _PIN_LED0

# Initialize led indicator
pin_led0 = digitalio.DigitalInOut(_PIN_LED0)
pin_led0.switch_to_output()

# Initialize button inputs
pin_btn0 = digitalio.DigitalInOut(_PIN_BTN0)
pin_btn0.switch_to_input(pull=digitalio.Pull.UP)

pin_btn1 = digitalio.DigitalInOut(_PIN_BTN1)
pin_btn1.switch_to_input(pull=digitalio.Pull.UP)

# Reset to bootloader mode if right button is pressed
if not pin_btn1.value:
    microcontroller.on_next_reset(microcontroller.RunMode.UF2)
    microcontroller.reset()

# Put a downloaded update in place, or take one back that doesn't start. This has to be done before the
# drive is mounted for the computer, and can't stop the boot.
try:
    import updater
    updater.boot()
except Exception:
    pass

# Rename device
supervisor.set_usb_identification(
    manufacturer="relic-se",
    product="uChameleon",
)

# Mount drive, allow USB file access if left button is pressed
if pin_btn0.value:
    storage.disable_usb_drive()
storage.remount(
    "/",
    readonly=pin_btn0.value,
    disable_concurrent_write_protection=not pin_btn0.value,
)

# Disable unused usb features
usb_hid.disable()
usb_cdc.enable(console=True, data=False)

# Setup MIDI
usb_midi.enable()
usb_midi.set_names(
    streaming_interface_name="uChameleon MIDI",
    audio_control_interface_name="uChameleon Audio",
    in_jack_name="uChameleon",
    out_jack_name="uChameleon",
)

# Setup Audio
if supervisor.get_setting("USB_AUDIO", True):
    # Only CircuitPython 10.0.1 and later can name the audio device. Names over 31 characters can keep
    # Windows from recognizing it.
    if hasattr(usb_audio, "set_names"):
        usb_audio.set_names(
            microphone_name="uChameleon Audio",
            speaker_name="uChameleon Audio",
            headset_name="uChameleon Audio",
        )
    usb_audio.enable(
        sample_rate=int(supervisor.get_setting("SAMPLE_RATE", 44100)),
        channel_count=1 if supervisor.get_setting("MONO", True) else 2,
        microphone=True,
        speaker=False,
    )

# Long blink on led to indicated we're done with boot
pin_led0.value = True
time.sleep(0.5)
pin_led0.value = False

# Deinitialize pins
for pin in (pin_led0, pin_btn0, pin_btn1):
    pin.deinit()
