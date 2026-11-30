# SPDX-FileCopyrightText: 2026 Cooper Dalrymple (@relic-se)
#
# SPDX-License-Identifier: GPLv3

import time

import audiotap
from audiomixer import Mixer


def _from_db(value: float) -> float:
    return 10 ** (value / 20)


class Gate:
    """A noise gate, which mutes audio while its level is below a threshold.

    The level is measured with :class:`audiotap.LevelReader` and the audio is muted by the level of
    a mixer voice, which :meth:`update` sets. Call it in every pass of the main loop.

    The level includes any DC offset of the audio, such as that of the ADC, which can be as loud
    as a quiet note. Gate audio that has passed through a high-pass filter.

    :param threshold: The rms level in dBFS above which the gate opens.
    :param hysteresis: How far in dB below the threshold the level must fall for the gate to
        close, so that it does not flutter around the threshold.
    :param hold: The time in seconds that the gate stays open after the level fell below the close
        threshold, so that it does not close between the cycles of a low note.
    :param attack: The time in seconds to open.
    :param release: The time in seconds to close.
    :param audiosample_args: The format of the audio, as given by
        :attr:`uchameleon.uChameleon.audiosample_args`.
    """

    def __init__(  # noqa: PLR0913
        self,
        threshold: float = -60.0,
        hysteresis: float = 6.0,
        hold: float = 0.05,
        attack: float = 0.005,
        release: float = 0.15,
        **audiosample_args,
    ):
        self._tap = audiotap.Tap(capacity=0)
        self._levels = audiotap.LevelReader(self._tap)
        self._mixer = Mixer(voice_count=1, **audiosample_args)
        self._mixer.voice[0].level = 0.0

        self.threshold = threshold
        self.hysteresis = hysteresis
        self.hold = hold
        self.attack = attack
        self.release = release

        self._input_level = 0.0
        self._level = 0.0
        self._open = False
        self._until = 0.0  # end of the hold
        self._ignore_until = 0.0
        self._time = time.monotonic()

    def play(self, sample) -> Mixer:
        """Gate a sample, such as the input. Returns the gated audio to play or pass on."""
        self._mixer.play(self._tap.play(sample))
        return self._mixer

    @property
    def threshold(self) -> float:
        """The rms level in dBFS above which the gate opens."""
        return self._threshold

    @threshold.setter
    def threshold(self, value: float) -> None:
        self._threshold = value
        self._update_thresholds()

    @property
    def hysteresis(self) -> float:
        """How far in dB below the threshold the level must fall for the gate to close."""
        return self._hysteresis

    @hysteresis.setter
    def hysteresis(self, value: float) -> None:
        self._hysteresis = max(value, 0.0)
        self._update_thresholds()

    def _update_thresholds(self) -> None:
        if hasattr(self, "_threshold") and hasattr(self, "_hysteresis"):
            self._open_level = _from_db(self._threshold)
            self._close_level = _from_db(self._threshold - self._hysteresis)

    @property
    def open(self) -> bool:
        """Whether the level is above the threshold, or was within the hold time."""
        return self._open

    @property
    def level(self) -> float:
        """The gain that the gate applies, from 0.0 (closed) to 1.0 (open)."""
        return self._level

    @property
    def input_level(self) -> float:
        """The last measured rms level of the audio, from 0.0 to 1.0."""
        return self._input_level

    def ignore(self, duration: float) -> None:
        """Keep the gate as it is for a while and ignore the level of the audio. Use it after the
        gain of the audio changed, as the audio that is measured next was partly recorded at the
        previous gain and would open or close the gate on the noise.

        :param duration: The time in seconds.
        """
        self._input_level = 0.0
        self._ignore_until = time.monotonic() + duration

    def update(self) -> float:
        """Measure the level of the audio and open or close the gate. Returns :attr:`level`."""
        now = time.monotonic()
        elapsed = now - self._time
        self._time = now

        # Of the audio since it was last read. It is 0 when no audio has arrived since then, which
        # the noise of an input never is, and the previous level is kept.
        self._input_level = self._levels.rms or self._input_level

        if now < self._ignore_until:
            pass
        elif self._input_level >= (self._close_level if self._open else self._open_level):
            self._open = True
            self._until = now + self.hold
        elif now >= self._until:
            self._open = False

        if self._open:
            step = elapsed / self.attack if self.attack > 0 else 1.0
            self._level = min(self._level + step, 1.0)
        else:
            step = elapsed / self.release if self.release > 0 else 1.0
            self._level = max(self._level - step, 0.0)
        self._mixer.voice[0].level = self._level
        return self._level

    def deinit(self) -> None:
        """Stop the gate and release its resources."""
        self._mixer.stop_voice()
        self._levels.deinit()
        self._tap.deinit()
        self._mixer.deinit()
