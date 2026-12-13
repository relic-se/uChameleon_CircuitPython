# SPDX-FileCopyrightText: 2026 Cooper Dalrymple (@relic-se)
#
# SPDX-License-Identifier: GPLv3

"""Tests of the update of the files of the pedal, on a folder of this computer in place of its drive."""

import base64
import hashlib
import json
import os

import pytest

import updater
from updater import Updater, UpdateError

FREE = 1_000_000


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "free_space", lambda root="/": FREE)
    return str(tmp_path).replace("\\", "/")


def write(root, path, data):
    full = root + "/" + path
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode())


def read(root, path):
    with open(root + "/" + path, "rb") as f:
        return f.read()


def exists(root, path):
    return os.path.exists(root + "/" + path)


def manifest(files, version="2.0"):
    return {
        "version": version,
        "files": {
            path: {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()} for path, data in files.items()
        },
    }


def send(up, files, path, step=updater.CHUNK):
    data = files[path]
    offset = 0
    while offset < len(data) or offset == 0:
        chunk = data[offset:offset + step]
        up.put(path, offset, base64.b64encode(chunk).decode())
        offset += len(chunk)
        if not chunk:
            break


def install(root, files, version="2.0"):
    """Sends an update the way the page does, and returns the Updater."""
    up = Updater(root)
    result = up.begin(manifest(files, version))
    for path in result["need"]:
        send(up, files, path)
    up.commit()
    return up


NEW = {
    "programs/echo.py": b"echo 2 " * 1500,
    "www/index.html": b"<html>2</html>",
    "version.txt": b"2.0",
}


def old_pedal(root):
    write(root, "programs/echo.py", "echo 1")
    write(root, "www/index.html", "<html>1</html>")
    write(root, "settings.toml", "PROGRAM = 'echo.py'")
    write(root, "boot.py", "boot 1")
    write(root, "code.py", "code 1")
    write(root, "version.txt", "1.0")


# The manifest

@pytest.mark.parametrize("path", [
    "../boot.py", "/etc/passwd", "a//b.py", "a/./b.py", "a/b/../c", "", " x.py", "x.py ", "back\\slash.py",
    "x" * 101, 5, None, "boot.py", "code.py", "settings.toml", "update/manifest.json", "backup/pending",
])
def test_a_path_that_isnt_a_plain_file_of_the_pedal_is_refused(path):
    with pytest.raises(UpdateError):
        updater.check_path(path)


@pytest.mark.parametrize("path", ["programs/echo.py", "lib/adafruit_httpserver/server.mpy", "samples/0_piano.wav"])
def test_the_paths_of_the_files_are_accepted(path):
    assert updater.check_path(path) == path


@pytest.mark.parametrize("change", [
    lambda m: m.pop("version"),
    lambda m: m.update(version=""),
    lambda m: m.update(version=5),
    lambda m: m.update(files={}),
    lambda m: m.update(files=[]),
    lambda m: m["files"]["version.txt"].update(size=-1),
    lambda m: m["files"]["version.txt"].update(size="3"),
    lambda m: m["files"]["version.txt"].update(sha256="abc"),
    lambda m: m["files"]["version.txt"].update(sha256="z" * 64),
    lambda m: m["files"].update({"boot.py": m["files"]["version.txt"]}),
])
def test_a_manifest_that_is_wrong_is_refused(change):
    data = manifest(NEW)
    change(data)
    with pytest.raises(UpdateError):
        updater.check_manifest(data)


# Receiving

def test_only_the_files_that_differ_are_asked_for(root):
    old_pedal(root)
    write(root, "programs/echo.py", NEW["programs/echo.py"])
    result = Updater(root).begin(manifest(NEW))
    assert result["need"] == ["version.txt", "www/index.html"]


def test_a_file_is_put_together_from_chunks_and_nothing_is_replaced_yet(root):
    old_pedal(root)
    up = install(root, NEW)
    assert read(root, "update/files/programs/echo.py") == NEW["programs/echo.py"]
    assert read(root, "programs/echo.py") == b"echo 1"
    assert up.status()["state"] == "ready"


