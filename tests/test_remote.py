# SPDX-FileCopyrightText: 2026 Cooper Dalrymple (@relic-se)
#
# SPDX-License-Identifier: GPLv3

"""Tests of the remote control that run on a computer: how the pedal proves who is asking, the
setup that the footswitch confirms, and what the requests do. Nothing here needs a network."""

import binascii
import hashlib
import hmac
import json

import pytest

import programs
import remote
from remote import Api, Auth, Remote

UID = bytes.fromhex("e66130c1f3a53f2a")  # the last 4 hex digits are 3F2A
PASSWORD = "correct horse"
NETWORK = "pedal network 1"


class Clock:
    def __init__(self):
        self.ms = 1_000

    def __call__(self):
        return self.ms

    def advance(self, seconds):
        self.ms += int(seconds * 1000)


class Button:
    pressed = False


class Device:
    def __init__(self):
        self.base_input_gain = 8.0
        self.output_gain = 3
        self.input_impedance = 40
        self.muted = False
        self.left_button = Button()
        self.held = None
        self.hold_calls = []

    def hold_leds(self, value):
        self.held = value
        self.hold_calls.append(value)


class Programs:
    def __init__(self):
        self.loaded = []

    def get_all(self):
        return ("chorus.py", "distortion.py", "echo.py")

    def get_current(self):
        return "distortion.py"

    def get_info(self, program):
        return {"chorus.py": {"title": "Chorus", "knobs": ["MIX", "RATE", "DEPTH"]}}.get(program, {})

    def load(self, program, save=True):
        self.loaded.append((program, save))


class Pedal:
    """An Api with the settings file, the clock and the restart replaced by something to look at."""

    def __init__(self, configured=True, storage_error=False):
        self.clock = Clock()
        self.device = Device()
        self.programs = Programs()
        self.file = {"SAMPLE_RATE": 44100, "MONO": True, "USB_AUDIO": True}
        if configured:
            self.file.update(REMOTE_PASSWORD=PASSWORD, REMOTE_AP_PASSWORD=NETWORK, REMOTE_AP_SSID="Mine")
        self.saves = []
        self.resets = 0
        self.storage_error = storage_error
        self.api = Api(
            self.device,
            self.programs,
            reset=self.reset,
            now=self.clock,
            random=self.random,
            uid=UID,
            get=self.get,
            save=self.save,
        )

    def random(self, size):
        """A different nonce each time."""
        self.nonces = getattr(self, "nonces", 0) + 1
        return bytes([self.nonces]) * size

    def get(self, key, default=None):
        return self.file.get(key, default)

    def save(self, values):
        if self.storage_error:
            raise OSError("read-only")
        self.saves.append(values)
        for key, value in values.items():
            if value is None:
                self.file.pop(key, None)
            else:
                self.file[key] = value

    def reset(self):
        self.resets += 1

    def finish(self):
        """Lets the time pass that the pedal waits before it reloads or restarts."""
        self.clock.advance(3)
        self.api.run_due()


class Client:
    """The page: it knows the password and signs what it asks."""

    def __init__(self, pedal, password=PASSWORD):
        self.pedal = pedal
        self.password = password
        self.counter = 0
        self.key = None

    def hello(self):
        status, data = self.pedal.api.handle("GET", "/api/hello")
        assert status == 200
        self.counter = 0
        self.key = hmac.new(self.password.encode(), bytes.fromhex(data["nonce"]), hashlib.sha256).digest()
        return data

    def request(self, method, path, body=None, counter=None, signature=None, tamper=b""):
        raw = b"" if body is None else json.dumps(body).encode()
        if counter is None:
            self.counter += 1
            counter = self.counter
        if signature is None:
            message = "{}\n{}\n{}\n".format(counter, method, path).encode() + raw
            signature = hmac.new(self.key, message, hashlib.sha256).hexdigest()
        return self.pedal.api.handle(method, path, str(counter), signature, raw + tamper)

    def mask(self, label, text, counter):
        stream = b""
        block = 0
        while len(stream) < len(text.encode()):
            stream += hmac.new(self.key, "mask|{}|{}|{}".format(label, counter, block).encode(), hashlib.sha256).digest()
            block += 1
        return bytes(a ^ b for a, b in zip(text.encode(), stream)).hex()


@pytest.fixture
def pedal():
    return Pedal()


@pytest.fixture
def client(pedal):
    client = Client(pedal)
    client.hello()
    return client


# Names

def test_the_default_network_is_named_after_the_id_of_the_board():
    assert remote.device_id(UID) == "3F2A"
    assert remote.default_ssid(UID) == "uChameleon_3F2A"
    assert remote.default_password(UID) == "uchameleon_3F2A"
    assert 8 <= len(remote.default_password(UID)) <= 63  # what wpa2 accepts


# Proof of the password

@pytest.mark.parametrize("key_size", [0, 1, 32, 64, 65, 200])
@pytest.mark.parametrize("message_size", [0, 1, 55, 56, 64, 1000])
def test_hmac_is_the_standard_one(key_size, message_size):
    key = bytes(range(key_size % 256)) if key_size < 256 else b""
    key = (key * 4)[:key_size]
    message = bytes(i % 251 for i in range(message_size))
    assert remote.hmac_sha256(key, message) == hmac.new(key, message, hashlib.sha256).digest()


