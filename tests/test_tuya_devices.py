import csv
import json
import logging
import sys
import stat
import threading
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

import tuya_devices as core


def test_session_round_trip_uses_owner_only_permissions(tmp_path):
    path = tmp_path / "session.json"
    session = {
        "user_code": "demo",
        "terminal_id": "terminal",
        "endpoint": "https://example.test",
        "token_info": {"access_token": "demo-token"},
    }

    core.save_session(path, session)

    assert core.load_session(path) == session
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_load_session_returns_none_for_missing_or_invalid_json(tmp_path):
    missing = tmp_path / "missing.json"
    invalid = tmp_path / "invalid.json"
    invalid.write_text("{not json", encoding="utf-8")

    assert core.load_session(missing) is None
    assert core.load_session(invalid) is None


def test_save_session_ignores_chmod_errors(tmp_path, monkeypatch):
    path = tmp_path / "session.json"
    monkeypatch.setattr(core.os, "chmod", lambda *args: (_ for _ in ()).throw(OSError))

    core.save_session(path, {"token_info": {}})

    assert core.load_session(path) == {"token_info": {}}


def test_save_session_is_atomic_and_leaves_original_on_error(tmp_path):
    path = tmp_path / "session.json"
    core.save_session(path, {"token_info": {"access_token": "good"}})

    class Unserializable:
        pass

    try:
        core.save_session(path, {"token_info": Unserializable()})
    except TypeError:
        pass
    else:
        raise AssertionError("expected a serialization error")

    # The good session survived and no temp file was left behind.
    assert core.load_session(path) == {"token_info": {"access_token": "good"}}
    assert [p.name for p in tmp_path.iterdir()] == ["session.json"]


def test_concurrent_session_saves_never_corrupt(tmp_path):
    path = tmp_path / "session.json"
    core.save_session(path, {"token_info": {"access_token": "seed"}})
    errors = []

    def writer(n):
        try:
            for i in range(25):
                core.save_session(path, {"token_info": {"access_token": f"{n}-{i}"}})
                if core.load_session(path) is None:
                    raise AssertionError("torn read: session file was incomplete")
        except Exception as exc:  # surface any thread failure to the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)

    assert errors == []
    assert core.load_session(path) is not None
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_session_saver_updates_token_fields(tmp_path):
    path = tmp_path / "session.json"
    session = {"token_info": {"access_token": "old"}}
    saver = core._SessionSaver(path, session)

    saver.update_token({
        "t": 123,
        "uid": "user",
        "expire_time": 3600,
        "access_token": "access",
        "refresh_token": "refresh",
        "ignored": "value",
    })

    assert session["token_info"] == {
        "t": 123,
        "uid": "user",
        "expire_time": 3600,
        "access_token": "access",
        "refresh_token": "refresh",
    }
    assert core.load_session(path)["token_info"] == session["token_info"]


def test_qr_helpers_create_png_files(tmp_path, capsys):
    png_path = tmp_path / "login.png"

    core.render_qr("smartlife--qrLogin?token=demo", png_path)
    png_bytes = core.qr_png_bytes("smartlife--qrLogin?token=demo")

    assert png_path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    assert "Saved" in capsys.readouterr().out


def test_render_qr_ignores_png_save_errors(monkeypatch, tmp_path):
    class FakeQRCode:
        def __init__(self, border):
            self.border = border

        def add_data(self, content):
            self.content = content

        def make(self, fit):
            self.fit = fit

        def print_ascii(self, invert):
            self.invert = invert

        def make_image(self):
            return SimpleNamespace(save=lambda path: (_ for _ in ()).throw(OSError))

    monkeypatch.setitem(sys.modules, "qrcode", SimpleNamespace(QRCode=FakeQRCode))

    core.render_qr("smartlife--qrLogin?token=demo", tmp_path / "login.png")


def test_mint_qr_token_success_and_failure(monkeypatch):
    class FakeLoginControl:
        def __init__(self):
            self.calls = []

        def qr_code(self, client_id, schema, user_code):
            self.calls.append((client_id, schema, user_code))
            if user_code == "bad-user":
                return {"success": False, "code": "1001", "msg": "bad user"}
            return {"success": True, "result": {"qrcode": "demo-token"}}

    monkeypatch.setitem(sys.modules, "tuya_sharing", SimpleNamespace(LoginControl=FakeLoginControl))

    assert core.mint_qr_token("good-user") == "demo-token"
    try:
        core.mint_qr_token("bad-user")
    except core.LoginError as exc:
        assert "1001" in str(exc)
        assert "bad user" in str(exc)
    else:
        raise AssertionError("LoginError was not raised")


def test_poll_login_returns_session_or_none(monkeypatch):
    class FakeLoginControl:
        def login_result(self, token, client_id, user_code):
            if token == "confirmed":
                return True, {
                    "terminal_id": "terminal",
                    "end_point": "https://example.test",
                    "t": 123,
                    "uid": "user",
                    "expire_time": 3600,
                    "access_token": "access",
                    "refresh_token": "refresh",
                }
            if token == "error":
                raise RuntimeError("network")
            return False, {}

    monkeypatch.setitem(sys.modules, "tuya_sharing", SimpleNamespace(LoginControl=FakeLoginControl))

    session = core.poll_login("confirmed", "user-code")

    assert session["user_code"] == "user-code"
    assert session["terminal_id"] == "terminal"
    assert session["endpoint"] == "https://example.test"
    assert session["token_info"]["access_token"] == "access"
    assert core.poll_login("pending", "user-code") is None
    assert core.poll_login("error", "user-code") is None


def test_web_dict_formats_times_and_preserves_device_fields():
    device = SimpleNamespace(
        name="Living Room Lamp",
        id="d7ddc303490bb07ca5rqmj",
        uuid="4e1ea52584f6a774",
        local_key="5vps+n4FwxR2?df;",
        product_id="ofxioj0ypuygidrs",
        product_name="Wi-Fi Smart Bulb",
        category="dj",
        ip="192.168.1.42",
        online=1,
        sub=False,
        active_time=1_720_000_000,
        update_time=1_720_000_000_000,
        create_time=None,
        time_zone="+05:30",
    )

    data = core.web_dict(device)

    assert data["id"] == "d7ddc303490bb07ca5rqmj"
    assert data["uuid"] == "4e1ea52584f6a774"
    assert data["local_key"] == "5vps+n4FwxR2?df;"
    assert data["product_id"] == "ofxioj0ypuygidrs"
    assert data["online"] is True
    assert data["active_time"] != "-"
    assert data["update_time"] != "-"
    assert data["create_time"] == "-"


def demo_device(**overrides):
    """A device shaped like tuya_sharing.CustomerDevice after a device-list fetch."""
    device = SimpleNamespace(
        name="Kitchen Plug",
        id="d7ddc303490bb07ca5rqmj",
        uuid="4e1ea52584f6a774",
        local_key="5vps+n4FwxR2?df;",
        product_id="ofxioj0ypuygidrs",
        product_name="Energy Monitoring Plug",
        category="cz",
        ip="192.168.1.61",
        online=True,
        sub=False,
        support_local=True,
        time_zone="+05:30",
        asset_id="",
        active_time=1_720_000_000,
        create_time=1_690_000_000,
        update_time=1_752_000_000,
        # Tuya returns fields the SDK does not declare; they must survive too.
        firmware_channel="beta",
        status={"switch_1": True, "cur_power": 812,
                "cycle_time": [{"start": "0800"}, {"start": "2000"}]},
        function={"switch_1": SimpleNamespace(code="switch_1", type="Boolean", values="{}")},
        status_range={"cur_power": SimpleNamespace(code="cur_power", type="Integer",
                                                  values='{"unit":"W"}', report_type="minux")},
        local_strategy={1: {"status_code": "switch_1", "config_item": {"pid": "ofxioj0ypuygidrs"}}},
    )
    for key, value in overrides.items():
        setattr(device, key, value)
    return device