def test_a_chunk_has_to_continue_the_file(root):
    old_pedal(root)
    up = Updater(root)
    up.begin(manifest(NEW))
    up.put("version.txt", 0, base64.b64encode(b"2").decode())
    with pytest.raises(UpdateError) as e:
        up.put("version.txt", 0, base64.b64encode(b"2").decode())  # sent twice
    assert e.value.status == 409 and e.value.extra["size"] == 1
    up.put("version.txt", 1, base64.b64encode(b".0").decode())


def test_the_pedal_tells_where_to_carry_on_after_the_connection_was_lost(root):
    old_pedal(root)
    up = Updater(root)
    up.begin(manifest(NEW))
    up.put("programs/echo.py", 0, base64.b64encode(NEW["programs/echo.py"][:100]).decode())
    assert Updater(root).status()["received"]["programs/echo.py"] == 100


def test_a_file_that_is_damaged_is_thrown_away(root):
    old_pedal(root)
    up = Updater(root)
    up.begin(manifest(NEW))
    with pytest.raises(UpdateError) as e:
        up.put("version.txt", 0, base64.b64encode(b"9.9").decode())
    assert e.value.extra["size"] == 0
    assert not exists(root, "update/files/version.txt")


def test_more_than_the_file_has_is_refused(root):
    old_pedal(root)
    up = Updater(root)
    up.begin(manifest(NEW))
    with pytest.raises(UpdateError):
        up.put("version.txt", 0, base64.b64encode(b"2.0.0").decode())


def test_a_file_that_isnt_needed_is_refused(root):
    old_pedal(root)
    up = Updater(root)
    up.begin(manifest(NEW))
    with pytest.raises(UpdateError):
        up.put("boot.py", 0, base64.b64encode(b"x").decode())


def test_the_update_cant_be_installed_before_everything_arrived(root):
    old_pedal(root)
    up = Updater(root)
    up.begin(manifest(NEW))
    with pytest.raises(UpdateError) as e:
        up.commit()
    assert "programs/echo.py" in e.value.extra["missing"]


def test_an_update_that_doesnt_fit_is_refused(root, monkeypatch):
    old_pedal(root)
    monkeypatch.setattr(updater, "free_space", lambda root="/": 100)
    with pytest.raises(UpdateError) as e:
        Updater(root).begin(manifest(NEW))
    assert e.value.status == 413


def test_the_update_can_be_cancelled(root):
    old_pedal(root)
    up = Updater(root)
    up.begin(manifest(NEW))
    up.abort()
    assert up.status()["state"] == "idle"
    assert not exists(root, "update")


def test_a_new_update_replaces_one_that_was_not_finished(root):
    old_pedal(root)
    up = Updater(root)
    up.begin(manifest(NEW))
    up.put("version.txt", 0, base64.b64encode(b"2").decode())
    result = up.begin(manifest(NEW, "3.0"))
    assert result["received"]["version.txt"] == 0


# Applying

def test_applying_replaces_the_files_and_keeps_the_old_ones(root):
    old_pedal(root)
    install(root, NEW)
    assert updater.apply(root)
    assert read(root, "programs/echo.py") == NEW["programs/echo.py"]
    assert read(root, "www/index.html") == NEW["www/index.html"]
    assert Updater(root).version() == "2.0"
    assert read(root, "backup/files/programs/echo.py") == b"echo 1"
    assert not exists(root, "update")
    assert read(root, "backup/pending") == b"1"


def test_settings_and_the_files_that_start_the_pedal_are_left_alone(root):
    old_pedal(root)
    install(root, NEW)
    updater.apply(root)
    assert read(root, "settings.toml") == b"PROGRAM = 'echo.py'"
    assert read(root, "boot.py") == b"boot 1"


def test_there_is_nothing_to_apply_without_an_update(root):
    old_pedal(root)
    assert not updater.apply(root)


def test_an_update_that_isnt_complete_is_not_applied(root):
    old_pedal(root)
    up = Updater(root)
    up.begin(manifest(NEW))
    assert not updater.apply(root)
    assert read(root, "programs/echo.py") == b"echo 1"


