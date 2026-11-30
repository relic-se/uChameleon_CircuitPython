# SPDX-FileCopyrightText: 2026 Cooper Dalrymple (@relic-se)
#
# SPDX-License-Identifier: GPLv3

"""Hardware-in-the-loop audio test for the uChameleon.

Connect the pedal over USB and patch its output jack to its input jack. The test stops the running
program, plays a tone through the codec's DAC, records it through the ADC and analyzes the
recording on this computer. See README.md for details.
"""

import argparse
import base64
import json
import math
import sys
import time
from pathlib import Path

import numpy as np
import serial
from serial.tools import list_ports

from analysis import analyze_harmonics, analyze_silence, analyze_sustain, analyze_tone

HERE = Path(__file__).parent
USB_VENDORS = (0x239A, 0x2E8A)  # Adafruit, Raspberry Pi

DEFAULTS = {
    "sample_rate": 44100,
    "input_gain": 8.0,  # dB, as in settings.toml
    "output_gain": 3,  # dB, as in settings.toml
    "dac_db": 0.0,
    "amplitude": 0.25,
    "tone_samples": 441,
    "tone_cycles": 30,
    "settle": 0.5,
    "passthrough_db": None,
    "lib_path": None,
    "codec_first": False,
    "mclk_divider": 27,
    "mclk_multiplier": 256,
}

# Clock configurations of the codec. "pwm12" is the behaviour before the clocking fixes.
CLOCKS = {
    "pwm12-150": {"clock": "pwm12", "cpu_frequency": 150_000_000, "codec_first": True},
    "pwm12-300": {"clock": "pwm12", "cpu_frequency": 300_000_000, "codec_first": True},
    "bclk-150": {"clock": "bclk", "cpu_frequency": 150_000_000},
    "bclk-304.8": {"clock": "bclk", "cpu_frequency": 304_800_000},
    "mclk-304.8": {"clock": "mclk", "cpu_frequency": 304_800_000},
}

SIGNALS = {
    "tone3k": {"tone_cycles": 30},
    "tone1k": {"tone_cycles": 10},
    "silence": {"amplitude": 0.0},
}

# Tones that are played to the programs, as cycles in 4410 samples at 44.1 kHz
PROGRAM_TONES = (
    {"cycles": 44, "frequency": 440.0, "name": "A4", "midi": 69},
    {"cycles": 88, "frequency": 880.0, "name": "A5", "midi": 81},
    {"cycles": 66, "frequency": 660.0, "name": "E5", "midi": 76},
)
PROGRAM_TONE_SECONDS = 0.6
PROGRAM_SILENCE_SECONDS = 0.5

# A held tone that moves from the first frequency to the second without a gap, which the programs
# that follow the pitch of the input must bend the note to, without starting a new one
BEND_TONES = (
    {"cycles": 44, "frequency": 440.0},
    {"cycles": 47, "frequency": 470.0},
)
BEND_CENTS = 10  # how far the bend may be from the step between the tones

# The note that each sample of the sampler is held at, and how long it is recorded for once its loop
# has started
SAMPLER_FREQUENCY = 220.0
SAMPLER_SECONDS = 1.0  # longer recordings do not fit in memory next to the samples

