# SPDX-FileCopyrightText: Copyright (c) 2026 Cooper Dalrymple (@relic-se)
#
# SPDX-License-Identifier: GPLv3

"""Remote control of the settings of the pedal over wifi, on boards with a radio (Pico 2 W).

The pedal makes its own wifi network, or joins yours, and serves a web page that changes the values
in settings.toml. It is split in three parts so that most of it can be tested on a computer:

- hmac_sha256 and Auth prove that the page knows the pedal password without sending it.
- Api turns a request into a response and knows nothing about sockets.
- Remote connects to wifi, runs the web server and calls Api. It is the only part that needs a
  board, and programs.update() runs it.

See README.md for how it is meant to be used and what protects it."""

import binascii
import hashlib
import json
import microcontroller
import os
import time

import settings
import updater

try:
    from typing import Any, Callable
except ImportError:
    pass

PORT = 80
SETUP_TIMEOUT = 30  # seconds to press the footswitch after the setup is sent
MAX_FAILURES = 5  # wrong signatures in a row before the pedal stops listening for a while
LOCKOUT = 30  # seconds
NONCE_SIZE = 16
POLL_INTERVAL = 50  # ms between checks for a request, so that the programs aren't slowed down
ACTION_DELAY = 800  # ms between answering a request and the reload or restart it asked for
CONFIRM_DELAY = 2500  # ms between the footswitch and the restart, for the page to see that it worked
MIN_PASSWORD = 8  # characters, the same as the least that wpa2 allows for a network
MAX_PASSWORD = 63  # characters, the most that wpa2 allows for a network
MAX_SSID = 32
MUTE_UPDATE = 10000  # ms of silence from each request of an update, so that it ends if the page goes away
MUTE_SAVE = 400  # ms of silence for a write to settings.toml
BODY_TIMEOUT = 5  # seconds to wait for each part of the body of a request that came in parts
MAX_BODY = 16384  # bytes, more than the largest request of the page (the manifest of an update)

STATUS_TEXT = {
    200: "OK",
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not Found",
    405: "Method Not Allowed",
    408: "Request Timeout",
    409: "Conflict",
    429: "Too Many Requests",
    500: "Internal Server Error",
}

def whole_body(request: Any) -> bytes|None:
    """The body of a request, or None if not all of it arrived.

    The server gives up on the body after its socket_timeout, which is short so that a request
    doesn't hold up the program. The parts of a large body, such as those of an update, can be further
    apart than that, and a body that was cut short would fail its signature as if the password was
    wrong. So the rest of it is read here, with more time."""
    body = request.body or b""
    try:
        length = int(request.headers.get("Content-Length") or 0)
    except ValueError:
        return None
    if length > MAX_BODY:
        return None
    if len(body) >= length:
        return body[:length]
    sock = request.connection
    buffer = bytearray(1024)
    try:
        sock.settimeout(BODY_TIMEOUT)
        while len(body) < length:
            count = sock.recv_into(buffer, min(len(buffer), length - len(body)))
            if not count:
                return None
            body += bytes(buffer[:count])
    except OSError:  # TimeoutError is one too
        return None
    return body


# The results of Auth.check
OK = "ok"
NO_SESSION = "no-session"
DENIED = "denied"
LOCKED = "locked"


def now_ms() -> int:
    # Not time.monotonic(), which is a float that loses precision as the pedal stays on
    return time.monotonic_ns() // 1_000_000


# Names

def device_id(uid: bytes|None = None) -> str:
    """The last 4 hex digits of the id of the board, like 3F2A."""
    if uid is None:
        uid = microcontroller.cpu.uid
    return binascii.hexlify(bytes(uid)[-2:]).decode().upper()


def host_name(uid: bytes|None = None, custom: Any = None) -> str:
    """The name of the pedal on a network, like uchameleon-3f2a unless the player chose one. It is the
    name that the router is told, and with .local added it is the name that is announced over mDNS."""
    return custom or "uchameleon-" + device_id(uid).lower()


