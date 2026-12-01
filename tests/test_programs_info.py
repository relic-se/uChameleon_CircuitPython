# SPDX-FileCopyrightText: 2026 Cooper Dalrymple (@relic-se)
#
# SPDX-License-Identifier: GPLv3

"""Tests of the labels that programs hold in the docstring at the top of their file."""

import pathlib

import pytest

import programs

PROGRAMS = pathlib.Path(__file__).parent.parent / "programs"
QUOTES = '"' * 3


def lines(text):
    return text.strip("\n").split("\n")


FULL = lines('''
# SPDX-FileCopyrightText: 2026 Cooper Dalrymple (@relic-se)
#
# SPDX-License-Identifier: GPLv3

"""Chorus

Chorus with two or four voices
and an optional filter.

knobs: MIX, RATE, DEPTH
left switch: FILTER, OFF, ON
right switch: VOICES, 2, 4
footswitches: FAST, BYPASS
"""

import synthio
''')


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(programs, "DIR", str(tmp_path))
    monkeypatch.setattr(programs, "_programs", None)
    monkeypatch.setattr(programs, "_info", {})
    return tmp_path


def test_a_full_docstring_is_read():
    assert programs.parse_info(FULL) == {
        "title": "Chorus",
        "description": "Chorus with two or four voices and an optional filter.",
        "knobs": ["MIX", "RATE", "DEPTH"],
        "left_switch": ["FILTER", "OFF", "ON"],
        "right_switch": ["VOICES", "2", "4"],
        "footswitches": ["FAST", "BYPASS"],
    }


def test_a_program_with_modes_and_steps_is_read():
    info = programs.parse_info(lines(f'''
{QUOTES}Tremolo

Tremolo with five waveforms.

knobs: RATE, WAVE, DEPTH
knob steps: 5
modes: SPEED x2, SPEED x4, SPEED /2, SPEED /4
footswitches: MOD, BYPASS
{QUOTES}
'''))
    assert info["modes"] == ["SPEED x2", "SPEED x4", "SPEED /2", "SPEED /4"]
    assert info["knob_steps"] == 5
    assert "left_switch" not in info


def test_a_file_without_a_docstring_has_no_info():
    assert programs.parse_info(lines("import synthio\n\npedal = None")) == {}
    assert programs.parse_info([]) == {}
    assert programs.parse_info(lines("# only a header\n#")) == {}


def test_a_docstring_that_is_not_closed_has_no_info():
    assert programs.parse_info(lines(f"{QUOTES}Echo\n\nknobs: MIX, DECAY, TIME")) == {}


def test_a_docstring_of_one_line_has_only_a_title():
    assert programs.parse_info([f"{QUOTES}Echo{QUOTES}", "import synthio"]) == {"title": "Echo"}


def test_a_single_quoted_docstring_is_not_read():
    assert programs.parse_info(lines("'''Echo\n\nknobs: MIX, DECAY, TIME\n'''")) == {}


def test_unknown_keys_and_other_lines_are_ignored():
    info = programs.parse_info(lines(f'''
{QUOTES}Echo

Tape echo.

color: red
this is not a label
knobs: MIX, DECAY, TIME
{QUOTES}
'''))
    assert info == {"title": "Echo", "description": "Tape echo.", "knobs": ["MIX", "DECAY", "TIME"]}


def test_a_value_that_is_not_a_number_is_left_out():
    info = programs.parse_info(lines(f"{QUOTES}Echo\n\nTape echo.\n\nknob steps: many\n{QUOTES}"))
    assert "knob_steps" not in info


def test_too_many_and_too_long_values_are_cut():
    info = programs.parse_info(lines(f"{QUOTES}Echo\n\nTape.\n\nknobs: A, B, C, D, {'X' * 99}\n{QUOTES}"))
    assert info["knobs"] == ["A", "B", "C"]
    info = programs.parse_info(lines(f"{QUOTES}Echo\n\nTape.\n\nfootswitches: {'X' * 99}, B\n{QUOTES}"))
    assert info["footswitches"] == ["X" * programs.INFO_TEXT, "B"]


def test_info_is_read_from_the_file_once(folder):
    (folder / "chorus.py").write_text("\n".join(FULL))
    assert programs.get_info("chorus.py")["title"] == "Chorus"
    (folder / "chorus.py").write_text("import synthio")
    assert programs.get_info("chorus.py")["title"] == "Chorus"  # cached


def test_only_the_top_of_a_file_is_read(folder):
    text = "\n".join(["# header"] * (programs.INFO_LINES + 5) + FULL)
    (folder / "chorus.py").write_text(text)
    assert programs.get_info("chorus.py") == {}


def test_a_program_that_is_not_there_has_no_info(folder):
    assert programs.get_info("missing.py") == {}
    assert programs.get_info("../boot.py") == {}


@pytest.mark.parametrize("path", sorted(PROGRAMS.glob("[a-z]*.py")), ids=lambda p: p.stem)
def test_every_program_is_labelled(path):
    info = programs.parse_info(path.read_text(encoding="utf-8").split("\n")[:programs.INFO_LINES])
    assert info.get("title"), "has a title"
    assert info.get("description"), "has a description"
    assert len(info.get("knobs", ())) == 3
    assert len(info.get("footswitches", ())) == 2
    assert info["footswitches"][-1] == "BYPASS"
    if "modes" in info:
        assert len(info["modes"]) == 4
        assert "left_switch" not in info and "right_switch" not in info
    else:
        assert len(info.get("left_switch", ())) == 3
        assert len(info.get("right_switch", ())) == 3
    if "knob_steps" in info:
        assert info["knob_steps"] >= 2