# Programs that listen to the input. `watch` is evaluated with the global names of the program.
# Its value is compared with a tone at the start of the tone ("attack") or at its end ("held"),
# and it must be None or False again in the silence after the tone.
PROGRAMS = {
    "level": {
        "path": "examples/level.py",
        "pots": (0.0, 0.0, 0.0),
        "watch": "pedal.leds[0] > 0.1",
        "when": "held",
        "expected": lambda value, tone: value is True,
        "describe": lambda tone: "LEDs lit",
    },
    "tuner": {
        "path": "examples/tuner.py",
        "pots": (0.37, 0.0, 0.0),  # sensitivity of 0.9
        "watch": "detect.notename if detect.active else None",
        "when": "held",
        "expected": lambda value, tone: value == tone["name"],
        "describe": lambda tone: tone["name"],
    },
    "distortion": {
        "path": "programs/distortion.py",
        "pots": (1.0, 1.0, 0.5),  # filter, level, drive
        "watch": "gate.level > 0.9",  # the noise gate is open
        "when": "held",
        "expected": lambda value, tone: value is True,
        "describe": lambda tone: "noise gate open",
    },
    "synth": {
        "path": "programs/synth.py",
        "pots": (1.0, 0.37, 1.0),  # mix, sensitivity of 0.9, level
        "watch": "active_notenum",
        "when": "attack",
        "expected": lambda value, tone: value == tone["midi"],
        "describe": lambda tone: f"MIDI note {tone['midi']}",
        "bend": "round(bend.value, 4)",  # in octaves
    },
    "sampler": {
        "path": "programs/sampler.py",
        "pots": (1.0, 0.37, 1.0),  # mix, sensitivity of 0.9, level
        "watch": "note_frequency",
        "when": "attack",
        "expected": lambda value, tone: (
            isinstance(value, float) and abs(1200 * math.log2(value / tone["frequency"])) < 100
        ),
        "describe": lambda tone: f"{tone['frequency']:.0f} Hz within a semitone",
        "bend": "round(bend.value, 4)",
    },
}


class Board:
    """Runs code on a CircuitPython device through the raw REPL of its serial console."""

    def __init__(self, port: str) -> None:
        self._serial = serial.Serial(port, 115200, timeout=1, write_timeout=5)
        self._pending = bytearray()

    def close(self) -> None:
        self._serial.close()

    def _read_until(self, ending: bytes, timeout: float) -> bytes:
        """Read up to and including `ending`, keeping anything after it for the next read."""
        deadline = time.monotonic() + timeout
        while ending not in self._pending:
            if time.monotonic() > deadline:
                received = bytes(self._pending[-200:])
                raise TimeoutError(f"No {ending!r} from device, received {received!r}")
            self._pending += self._serial.read(max(self._serial.in_waiting, 1))
        end = self._pending.index(ending) + len(ending)
        data = bytes(self._pending[:end])
        del self._pending[:end]
        return data

    def enter_raw_repl(self) -> None:
        for attempt in range(3):
            self._serial.write(b"\r\x03")  # stop the running program
            time.sleep(0.1)
            self._serial.write(b"\x03")
            time.sleep(0.5)
            self._serial.write(b"\x02")  # leave a raw REPL that was left open
            time.sleep(0.3)
            self._serial.write(b"\r")  # "press any key to enter the REPL"
            time.sleep(0.3)
            self._serial.reset_input_buffer()
            self._pending.clear()
            self._serial.write(b"\x01")
            try:
                self._read_until(b"raw REPL; CTRL-B to exit\r\n>", 3)
                return
            except TimeoutError:
                if attempt == 2:
                    raise

    def exit_raw_repl(self, reload: bool = False) -> None:
        self._serial.write(b"\x02")
        if reload:
            time.sleep(0.2)
            self._serial.write(b"\x04")  # reload code.py

    def run(self, code: str, timeout: float = 30) -> str:
        data = code.encode()
        for start in range(0, len(data), 256):
            self._serial.write(data[start : start + 256])
            time.sleep(0.01)
        self._serial.write(b"\x04")
        self._read_until(b"OK", 5)
        output = self._read_until(b"\x04", timeout)[:-1]
        error = self._read_until(b"\x04", timeout)[:-1]
        self._read_until(b">", 5)
        if error:
            raise RuntimeError(error.decode(errors="replace"))
        return output.decode(errors="replace")

    def read_for(self, seconds: float) -> str:
        """Everything the device writes in a period of time."""
        deadline = time.monotonic() + seconds
        data = bytes(self._pending)
        self._pending.clear()
        while time.monotonic() < deadline:
            data += self._serial.read(max(self._serial.in_waiting, 1))
        return data.decode(errors="replace")

    def load_next_program(self, seconds: float) -> tuple[str, str]:
        """Switch to the next program the way the footswitches do, which reloads the device, and
        stop it again after it ran for a while. Returns what was written while it ran and after it
        was stopped. A reload only starts the program from the normal REPL, not the raw REPL."""
        self._serial.write(b"\x02")
        self.read_for(0.5)
        self._serial.write(b"import programs; programs.load_next()\r")
        running = self.read_for(seconds)
        self._serial.write(b"\x03")
        stopped = self.read_for(1.0)
        return running, stopped

    def upload(self, local: Path, remote: str) -> None:
        """Write a file to the device. Only works while the USB drive is disabled by boot.py."""
        self.run(
            "import binascii, os, storage\n"
            "storage.remount('/', False)\n"
            f"path = {remote!r}\n"
            "parts = path.strip('/').split('/')[:-1]\n"
            "for i in range(len(parts)):\n"
            "    try:\n"
            "        os.mkdir('/' + '/'.join(parts[: i + 1]))\n"
            "    except OSError:\n"
            "        pass\n"
            "f = open(path, 'wb')\n"
        )
        data = local.read_bytes()
        for start in range(0, len(data), 768):
            chunk = base64.b64encode(data[start : start + 768]).decode()
            self.run(f"f.write(binascii.a2b_base64({chunk!r}))\n")
        self.run("f.close()\nstorage.remount('/', True)\n")


