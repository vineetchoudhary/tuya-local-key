"""lan_scan and device_values against a stand-in device, through the real TinyTuya.

The other tests replace tinytuya.Device with fakes, so these are the only ones
that run its sockets, its framing and a whole session key negotiation: the code
a new TinyTuya release could break without any other test noticing. The Update
dependencies workflow runs them against each release before proposing it.
"""

import importlib.util
import socket
from concurrent.futures import ThreadPoolExecutor

import pytest

import device_values
import lan_scan
from local_tuya_device import (ADDRESS, CONTROL_NEW, DATA_UNVALID, DP_QUERY, LAN_EXT_STREAM,
                               STATUS, LocalDevice)

if importlib.util.find_spec("tinytuya") is None:
    pytest.skip("runs the real TinyTuya, which isn't installed", allow_module_level=True)
# Not importorskip: a TinyTuya that is installed and can't be imported is a
# failure, and these tests are here to report it.
import tinytuya  # noqa: E402,F401

KEY = "0123456789abcdef"
OTHER_KEY = "fedcba9876543210"
# The versions that encrypt a status request. 3.1 sends it in the clear.
ENCRYPTED = ("3.3", "3.4", "3.5")
# How long the client waits, in tests that end with it waiting in vain:
NOTHING_COMES = 0.2         # the device never answers
AFTER_THE_LAST_REPLY = 1.0  # the device answers first, and that answer has to arrive in time


@pytest.fixture
def device(monkeypatch):
    """start(version, **options) runs a LocalDevice and points the scan's port at it."""
    started = []

    def start(version, **options):
        local = LocalDevice(version, KEY, **options)
        started.append(local)
        monkeypatch.setattr(lan_scan, "PORT", local.port)
        return local

    yield start
    for local in started:
        local.close()
    errors = [e for local in started for e in local.errors]
    assert not errors, f"the stand-in device failed: {errors}"


def requested_cid(request):
    data = request.get("data")
    return request.get("cid") or (data.get("cid") if isinstance(data, dict) else None)


def gateway(*report):
    """A gateway's answers: "data unvalid" to a status request that names no
    sub-device, as real gateways reply, and `report` to the sub-device query.
    A dict in `report` is one message of the report, and a (cmd, body) pair is
    anything else the gateway sends in between."""
    def answer(cmd, request):
        if cmd == LAN_EXT_STREAM:
            return [message if isinstance(message, tuple) else
                    (cmd, {"reqType": "subdev_online_stat_report", "data": message})
                    for message in report]
        if requested_cid(request) is None:
            return [(cmd, DATA_UNVALID)]
        return None
    return answer


def read_context(version, node_id="", **changes):
    """What device_values.connection() hands read() for a device, or for a
    sub-device behind its gateway."""
    sub = bool(node_id)
    return dict({"device_id": "child" if sub else "dev", "host_id": "gw" if sub else "dev",
                 "gateway_id": "gw" if sub else None, "ip": ADDRESS, "version": version, "key": KEY,
                 "node_id": node_id, "device22": False, "gateway": sub, "dp_ids": ["1", "2"]},
                **changes)


def nothing_listens(monkeypatch):
    """Point the scan's port at one that refuses connections."""
    with socket.socket() as free:
        free.bind((ADDRESS, 0))
        port = free.getsockname()[1]
    monkeypatch.setattr(lan_scan, "PORT", port)   # closed again: nothing listens there


def only_device22(cmd, request):
    """A device22 device: it can't read the usual status request."""
    return [(cmd, DATA_UNVALID)] if cmd == DP_QUERY else None


def outcome_of(outcome):
    return outcome["match"], outcome["error"]


# --------------------------------------------------------------------------- #
# probe
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("version", ENCRYPTED)
def test_a_probe_with_the_right_key_matches(device, version):
    device(version)

    assert lan_scan.probe("dev", ADDRESS, KEY, version) == {
        "match": True, "device22": False, "error": None, "dev_id": None, "plaintext": False}


@pytest.mark.parametrize("version", ENCRYPTED)
def test_a_probe_with_another_devices_key_is_a_key_mismatch(device, version):
    local = device(version)

    assert outcome_of(lan_scan.probe("dev", ADDRESS, OTHER_KEY, version)) == (False, "key")
    assert local.requests == [], "the device couldn't read the request"


@pytest.mark.parametrize("version, asked_at, key, error", [
    ("3.4", "3.3", KEY, "connect"), ("3.5", "3.3", KEY, "connect"), ("3.3", "3.3", OTHER_KEY, "connect"),
    ("3.3", "3.4", KEY, "key"), ("3.5", "3.4", KEY, "key"), ("3.4", "3.4", OTHER_KEY, "key"),
    ("3.3", "3.5", KEY, "key"), ("3.4", "3.5", KEY, "key"), ("3.5", "3.5", OTHER_KEY, "key"),
])
def test_a_device_that_drops_the_connection_is_no_match(device, version, asked_at, key, error):
    # A dropped 3.3 request comes back as a connection error, which the scan
    # counts before it checks that the address still answers. A dropped
    # handshake comes back like a wrong key.
    device(version, resets=True)

    assert outcome_of(lan_scan.probe("dev", ADDRESS, key, asked_at)) == (False, error)


