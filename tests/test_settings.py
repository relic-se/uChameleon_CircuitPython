# SPDX-FileCopyrightText: 2026 Cooper Dalrymple (@relic-se)
#
# SPDX-License-Identifier: GPLv3

"""Tests of the values that settings.toml accepts and of writing them back to it."""

import json
import pathlib

import pytest

import settings

toml = pytest.importorskip("toml")

SAMPLE = (
    'PROGRAM = "distortion.py"\n'
    "SAMPLE_RATE = 44100\n"
    "MONO = true\n"
    "INPUT_GAIN = 8.0\n"
)


@pytest.fixture
def path(tmp_path):
    path = tmp_path / "settings.toml"
    path.write_text(SAMPLE)
    return path


def load(path):
    return toml.loads(path.read_text())


def test_save_changes_the_values_and_keeps_the_others(path):
    settings.save({"INPUT_GAIN": 12.5, "MONO": False}, str(path))
    assert load(path) == {"PROGRAM": "distortion.py", "SAMPLE_RATE": 44100, "MONO": False, "INPUT_GAIN": 12.5}


def test_save_writes_text_that_needs_escaping(path):
    password = "päss\\word"  # a non-ascii character and a backslash
    settings.save({"REMOTE_AP_SSID": 'my "pedal" # 1', "REMOTE_PASSWORD": password}, str(path))
    assert load(path)["REMOTE_AP_SSID"] == 'my "pedal" # 1'
    assert load(path)["REMOTE_PASSWORD"] == password


def test_save_adds_the_keys_that_are_missing_and_removes_none(path):
    settings.save({"USB_AUDIO": True, "SAMPLE_RATE": None, "NOT_THERE": None}, str(path))
    data = load(path)
    assert data["USB_AUDIO"] is True
    assert "SAMPLE_RATE" not in data
    assert "NOT_THERE" not in data


def test_the_file_of_the_pedal_can_be_saved_and_read_by_the_pedal(tmp_path):
    path = tmp_path / "settings.toml"
    path.write_text((pathlib.Path(__file__).parent.parent / "settings.toml").read_text())
    settings.save({"OUTPUT_GAIN": 5, "REMOTE_PASSWORD": "a password"}, str(path))
    data = load(path)
    assert data["OUTPUT_GAIN"] == 5
    assert data["PROGRAM"].endswith(".py")
    assert data["SAMPLE_RATE"] == 44100


def test_save_raises_os_error_when_the_file_is_missing(tmp_path):
    with pytest.raises(OSError):
        settings.save({"MONO": False}, str(tmp_path / "nothing.toml"))


def test_save_raises_os_error_when_the_file_is_read_only(path):
    path.chmod(0o444)
    try:
        path.open("a").close()
    except OSError:
        with pytest.raises(OSError):
            settings.save({"MONO": False}, str(path))
    else:
        pytest.skip("the file can be written despite being read-only")


@pytest.mark.parametrize("key,value,expected", [
    ("INPUT_GAIN", 8.3, 8.5),
    ("INPUT_GAIN", 0, 0.0),
    ("OUTPUT_GAIN", -6, -6),
    ("OUTPUT_GAIN", 3.0, 3),
    ("SAMPLE_RATE", 48000, 48000),
    ("SAMPLE_RATE", 48000.0, 48000),
    ("INPUT_IMPEDANCE", 10, 10),
    ("INPUT_IMPEDANCE", 20.0, 20),
    ("MONO", False, False),
    ("PROGRAM", "echo.py", "echo.py"),
])
def test_validate_accepts(key, value, expected):
    result = settings.validate(key, value, ("echo.py", "chorus.py"))
    assert result == expected
    assert type(result) is type(expected)


@pytest.mark.parametrize("key,value", [
    ("INPUT_GAIN", 47.6),
    ("INPUT_GAIN", -0.5),
    ("INPUT_GAIN", "8"),
    ("INPUT_GAIN", True),
    ("OUTPUT_GAIN", 30),
    ("SAMPLE_RATE", 12345),
    ("INPUT_IMPEDANCE", 30),
    ("INPUT_IMPEDANCE", "40"),
    ("INPUT_IMPEDANCE", True),
    ("MONO", 1),
    ("USB_AUDIO", "true"),
    ("PROGRAM", "../boot.py"),
    ("PROGRAM", 5),
    ("NOT_A_SETTING", 1),
    ("CIRCUITPY_WEB_API_PASSWORD", "x"),
])
def test_validate_rejects(key, value):
    with pytest.raises(ValueError):
        settings.validate(key, value, ("echo.py", "chorus.py"))


def test_describe_can_be_sent_as_json():
    result = json.loads(json.dumps(settings.describe(("echo.py",))))
    assert result["PROGRAM"]["choices"] == ["echo.py"]
    assert result["SAMPLE_RATE"]["choices"][-1] == 48000
    assert result["INPUT_GAIN"]["max"] == 47.5