def find_port(port: str | None) -> str:
    if port:
        return port
    ports = [p for p in list_ports.comports() if p.vid in USB_VENDORS]
    if len(ports) != 1:
        found = ", ".join(p.device for p in list_ports.comports()) or "none"
        sys.exit(f"Could not pick a serial port (found: {found}), use --port")
    return ports[0].device


def parse(output: str) -> tuple[dict, np.ndarray]:
    meta = None
    encoded = []
    in_data = False
    for line in output.splitlines():
        if line.startswith("HIL-META "):
            meta = json.loads(line[len("HIL-META ") :])
        elif line == "HIL-DATA-BEGIN":
            in_data = True
        elif line == "HIL-DATA-END":
            in_data = False
        elif in_data:
            encoded.append(line)
    if meta is None:
        raise RuntimeError(f"No result from device:\n{output}")
    samples = np.frombuffer(base64.b64decode("".join(encoded)), dtype="<i2")
    return meta, samples


def capture(board: Board, config: dict) -> tuple[dict, np.ndarray]:
    code = (HERE / "device_capture.py").read_text() + f"\nrun({config!r})\n"
    return parse(board.run(code, timeout=120))


def check(name: str, passed: bool, detail: str) -> bool:
    print(f"{'PASS' if passed else 'FAIL'}  {name}: {detail}")
    return passed