def test_hmac_only_needs_what_the_hashlib_of_circuitpython_has(monkeypatch):
    # CircuitPython's hashlib has new() and nothing else: no sha256(), no algorithms_available
    class CircuitPythonHashlib:
        new = staticmethod(hashlib.new)

    monkeypatch.setattr(remote, "hashlib", CircuitPythonHashlib)
    assert remote.hmac_sha256(b"key", b"message") == hmac.new(b"key", b"message", hashlib.sha256).digest()


def test_a_signed_request_is_accepted_and_the_counter_moves_on(pedal, client):
    status, data = client.request("GET", "/api/settings")
    assert status == 200
    status, data = client.request("GET", "/api/settings")
    assert status == 200


def test_a_request_that_is_sent_again_is_refused(pedal, client):
    assert client.request("GET", "/api/settings")[0] == 200
    replay = client.request("GET", "/api/settings", counter=client.counter, signature=None)
    assert replay[0] == 401
    assert replay[1]["error"] == "denied"


def test_a_request_that_was_changed_is_refused(pedal, client):
    status, data = client.request("PUT", "/api/settings", {"values": {"MONO": False}}, tamper=b" ")
    assert status == 401
    assert pedal.saves == []


def test_a_request_to_another_path_than_the_signed_one_is_refused(pedal, client):
    counter = client.counter + 1
    message = "{}\nGET\n/api/settings\n".format(counter).encode()
    signature = hmac.new(client.key, message, hashlib.sha256).hexdigest()
    assert pedal.api.handle("POST", "/api/restart", str(counter), signature, b"")[0] == 401
    assert pedal.resets == 0


def test_a_request_without_a_session_asks_for_a_new_one(pedal):
    client = Client(pedal)
    client.key = b"unknown"
    status, data = client.request("GET", "/api/settings")
    assert (status, data["error"]) == (401, "no-session")


def test_a_new_hello_ends_the_session_before_it(pedal, client):
    assert client.request("GET", "/api/settings")[0] == 200
    newer = Client(pedal)
    newer.hello()
    assert client.request("GET", "/api/settings")[0] == 401  # the key of its nonce is gone
    assert newer.request("GET", "/api/settings")[0] == 200


def test_a_wrong_password_is_refused_and_the_pedal_stops_listening_after_five(pedal):
    liar = Client(pedal, "not the password")
    liar.hello()
    results = [liar.request("GET", "/api/settings") for _ in range(remote.MAX_FAILURES)]
    assert [status for status, _ in results[:-1]] == [401] * (remote.MAX_FAILURES - 1)
    assert results[-1][0] == 429
    assert results[-1][1]["retry"] == remote.LOCKOUT

    # Even the right password has to wait
    right = Client(pedal)
    right.hello()
    assert right.request("GET", "/api/settings")[0] == 429

    pedal.clock.advance(remote.LOCKOUT + 1)
    right.hello()
    assert right.request("GET", "/api/settings")[0] == 200


def test_a_good_request_clears_the_wrong_ones(pedal, client):
    liar = Client(pedal, "not the password")
    for _ in range(remote.MAX_FAILURES - 1):
        liar.hello()
        assert liar.request("GET", "/api/settings")[0] == 401
        client.hello()
        assert client.request("GET", "/api/settings")[0] == 200
    # Four were wrong and none locked it, because each good one started the count again
    assert pedal.api.auth.locked_for() == 0


def test_asking_for_a_new_nonce_does_not_reset_the_wrong_tries(pedal):
    liar = Client(pedal, "not the password")
    for _ in range(remote.MAX_FAILURES - 1):
        liar.hello()
        assert liar.request("GET", "/api/settings")[0] == 401
    liar.hello()
    assert liar.request("GET", "/api/settings")[0] == 429


def test_a_malformed_signature_counts_as_wrong(pedal, client):
    assert client.request("GET", "/api/settings", signature="zz")[0] == 401
    assert pedal.api.handle("GET", "/api/settings", "abc", "00")[0] == 401


def test_masked_data_is_shown_again_by_doing_it_twice(pedal, client):
    client.request("GET", "/api/settings")
    secret = "a password that is longer than one block of the hash, to use two of them"
    masked = client.mask("pedal", secret, pedal.api.auth.counter)
    assert secret.encode().hex() != masked
    assert pedal.api.auth.mask("pedal", bytes.fromhex(masked)).decode() == secret


def test_the_pedal_and_the_page_agree():
    """The values were made by the javascript of www/index.html, run with node, from this key, the
    counter 7 and the label "ap". If either side changes, the page can no longer unlock the pedal."""
    key = bytes.fromhex("85edb195b992f399c1efbb21b95302c154ece9a113c65497347e12f728dc869d")
    masked = (
        "99c1fa1fff3934619a25ca2065c0207ca89e2977a65df74ed12c94d6f22cfdc04f2abc109adb8be2e22e2aa0"
        "17830348c94a2253a0830f8d6dcbd39295d925cbac98a3983d056195"
    )
    signature = "eaa6d36a96e2da2b804728a3dffb521597188f0325c78ce8dabcf6f1e195c7f6"

    auth = Auth(lambda: PASSWORD)
    auth._key = key
    auth.counter = 7
    secret = "a password that is longer than one block of the hash, to use two of them"
    assert auth.mask("ap", bytes.fromhex(masked)).decode() == secret

    body = '{"a":"é"}'.encode()  # the page signs the utf-8 of the body
    auth.counter = 6
    assert auth.check("PUT", "/api/remote", body, "7", signature) == remote.OK


