# SPDX-FileCopyrightText: Copyright (c) 2026 Cooper Dalrymple (@relic-se)
#
# SPDX-License-Identifier: GPLv3

"""Updates the files of the pedal (programs, samples, libraries and the web page) from the web page.

The page reads an update file (the release zip, which has an update.json listing every file with its
size and SHA-256) and sends the files that the pedal doesn't have yet, one chunk at a time. Nothing
is replaced while that happens:

1. begin() takes the manifest, works out which files differ and makes room for them in /update.
2. put() adds a chunk to a file of /update/files. A file is checked against its hash when it is
   complete.
3. commit() makes sure that everything arrived and marks the update as ready.
4. boot.py calls apply() before anything else runs. It moves the files that are replaced to /backup
   and the new ones into place, one file at a time, so that it can carry on after a power loss.
5. The files are only kept once the pedal has run for a while (confirm(), called from the programs).
   If the pedal restarts before that three times, or the program stops with an error, rollback()
   puts the old files back.

boot.py, code.py and settings.toml are never replaced: they have to work for all of the above, and
settings.toml is what the player set up. See README.md.

The functions take a root so that they can be tested on a computer. The root of the pedal is "/"."""

import binascii
import hashlib
import json
import os

try:
    from typing import Any
except ImportError:
    pass

UPDATE = "update"  # where the files wait, as update/manifest.json and update/files/...
BACKUP = "backup"  # the files that were replaced, as backup/files/...
READY = "update/ready"  # exists when the update is complete and boot.py is to apply it
PENDING = "backup/pending"  # exists until the new files proved to work, holds the number of starts so far
ERROR = "update_error.txt"  # why boot() could not finish an update, for the page to show
VERSION = "version.txt"
PROTECTED = ("boot.py", "code.py", "settings.toml")  # never replaced
RESERVED = (UPDATE, BACKUP)  # folders of this module

CHUNK = 4096  # bytes of a file that the page sends in one request
MAX_FILES = 300
MAX_PATH = 100
MAX_VERSION = 64
MARGIN = 64 * 1024  # bytes of space that stay free
STARTS = 3  # starts of the pedal that a new version may fail before it is taken back
HEALTHY = 15  # seconds that the pedal has to run for the update to be kept

_PATH_CHARS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-/ "


class UpdateError(Exception):
    """Something the player or the page has to know: status is the HTTP status and message is shown."""

    def __init__(self, message: str, status: int = 400, **extra: Any) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.extra = extra


# Files

def _join(root: str, *parts: str) -> str:
    path = root.rstrip("/")
    for part in parts:
        path += "/" + part.strip("/")
    return path


def _exists(path: str) -> bool:
    try:
        os.stat(path)
        return True
    except OSError:
        return False


def _is_dir(path: str) -> bool:
    try:
        return bool(os.stat(path)[0] & 0x4000)
    except OSError:
        return False


def _size(path: str) -> int:
    return os.stat(path)[6]


def _makedirs(path: str) -> None:
    """Makes the folder and the ones above it."""
    built = ""
    for part in path.split("/"):
        if not part:
            built += "/"
            continue
        built = (built + part) if built.endswith("/") or not built else built + "/" + part
        if not _exists(built):
            os.mkdir(built)


def _remove_tree(path: str) -> None:
    if not _exists(path):
        return
    if not _is_dir(path):
        os.remove(path)
        return
    for name in os.listdir(path):
        _remove_tree(path + "/" + name)
    os.rmdir(path)


def _files(path: str, prefix: str = "") -> list:
    """The paths of all files under a folder, relative to it."""
    result = []
    if not _is_dir(path):
        return result
    for name in sorted(os.listdir(path)):
        full = path + "/" + name
        if _is_dir(full):
            result.extend(_files(full, prefix + name + "/"))
        else:
            result.append(prefix + name)
    return result


def _move(source: str, destination: str) -> None:
    """Moves a file, replacing what is there, which os.rename does not do on a FAT file system."""
    _makedirs(destination.rpartition("/")[0])
    if _exists(destination):
        os.remove(destination)
    os.rename(source, destination)


def sha256_of(path: str) -> str:
    digest = hashlib.new("sha256")
    with open(path, "rb") as f:
        while True:
            block = f.read(1024)
            if not block:
                break
            digest.update(block)
    return binascii.hexlify(digest.digest()).decode()


def free_space(root: str = "/") -> int:
    stat = os.statvfs(root)
    return stat[0] * stat[3]


class Writable:
    """Lets this program write to the drive while it is used. CircuitPython only allows it when the
    computer doesn't have the drive over USB, and raises OSError (as the settings do) when it does."""

    def __init__(self, root: str = "/") -> None:
        self._root = root
        self._remounted = False

    def __enter__(self) -> "Writable":
        try:
            import storage
        except ImportError:
            return self
        try:
            storage.remount(self._root, readonly=False)
            self._remounted = True
        except RuntimeError:
            pass  # already writable, or the computer has the drive
        return self

    def __exit__(self, *exc: Any) -> None:
        if self._remounted:
            import storage
            try:
                storage.remount(self._root, readonly=True)
            except RuntimeError:
                pass