def firmware(board: Board, lib: str | None = None) -> bool:
    """Checks of the firmware that is installed on the device."""
    code = (HERE / "device_firmware.py").read_text()
    if lib:
        code = f"import sys{chr(10)}sys.path.insert(0, {lib!r}){chr(10)}" + code
    board.run(code, timeout=60)
    passed = True

    # Note detection: A4 played as 44 cycles in 4410 samples. The length is even because the mixer
    # that plays the tone drops the last sample of a loop with an odd length.
    config = {
        "cycles": 44,
        "length": 4410,
        "amplitude": 0.5,
        "sensitivity": 0.9,
        "buffer_size": 2048,
        "updates": 12,
    }
    result, _ = parse(board.run(f"detect({config!r})\n", timeout=60))
    frequency = result["frequency"] or 0.0
    passed &= check(
        "detect is active",
        result["active"] and result["updates"] == config["updates"],
        f"level {result['level']:.2f} after {result['updates']} updates",
    )
    passed &= check("detect note", result["notename"] == "A4", f"{result['notename']!r}, expected 'A4'")
    passed &= check(
        "detect frequency",
        abs(frequency - 440.0) < 44100 / 1024,
        f"{frequency:.1f} Hz, expected 440 Hz within one bin ({result['update_ms']:.1f} ms per update)",
    )

    # Distortion with boost: a DC offset at the input must not add even harmonics
    config = {
        "cycles": 10,
        "length": 441,
        "amplitude": 0.1,
        "offset": 100,
        "input_filter": 40,
        "mode": "CLIP",
        "pre_gain": 24,
        "drive": 0.5,
        "output_filter": 12000,
        "capture_samples": 44100,
        "antialias": True,
    }
    for input_filter in (0, 40):
        config["input_filter"] = input_filter
        _, samples = parse(board.run(f"distortion({config!r})\n", timeout=90))
        result = analyze_harmonics(samples[4410:], config["cycles"], config["length"])
        detail = (
            f"even harmonics {result['even_harmonics_dbc']} dBc,"
            f" aliasing and noise {result['non_harmonic_dbc']} dBc"
        )
        if input_filter:
            passed &= check("distortion with input filter", result["even_harmonics_dbc"] < -55, detail)
        else:
            print(f"INFO  distortion without input filter: {detail}")

    # The same without anti-aliasing, for comparison: the aliasing is about 20 dB higher
    config["antialias"] = False
    _, samples = parse(board.run(f"distortion({config!r})\n", timeout=90))
    result = analyze_harmonics(samples[4410:], config["cycles"], config["length"])
    print(f"INFO  distortion without anti-aliasing: aliasing and noise {result['non_harmonic_dbc']} dBc")

    board.run("finish()\n")
    return passed


def value_at(log: list, seconds: float):
    """The watched value of a program at a time."""
    value = None
    for time_, _, logged in log:
        if time_ <= seconds:
            value = logged
    return value


def run_program(board: Board, code: str, name: str, schedule: list, duration: float, watch: list) -> dict:
    """Run a program on the device while the tones of `schedule` are played to its input. `watch`
    is a list of [name, expression], and each change of a value is logged as [seconds, name, value]."""
    program = PROGRAMS[name]
    source = (HERE.parent.parent / program["path"]).read_text(encoding="utf-8")
    config = {
        "name": name,
        "sample_rate": 44100,
        "length": 4410,
        "amplitude": 0.5,
        "schedule": schedule,
        "duration": duration,
        "pots": program["pots"],
        "watch": watch,
    }
    # Each program gets a new interpreter, as it does when the pedal starts it
    board.exit_raw_repl()
    board.enter_raw_repl()
    board.run(code, timeout=60)
    board.run(f"SOURCE = {source!r}{chr(10)}")
    result, _ = parse(board.run(f"run_program(SOURCE, {config!r}){chr(10)}", timeout=120))
    board.run("finish()\n")
    return result


def check_bend(board: Board, code: str, name: str) -> bool:
    """Hold a tone that moves to another frequency without a gap, and check that the program bends
    the note it plays by as much, without starting a new note."""
    program = PROGRAMS[name]
    start = PROGRAM_SILENCE_SECONDS
    step = start + PROGRAM_TONE_SECONDS
    stop = step + PROGRAM_TONE_SECONDS
    schedule = [[start, BEND_TONES[0]["cycles"]], [step, BEND_TONES[1]["cycles"]], [stop, None]]
    watch = [["note", program["watch"]], ["bend", program["bend"]]]
    result = run_program(board, code, name, schedule, stop + PROGRAM_SILENCE_SECONDS, watch)
    if result["error"]:
        return check(f"{name} bend runs", False, result["error"])

    notes = [entry for entry in result["log"] if entry[1] == "note"]
    bends = [entry for entry in result["log"] if entry[1] == "bend"]
    expected = math.log2(BEND_TONES[1]["frequency"] / BEND_TONES[0]["frequency"])
    passed = True
    for moment, seconds, target in (("before the step", step, 0.0), ("after the step", stop, expected)):
        value = value_at(bends, seconds - 0.01)
        cents = 1200 * (value - target) if isinstance(value, float) else None
        shown = f"{1200 * value:+.1f} cents" if isinstance(value, float) else repr(value)
        passed &= check(
            f"{name} bend {moment}",
            cents is not None and abs(cents) <= BEND_CENTS,
            f"{shown}, expected {1200 * target:+.1f} within {BEND_CENTS} cents",
        )
    started = [v for t, _, v in notes if start <= t < stop and v not in (None, False)]
    passed &= check(
        f"{name} bend keeps the note",
        len(started) == 1,
        f"{len(started)} notes started during the tone, expected 1",
    )
    return passed