def parse_host(value: Any) -> str:
    """Checks the name that the player chose for the pedal, with or without .local. Returns the name
    in lowercase, or raises ValueError."""
    name = value.strip().lower() if type(value) is str else ""
    if name.endswith(".local"):
        name = name[:-6]
    if not 1 <= len(name) <= 63 or name[0] == "-" or name[-1] == "-" or not all(
        "a" <= c <= "z" or "0" <= c <= "9" or c == "-" for c in name
    ):
        raise ValueError("The pedal name can only have letters, numbers and hyphens")
    return name


def parse_ip(value: Any) -> str:
    """Checks the address that the player chose for the pedal on their wifi network. Returns it as
    text, or raises ValueError."""
    parts = value.strip().split(".") if type(value) is str else []
    if len(parts) != 4 or not all(p.isdigit() and len(p) <= 3 for p in parts):
        raise ValueError("The fixed address must be four numbers like 192.168.1.50")
    numbers = [int(p) for p in parts]
    if max(numbers) > 255 or numbers[0] in (0, 127) or numbers[0] >= 224 or numbers[3] in (0, 255):
        raise ValueError("That can't be the address of the pedal")
    return ".".join(str(n) for n in numbers)


def default_ssid(uid: bytes|None = None) -> str:
    return "uChameleon_" + device_id(uid)


def default_password(uid: bytes|None = None) -> str:
    return "uchameleon_" + device_id(uid)


# Proof of the password

def _sha256(data: bytes) -> bytes:
    # CircuitPython's hashlib only has new(), not sha256()
    return hashlib.new("sha256", data).digest()


def hmac_sha256(key: bytes, message: bytes) -> bytes:
    if len(key) > 64:
        key = _sha256(key)
    key = key + bytes(64 - len(key))
    inner = _sha256(bytes(b ^ 0x36 for b in key) + message)
    return _sha256(bytes(b ^ 0x5C for b in key) + inner)


def _equal(a: bytes, b: bytes) -> bool:
    if len(a) != len(b):
        return False
    result = 0
    for x, y in zip(a, b):
        result |= x ^ y
    return result == 0


def _message(counter: int, method: str, path: str, body: bytes) -> bytes:
    return "{}\n{}\n{}\n".format(counter, method, path).encode() + body


class Auth:
    """Challenge-response with the pedal password, so that the password is never sent.

    The page asks for a nonce (hello) and both sides work out key = HMAC(password, nonce). Each
    request then has a counter that is higher than the last one, and a signature of the counter,
    method, path and body with the key. A request that is copied can't be sent again, and one that
    is changed doesn't match its signature. After MAX_FAILURES wrong ones the pedal doesn't answer
    for LOCKOUT seconds. There is one session: a new hello ends the one before it."""

    def __init__(self, get_password: Callable, now: Callable = now_ms, random: Callable = os.urandom) -> None:
        self._get_password = get_password
        self._now = now
        self._random = random
        self._key = None
        self._failures = 0
        self._locked_until = 0
        self.counter = 0

    def hello(self) -> str:
        nonce = self._random(NONCE_SIZE)
        password = self._get_password()
        self._key = hmac_sha256(password.encode(), nonce) if password else None
        self.counter = 0
        return binascii.hexlify(nonce).decode()

    def locked_for(self) -> int:
        """Seconds until the pedal answers again, or 0."""
        remaining = self._locked_until - self._now()
        return (remaining + 999) // 1000 if remaining > 0 else 0

    def check(self, method: str, path: str, body: bytes, counter: Any, signature: Any) -> str:
        if self.locked_for():
            return LOCKED
        if self._key is None:
            return NO_SESSION
        try:
            counter = int(counter)
            signature = binascii.unhexlify(signature)
        except (TypeError, ValueError):
            return self._fail()
        expected = hmac_sha256(self._key, _message(counter, method, path, body))
        if not _equal(signature, expected) or counter <= self.counter:
            return self._fail()
        self.counter = counter
        self._failures = 0
        return OK

    def _fail(self) -> str:
        self._failures += 1
        if self._failures < MAX_FAILURES:
            return DENIED
        self._failures = 0
        self._locked_until = self._now() + LOCKOUT * 1000
        self._key = None
        return LOCKED

    def mask(self, label: str, data: bytes) -> bytes:
        """Hides data from someone who listens to the network, and shows it again when it is done a
        second time. Used for the passwords that are sent once the pedal password is known."""
        stream = b""
        block = 0
        while len(stream) < len(data):
            stream += hmac_sha256(self._key, "mask|{}|{}|{}".format(label, self.counter, block).encode())
            block += 1
        return bytes(a ^ b for a, b in zip(data, stream))