# Setup

def setup_request(**changes):
    body = {"password": "a new pedal password", "mode": "ap", "ap_ssid": "My pedal", "ap_password": "a new network password"}
    body.update(changes)
    return body


def test_a_new_pedal_only_answers_the_setup():
    pedal = Pedal(configured=False)
    status, data = pedal.api.handle("GET", "/api/hello")
    assert data["setup"] is True
    assert data["id"] == "3F2A"
    for method, path in (("GET", "/api/settings"), ("PUT", "/api/settings"), ("PUT", "/api/remote"), ("POST", "/api/restart")):
        assert pedal.api.handle(method, path, "1", "00")[0] == 403
    assert pedal.api.handle("GET", "/api/setup")[1] == {"status": "idle"}


def test_the_setup_is_not_saved_until_the_footswitch_is_pressed():
    pedal = Pedal(configured=False)
    status, data = pedal.api.handle("POST", "/api/setup", body=json.dumps(setup_request()).encode())
    assert (status, data["status"], data["remaining"]) == (200, "pending", remote.SETUP_TIMEOUT)
    assert pedal.api.pending
    assert pedal.saves == []

    pedal.clock.advance(10)
    assert pedal.api.handle("GET", "/api/setup")[1] == {"status": "pending", "remaining": 20}

    pedal.api.confirm()
    assert pedal.api.handle("GET", "/api/setup")[1] == {"status": "confirmed"}
    assert pedal.saves == [{
        "REMOTE_PASSWORD": "a new pedal password",
        "REMOTE_AP_PASSWORD": "a new network password",
        "REMOTE_AP_SSID": "My pedal",
        "CIRCUITPY_WIFI_SSID": None,
        "CIRCUITPY_WIFI_PASSWORD": None,
        "REMOTE_IP": None,
    }]
    assert pedal.resets == 0  # the page gets to see that it worked first
    pedal.finish()
    assert pedal.resets == 1
    assert pedal.api.is_setup() is False


def test_the_setup_runs_out_if_the_footswitch_is_not_pressed():
    pedal = Pedal(configured=False)
    pedal.api.handle("POST", "/api/setup", body=json.dumps(setup_request()).encode())
    pedal.clock.advance(remote.SETUP_TIMEOUT + 1)
    pedal.api.tick()
    assert not pedal.api.pending
    assert pedal.api.handle("GET", "/api/setup")[1] == {"status": "expired"}
    pedal.api.confirm()  # a press that is too late
    assert pedal.saves == []


def test_the_setup_can_be_cancelled():
    pedal = Pedal(configured=False)
    pedal.api.handle("POST", "/api/setup", body=json.dumps(setup_request()).encode())
    assert pedal.api.handle("DELETE", "/api/setup")[1] == {"status": "idle"}
    pedal.api.confirm()
    assert pedal.saves == []


def test_the_setup_reports_storage_that_is_in_use_over_usb():
    pedal = Pedal(configured=False, storage_error=True)
    pedal.api.handle("POST", "/api/setup", body=json.dumps(setup_request()).encode())
    pedal.api.confirm()
    assert pedal.api.handle("GET", "/api/setup")[1] == {"status": "error"}
    pedal.finish()
    assert pedal.resets == 0


@pytest.mark.parametrize("changes", [
    {"ap_password": remote.default_password(UID)},  # the default can't be kept
    {"ap_password": "short"},
    {"ap_password": "x" * 64},
    {"ap_password": "pässword that isn't ascii"},
    {"password": "short"},
    {"password": 12345678},
    {"ap_ssid": ""},
    {"ap_ssid": "x" * 33},
    {"mode": "wifi"},  # without the name of the wifi
    {"mode": "bluetooth"},
])
def test_a_setup_with_values_that_are_not_allowed_is_refused(changes):
    pedal = Pedal(configured=False)
    status, data = pedal.api.handle("POST", "/api/setup", body=json.dumps(setup_request(**changes)).encode())
    assert status == 400
    assert data["message"]
    assert not pedal.api.pending


def test_a_setup_without_a_network_password_is_refused():
    pedal = Pedal(configured=False)
    body = setup_request()
    del body["ap_password"]
    assert pedal.api.handle("POST", "/api/setup", body=json.dumps(body).encode())[0] == 400


def test_the_setup_can_join_a_wifi_network():
    pedal = Pedal(configured=False)
    body = setup_request(mode="wifi", wifi_ssid="Home", wifi_password="home password")
    pedal.api.handle("POST", "/api/setup", body=json.dumps(body).encode())
    pedal.api.confirm()
    assert pedal.saves[0]["CIRCUITPY_WIFI_SSID"] == "Home"
    assert pedal.saves[0]["CIRCUITPY_WIFI_PASSWORD"] == "home password"
    assert pedal.saves[0]["REMOTE_AP_PASSWORD"] == "a new network password"  # for when it can't join


def test_the_setup_is_closed_once_the_pedal_has_a_password(pedal):
    assert pedal.api.handle("GET", "/api/setup")[0] == 403
    assert pedal.api.handle("POST", "/api/setup", body=json.dumps(setup_request()).encode())[0] == 403
    assert pedal.saves == []