@pytest.mark.parametrize("version", ["3.4", "3.5"])
def test_a_device_answering_another_keys_handshake_is_no_match(device, version):
    # TinyTuya can read a nonce out of such an answer before its check of the
    # device's proof fails, so only a finished negotiation proves the key.
    device(version, answers_wrong_key=OTHER_KEY)
    tuya = lan_scan._new_device("dev", ADDRESS, OTHER_KEY, version)
    try:
        tuya.status()
    finally:
        tuya.close()

    assert tuya.remote_nonce, "the answer has to reach TinyTuya's check of the proof"
    assert not lan_scan._session_key_installed(tuya)
    assert outcome_of(lan_scan.probe("dev", ADDRESS, OTHER_KEY, version)) == (False, "key")


@pytest.mark.parametrize("version, asked_at", [(v, a) for v in ENCRYPTED for a in ENCRYPTED if v != a])
def test_a_probe_at_another_version_is_no_match(device, version, asked_at):
    device(version)

    assert outcome_of(lan_scan.probe("dev", ADDRESS, KEY, asked_at)) == (False, "key")


@pytest.mark.parametrize("version, error", [("3.3", "timeout"), ("3.4", "key"), ("3.5", "key")])
def test_a_device_that_never_answers(device, monkeypatch, version, error):
    # A 3.4/3.5 handshake that times out comes back like a wrong key.
    monkeypatch.setattr(lan_scan, "PROBE_TIMEOUT_SECONDS", NOTHING_COMES)
    device(version, silent=True)

    assert outcome_of(lan_scan.probe("dev", ADDRESS, KEY, version)) == (False, error)


def test_an_address_with_nothing_listening_is_a_connection_error(monkeypatch):
    nothing_listens(monkeypatch)

    assert outcome_of(lan_scan.probe("dev", ADDRESS, KEY, "3.3")) == (False, "connect")


def test_a_v31_reply_names_the_device_whatever_the_key(device):
    device("3.1", dev_id="old-plug")

    assert lan_scan.probe("someone-else", ADDRESS, OTHER_KEY, "3.1") == {
        "match": True, "device22": False, "error": None, "dev_id": "old-plug", "plaintext": True}


def test_a_device22_device_is_asked_again_its_own_way(device):
    local = device("3.3", answer=only_device22)

    outcome = lan_scan.probe("dev", ADDRESS, KEY, "3.3")

    assert (outcome["match"], outcome["device22"]) == (True, True)
    assert [cmd for cmd, _ in local.requests] == [DP_QUERY, CONTROL_NEW]


@pytest.mark.parametrize("version", ENCRYPTED)
def test_a_gateway_asked_without_a_cid_still_proves_its_key(device, version):
    device(version, answer=gateway())

    outcome = lan_scan.probe("gw", ADDRESS, KEY, version, gateway=True)

    assert (outcome["match"], outcome["device22"], outcome["error"]) == (True, False, None)