# The manifest

def check_path(path: Any) -> str:
    if type(path) is not str or not path or len(path) > MAX_PATH:
        raise UpdateError("The update has a file with an invalid name")
    for c in path:
        if c not in _PATH_CHARS:
            raise UpdateError("The update has a file with an invalid name")
    parts = path.split("/")
    if "" in parts or "." in parts or ".." in parts or path.startswith(" ") or path.endswith(" "):
        raise UpdateError("The update has a file with an invalid name")
    if path in PROTECTED or parts[0] in RESERVED:
        raise UpdateError("The update has a file that can't be replaced: " + path)
    return path


def check_manifest(manifest: Any) -> dict:
    """Returns the manifest if it can be used, or raises UpdateError."""
    if type(manifest) is not dict:
        raise UpdateError("Invalid update")
    version = manifest.get("version")
    if type(version) is not str or not version or len(version) > MAX_VERSION:
        raise UpdateError("The update has no version")
    files = manifest.get("files")
    if type(files) is not dict or not files or len(files) > MAX_FILES:
        raise UpdateError("The update has no files, or too many")
    result = {}
    for path, entry in files.items():
        check_path(path)
        if type(entry) is not dict:
            raise UpdateError("Invalid update")
        size, digest = entry.get("size"), entry.get("sha256")
        if type(size) is not int or size < 0:
            raise UpdateError("Invalid update")
        if type(digest) is not str or len(digest) != 64:
            raise UpdateError("Invalid update")
        try:
            binascii.unhexlify(digest)
        except ValueError:
            raise UpdateError("Invalid update")
        result[path] = {"size": size, "sha256": digest.lower()}
    return {"version": version, "files": result}


# The update that is received

class Updater:
    def __init__(self, root: str = "/") -> None:
        self.root = root

    def _path(self, *parts: str) -> str:
        return _join(self.root, *parts)

    def version(self) -> str:
        try:
            with open(self._path(VERSION)) as f:
                return f.read().strip()[:MAX_VERSION]
        except OSError:
            return ""

    def _manifest(self) -> dict|None:
        try:
            with open(self._path(UPDATE, "manifest.json")) as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def _staged(self, path: str) -> str:
        return self._path(UPDATE, "files", path)

    def status(self) -> dict:
        """What the page needs to know: the installed version and where the update stands."""
        result = {"version": self.version(), "state": "idle", "free": free_space(self.root)}
        if _exists(self._path(READY)):
            result["state"] = "ready"
        else:
            manifest = self._manifest()
            if manifest is not None:
                result["state"] = "receiving"
                result["update"] = manifest["version"]
                result["received"] = {path: self._received(path) for path in manifest["need"]}
        if _exists(self._path(PENDING)):
            result["trial"] = True  # the files of the last update are on trial
        try:
            with open(self._path(ERROR)) as f:
                result["error"] = f.read()[:200]
        except OSError:
            pass
        return result

    def _received(self, path: str) -> int:
        try:
            return _size(self._staged(path))
        except OSError:
            return 0

    def abort(self) -> None:
        with Writable(self.root):
            _remove_tree(self._path(UPDATE))
            _remove_tree(self._path(ERROR))

    def begin(self, manifest: Any) -> dict:
        """Starts an update, and returns the files that the pedal needs: the ones that it hasn't got
        or that differ."""
        manifest = check_manifest(manifest)
        if _exists(self._path(READY)):
            raise UpdateError("An update is waiting for the pedal to restart", 409)
        if _exists(self._path(PENDING)):
            raise UpdateError("The last update is still being tried out. Try again in a minute.", 409)
        files = manifest["files"]

        need = []
        total = 0
        for path in sorted(files):
            entry = files[path]
            live = self._path(path)
            if _exists(live) and not _is_dir(live) and _size(live) == entry["size"] and sha256_of(live) == entry["sha256"]:
                continue
            need.append(path)
            total += entry["size"]

        if total + MARGIN > free_space(self.root):
            raise UpdateError("The pedal doesn't have room for this update", 413, need=total, free=free_space(self.root))

        with Writable(self.root):
            _remove_tree(self._path(UPDATE))
            _remove_tree(self._path(ERROR))
            _makedirs(self._path(UPDATE, "files"))
            stored = {"version": manifest["version"], "files": files, "need": need}
            with open(self._path(UPDATE, "manifest.json"), "w") as f:
                json.dump(stored, f)
        return {"version": manifest["version"], "need": need, "received": {path: 0 for path in need}}

    def put(self, path: Any, offset: Any, data: Any) -> dict:
        """Adds the next chunk to a file. The offset has to be where the file stands, so that a chunk
        that was sent twice doesn't corrupt it, and the page can find where to carry on."""
        manifest = self._manifest()
        if manifest is None or _exists(self._path(READY)):
            raise UpdateError("There is no update to send files to", 409)
        if type(path) is not str or path not in manifest["need"]:
            raise UpdateError("The pedal doesn't need that file", 409)
        if type(offset) is not int or type(data) is not str:
            raise UpdateError("Invalid request")
        try:
            chunk = binascii.a2b_base64(data)
        except (ValueError, TypeError):
            raise UpdateError("Invalid request")

        entry = manifest["files"][path]
        have = self._received(path)
        if offset != have:
            raise UpdateError("The pedal has a different part of that file", 409, size=have)
        if have + len(chunk) > entry["size"]:
            raise UpdateError("That's more than the file has")

        staged = self._staged(path)
        try:
            with Writable(self.root):
                if have == 0:
                    _makedirs(staged.rpartition("/")[0])
                with open(staged, "ab" if have else "wb") as f:
                    f.write(chunk)
                size = have + len(chunk)
                if size == entry["size"] and sha256_of(staged) != entry["sha256"]:
                    os.remove(staged)
                    raise UpdateError("That file arrived damaged, send it again", 409, size=0)
        except OSError:
            raise UpdateError("The pedal's storage is in use over USB", 409)
        return {"size": size}

    def commit(self) -> dict:
        """Marks the update as complete, once every file that was needed has arrived."""
        manifest = self._manifest()
        if manifest is None or _exists(self._path(READY)):
            raise UpdateError("There is no update to install", 409)
        missing = [
            path for path in manifest["need"]
            if self._received(path) != manifest["files"][path]["size"]
        ]
        if missing:
            raise UpdateError("Some files haven't arrived", 409, missing=missing)
        try:
            with Writable(self.root):
                with open(self._path(READY), "w") as f:
                    f.write(manifest["version"])
        except OSError:
            raise UpdateError("The pedal's storage is in use over USB", 409)
        return {"restart": True, "version": manifest["version"]}