def check_programs(board: Board, names: list, lib: str | None = None) -> bool:
    """Run programs from this repository on the device and check how they react to tones."""
    code = (HERE / "device_programs.py").read_text()
    if lib:
        code = f"import sys{chr(10)}sys.path.insert(0, {lib!r}){chr(10)}" + code

    schedule = []
    seconds = PROGRAM_SILENCE_SECONDS
    for tone in PROGRAM_TONES:
        schedule.append([seconds, tone["cycles"]])
        seconds += PROGRAM_TONE_SECONDS
        schedule.append([seconds, None])
        seconds += PROGRAM_SILENCE_SECONDS

    passed = True
    for name in names:
        program = PROGRAMS[name]
        result = run_program(board, code, name, schedule, seconds, [["value", program["watch"]]])
        if result["error"]:
            passed &= check(f"{name} runs", False, result["error"])
            continue

        log = result["log"]
        for index, tone in enumerate(PROGRAM_TONES):
            start, stop = schedule[2 * index][0], schedule[2 * index + 1][0]
            if program["when"] == "attack":
                # The first value after the tone started
                values = [v for t, _, v in log if start <= t < stop and v not in (None, False)]
                value = values[0] if values else None
                moment = "at the start of the tone"
            else:
                value = value_at(log, stop)
                moment = "at the end of the tone"
            shown = f"{value:.1f}" if isinstance(value, float) else repr(value)
            passed &= check(
                f"{name} {tone['name']}",
                program["expected"](value, tone),
                f"{shown} {moment}, expected {program['describe'](tone)}",
            )
        silent = all(
            value_at(log, entry[0] + PROGRAM_SILENCE_SECONDS - 0.05) in (None, False)
            for entry in schedule
            if entry[1] is None
        )
        passed &= check(f"{name} between the tones", silent, "released" if silent else "still active")
        overflow = result["input_overflow"] or result["tap_overflow"]
        print(
            f"INFO  {name}: {result['loop_ms']:.1f} ms per loop, {result['worst_loop_ms']:.1f} ms at"
            f" worst, input {'dropped audio' if overflow else 'not dropped'}"
        )

        if "bend" in program:
            passed &= check_bend(board, code, name)

    return passed