# What the remote settings can be

def _text(data: dict, name: str, label: str, low: int, high: int, ascii_only: bool = False) -> str:
    value = data.get(name)
    if type(value) is not str:
        raise ValueError("Enter the {}".format(label))
    if len(value) < low or len(value.encode()) > high:
        raise ValueError("The {} must be {} to {} characters".format(label, low, high))
    for c in value:
        if ord(c) < 32 or ord(c) == 127 or (ascii_only and ord(c) > 126):
            raise ValueError("The {} has a character that isn't allowed".format(label))
    return value


def parse_remote(data: dict, complete: bool, uid: bytes|None = None) -> dict:
    """Checks the wifi settings that the player entered and returns the keys of settings.toml to
    write, where None removes a key. The setup has to be complete, the later changes only what is
    sent. Raises ValueError with a message for the player."""
    if type(data) is not dict:
        raise ValueError("Invalid request")
    result = {}

    if complete or "password" in data:
        result["REMOTE_PASSWORD"] = _text(data, "password", "pedal password", MIN_PASSWORD, 128)

    if complete or "ap_password" in data:
        password = _text(data, "ap_password", "network password", MIN_PASSWORD, MAX_PASSWORD, True)
        if password == default_password(uid):
            raise ValueError("Choose a network password other than the default")
        result["REMOTE_AP_PASSWORD"] = password

    if "name" in data:  # empty goes back to the default name
        result["REMOTE_NAME"] = parse_host(data["name"]) if data["name"] else None

    if "ap_ssid" in data:
        result["REMOTE_AP_SSID"] = _text(data, "ap_ssid", "network name", 1, MAX_SSID)

    mode = data.get("mode")
    if mode is None and complete:
        mode = "ap"
    if mode == "wifi":
        result["CIRCUITPY_WIFI_SSID"] = _text(data, "wifi_ssid", "wifi name", 1, MAX_SSID)
        password = data.get("wifi_password", "")
        if type(password) is not str or len(password) > MAX_PASSWORD:
            raise ValueError("The wifi password must be at most {} characters".format(MAX_PASSWORD))
        result["CIRCUITPY_WIFI_PASSWORD"] = password
        ip = data.get("wifi_ip")
        if "wifi_ip" in data:  # empty goes back to the address that the router chooses
            result["REMOTE_IP"] = parse_ip(ip) if ip else None
    elif mode == "ap":
        # Not joining a network, so the supervisor has nothing to connect to at boot
        result["CIRCUITPY_WIFI_SSID"] = None
        result["CIRCUITPY_WIFI_PASSWORD"] = None
        result["REMOTE_IP"] = None
    elif mode is not None:
        raise ValueError("Invalid request")

    return result