def test_the_setup_that_worked_can_not_be_changed_before_the_restart():
    pedal = Pedal(configured=False)
    pedal.api.handle("POST", "/api/setup", body=json.dumps(setup_request()).encode())
    pedal.api.confirm()
    assert pedal.api.handle("GET", "/api/setup")[1] == {"status": "confirmed"}
    saves = len(pedal.saves)
    assert pedal.api.handle("POST", "/api/setup", body=json.dumps(setup_request(password="taken over")).encode())[0] == 403
    assert pedal.api.handle("DELETE", "/api/setup")[0] == 403
    assert len(pedal.saves) == saves
    assert pedal.file["REMOTE_PASSWORD"] == "a new pedal password"


def test_the_setup_is_not_json(pedal):
    pedal = Pedal(configured=False)
    assert pedal.api.handle("POST", "/api/setup", body=b"not json")[0] == 400
    assert pedal.api.handle("POST", "/api/setup", body=b"[1]")[0] == 400


# The settings

def test_the_settings_do_not_contain_a_password(pedal, client):
    pedal.file["CIRCUITPY_WIFI_SSID"] = "Home"
    pedal.file["CIRCUITPY_WIFI_PASSWORD"] = "wifi secret"
    status, data = client.request("GET", "/api/settings")
    assert status == 200
    text = json.dumps(data)
    for secret in (PASSWORD, NETWORK, "wifi secret"):
        assert secret not in text
    assert data["remote"] == {"mode": "wifi", "ap_ssid": "Mine", "wifi_ssid": "Home", "wifi_ip": "", "name": "uchameleon-" + remote.device_id(UID).lower() + ".local", "name_custom": ""}


def test_the_settings_describe_each_program(client):
    status, data = client.request("GET", "/api/settings")
    assert status == 200
    assert data["programs"] == {
        "chorus.py": {"title": "Chorus", "knobs": ["MIX", "RATE", "DEPTH"]},
        "distortion.py": {},
        "echo.py": {},
    }


def test_the_settings_are_what_the_pedal_does(pedal, client):
    pedal.device.base_input_gain = 12.5  # changed without saving
    pedal.device.input_impedance = 20
    status, data = client.request("GET", "/api/settings")
    assert data["values"] == {
        "PROGRAM": "distortion.py",
        "INPUT_GAIN": 12.5,
        "OUTPUT_GAIN": 3,
        "INPUT_IMPEDANCE": 20,
        "SAMPLE_RATE": 44100,
        "MONO": True,
        "USB_AUDIO": True,
    }
    assert data["schema"]["PROGRAM"]["choices"] == ["chorus.py", "distortion.py", "echo.py"]


def test_the_gains_are_heard_before_they_are_saved(pedal, client):
    status, data = client.request("PUT", "/api/settings", {"values": {"INPUT_GAIN": 20, "OUTPUT_GAIN": 10}, "persist": False})
    assert (status, data) == (200, {"saved": False, "restart": []})
    assert (pedal.device.base_input_gain, pedal.device.output_gain) == (20.0, 10)
    assert pedal.saves == []

    status, data = client.request("PUT", "/api/settings", {"values": {"INPUT_GAIN": 20, "OUTPUT_GAIN": 10}})
    assert (status, data) == (200, {"saved": True, "restart": []})
    assert pedal.saves == [{"INPUT_GAIN": 20.0, "OUTPUT_GAIN": 10}]


def test_the_input_impedance_is_heard_and_saved(pedal, client):
    status, data = client.request("PUT", "/api/settings", {"values": {"INPUT_IMPEDANCE": 10}})
    assert (status, data) == (200, {"saved": True, "restart": []})
    assert pedal.device.input_impedance == 10
    assert pedal.saves == [{"INPUT_IMPEDANCE": 10}]


def test_settings_that_need_a_restart_say_so(pedal, client):
    status, data = client.request("PUT", "/api/settings", {"values": {"SAMPLE_RATE": 48000, "MONO": True}})
    assert (status, data) == (200, {"saved": True, "restart": ["SAMPLE_RATE"]})  # MONO is the same
    assert pedal.saves == [{"SAMPLE_RATE": 48000}]
    assert pedal.resets == 0
    status, data = client.request("POST", "/api/restart")
    assert (status, data) == (200, {"restart": True})
    pedal.finish()
    assert pedal.resets == 1


def test_a_program_is_loaded_after_the_response(pedal, client):
    status, data = client.request("PUT", "/api/settings", {"values": {"PROGRAM": "echo.py"}})
    assert status == 200
    assert pedal.saves == [{"PROGRAM": "echo.py"}]
    assert pedal.programs.loaded == []
    pedal.finish()
    assert pedal.programs.loaded == [("echo.py", False)]  # already saved


def test_the_program_that_is_running_is_not_loaded_again(pedal, client):
    client.request("PUT", "/api/settings", {"values": {"PROGRAM": "distortion.py"}})
    pedal.finish()
    assert pedal.programs.loaded == []


@pytest.mark.parametrize("values", [
    {"PROGRAM": "boot.py"},
    {"INPUT_GAIN": 100},
    {"OUTPUT_GAIN": "loud"},
    {"INPUT_IMPEDANCE": 30},
    {"REMOTE_PASSWORD": "changed"},  # only the remote access screen changes that
    {"CIRCUITPY_WEB_API_PASSWORD": "open"},
    {},
])
def test_settings_that_are_not_allowed_are_refused(pedal, client, values):
    status, data = client.request("PUT", "/api/settings", {"values": values})
    assert status == 400
    assert pedal.saves == []
    assert pedal.device.base_input_gain == 8.0


