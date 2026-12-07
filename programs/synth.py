# SPDX-FileCopyrightText: 2026 Cooper Dalrymple (@relic-se)
#
# SPDX-License-Identifier: GPLv3
# SPDX-FileCopyrightText: Copyright (c) 2026 Tod Kurt
# SPDX-License-Identifier: MIT

"""Synth

Plays a synth patch for each note it hears in the input.

knobs: MIX, SENSE, LEVEL
modes: FAT BASS, SLOW PAD, BENDER, ACID
footswitches: HOLD, BYPASS
"""

import array
from audiomixer import Mixer
import audiotap
import math
import synthio
import time

from relic_audiodetect.note import Note
from synthtools import Patch, SubtractiveSynth

import programs
from uchameleon import uChameleon

# Constants
VELOCITY_LEVEL = 0.05

# The output level follows the level of the input while a note is held, relative to the loudest the
# input has been since the attack (which the velocity of the note already accounts for). It glides
# to each new value over this many seconds, so that the steps between updates of the detector, and
# of the mixer's buffers, are not heard as zipper noise.
LEVEL_SMOOTHING = 0.03  # seconds

# Samples per update of the note detector. It finds notes from about A2 (110 Hz) up with 1024
# samples, and from about B3 up with 512.
BUFFER_SIZE = 1024

MIN_SENSITIVITY = 0.75
MAX_SENSITIVITY = 1.0

# The furthest a note is bent to follow the pitch of the input, in octaves. A frequency that is
# further from the one of the attack is taken to be the detector finding a harmonic, and ignored.
MAX_BEND = 0.5

# The bend glides to each new value over the average time between updates of the detector. The time
# between two updates alternates as the input arrives in blocks, so the average is used: a glide
# that ends before the next update holds still until then, while one that is cut short by the next
# update continues from where it is. Each time is weighed by GLIDE_SMOOTHING in the average, and
# held to MAX_GLIDE seconds so that a loop that was held up does not slow the glides that follow.
MAX_GLIDE = 0.1
GLIDE_SMOOTHING = 0.1