def check_switching(board: Board, seconds: float, lib: str | None = None) -> bool:
    """Switch through all programs that are installed on the device and check the footswitches."""
    prefix = f"import sys{chr(10)}sys.path.insert(0, {lib!r}){chr(10)}" if lib else ""
    passed = True

    # Footswitches that are still held from the switch must not switch again once the next program
    # is running, but holding them again after letting go must.
    schedule = [[1.5, True], [0.3, False], [1.0, True], [0.3, False]]
    board.run(prefix + (HERE / "device_switching.py").read_text())
    result, _ = parse(board.run(f"held_footswitches({{'schedule': {schedule!r}}}){chr(10)}", timeout=30))
    counts = result["counts"]
    passed &= check(
        "footswitches held from the switch",
        counts[0] == 0,
        f"{counts[0]} switches while held for {schedule[0][0]} s after the program started, expected 0",
    )
    passed &= check(
        "footswitches held again",
        counts[2] > 0,
        f"{'switched' if counts[2] else 'did not switch'} when held again after letting go",
    )

    # Every program must be loaded in turn and still be running after a while. A program that stops
    # with an error would be left behind by the next switch of the footswitches, which is easily
    # mistaken for having been skipped.
    board.enter_raw_repl()
    programs_ = json.loads(board.run(prefix + "import json, programs\nprint(json.dumps(programs.get_all()))\n"))
    first = board.run(prefix + "import programs\nprint(programs.get_current())\n").strip()
    for _ in programs_:
        board.enter_raw_repl()
        current, expected = json.loads(
            board.run(prefix + "import json, programs\nprint(json.dumps([programs.get_current(), programs.get_next()]))\n")
        )
        running, stopped = board.load_next_program(seconds)
        board.enter_raw_repl()
        saved = board.run("import os\nprint(os.getenv('PROGRAM'))\n").strip()

        loaded = f"/programs/{expected} output:" in running
        failed = "Traceback" in running or "Code done running" in running
        problems = []
        if not loaded:
            problems.append("was not loaded")
        if failed:
            lines = [line for line in running.splitlines() if line.strip()]
            problems.append("stopped: " + " | ".join(lines[-4:]))
        elif "KeyboardInterrupt" not in stopped:
            problems.append("was not running")
        if saved != expected:
            problems.append(f"saved as {saved!r}")
        passed &= check(
            f"switch {current} -> {expected}",
            not problems,
            "; ".join(problems) or f"running after {seconds:.0f} s",
        )
    last = board.run("import programs\nprint(programs.get_current())\n").strip()
    passed &= check("switched back to the first program", last == first, f"{last}, expected {first}")
    return passed


def check_sampler(board: Board, samples: str, lib: str | None = None) -> bool:
    """Hold a note of each sample of the sampler program and check that it keeps sounding smoothly."""
    source = (HERE.parent.parent / "programs" / "sampler.py").read_text(encoding="utf-8")
    # Only the part that loads the samples, from the folder that is checked
    source = source[: source.index("# Initialize Hardware")]
    source = source.replace('DIR = "/samples"', f"DIR = {samples!r}")
    code = (HERE / "device_sampler.py").read_text()
    if lib:
        code = f"import sys{chr(10)}sys.path.insert(0, {lib!r}){chr(10)}" + code
    sample_rate = DEFAULTS["sample_rate"]
    board.run(f"SAMPLER_SOURCE = {source!r}{chr(10)}CAPTURE_SAMPLES = {int(SAMPLER_SECONDS * sample_rate)}{chr(10)}")
    output = board.run(code, timeout=120)
    load = json.loads(next(x for x in output.splitlines() if x.startswith("HIL-LOAD "))[9:])
    print(
        f"INFO  sampler: loaded {len(load['samples'])} samples from {samples} in"
        f" {load['seconds']:.2f} s, {load['bytes'] / 1024:.0f} KiB, {load['free'] / 1024:.0f} KiB free"
    )

    passed = True
    for index, sample in enumerate(load["samples"]):
        name = sample["name"]
        # The part before the loop is played once, more slowly for a note below the root. The note
        # is recorded once the loop has started.
        intro = sample["loop_start"] / sample["sample_rate"] * sample["root"] / SAMPLER_FREQUENCY
        held = intro + 0.3
        cfg = {
            "label": name,
            "index": index,
            "frequency": SAMPLER_FREQUENCY,
            "held": held,
        }
        _, recording = parse(board.run(f"measure({cfg!r}){chr(10)}", timeout=120))
        result = analyze_sustain(recording, sample_rate, SAMPLER_FREQUENCY)
        low, high = result["level_min_dbfs"], result["level_max_dbfs"]
        passed &= check(
            f"sampler {name} sustains",
            low > -40 and high - low < 3,
            f"{low} to {high} dBFS from {held:.1f} s after the press, loop from {intro:.1f} s",
        )
        passed &= check(
            f"sampler {name} pitch",
            abs(result["cents"]) < 30,
            f"{result['frequency']} Hz, {result['cents']:+} cents from {SAMPLER_FREQUENCY:.0f} Hz",
        )
        passed &= check(
            f"sampler {name} no clicks",
            result["click_ratio"] < 2,
            f"largest step {result['click_ratio']}x the 99th percentile",
        )

    board.run("finish()\n")
    return passed