def test_storage_that_is_in_use_over_usb_is_reported(client):
    client.pedal.storage_error = True
    status, data = client.request("PUT", "/api/settings", {"values": {"MONO": False}})
    assert (status, data["error"]) == (409, "storage")


def test_unknown_requests_are_not_found(client):
    assert client.request("GET", "/api/remote")[0] == 404
    assert client.request("GET", "/etc/passwd")[0] == 404


# The remote access settings

def test_a_new_pedal_password_is_sent_hidden_and_saved(pedal, client):
    client.request("GET", "/api/settings")
    counter = client.counter + 1
    body = {
        "mode": "ap",
        "ap_ssid": "Renamed",
        "password": client.mask("pedal", "another pedal password", counter),
        "ap_password": client.mask("ap", "another network", counter),
    }
    status, data = client.request("PUT", "/api/remote", body)
    assert (status, data) == (200, {"restart": True})
    assert pedal.saves == [{
        "REMOTE_PASSWORD": "another pedal password",
        "REMOTE_AP_PASSWORD": "another network",
        "REMOTE_AP_SSID": "Renamed",
        "CIRCUITPY_WIFI_SSID": None,
        "CIRCUITPY_WIFI_PASSWORD": None,
        "REMOTE_IP": None,
    }]
    assert pedal.resets == 0
    pedal.finish()
    assert pedal.resets == 1


def test_a_password_that_was_not_hidden_is_not_accepted_as_one(pedal, client):
    status, data = client.request("PUT", "/api/remote", {"password": "plain text password"})
    assert status == 400
    assert pedal.saves == []


def test_a_network_password_can_not_be_the_default_later_either(pedal, client):
    counter = client.counter + 1
    body = {"ap_password": client.mask("ap", remote.default_password(UID), counter)}
    assert client.request("PUT", "/api/remote", body)[0] == 400


def test_joining_a_wifi_network_later(pedal, client):
    counter = client.counter + 1
    body = {"mode": "wifi", "wifi_ssid": "Home", "wifi_password": client.mask("wifi", "home password", counter)}
    status, data = client.request("PUT", "/api/remote", body)
    assert status == 200
    assert pedal.saves == [{"CIRCUITPY_WIFI_SSID": "Home", "CIRCUITPY_WIFI_PASSWORD": "home password"}]


# The footswitch, which Remote.update looks at

def test_both_leds_blink_until_the_footswitch_confirms_the_setup():
    pedal = Pedal(configured=False)
    unit = Remote(pedal.device, pedal.programs, UID, pedal.api)
    unit.update()
    assert pedal.device.hold_calls == []

    pedal.api.handle("POST", "/api/setup", body=json.dumps(setup_request()).encode())
    unit.update()
    pedal.clock.advance(0.3)
    unit.update()
    assert pedal.device.hold_calls == [True, False]  # blinking
    assert pedal.saves == []

    pedal.device.left_button.pressed = True
    unit.update()
    assert pedal.api.handle("GET", "/api/setup")[1] == {"status": "confirmed"}

    pedal.device.left_button.pressed = False
    unit.update()
    assert pedal.device.held is None  # given back to the program
    pedal.clock.advance(3)
    unit.update()
    assert pedal.resets == 1


def test_the_footswitch_does_nothing_without_a_setup_to_confirm(pedal):
    unit = Remote(pedal.device, pedal.programs, UID, pedal.api)
    pedal.device.left_button.pressed = True
    unit.update()
    assert pedal.saves == []
    assert pedal.device.hold_calls == []


def test_the_leds_go_back_to_the_program_when_the_setup_runs_out():
    pedal = Pedal(configured=False)
    unit = Remote(pedal.device, pedal.programs, UID, pedal.api)
    pedal.api.handle("POST", "/api/setup", body=json.dumps(setup_request()).encode())
    unit.update()
    pedal.clock.advance(remote.SETUP_TIMEOUT + 1)
    unit.update()
    assert pedal.device.held is None


# The program that has the remote control

@pytest.fixture
def fresh_programs(monkeypatch):
    monkeypatch.setattr(programs, "_remote", None)


def test_a_pedal_without_wifi_has_no_remote_control(fresh_programs):
    programs._update_remote(Device())
    assert programs._remote is False


def test_a_failure_of_the_remote_control_does_not_stop_the_program(fresh_programs, monkeypatch):
    class Broken:
        def update(self):
            raise RuntimeError("the radio went away")

    device = Device()
    monkeypatch.setattr(remote, "start", lambda device, module: Broken())
    programs._update_remote(device)  # starts
    programs._update_remote(device)  # fails, and does not raise
    assert programs._remote is False
    assert device.held is None
    programs._update_remote(device)  # and is left alone from then on


def test_a_pedal_that_is_remote_controlled_updates_it_every_time(fresh_programs, monkeypatch):
    updates = []

    class Working:
        def update(self):
            updates.append(1)

    monkeypatch.setattr(remote, "start", lambda device, module: Working())
    for _ in range(3):
        programs._update_remote(Device())
    assert len(updates) == 3


# The update of the files

def update_api(pedal, tmp_path, monkeypatch):
    import updater
    monkeypatch.setattr(updater, "free_space", lambda root="/": 1_000_000)
    pedal.api.updates = updater.Updater(str(tmp_path).replace("\\", "/"))
    return updater


