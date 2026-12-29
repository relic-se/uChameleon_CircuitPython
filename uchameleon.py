# SPDX-FileCopyrightText: 2026 Cooper Dalrymple (@relic-se)
#
# SPDX-License-Identifier: GPLv3

from analogio import AnalogIn
from audiobusio import I2SOut
from audioi2sin import I2SIn
from audiomixer import Mixer
import board
from busio import I2C, UART
import math
import digitalio
import microcontroller
from pwmio import PWMOut
import supervisor
import time
from usb_audio import usb_microphone
import usb_midi

from adafruit_debouncer import Button, Debouncer
from adafruit_midi import MIDI, MIDIMessage
from relic_tlv320aic3204 import TLV320AIC3204, INPUT_2, INPUT_3, IMPEDANCE_10K, IMPEDANCE_20K, IMPEDANCE_40K

try:
    from typing import Optional, Tuple
except ImportError:
    pass

_MIN_WET_DB = -63.5  # minimum digital volume of the DAC
_MIN_DRY_DB = -30.1  # minimum analog volume of the input passthrough
_MUTE_DB = -99.9
_MAX_INPUT_GAIN = 47.5  # maximum analog gain of the input amplifier of the codec
_MIN_OUTPUT_GAIN = -6  # dB, range of the gain of the line output of the codec
_MAX_OUTPUT_GAIN = 29
_MIN_INPUT_VOLUME = -12  # dB, range of the digital volume of the ADC of the codec
_MAX_INPUT_VOLUME = 20
_IMPEDANCES = {10: IMPEDANCE_10K, 20: IMPEDANCE_20K, 40: IMPEDANCE_40K}  # kΩ, of the inputs of the codec

def _gain_to_db(gain: float, minimum: float) -> float:
    """Convert a linear gain to decibels. Anything below the minimum is muted."""
    if gain <= 0.0:
        return _MUTE_DB
    db = 20.0 * math.log(gain, 10)
    return db if db >= minimum else _MUTE_DB

_PIN_UART_TX = board.GP0
_PIN_UART_RX = board.GP1

_PIN_STEMMA_SDA = board.GP2
_PIN_STEMMA_SCL = board.GP3

_PIN_RST = board.GP4
_PIN_MCLK = board.GP5
_PIN_BCLK = board.GP6
_PIN_WCLK = board.GP7
_PIN_DOUT = board.GP8
_PIN_DIN = board.GP9

_PIN_BYPASS = board.GP10

_PIN_BTN0 = board.GP12
_PIN_BTN1 = board.GP13

_PIN_SW0 = board.GP14
_PIN_SW1 = board.GP15

_PIN_LED0 = board.GP16
_PIN_LED1 = board.GP17

_PIN_SDA = board.GP20
_PIN_SCL = board.GP21

_PIN_ADC_MUX = board.GP22
_PIN_ADC0 = board.GP26
_PIN_ADC1 = board.GP27
_PIN_ADC2 = board.GP28

# The system clock is chosen so that the I2S bus and the main clock of the codec are both exact
# integer divisions of it at a sample rate of 44.1 kHz (12 MHz * 127 / 5):
#   Frame rate = 304.8 MHz / (36 * 192 PIO cycles per frame) = 44097.2 Hz
#   MCLK       = 304.8 MHz / 27                              = 11.2889 MHz = 256 * frame rate
_CPU_FREQUENCY = 304_800_000
_SYNC_SAMPLE_RATE = 44100
_MCLK_DIVIDER = 27
_MCLK_MULTIPLIER = 256

