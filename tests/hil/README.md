# Hardware-in-the-loop audio test

Plays a tone through the codec's DAC, records it through the ADC and measures the recording on the
computer. It is used to check changes to the codec configuration and clocking on real hardware.

## Setup

1. Patch the output jack of the pedal to its input jack with an instrument cable.
2. Connect the pedal over USB without holding the left footswitch, so that the serial console is
   available and the USB drive is disabled.
3. Install the requirements: `pip install -r tests/hil/requirements.txt`

## Usage

```
python tests/hil/run.py run bclk-150 mclk-304.8 --output tests/hil/results/example.json
```

Each clock configuration is measured with a 3 kHz tone, a 1 kHz tone and silence. The running
program is stopped for the test, restart it with `python tests/hil/run.py resume`.

To test a driver that is not installed on the device, upload it to a separate folder and load it
from there:

```
python tests/hil/run.py upload ../CircuitPython_TLV320AIC3204/relic_tlv320aic3204.py /hil/relic_tlv320aic3204.py
python tests/hil/run.py run mclk-304.8 --lib /hil
```

## Firmware checks

```
python tests/hil/run.py firmware
```

Checks the firmware that is installed on the device and exits with an error if a check fails:

- Note detection reports A4 for a 440 Hz tone.
- The distortion chain does not turn a DC offset at the input into even harmonics.

Use `--lib /folder` to load modules from another folder on the device first, for example to check a
changed library before installing it.

## Program checks

```
python tests/hil/run.py programs
```

Runs the programs of this repository that listen to the input (`level`, `tuner`, `distortion`,
`synth` and `sampler`) on the device, without installing them, and plays three tones to their input.
Name the programs to run only some of them. The modules and libraries are the ones on the device, so
`--lib /folder` is needed for changes outside of the program itself.

A program is played at a level of 0, so that it only hears the tones through the patch cable. What
it does is read from its global names: the note that the tuner shows, whether the noise gate of the
distortion is open, the note that the synth plays and the frequency that the sampler plays at.

The synth and the sampler also get a tone that steps from 440 Hz to 470 Hz while it is held. They
must bend the note they play by as much, within 10 cents, without starting a new note. The glide
of the bend is not checked: its value is only computed when the mixer asks for audio, about every
23 ms, which is as long as a glide.

## Switching programs

```
python tests/hil/run.py switching
```

Checks switching between the programs that are installed on the device:

- Footswitches that are still held from the long press that loaded a program do not load the next
  program again once it is running, but holding both again after letting go does. The footswitches
  are replaced by buttons that are held from the check, using the debouncer library on the device.
- Every program is loaded in turn with `programs.load_next()`, as holding both footswitches does,
  is saved as the current program and is still running after `--seconds` (8 s by default). A
  program that stopped with an error is reported with the end of its output.

The device ends on the program it started with. `--lib /folder` is used for the footswitch check
only: the programs are reloaded with the modules that are installed. From Git Bash, set
`MSYS_NO_PATHCONV=1` so that paths on the device such as `/hil` are not changed.

## Sampler loops

```
python tests/hil/run.py sampler
```

Loads the samples with the code of `programs/sampler.py` and holds a note of each at 220 Hz through
the output. Each note is recorded for 1 s once its loop has started, and checked for:

- An even level, within 3 dB and above -40 dBFS, so the note keeps sounding and does not dip at
  the loop.
- Its pitch, within 30 cents of 220 Hz.
- No clicks: the largest step between two samples is less than twice the 99th percentile of the
  steps.

A sample without a loop in `samples.json` is played once and fails the check. The time and memory
that loading the samples takes is reported. The part of a sample before its
loop is played once, more slowly for a note below the root of the sample, so a note can take a few
seconds to reach its loop.

The samples are loaded from `/samples` on the device, with their settings from
`/samples/samples.json`. To check the samples of this repository without installing them, upload
them to another folder and load them from there (from Git Bash, set `MSYS_NO_PATHCONV=1` first):

```
for f in samples/*; do python tests/hil/run.py upload "$f" "/hil/samples/${f#samples/}"; done
python tests/hil/run.py sampler --samples /hil/samples
```

## Reverb distortion

```
python tests/hil/run.py reverb
```

Plays a 1 kHz tone through the effects of `programs/reverb.py` instead of the input, fully wet, and
measures the harmonics and noise of the recording. A reverb does not change the shape of a steady
tone, so anything else in the recording is distortion.

- The dry signal passes through `Freeverb` with a mix of 0 untouched.
- A loud note through the chain as the program sets it up does not clip.
- The wet signal at three input levels is reported only. `Freeverb` of CircuitPython keeps its state
  in 16 bits after scaling the input down by 15 and scales its output up by 30, which leaves an
  error at about -70 dBFS whatever the level, so quieter notes and the tails of the reverb are
  distorted more.

## Clock configurations

| Name | Codec clock source | System clock |
|------|--------------------|--------------|
| `pwm12-150` | PLL from a 12 MHz main clock requested from `PWMOut` | 150 MHz |
| `pwm12-300` | PLL from a 12 MHz main clock requested from `PWMOut` | 300 MHz |
| `bclk-150` | PLL from BCLK | 150 MHz |
| `bclk-304.8` | PLL from BCLK | 304.8 MHz |
| `mclk-304.8` | Main clock at 256 times the frame rate, no PLL | 304.8 MHz |

`mclk-304.8` needs a driver with the `mclk_multiplier` argument.

## Results

| Value | Meaning |
|-------|---------|
| `level_dbfs` | Level of the recorded tone |
| `thd_n_db` | Everything in the recording that is not the tone, relative to the tone |
| `thd_n_typical_db` | The same, ignoring short glitches |
| `glitches` | Short bursts of error, as caused by a dropped or repeated sample |
| `slips` | Lasting steps in the phase of the tone of at least half a sample |
| `phase_rms_deg` | Variation of the phase of the tone |
| `frequency_error_ppm` | Difference between the played and the recorded frequency |
| `noise_dbfs` | Level of the recording with the DAC muted |

A codec that is synchronized with the I2S bus has no glitches or slips, and `thd_n_db` equals
`thd_n_typical_db`.