def test_an_update_is_sent_with_signed_requests(pedal, client, tmp_path, monkeypatch):
    import base64
    update_api(pedal, tmp_path, monkeypatch)
    data = b"hello"
    manifest = {"version": "2.0", "files": {"programs/x.py": {"size": 5, "sha256": hashlib.sha256(data).hexdigest()}}}

    status, body = client.request("POST", "/api/update/begin", {"manifest": manifest})
    assert status == 200 and body["need"] == ["programs/x.py"]
    status, body = client.request("PUT", "/api/update/file", {"path": "programs/x.py", "offset": 0, "data": base64.b64encode(data).decode()})
    assert (status, body) == (200, {"size": 5})
    status, body = client.request("GET", "/api/update")
    assert status == 200 and body["state"] == "receiving"
    status, body = client.request("POST", "/api/update/commit", {})
    assert status == 200 and body["restart"] is True

    pedal.finish()
    assert pedal.resets == 1


def test_the_update_needs_the_password(pedal, tmp_path, monkeypatch):
    update_api(pedal, tmp_path, monkeypatch)
    status, _ = pedal.api.handle("POST", "/api/update/begin", None, None, b"{}")
    assert status == 401


def test_a_problem_with_the_update_is_told_to_the_page(pedal, client, tmp_path, monkeypatch):
    update_api(pedal, tmp_path, monkeypatch)
    status, body = client.request("POST", "/api/update/begin", {"manifest": {"version": "1"}})
    assert status == 400 and body["error"] == "update" and body["message"]
    status, body = client.request("POST", "/api/update/commit", {})
    assert status == 409


def test_the_settings_tell_the_version(pedal, client, tmp_path, monkeypatch):
    update_api(pedal, tmp_path, monkeypatch)
    (tmp_path / "version.txt").write_text("1.2.3")
    status, body = client.request("GET", "/api/settings")
    assert body["version"] == "1.2.3"


# The names of the pedal on its own network

IP = bytes([192, 168, 4, 1])


def dns_query(name="example.com", kind=1, ident=0x1234, flags=0x0100):
    labels = b"".join(bytes([len(part)]) + part.encode() for part in name.split("."))
    return ident.to_bytes(2, "big") + flags.to_bytes(2, "big") + b"\x00\x01\x00\x00\x00\x00\x00\x00" + labels + b"\x00" + kind.to_bytes(2, "big") + b"\x00\x01"


@pytest.mark.parametrize("name", ["uchameleon.internal", "UChameleon.Internal"])
def test_the_names_of_the_pedal_are_answered_with_its_address(name):
    query = dns_query(name)
    reply = remote.dns_answer(query, IP)
    assert reply[:2] == query[:2]  # the same question id
    assert reply[2:4] == b"\x81\x80"  # an answer
    assert reply[4:12] == b"\x00\x01\x00\x01\x00\x00\x00\x00"  # one question, one answer
    assert reply[12:len(query)] == query[12:]  # the question is repeated
    assert reply.endswith(IP) and reply[len(query):len(query) + 2] == b"\xc0\x0c"


@pytest.mark.parametrize("name", [
    "example.com", "www.google.com", "uchameleon.com", "uchameleon",
    "uchameleon.local", "www.uchameleon.internal", "internal", "uchameleon.internal.example.com",
])
def test_no_other_name_is_answered_with_an_address(name):
    reply = remote.dns_answer(dns_query(name), IP)
    assert reply[2:4] == b"\x81\x83"  # no such name
    assert reply[6:8] == b"\x00\x00" and IP not in reply


@pytest.mark.parametrize("name", remote.PORTAL_NAMES)
def test_the_connectivity_checks_of_phones_are_answered_so_the_sign_in_page_opens(name):
    reply = remote.dns_answer(dns_query(name), IP)
    assert reply[2:4] == bytes([0x81, 0x80]) and reply.endswith(IP)


def test_a_name_of_the_pedal_that_is_asked_for_as_ipv6_gets_an_empty_answer():
    reply = remote.dns_answer(dns_query("uchameleon.internal", kind=28), IP)  # AAAA
    assert reply[2:4] == b"\x81\x80" and reply[6:8] == b"\x00\x00" and IP not in reply


def test_a_name_that_is_not_text_is_not_answered_with_an_address():
    query = b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00" + b"\x03\xff\xfe\xfd" + b"\x00\x00\x01\x00\x01"
    assert remote.dns_answer(query, IP)[2:4] == b"\x81\x83"


@pytest.mark.parametrize("data", [
    b"",
    b"\x00" * 11,
    dns_query(flags=0x8180),  # an answer, not a question
    dns_query(flags=0x1000),  # not a standard query
    dns_query()[:-3],  # cut short
    dns_query()[:12] + b"\xc0\x0c" + b"\x00\x01\x00\x01",  # a compressed name
])
def test_something_that_is_not_a_question_gets_no_answer(data):
    assert remote.dns_answer(data, IP) is None


class Udp:
    def __init__(self, packets):
        self.packets = list(packets)
        self.sent = []
        self.bound = None

    def bind(self, address):
        self.bound = address

    def setblocking(self, value):
        self.blocking = value

    def recvfrom_into(self, buffer):
        if not self.packets:
            raise OSError(11)
        data, address = self.packets.pop(0)
        buffer[:len(data)] = data
        return len(data), address

    def sendto(self, data, address):
        self.sent.append((data, address))


class Pool:
    AF_INET = 2
    SOCK_DGRAM = 2

    def __init__(self, udp):
        self.udp = udp

    def socket(self, family, kind):
        return self.udp