def test_applying_carries_on_after_the_power_went_away(root, monkeypatch):
    old_pedal(root)
    install(root, NEW)
    real = updater._move
    moves = []

    def cut(source, destination):
        moves.append(destination)
        if len(moves) == 3:  # after the old programs/echo.py is moved to the backup
            raise OSError("power")
        real(source, destination)

    monkeypatch.setattr(updater, "_move", cut)
    with pytest.raises(OSError):
        updater.apply(root)
    monkeypatch.setattr(updater, "_move", real)

    assert updater.apply(root)  # the next start
    assert read(root, "programs/echo.py") == NEW["programs/echo.py"]
    assert read(root, "www/index.html") == NEW["www/index.html"]
    assert read(root, "backup/files/programs/echo.py") == b"echo 1"
    assert read(root, "backup/files/www/index.html") == b"<html>1</html>"
    assert Updater(root).version() == "2.0"


def test_a_new_file_that_had_no_old_one_is_put_in_place(root):
    old_pedal(root)
    files = dict(NEW, **{"programs/new.py": b"new"})
    install(root, files)
    updater.apply(root)
    assert read(root, "programs/new.py") == b"new"


# Keeping or taking back

def test_the_files_are_kept_once_they_proved_to_work(root):
    old_pedal(root)
    install(root, NEW)
    updater.apply(root)
    assert updater.on_trial(root)
    assert updater.confirm(root)
    assert not exists(root, "backup")
    assert not updater.on_trial(root)
    assert not updater.confirm(root)


def test_a_new_version_that_doesnt_start_is_taken_back_after_three_starts(root):
    old_pedal(root)
    install(root, NEW)
    updater.boot(root)  # applies it: the first start
    assert read(root, "programs/echo.py") == NEW["programs/echo.py"]
    updater.boot(root)  # the second
    assert read(root, "programs/echo.py") == NEW["programs/echo.py"]
    updater.boot(root)  # the third is the last one that it gets
    assert read(root, "programs/echo.py") == b"echo 1"
    assert read(root, "www/index.html") == b"<html>1</html>"
    assert Updater(root).version() == "1.0"
    assert not exists(root, "backup")


def test_a_new_version_that_stops_with_an_error_is_taken_back_at_once(root):
    old_pedal(root)
    install(root, NEW)
    updater.apply(root)
    assert updater.rollback(root)
    assert read(root, "programs/echo.py") == b"echo 1"
    assert not updater.rollback(root)  # nothing is on trial any more


def test_nothing_is_taken_back_without_an_update_on_trial(root):
    old_pedal(root)
    updater.boot(root)
    assert read(root, "programs/echo.py") == b"echo 1"


def test_a_start_with_a_broken_marker_takes_the_update_back(root):
    old_pedal(root)
    install(root, NEW)
    updater.apply(root)
    write(root, "backup/pending", "not a number")
    updater.boot(root)
    assert read(root, "programs/echo.py") == b"echo 1"


def test_boot_never_raises(root, monkeypatch):
    monkeypatch.setattr(updater, "apply", lambda root="/": 1 / 0)
    updater.boot(root)


def test_a_new_update_waits_until_the_last_one_proved_to_work(root):
    old_pedal(root)
    install(root, NEW)
    updater.apply(root)
    with pytest.raises(UpdateError) as e:
        Updater(root).begin(manifest(NEW, "3.0"))
    assert e.value.status == 409
    updater.confirm(root)
    Updater(root).begin(manifest(NEW, "3.0"))


def test_the_status_says_when_an_update_is_on_trial(root):
    old_pedal(root)
    install(root, NEW)
    updater.apply(root)
    assert Updater(root).status()["trial"] is True
    assert Updater(root).status()["version"] == "2.0"


def test_the_manifest_that_is_stored_can_be_read_back(root):
    old_pedal(root)
    Updater(root).begin(manifest(NEW))
    with open(root + "/update/manifest.json") as f:
        stored = json.load(f)
    assert stored["version"] == "2.0" and "need" in stored