def test_device_dict_exposes_specs_and_undeclared_fields():
    data = core.device_dict(demo_device())

    # Known scalars keep their display order, and the spec maps come last.
    assert list(data)[:6] == ["name", "id", "uuid", "local_key", "product_id", "product_name"]
    assert list(data)[-4:] == ["status", "function", "status_range", "local_strategy"]
    assert data["firmware_channel"] == "beta"
    assert data["status"]["cur_power"] == 812
    assert data["status"]["cycle_time"] == [{"start": "0800"}, {"start": "2000"}]
    # Namespaces flatten to dicts and int dp ids become JSON-safe strings.
    assert data["function"]["switch_1"] == {"code": "switch_1", "type": "Boolean", "values": "{}"}
    assert data["status_range"]["cur_power"]["report_type"] == "minux"
    assert data["local_strategy"]["1"]["status_code"] == "switch_1"
    assert json.dumps(data)  # nothing left that json cannot serialize


def test_device_dict_skips_missing_fields_and_empty_maps():
    data = core.device_dict(SimpleNamespace(id="sparse-1", name="Unpaired Relay",
                                            online=False, status={}, function={}))

    assert data == {"name": "Unpaired Relay", "id": "sparse-1", "online": False}


def test_device_dict_leaves_out_the_sdks_own_bookkeeping():
    from tuya_sharing.device import CustomerDevice

    # The SDK class defaults set_up to False, so every device used to show it.
    device = CustomerDevice(id="plug-1", name="Plug")
    assert "set_up" not in core.device_dict(device)

    # Home Assistant, and the SDK's push channel, mark a device this way. Tuya never reports it.
    device.set_up = True
    assert "set_up" not in core.device_dict(device)
    assert "set_up" not in core.web_dict(device)


def test_web_dict_humanizes_times_and_keeps_raw_epochs():
    data = core.web_dict(demo_device(online=1))

    assert data["active_time"] == core.fmt_time(1_720_000_000)
    assert data["epochs"] == {
        "active_time": 1_720_000_000,
        "create_time": 1_690_000_000,
        "update_time": 1_752_000_000,
    }
    assert data["online"] is True
    assert data["status"]["switch_1"] is True


def test_export_csv_covers_every_flat_field(tmp_path):
    path = tmp_path / "devices.csv"
    other = SimpleNamespace(id="lamp-1", name="Lamp", online=False, room_name="Study")

    core.export_csv([demo_device(), other], path)

    with path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert rows[0]["local_key"] == "5vps+n4FwxR2?df;"
    assert rows[0]["firmware_channel"] == "beta"
    assert rows[0]["update_time"] == core.fmt_time(1_752_000_000)
    # A column only the second device has still gets a header, and the maps do not.
    assert rows[1]["room_name"] == "Study"
    assert rows[0]["room_name"] == ""
    assert not {"status", "function", "local_strategy"} & set(rows[0])


def test_print_devices_lists_fields_and_counts_spec_maps(capsys):
    core.print_devices([demo_device()])

    out = capsys.readouterr().out
    assert "firmware_channel: beta" in out
    assert "asset_id      : -" in out            # empty values read as "-"
    assert "status        : 3 entries" in out    # maps are counted; --json has the detail
    assert "function      : 1 entry" in out
    assert f"update_time   : {core.fmt_time(1_752_000_000)}" in out


def test_fmt_time_handles_invalid_values():
    assert core.fmt_time(None) == "-"
    assert core.fmt_time("not-a-time") == "not-a-time"


