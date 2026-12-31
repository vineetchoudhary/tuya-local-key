"""web/columns.py: which columns of the device table are hidden, for every browser that uses the app."""

import importlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import device_preferences
import tuya_devices as core
from web import columns

SESSION = {"client_id": "client-id", "user_code": "account-a", "endpoint": "https://openapi.tuyaeu.com",
           "terminal_id": "terminal-a", "token_info": {"access_token": "secret"}}
URL = "/api/table-columns"


@pytest.fixture
def started(monkeypatch, tmp_path):
    """start() runs the app afresh on the same data folder, as a restart does. Logged in at first."""
    monkeypatch.setenv("SESSION_FILE", str(tmp_path / "session.json"))
    monkeypatch.setenv("HASS_OPTIONS_FILE", str(tmp_path / "no-options.json"))
    for name in ("AUTH_USERNAME", "AUTH_PASSWORD", "TABLE_COLUMNS_FILE", "DEVICE_PREFERENCES_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(core, "revoke_session", lambda session: True)
    core.save_session(str(tmp_path / "session.json"), SESSION)

    def start():
        import app
        return importlib.reload(app).app.test_client()
    return start


@pytest.fixture
def client(started):
    return started()


@pytest.fixture
def saved_file(tmp_path):
    return tmp_path / "table-columns.json"


def hidden(client):
    response = client.get(URL)
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    return response.json["hidden"]


def test_nothing_is_hidden_at_first_and_reading_writes_nothing(client, saved_file):
    assert hidden(client) == []
    assert not saved_file.exists()


def test_changes_add_up_in_the_tables_order(client):
    assert client.patch(URL, json={"hide": ["update_time", "id"]}).json == {"hidden": ["id", "update_time"]}
    assert client.patch(URL, json={"hide": ["local_ip"], "show": ["id"]}).json == {"hidden": ["local_ip", "update_time"]}
    assert client.patch(URL, json={"show": ["online", "local_ip"]}).json == {"hidden": ["update_time"]}
    assert hidden(client) == ["update_time"]


def test_a_change_that_changes_nothing_is_not_written(client, monkeypatch):
    client.patch(URL, json={"hide": ["id"]})
    monkeypatch.setattr(core, "atomic_write", lambda *args, **kwargs: pytest.fail("nothing to write"))
    assert client.patch(URL, json={"hide": ["id"], "show": ["online"]}).json == {"hidden": ["id"]}


@pytest.mark.parametrize("payload", [None, [], {}, "id", {"hide": "id"}, {"hide": None}, {"hide": ["name"]},
                                     {"hide": ["id", "details"]}, {"hide": [["id"]]}, {"hide": [{}]}, {"hide": [1]},
                                     {"hide": ["id"], "show": ["id"]}, {"hidden": ["id"]},
                                     {"hide": ["id"], "account_id": "a"}])
def test_an_invalid_change_is_refused_whole(client, payload):
    client.patch(URL, json={"hide": ["product_id"]})
    response = client.patch(URL, data=json.dumps(payload), content_type="application/json")
    assert response.status_code == 400 and response.json == {"error": "invalid_columns"}
    assert hidden(client) == ["product_id"]


def test_it_needs_a_login_and_outlives_one(started, client, tmp_path):
    client.patch(URL, json={"hide": ["product_id"]})
    assert client.post("/api/logout").status_code == 200
    for response in (client.get(URL), client.patch(URL, json={"show": ["product_id"]})):
        assert response.status_code == 401 and response.json == {"error": "not_logged_in"}

    core.save_session(str(tmp_path / "session.json"), dict(SESSION, user_code="account-b"))
    assert hidden(started()) == ["product_id"], "one choice for the app, after a restart and for another account too"


@pytest.mark.parametrize("content", ["", "not json", "[]", "{}", '{"hidden": "id"}', '{"hidden": {"id": 1}}', "\xff\xfe",
                                     "[" * 100_000])
def test_an_unreadable_file_hides_nothing_and_the_next_change_repairs_it(client, saved_file, content):
    saved_file.write_bytes(content.encode("latin1"))
    assert hidden(client) == []
    assert client.patch(URL, json={"hide": ["id"]}).json == {"hidden": ["id"]}
    assert json.loads(saved_file.read_text()) == {"hidden": ["id"]}


def test_a_column_this_version_does_not_know_is_ignored(client, saved_file):
    saved_file.write_text(json.dumps({"hidden": ["id", "from_a_later_version", "name", 5, ["id"]]}))
    assert hidden(client) == ["id"]


def test_a_failed_write_changes_nothing(client, monkeypatch):
    client.patch(URL, json={"hide": ["id"]})

    def full_disk(*args, **kwargs):
        raise OSError("No space left on device")
    with monkeypatch.context() as patch:
        patch.setattr(core, "atomic_write", full_disk)
        response = client.patch(URL, json={"hide": ["online"]})
    assert response.status_code == 503 and response.json == {"error": "columns_not_saved"}
    assert hidden(client) == ["id"]


def test_changes_from_several_browsers_at_once_all_count(client):
    with ThreadPoolExecutor(max_workers=8) as browsers:
        list(browsers.map(lambda name: client.application.test_client().patch(URL, json={"hide": [name]}),
                          columns.OPTIONAL))
    assert hidden(client) == list(columns.OPTIONAL)


def test_the_choice_stays_out_of_the_file_older_versions_read_strictly(client, tmp_path):
    """4.4 and earlier refuse a preferences file with any other field, and then show no devices at all."""
    account = device_preferences.account_id(SESSION)
    preferences = tmp_path / "device-preferences.json"
    device_preferences.PreferenceStore(preferences).update(account, exclude=["plug"])
    before = preferences.read_bytes()

    client.patch(URL, json={"hide": list(columns.OPTIONAL)})

    assert preferences.read_bytes() == before


def test_the_file_can_be_kept_elsewhere(started, monkeypatch, tmp_path, saved_file):
    elsewhere = tmp_path / "elsewhere" / "columns.json"
    monkeypatch.setenv("TABLE_COLUMNS_FILE", str(elsewhere))
    started().patch(URL, json={"hide": ["id"]})
    assert json.loads(elsewhere.read_text()) == {"hidden": ["id"]}
    assert not Path(saved_file).exists()