# Create synth patches (max 4)
PATCHES = (
    Patch(
        name="fat bass", wave="ASAW", detune=1.004,
        filt_type="LPF", filt_f=800, filt_q=1.4,
        amp_env=[0.01, 0.1, 0.8, 0.4],
        vib_rate=5.5, vib_depth=0.0,
        # AHR filter envelope: cutoff swings 800 -> 3800 Hz and back
        fenv_amount=3000, fenv_attack=0.02, fenv_release=0.30,
        # a slow cyclic wobble on top of it (0 = off)
        filt_lfo_rate=0.4, filt_lfo_amount=0.3,
    ),
    Patch(
        name="slowpad", wave="SAW",
        detune=1.004,  # two Notes per key -- see the polyphony note above
        filt_type="LPF",
        # A low floor and real resonance. Resonance is what makes a slow sweep
        # audible as MOVEMENT -- at filt_q 0.7 a slow sweep just sounds like a
        # tone control being turned, with no character to track.
        filt_f=180, filt_q=1.9,
        fenv_amount=5000, fenv_attack=1.0, fenv_release=1.0, fenv_curve=1,
        filt_lfo_rate=0.5, filt_lfo_amount=0,
        # Pad amp envelope. The release (2.6) must OUTLAST fenv_release, or the
        # voice is freed part-way down and the filter sweep is cut short --
        # it sounds like a broken envelope but is just the note ending.
        amp_env=[0.35, 0.3, 0.85, 2.6],
    ),
    Patch(
        name="bender", wave="SAW",
        # ONE oscillator on purpose. Detune makes two oscillators beat against
        # each other, and that beating muddies exactly the small pitch movement
        # this demo is about.
        detune=1.0,
        # Filter open and static -- fenv_amount 0 -- so nothing here is the
        # filter moving. This demo is only about pitch.
        filt_type="LPF", filt_f=2600, filt_q=0.9,
        fenv_amount=0,
        # Vibrato: a shared LFO on note.bend. All three default to "off".
        vib_rate=5.0, vib_depth=0.0, vib_delay=0.0,
        # Pitch envelope: bends INTO the note from penv_amount to true pitch
        # over penv_time, then on note-off drifts OUT to penv_out_amount.
        # Both amounts default to 0 = off, and a voice with both off costs
        # nothing -- it reuses the shared bend node.
        penv_amount=0.0, penv_time=0.10, penv_out_amount=0.0, penv_out_time=0.20,
        # sustain high so held notes ring while vibrato does its thing
        amp_env=[0.01, 0.08, 0.75, 0.25],
    ),
    Patch(
        name="acid", synth_type="bassline",
        wave="SAW",  # "SQU" is the 303's other switch position
        filt_type="LPF",
        filt_f=1200,  # the PEAK the sweep starts from
        filt_q=1.8,  # squelch lives here; push it up toward 3-4
        envmod=0.75,
        # THE TWO NUMBERS THAT DECIDE WHETHER YOU HEAR envmod AT ALL.
        #
        # fenv_attack is the filter FALL time, and it must be shorter than the
        # gate (here 0.9 * a 115ms step = 104ms) or the sweep is cut off
        # partway: at 0.28s it only got 23% of the way down, so envmod=0.75
        # moved 0.74 octaves instead of 2.0, and envmod=0.2 moved 0.16 -- i.e.
        # nothing. At 0.09s the sweep completes inside the note.
        #
        # The amp decay must be LONGER than that, so the note is still loud
        # while the cutoff falls. Equal times sound like one gesture (a
        # pluck), because loudness and brightness drop together and mask each
        # other. Sustain 0 means every step plucks; there is no held part.
        amp_env=[0.001, 0.25, 0.0, 0.02],
        fenv_attack=0.09,  # the FALL time (the sweep runs downward)
        fenv_release=0.05,
        # 3 gives the fast drop and long tail that reads as "analog". At 1 the
        # sweep is a straight line and sounds noticeably more synthetic.
        fenv_curve=3,
        # what an accented step gets, on top of the above
        accent=0.6,
        accent_cutoff=4000,  # Hz added at full accent
        accent_q=0.8,  # resonance added at full accent
        amp_level=0.75,  # un-accented level, so accents have room to be louder
        slide_time=0.09,
        transpose=0,
        # --- BasslineSynth's own effects chain, if this build has
        # audiofilters. A synthio.Note holds ONE Biquad, so the voice alone
        # is 12 dB/octave; one extra stage makes 24, where the squelch really
        # lives. The stage tracks synth.filter's cutoff AND resonance on its
        # own, so it follows the sweep and the accent with nothing to keep in
        # sync by hand -- see fx_filter_stages in bassline_synth.py.
        fx_filter_stages=1,
    )
)

# Initialize Hardware
pedal = uChameleon(
    mix=1.0,
)

# Setup chromatic note detector
tap = audiotap.Tap(capacity=4 * BUFFER_SIZE / pedal.sample_rate)
detect = Note(BUFFER_SIZE, pedal.sample_rate, tap=tap)

# Setup audio objects
mixer = Mixer(
    voice_count=2,  # the synthesizer and the input
    **pedal.audiosample_args,
)

engine = synthio.Synthesizer(
    sample_rate=pedal.sample_rate,
    channel_count=pedal.channel_count,
)
synth = SubtractiveSynth(engine)

# Create audio chain
pedal.play(
    mixer.play(
        engine
    )
)

# The input is played through a tap, which keeps a copy of it for the note detector. It is played
# at a level of 0, so that it is not heard.
mixer.voice[1].level = 0.0
mixer.voice[1].play(tap.play(pedal.audio_in))

# The output level of the synthesizer. `level_target` is set from the input level at each update of
# the detector, and `level_value` glides to it in the main loop.
level_target = level_value = 1.0
level_peak = 0.0  # the loudest input level since the attack of the note
def track_level(level: float) -> None:
    global level_target, level_peak
    level_peak = max(level_peak, level)
    level_target = min(level / level_peak, 1.0) if level_peak > 0 else 1.0
def glide_level(seconds: float) -> None:
    global level_value
    level_value += (level_target - level_value) * min(seconds / LEVEL_SMOOTHING, 1.0)
    mixer.voice[0].level = level_value