# At start: what boot.py and code.py call

def apply(root: str = "/") -> bool:
    """Puts a complete update in place. Safe to run again after it was cut short: a file that was
    already moved is no longer waiting, and the old one is already in the backup."""
    ready = _join(root, READY)
    if not _exists(ready):
        return False
    try:
        with open(_join(root, UPDATE, "manifest.json")) as f:
            need = json.load(f)["need"]
    except (OSError, ValueError, KeyError):
        _remove_tree(_join(root, UPDATE))  # nothing that can be trusted
        return False

    if not _exists(_join(root, PENDING)):
        _makedirs(_join(root, BACKUP))
        with open(_join(root, PENDING), "w") as f:
            f.write("1")  # this start is the first

    for path in need:
        staged = _join(root, UPDATE, "files", path)
        if not _exists(staged):
            continue
        live = _join(root, path)
        if _exists(live):
            _move(live, _join(root, BACKUP, "files", path))
        _move(staged, live)

    os.remove(ready)
    _remove_tree(_join(root, UPDATE))
    return True


def starts(root: str = "/") -> bool:
    """Counts a start of the pedal while a new version is on trial. Returns False when it failed too
    often and was taken back, which restarts what boot.py is doing: it must carry on regardless."""
    pending = _join(root, PENDING)
    if not _exists(pending):
        return True
    try:
        with open(pending) as f:
            count = int(f.read().strip() or "0")
    except (OSError, ValueError):
        count = STARTS
    count += 1
    if count >= STARTS:
        rollback(root)
        return False
    with open(pending, "w") as f:
        f.write(str(count))
    return True


def boot(root: str = "/") -> None:
    """For boot.py, before anything else: finishes an update, and takes one back that doesn't start.
    Never raises, as the pedal has to boot with whatever is on it. The drive is only writable to the
    program here (boot.py remounts it for the rest of the run), as nothing has mounted it for the
    computer yet."""
    try:
        with Writable(root):
            try:
                if apply(root):
                    return  # this start is the first of the new files
                starts(root)
            except Exception as e:
                with open(_join(root, ERROR), "w") as f:
                    f.write("{}: {}".format(type(e).__name__, e))
    except Exception:
        pass


def rollback(root: str = "/") -> bool:
    """Puts the files of the backup back. Returns False if no update is on trial."""
    if not _exists(_join(root, PENDING)):
        return False
    base = _join(root, BACKUP, "files")
    with Writable(root):
        for path in _files(base):
            _move(base + "/" + path, _join(root, path))
        _remove_tree(_join(root, BACKUP))
        _remove_tree(_join(root, UPDATE))
    return True


def confirm(root: str = "/") -> bool:
    """The new files work: keeps them, and frees the space of the backup. Returns True if there was
    an update on trial. Raises OSError while the drive can't be written."""
    if not _exists(_join(root, PENDING)):
        return False
    with Writable(root):
        _remove_tree(_join(root, BACKUP))
    return True


def on_trial(root: str = "/") -> bool:
    return _exists(_join(root, PENDING))