class uChameleon:

    def __init__(
        self,
        sample_rate: int|None = None,
        mono: bool|None = None,
        input_gain: float|None = None,
        output_gain: float|None = None,
        input_impedance: int|None = None,
        mix: float = 0.0,
        level: float = 1.0,
        bypass: bool = True,
        pot_count: int = 3,
    ) -> None:
        self._sample_rate = sample_rate if sample_rate is not None else int(supervisor.get_setting("SAMPLE_RATE", 44100))
        self._mono = mono if mono is not None else bool(supervisor.get_setting("MONO", True))
        self._pot_count = pot_count

        # Overclock before any clock dependent peripherals are created
        try:
            microcontroller.cpu.frequency = _CPU_FREQUENCY
        except (ValueError, NotImplementedError):
            pass

        # Setup MIDI
        self._uart = UART(
            rx=_PIN_UART_RX,
            tx=_PIN_UART_TX,
            baudrate=31250,
            timeout=0.001,
        )
        self._midi_uart = MIDI(
            midi_in=self._uart,
            midi_out=self._uart,
        )
        self._midi_usb = (
            MIDI(
                midi_in=usb_midi.ports[0],
                midi_out=usb_midi.ports[1],
            )
            if len(usb_midi.ports) >= 2
            else None
        )

        # Setup STEMMA QT
        try:
            self._stemma = I2C(_PIN_STEMMA_SCL, _PIN_STEMMA_SDA)
        except RuntimeError:
            self._stemma = None

        # Setup Controls
        self._leds_held = False
        self._leds = tuple([
            PWMOut(
                pin,
                duty_cycle=0,
                frequency=44100*2,
            ) for pin in (_PIN_LED0, _PIN_LED1)
        ])

        _pin_btn0 = digitalio.DigitalInOut(_PIN_BTN0)
        _pin_btn0.switch_to_input(pull=digitalio.Pull.UP)
        self._left_button = Button(_pin_btn0)

        _pin_btn1 = digitalio.DigitalInOut(_PIN_BTN1)
        _pin_btn1.switch_to_input(pull=digitalio.Pull.UP)
        self._right_button = Button(_pin_btn1)

        _pin_sw0 = digitalio.DigitalInOut(_PIN_SW0)
        _pin_sw0.switch_to_input(pull=digitalio.Pull.UP)
        self._left_switch = Debouncer(_pin_sw0)

        _pin_sw1 = digitalio.DigitalInOut(_PIN_SW1)
        _pin_sw1.switch_to_input(pull=digitalio.Pull.UP)
        self._right_switch = Debouncer(_pin_sw1)

        self._pin_adc_mux = digitalio.DigitalInOut(_PIN_ADC_MUX)
        self._pin_adc_mux.switch_to_output()

        self._adcs = tuple([
            AnalogIn(pin) for pin in (_PIN_ADC0, _PIN_ADC1, _PIN_ADC2)
        ])
        
        # Configure I2S Bus (the clocks must be running before the codec is configured)
        self._audio_in = I2SIn(
            bit_clock=_PIN_BCLK,
            word_select=_PIN_WCLK,
            data=_PIN_DIN,
            sample_rate=self._sample_rate,
            bit_depth=16,
            samples_signed=True,
            mono=self._mono,
        )

        if (
            self._sample_rate == _SYNC_SAMPLE_RATE
            and microcontroller.cpu.frequency == _CPU_FREQUENCY
        ):
            # Drive the codec directly from a main clock that is an exact multiple of the frame
            # rate of the I2S bus, which avoids the jitter of the codec's PLL.
            self._pin_mclk = None
            self._codec = TLV320AIC3204(
                i2c=I2C(_PIN_SCL, _PIN_SDA, frequency=400_000),
                mclk=_PIN_MCLK,
                rst=_PIN_RST,
                sample_rate=self._sample_rate,
                mclk_frequency=_CPU_FREQUENCY // _MCLK_DIVIDER,
                mclk_multiplier=_MCLK_MULTIPLIER,
            )
        else:
            # Hold the unused main clock input of the codec low
            self._pin_mclk = digitalio.DigitalInOut(_PIN_MCLK)
            self._pin_mclk.switch_to_output(False)

            # Without a main clock, the codec generates its clocks from BCLK which keeps it
            # synchronized with the I2S bus.
            self._codec = TLV320AIC3204(
                i2c=I2C(_PIN_SCL, _PIN_SDA, frequency=400_000),
                rst=_PIN_RST,
                sample_rate=self._sample_rate,
            )

        if not self.usb_connected:
            self._audio_out = I2SOut(
                bit_clock=_PIN_BCLK,
                word_select=_PIN_WCLK,
                data=_PIN_DOUT,
                external_clock=True,
            )

        else:
            # USB Output Mixer
            self._usb_mixer = Mixer(
                voice_count=1,
                **self.audiosample_args,
            )
            self._sample = None

        # Connect IN1L to Left MICPGA
        input_gain = input_gain if input_gain is not None else float(supervisor.get_setting("INPUT_GAIN", 0.0))  # dB
        self._input_impedance = None
        self.input_impedance = input_impedance if input_impedance is not None else supervisor.get_setting("INPUT_IMPEDANCE", 40)  # kΩ
        # The input_gain property is relative to this
        self._base_input_gain = min(max(input_gain, 0.0), _MAX_INPUT_GAIN)
        self._input_gain = None
        self.input_gain = 0.0

        # Setup DAC Output
        self._codec.left_dac_enabled = True
        self._codec.left_dac_to_left_line_output = True
        if not self._mono:
            self._codec.right_dac_enabled = True
            self._codec.right_dac_to_right_line_output = True

        # Setup ADC Input
        self._codec.left_adc_volume = 0.0  # dB
        self._codec.left_adc_enabled = True
        self._codec.left_adc_muted = False
        if not self._mono:
            self._codec.right_adc_volume = 0.0  # dB
            self._codec.right_adc_enabled = True
            self._codec.right_adc_muted = False

        # Setup Passthrough Input Mixer
        self._codec.left_input_passthrough_enabled = True
        self._codec.left_input_to_left_line_output = True
        if not self._mono:
            self._codec.right_input_passthrough_enabled = True
            self._codec.right_input_to_right_line_output = True

        # Line Output
        output_gain = output_gain if output_gain is not None else int(supervisor.get_setting("OUTPUT_GAIN", 0))  # dB
        self._codec.left_line_output_enabled = True
        if not self._mono:
            self._codec.right_line_output_enabled = True
        self._output_gain = None
        self.output_gain = output_gain
        self._muted = False
        self._codec.left_line_output_muted = False
        if not self._mono:
            self._codec.right_line_output_muted = False

        # True Bypass
        self._pin_bypass = digitalio.DigitalInOut(_PIN_BYPASS)
        self._pin_bypass.switch_to_output()
        if self.usb_connected:
            self._pin_bypass.value = True  # Always on if using USB audio

        # Codec Filters
        self._input_filter = None
        self._output_filter = None
        self._usb_filter = None
        self._input_volume = 0.0
        self._loopback = False

        # Control Parameters
        self._bypass = bypass
        self._bypass_changed = True
        self._mix = mix
        self._level = level
        self._wet_step = None
        self._dry_step = None
        self._needs_update = True
        self._update_codec()

        # Prepare initial state
        self.update()

    def _update_codec(self) -> None:
        if not self._needs_update:
            return
        self._needs_update = False

        # Wet and dry gain share the same crossfade and level law so that the balance between the
        # two is independent of the level
        level = 0.0 if self._level <= 0.01 else self._level
        wet = 0.0 if self._bypass or self._mix <= 0.01 else min(self._mix * 2.0, 1.0) * level
        dry = 1.0 if self._bypass else (
            0.0 if self._mix >= 0.99 else min(2.0 - self._mix * 2.0, 1.0) * level
        )
        wet_db = _gain_to_db(wet, _MIN_WET_DB)
        dry_db = _gain_to_db(dry, _MIN_DRY_DB)

        # Only write to the codec when a volume moves by at least half a decibel
        wet_step = round(wet_db * 2)
        if wet_step != self._wet_step:
            self._wet_step = wet_step
            dac_muted = wet_db < _MIN_WET_DB
            # Set the volume before unmuting so that the DAC never plays at a stale volume
            if not dac_muted:
                self._codec.left_dac_volume = wet_db
            self._codec.left_dac_muted = dac_muted
            if not self._mono:
                if not dac_muted:
                    self._codec.right_dac_volume = wet_db
                self._codec.right_dac_muted = dac_muted

        dry_step = round(dry_db * 2)
        if dry_step != self._dry_step:
            self._dry_step = dry_step
            self._codec.left_input_passthrough_volume = dry_db
            if not self._mono:
                self._codec.right_input_passthrough_volume = dry_db

        if self.usb_connected:
            self._usb_mixer.voice[0].level = self._level
            if self._bypass_changed:
                self._bypass_changed = False
                # The input is heard as it is while bypassed, without the filter of the ADC
                self._apply_input()
                self._usb_mixer.stop_voice()
                usb_microphone.stop()
                usb_microphone.play(self._audio_in if self._bypass else self._usb_mixer)
                if not self._bypass and self._sample is not None:
                    self._usb_mixer.play(
                        self._sample if self._usb_filter is None
                        else self._usb_filter.play(self._sample)
                    )
        else:
            self._pin_bypass.value = not self._bypass
            self._bypass_changed = False

    @property
    def usb_connected(self) -> bool:
        if not supervisor.get_setting("USB_AUDIO", True):
            return False
        if hasattr(self, "_usb_mixer") and self._usb_mixer is None:
            return False
        return supervisor.runtime.usb_connected and usb_microphone is not None

    @property
    def stemma(self) -> I2C|None:
        return self._stemma

    def get_midi_messages(self) -> Tuple[Optional[MIDIMessage]]:
        msgs = []
        while (
            msg := (self._midi_usb.receive() if self._midi_usb is not None else None)
            or self._midi_uart.receive()
        ):
            msgs.append(msg)
        return tuple(msgs)

    def send_midi_message(self, message: MIDIMessage) -> None:
        if self._midi_usb is not None:
            self._midi_usb.send(message)
        self._midi_uart.send(message)

    @property
    def leds(self) -> tuple:
        return tuple([
            led.duty_cycle / (2 ** 16 - 1) for led in self._leds
        ])

    @leds.setter
    def leds(self, value: bool|int|float|tuple) -> None:
        if self._leds_held:
            return
        if type(value) in {bool, int}:
            value = float(value)
        if type(value) is float:
            value = (value,)
        value = tuple([int((2 ** 16 - 1) * min(max(x, 0.0), 1.0)) for x in value])
        if len(value) > 0:
            for i, led in enumerate(self._leds):
                led.duty_cycle = value[i % len(value)]

    def hold_leds(self, value: bool|int|float|tuple|None) -> None:
        """Sets the LEDs and keeps the program from changing them, which is how the pedal asks
        something of the player. None gives the LEDs back to the program."""
        self._leds_held = False
        if value is not None:
            self.leds = value
            self._leds_held = True

    @property
    def left_button(self) -> Button:
        return self._left_button
    
    @property
    def right_button(self) -> Button:
        return self._right_button

    @property
    def left_switch(self) -> Debouncer:
        return self._left_switch

    @property
    def right_switch(self) -> Debouncer:
        return self._right_switch

    @property
    def pots(self) -> tuple:
        values = []
        for i in range(self._pot_count):
            if i == 3:
                self._pin_adc_mux.value = True  # switch to next bank
                time.sleep(0.001)
            values.append(self._adcs[i].value / (2 ** 16 - 1))
        self._pin_adc_mux.value = False  # prepare for next read
        return tuple(values)

    @property
    def input_gain(self) -> float:
        """The analog gain of the input in dB, relative to the INPUT_GAIN setting: 0.0 is the gain
        that the setting gives the codec. The codec has a gain of 0.0 to 47.5 dB in steps of 0.5 dB,
        and a value outside of that is limited to it, which this then returns.

        Gain before the ADC adds less noise than the same gain applied digitally afterwards, but
        leaves less headroom before the ADC clips."""
        return self._input_gain

    @input_gain.setter
    def input_gain(self, value: float) -> None:
        gain = round(min(max(self._base_input_gain + value, 0.0), _MAX_INPUT_GAIN) * 2) / 2
        value = gain - self._base_input_gain
        if value != self._input_gain:
            self._input_gain = value
            self._codec.left_input_gain = gain  # dB
            if not self._mono:
                self._codec.right_input_gain = gain  # dB

    @property
    def base_input_gain(self) -> float:
        """The INPUT_GAIN setting in dB, which input_gain is relative to. Changing it applies the
        new gain at once, keeping the relative gain that a program has set."""
        return self._base_input_gain

    @base_input_gain.setter
    def base_input_gain(self, value: float) -> None:
        relative = self._input_gain
        self._base_input_gain = min(max(float(value), 0.0), _MAX_INPUT_GAIN)
        self._input_gain = None  # apply it even if the relative gain is the same
        self.input_gain = relative

    @property
    def input_impedance(self) -> int:
        """The resistance in kΩ between the input jack and the input amplifier of the codec, which is
        the INPUT_IMPEDANCE setting until it is changed: 10, 20 or 40. A lower resistance gives more
        gain (about 6 dB for each halving), a higher one loads the source less. Any other value
        is taken as 40."""
        return self._input_impedance

    @input_impedance.setter
    def input_impedance(self, value: int) -> None:
        if value not in _IMPEDANCES:
            value = 40
        if value != self._input_impedance:
            self._input_impedance = value
            self._codec.connect_left_input(INPUT_2, _IMPEDANCES[value], balanced=True)
            if not self._mono:
                self._codec.connect_right_input(INPUT_3, _IMPEDANCES[value], balanced=True)

    @property
    def output_gain(self) -> int:
        """The gain of the line output in dB, which is the OUTPUT_GAIN setting until it is changed.
        The codec has a gain of -6 to 29 dB in steps of 1 dB, and a value outside of that is limited
        to it, which this then returns."""
        return self._output_gain

    @output_gain.setter
    def output_gain(self, value: int) -> None:
        value = min(max(round(value), _MIN_OUTPUT_GAIN), _MAX_OUTPUT_GAIN)
        if value != self._output_gain:
            self._output_gain = value
            self._codec.left_line_output_gain = value  # dB
            if not self._mono:
                self._codec.right_line_output_gain = value  # dB

    @property
    def muted(self) -> bool:
        """Whether the line output is silent. The remote control does this while the flash is written,
        which holds up the program for a moment, so that the audio doesn't stutter. It doesn't change
        the audio that is sent over USB."""
        return self._muted

    @muted.setter
    def muted(self, value: bool) -> None:
        value = bool(value)
        if value != self._muted:
            self._muted = value
            self._codec.left_line_output_muted = value
            if not self._mono:
                self._codec.right_line_output_muted = value

    def _apply_input(self) -> None:
        # Over USB the input itself is heard while bypassed, which the relay does on analog
        bypassed = self._bypass and self.usb_connected
        self._codec.adc_filter = None if bypassed else self._input_filter
        self._codec.adc_volume = 0.0 if bypassed else self._input_volume

    @property
    def input_filter(self):
        """The filters of the ADC of the codec: a `synthio.Biquad`, a list or tuple of up to 5 of
        them, or None. They are applied by the codec before the audio reaches `audio_in`, at no
        cost to the processor, and are heard on both the output and USB audio, but not in the dry
        signal of `mix`, which is analog. Changes to the frequency, Q or A of a filter are applied
        by `update()`."""
        return self._input_filter

    @input_filter.setter
    def input_filter(self, value) -> None:
        self._input_filter = value
        self._apply_input()

    @property
    def input_volume(self) -> float:
        """The digital gain in dB that the codec applies after `input_filter`, from -12 to 20 in
        steps of 0.5 dB. A value outside of that is limited to it, which this then returns. Unlike
        `input_gain` it is applied after the ADC, so it clips at full scale rather than at the
        input, and raises the noise of the ADC with the signal."""
        return self._input_volume

    @input_volume.setter
    def input_volume(self, value: float) -> None:
        value = round(min(max(value, _MIN_INPUT_VOLUME), _MAX_INPUT_VOLUME) * 2) / 2
        if value != self._input_volume:
            self._input_volume = value
            self._apply_input()

    @property
    def output_filter(self):
        """The filters of the DAC of the codec: a `synthio.Biquad`, a list or tuple of them, or
        None. They are applied by the codec to what is played, after `level` and not to the dry
        signal of `mix`. The codec has 3 of them at a sample rate of 44100 and 6 otherwise.

        USB audio doesn't pass through the DAC, so with USB connected the same filters are applied
        by the processor instead."""
        return self._output_filter

    @output_filter.setter
    def output_filter(self, value) -> None:
        self._output_filter = value
        if not self.usb_connected:
            self._codec.dac_filter = value
        elif self._usb_filter is not None:
            self._usb_filter.filter = value
        elif value is not None:
            from audiofilters import Filter
            self._usb_filter = Filter(filter=value, **self.audiosample_args)
            # Play through it from now on
            self._bypass_changed = True
            self._needs_update = True

    @property
    def loopback(self) -> bool:
        """Whether the codec plays its own input: the ADC feeds the DAC within the codec, after
        `input_filter` and `input_volume` and before `output_filter`, and nothing passes through
        the processor. This is all that a program needs if the codec does its processing, in place
        of `play()`. What is given to `play()` is not heard on the output while this is on."""
        return self._loopback

    @loopback.setter
    def loopback(self, value: bool) -> None:
        value = bool(value)
        if value != self._loopback:
            self._loopback = value
            self._codec.adc_loopback = value
            if self.usb_connected:
                self._sample = self._audio_in if value else None
                self._bypass_changed = True
                self._needs_update = True

    @property
    def codec(self) -> TLV320AIC3204:
        return self._codec

    @property
    def audio_in(self) -> I2SIn:
        return self._audio_in

    def play(self, sample) -> None:
        if not self.usb_connected:
            self._audio_out.play(sample)
        else:
            self._sample = sample
            self._needs_update = True

    @property
    def sample_rate(self) -> int:
        return self._sample_rate

    @property
    def max_frequency(self) -> float:
        """The highest frequency in hz of a filter, which is just under half of the sample rate. The
        codec doesn't take a filter above that."""
        return self._sample_rate * 0.45

    @property
    def bits_per_sample(self) -> int:
        return self._audio_in.bits_per_sample

    @property
    def samples_signed(self) -> bool:
        return self._audio_in.samples_signed

    @property
    def channel_count(self) -> int:
        return self._audio_in.channel_count

    @property
    def audiosample_args(self) -> dict:
        return {
            "sample_rate": self.sample_rate,
            "bits_per_sample": self.bits_per_sample,
            "samples_signed": self.samples_signed,
            "channel_count": self.channel_count,
        }

    @property
    def bypass(self) -> bool:
        return self._bypass

    @bypass.setter
    def bypass(self, value: bool) -> None:
        if value is not self._bypass:
            self._bypass = value
            self._bypass_changed = True
            self._needs_update = True

    @property
    def mix(self) -> float:
        return self._mix

    @mix.setter
    def mix(self, value: float) -> None:
        value = min(max(value, 0.0), 1.0)
        if value != self._mix:
            self._mix = value
            self._needs_update = True

    @property
    def level(self) -> float:
        return self._level
    
    @level.setter
    def level(self, value: float) -> None:
        value = min(max(value, 0.0), 1.0)
        if value != self._level:
            self._level = value
            self._needs_update = True

    def update(self) -> None:
        self._update_codec()

        # Applies changes to the frequency, Q and A of the filters. Nothing is written to the codec
        # if they are the same.
        self._codec.update()

        for debouncer in (self._left_button, self._right_button, self._left_switch, self._right_switch):
            debouncer.update()