def test_fmt_time_renders_utc_and_survives_out_of_range():
    expected = datetime.fromtimestamp(1_720_000_000, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    assert core.fmt_time(1_720_000_000) == expected
    assert expected.endswith(" UTC")
    # Milliseconds normalize to the same instant.
    assert core.fmt_time(1_720_000_000_000) == expected
    # Int-parseable but out-of-range degrades to the raw value, never raises
    # (M2: one bad device timestamp must not 500 the whole list).
    assert core.fmt_time(10**20) == "100000000000000000000"


def test_apply_request_timeout_bumps_sdk_default():
    core._apply_request_timeout()
    import tuya_sharing.customerapi as customerapi

    assert customerapi.DEFAULT_TIMEOUT == core.REQUEST_TIMEOUT_SECONDS == 60


def test_print_devices_outputs_summary_and_fields(capsys):
    devices = [
        SimpleNamespace(
            name="Demo Plug",
            id="device-id",
            uuid="uuid",
            local_key="local-key",
            product_id="product-id",
            product_name="Plug",
            category="cz",
            ip="192.168.1.10",
            online=True,
            update_time=1_720_000_000,
            active_time=0,
        ),
        SimpleNamespace(name="Offline Lamp", id="lamp-id", online=False),
    ]

    core.print_devices(devices)

    out = capsys.readouterr().out
    assert "Found 2 device(s)" in out
    assert "1 online, 1 offline" in out
    assert "Demo Plug" in out
    assert "local-key" in out
    assert "Offline Lamp" in out


def test_export_csv_quotes_special_local_key(tmp_path):
    path = tmp_path / "devices.csv"
    device = SimpleNamespace(
        name="Demo Plug",
        id="d7ddc303490bb07ca5rqmj",
        uuid="4e1ea52584f6a774",
        local_key='5vps+n4FwxR2?df;"',
        product_id="ofxioj0ypuygidrs",
        product_name="Energy Monitoring Plug",
        category="cz",
        ip="192.168.1.61",
        online=True,
        sub=False,
        active_time=0,
        update_time=0,
        create_time=0,
        time_zone="+05:30",
    )

    core.export_csv([device], path)

    with path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert rows[0]["local_key"] == '5vps+n4FwxR2?df;"'


def test_parse_args_defaults_to_smartlife_scheme():
    assert core.parse_args([]).scheme == "smartlife"


def test_build_manager_passes_session_to_sdk(monkeypatch, tmp_path):
    calls = []

    class FakeManager:
        def __init__(self, *args):
            calls.append(args)

    monkeypatch.setitem(sys.modules, "tuya_sharing", SimpleNamespace(Manager=FakeManager))
    session = {
        "client_id": "client",
        "user_code": "user-code",
        "terminal_id": "terminal",
        "endpoint": "https://example.test",
        "token_info": {"access_token": "token"},
    }

    manager = core.build_manager(session, tmp_path / "session.json")

    assert isinstance(manager, FakeManager)
    assert calls[0][:5] == (
        "client",
        "user-code",
        "terminal",
        "https://example.test",
        {"access_token": "token"},
    )
    assert isinstance(calls[0][5], core._SessionSaver)


def test_devices_from_session_fetches_homes_and_devices_once(monkeypatch):
    devices = [SimpleNamespace(id="device-1")]
    calls = []
    homes = [SimpleNamespace(id="home-1", name="Home")]

    def query_homes():
        calls.append("homes")
        return homes

    def query_devices(home_id):
        calls.append(("devices", home_id))
        return devices

    manager = SimpleNamespace(
        device_map={"old": SimpleNamespace(id="old")},
        home_repository=SimpleNamespace(query_homes=query_homes),
        device_repository=SimpleNamespace(query_devices_by_home=query_devices),
    )
    monkeypatch.setattr(core, "build_manager", lambda session, path: manager)

    result = core.devices_from_session({"token_info": {}}, "session.json")

    assert result == devices and isinstance(result, list)
    assert result.homes == [{"id": "home-1", "name": "Home"}]
    assert result.home_ids == {"device-1": ["home-1"]}
    assert manager.device_map == {"device-1": devices[0]} and manager.user_homes is homes
    assert calls == ["homes", ("devices", "home-1")]
    assert vars(devices[0]) == {"id": "device-1"}, "home metadata does not change CLI device fields"


def test_home_membership_is_authoritative_and_shared_devices_keep_all_homes(monkeypatch):
    homes = [SimpleNamespace(id=101, name="First home"),
             SimpleNamespace(id="202", name="Second home"),
             SimpleNamespace(id="303", name="Empty home")]
    first = SimpleNamespace(id="shared", name="First", owner_id="unrelated-owner")
    last = SimpleNamespace(id="shared", name="Last", owner_id="wrong-home")
    unique = SimpleNamespace(id="unique", name="Unique", owner_id="101")
    by_home = {101: [first], "202": [unique, last, last], "303": []}
    calls = []

    def query_devices(home_id):
        calls.append(home_id)
        return by_home[home_id]

    manager = SimpleNamespace(device_map={},
        home_repository=SimpleNamespace(query_homes=lambda: homes),
        device_repository=SimpleNamespace(query_devices_by_home=query_devices))
    monkeypatch.setattr(core, "build_manager", lambda *args: manager)

    result = core.devices_from_session({}, "session.json")

    assert result == [last, unique], "keep SDK insertion order and last duplicate record"
    assert result.home_ids == {"shared": ["101", "202"], "unique": ["202"]}
    assert result.homes == [{"id": "101", "name": "First home"},
                            {"id": "202", "name": "Second home"},
                            {"id": "303", "name": "Empty home"}]
    assert calls == [101, "202", "303"]


def test_known_empty_home_metadata_is_preserved(monkeypatch):
    manager = SimpleNamespace(device_map={},
        home_repository=SimpleNamespace(query_homes=lambda: []),
        device_repository=SimpleNamespace(query_devices_by_home=lambda home_id: pytest.fail("no homes to query")))
    monkeypatch.setattr(core, "build_manager", lambda *args: manager)

    result = core.devices_from_session({}, "session.json")

    assert result == [] and result.homes == [] and result.home_ids == {}


def test_device_container_normalizes_metadata_ids_without_mutating_devices():
    device = SimpleNamespace(id="device", name="Plug")
    result = core.Devices([device], homes=[{"id": 12, "name": "Home"}], home_ids={"device": [12, "12"]})
    assert result.homes == [{"id": "12", "name": "Home"}]
    assert result.home_ids == {"device": ["12"]}
    assert core.device_dict(result[0]) == {"name": "Plug", "id": "device"}


def test_rooms_are_fetched_once_per_unique_device_and_failures_do_not_discard_devices(monkeypatch):
    devices = [SimpleNamespace(id=device_id) for device_id in ("shared", "unassigned", "failed", "bad")]
    calls = []

    def query_room(device_id):
        calls.append(device_id)
        if device_id == "failed":
            raise RuntimeError("room service unavailable")
        if device_id == "bad":
            return SimpleNamespace(id=None, name="Invalid room")
        if device_id == "unassigned":
            return None
        return SimpleNamespace(id=123, name="Kitchen", display_order=2)

    manager = SimpleNamespace(device_map={},
        home_repository=SimpleNamespace(query_homes=lambda: [
            SimpleNamespace(id="one", name="First"), SimpleNamespace(id="two", name="Second")]),
        device_repository=SimpleNamespace(query_devices_by_home=lambda home_id: devices),
        query_room_by_device=query_room)
    monkeypatch.setattr(core, "build_manager", lambda *args: manager)

    result = core.devices_from_session({}, "session.json")

    assert result == devices
    assert calls == [device.id for device in devices], "shared devices need only one room lookup"
    assert result.device_rooms == {"shared": {"id": "123", "name": "Kitchen", "display_order": 2},
                                   "unassigned": None}
    assert all(vars(device) == {"id": device.id} for device in result)


def test_optional_room_lookups_can_be_skipped_without_changing_the_device_list(monkeypatch):
    device = SimpleNamespace(id="device")
    manager = SimpleNamespace(device_map={},
        home_repository=SimpleNamespace(query_homes=lambda: [SimpleNamespace(id="one", name="Home")]),
        device_repository=SimpleNamespace(query_devices_by_home=lambda home_id: [device]),
        query_room_by_device=lambda device_id: pytest.fail("CLI must not fetch rooms"))
    monkeypatch.setattr(core, "build_manager", lambda *args: manager)

    result = core.devices_from_session({}, "session.json", include_rooms=False)

    assert result == [device] and result.device_rooms is None
    assert result.home_ids == {"device": ["one"]}


@pytest.mark.parametrize("failure", ["Timeout", "ConnectionError"])
def test_room_transport_outage_stops_optional_requests_and_preserves_the_full_list(monkeypatch, failure):
    import requests.exceptions

    devices = [SimpleNamespace(id=device_id) for device_id in ("known", "failed", "remaining")]
    calls = []

    def query_room(device_id):
        calls.append(device_id)
        if device_id == "failed":
            raise getattr(requests.exceptions, failure)("room service offline")
        return SimpleNamespace(id="kitchen", name="Kitchen")

    manager = SimpleNamespace(device_map={},
        home_repository=SimpleNamespace(query_homes=lambda: [SimpleNamespace(id="one", name="Home")]),
        device_repository=SimpleNamespace(query_devices_by_home=lambda home_id: devices),
        query_room_by_device=query_room)
    monkeypatch.setattr(core, "build_manager", lambda *args: manager)

    result = core.devices_from_session({}, "session.json")

    assert result == devices and calls == ["known", "failed"]
    assert result.device_rooms == {"known": {"id": "kitchen", "name": "Kitchen", "display_order": 0}}


def test_removed_device_notices_keep_room_scope_without_exposing_keys():
    before = [{"id": "assigned", "name": "Plug", "local_key": "secret-key",
               "home_ids": ["home"], "room_status": "assigned", "room_id": "123",
               "room_name": "Kitchen", "room_display_order": 2},
              {"id": "unassigned", "room_status": "unassigned", "room_id": None},
              {"id": "unknown", "room_status": "unknown"}, {"id": "legacy"}]

    removed = {device["id"]: device for device in core.diff_devices(before, [])["removed"]}

    assert removed["assigned"] == {key: value for key, value in before[0].items() if key != "local_key"}
    assert removed["unassigned"]["room_id"] is None
    assert removed["unknown"]["room_status"] == "unknown"
    assert "room_status" not in removed["legacy"] and "secret-key" not in json.dumps(removed)


def test_get_devices_reuses_session_or_reauthenticates(tmp_path, monkeypatch, capsys):
    session_path = tmp_path / "session.json"
    cached_session = {"token_info": {"access_token": "cached"}}
    core.save_session(session_path, cached_session)
    devices = [SimpleNamespace(id="device-1")]
    calls = []

    def fake_devices_from_session(session, path, *, include_rooms):
        assert include_rooms is False, "CLI must not make optional room requests"
        calls.append((session, path))
        if session == cached_session and len(calls) == 2:
            raise RuntimeError("expired")
        return devices

    monkeypatch.setattr(core, "devices_from_session", fake_devices_from_session)
    monkeypatch.setattr(core, "qr_login", lambda user_code, scheme, qr_png: {"token_info": {"access_token": "new"}})

    args = SimpleNamespace(relogin=False, session=str(session_path), user_code="user", scheme="smartlife", qr_png="qr.png")
    assert core.get_devices(args) == devices
    assert calls[-1] == (cached_session, str(session_path))

    assert core.get_devices(args) == devices
    assert "Saved session unusable" in capsys.readouterr().out
    assert core.load_session(session_path)["token_info"]["access_token"] == "new"

    args.relogin = True
    assert core.get_devices(args) == devices


def test_qr_login_success_and_timeout(monkeypatch, tmp_path, capsys):
    current_time = [0]
    sessions = [None, {"token_info": {"access_token": "token"}}]
    monkeypatch.setattr(core, "mint_qr_token", lambda user_code: "qr-token")
    monkeypatch.setattr(core, "render_qr", lambda content, path: None)
    monkeypatch.setattr(core, "poll_login", lambda token, user_code: sessions.pop(0))
    monkeypatch.setattr(core.time, "time", lambda: current_time[0])
    monkeypatch.setattr(core.time, "sleep", lambda seconds: current_time.__setitem__(0, current_time[0] + seconds))

    session = core.qr_login("user-code", "smartlife", tmp_path / "qr.png", poll_seconds=5)

    assert session["token_info"]["access_token"] == "token"
    assert "Logged in." in capsys.readouterr().out

    monkeypatch.setattr(core, "poll_login", lambda token, user_code: None)
    current_time[0] = 0
    try:
        core.qr_login("user-code", "smartlife", tmp_path / "qr.png", poll_seconds=1)
    except SystemExit as exc:
        assert "Login timed out" in str(exc)
    else:
        raise AssertionError("SystemExit was not raised")


def test_qr_login_validates_user_code_and_login_errors(monkeypatch):
    monkeypatch.setattr(core, "mint_qr_token", lambda user_code: (_ for _ in ()).throw(core.LoginError("bad code")))

    monkeypatch.setattr("builtins.input", lambda prompt: "")
    try:
        core.qr_login("", "smartlife", "qr.png")
    except SystemExit as exc:
        assert "A user code is required" in str(exc)
    else:
        raise AssertionError("SystemExit was not raised")

    monkeypatch.setattr("builtins.input", lambda prompt: (_ for _ in ()).throw(OSError))

    try:
        core.qr_login("", "smartlife", "qr.png")
    except OSError:
        pass
    else:
        raise AssertionError("input should have failed under captured stdin")

    try:
        core.qr_login("bad-user", "smartlife", "qr.png")
    except SystemExit as exc:
        assert "Double-check the user code" in str(exc)
    else:
        raise AssertionError("SystemExit was not raised")


def test_main_outputs_json_csv_and_empty_message(tmp_path, monkeypatch, capsys):
    csv_path = tmp_path / "devices.csv"
    device = SimpleNamespace(
        name="Demo Plug",
        id="device-id",
        uuid="uuid",
        local_key="local-key",
        product_id="product-id",
        product_name="Plug",
        category="cz",
        ip="192.168.1.10",
        online=True,
        sub=False,
        active_time=0,
        update_time=0,
        create_time=0,
        time_zone="UTC",
    )
    monkeypatch.setattr(core, "get_devices", lambda args: [device])

    core.main(["--json", "--csv", str(csv_path)])

    out = capsys.readouterr().out
    assert '"name": "Demo Plug"' in out
    assert "Wrote 1 row(s)" in out
    assert csv_path.exists()

    monkeypatch.setattr(core, "get_devices", lambda args: [])
    core.main([])

    assert "No devices found" in capsys.readouterr().out


def test_logout_removes_cached_session(tmp_path, monkeypatch, capsys):
    session = tmp_path / "session.json"
    session.write_text(json.dumps({"token_info": {}}), encoding="utf-8")
    monkeypatch.setattr(core, "get_devices", lambda args: [])
    ended = []
    monkeypatch.setattr(core, "revoke_session", lambda saved: ended.append(saved) or True)

    core.main(["--logout", "--session", str(session)])

    assert not session.exists()
    assert ended == [{"token_info": {}}]
    out = capsys.readouterr().out
    assert "Removed" in out and "Tuya ended this login." in out


@pytest.mark.parametrize("answer", [False, RuntimeError("url: /v1.0/m/token/refresh-token-value")])
def test_logout_removes_the_session_even_when_tuya_does_not_confirm(tmp_path, monkeypatch, capsys, answer):
    session = tmp_path / "session.json"
    session.write_text(json.dumps({"token_info": {}}), encoding="utf-8")

    def revoke(saved):
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(core, "revoke_session", revoke)

    core.main(["--logout", "--session", str(session)])

    assert not session.exists()
    captured = capsys.readouterr()
    assert "Removed" in captured.out and "did not confirm" in captured.out
    assert "refresh-token-value" not in captured.out + captured.err


def test_logout_deletes_the_session_before_asking_tuya(tmp_path, monkeypatch, capsys):
    session = tmp_path / "session.json"
    session.write_text(json.dumps({"token_info": {}}), encoding="utf-8")

    def interrupted(saved):
        assert not session.exists()
        raise KeyboardInterrupt   # Ctrl-C while Tuya is slow to answer

    monkeypatch.setattr(core, "revoke_session", interrupted)

    with pytest.raises(KeyboardInterrupt):
        core.main(["--logout", "--session", str(session)])

    assert not session.exists() and "Removed" in capsys.readouterr().out


def test_logout_knows_a_login_tuya_already_ended(tmp_path, monkeypatch, capsys):
    """With the real SDK, as the web app's logout reads it."""
    import requests

    session = tmp_path / "session.json"
    session.write_text(json.dumps(dict(REVOKE_SESSION, token_info=_token_info(expired=False))), encoding="utf-8")
    monkeypatch.setattr(requests.Session, "request", lambda self, method, url, **kwargs: _tuya_reply(EXPIRED_AT_TUYA))

    core.main(["--logout", "--session", str(session)])

    assert "Tuya ended this login." in capsys.readouterr().out


def test_logout_reports_missing_cached_session(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(core, "revoke_session", lambda saved: pytest.fail("no login to end"))

    core.main(["--logout", "--session", str(tmp_path / "missing.json")])

    assert "No cached session to remove." in capsys.readouterr().out


class _FakeTuyaClient:
    """Stands in for the SDK's API client. post() goes through session.request, as the SDK's does."""

    def __init__(self, reply=None, error=None):
        self.reply, self.error, self.timeouts = reply, error, []
        self.session = SimpleNamespace(request=self._request)

    def _request(self, method, url, **kwargs):
        self.timeouts.append(kwargs.get("timeout"))
        if self.error:
            raise self.error
        return self.reply

    def get(self, path, params=None):
        return self.session.request("GET", "https://example.test" + path, params=params, timeout=60)

    def post(self, path, params=None, body=None):
        return self.session.request("POST", "https://example.test" + path, json=body, timeout=60)


def _fake_sdk(monkeypatch, client):
    made = []

    class FakeManager:
        def __init__(self, *args):
            made.append(args)
            self.customer_api = client

        def unload(self):
            # The SDK's unload() posts and throws the reply away.
            self.customer_api.post("/v1.0/m/token/terminal/expire", None, {"terminalId": "terminal"})

    monkeypatch.setitem(sys.modules, "tuya_sharing", SimpleNamespace(Manager=FakeManager))
    return made


REVOKE_SESSION = {
    "client_id": "client", "user_code": "user-code", "terminal_id": "terminal",
    "endpoint": "https://example.test", "token_info": {"access_token": "token"},
}


@pytest.mark.parametrize("reply,confirmed", [
    ({"success": True}, True),
    ({"success": False}, False),
    (None, False),   # how the SDK answers an HTTP error
])
def test_revoke_session_reports_only_what_tuya_confirmed(monkeypatch, reply, confirmed):
    client = _FakeTuyaClient(reply=reply)
    made = _fake_sdk(monkeypatch, client)

    assert core.revoke_session(REVOKE_SESSION) is confirmed

    assert made[0][:5] == ("client", "user-code", "terminal", "https://example.test", {"access_token": "token"})
    assert made[0][5] is None, "a renewed token must never be written back to the file being deleted"
    assert client.timeouts == [core.REVOKE_TIMEOUT_SECONDS], "a logout must not wait as long as a device fetch"


def test_revoke_session_keeps_the_request_out_of_its_error(monkeypatch):
    _fake_sdk(monkeypatch, _FakeTuyaClient(error=RuntimeError("url: /v1.0/m/token/refresh-token-value")))

    with pytest.raises(ConnectionError) as caught:
        core.revoke_session(REVOKE_SESSION)

    assert str(caught.value) == "RuntimeError"
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


@pytest.mark.parametrize("status,confirmed", [(200, True), (500, False)])
def test_revoke_session_reads_what_the_real_sdk_was_told(status, confirmed):
    """With the real SDK and a local stand-in for Tuya: unload() must still go through the wrapped client."""
    import http.server
    import time

    seen = []

    class Tuya(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen.append(self.path)
            reply = json.dumps({"success": True, "t": 1}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Tuya)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        session = dict(REVOKE_SESSION, endpoint=f"http://127.0.0.1:{server.server_port}", token_info={
            "t": int(time.time() * 1000), "expire_time": 7200, "uid": "uid",
            "access_token": "access-token-value", "refresh_token": "refresh-token-value"})

        assert core.revoke_session(session, timeout=2) is confirmed
    finally:
        server.shutdown()
        server.server_close()

    assert seen == ["/v1.0/m/token/terminal/expire"]


def test_revoke_session_offline_never_logs_the_refresh_token(caplog):
    """With the real SDK: a failed renewal used to put the refresh token in the SDK's log line."""
    import socket

    with socket.socket() as probe:   # a local port nothing listens on
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    session = dict(REVOKE_SESSION, endpoint=f"http://127.0.0.1:{port}", token_info={
        "t": 0, "expire_time": 0, "uid": "uid", "access_token": "access-token-value",
        "refresh_token": "refresh-token-value"})

    with caplog.at_level("WARNING"), pytest.raises(ConnectionError) as caught:
        core.revoke_session(session, timeout=2)

    assert "net work error" in caplog.text, "the SDK did try to renew, and did log the failure"
    assert "refresh-token-value" not in caplog.text + str(caught.value)


def _token_info(expired):
    """An access token still valid, or one that expired a while ago, as after a few idle hours."""
    return {"t": 0 if expired else int(time.time() * 1000), "expire_time": 0 if expired else 7200,
            "uid": "uid", "access_token": "access-token-value", "refresh_token": "refresh-token-value"}


def _tuya_reply(body=None, status=200):
    """A requests response as far as the SDK reads one."""
    return SimpleNamespace(ok=status < 400, status_code=status, content=b"", json=lambda: body)


EXPIRED_AT_TUYA = {"success": False, "code": "1010", "msg": "token is expired"}


def test_revoke_session_waits_for_an_unreachable_tuya_once(monkeypatch):
    """With the real SDK: it tries twice to renew an expired token before it posts."""
    import requests

    attempts = []

    def unreachable(self, method, url, **kwargs):
        attempts.append((method, kwargs.get("timeout")))
        raise requests.exceptions.ConnectTimeout("timed out")

    monkeypatch.setattr(requests.Session, "request", unreachable)

    with pytest.raises(ConnectionError, match="ConnectTimeout"):
        core.revoke_session(dict(REVOKE_SESSION, token_info=_token_info(expired=True)))

    assert attempts == [("GET", core.REVOKE_TIMEOUT_SECONDS)], "one wait, not one per request"


@pytest.mark.parametrize("expired,renewal,ended", [
    (False, None, True),                                                   # the token in use was refused
    (True, EXPIRED_AT_TUYA, True),                                         # so was the refresh token
    (True, 500, False),                                                    # the refresh token may still work
    (True, {"success": False, "code": "500", "msg": "system error"}, False),
], ids=["token-in-use", "renewal-refused", "renewal-http-error", "renewal-server-error"])
def test_revoke_session_counts_a_refused_token_only_when_it_proves_the_login_ended(
        monkeypatch, expired, renewal, ended):
    """With the real SDK: Tuya answers the logout itself with "token is expired"."""
    import requests

    def tuya(self, method, url, **kwargs):
        if method == "GET":   # the SDK renewing the token
            return _tuya_reply(status=renewal) if isinstance(renewal, int) else _tuya_reply(renewal)
        return _tuya_reply(EXPIRED_AT_TUYA)

    monkeypatch.setattr(requests.Session, "request", tuya)

    assert core.revoke_session(dict(REVOKE_SESSION, token_info=_token_info(expired))) is ended


def test_revoke_session_counts_a_renewal_tuya_refused_on_either_try(monkeypatch):
    """With the real SDK: it tries twice to renew, and one refusal of the refresh token is proof."""
    import requests

    renewals = iter([_tuya_reply(status=500), _tuya_reply(EXPIRED_AT_TUYA)])

    def tuya(self, method, url, **kwargs):
        return next(renewals) if method == "GET" else _tuya_reply(EXPIRED_AT_TUYA)

    monkeypatch.setattr(requests.Session, "request", tuya)

    assert core.revoke_session(dict(REVOKE_SESSION, token_info=_token_info(expired=True))) is True


def test_a_device_fetch_never_logs_the_refresh_token(tmp_path, caplog):
    """With the real SDK: a fetch that has to renew its token while Tuya is out of reach."""
    import socket

    import requests.exceptions

    with socket.socket() as probe:   # a local port nothing listens on
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    session = dict(REVOKE_SESSION, endpoint=f"http://127.0.0.1:{port}", token_info={
        "t": 0, "expire_time": 0, "uid": "uid", "access_token": "access-token-value",
        "refresh_token": "refresh-token-value"})

    with caplog.at_level("DEBUG"), pytest.raises(requests.exceptions.ConnectionError):
        core.devices_from_session(session, tmp_path / "session.json")

    assert "net work error" in caplog.text, "the SDK did try to renew, and did log the failure"
    assert "/v1.0/m/token/<redacted>" in caplog.text
    assert "refresh-token-value" not in caplog.text


@pytest.mark.parametrize("logger,message,args", [
    ("tuya_sharing", "net work error = %s",
     (RuntimeError("Max retries exceeded with url: /v1.0/m/token/refresh-token-value?encdata=x"),)),
    ("tuya_sharing", "response ret = %s",   # a renewal's decrypted reply, at debug level
     ({"success": True, "result": {"accessToken": "access-token-value", "refreshToken": "refresh-token-value"}},)),
    ("tuya_sharing", "response ret = %s",   # a device list, at debug level
     ({"result": [{"id": "plug", "local_key": "device-local-key"}]},)),
    ("tuya_sharing", 'reply {"localKey": "device-local-key"}', ()),
    ("urllib3.connectionpool", '%s://%s:%s "%s %s %s" %s %s',   # urllib3's request line, at debug level
     ("https", "apigw.example", 443, "GET", "/v1.0/m/token/refresh-token-value?encdata=x", "HTTP/1.1", 200, 10)),
    ("urllib3.util.retry", "Incremented Retry for (url='%s'): %r",   # a failed request, at debug level
     ("/v1.0/m/token/refresh-token-value", "Retry(total=0)")),
    ("urllib3.connection", "Failed to parse headers (url=%s): %s",   # a reply with a broken header, at warning level
     ("https://apigw.example:443/v1.0/m/token/refresh-token-value", "[MissingHeaderBodySeparatorDefect()]")),
])
def test_log_lines_from_the_sdk_never_carry_tokens_or_keys(logger, message, args):
    log = logging.getLogger(logger)
    record = log.makeRecord(logger, logging.DEBUG, __file__, 1, message, args, None)

    assert log.filter(record), "the line is still written"
    written = record.getMessage()
    assert "<redacted>" in written
    assert not any(secret in written for secret in ("refresh-token-value", "access-token-value", "device-local-key"))


@pytest.mark.parametrize("render", [repr, json.dumps], ids=["python", "json"])
@pytest.mark.parametrize("special", ["'", '"', "\\'\"\\"], ids=["apostrophe", "quote", "escapes"])
def test_sdk_log_filter_redacts_the_entire_quoted_secret(caplog, render, special):
    secret = f"credential-start{special}credential-end"
    response = {"localKey": secret, "access_token": secret, "refreshToken": secret, "id": "plug"}
    with caplog.at_level(logging.DEBUG, logger="tuya_sharing"):
        logging.getLogger("tuya_sharing").debug("response ret = %s", render(response))

    assert caplog.text.count("<redacted>") == 3
    assert "plug" in caplog.text
    assert "credential-start" not in caplog.text and "credential-end" not in caplog.text


def test_sdk_http_error_keeps_the_status_without_the_raw_body(caplog):
    body = json.dumps({"localKey": 'test"quoted', "detail": "raw response text"}).encode()

    logging.getLogger("tuya_sharing").error(f"Response error: code=502, content={body}")

    assert caplog.messages == ["Response error: code=502"]


def test_atomic_write_replaces_content_at_owner_only_mode(tmp_path):
    import os
    import stat

    path = tmp_path / "secret.bin"
    core.atomic_write(path, b"first")
    core.atomic_write(path, b"second")

    assert path.read_bytes() == b"second"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert [p.name for p in tmp_path.iterdir()] == ["secret.bin"]


def test_atomic_write_creates_missing_directories(tmp_path):
    path = tmp_path / "nested" / "dir" / "secret.bin"

    core.atomic_write(path, b"data")

    assert path.read_bytes() == b"data"


# --------------------------------------------------------------------------- #
# diff_devices
# --------------------------------------------------------------------------- #
def _dev(device_id, name, key="key"):
    return {"id": device_id, "name": name, "local_key": key}


EMPTY_DIFF = {"key_changed": [], "added": [], "removed": [], "renamed": []}


def test_diff_reports_nothing_for_an_unchanged_list():
    devices = [_dev("a", "Plug"), _dev("b", "Lamp")]

    assert core.diff_devices(devices, list(devices)) == EMPTY_DIFF


def test_diff_reports_a_rotated_local_key():
    before = [_dev("a", "Kitchen Plug", "old-key")]
    after = [_dev("a", "Kitchen Plug", "new-key")]

    changes = core.diff_devices(before, after)

    assert changes["key_changed"] == [{"id": "a", "name": "Kitchen Plug"}]
    assert changes["added"] == changes["removed"] == changes["renamed"] == []


def test_diff_never_includes_the_key_values():
    before = [_dev("a", "Kitchen Plug", "old-secret")]
    after = [_dev("a", "Kitchen Plug", "new-secret")]

    rendered = json.dumps(core.diff_devices(before, after))

    assert "old-secret" not in rendered
    assert "new-secret" not in rendered


def test_diff_reports_added_and_removed_devices():
    changes = core.diff_devices([_dev("a", "Gone")], [_dev("b", "Fresh")])

    assert changes["added"] == [{"id": "b", "name": "Fresh"}]
    assert changes["removed"] == [{"id": "a", "name": "Gone"}]
    assert changes["key_changed"] == []


def test_removed_devices_keep_prior_home_membership_for_filtered_notices():
    previous = [dict(_dev("shared", "Gone"), home_ids=["home-a", "home-b"],
                     home_names=["First home", "Second home"]),
                dict(_dev("empty", "No home"), home_ids=[]), _dev("legacy", "Old cache")]

    changes = core.diff_devices(previous, [])

    assert changes["removed"] == [
        {"id": "shared", "name": "Gone", "home_ids": ["home-a", "home-b"]},
        {"id": "empty", "name": "No home", "home_ids": []},
        {"id": "legacy", "name": "Old cache"}]
    assert "local_key" not in json.dumps(changes) and "home_names" not in json.dumps(changes)
    changes["removed"][0]["home_ids"].clear()
    assert previous[0]["home_ids"] == ["home-a", "home-b"]


def test_removed_devices_keep_category_and_cloud_status_for_filtered_notices():
    previous = [{"id": "plug", "name": "Plug", "category": "cz", "online": False,
                 "local_key": "private-key", "status": {"switch": True}},
                {"id": "legacy", "name": "Legacy"}]

    assert core.diff_devices(previous, [])["removed"] == [
        {"id": "legacy", "name": "Legacy"},
        {"id": "plug", "name": "Plug", "category": "cz", "online": False},
    ]


def test_diff_reports_a_rename_with_the_previous_name():
    changes = core.diff_devices([_dev("a", "Lamp")], [_dev("a", "Bedroom Lamp")])

    assert changes["renamed"] == [{"id": "a", "name": "Bedroom Lamp", "was": "Lamp"}]


def test_diff_reports_a_rename_and_a_key_rotation_together():
    changes = core.diff_devices(
        [_dev("a", "Lamp", "old")], [_dev("a", "Bedroom Lamp", "new")]
    )

    assert changes["key_changed"] == [{"id": "a", "name": "Bedroom Lamp"}]
    assert changes["renamed"] == [{"id": "a", "name": "Bedroom Lamp", "was": "Lamp"}]


def test_diff_treats_a_bluetooth_device_gaining_a_gateway_key_as_a_change():
    """Tuya omits local_key entirely for Bluetooth-only devices."""
    before = [{"id": "a", "name": "BT Sensor"}]
    after = [_dev("a", "BT Sensor", "gateway-key")]

    assert core.diff_devices(before, after)["key_changed"] == [
        {"id": "a", "name": "BT Sensor"}
    ]
    assert core.diff_devices(before, list(before)) == EMPTY_DIFF


def test_diff_ignores_records_without_an_id():
    changes = core.diff_devices([{"name": "No id"}], [{"name": "Still no id"}])

    assert changes == EMPTY_DIFF


def test_diff_sorts_each_bucket_by_name():
    before = []
    after = [_dev("c", "zeta"), _dev("a", "Alpha"), _dev("b", "middle")]

    assert [e["name"] for e in core.diff_devices(before, after)["added"]] == [
        "Alpha", "middle", "zeta",
    ]


def test_diff_handles_a_missing_name():
    changes = core.diff_devices([], [{"id": "a"}])

    assert changes["added"] == [{"id": "a", "name": ""}]


# --------------------------------------------------------------------------- #
# --scan
# --------------------------------------------------------------------------- #
def _fake_lan_scan(monkeypatch, results, refused=()):
    import lan_scan

    calls = []

    def scan(targets, devices, known=None, **kwargs):
        calls.append({"targets": targets, "devices": devices, "known": known,
                      "routers": kwargs.get("routers")})
        return {"results": results, "summary": {
            "matched": sum(r["status"] == "ok" for r in results.values()),
            "devices": len(devices), "refused": list(refused), "duration": 1.5,
            "routers": sorted(kwargs.get("routers") or ()),   # as if each refused
        }}

    monkeypatch.setattr(lan_scan, "scan", scan)
    return calls


def test_scan_adds_lan_fields_to_json_and_csv(tmp_path, monkeypatch, capsys):
    csv_path = tmp_path / "devices.csv"
    plug, lamp = demo_device(), demo_device(id="lamp-1", name="Lamp")
    monkeypatch.setattr(core, "get_devices", lambda args: [plug, lamp])
    calls = _fake_lan_scan(monkeypatch, {plug.id: {
        "status": "ok", "ip": "192.168.1.61", "version": "3.4", "device22": False, "checked_at": 1.0,
    }}, refused=["192.168.1.9"])

    core.main(["--json", "--csv", str(csv_path), "--scan", "192.168.1.0/30"])

    captured = capsys.readouterr()
    listed = json.loads(captured.out[:captured.out.rindex("]") + 1])
    assert listed[0]["protocol_version"] == "3.4"
    assert listed[0]["local_ip"] == "192.168.1.61"
    assert listed[0]["lan_status"] == "ok"
    assert listed[1]["protocol_version"] == "" and listed[1]["lan_status"] == ""
    assert calls[0]["targets"] == ["192.168.1.1", "192.168.1.2"]
    assert calls[0]["known"] is None, "the CLI keeps no LAN state"
    assert calls[0]["routers"] == {"192.168.1.1"}
    # Progress goes to stderr, so the JSON on stdout stays parseable.
    assert "Found 1 of 2 device(s)" in captured.err
    assert "192.168.1.9" in captured.err
    assert "They may not be Tuya devices at all" in captured.err
    assert "router" not in captured.err, "the likely router is left out without a word"
    with csv_path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert rows[0]["protocol_version"] == "3.4" and rows[0]["device22"] == "False"


def test_scan_fields_show_in_the_text_listing(monkeypatch, capsys):
    plug = demo_device()
    monkeypatch.setattr(core, "get_devices", lambda args: [plug])
    _fake_lan_scan(monkeypatch, {plug.id: {
        "status": "busy", "ip": "192.168.1.61", "version": "3.3", "device22": True, "checked_at": 1.0,
    }})

    core.main(["--scan", "192.168.1.61"])

    out = capsys.readouterr().out
    assert "local_ip      : 192.168.1.61" in out
    assert "protocol_version: 3.3" in out
    assert "lan_status    : busy" in out


def test_scan_gives_a_keyless_gateway_the_key_it_answered_to(monkeypatch, capsys):
    gateway = demo_device(id="gw-1", name="Gateway", local_key=None, category="wg2", sub=True)
    valve = demo_device(id="valve-1", name="Valve", local_key="valve-key-012345", sub=True)
    monkeypatch.setattr(core, "get_devices", lambda args: [gateway, valve])
    _fake_lan_scan(monkeypatch, {"gw-1": {
        "status": "ok", "ip": "192.168.2.8", "version": "3.4", "device22": False,
        "checked_at": 1.0, "key_from": "valve-1",
    }})

    core.main(["--json", "--scan", "192.168.2.8"])

    listed = json.loads(capsys.readouterr().out)
    assert listed[0]["local_key"] == "valve-key-012345"
    assert listed[0]["local_key_from"] == "valve-1"
    assert "local_key_from" not in listed[1]


def test_scan_names_the_gateway_a_sub_device_is_reached_through(tmp_path, monkeypatch, capsys):
    csv_path = tmp_path / "devices.csv"
    gateway = demo_device(id="gw-1", name="Gateway", local_key=None, category="wg2", sub=True)
    valve = demo_device(id="valve-1", name="Valve", local_key="valve-key-012345", sub=True)
    monkeypatch.setattr(core, "get_devices", lambda args: [gateway, valve])
    _fake_lan_scan(monkeypatch, {
        "gw-1": {"status": "ok", "ip": "192.168.2.8", "version": "3.4", "device22": False,
                 "checked_at": 1.0, "key_from": "valve-1"},
        "valve-1": {"status": "via_gateway", "ip": "192.168.2.8", "version": "3.4", "device22": False,
                    "checked_at": 1.0, "gateway_id": "gw-1", "sub_online": False},
    })

    core.main(["--json", "--csv", str(csv_path), "--scan", "192.168.2.8"])

    out = capsys.readouterr().out
    listed = json.loads(out[:out.rindex("]") + 1])
    assert listed[1]["lan_gateway_id"] == "gw-1"
    assert listed[1]["protocol_version"] == "3.4", "the gateway's, which tools need to reach it"
    assert listed[1]["lan_sub_online"] is False, "its gateway reports it offline"
    assert "lan_gateway_id" not in listed[0] and "lan_sub_online" not in listed[0]
    with csv_path.open(newline="", encoding="utf-8") as f:
        rows = {r["id"]: r for r in csv.DictReader(f)}
    assert rows["valve-1"]["lan_gateway_id"] == "gw-1" and rows["gw-1"]["lan_gateway_id"] == ""
    assert rows["valve-1"]["local_ip"] == "192.168.2.8"
    assert rows["valve-1"]["protocol_version"] == "3.4", "CSV keeps the gateway's connection details"
    assert rows["valve-1"]["lan_sub_online"] == "False" and rows["gw-1"]["lan_sub_online"] == ""


def test_scan_lists_gateways_it_couldnt_tell_apart(monkeypatch, capsys):
    import lan_scan

    valve = demo_device(id="valve-1", name="Valve", local_key="valve-key-012345", sub=True)
    monkeypatch.setattr(core, "get_devices", lambda args: [valve])
    monkeypatch.setattr(lan_scan, "scan", lambda *a, **k: {"results": {}, "summary": {
        "matched": 0, "devices": 2, "refused": [], "duration": 1.0,
        "unnamed_gateways": [{"ip": "192.168.2.8", "version": "3.4", "sub_devices": ["valve-1"]}],
    }})

    core.main(["--json", "--scan", "192.168.2.8"])

    err = capsys.readouterr().err
    assert "1 gateway(s) answered to local keys Tuya lists on sub-devices: 192.168.2.8 (Valve)" in err
    assert "router's client list" in err


def test_scan_rejects_bad_targets_before_logging_in(monkeypatch):
    monkeypatch.setattr(core, "get_devices", lambda args: pytest.fail("must not log in"))

    with pytest.raises(SystemExit) as exc:
        core.main(["--scan", "8.8.8.8"])

    assert "--scan" in str(exc.value) and "private" in str(exc.value)


def test_a_broken_scanner_still_prints_the_device_list(monkeypatch, capsys):
    import lan_scan

    plug = demo_device()
    monkeypatch.setattr(core, "get_devices", lambda args: [plug])

    def broken(*args, **kwargs):
        raise lan_scan.ScannerUnavailable("tinytuya could not be loaded (ImportError)")

    monkeypatch.setattr(lan_scan, "scan", broken)
    core.main(["--json", "--scan", "192.168.2.0/30"])

    captured = capsys.readouterr()
    assert json.loads(captured.out)[0]["id"] == plug.id
    assert "Skipping --scan: tinytuya could not be loaded" in captured.err


# --------------------------------------------------------------------------- #
# Fetching with the real SDK, against a local stand-in for Tuya
# --------------------------------------------------------------------------- #
def _tuya(**kwargs):
    local_tuya = pytest.importorskip("local_tuya", reason="needs tuya-device-sharing-sdk")
    homes = kwargs.pop("homes", None)
    if homes is None:
        ids = [f"device-{n}" for n in range(8)]
        homes = {"home-a": [local_tuya.device(i) for i in ids[:5]],
                 "home-b": [local_tuya.device(i) for i in ids[5:]]}
    return local_tuya, local_tuya.LocalTuya(homes, **kwargs)


@pytest.fixture()
def several_at_once(monkeypatch):
    """Each test starts as a new process would, and leaves no decision behind."""
    monkeypatch.setattr(core, "_one_device_at_a_time_until", 0.0)


def _own_details(device):
    """Whether every detail on a fetched device is the one Tuya gave for that device."""
    return (json.loads(device.function["switch"].values) == {"of": device.id}
            and json.loads(device.status_range["switch"].values) == {"of": device.id}
            and device.status_range["switch"].report_type == f"sum-{device.id}"
            and device.local_strategy[1]["config_item"]["pid"] == f"product-{device.id}"
            and device.support_local is True and device.status == {"switch": True})


def test_fetch_asks_about_several_devices_at_once_and_reads_the_same_list(tmp_path, several_at_once, monkeypatch):
    path = tmp_path / "session.json"
    rooms = {"device-1": {"id": 7, "name": "Kitchen", "displayOrder": 2}}
    local_tuya, tuya = _tuya(delay=0.03, rooms=rooms)
    with tuya:
        together = core.devices_from_session(local_tuya.session(tuya.endpoint), path)
        seen, most = list(tuya.requests), tuya.most_at_once
    monkeypatch.setattr(core, "_one_device_at_a_time_until", float("inf"))
    local_tuya, tuya = _tuya(delay=0, rooms=rooms)
    with tuya:
        one_by_one = core.devices_from_session(local_tuya.session(tuya.endpoint), path)
        assert tuya.most_at_once == 1 and sorted(tuya.requests) == sorted(seen), "the same requests either way"

    ids = [f"device-{n}" for n in range(8)]
    assert [device.id for device in together] == ids, "listed in Tuya's order"
    assert all(_own_details(device) for device in together)
    assert [core.device_dict(d) for d in together] == [core.device_dict(d) for d in one_by_one]
    assert together.home_ids == one_by_one.home_ids and together.homes == one_by_one.homes
    assert together.device_rooms == one_by_one.device_rooms == {
        **{device_id: None for device_id in ids}, "device-1": {"id": "7", "name": "Kitchen", "display_order": 2}}
    assert 1 < most <= core.FETCH_WORKERS
    assert seen[0] == ("homes", None), "alone and first: it renews a token about to expire"
    assert [kind for kind, _ in seen[1:3]] == ["devices", "devices"], "both homes are listed before any detail"
    for device_id in ids:
        own = [kind for kind, asked in seen if asked == device_id]
        assert own == ["specifications", "strategy", "custom_type", "report_types", "room"], "the SDK's order"


def test_a_device_in_two_homes_is_asked_about_once(tmp_path, several_at_once):
    local_tuya, tuya = _tuya(homes={})
    tuya.homes = {"first": [local_tuya.device("shared", name="First")],
                  "second": [local_tuya.device("own"), local_tuya.device("shared", name="Last")]}
    with tuya:
        devices = core.devices_from_session(local_tuya.session(tuya.endpoint), tmp_path / "session.json")

    assert [(device.id, device.name) for device in devices] == [("shared", "Last"), ("own", "Device own")]
    assert devices.home_ids == {"shared": ["first", "second"], "own": ["second"]}
    assert all(_own_details(device) for device in devices)
    assert all(tuya.count(kind, "shared") == 1 for kind in ("specifications", "strategy", "report_types", "room"))


def test_a_token_renewed_by_the_first_request_is_saved_before_the_rest_go_out_together(tmp_path, several_at_once):
    path = tmp_path / "session.json"
    local_tuya, tuya = _tuya(delay=0.03)
    with tuya:
        session = local_tuya.session(tuya.endpoint, expires_in=30)
        devices = core.devices_from_session(session, path)

        assert tuya.requests[:2] == [("token", None), ("homes", None)] and tuya.count("token") == 1
        assert tuya.most_at_once > 1 and len(devices) == 8
    assert core.load_session(path)["token_info"]["access_token"] == "renewed-access-token"


def test_a_token_close_to_expiry_keeps_the_fetch_to_one_device_at_a_time(tmp_path, several_at_once):
    local_tuya, tuya = _tuya(delay=0.01)
    with tuya:
        session = local_tuya.session(tuya.endpoint, expires_in=core.TOKEN_MARGIN_SECONDS - 60)
        devices = core.devices_from_session(session, tmp_path / "session.json")

        assert tuya.most_at_once == 1 and tuya.count("token") == 0
    assert len(devices) == 8 and all(_own_details(device) for device in devices)
    assert core._one_device_at_a_time_until == 0, "only for this fetch"


@pytest.mark.parametrize("refusal", [{"code": "1108", "msg": "too many requests device-3 key-device-3"}, 503])
def test_a_refused_fetch_is_made_again_one_device_at_a_time(tmp_path, several_at_once, capsys, refusal):
    refused = []

    def fail(kind, device_id):
        # Refuses while it is asked about several devices at once, then answers.
        if kind == "specifications" and device_id == "device-3" and not refused:
            refused.append(device_id)
            return refusal
        return None

    local_tuya, tuya = _tuya(delay=0.01, fail=fail)
    with tuya:
        session = local_tuya.session(tuya.endpoint)
        devices = core.devices_from_session(session, tmp_path / "session.json")
        assert len(devices) == 8 and all(_own_details(device) for device in devices)
        assert len(devices.device_rooms) == 8
        assert tuya.count("homes") == 1 and tuya.count("devices") == 4, "listed again, the SDK's way"

        asked = len(tuya.requests)
        tuya.most_at_once = 0
        core.devices_from_session(session, tmp_path / "session.json")
        assert tuya.most_at_once == 1, "fetches soon after do not try again"
        assert len(tuya.requests) - asked == 1 + 2 + 8 * 5

        # An hour on, Tuya may have been busy only that once.
        core._one_device_at_a_time_until -= core.ONE_AT_A_TIME_SECONDS
        tuya.most_at_once = 0
        assert len(core.devices_from_session(session, tmp_path / "session.json")) == 8
        assert tuya.most_at_once > 1

    err = capsys.readouterr().err
    assert "one device at a time" in err
    assert "device-3" not in err and "too many requests" not in err, "the error's type only"


def test_a_fetch_that_fails_one_device_at_a_time_too_reports_that_failure(tmp_path, several_at_once):
    from tuya_sharing.exceptions import ApiRequestException

    local_tuya, tuya = _tuya(fail=lambda kind, device_id: (
        {"code": "1010", "msg": "token is expired"} if kind == "strategy" else None))
    with tuya:
        with pytest.raises(ApiRequestException) as raised:
            core.devices_from_session(local_tuya.session(tuya.endpoint), tmp_path / "session.json")

    assert str(raised.value.error_code) == "1010", "what the app reads to ask for a new login"
    assert core._one_device_at_a_time_until == 0, "it failed both ways, so the next login starts afresh"


def test_an_unreachable_tuya_is_not_asked_a_second_time(tmp_path, several_at_once):
    import requests.exceptions

    local_tuya, tuya = _tuya(fail=lambda kind, device_id: local_tuya.DROP if kind == "specifications" else None)
    with tuya:
        with pytest.raises(requests.exceptions.ConnectionError):
            core.devices_from_session(local_tuya.session(tuya.endpoint), tmp_path / "session.json")

        assert tuya.count("devices") == 2, "each home listed once"
        assert tuya.count("specifications") <= core.FETCH_WORKERS, "devices not yet asked about are left alone"
    assert core._one_device_at_a_time_until == 0, "an outage says nothing about what Tuya accepts"


def test_a_room_outage_keeps_the_devices_and_stops_asking_for_rooms(tmp_path, several_at_once):
    local_tuya, tuya = _tuya(fail=lambda kind, device_id: local_tuya.DROP if kind == "room" else None)
    with tuya:
        devices = core.devices_from_session(local_tuya.session(tuya.endpoint), tmp_path / "session.json")

        assert tuya.count("room") <= core.FETCH_WORKERS
    assert len(devices) == 8 and all(_own_details(device) for device in devices)
    assert devices.device_rooms == {}, "unknown, not unassigned"


def test_the_cli_fetch_skips_rooms_and_still_asks_about_several_devices(tmp_path, several_at_once):
    local_tuya, tuya = _tuya(delay=0.03)
    with tuya:
        devices = core.devices_from_session(
            local_tuya.session(tuya.endpoint), tmp_path / "session.json", include_rooms=False)

        assert tuya.count("room") == 0 and tuya.most_at_once > 1
    assert devices.device_rooms is None and all(_own_details(device) for device in devices)


def test_a_token_renewed_while_several_devices_are_asked_about(tmp_path, several_at_once, monkeypatch):
    """With the real SDK: every renewed token is already close to expiry, so each request renews again."""
    monkeypatch.setattr(core, "TOKEN_MARGIN_SECONDS", -3600)   # several at once regardless
    local_tuya, tuya = _tuya(renewed_for=30)
    with tuya:
        session = local_tuya.session(tuya.endpoint, expires_in=30)
        devices = core.devices_from_session(session, tmp_path / "session.json")

        renewals = tuya.count("token")
        assert renewals > tuya.count("homes") + tuya.count("devices"), "renewed during the details too"
        # Each request waited for its own renewal. Beside another's, it would skip it and send the old token.
        assert renewals == len(tuya.requests) - renewals
    assert len(devices) == 8 and all(_own_details(device) for device in devices)
    assert core._one_device_at_a_time_until == 0


def test_requests_made_together_wait_for_one_token_renewal():
    """The SDK guards a renewal with a plain flag, so a request beside it went on with the old token."""

    class Client:   # renews the way the SDK's CustomerApi does
        token, renewing, renewals = "old", False, 0

        def refresh_access_token_if_need(self):
            if self.renewing or self.token != "old":
                return
            self.renewing = True
            try:
                self.refresh_access_token_if_need()   # the renewal's own request checks again
                time.sleep(0.05)
                self.token, self.renewals = "renewed", self.renewals + 1
            finally:
                self.renewing = False

    client, seen = Client(), []
    core._renew_one_at_a_time(client)

    def request():
        client.refresh_access_token_if_need()
        seen.append(client.token)

    # Daemon threads: a renewal that waits on itself fails here instead of hanging the run.
    threads = [threading.Thread(target=request, daemon=True) for _ in range(core.FETCH_WORKERS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)

    assert seen == ["renewed"] * core.FETCH_WORKERS and client.renewals == 1


def test_each_runs_a_few_at_a_time_in_order_and_stops_starting_after_a_failure():
    started, release = [], threading.Event()

    def work(item):
        started.append(item)
        if item == 1:
            release.wait(5)
            raise ValueError("second")
        if item == 0:
            release.set()
            raise KeyError("first")
        return item * 10

    assert core._each([3, 1, 2], lambda item: item * 10, workers=2) == [30, 10, 20], "results in item order"
    assert core._each([], work, workers=4) == []
    with pytest.raises(KeyError):
        core._each(range(40), work, workers=2)   # both fail: the first in item order is the one raised
    assert len(started) < 40, "items not yet started were skipped"