def check_reverb(board: Board, lib: str | None = None) -> bool:
    """Measure the distortion of the effects of the reverb program with a tone instead of the input."""
    code = (HERE / "device_reverb.py").read_text()
    if lib:
        code = f"import sys{chr(10)}sys.path.insert(0, {lib!r}){chr(10)}" + code
    board.run(code, timeout=60)

    def measure_(label: str, **cfg) -> dict:
        cfg = {"label": label, "cycles": 10, "length": 441, "settle": 3.0, "capture_samples": 44100, **cfg}
        _, samples = parse(board.run(f"measure({cfg!r}){chr(10)}", timeout=120))
        return analyze_harmonics(samples[4410:], cfg["cycles"], cfg["length"])

    def detail(result: dict) -> str:
        return (
            f"{result['level_dbfs']} dBFS, harmonics {result['harmonics_dbc']} dBc,"
            f" noise {result['non_harmonic_dbc']} dBc"
        )

    passed = True
    reverb = {"reverb": True, "roomsize": 0.5, "damp": 0.5}

    # The dry signal passes through the effect untouched
    result = measure_("dry", amplitude=0.25, mix=0.0, **reverb)
    passed &= check("reverb dry", result["harmonics_dbc"] < -70, detail(result))

    # A loud note through the whole chain as the program sets it up, fully wet. The default mix of
    # 0.5 adds the dry signal at full level and clips it.
    result = measure_("loud", amplitude=0.9, mix=1.0, pitch=True, pre=True, **reverb)
    passed &= check("reverb chain with a loud note", result["harmonics_dbc"] < -30, detail(result))

    # The reverb keeps its state in 16 bits after scaling the input down by 15 and scales its output
    # up by 30, which leaves an error at a fixed level. Quieter notes are distorted more.
    for amplitude in (0.25, 0.05, 0.01):
        result = measure_(f"wet {amplitude}", amplitude=amplitude, mix=1.0, **reverb)
        print(f"INFO  reverb wet at {20 * math.log10(amplitude):.0f} dBFS: {detail(result)}")

    board.run("finish()\n")
    return passed