class Api:
    """The requests that the pedal answers. handle() takes what the web server read from a request
    and returns the status code and a dict to send as JSON.

    programs is the programs module (get_all, get_current, get_info and load), which is passed in so that
    nothing here needs it to be imported. reset is called to restart the pedal."""

    def __init__(
        self,
        device: Any,
        programs: Any,
        reset: Callable|None = None,
        now: Callable = now_ms,
        random: Callable = os.urandom,
        uid: bytes|None = None,
        get: Callable = settings.get,
        save: Callable = settings.save,
        updates: Any = None,
    ) -> None:
        self.device = device
        self.programs = programs
        self._reset = reset if reset is not None else microcontroller.reset
        self._now = now
        self._uid = uid
        self._get = get
        self._save = save
        self.updates = updates if updates is not None else updater.Updater()
        self.auth = Auth(self._password, now, random)
        self._mute_until = 0
        self._setup = None  # the values that wait for the footswitch
        self._state = "idle"  # idle, pending, confirmed, expired, error
        self._actions = []

    def now(self) -> int:
        return self._now()

    def _password(self) -> str:
        return self._get("REMOTE_PASSWORD", "") or ""

    def is_setup(self) -> bool:
        """Whether the pedal still has to be set up, which is until a pedal password is set."""
        return not self._password()

    # Things to do after the response has been sent

    def later(self, action: Callable, delay: int = ACTION_DELAY) -> None:
        self._actions.append((self._now() + delay, action))

    def run_due(self) -> None:
        now = self._now()
        due = [item for item in self._actions if item[0] <= now]
        self._actions = [item for item in self._actions if item[0] > now]
        for _, action in due:
            action()

    # The setup that is confirmed with the footswitch

    @property
    def pending(self) -> bool:
        """Whether the player has to press the footswitch."""
        return self._state == "pending"

    # Writing to the flash holds up the program for a moment, which the audio would show as a stutter
    # or a buzz, so the output is silent while it is written

    def _mute(self, ms: int) -> None:
        self._mute_until = max(self._mute_until, self._now() + ms)
        self.device.muted = True

    def _unmute(self) -> None:
        self._mute_until = 0
        self.device.muted = False

    def tick(self) -> None:
        if self._mute_until and self._now() >= self._mute_until:
            self._unmute()
        if self._state == "pending" and self._now() >= self._setup[0]:
            self._state = "expired"
            self._setup = None

    def confirm(self) -> None:
        """The footswitch was pressed: saves the setup and restarts the pedal."""
        if self._state != "pending":
            return
        self._mute(MUTE_SAVE)
        try:
            self._save(self._setup[1])
        except OSError:
            self._state = "error"
        else:
            self._state = "confirmed"
            self.later(self._reset, CONFIRM_DELAY)
        self._setup = None

    def _setup_status(self) -> dict:
        result = {"status": self._state}
        if self._state == "pending":
            result["remaining"] = max(0, (self._setup[0] - self._now() + 999) // 1000)
        return result

    # Requests

    def hello(self) -> dict:
        return {
            "id": device_id(self._uid),
            "name": host_name(self._uid, self._get("REMOTE_NAME")) + ".local",
            "setup": self.is_setup(),
            "nonce": self.auth.hello(),
            "locked": self.auth.locked_for(),
        }

    def handle(
        self,
        method: str,
        path: str,
        counter: Any = None,
        signature: Any = None,
        body: bytes = b"",
    ) -> tuple:
        try:
            return self._handle(method, path, counter, signature, body or b"")
        except ValueError as e:
            return 400, {"error": "invalid", "message": str(e)}

    def _handle(self, method: str, path: str, counter: Any, signature: Any, body: bytes) -> tuple:
        if (method, path) == ("GET", "/api/hello"):
            return 200, self.hello()

        if path == "/api/setup":
            # Once the pedal has a password nothing here can change it. Only the page that is told
            # that the setup worked still asks for the status, in the moment before the restart.
            if not self.is_setup() and not (method == "GET" and self._state == "confirmed"):
                return 403, {"error": "configured"}
            return self._handle_setup(method, body)
        if self.is_setup():
            return 403, {"error": "setup"}

        if (method, path) not in (
            ("GET", "/api/settings"),
            ("PUT", "/api/settings"),
            ("PUT", "/api/remote"),
            ("POST", "/api/restart"),
            ("GET", "/api/update"),
            ("DELETE", "/api/update"),
            ("POST", "/api/update/begin"),
            ("PUT", "/api/update/file"),
            ("POST", "/api/update/commit"),
        ):
            return 404, {"error": "not-found"}

        result = self.auth.check(method, path, body, counter, signature)
        if result == LOCKED:
            return 429, {"error": "locked", "retry": self.auth.locked_for()}
        if result != OK:
            return 401, {"error": result}

        if path.startswith("/api/update"):
            return self._update(method, path, body)
        if method == "GET":
            return 200, self._settings()
        if path == "/api/restart":
            self.later(self._reset)
            return 200, {"restart": True}
        if path == "/api/remote":
            return self._put_remote(body)
        return self._put_settings(body)

    def _json(self, body: bytes) -> dict:
        try:
            data = json.loads(body)
        except (ValueError, TypeError):
            raise ValueError("Invalid request")
        if type(data) is not dict:
            raise ValueError("Invalid request")
        return data

    def _handle_setup(self, method: str, body: bytes) -> tuple:
        if method == "GET":
            self.tick()
            return 200, self._setup_status()
        if method == "DELETE":
            self._state = "idle"
            self._setup = None
            return 200, self._setup_status()
        if method == "POST":
            values = parse_remote(self._json(body), True, self._uid)
            self._setup = (self._now() + SETUP_TIMEOUT * 1000, values)
            self._state = "pending"
            return 200, self._setup_status()
        return 405, {"error": "method"}

    def _settings(self) -> dict:
        programs = self.programs.get_all()
        values = {key: self._get(key) for key in settings.SCHEMA}
        values["PROGRAM"] = self.programs.get_current()
        # What is heard, which isn't the file when a gain was changed without saving it
        values["INPUT_GAIN"] = self.device.base_input_gain
        values["OUTPUT_GAIN"] = self.device.output_gain
        values["INPUT_IMPEDANCE"] = self.device.input_impedance
        return {
            "values": values,
            "schema": settings.describe(programs),
            "programs": {name: self.programs.get_info(name) for name in programs},
            "version": self.updates.version(),
            "remote": {
                "mode": "wifi" if self._get("CIRCUITPY_WIFI_SSID") else "ap",
                "ap_ssid": self._get("REMOTE_AP_SSID") or default_ssid(self._uid),
                "wifi_ssid": self._get("CIRCUITPY_WIFI_SSID") or "",
                "wifi_ip": self._get("REMOTE_IP") or "",
                "name": host_name(self._uid, self._get("REMOTE_NAME")) + ".local",
                "name_custom": self._get("REMOTE_NAME") or "",
            },
        }

    def _update(self, method: str, path: str, body: bytes) -> tuple:
        try:
            if path == "/api/update":
                if method == "DELETE":
                    self._mute(MUTE_SAVE)
                    self.updates.abort()  # writes to the flash, and then there is nothing left to wait for
                    self._unmute()
                return 200, self.updates.status()
            self._mute(MUTE_UPDATE)
            data = self._json(body)
            if path == "/api/update/begin":
                return 200, self.updates.begin(data.get("manifest"))
            if path == "/api/update/file":
                return 200, self.updates.put(data.get("path"), data.get("offset"), data.get("data"))
            result = self.updates.commit()
            self.later(self._reset)
            return 200, result
        except updater.UpdateError as e:
            return e.status, dict(e.extra, error="update", message=e.message)

    def _put_settings(self, body: bytes) -> tuple:
        data = self._json(body)
        values = data.get("values")
        if type(values) is not dict or not values:
            raise ValueError("Invalid request")
        persist = data.get("persist", True) is not False

        programs = self.programs.get_all()
        values = {key: settings.validate(key, value, programs) for key, value in values.items()}

        # Gains are heard as soon as they are changed, and saved when the player lets go of the slider
        if "INPUT_IMPEDANCE" in values:
            self.device.input_impedance = values["INPUT_IMPEDANCE"]
        if "INPUT_GAIN" in values:
            self.device.base_input_gain = values["INPUT_GAIN"]
        if "OUTPUT_GAIN" in values:
            self.device.output_gain = values["OUTPUT_GAIN"]
        if not persist:
            return 200, {"saved": False, "restart": []}

        changed = {key: value for key, value in values.items() if value != self._get(key)}
        if "PROGRAM" in values and values["PROGRAM"] == self.programs.get_current():
            changed.pop("PROGRAM", None)
        try:
            if changed:
                self._mute(MUTE_SAVE)
                self._save(changed)
        except OSError:
            return 409, {"error": "storage", "message": "The pedal's storage is in use over USB"}

        if "PROGRAM" in changed:
            program = changed["PROGRAM"]
            self.later(lambda: self.programs.load(program, False))
        restart = [key for key in changed if settings.SCHEMA[key]["apply"] == "restart"]
        return 200, {"saved": True, "restart": restart}

    def _put_remote(self, body: bytes) -> tuple:
        data = self._json(body)
        # The passwords were hidden by the page, as the network could be listened to
        for name, label in (("password", "pedal"), ("ap_password", "ap"), ("wifi_password", "wifi")):
            if name in data:
                try:
                    data[name] = self.auth.mask(label, binascii.unhexlify(data[name])).decode()
                except (TypeError, ValueError):  # not hex, or not text once shown
                    raise ValueError("Invalid request")
        values = parse_remote(data, False, self._uid)
        if not values:
            raise ValueError("Invalid request")
        try:
            self._mute(MUTE_SAVE)
            self._save(values)
        except OSError:
            return 409, {"error": "storage", "message": "The pedal's storage is in use over USB"}
        self.later(self._reset)
        return 200, {"restart": True}


# The names of the pedal on its own network, so that nobody has to know its address. The pedal answers
# for this one and no other name: it isn't a DNS server for anything else.

NAMES = ("uchameleon.internal",)  # not .local, which phones and computers send to mDNS instead of the DNS server

# A phone or computer that joins the network asks for one of these addresses to find out if it has
# internet. They are answered, and the requests sent to the page, so that the page opens by itself as
# the sign-in page of the network. Any other name still gets "no such name".

PORTAL_NAMES = (
    "connectivitycheck.gstatic.com", "connectivitycheck.android.com", "clients3.google.com",  # Android
    "captive.apple.com",  # Apple
    "www.msftconnecttest.com", "dns.msftncsi.com", "www.msftncsi.com",  # Windows
    "detectportal.firefox.com",  # Firefox
)

PORTAL_PATHS = (
    "/generate_204",
    "/gen_204",
    "/hotspot-detect.html",
    "/library/test/success.html",
    "/connecttest.txt",
    "/ncsi.txt",
    "/redirect",
    "/canonical.html",
    "/success.txt",
    "/check_network_status.txt",
)


def dns_answer(query: bytes, ip: bytes, names: tuple = NAMES + PORTAL_NAMES) -> bytes|None:
    """The answer to a DNS question: the address of the pedal if the name is one of names, and "no such
    name" for any other. Returns None for something that isn't a question. A name of the pedal that is
    asked for as something else than an address (IPv6) gets an empty answer."""
    if len(query) < 17 or query[2] & 0xF8 or query[4:6] != b"\x00\x01":  # a standard query of one question
        return None
    i = 12
    labels = []
    while i < len(query) and query[i]:
        if query[i] & 0xC0:  # a compressed name can't be in the question
            return None
        labels.append(query[i + 1:i + 1 + query[i]])
        i += query[i] + 1
    end = i + 5  # the zero that ends the name, then the type and the class
    if end > len(query):
        return None
    try:
        name = ".".join(str(label, "utf-8") for label in labels).lower()
    except ValueError:
        name = ""
    known = name in names
    is_address = query[i + 1:i + 3] == b"\x00\x01"
    flags = b"\x81\x80" if known else b"\x81\x83"  # the second is "no such name"
    reply = query[:2] + flags + b"\x00\x01" + (b"\x00\x01" if known and is_address else b"\x00\x00") + b"\x00\x00\x00\x00"
    reply += query[12:end]
    if known and is_address:
        reply += b"\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x3c\x00\x04" + ip
    return reply


HELLO_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET",
    "Access-Control-Allow-Private-Network": "true",
    "Access-Control-Max-Age": "600",
}