def test_the_dns_answers_what_waits_and_stops_when_nothing_does():
    udp = Udp([(dns_query("uchameleon.internal"), ("192.168.4.2", 5000)), (b"junk", ("192.168.4.2", 5001)), (dns_query("uchameleon.internal"), ("192.168.4.3", 5002))])
    dns = remote.Dns(Pool(udp), "192.168.4.1")
    dns.poll()
    assert udp.bound == ("0.0.0.0", 53) and udp.blocking is False
    assert [address for _, address in udp.sent] == [("192.168.4.2", 5000), ("192.168.4.3", 5002)]
    dns.poll()  # nothing waits: no error
    assert len(udp.sent) == 2


# Silence while the flash is written

def test_the_output_is_silent_while_an_update_is_sent_and_for_a_while_after(pedal, client, tmp_path, monkeypatch):
    update_api(pedal, tmp_path, monkeypatch)
    manifest = {"version": "2.0", "files": {"programs/x.py": {"size": 5, "sha256": hashlib.sha256(b"hello").hexdigest()}}}
    assert pedal.device.muted is False
    client.request("POST", "/api/update/begin", {"manifest": manifest})
    assert pedal.device.muted is True

    pedal.clock.advance(remote.MUTE_UPDATE / 1000 - 1)
    pedal.api.tick()
    assert pedal.device.muted is True  # a request that came in a while ago keeps it silent

    client.request("PUT", "/api/update/file", {"path": "programs/x.py", "offset": 0, "data": "aGVsbG8="})
    pedal.clock.advance(remote.MUTE_UPDATE / 1000 - 1)
    pedal.api.tick()
    assert pedal.device.muted is True  # and each request starts the time again

    pedal.clock.advance(2)
    pedal.api.tick()
    assert pedal.device.muted is False  # the page went away: the sound comes back


def test_cancelling_an_update_brings_the_sound_back_at_once(pedal, client, tmp_path, monkeypatch):
    update_api(pedal, tmp_path, monkeypatch)
    client.request("POST", "/api/update/begin", {"manifest": {"version": "1"}})
    assert pedal.device.muted is True
    client.request("DELETE", "/api/update")
    assert pedal.device.muted is False


def test_the_output_is_silent_for_a_moment_while_settings_are_saved(pedal, client):
    status, _ = client.request("PUT", "/api/settings", {"values": {"MONO": False}})
    assert status == 200 and pedal.device.muted is True
    pedal.clock.advance(remote.MUTE_SAVE / 1000 + 0.1)
    pedal.api.tick()
    assert pedal.device.muted is False


def test_the_output_stays_on_when_nothing_is_written(pedal, client):
    client.request("PUT", "/api/settings", {"values": {"INPUT_GAIN": 12.0}, "persist": False})
    client.request("PUT", "/api/settings", {"values": {"PROGRAM": "distortion.py"}})  # already loaded
    assert pedal.device.muted is False


# Finding the pedal on a wifi network

def test_the_pedal_says_its_name_to_the_page(pedal):
    name = "uchameleon-" + remote.device_id(UID).lower()
    assert remote.host_name(UID) == name
    assert pedal.api.hello()["name"] == name + ".local"


@pytest.mark.parametrize("value", ["192.168.1.50", " 10.0.0.7 ", "172.16.254.2"])
def test_a_fixed_address_is_accepted(value):
    assert remote.parse_ip(value) == value.strip()


@pytest.mark.parametrize("value", [
    "", "192.168.1", "192.168.1.256", "a.b.c.d", "192.168.1.1.1", "0.0.0.0", "127.0.0.1", "224.0.0.1",
    "192.168.1.0", "192.168.1.255", "192.168.-1.5", 5, None, "1234.1.1.1",
])
def test_an_address_that_can_not_be_the_pedal_is_refused(value):
    with pytest.raises(ValueError):
        remote.parse_ip(value)


def test_a_fixed_address_is_saved_with_the_wifi(pedal, client):
    counter = client.counter + 1
    body = {"mode": "wifi", "wifi_ssid": "Home", "wifi_password": client.mask("wifi", "pw", counter), "wifi_ip": "192.168.1.50"}
    assert client.request("PUT", "/api/remote", body)[0] == 200
    assert pedal.saves[0]["REMOTE_IP"] == "192.168.1.50"


def test_an_empty_fixed_address_goes_back_to_the_router_choosing(pedal, client):
    counter = client.counter + 1
    body = {"mode": "wifi", "wifi_ssid": "Home", "wifi_password": client.mask("wifi", "pw", counter), "wifi_ip": ""}
    assert client.request("PUT", "/api/remote", body)[0] == 200
    assert pedal.saves[0]["REMOTE_IP"] is None


def test_the_fixed_address_is_kept_when_the_page_does_not_send_it(pedal, client):
    counter = client.counter + 1
    body = {"mode": "wifi", "wifi_ssid": "Home", "wifi_password": client.mask("wifi", "pw", counter)}
    client.request("PUT", "/api/remote", body)
    assert "REMOTE_IP" not in pedal.saves[0]


def test_a_bad_fixed_address_is_not_saved(pedal, client):
    body = {"mode": "wifi", "wifi_ssid": "Home", "wifi_ip": "300.1.1.1"}
    assert client.request("PUT", "/api/remote", body)[0] == 400
    assert pedal.saves == []