def measure(board: Board, clock: str, signal: str, args: argparse.Namespace) -> dict:
    config = dict(DEFAULTS)
    config.update(CLOCKS[clock])
    config.update(SIGNALS[signal])
    config["label"] = f"{clock}/{signal}"
    config["lib_path"] = args.lib
    config["passthrough_db"] = args.passthrough
    for override in args.set:
        key, _, value = override.partition("=")
        if key not in config:
            sys.exit(f"Unknown setting: {key}")
        config[key] = json.loads(value)
    config["capture_samples"] = int(args.seconds * config["sample_rate"])

    meta, samples = capture(board, config)
    samples = samples[config["sample_rate"] // 10 :]  # skip the first 100 ms
    if config["amplitude"] > 0.0:
        result = analyze_tone(
            samples, config["tone_cycles"], config["tone_samples"], meta["bus_sample_rate"]
        )
    else:
        result = analyze_silence(samples)
    if args.raw:
        Path(args.raw).mkdir(parents=True, exist_ok=True)
        np.save(Path(args.raw) / f"{clock}_{signal}.npy", samples)
    return {"clock": clock, "signal": signal, "device": meta, "result": result}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", help="serial port of the device, detected if omitted")
    commands = parser.add_subparsers(dest="command", required=True)

    upload = commands.add_parser("upload", help="copy a file to the device")
    upload.add_argument("local", type=Path)
    upload.add_argument("remote", help="absolute path on the device")

    run = commands.add_parser("run", help="record and analyze the loopback signal")
    run.add_argument("clocks", nargs="+", choices=sorted(CLOCKS))
    run.add_argument("--signals", nargs="+", choices=sorted(SIGNALS), default=sorted(SIGNALS))
    run.add_argument("--lib", help="folder on the device to load relic_tlv320aic3204 from")
    run.add_argument("--seconds", type=float, default=1.5, help="length of each recording")
    run.add_argument("--passthrough", type=float, help="enable the dry passthrough at this dB")
    run.add_argument("--output", type=Path, help="write the results to this JSON file")
    run.add_argument("--raw", help="folder to save the raw recordings in")
    run.add_argument(
        "--set",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="override a setting of the device script, for example sample_rate=48000",
    )

    check_firmware = commands.add_parser(
        "firmware", help="check the firmware that is installed on the device"
    )
    check_firmware.add_argument("--lib", help="folder on the device to load modules from first")
    check_programs_ = commands.add_parser(
        "programs", help="run programs from this repository on the device and check them"
    )
    check_programs_.add_argument("names", nargs="*", choices=[[], *sorted(PROGRAMS)])
    check_programs_.add_argument("--lib", help="folder on the device to load modules from first")
    switching = commands.add_parser(
        "switching", help="switch through all programs on the device and check the footswitches"
    )
    switching.add_argument(
        "--seconds", type=float, default=8.0, help="how long each program runs before the next"
    )
    switching.add_argument("--lib", help="folder on the device to load modules from first")
    sampler = commands.add_parser("sampler", help="check that the samples of the sampler loop smoothly")
    sampler.add_argument("--samples", default="/samples", help="folder on the device to load samples from")
    sampler.add_argument("--lib", help="folder on the device to load modules from first")
    reverb = commands.add_parser("reverb", help="measure the distortion of the reverb program")
    reverb.add_argument("--lib", help="folder on the device to load modules from first")
    commands.add_parser("resume", help="restart the program on the device")

    args = parser.parse_args()
    board = Board(find_port(args.port))
    try:
        board.enter_raw_repl()
        if args.command == "upload":
            board.upload(args.local, args.remote)
            board.exit_raw_repl()
        elif args.command == "resume":
            board.exit_raw_repl(reload=True)
        elif args.command == "firmware":
            passed = firmware(board, args.lib)
            board.exit_raw_repl()
            if not passed:
                sys.exit(1)
        elif args.command == "programs":
            passed = check_programs(board, args.names or sorted(PROGRAMS), args.lib)
            board.exit_raw_repl()
            if not passed:
                sys.exit(1)
        elif args.command == "sampler":
            passed = check_sampler(board, args.samples, args.lib)
            board.exit_raw_repl(reload=True)
            if not passed:
                sys.exit(1)
        elif args.command == "reverb":
            passed = check_reverb(board, args.lib)
            board.exit_raw_repl(reload=True)
            if not passed:
                sys.exit(1)
        elif args.command == "switching":
            passed = check_switching(board, args.seconds, args.lib)
            board.exit_raw_repl(reload=True)
            if not passed:
                sys.exit(1)
        else:
            results = []
            for clock in args.clocks:
                for signal in args.signals:
                    entry = measure(board, clock, signal, args)
                    results.append(entry)
                    print(f"{clock:11} {signal:8} {json.dumps(entry['result'])}")
            board.exit_raw_repl()
            if args.output:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(json.dumps(results, indent=2) + "\n")
    finally:
        board.close()


if __name__ == "__main__":
    main()