class Dns:
    """Answers the DNS questions of the clients of the pedal's own network."""

    def __init__(self, pool: Any, address: str, names: tuple = NAMES + PORTAL_NAMES) -> None:
        self._names = names
        self._ip = bytes(int(part) for part in address.split("."))
        self._socket = pool.socket(pool.AF_INET, pool.SOCK_DGRAM)
        self._socket.bind(("0.0.0.0", 53))
        self._socket.setblocking(False)
        self._buffer = bytearray(256)

    def poll(self) -> None:
        for _ in range(4):  # as many as wait, but a few, as the program has to go on
            try:
                size, address = self._socket.recvfrom_into(self._buffer)
            except OSError:
                return  # nothing is waiting
            reply = dns_answer(bytes(self._buffer[:size]), self._ip, self._names)
            if reply:
                self._socket.sendto(reply, address)


class Remote:
    """The wifi network and the web server that serve the Api."""

    def __init__(self, device: Any, programs: Any, uid: bytes|None = None, api: Api|None = None) -> None:
        self.device = device
        self.api = api if api is not None else Api(device, programs, uid=uid)
        self._uid = uid
        self._server = None
        self._mdns = None
        self._dns = None
        self._ap = False
        self._next_poll = 0
        self._leds_held = False

    def start(self) -> bool:
        """Connects to the wifi network, or makes one, and starts the server. Returns False if that
        isn't possible."""
        import socketpool
        import wifi
        from adafruit_httpserver import Server, Request, Response, JSONResponse, FileResponse, Redirect

        host = self._connect(wifi)
        if host is None:
            return False

        server = Server(socketpool.SocketPool(wifi.radio), "/www", debug=False)

        def respond(request: Request) -> Response:
            # Any page may ask who the pedal is, so that a web page can find it on the network. Nothing
            # else is shared, as that is all the hello says
            headers = {"Cache-Control": "no-store"}
            if request.path == "/api/hello":
                headers.update(HELLO_HEADERS)
                if request.method == "OPTIONS":
                    return Response(request, "", status=(204, "No Content"), headers=headers)
            try:
                body = whole_body(request)
                if body is None:
                    status, data = 408, {"error": "incomplete"}
                else:
                    status, data = self.api.handle(
                        request.method,
                        request.path,
                        request.headers.get("X-Counter"),
                        request.headers.get("X-Signature"),
                        body,
                    )
            except Exception:  # an error of this must not stop the server or the program
                status, data = 500, {"error": "failure"}
            return JSONResponse(
                request,
                data,
                status=(status, STATUS_TEXT.get(status, "Error")),
                headers=headers,
            )

        for path, methods in (
            ("/api/hello", ["GET", "OPTIONS"]),
            ("/api/setup", ["GET", "POST", "DELETE"]),
            ("/api/settings", ["GET", "PUT"]),
            ("/api/remote", "PUT"),
            ("/api/restart", "POST"),
            ("/api/update", ["GET", "DELETE"]),
            ("/api/update/begin", "POST"),
            ("/api/update/file", "PUT"),
            ("/api/update/commit", "POST"),
        ):
            server.route(path, methods)(respond)

        @server.route("/", "GET")
        def index(request: Request) -> Response:
            return FileResponse(request, "index.html", "/www", headers={"Cache-Control": "no-store"})

        @server.route("/montserrat.woff2", "GET")
        def font(request: Request) -> Response:
            # The page asks for it each time that it opens, and the server sends nothing that lets a browser
            # keep it, so say so
            return FileResponse(request, "montserrat.woff2", "/www", headers={"Cache-Control": "public, max-age=604800"})

        if self._ap:
            # uchameleon.internal is the pedal on its own network, and joining it
            # opens the page as the sign-in page
            def portal(request: Request) -> Response:
                return Redirect(request, "http://" + host + "/")

            for path in PORTAL_PATHS:
                server.route(path, "GET")(portal)
            try:
                self._dns = Dns(socketpool.SocketPool(wifi.radio), host, NAMES + (self._host() + ".local",) + PORTAL_NAMES)
            except Exception:  # without it the page is still at the address of the pedal
                self._dns = None

        server.socket_timeout = 0.5  # seconds a request may take to arrive, as it holds up the program
        server.start(host, PORT)
        self._server = server
        # The setup page reads this from the USB serial port to open the pedal, and so can a person
        print("uChameleon remote: " + json.dumps({
            "ip": host, "name": self._host() + ".local", "mode": "ap" if self._ap else "wifi",
        }))
        return True

    def _host(self) -> str:
        return host_name(self._uid, settings.get("REMOTE_NAME"))

    def _fix_address(self, wifi: Any) -> None:
        """Takes the address that the player chose, with the mask and the gateway that the router gave.
        Without it, or if that doesn't work, the pedal keeps the address that the router chose."""
        ip = settings.get("REMOTE_IP")
        if not ip or str(wifi.radio.ipv4_address) == ip:
            return
        try:
            import ipaddress
            wifi.radio.set_ipv4_address(
                ipv4=ipaddress.ip_address(ip),
                netmask=wifi.radio.ipv4_subnet,
                gateway=wifi.radio.ipv4_gateway,
                ipv4_dns=wifi.radio.ipv4_dns,
            )
        except Exception:
            pass

    def _connect(self, wifi: Any) -> str|None:
        """Returns the address of the pedal on the network that it is on or made."""
        ssid = settings.get("CIRCUITPY_WIFI_SSID")
        if ssid:
            try:
                wifi.radio.hostname = self._host()  # what the router shows, and may resolve
            except (AttributeError, ValueError, RuntimeError, OSError):
                pass
            if not wifi.radio.connected:
                try:
                    wifi.radio.connect(ssid, settings.get("CIRCUITPY_WIFI_PASSWORD", ""), timeout=5)
                except (ConnectionError, OSError, TimeoutError, RuntimeError):
                    pass
            if wifi.radio.connected:
                self._fix_address(wifi)  # before the name is announced with it
                try:
                    import mdns
                    self._mdns = mdns.Server(wifi.radio)
                    self._mdns.hostname = self._host()
                    self._mdns.advertise_service(service_type="_http", protocol="_tcp", port=PORT)
                except (ImportError, RuntimeError, OSError):
                    pass
                return str(wifi.radio.ipv4_address)

        # The pedal makes its own network, which is also what it does when the other can't be joined
        self._ap = True
        if not wifi.radio.ap_active:
            wifi.radio.start_ap(
                ssid=settings.get("REMOTE_AP_SSID") or default_ssid(self._uid),
                password=settings.get("REMOTE_AP_PASSWORD") or default_password(self._uid),
            )
        return str(wifi.radio.ipv4_address_ap)

    def update(self) -> None:
        """Called by the main loop of the program."""
        now = self.api.now()
        self.api.run_due()

        self.api.tick()
        if self.api.pending:
            # Both LEDs blink until the footswitch is pressed or the time is up
            self.device.hold_leds((now // 250) % 2 == 0)
            self._leds_held = True
            if self.device.left_button.pressed:
                self.api.confirm()
        elif self._leds_held:
            self.device.hold_leds(None)
            self._leds_held = False

        if self._server is not None and now >= self._next_poll:
            self._next_poll = now + POLL_INTERVAL
            try:
                self._server.poll()
            except Exception:  # a client that goes away halfway through a request
                pass
            if self._dns is not None:
                try:
                    self._dns.poll()
                except Exception:
                    pass


def start(device: Any, programs: Any) -> Remote|None:
    """Returns the Remote that serves the pedal, or None if it isn't to be remote controlled: the
    board has no wifi, or REMOTE is false in settings.toml."""
    if not settings.get("REMOTE", True):
        return None
    try:
        import wifi  # noqa: F401
    except ImportError:
        return None
    remote = Remote(device, programs)
    return remote if remote.start() else None