def test_the_pedal_name_is_answered_on_its_own_network():
    name = remote.host_name(UID) + ".local"
    names = remote.NAMES + (name,)
    assert remote.dns_answer(dns_query(name), IP, names).endswith(IP)
    assert remote.dns_answer(dns_query("uchameleon.internal"), IP, names).endswith(IP)
    assert remote.dns_answer(dns_query("uchameleon-0000.local"), IP, names)[2:4] == bytes([0x81, 0x83])


class Radio:
    def __init__(self, ip="192.168.1.77"):
        self.ipv4_address = ip
        self.ipv4_subnet = "255.255.255.0"
        self.ipv4_gateway = "192.168.1.1"
        self.ipv4_dns = "192.168.1.1"
        self.set = None

    def set_ipv4_address(self, **kwargs):
        self.set = kwargs


class Wifi:
    def __init__(self, radio):
        self.radio = radio


def fix_address(monkeypatch, ip, radio):
    monkeypatch.setattr(remote.settings, "get", lambda key, default=None: ip if key == "REMOTE_IP" else default)
    remote.Remote(None, None, uid=UID, api=object())._fix_address(Wifi(radio))


def test_the_chosen_address_is_set_with_the_mask_and_gateway_of_the_router(monkeypatch):
    radio = Radio()
    fix_address(monkeypatch, "192.168.1.50", radio)
    assert str(radio.set["ipv4"]) == "192.168.1.50"
    assert radio.set["netmask"] == "255.255.255.0" and radio.set["gateway"] == "192.168.1.1"


def test_nothing_is_set_without_a_chosen_address_or_when_it_is_already_the_one(monkeypatch):
    for ip, current in ((None, "192.168.1.77"), ("", "192.168.1.77"), ("192.168.1.50", "192.168.1.50")):
        radio = Radio(current)
        fix_address(monkeypatch, ip, radio)
        assert radio.set is None


def test_a_radio_that_refuses_the_address_leaves_the_one_of_the_router(monkeypatch):
    radio = Radio()
    radio.set_ipv4_address = lambda **kwargs: (_ for _ in ()).throw(RuntimeError("no"))
    fix_address(monkeypatch, "192.168.1.50", radio)  # doesn't raise


# The name that the player chooses

@pytest.mark.parametrize("value,expected", [("my-pedal", "my-pedal"), (" My-Pedal.LOCAL ", "my-pedal"), ("a", "a"), ("pedal2", "pedal2")])
def test_a_chosen_name_is_accepted(value, expected):
    assert remote.parse_host(value) == expected


@pytest.mark.parametrize("value", ["", ".local", "-pedal", "pedal-", "my pedal", "my_pedal", "pedal.example", "pédal", "a" * 64, 5, None])
def test_a_name_that_can_not_be_a_host_name_is_refused(value):
    with pytest.raises(ValueError):
        remote.parse_host(value)


def test_the_default_name_is_used_unless_one_was_chosen():
    assert remote.host_name(UID) == remote.host_name(UID, None) == remote.host_name(UID, "")
    assert remote.host_name(UID, "my-pedal") == "my-pedal"


def test_a_chosen_name_is_saved_and_shown(pedal, client):
    status, _ = client.request("PUT", "/api/remote", {"name": "Stage-Left.local"})
    assert status == 200 and pedal.saves == [{"REMOTE_NAME": "stage-left"}]
    pedal.file["REMOTE_NAME"] = "stage-left"
    data = client.request("GET", "/api/settings")[1]
    assert data["remote"]["name"] == "stage-left.local" and data["remote"]["name_custom"] == "stage-left"
    assert pedal.api.hello()["name"] == "stage-left.local"


def test_an_empty_name_goes_back_to_the_default(pedal, client):
    assert client.request("PUT", "/api/remote", {"name": ""})[0] == 200
    assert pedal.saves == [{"REMOTE_NAME": None}]


def test_a_bad_name_is_not_saved(pedal, client):
    assert client.request("PUT", "/api/remote", {"name": "not a name"})[0] == 400
    assert pedal.saves == []


# The body of a request that comes in parts

class Socket:
    """Sends its parts one at a time, and times out when there are no more."""

    def __init__(self, *parts):
        self.parts = list(parts)
        self.timeout = None

    def settimeout(self, value):
        self.timeout = value

    def recv_into(self, buffer, size):
        if not self.parts:
            raise TimeoutError
        part = self.parts.pop(0)
        assert len(part) <= size
        buffer[:len(part)] = part
        return len(part)


class Request:
    def __init__(self, body, length, sock):
        self.body = body
        self.headers = {"Content-Length": str(length)}
        self.connection = sock


def test_a_body_that_arrived_whole_is_kept():
    assert remote.whole_body(Request(b"abc", 3, Socket())) == b"abc"
    assert remote.whole_body(Request(b"", 0, Socket())) == b""


def test_the_rest_of_a_body_that_came_in_parts_is_read_with_more_time():
    sock = Socket(b"def", b"ghij")
    assert remote.whole_body(Request(b"abc", 10, sock)) == b"abcdefghij"
    assert sock.timeout == remote.BODY_TIMEOUT


def test_a_body_that_never_arrives_whole_is_none():
    assert remote.whole_body(Request(b"abc", 10, Socket(b"de"))) is None


def test_a_body_that_is_too_large_is_not_read():
    assert remote.whole_body(Request(b"", remote.MAX_BODY + 1, Socket())) is None
