# SPDX-FileCopyrightText: 2026 Cooper Dalrymple (@relic-se)
#
# SPDX-License-Identifier: GPLv3

import microcontroller
import supervisor

import programs

# A program of an update that is on trial stopped with an error: put the old files back
try:
    import updater
    if updater.on_trial() and supervisor.get_previous_traceback() and updater.rollback():
        microcontroller.reset()
except Exception:
    pass

# Initialize button input
if supervisor.runtime.usb_connected:
    import digitalio
    
    from uchameleon import _PIN_BTN0
    
    pin_btn0 = digitalio.DigitalInOut(_PIN_BTN0)
    pin_btn0.switch_to_input(pull=digitalio.Pull.UP)

if not supervisor.runtime.usb_connected or pin_btn0.value:  # don't load program if left button is pressed
    try:
        programs.load(save=False)
    except Exception as e:
        # A program that stopped with an error after an update: put the files of before back
        try:
            import updater
            rolled_back = updater.rollback()
        except Exception:
            rolled_back = False
        if rolled_back:
            microcontroller.reset()
        elif isinstance(e, OSError):
            # Reset the device in safe mode unable to load program
            microcontroller.on_next_reset(microcontroller.RunMode.SAFE_MODE)
            microcontroller.reset()
        else:
            raise