# Assign patch
patch_index = None
def set_patch(index: int):
    global patch_index
    if index != patch_index:
        patch_index = index % len(PATCHES)
        synth.load_patch(PATCHES[patch_index])
set_patch(0)

# Monophonic note handling. A note starts at the nearest MIDI note of the input, then follows the
# pitch of the input from there with the pitch bend of the synth.
active_notenum = None
active_frequency = None  # the frequency of the input at the attack of the note

# The bend glides from where it is to each new value, so that it does not step at every update of
# the detector. Its position is a ramp from 0 to 1 that is played once. The pitch bend of the synth
# is a block input, so the glide is given to it once and then changed in place.
bend_position = synthio.LFO(waveform=array.array("h", (0, 32767)), rate=1.0, once=True)
bend = synthio.Math(synthio.MathOperation.CONSTRAINED_LERP, 0.0, 0.0, bend_position)
synth.pitch_bend(bend)
def reset_bend() -> None:
    bend.a = bend.b = 0.0
def glide_bend(value: float, seconds: float) -> None:
    bend.a = bend.value
    bend_position.rate = 1 / seconds
    bend_position.retrigger()  # the output is `a` until `b` is changed
    bend.b = value

def note_off() -> None:
    global active_notenum
    if active_notenum is not None:
        synth.note_off(active_notenum)
        active_notenum = None
def note_on(notenum: int, frequency: float, velocity: float = 1.0) -> None:
    global active_notenum, active_frequency, level_target, level_value, level_peak
    if notenum != active_notenum:
        note_off()
        reset_bend()
        level_target = level_value = 1.0  # the velocity sets the level at the attack
        level_peak = 0.0
        mixer.voice[0].level = 1.0
        synth.note_on(
            notenum,
            velocity=int(min(max(127 * velocity, 1), 127)),
        )
        active_notenum, active_frequency = notenum, frequency
def follow(frequency: float|None, seconds: float) -> None:
    """Bend the note by as much as the input has moved away from the frequency of its attack, over
    `seconds`."""
    if active_notenum is not None and frequency:
        value = math.log(frequency / active_frequency, 2)
        if abs(value) <= MAX_BEND:
            glide_bend(value, seconds)

# Hold: while the left footswitch is down, a note that ends is kept sounding until it is released
hold = False
held_release = False

last_update = last_loop = time.monotonic_ns()  # of the detector, and of the loop
interval = BUFFER_SIZE / pedal.sample_rate  # the average time between updates, in seconds
while True:
    pedal.update()
    programs.update(pedal)

    now = time.monotonic_ns()
    glide_level((now - last_loop) / 1e9)
    last_loop = now

    pedal.leds = (not pedal.bypass) / (1 + (active_notenum is None))

    pots = pedal.pots
    pedal.mix, pedal.level = pots[0], pots[2]
    detect.sensitivity = (1 - pow(1 - pots[1], 2)) * (MAX_SENSITIVITY - MIN_SENSITIVITY) + MIN_SENSITIVITY

    set_patch((int(not pedal.left_switch.value) << 1) | int(not pedal.right_switch.value))

    if pedal.right_button.released:
        pedal.bypass = not pedal.bypass
        if pedal.bypass:
            detect.reset()
            note_off()
            held_release = False

    if pedal.left_button.pressed:
        hold = True
    elif pedal.left_button.released:
        hold = False
        if held_release:
            held_release = False
            note_off()

    if not pedal.bypass:
        if tap.overflow:
            tap.clear()  # the tap was not read in time, what it holds is old
        elif tap.available >= BUFFER_SIZE:
            state = detect.update()  # reads the level and the audio from the tap
            now = time.monotonic_ns()
            interval += (min((now - last_update) / 1e9, MAX_GLIDE) - interval) * GLIDE_SMOOTHING
            last_update = now
            if state is synthio.EnvelopeState.ATTACK:
                held_release = False
                note_on(detect.notenum, detect.frequency, min(detect.level / VELOCITY_LEVEL, 1.0))
            elif state is synthio.EnvelopeState.RELEASE:
                if hold:
                    held_release = True
                else:
                    note_off()
            elif detect.active:
                follow(detect.frequency, interval)
            if active_notenum is not None:
                track_level(detect.level)