@pytest.mark.parametrize("version", ENCRYPTED)
def test_probes_at_the_same_time_keep_their_keys_apart(device, version):
    device(version)
    keys = [KEY, OTHER_KEY] * (lan_scan.PROBE_WORKERS // 2)

    with ThreadPoolExecutor(max_workers=lan_scan.PROBE_WORKERS) as pool:
        outcomes = list(pool.map(lambda key: lan_scan.probe("dev", ADDRESS, key, version), keys))

    assert [o["match"] for o in outcomes] == [key == KEY for key in keys]


# --------------------------------------------------------------------------- #
# subdevice_states
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("version", ENCRYPTED)
def test_a_gateways_report_is_read_across_messages(device, version):
    local = device(version, answer=gateway(
        {"online": ["node-a"], "offline": []},
        (STATUS, {"dps": {"1": True}, "cid": "node-a"}),   # a sub-device's update in between
        {"online": [], "offline": ["node-b"]},
    ))

    states = lan_scan.subdevice_states("gw", ADDRESS, KEY, version, ["node-a", "node-b"])

    assert states == {"node-a": True, "node-b": False}
    assert local.connections == 1, "the rest of the report comes on the connection that asked"


@pytest.mark.parametrize("version", ENCRYPTED)
def test_a_gateway_that_stops_reporting_ends_the_report(device, monkeypatch, version):
    monkeypatch.setattr(lan_scan, "PROBE_TIMEOUT_SECONDS", AFTER_THE_LAST_REPLY)
    device(version, answer=gateway({"online": ["node-a"], "offline": []}))

    assert lan_scan.subdevice_states("gw", ADDRESS, KEY, version, ["node-a", "node-c"]) == {"node-a": True}


# --------------------------------------------------------------------------- #
# device_values.read
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("version", ("3.1",) + ENCRYPTED)
def test_reading_a_devices_values(device, version):
    device(version, dev_id="dev", dps={"1": True, "2": 7})

    result = device_values.read(read_context(version))

    assert (result["status"], result["dps"]) == ("ok", {"1": True, "2": 7})


def test_a_v31_device_answering_for_another_id_is_not_read(device):
    device("3.1", dev_id="someone-else")

    assert device_values.read(read_context("3.1")) == {"status": "device_mismatch"}


@pytest.mark.parametrize("saved_version, device22", [("3.3", True), ("3.2", False)])
def test_reading_a_device22_device_asks_for_its_known_data_points(device, saved_version, device22):
    # 3.2 is read as 3.3 with the device22 request.
    local = device("3.3", answer=only_device22)

    result = device_values.read(read_context(saved_version, device22=device22))

    assert (result["status"], result["dps"]) == ("ok", {"1": True, "2": 7})
    assert [(cmd, request["dps"]) for cmd, request in local.requests] == [
        (CONTROL_NEW, {"1": None, "2": None})]


@pytest.mark.parametrize("version", ENCRYPTED)
def test_reading_with_another_devices_key_is_a_key_or_protocol_error(device, version):
    device(version)

    assert device_values.read(read_context(version, key=OTHER_KEY)) == {"status": "key_or_protocol"}


@pytest.mark.parametrize("version, status", [
    ("3.3", "unreachable"), ("3.4", "key_or_protocol"), ("3.5", "key_or_protocol")])
def test_reading_a_device_that_never_answers(device, monkeypatch, version, status):
    monkeypatch.setattr(lan_scan, "PROBE_TIMEOUT_SECONDS", NOTHING_COMES)
    device(version, silent=True)

    assert device_values.read(read_context(version)) == {"status": status}


def test_reading_an_address_with_nothing_listening_is_a_failed_connection(monkeypatch):
    nothing_listens(monkeypatch)

    assert device_values.read(read_context("3.3")) == {"status": "connection_failed"}


@pytest.mark.parametrize("version", ENCRYPTED)
def test_reading_a_sub_device_passes_over_another_sub_devices_update(device, version):
    def answer(cmd, request):
        if requested_cid(request) != "node-a":
            return None
        return [(STATUS, {"dps": {"1": False}, "cid": "node-b"}),
                (cmd, {"dps": {"1": True, "2": 7}, "cid": "node-a"})]
    device(version, answer=answer)

    result = device_values.read(read_context(version, node_id="node-a"))

    assert (result["status"], result["dps"]) == ("ok", {"1": True, "2": 7})


@pytest.mark.parametrize("version", ENCRYPTED)
def test_a_gateway_answering_for_itself_gives_no_sub_device_values(device, monkeypatch, version):
    monkeypatch.setattr(lan_scan, "PROBE_TIMEOUT_SECONDS", AFTER_THE_LAST_REPLY)
    device(version, answer=lambda cmd, request: [(cmd, {"dps": {"1": "gateway value"}})])

    assert device_values.read(read_context(version, node_id="node-a")) == {"status": "no_values"}


# --------------------------------------------------------------------------- #
# scan
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("resets", [False, True], ids=["closes", "resets"])
@pytest.mark.parametrize("version", ("3.1",) + ENCRYPTED)
def test_a_scan_finds_a_device_among_other_keys_and_learns_its_version(device, version, resets):
    device(version, dev_id="dev-3", resets=resets)
    devices = [{"id": f"dev-{i}", "name": f"Device {i}", "category": "cz",
                "local_key": KEY if i == 3 else f"{i:x}" * 16} for i in range(6)]

    results = lan_scan.scan([ADDRESS], devices)["results"]

    assert {d: (r["status"], r.get("ip"), r.get("version")) for d, r in results.items()} == {
        **{f"dev-{i}": (lan_scan.NOT_FOUND, None, None) for i in (0, 1, 2, 4, 5)},
        "dev-3": (lan_scan.OK, ADDRESS, version),
    }


@pytest.mark.parametrize("version", ENCRYPTED)
def test_a_scan_reaches_a_keyless_gateway_through_its_sub_devices_key(device, version):
    device(version, answer=gateway({"online": ["node-a"], "offline": ["node-b"]}))
    devices = [
        {"id": "gw", "name": "Gateway", "category": "wg2", "sub": True},
        {"id": "valve", "name": "Valve", "category": "sfkzq", "sub": True, "ip": "",
         "node_id": "node-a", "local_key": KEY},
        {"id": "timer", "name": "Timer", "category": "ggq", "sub": True, "ip": "",
         "node_id": "node-b", "local_key": KEY},
    ]

    results = lan_scan.scan([ADDRESS], devices)["results"]

    assert (results["gw"]["status"], results["gw"]["ip"], results["gw"]["version"]) == (
        lan_scan.OK, ADDRESS, version)
    assert results["gw"]["key_from"] == "valve"
    assert [(results[s]["status"], results[s]["gateway_id"], results[s]["sub_online"])
            for s in ("valve", "timer")] == [(lan_scan.VIA_GATEWAY, "gw", True),
                                             (lan_scan.VIA_GATEWAY, "gw", False)]
