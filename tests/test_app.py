import importlib
import json
import os
import re
import shutil
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from html.parser import HTMLParser
from unittest.mock import Mock
from urllib.parse import urljoin

import pytest
from werkzeug.middleware.dispatcher import DispatcherMiddleware
from werkzeug.test import Client
from werkzeug.wrappers import Response

import device_cache
import device_preferences
import device_values
import lan_scan
import support_report
import tuya_devices as core
from tuya_devices import revoke_session as revoke_tuya_session
from web import caches, common


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def webapp(tmp_path, monkeypatch):
    monkeypatch.setenv("SESSION_FILE", str(tmp_path / "session.json"))
    monkeypatch.setenv("CHECK_FOR_UPDATES", "true")
    monkeypatch.setenv("CHANGE_HISTORY", "on")
    import app

    app = importlib.reload(app)
    app.app.config.update(TESTING=True)
    # Logging out asks Tuya to end the login. No test may make that call.
    monkeypatch.setattr(core, "revoke_session", lambda session: True)
    with app.state.pending_lock:
        app.state.pending.clear()
    with app.state.devices_cache_lock:
        app.state.devices_cache = None
    return app


def test_api_responses_are_not_cached(webapp):
    response = webapp.app.test_client().get("/api/state")

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("token_name,ingress,expected_ha", [
    (None, False, False), (None, True, True), ("SUPERVISOR_TOKEN", False, True), ("HASSIO_TOKEN", False, True),
])
def test_update_status_detects_home_assistant_without_exposing_its_token(webapp, monkeypatch, token_name, ingress, expected_ha):
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    monkeypatch.delenv("HASSIO_TOKEN", raising=False)
    if token_name:
        monkeypatch.setenv(token_name, "private-supervisor-token")
    calls = []

    def status(version, **kwargs):
        calls.append((version, kwargs))
        return {"available": False, "check_after_seconds": 3600}

    monkeypatch.setattr(webapp.state.update_checker, "status", status)
    client = webapp.app.test_client()
    assert client.get("/").status_code == 200
    assert calls == [], "rendering the page must not wait for a release check"
    headers = {"X-Ingress-Path": "/api/hassio_ingress/test"} if ingress else {}
    response = client.get("/api/updates", headers=headers)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert calls[0][1] == {"home_assistant": expected_ha,
                           "supervisor_token": "private-supervisor-token" if token_name else None, "manual": False}
    assert "private-supervisor-token" not in response.text


def test_update_status_uses_the_apps_existing_authentication(tmp_path, monkeypatch):
    module = _reload_app(monkeypatch, tmp_path, AUTH_USERNAME="admin", AUTH_PASSWORD="secret")
    monkeypatch.setattr(module.state.update_checker, "status", lambda *args, **kwargs: {"available": False})
    client = module.app.test_client()
    assert client.get("/api/updates").status_code == 401
    assert client.get("/api/updates", auth=("admin", "secret")).status_code == 200
    assert client.get("/api/updates", headers={"X-Ingress-Path": "/api/hassio_ingress/test"},
                      environ_overrides={"REMOTE_ADDR": "172.30.32.2"}).status_code == 200
    assert client.post("/api/updates/check").status_code == 401
    assert client.post("/api/updates/check", auth=("admin", "secret")).status_code == 200


def test_manual_update_endpoint_explicitly_bypasses_the_daily_cooldown(webapp, monkeypatch):
    calls = []

    def status(version, **kwargs):
        calls.append(kwargs)
        return {"available": False}

    monkeypatch.setattr(webapp.state.update_checker, "status", status)
    response = webapp.app.test_client().post("/api/updates/check")
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    assert calls[0]["manual"] is True


def test_update_checks_are_enabled_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("CHECK_FOR_UPDATES", raising=False)
    module = _reload_app(monkeypatch, tmp_path)
    assert module.settings.CHECK_FOR_UPDATES is True
    response = module.app.test_client().get("/")
    assert json.loads(_FrontendDocument(response.text).config)["checkForUpdates"] is True
    assert 'id="footerCheckUpdates"' in response.text


@pytest.mark.parametrize("value,enabled", [
    ("false", False), ("OFF", False), ("0", False), ("no", False), (" FaLsE ", False),
    ("true", True), ("on", True), ("1", True), ("yes", True), ("", True),
])
def test_update_check_environment_setting(tmp_path, monkeypatch, value, enabled):
    module = _reload_app(monkeypatch, tmp_path, CHECK_FOR_UPDATES=value)
    assert module.settings.CHECK_FOR_UPDATES is enabled


@pytest.mark.parametrize("key,value,environment,enabled", [
    ("CHECK_FOR_UPDATES", False, "true", False),
    ("CHECK_FOR_UPDATES", True, "false", True),
    ("check_for_updates", False, "true", False),
    ("check_for_updates", True, "false", True),
])
def test_home_assistant_update_toggle_overrides_the_environment(tmp_path, monkeypatch, key, value, environment, enabled):
    options = tmp_path / "options.json"
    options.write_text(json.dumps({key: value}))
    module = _reload_app(monkeypatch, tmp_path, CHECK_FOR_UPDATES=environment, HASS_OPTIONS_FILE=str(options))
    assert module.settings.CHECK_FOR_UPDATES is enabled


@pytest.mark.parametrize("authentication", [False, True])
def test_disabled_updates_skip_the_checker_and_block_both_routes(tmp_path, monkeypatch, authentication):
    import updates

    def forbidden(*args, **kwargs):
        pytest.fail("Disabled update checks must not create a checker or contact a service")

    monkeypatch.setattr(updates, "UpdateChecker", forbidden)
    monkeypatch.setattr(updates, "_get_json", forbidden)
    options = {"CHECK_FOR_UPDATES": "false", "SUPERVISOR_TOKEN": "private-supervisor-token"}
    if authentication:
        options.update(AUTH_USERNAME="admin", AUTH_PASSWORD="secret")
    module = _reload_app(monkeypatch, tmp_path, **options)
    client = module.app.test_client()
    auth = ("admin", "secret") if authentication else None
    for method, path in ((client.get, "/api/updates"), (client.post, "/api/updates/check")):
        if authentication:
            assert method(path).status_code == 401
        response = method(path, auth=auth)
        assert response.status_code == 200
        assert response.json == {"enabled": False, "available": False, "status": "disabled"}
        assert response.headers["Cache-Control"] == "no-store"
    response = client.get("/", auth=auth)
    assert response.status_code == 200
    assert json.loads(_FrontendDocument(response.text).config)["checkForUpdates"] is False
    for control in ("updateBadge", "footerCheckUpdates", "footerUpdateBadge", "updateDialog"):
        assert f'id="{control}"' not in response.text
    assert 'class="footer-version"' in response.text
    assert not (tmp_path / "update-check.json").exists()


def test_app_icon_serves_home_assistant_icon(webapp):
    response = webapp.app.test_client().get("/icon.png")

    assert response.status_code == 200
    assert response.mimetype == "image/png"
    assert response.data == (ROOT / "tuya_local_key" / "icon.png").read_bytes()


def test_app_icon_uses_ingress_relative_urls(webapp):
    response = webapp.app.test_client().get("/")

    assert response.status_code == 200
    assert 'href="icon.png"' in response.text
    assert 'src="icon.png"' in response.text
    assert 'href="/icon.png"' not in response.text
    assert 'src="/icon.png"' not in response.text


class _FrontendDocument(HTMLParser):
    def __init__(self, markup):
        super().__init__()
        self.assets = []
        self.config = ""
        self.reading_config = False
        self.inline_code = False
        self.inline_styles = False
        self.feed(markup)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.inline_styles |= "style" in attrs or tag == "style"
        if tag == "link" and attrs.get("rel") == "stylesheet":
            self.assets.append(attrs["href"])
        if tag == "script":
            self.reading_config = attrs.get("id") == "app-config" and attrs.get("type") == "application/json"
            if "src" in attrs:
                assert attrs.get("type") == "module"
                self.assets.append(attrs["src"])
            elif not self.reading_config:
                self.inline_code = True

    def handle_data(self, data):
        if self.reading_config:
            self.config += data

    def handle_endtag(self, tag):
        if tag == "script":
            self.reading_config = False


@pytest.mark.parametrize("prefix", ["", "/api/hassio_ingress/frontend-test"])
def test_frontend_asset_graph_loads_at_root_and_through_ingress(webapp, prefix):
    mounted = DispatcherMiddleware(webapp.app, {prefix: webapp.app}) if prefix else webapp.app
    client = Client(mounted, Response)
    headers = {"X-Ingress-Path": prefix} if prefix else {}
    response = client.get(prefix + "/", headers=headers)
    assert response.status_code == 200
    document = _FrontendDocument(response.text)
    assert not document.inline_code
    assert not document.inline_styles
    assert json.loads(document.config)["gatewayCategories"] == sorted(lan_scan.GATEWAY_CATEGORIES)
    assert document.assets
    assert all(not asset.startswith(("/", "http:", "https:")) for asset in document.assets)
    pending = [urljoin(prefix + "/", asset) for asset in document.assets]
    visited = set()
    while pending:
        asset = pending.pop()
        if asset in visited:
            continue
        visited.add(asset)
        assert re.match(re.escape(prefix) + r"/assets/[0-9a-f]{16}/", asset)
        loaded = client.get(asset, headers=headers)
        assert loaded.status_code == 200, asset
        assert "{{" not in loaded.text, asset
        if asset.endswith(".css"):
            assert loaded.mimetype == "text/css"
        else:
            assert loaded.mimetype in ("text/javascript", "application/javascript")
            imports = re.findall(r'''(?m)^import\s+[^;]+?\s+from\s+["']([^"']+)["']''', loaded.text)
            assert all(module.startswith(("./", "../")) for module in imports)
            pending.extend(urljoin(asset, module) for module in imports)
    assert any(asset.endswith(".css") for asset in visited)
    assert any("/shared/" in asset for asset in visited)


@pytest.mark.parametrize("value,enabled", [("on", True), ("off", False), ("false", False), ("0", False)])
def test_change_history_setting_is_passed_to_the_frontend(tmp_path, monkeypatch, value, enabled):
    module = _reload_app(monkeypatch, tmp_path, CHANGE_HISTORY=value)
    response = module.app.test_client().get("/")
    assert response.status_code == 200
    assert json.loads(_FrontendDocument(response.text).config)["changeHistory"] is enabled


def test_frontend_configuration_is_serialized_as_inert_json(webapp, monkeypatch):
    categories = {"bridge", "gateway</script><script>alert(1)</script>"}
    monkeypatch.setattr(lan_scan, "GATEWAY_CATEGORIES", categories)
    response = webapp.app.test_client().get("/")
    document = _FrontendDocument(response.text)
    assert json.loads(document.config) == {"gatewayCategories": sorted(categories), "checkForUpdates": True,
                                          "changeHistory": True}
    assert not document.inline_code
    assert "gateway</script>" not in response.text


@pytest.mark.parametrize("path", ["/", "/static/css/base.css", "/static/js/app.js", "/static/js/shared/model.js",
                                  "/assets/any-version/js/app.js"])
def test_frontend_assets_follow_direct_and_ingress_authentication(tmp_path, monkeypatch, path):
    module = _reload_app(monkeypatch, tmp_path, AUTH_USERNAME="admin", AUTH_PASSWORD="secret")
    client = module.app.test_client()
    assert client.get(path).status_code == 401
    assert client.get(path, auth=("admin", "wrong")).status_code == 401
    assert client.get(path, auth=("admin", "secret")).status_code == 200
    assert client.get(path, headers={"X-Ingress-Path": "/api/hassio_ingress/test"},
                      environ_overrides={"REMOTE_ADDR": "172.30.32.2"}).status_code == 200


def _linked_files(webapp):
    page = webapp.app.test_client().get("/")
    return page, _FrontendDocument(page.text).assets


def test_page_links_its_files_at_an_address_a_browser_can_keep(webapp):
    client = webapp.app.test_client()
    page, files = _linked_files(webapp)
    versions = {file.split("/")[1] for file in files}

    assert page.headers["Cache-Control"] == "no-cache", "the page itself names the current files"
    assert len(versions) == 1 and all(file.startswith("assets/") for file in files)
    for file in files:
        kept = client.get("/" + file).cache_control
        assert kept.max_age == 365 * 24 * 60 * 60 and kept.immutable
        assert kept.private and not kept.public, "the app may sit behind a login"
    imported = client.get(f"/assets/{versions.pop()}/js/shared/model.js")
    assert imported.status_code == 200 and imported.cache_control.immutable, "a module's own imports too"


def test_an_address_from_another_version_is_never_kept(webapp):
    client = webapp.app.test_client()

    for address in ("/assets/0123456789abcdef/js/app.js", "/static/js/app.js"):
        reply = client.get(address)
        assert reply.status_code == 200
        assert reply.cache_control.no_cache and not reply.cache_control.immutable
        assert reply.cache_control.max_age is None
    assert client.get("/assets/0123456789abcdef/js/missing.js").status_code == 404
    assert client.get("/assets/0123456789abcdef/%2e%2e/app.py").status_code == 404


def test_a_changed_file_gets_a_new_address(webapp, tmp_path):
    files = tmp_path / "static"
    shutil.copytree(webapp.app.static_folder, files)
    webapp.app.static_folder = str(files)
    webapp.pages._assets_seen = None
    client = webapp.app.test_client()
    script = files / "js" / "app.js"

    before = webapp.pages.assets_version(webapp.app.static_folder)
    assert webapp.pages.assets_version(webapp.app.static_folder) == before, "the same files keep their address"
    script.write_text(script.read_text() + "\n// edited while the app runs\n")
    after = webapp.pages.assets_version(webapp.app.static_folder)

    assert after != before
    assert f"assets/{after}/js/app.js" in client.get("/").text
    assert client.get(f"/assets/{before}/js/app.js").cache_control.no_cache, "the old address is not kept"
    assert client.get(f"/assets/{after}/js/app.js").cache_control.immutable

    script.write_text(script.read_text() + "// edited again, before any page was loaded\n")
    assert client.get(f"/assets/{after}/js/app.js").cache_control.no_cache, "nor is a file that changed since"


def test_a_restart_names_files_by_their_contents_not_their_dates(webapp, tmp_path):
    """An image rebuilt with fixed file dates must not reuse the old address for new code."""
    files = tmp_path / "static"
    shutil.copytree(webapp.app.static_folder, files)
    webapp.app.static_folder = str(files)
    webapp.pages._assets_seen = None
    script = files / "js" / "app.js"
    stat = script.stat()
    before = webapp.pages.assets_version(webapp.app.static_folder)

    text = script.read_text()
    script.write_text(text.replace("Application composition", "Application Composition", 1))
    os.utime(script, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert script.stat().st_size == stat.st_size and script.read_text() != text
    webapp.pages._assets_seen = None   # a new process

    assert webapp.pages.assets_version(webapp.app.static_folder) != before


def test_qr_scheme_defaults_to_smartlife(tmp_path, monkeypatch):
    monkeypatch.delenv("QR_SCHEME", raising=False)
    monkeypatch.setenv("HASS_OPTIONS_FILE", str(tmp_path / "missing-options.json"))

    import app

    app = importlib.reload(app)

    assert app.settings.QR_SCHEME == "smartlife"


def test_home_assistant_options_override_qr_scheme_environment(tmp_path, monkeypatch):
    options_file = tmp_path / "options.json"
    options_file.write_text('{"QR_SCHEME": "tuyaSmart"}')
    monkeypatch.setenv("HASS_OPTIONS_FILE", str(options_file))
    monkeypatch.setenv("QR_SCHEME", "smartlife")

    import app

    app = importlib.reload(app)

    assert app.settings.QR_SCHEME == "tuyaSmart"


def test_dev_server_only_listens_on_this_machine(webapp, monkeypatch):
    calls = []
    monkeypatch.setattr(webapp.app, "run", lambda **kwargs: calls.append(kwargs))
    monkeypatch.setenv("PORT", "8123")

    webapp.run_dev_server()

    assert calls == [{"host": "127.0.0.1", "port": 8123}]


def _reload_app(monkeypatch, tmp_path, **env):
    monkeypatch.setenv("SESSION_FILE", str(tmp_path / "session.json"))
    monkeypatch.setenv("HASS_OPTIONS_FILE", str(tmp_path / "missing.json"))
    monkeypatch.delenv("AUTH_USERNAME", raising=False)
    monkeypatch.delenv("AUTH_PASSWORD", raising=False)
    monkeypatch.delenv("CHECK_FOR_UPDATES", raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    import app

    return importlib.reload(app)


def test_auth_off_unless_both_username_and_password_set(tmp_path, monkeypatch):
    for env in ({}, {"AUTH_USERNAME": "admin"}, {"AUTH_PASSWORD": "secret"}):
        app = _reload_app(monkeypatch, tmp_path, **env)
        assert app.app.test_client().get("/api/state").status_code == 200, env


def test_auth_required_when_both_set(tmp_path, monkeypatch):
    app = _reload_app(monkeypatch, tmp_path, AUTH_USERNAME="admin", AUTH_PASSWORD="secret")
    client = app.app.test_client()

    unauth = client.get("/api/state")
    assert unauth.status_code == 401
    assert unauth.headers["WWW-Authenticate"].startswith("Basic")

    assert client.get("/api/state", auth=("admin", "wrong")).status_code == 401
    assert client.get("/api/state", auth=("nope", "secret")).status_code == 401

    ok = client.get("/api/state", auth=("admin", "secret"))
    assert ok.status_code == 200
    assert ok.json == {"logged_in": False}


def test_auth_skipped_for_home_assistant_ingress(tmp_path, monkeypatch):
    app = _reload_app(monkeypatch, tmp_path, AUTH_USERNAME="admin", AUTH_PASSWORD="secret")
    client = app.app.test_client()

    # Ingress requests come from Supervisor's proxy and carry X-Ingress-Path.
    ingress = client.get(
        "/api/state", headers={"X-Ingress-Path": "/api/hassio_ingress/abc123"},
        environ_overrides={"REMOTE_ADDR": "172.30.32.2"},
    )
    assert ingress.status_code == 200
    assert ingress.json == {"logged_in": False}

    # Direct-port access (no ingress header) still requires credentials.
    assert client.get("/api/state").status_code == 401
    assert client.get("/api/state", environ_overrides={"REMOTE_ADDR": "172.30.32.2"}).status_code == 401


@pytest.mark.parametrize("peer", ["127.0.0.1", "192.168.1.25", "172.30.32.3", "::1"])
def test_ingress_headers_from_direct_clients_cannot_bypass_auth(tmp_path, monkeypatch, peer):
    module = _reload_app(monkeypatch, tmp_path, AUTH_USERNAME="admin", AUTH_PASSWORD="secret")
    headers = {"X-Ingress-Path": "/api/hassio_ingress/pretend",
               "X-Forwarded-For": "172.30.32.2", "X-Real-IP": "172.30.32.2",
               "Forwarded": "for=172.30.32.2"}
    client = module.app.test_client()
    assert client.get("/api/state", headers=headers, environ_overrides={"REMOTE_ADDR": peer}).status_code == 401
    assert client.get("/api/state", headers=headers, environ_overrides={"REMOTE_ADDR": peer},
                      auth=("admin", "secret")).status_code == 200


@pytest.mark.parametrize("headers", [
    {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"},
    {"Origin": "http://attacker.example"}, {"Origin": "null"}, {"Origin": "http://[::1"},
    # The app's header never overrides the browser saying the request is cross-site.
    {"Sec-Fetch-Site": "cross-site", "X-Requested-With": "tuya-local-key"},
    {"Origin": "http://attacker.example", "X-Requested-With": "XMLHttpRequest"},
])
def test_other_websites_cannot_log_out_or_trigger_update_checks(webapp, monkeypatch, headers):
    core.save_session(webapp.settings.SESSION_FILE, {"user_code": "account"})
    monkeypatch.setattr(webapp.state.update_checker, "status", lambda *a, **kw: pytest.fail("checked for updates"))
    client = webapp.app.test_client()
    for path in ("/api/logout", "/api/updates/check"):
        response = client.post(path, headers=headers)
        assert response.status_code == 403 and response.json == {"error": "cross_site_request"}
    assert os.path.isfile(webapp.settings.SESSION_FILE)


@pytest.mark.parametrize("headers", [
    {}, {"Sec-Fetch-Site": "same-origin"}, {"Sec-Fetch-Site": "none"}, {"Origin": "http://localhost"},
])
def test_the_page_itself_and_scripts_can_still_log_out(webapp, headers):
    core.save_session(webapp.settings.SESSION_FILE, {"user_code": "account"})
    assert webapp.app.test_client().post("/api/logout", headers=headers).status_code == 200
    assert not os.path.exists(webapp.settings.SESSION_FILE)


def test_the_page_still_works_behind_a_plain_http_proxy_that_rewrites_host(webapp):
    """Over plain HTTP browsers send Origin but no Sec-Fetch-Site, and nginx's
    default proxy_pass replaces Host, so only the page's own header gets through."""
    core.save_session(webapp.settings.SESSION_FILE, {"user_code": "account"})
    client = webapp.app.test_client()
    proxied = {"headers": {"Origin": "http://tuya.lan"}, "environ_overrides": {"HTTP_HOST": "127.0.0.1:8000"}}
    assert client.post("/api/logout", **proxied).status_code == 403
    assert os.path.isfile(webapp.settings.SESSION_FILE)

    proxied["headers"]["X-Requested-With"] = "tuya-local-key"
    assert client.post("/api/logout", **proxied).status_code == 200
    assert not os.path.exists(webapp.settings.SESSION_FILE)


@pytest.mark.parametrize("method,path", [
    ("POST", "/api/login/start"), ("POST", "/api/login/poll"), ("PATCH", "/api/device-exclusions"),
    ("PATCH", "/api/table-columns"),
    ("POST", "/api/lan/scan"), ("DELETE", "/api/lan/scan"), ("POST", "/api/lan/read"),
    ("POST", "/api/support-report"), ("DELETE", "/api/history"), ("POST", "/api/history/reset"),
])
def test_cross_site_guard_covers_every_change(webapp, method, path):
    response = webapp.app.test_client().open(path, method=method, json={}, headers={"Sec-Fetch-Site": "cross-site"})
    assert response.status_code == 403


def test_cross_site_guard_leaves_reads_and_home_assistant_ingress_alone(webapp):
    client = webapp.app.test_client()
    assert client.get("/api/state", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 200
    # Through ingress, Home Assistant's session guards the request and its proxy may change Host.
    ingress = {"X-Ingress-Path": "/api/hassio_ingress/abc123", "Origin": "http://homeassistant.local:8123"}
    assert client.post("/api/logout", headers=ingress).status_code == 403
    assert client.post("/api/logout", headers=ingress,
                       environ_overrides={"REMOTE_ADDR": "172.30.32.2"}).status_code == 200


def test_auth_reads_home_assistant_options(tmp_path, monkeypatch):
    options = tmp_path / "options.json"
    options.write_text('{"AUTH_USERNAME": "ha", "AUTH_PASSWORD": "ingress-pw"}')
    app = _reload_app(monkeypatch, tmp_path, HASS_OPTIONS_FILE=str(options))
    client = app.app.test_client()

    assert client.get("/api/state").status_code == 401
    assert client.get("/api/state", auth=("ha", "ingress-pw")).status_code == 200


def test_login_start_validates_user_code(webapp):
    response = webapp.app.test_client().post("/api/login/start", json={"user_code": ""})

    assert response.status_code == 400
    assert response.json["error"] == "A user code is required."


def test_login_start_stores_pending_token_and_returns_qr(webapp, monkeypatch):
    monkeypatch.setattr(core, "mint_qr_token", lambda user_code: "demo-token")
    monkeypatch.setattr(core, "qr_png_bytes", lambda content: b"png-bytes")

    response = webapp.app.test_client().post(
        "/api/login/start", json={"user_code": "user-code"}
    )

    assert response.status_code == 200
    assert response.json["token"] == "demo-token"
    assert response.json["qr"].startswith("data:image/png;base64,")
    with webapp.state.pending_lock:
        assert webapp.state.pending["demo-token"]["user_code"] == "user-code"


def test_login_start_returns_tuya_errors(webapp, monkeypatch):
    monkeypatch.setattr(
        core,
        "mint_qr_token",
        lambda user_code: (_ for _ in ()).throw(core.LoginError("bad code")),
    )

    response = webapp.app.test_client().post(
        "/api/login/start", json={"user_code": "bad-user"}
    )

    assert response.status_code == 400
    assert response.json == {"error": "bad code"}

    monkeypatch.setattr(
        core,
        "mint_qr_token",
        lambda user_code: (_ for _ in ()).throw(RuntimeError("offline")),
    )

    response = webapp.app.test_client().post(
        "/api/login/start", json={"user_code": "user-code"}
    )

    assert response.status_code == 502
    assert response.json == {"error": "Could not reach Tuya: offline"}


def test_login_poll_uses_post_body_not_query_string(webapp):
    client = webapp.app.test_client()

    assert client.get("/api/login/poll?token=demo-token").status_code == 405
    assert client.post("/api/login/poll", json={"token": "demo-token"}).status_code == 404


def test_login_poll_expires_old_pending_token(webapp):
    with webapp.state.pending_lock:
        webapp.state.pending["old-token"] = {
            "user_code": "user-code",
            "created_at": time.time() - webapp.settings.PENDING_LOGIN_TTL_SECONDS - 1,
        }

    response = webapp.app.test_client().post(
        "/api/login/poll", json={"token": "old-token"}
    )

    assert response.status_code == 404
    with webapp.state.pending_lock:
        assert "old-token" not in webapp.state.pending


def test_login_poll_returns_pending_for_unconfirmed_login(webapp, monkeypatch):
    monkeypatch.setattr(core, "poll_login", lambda token, user_code: None)
    with webapp.state.pending_lock:
        webapp.state.pending["demo-token"] = {
            "user_code": "user-code",
            "created_at": time.time(),
        }

    response = webapp.app.test_client().post(
        "/api/login/poll", json={"token": "demo-token"}
    )

    assert response.status_code == 200
    assert response.json == {"status": "pending"}


def test_login_poll_saves_confirmed_session(webapp, monkeypatch):
    session = {
        "user_code": "user-code",
        "terminal_id": "terminal",
        "endpoint": "endpoint",
        "token_info": {"access_token": "token"},
    }
    monkeypatch.setattr(core, "poll_login", lambda token, user_code: session)

    with webapp.state.pending_lock:
        webapp.state.pending["demo-token"] = {
            "user_code": "user-code",
            "created_at": time.time(),
        }

    response = webapp.app.test_client().post(
        "/api/login/poll", json={"token": "demo-token"}
    )

    assert response.status_code == 200
    assert response.json == {"status": "confirmed"}
    assert core.load_session(os.environ["SESSION_FILE"]) == session
    with webapp.state.pending_lock:
        assert "demo-token" not in webapp.state.pending


def test_login_poll_returns_json_when_session_save_fails(webapp, monkeypatch):
    session = {
        "user_code": "user-code",
        "terminal_id": "terminal",
        "endpoint": "endpoint",
        "token_info": {"access_token": "token"},
    }
    monkeypatch.setattr(core, "poll_login", lambda token, user_code: session)

    def fail_save(path, data):
        raise PermissionError("cannot write session")

    monkeypatch.setattr(core, "save_session", fail_save)
    with webapp.state.pending_lock:
        webapp.state.pending["demo-token"] = {
            "user_code": "user-code",
            "created_at": time.time(),
        }

    response = webapp.app.test_client().post(
        "/api/login/poll", json={"token": "demo-token"}
    )

    assert response.status_code == 500
    assert response.content_type == "application/json"
    assert response.json["error"].startswith("session_save_failed:")


def test_devices_requires_session(webapp):
    response = webapp.app.test_client().get("/api/devices?refresh=1")

    assert response.status_code == 401
    assert response.json == {"error": "not_logged_in"}


def test_devices_returns_fetch_failed_for_transient_error(webapp, monkeypatch):
    core.save_session(os.environ["SESSION_FILE"], {"token_info": {}})

    def fail_devices_from_session(session, session_file):
        raise RuntimeError("offline")

    monkeypatch.setattr(core, "devices_from_session", fail_devices_from_session)

    response = webapp.app.test_client().get("/api/devices")

    assert response.status_code == 502
    assert response.json == {"error": "fetch_failed"}


@pytest.mark.parametrize(
    ("code", "message"),
    [
        ("1002", "access_token is null"),
        ("1010", "token is expired"),
        ("1011", "token invalid"),
        ("1012", "token status is invalid"),
        ("1400", "token invalid"),
        ("2029", "session status is invalid"),
        ("-9999999", "sign invalid"),
    ],
)
def test_session_invalid_error_classifier_recognizes_relogin_errors(webapp, code, message):
    error = SimpleNamespace(error_code=code, error_message=message)

    assert common.is_session_invalid_error(error) is True


@pytest.mark.parametrize(
    ("code", "message"),
    [
        ("500", "system error, please contact the admin"),
        ("1004", "sign invalid"),
        ("1013", "request time is invalid"),
        ("1106", "permission deny"),
        ("1110", "concurrent request over limit"),
        ("1199", "your requests are too frequent"),
        ("2001", "device is offline"),
        ("2010", "device not exist"),
    ],
)
def test_session_invalid_error_classifier_ignores_retry_or_config_errors(webapp, code, message):
    error = SimpleNamespace(error_code=code, error_message=message)

    assert common.is_session_invalid_error(error) is False


class TokenExpiredError(Exception):
    error_code = "-9999999"
    error_message = "sign invalid"


def test_devices_returns_session_invalid_when_there_is_no_snapshot(webapp, monkeypatch):
    core.save_session(os.environ["SESSION_FILE"], {"token_info": {}})

    def fail_devices_from_session(session, session_file):
        raise TokenExpiredError()

    monkeypatch.setattr(core, "devices_from_session", fail_devices_from_session)

    response = webapp.app.test_client().get("/api/devices?refresh=1")

    assert response.status_code == 401
    assert response.json == {"error": "session_invalid"}
    assert webapp.state.devices_cache is None


def test_expired_session_still_serves_the_snapshot(webapp, monkeypatch):
    """Local keys outlive the login, so an expired session shows the saved list."""
    core.save_session(os.environ["SESSION_FILE"], {"token_info": {}})
    with webapp.state.devices_cache_lock:
        webapp.state.devices_cache = {
            "body": {"devices": [{"name": "Old Device"}]},
            "cached_at": time.time(),
            "session_key": common.session_cache_key({"token_info": {}}),
        }

    def fail_devices_from_session(session, session_file):
        raise TokenExpiredError()

    monkeypatch.setattr(core, "devices_from_session", fail_devices_from_session)

    response = webapp.app.test_client().get("/api/devices?refresh=1")

    assert response.status_code == 200
    assert response.json["devices"] == [{"name": "Old Device"}]
    assert response.json["stale"] is True
    assert response.json["stale_reason"] == "session_invalid"
    assert response.json["refresh_failed"] is True
    assert webapp.state.devices_cache is not None, "the saved keys are still good"


def test_devices_response_keeps_field_order(webapp, monkeypatch):
    core.save_session(os.environ["SESSION_FILE"], {"token_info": {}})
    monkeypatch.setattr(
        core,
        "devices_from_session",
        lambda session, session_file: [SimpleNamespace(
            name="Kitchen Plug", id="device-1", local_key="key", online=True,
            update_time=1_752_000_000, status={"switch_1": True},
        )],
    )

    response = webapp.app.test_client().get("/api/devices")

    # jsonify sorts keys by default; the UI and CSV export rely on web_dict()'s order.
    assert list(response.json["devices"][0]) == [
        "name", "id", "local_key", "online", "update_time", "status", "epochs",
    ]


def test_devices_ignores_cache_for_different_session(webapp, monkeypatch):
    core.save_session(os.environ["SESSION_FILE"], {"token_info": {}})
    with webapp.state.devices_cache_lock:
        webapp.state.devices_cache = {
            "body": {"devices": [{"name": "Old Device"}]},
            "cached_at": time.time(),
            "session_key": ("different-session",),
        }
    monkeypatch.setattr(
        core,
        "devices_from_session",
        lambda session, session_file: [SimpleNamespace(name="Fresh Device")],
    )
    monkeypatch.setattr(core, "web_dict", lambda device: {"name": device.name})

    response = webapp.app.test_client().get("/api/devices")

    assert response.status_code == 200
    assert response.json["devices"] == [{"name": "Fresh Device"}]


def test_devices_fetch_runs_outside_cache_lock(webapp, monkeypatch):
    core.save_session(os.environ["SESSION_FILE"], {"token_info": {}})

    def fake_devices_from_session(session, session_file):
        assert webapp.state.devices_cache_lock.acquire(blocking=False)
        webapp.state.devices_cache_lock.release()
        return [SimpleNamespace(name="Fresh Device")]

    monkeypatch.setattr(core, "devices_from_session", fake_devices_from_session)
    monkeypatch.setattr(core, "web_dict", lambda device: {"name": device.name})

    response = webapp.app.test_client().get("/api/devices")

    assert response.status_code == 200


def test_concurrent_device_fetches_are_single_flighted(webapp, monkeypatch):
    core.save_session(os.environ["SESSION_FILE"], {"token_info": {}})
    calls = []
    in_fetch = threading.Event()
    release = threading.Event()

    def blocking_fetch(session, session_file):
        calls.append(session_file)
        in_fetch.set()
        release.wait(2)
        return [SimpleNamespace(name="Fresh Device")]

    monkeypatch.setattr(core, "devices_from_session", blocking_fetch)
    monkeypatch.setattr(core, "web_dict", lambda device: {"name": device.name})

    results = {}

    def call(key):
        resp = webapp.app.test_client().get("/api/devices?refresh=1")
        results[key] = (resp.status_code, resp.get_json())

    first = threading.Thread(target=call, args=("first",))
    first.start()
    assert in_fetch.wait(2)
    second = threading.Thread(target=call, args=("second",))
    second.start()
    time.sleep(0.1)
    release.set()
    first.join(2)
    second.join(2)

    assert len(calls) == 1
    assert results["first"][0] == 200
    assert results["second"][0] == 200
    assert results["first"][1]["devices"] == [{"name": "Fresh Device"}]
    assert results["second"][1]["devices"] == [{"name": "Fresh Device"}]


def test_devices_response_is_cached_until_refresh(webapp, monkeypatch):
    core.save_session(os.environ["SESSION_FILE"], {"token_info": {}})
    calls = []

    def fake_devices_from_session(session, session_file):
        calls.append(session_file)
        return [SimpleNamespace(name=f"Device {len(calls)}")]

    monkeypatch.setattr(core, "devices_from_session", fake_devices_from_session)
    monkeypatch.setattr(core, "web_dict", lambda device: {"name": device.name})
    client = webapp.app.test_client()

    first = client.get("/api/devices")
    second = client.get("/api/devices")
    refreshed = client.get("/api/devices?refresh=1")

    assert first.status_code == 200
    assert second.status_code == 200
    assert refreshed.status_code == 200
    assert first.json["devices"] == [{"name": "Device 1"}]
    assert second.json["devices"] == [{"name": "Device 1"}]
    assert refreshed.json["devices"] == [{"name": "Device 2"}]
    assert len(calls) == 2


def test_devices_refresh_failure_returns_stale_cache(webapp, monkeypatch):
    session = {"token_info": {}}
    core.save_session(os.environ["SESSION_FILE"], session)
    cached_body = {
        "devices": [{"name": "Cached Device"}],
        "cached_at": 1_000.0,
        "cache_expires_at": 1_000.0 + webapp.settings.DEVICE_CACHE_TTL_SECONDS,
    }
    with webapp.state.devices_cache_lock:
        webapp.state.devices_cache = {
            "body": cached_body,
            "cached_at": 1_000.0,
            "session_key": common.session_cache_key(session),
        }

    def fail_devices_from_session(session, session_file):
        raise RuntimeError("offline")

    monkeypatch.setattr(core, "devices_from_session", fail_devices_from_session)

    response = webapp.app.test_client().get("/api/devices?refresh=1")

    assert response.status_code == 200
    assert response.json == {
        **cached_body, "stale": True, "stale_reason": "fetch_failed", "refresh_failed": True,
    }
    assert webapp.state.devices_cache["body"] == cached_body


def test_devices_uses_fetch_completion_time_for_cache(webapp, monkeypatch):
    core.save_session(os.environ["SESSION_FILE"], {"token_info": {}})
    # Request start, then fetch completion; anything after (the cache write
    # stamps its own token) keeps the last reading.
    times = [1_000.0, 1_005.0]
    monkeypatch.setattr(time, "time", lambda: times.pop(0) if len(times) > 1 else times[0])
    monkeypatch.setattr(
        core,
        "devices_from_session",
        lambda session, session_file: [SimpleNamespace(name="Fresh Device")],
    )
    monkeypatch.setattr(core, "web_dict", lambda device: {"name": device.name})

    response = webapp.app.test_client().get("/api/devices")

    assert response.status_code == 200
    assert response.json["cached_at"] == 1_005.0


def test_devices_cache_expires_after_ttl(webapp, monkeypatch):
    core.save_session(os.environ["SESSION_FILE"], {"token_info": {}})
    current_time = [1_000.0]
    calls = []

    def fake_devices_from_session(session, session_file):
        calls.append(session_file)
        return [SimpleNamespace(name=f"Device {len(calls)}")]

    monkeypatch.setattr(time, "time", lambda: current_time[0])
    monkeypatch.setattr(core, "devices_from_session", fake_devices_from_session)
    monkeypatch.setattr(core, "web_dict", lambda device: {"name": device.name})
    client = webapp.app.test_client()

    first = client.get("/api/devices")
    current_time[0] += webapp.settings.DEVICE_CACHE_TTL_SECONDS - 1
    cached = client.get("/api/devices")
    current_time[0] += 2
    expired = client.get("/api/devices")

    assert first.json["devices"] == [{"name": "Device 1"}]
    assert cached.json["devices"] == [{"name": "Device 1"}]
    assert expired.json["devices"] == [{"name": "Device 2"}]
    assert len(calls) == 2


def test_logout_clears_session_and_pending_logins(webapp):
    core.save_session(os.environ["SESSION_FILE"], {"token_info": {}})
    with webapp.state.pending_lock:
        webapp.state.pending["demo-token"] = {
            "user_code": "user-code",
            "created_at": time.time(),
        }
    with webapp.state.devices_cache_lock:
        webapp.state.devices_cache = {
            "body": {"devices": []},
            "cached_at": time.time(),
            "session_key": ("demo",),
        }

    response = webapp.app.test_client().post("/api/logout")

    assert response.status_code == 200
    assert response.json == {"ok": True, "revoked": True}
    assert not os.path.exists(os.environ["SESSION_FILE"])
    assert webapp.state.pending == {}
    assert webapp.state.devices_cache is None


def test_logout_ok_when_session_file_is_missing(webapp, monkeypatch):
    monkeypatch.setattr(core, "revoke_session", lambda session: pytest.fail("no login to end"))

    response = webapp.app.test_client().post("/api/logout")

    assert response.status_code == 200
    assert response.json == {"ok": True}


def test_logout_asks_tuya_to_end_the_login_once_it_is_gone_here(webapp, monkeypatch):
    saved = {"user_code": "account", "terminal_id": "terminal", "token_info": {"access_token": "live"}}
    core.save_session(webapp.settings.SESSION_FILE, saved)
    seen = []

    def revoke(session):
        # The local logout is finished, and no lock waits on the cloud request.
        seen.append((session, os.path.exists(webapp.settings.SESSION_FILE),
                     webapp.state.account_lock.locked(), webapp.state.devices_fetch_lock.locked()))
        return True

    monkeypatch.setattr(core, "revoke_session", revoke)

    response = webapp.app.test_client().post("/api/logout")

    assert response.status_code == 200 and response.json == {"ok": True, "revoked": True}
    assert seen == [(saved, False, False, False)]


def _tuya_answers(outcome):
    def revoke(session):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome
    return revoke


@pytest.mark.parametrize("outcome,revoked", [
    (True, True),                                  # Tuya ended it, or it had already expired there
    (False, False),                                # Tuya answered without confirming
    (ConnectionError("ConnectTimeout"), False),    # Tuya could not be reached
    # revoke_session tells an expired login apart itself. Whatever it raises is unconfirmed.
    (TokenExpiredError(), False),
])
def test_logout_reports_whether_the_login_still_works_at_tuya(webapp, monkeypatch, outcome, revoked):
    core.save_session(webapp.settings.SESSION_FILE, {"user_code": "account"})
    monkeypatch.setattr(core, "revoke_session", _tuya_answers(outcome))

    response = webapp.app.test_client().post("/api/logout")

    assert response.status_code == 200 and response.json == {"ok": True, "revoked": revoked}
    assert not os.path.exists(webapp.settings.SESSION_FILE), "an unreachable Tuya must not block the local logout"


@pytest.mark.parametrize("reply,revoked", [
    ({"success": False}, False),
    ({"success": "false"}, False),
    ({"success": False, "code": 1010, "msg": "token is expired"}, True),
], ids=["missing-error-fields", "invalid-success-type", "expired-at-tuya"])
def test_logout_interprets_the_real_sdks_reply(webapp, monkeypatch, reply, revoked):
    import requests

    core.save_session(webapp.settings.SESSION_FILE, {
        "client_id": "demo", "user_code": "account", "terminal_id": "terminal", "endpoint": "https://example.test",
        "token_info": {"t": int(time.time() * 1000), "expire_time": 3600,
                       "access_token": "demo-access", "refresh_token": "demo-refresh"},
    })
    send = Mock(return_value=SimpleNamespace(ok=True, json=lambda: reply))
    monkeypatch.setattr(requests.Session, "request", send)
    monkeypatch.setattr(core, "revoke_session", revoke_tuya_session)

    response = webapp.app.test_client().post("/api/logout")

    send.assert_called_once()
    assert response.status_code == 200 and response.json == {"ok": True, "revoked": revoked}
    assert not os.path.exists(webapp.settings.SESSION_FILE)


def test_logout_never_logs_what_the_failed_request_said(webapp, monkeypatch, caplog):
    core.save_session(webapp.settings.SESSION_FILE, {"user_code": "account"})
    monkeypatch.setattr(core, "revoke_session", _tuya_answers(
        RuntimeError("Max retries exceeded with url: /v1.0/m/token/refresh-token-value")))

    with caplog.at_level("WARNING"):
        assert webapp.app.test_client().post("/api/logout").json == {"ok": True, "revoked": False}

    assert "RuntimeError" in caplog.text and "refresh-token-value" not in caplog.text


def test_logout_keeps_a_history_problem_and_the_tuya_answer_apart(webapp, monkeypatch):
    core.save_session(webapp.settings.SESSION_FILE, {"user_code": "account"})
    monkeypatch.setattr(webapp.history, "purge_history", lambda: "history_delete_failed")

    response = webapp.app.test_client().post("/api/logout")

    assert response.status_code == 207
    assert response.json == {"ok": True, "revoked": True, "history_error": "history_delete_failed"}


# --------------------------------------------------------------------------- #
# The device list on disk (see device_cache)
# --------------------------------------------------------------------------- #
def _serve_devices(webapp, monkeypatch, calls, name="Kitchen Plug", key="s3cret-key"):
    """Log the fixture in and count how often the list is fetched from Tuya."""
    core.save_session(os.environ["SESSION_FILE"], {"token_info": {}})

    def fake_devices_from_session(session, session_file):
        calls.append(session_file)
        return [SimpleNamespace(name=name, local_key=key)]

    monkeypatch.setattr(core, "devices_from_session", fake_devices_from_session)
    monkeypatch.setattr(
        core, "web_dict", lambda d: {"name": d.name, "local_key": d.local_key}
    )


def _restart(webapp):
    """Reload the module, so only what reached disk survives."""
    restarted = importlib.reload(webapp)
    restarted.app.config.update(TESTING=True)
    return restarted


def test_devices_survive_a_restart(webapp, monkeypatch):
    calls = []
    _serve_devices(webapp, monkeypatch, calls)
    first = webapp.app.test_client().get("/api/devices")

    second = _restart(webapp).app.test_client().get("/api/devices")

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json == first.json
    assert len(calls) == 1, "the stored list should serve the restart"


def test_a_list_stored_by_an_older_version_loses_the_sdk_only_fields(webapp, monkeypatch):
    calls = []
    _serve_devices(webapp, monkeypatch, calls)
    # 4.2 and earlier stored the SDK's own set_up flag as if Tuya had reported it.
    monkeypatch.setattr(core, "web_dict", lambda d: {"name": d.name, "set_up": False, "sub": False})
    assert webapp.app.test_client().get("/api/devices").json["devices"][0]["set_up"] is False

    response = _restart(webapp).app.test_client().get("/api/devices")

    assert response.json["devices"] == [{"name": "Kitchen Plug", "sub": False}]
    assert len(calls) == 1, "the stored list is cleaned up, not refetched"


def test_stored_devices_are_encrypted_at_rest(webapp, monkeypatch):
    _serve_devices(webapp, monkeypatch, [])
    webapp.app.test_client().get("/api/devices")

    blob = Path(webapp.settings.DEVICE_CACHE_FILE).read_bytes()

    assert b"s3cret-key" not in blob
    assert b"Kitchen Plug" not in blob


def test_stored_devices_are_ignored_after_switching_accounts(webapp, monkeypatch):
    calls = []
    _serve_devices(webapp, monkeypatch, calls)
    webapp.app.test_client().get("/api/devices")
    assert os.path.exists(webapp.settings.DEVICE_CACHE_FILE)

    core.save_session(
        os.environ["SESSION_FILE"], {"user_code": "somebody-else", "token_info": {}}
    )
    response = _restart(webapp).app.test_client().get("/api/devices")

    assert response.status_code == 200
    assert len(calls) == 2, "another account's list must not be served"


def test_unreadable_stored_devices_fall_back_to_a_fetch(webapp, monkeypatch):
    calls = []
    _serve_devices(webapp, monkeypatch, calls)
    webapp.app.test_client().get("/api/devices")
    assert os.path.exists(webapp.settings.DEVICE_CACHE_FILE)
    Path(webapp.settings.DEVICE_CACHE_FILE).write_bytes(b"not a fernet token")

    response = _restart(webapp).app.test_client().get("/api/devices")

    assert response.status_code == 200
    assert response.json["devices"] == [{"name": "Kitchen Plug", "local_key": "s3cret-key"}]
    assert len(calls) == 2


def test_stored_devices_expire_after_24_hours(webapp, monkeypatch):
    calls = []
    now = [1_000.0]
    monkeypatch.setattr(time, "time", lambda: now[0])
    _serve_devices(webapp, monkeypatch, calls)
    webapp.app.test_client().get("/api/devices")
    assert os.path.exists(webapp.settings.DEVICE_CACHE_FILE)

    now[0] += webapp.settings.DEVICE_CACHE_TTL_SECONDS + 1
    restarted = _restart(webapp)
    monkeypatch.setattr(time, "time", lambda: now[0])
    response = restarted.app.test_client().get("/api/devices")

    assert response.status_code == 200
    assert len(calls) == 2, "a stored list past its TTL must be refetched"


def test_logout_removes_the_stored_devices_and_their_key(webapp, monkeypatch):
    _serve_devices(webapp, monkeypatch, [])
    webapp.app.test_client().get("/api/devices")
    assert os.path.exists(webapp.settings.DEVICE_CACHE_FILE)

    response = webapp.app.test_client().post("/api/logout")

    assert response.status_code == 200
    assert not os.path.exists(webapp.settings.DEVICE_CACHE_FILE)
    assert not os.path.exists(webapp.settings.DEVICE_CACHE_KEY_FILE)


def test_confirmed_login_removes_the_previous_stored_devices(webapp, monkeypatch):
    _serve_devices(webapp, monkeypatch, [])
    webapp.app.test_client().get("/api/devices")
    assert os.path.exists(webapp.settings.DEVICE_CACHE_FILE)

    monkeypatch.setattr(
        core, "poll_login",
        lambda token, user_code: {"user_code": user_code, "token_info": {}},
    )
    with webapp.state.pending_lock:
        webapp.state.pending["demo-token"] = {
            "user_code": "user-code",
            "created_at": time.time(),
        }

    response = webapp.app.test_client().post(
        "/api/login/poll", json={"token": "demo-token"}
    )

    assert response.json == {"status": "confirmed"}
    assert not os.path.exists(webapp.settings.DEVICE_CACHE_FILE)
    assert not os.path.exists(webapp.settings.DEVICE_CACHE_KEY_FILE)


def test_device_cache_off_keeps_the_list_in_memory_only(tmp_path, monkeypatch):
    monkeypatch.setenv("SESSION_FILE", str(tmp_path / "session.json"))
    monkeypatch.setenv("HASS_OPTIONS_FILE", str(tmp_path / "missing-options.json"))
    monkeypatch.setenv("DEVICE_CACHE", "off")
    import app

    app = importlib.reload(app)
    app.app.config.update(TESTING=True)
    calls = []
    _serve_devices(app, monkeypatch, calls)

    client = app.app.test_client()
    first = client.get("/api/devices")
    second = client.get("/api/devices")

    assert first.status_code == 200
    assert second.json == first.json
    assert len(calls) == 1, "the in-memory cache still applies"
    assert not os.path.exists(app.settings.DEVICE_CACHE_FILE)
    assert not os.path.exists(app.settings.DEVICE_CACHE_KEY_FILE)


def test_turning_the_device_cache_off_removes_an_existing_one(webapp, monkeypatch, tmp_path):
    _serve_devices(webapp, monkeypatch, [])
    webapp.app.test_client().get("/api/devices")
    assert os.path.exists(webapp.settings.DEVICE_CACHE_FILE)

    monkeypatch.setenv("DEVICE_CACHE", "off")
    restarted = _restart(webapp)
    _serve_devices(restarted, monkeypatch, [])
    response = restarted.app.test_client().get("/api/devices")

    assert response.status_code == 200
    assert not os.path.exists(restarted.settings.DEVICE_CACHE_FILE)
    assert not os.path.exists(restarted.settings.DEVICE_CACHE_KEY_FILE)


def test_device_cache_paths_default_beside_the_session(webapp, tmp_path):
    assert webapp.settings.DEVICE_CACHE_FILE == str(tmp_path / "devices.cache")
    assert webapp.settings.DEVICE_CACHE_KEY_FILE == str(tmp_path / "cache.key")


def test_session_cache_key_does_not_leak_the_user_code(webapp):
    key = common.session_cache_key({"user_code": "abcdef123456", "token_info": {}})

    assert "abcdef123456" not in key
    assert key != common.session_cache_key({"user_code": "other", "token_info": {}})


# --------------------------------------------------------------------------- #
# Change detection and the offline snapshot
# --------------------------------------------------------------------------- #
def _serve_changing_devices(webapp, monkeypatch, rounds):
    """Return a different device list on each fetch, from `rounds`."""
    core.save_session(os.environ["SESSION_FILE"], {"token_info": {}})
    remaining = list(rounds)

    def fake_devices_from_session(session, session_file):
        return [SimpleNamespace(**d) for d in remaining.pop(0)]

    monkeypatch.setattr(core, "devices_from_session", fake_devices_from_session)
    monkeypatch.setattr(
        core, "web_dict",
        lambda d: {"name": d.name, "id": d.id, "local_key": d.local_key},
    )


def test_first_fetch_reports_no_changes(webapp, monkeypatch):
    _serve_changing_devices(webapp, monkeypatch, [
        [{"id": "a", "name": "Plug", "local_key": "k1"}],
    ])

    response = webapp.app.test_client().get("/api/devices")

    assert response.status_code == 200
    assert "changes" not in response.json, "nothing to compare a first list against"


def test_refresh_reports_a_rotated_local_key(webapp, monkeypatch):
    _serve_changing_devices(webapp, monkeypatch, [
        [{"id": "a", "name": "Kitchen Plug", "local_key": "k1"}],
        [{"id": "a", "name": "Kitchen Plug", "local_key": "ROTATED"}],
    ])
    client = webapp.app.test_client()
    client.get("/api/devices")

    response = client.get("/api/devices?refresh=1")

    assert response.json["changes"]["key_changed"] == [
        {"id": "a", "name": "Kitchen Plug"}
    ]
    assert "ROTATED" not in json.dumps(response.json["changes"])


def test_refresh_reports_added_removed_and_renamed(webapp, monkeypatch):
    _serve_changing_devices(webapp, monkeypatch, [
        [{"id": "a", "name": "Lamp", "local_key": "k1"},
         {"id": "b", "name": "Gone", "local_key": "k2"}],
        [{"id": "a", "name": "Bedroom Lamp", "local_key": "k1"},
         {"id": "c", "name": "New Sensor", "local_key": "k3"}],
    ])
    client = webapp.app.test_client()
    client.get("/api/devices")

    changes = client.get("/api/devices?refresh=1").json["changes"]

    assert changes["added"] == [{"id": "c", "name": "New Sensor"}]
    assert changes["removed"] == [{"id": "b", "name": "Gone"}]
    assert changes["renamed"] == [{"id": "a", "name": "Bedroom Lamp", "was": "Lamp"}]
    assert changes["key_changed"] == []


def test_an_unchanged_refresh_reports_nothing(webapp, monkeypatch):
    same = [{"id": "a", "name": "Plug", "local_key": "k1"}]
    _serve_changing_devices(webapp, monkeypatch, [same, list(same)])
    client = webapp.app.test_client()
    client.get("/api/devices")

    assert "changes" not in client.get("/api/devices?refresh=1").json


def test_changes_are_compared_against_the_stored_list_across_a_restart(webapp, monkeypatch):
    _serve_changing_devices(webapp, monkeypatch, [
        [{"id": "a", "name": "Kitchen Plug", "local_key": "k1"}],
        [{"id": "a", "name": "Kitchen Plug", "local_key": "ROTATED"}],
    ])
    webapp.app.test_client().get("/api/devices")

    restarted = _restart(webapp)
    response = restarted.app.test_client().get("/api/devices?refresh=1")

    assert response.json["changes"]["key_changed"] == [
        {"id": "a", "name": "Kitchen Plug"}
    ]


def test_changes_survive_a_reload_of_the_page(webapp, monkeypatch):
    """The notice outlives the response that discovered it, until the next refresh."""
    _serve_changing_devices(webapp, monkeypatch, [
        [{"id": "a", "name": "Kitchen Plug", "local_key": "k1"}],
        [{"id": "a", "name": "Kitchen Plug", "local_key": "ROTATED"}],
    ])
    client = webapp.app.test_client()
    client.get("/api/devices")
    client.get("/api/devices?refresh=1")

    assert client.get("/api/devices").json["changes"]["key_changed"]


def test_switching_accounts_does_not_report_every_device_as_added(webapp, monkeypatch):
    _serve_changing_devices(webapp, monkeypatch, [
        [{"id": "a", "name": "Plug", "local_key": "k1"}],
        [{"id": "z", "name": "Other Account Plug", "local_key": "k9"}],
    ])
    webapp.app.test_client().get("/api/devices")

    core.save_session(
        os.environ["SESSION_FILE"], {"user_code": "somebody-else", "token_info": {}}
    )
    response = _restart(webapp).app.test_client().get("/api/devices")

    assert response.status_code == 200
    assert "changes" not in response.json


def test_an_unreachable_tuya_serves_the_snapshot_instead_of_a_502(webapp, monkeypatch):
    calls = []
    _serve_devices(webapp, monkeypatch, calls)
    first = webapp.app.test_client().get("/api/devices")

    restarted = _restart(webapp)
    monkeypatch.setattr(
        core, "devices_from_session",
        lambda session, path: (_ for _ in ()).throw(RuntimeError("offline")),
    )
    response = restarted.app.test_client().get("/api/devices?refresh=1")

    assert response.status_code == 200
    assert response.json["devices"] == first.json["devices"]
    assert response.json["stale"] is True
    assert response.json["stale_reason"] == "fetch_failed"


def test_an_expired_snapshot_is_still_served_when_tuya_is_unreachable(webapp, monkeypatch):
    """Past the TTL and offline: a stale list beats no list at all."""
    now = [1_000.0]
    monkeypatch.setattr(time, "time", lambda: now[0])
    _serve_devices(webapp, monkeypatch, [])
    first = webapp.app.test_client().get("/api/devices")

    now[0] += webapp.settings.DEVICE_CACHE_TTL_SECONDS + 1
    restarted = _restart(webapp)
    monkeypatch.setattr(time, "time", lambda: now[0])
    monkeypatch.setattr(
        core, "devices_from_session",
        lambda session, path: (_ for _ in ()).throw(RuntimeError("offline")),
    )
    response = restarted.app.test_client().get("/api/devices")  # no refresh flag

    assert response.status_code == 200
    assert response.json["devices"] == first.json["devices"]
    assert response.json["stale"] is True
    assert "refresh_failed" not in response.json, "the user didn't ask for a refresh"


def test_a_fetch_failure_without_a_snapshot_still_fails(webapp, monkeypatch):
    core.save_session(os.environ["SESSION_FILE"], {"token_info": {}})
    monkeypatch.setattr(
        core, "devices_from_session",
        lambda session, path: (_ for _ in ()).throw(RuntimeError("offline")),
    )

    response = webapp.app.test_client().get("/api/devices")

    assert response.status_code == 502
    assert response.json == {"error": "fetch_failed"}


def test_a_served_snapshot_is_never_written_back_as_fresh(webapp, monkeypatch):
    _serve_devices(webapp, monkeypatch, [])
    webapp.app.test_client().get("/api/devices")

    restarted = _restart(webapp)
    monkeypatch.setattr(
        core, "devices_from_session",
        lambda session, path: (_ for _ in ()).throw(RuntimeError("offline")),
    )
    restarted.app.test_client().get("/api/devices?refresh=1")

    stored = device_cache.load(
        restarted.settings.DEVICE_CACHE_FILE, restarted.settings.DEVICE_CACHE_KEY_FILE
    )
    assert "stale" not in stored["body"]
    assert "refresh_failed" not in stored["body"]


# --------------------------------------------------------------------------- #
# LAN scan (see lan_scan)
# --------------------------------------------------------------------------- #
LAN_DEVICES = [
    {"id": "plug", "name": "Kitchen Plug", "local_key": "plug-key-0123456"},
    {"id": "lamp", "name": "Lamp", "local_key": "lamp-key-0123456"},
    {"id": "sensor", "name": "Door Sensor", "local_key": "gw-key-012345678",
     "sub": True, "gateway_id": "plug"},
]


def _ok(ip, version="3.3", device22=False, checked_at=1.0):
    return {"status": "ok", "ip": ip, "version": version, "device22": device22,
            "checked_at": checked_at}


def _lan_logged_in(webapp, monkeypatch, devices=None, user_code=None):
    """Log in with a loaded device list, ready to scan."""
    session = {"token_info": {}}
    if user_code:
        session["user_code"] = user_code
    core.save_session(os.environ["SESSION_FILE"], session)
    listed = [dict(d) for d in (devices or LAN_DEVICES)]
    monkeypatch.setattr(core, "devices_from_session", lambda s, p: listed)
    monkeypatch.setattr(core, "web_dict", lambda d: dict(d))
    client = webapp.app.test_client()
    assert client.get("/api/devices").status_code == 200
    return client


def _values_ready(webapp, monkeypatch, devices=None):
    client = _lan_logged_in(webapp, monkeypatch, devices=devices)
    session = dict(PREFERENCE_SESSION)
    core.save_session(webapp.settings.SESSION_FILE, session)
    assert client.get("/api/devices?refresh=1").status_code == 200
    with webapp.state.lan_lock:
        caches.save_lan(common.session_cache_key(session), {
            **caches.empty_lan_body(), "results": {"plug": _ok("10.0.0.3")},
        })
    return client


def test_support_report_requires_login_a_saved_list_and_a_known_device(webapp, monkeypatch):
    client = webapp.app.test_client()
    assert client.post("/api/support-report", json={"device_id": "plug"}).status_code == 401
    core.save_session(webapp.settings.SESSION_FILE, dict(PREFERENCE_SESSION))
    assert client.post("/api/support-report", json={"device_id": "plug"}).status_code == 409
    client = _values_ready(webapp, monkeypatch)
    assert client.post("/api/support-report", json={"device_id": "unknown"}).status_code == 404
    assert client.post("/api/support-report", json=[]).status_code == 400
    assert client.post("/api/support-report", json={"device_id": []}).status_code == 400
    assert client.post("/api/support-report", json={"device_id": "x" * 5000}).status_code == 413


def test_support_report_uses_only_cached_state_and_never_writes_or_starts_network_activity(webapp, monkeypatch):
    client = _values_ready(webapp, monkeypatch)
    before = {path: Path(path).read_bytes() for path in
              (webapp.settings.SESSION_FILE, webapp.settings.DEVICE_CACHE_FILE, webapp.settings.LAN_CACHE_FILE)}
    for module, attribute in ((core, "devices_from_session"), (lan_scan, "scan"), (device_values, "read")):
        monkeypatch.setattr(module, attribute, lambda *a, **kw: pytest.fail("report started network activity"))
    response = client.post("/api/support-report", json={"device_id": "plug", "account_id": client.get("/api/lan").json["account_id"]})
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    report = response.json["report"]
    assert report["schema_version"] == 1
    assert report["device"]["connection"]["protocol_version"] == "3.3"
    assert report["device"]["connection"]["key_verified"] is False, "legacy evidence is not verification"
    assert "account_id" not in report
    assert not any(value in json.dumps(report) for value in ("plug-key-0123456", "Kitchen Plug", "10.0.0.3", "secret"))
    assert all(Path(path).read_bytes() == data for path, data in before.items())
    assert webapp.state.lan_job is None


def test_support_report_rejects_a_stale_accounts_request(webapp, monkeypatch):
    client = _values_ready(webapp, monkeypatch)
    response = client.post("/api/support-report", json={"device_id": "plug", "account_id": "another-account"})
    assert response.status_code == 409 and response.json == {"error": "account_changed"}


def test_support_report_discards_a_report_if_the_account_changes_during_generation(webapp, monkeypatch):
    client = _values_ready(webapp, monkeypatch)
    build = support_report.build

    def switch(*args, **kwargs):
        result = build(*args, **kwargs)
        core.save_session(webapp.settings.SESSION_FILE, dict(PREFERENCE_SESSION, user_code="another-account"))
        return result

    monkeypatch.setattr(support_report, "build", switch)
    response = client.post("/api/support-report", json={"device_id": "plug"})
    assert response.status_code == 409 and response.json == {"error": "account_changed"}


def test_support_report_never_returns_an_exception_message(webapp, monkeypatch):
    client = _values_ready(webapp, monkeypatch)

    def fail(*args, **kwargs):
        raise RuntimeError("private-key-and-token")

    monkeypatch.setattr(support_report, "build", fail)
    response = client.post("/api/support-report", json={"device_id": "plug"})
    assert response.status_code == 502 and response.json == {"error": "report_unavailable"}


def test_values_read_requires_a_login_and_saved_connection_details(webapp, monkeypatch):
    client = webapp.app.test_client()
    assert client.post("/api/lan/read", json={"device_id": "plug"}).status_code == 401
    client = _lan_logged_in(webapp, monkeypatch)
    missing = client.post("/api/lan/read", json={"device_id": "plug"})
    assert missing.status_code == 400 and missing.json["error"] == "missing_ip"
    unknown = client.post("/api/lan/read", json={"device_id": "unknown"})
    assert unknown.status_code == 404


def test_values_read_uses_saved_details_without_fetching_cloud_or_writing_caches(webapp, monkeypatch):
    client = _values_ready(webapp, monkeypatch)
    before = {path: Path(path).read_bytes() for path in (webapp.settings.DEVICE_CACHE_FILE, webapp.settings.LAN_CACHE_FILE)}
    calls = []

    def read(context):
        calls.append(context)
        return {"status": "ok", "dps": {"1": True, "19": 427}, "read_at": 1_752_000_000}

    monkeypatch.setattr(device_values, "read", read)
    monkeypatch.setattr(core, "devices_from_session", lambda *a: pytest.fail("read fetched cloud data"))
    response = client.post("/api/lan/read", json={"device_id": "plug"})
    assert response.status_code == 200
    assert response.json["dps"] == {"1": True, "19": 427}
    assert response.json["device_id"] == "plug"
    assert response.headers["Cache-Control"] == "no-store"
    assert calls[0]["ip"] == "10.0.0.3"
    assert "plug-key" not in response.text
    assert all(Path(path).read_bytes() == data for path, data in before.items())
    assert client.get("/api/lan").json["job"] is None


def test_values_read_rejects_another_accounts_request(webapp, monkeypatch):
    client = _values_ready(webapp, monkeypatch)
    response = client.post("/api/lan/read", json={"device_id": "plug", "account_id": "other-account"})
    assert response.status_code == 409 and response.json["error"] == "account_changed"


@pytest.mark.parametrize("error", [RuntimeError("private key in error"), "unavailable"])
def test_values_read_errors_do_not_leak_secrets_and_release_the_lock(webapp, monkeypatch, error):
    client = _values_ready(webapp, monkeypatch)

    def read(context):
        if error == "unavailable":
            raise lan_scan.ScannerUnavailable("private")
        raise error

    monkeypatch.setattr(device_values, "read", read)
    response = client.post("/api/lan/read", json={"device_id": "plug"})
    assert response.status_code in (502, 503)
    assert "private" not in response.text
    assert not webapp.state.lan_read_lock.locked()


@pytest.mark.parametrize("change", ["key", "node", "removed", "logout", "account"])
def test_values_read_discards_a_reply_after_details_or_account_change(webapp, monkeypatch, change):
    initial = [dict(d) for d in LAN_DEVICES]
    initial[2]["node_id"] = "node-a"
    device_id = "sensor" if change == "node" else "plug"
    client = _values_ready(webapp, monkeypatch, devices=initial)

    def read(context):
        if change in ("logout", "account"):
            assert client.post("/api/logout").status_code == 200
            if change == "account":
                core.save_session(webapp.settings.SESSION_FILE, {"user_code": "new-account", "token_info": {}})
        else:
            devices = [dict(d) for d in initial]
            if change == "key":
                devices[0]["local_key"] = "changed-key-12345"
            elif change == "node":
                devices[2]["node_id"] = "node-b"
            else:
                devices.pop(0)
            monkeypatch.setattr(core, "devices_from_session", lambda *a: devices)
            assert client.get("/api/devices?refresh=1").status_code == 200
        return {"status": "ok", "dps": {"1": "should not escape"}, "read_at": time.time()}

    monkeypatch.setattr(device_values, "read", read)
    response = client.post("/api/lan/read", json={"device_id": device_id})
    assert response.status_code == 409
    assert response.json["error"] == ("account_changed" if change in ("logout", "account") else "device_changed")
    assert "dps" not in response.json
    assert not webapp.state.lan_read_lock.locked()


def test_values_read_and_scans_are_serialized(webapp, monkeypatch):
    client = _values_ready(webapp, monkeypatch)
    entered, release = threading.Event(), threading.Event()
    replies = []

    def read(context):
        entered.set()
        assert release.wait(5)
        return {"status": "ok", "dps": {"1": True}, "read_at": time.time()}

    monkeypatch.setattr(device_values, "read", read)
    thread = threading.Thread(target=lambda: replies.append(client.post("/api/lan/read", json={"device_id": "plug"})))
    thread.start()
    try:
        assert entered.wait(2)
        assert client.post("/api/lan/read", json={"device_id": "plug"}).json["error"] == "read_running"
        assert client.post("/api/lan/scan", json={"targets": "10.0.0.3"}).json["error"] == "read_running"
    finally:
        release.set()
        thread.join(5)
    assert replies[0].status_code == 200
    assert not webapp.state.lan_read_lock.locked()


def test_values_read_waits_for_an_existing_scan(webapp, monkeypatch):
    client = _values_ready(webapp, monkeypatch)
    gate = threading.Event()
    monkeypatch.setattr(lan_scan, "scan", FakeScan(gate=gate))
    response = client.post("/api/lan/scan", json={"targets": "10.0.0.3"})
    assert response.status_code == 202
    try:
        response = client.post("/api/lan/read", json={"device_id": "plug"})
        assert response.status_code == 409 and response.json["error"] == "scan_running"
    finally:
        gate.set()
        _wait_for_job(client)


class FakeScan:
    """Stands in for lan_scan.scan, answering from a queue of outcomes."""

    def __init__(self, *outcomes, gate=None):
        self.outcomes = list(outcomes)
        self.calls = []
        self.gate = gate

    def __call__(self, targets, devices, known, progress=None, cancel=None, only=None,
                 routers=None):
        self.calls.append({"targets": targets, "devices": devices, "known": known,
                           "cancel": cancel, "only": only, "routers": routers})
        if progress:
            progress({"phase": "probe", "addresses": len(targets), "matched": 0})
        if self.gate is not None:
            assert self.gate.wait(5)
        results = self.outcomes.pop(0) if self.outcomes else {}
        cancelled = bool(cancel and cancel.is_set())
        return {"results": results, "summary": {
            "addresses": len(targets), "matched": sum(r["status"] == "ok" for r in results.values()),
            "devices": 2, "refused": [], "unmatched": [], "out_of_budget": [],
            "cancelled": cancelled, "duration": 0.1, "finished_at": 2.0,
        }}


def _wait_for_job(client):
    deadline = time.time() + 5
    while time.time() < deadline:
        job = client.get("/api/lan/scan").json["job"]
        if job and job["state"] != "running":
            return job
        time.sleep(0.01)
    raise AssertionError("the scan job never finished")


def _scan(client, targets="10.0.0.0/30", **body):
    body = body or {"targets": targets}
    response = client.post("/api/lan/scan", json=body)
    assert response.status_code == 202, response.json
    return _wait_for_job(client)


def test_lan_endpoints_require_a_login(webapp):
    client = webapp.app.test_client()

    assert client.get("/api/lan").status_code == 401
    assert client.post("/api/lan/scan", json={"targets": "10.0.0.1"}).status_code == 401
    assert client.get("/api/lan/scan").status_code == 401
    assert client.delete("/api/lan/scan").status_code == 401


def test_a_scan_needs_a_loaded_device_list(webapp):
    core.save_session(os.environ["SESSION_FILE"], {"token_info": {}})

    response = webapp.app.test_client().post("/api/lan/scan", json={"targets": "10.0.0.1"})

    assert response.status_code == 409
    assert response.json == {"error": "no_devices"}


@pytest.mark.parametrize("targets", ["", "8.8.8.8", "10.0.0.0/16", "nonsense"])
def test_bad_targets_are_rejected_with_a_message(webapp, monkeypatch, targets):
    client = _lan_logged_in(webapp, monkeypatch)

    response = client.post("/api/lan/scan", json={"targets": targets})

    assert response.status_code == 400
    assert response.json["error"] == "bad_targets"
    assert response.json["message"]


def test_a_scan_runs_in_the_background_and_stores_its_results(webapp, monkeypatch):
    fake = FakeScan({"plug": _ok("10.0.0.1", "3.4"),
                     "sensor": {"status": "via_gateway", "ip": "10.0.0.1", "version": "3.4",
                                "device22": False, "checked_at": 1.0, "gateway_id": "plug"}})
    monkeypatch.setattr(lan_scan, "scan", fake)
    client = _lan_logged_in(webapp, monkeypatch)

    job = _scan(client, "10.0.0.0/30")

    assert job["state"] == "done" and job["kind"] == "scan"
    assert job["summary"]["matched"] == 1
    assert fake.calls[0]["targets"] == ["10.0.0.1", "10.0.0.2"]
    assert [d["id"] for d in fake.calls[0]["devices"]] == ["plug", "lamp", "sensor"]
    assert fake.calls[0]["only"] is None
    assert fake.calls[0]["routers"] == {"10.0.0.1"}, "the .1 starting the subnet typed"
    lan = client.get("/api/lan").json
    assert lan["results"]["plug"]["version"] == "3.4"
    assert lan["results"]["sensor"]["status"] == "via_gateway"
    assert lan["summary"]["matched"] == 1
    assert lan["targets"] == "10.0.0.0/30", "the last targets prefill the next scan"


def test_the_lan_subnet_setting_prefills_the_first_scan(webapp, monkeypatch, tmp_path):
    monkeypatch.setenv("LAN_SUBNET", "192.168.2.0/24")
    restarted = _restart(webapp)
    client = _lan_logged_in(restarted, monkeypatch)

    assert client.get("/api/lan").json["targets"] == "192.168.2.0/24"


def test_only_one_scan_runs_at_a_time(webapp, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(lan_scan, "scan", FakeScan({}, gate=gate))
    client = _lan_logged_in(webapp, monkeypatch)

    first = client.post("/api/lan/scan", json={"targets": "10.0.0.1"})
    second = client.post("/api/lan/scan", json={"targets": "10.0.0.2"})
    gate.set()
    _wait_for_job(client)

    assert first.status_code == 202
    assert second.status_code == 409
    assert second.json == {"error": "scan_running"}


def test_a_scan_can_be_cancelled(webapp, monkeypatch):
    gate = threading.Event()
    fake = FakeScan({"plug": _ok("10.0.0.1")}, gate=gate)
    monkeypatch.setattr(lan_scan, "scan", fake)
    client = _lan_logged_in(webapp, monkeypatch)
    client.post("/api/lan/scan", json={"targets": "10.0.0.1"})

    assert client.delete("/api/lan/scan").json == {"ok": True}
    gate.set()
    job = _wait_for_job(client)

    assert fake.calls[0]["cancel"].is_set()
    assert job["state"] == "cancelled"


def test_remembered_addresses_are_passed_to_the_next_scan(webapp, monkeypatch):
    fake = FakeScan({"plug": _ok("10.0.0.1", "3.5", True)}, {})
    monkeypatch.setattr(lan_scan, "scan", fake)
    client = _lan_logged_in(webapp, monkeypatch)
    _scan(client)

    _scan(client)

    assert fake.calls[1]["known"] == {"plug": {"ip": "10.0.0.1", "version": "3.5", "device22": True}}


def test_checking_one_device_uses_the_given_ip(webapp, monkeypatch):
    fake = FakeScan({"lamp": _ok("10.0.0.9", "3.3")})
    monkeypatch.setattr(lan_scan, "scan", fake)
    client = _lan_logged_in(webapp, monkeypatch)

    job = _scan(client, device_id="lamp", ip="10.0.0.9")

    assert job["kind"] == "device" and job["result"]["ip"] == "10.0.0.9"
    assert fake.calls[0]["targets"] == ["10.0.0.9"]
    assert fake.calls[0]["only"] == ["lamp"]
    assert fake.calls[0]["routers"] is None, "an IP typed for one device is never the router"
    # The whole list goes along, so a gateway is known as one by its sub-devices.
    assert [d["id"] for d in fake.calls[0]["devices"]] == ["plug", "lamp", "sensor"]
    assert fake.calls[0]["known"] == {"lamp": {"ip": "10.0.0.9"}}
    assert client.get("/api/lan").json["summary"] is None, "a single check is not a scan"


def test_checking_one_device_falls_back_to_its_remembered_ip(webapp, monkeypatch):
    fake = FakeScan({"lamp": _ok("10.0.0.9", "3.4")}, {"lamp": _ok("10.0.0.9", "3.4")})
    monkeypatch.setattr(lan_scan, "scan", fake)
    client = _lan_logged_in(webapp, monkeypatch)
    _scan(client)

    _scan(client, device_id="lamp")

    assert fake.calls[1]["targets"] == ["10.0.0.9"]
    assert fake.calls[1]["known"]["lamp"]["version"] == "3.4"


@pytest.mark.parametrize("body,status,error", [
    ({"device_id": "nope", "ip": "10.0.0.1"}, 404, "unknown_device"),
    ({"device_id": "sensor", "ip": "10.0.0.1"}, 400, "sub_device"),
    ({"device_id": "lamp"}, 400, "bad_targets"),
    ({"device_id": "lamp", "ip": "10.0.0.0/30"}, 400, "bad_targets"),
])
def test_checking_one_device_validates_its_input(webapp, monkeypatch, body, status, error):
    monkeypatch.setattr(lan_scan, "scan", FakeScan())
    client = _lan_logged_in(webapp, monkeypatch)

    response = client.post("/api/lan/scan", json=body)

    assert response.status_code == status
    assert response.json["error"] == error


def test_a_scan_reports_version_and_ip_changes(webapp, monkeypatch):
    monkeypatch.setattr(lan_scan, "scan", FakeScan(
        {"plug": _ok("10.0.0.1", "3.3"), "lamp": _ok("10.0.0.2", "3.3")},
        {"plug": _ok("10.0.0.1", "3.4"), "lamp": _ok("10.0.0.7", "3.3")},
        {"plug": _ok("10.0.0.1", "3.4"), "lamp": _ok("10.0.0.7", "3.3")},
    ))
    client = _lan_logged_in(webapp, monkeypatch)
    _scan(client)
    assert client.get("/api/lan").json["changes"] is None, "nothing to compare a first scan against"

    _scan(client)
    changes = client.get("/api/lan").json["changes"]
    assert changes["version_changed"] == [{"id": "plug", "name": "Kitchen Plug", "was": "3.3", "now": "3.4"}]
    assert changes["ip_changed"] == [{"id": "lamp", "name": "Lamp", "was": "10.0.0.2", "now": "10.0.0.7"}]

    _scan(client)
    assert client.get("/api/lan").json["changes"] is None, "an unchanged scan clears the notice"


def test_a_single_check_adds_to_the_changes_instead_of_replacing_them(webapp, monkeypatch):
    monkeypatch.setattr(lan_scan, "scan", FakeScan(
        {"plug": _ok("10.0.0.1", "3.3"), "lamp": _ok("10.0.0.2", "3.3")},
        {"plug": _ok("10.0.0.1", "3.4"), "lamp": _ok("10.0.0.2", "3.3")},
        {"lamp": {"status": "key_mismatch", "ip": "10.0.0.2", "version": "3.3",
                  "device22": False, "checked_at": 3.0}},
    ))
    client = _lan_logged_in(webapp, monkeypatch)
    _scan(client)
    _scan(client)

    _scan(client, device_id="lamp", ip="10.0.0.2")

    changes = client.get("/api/lan").json["changes"]
    assert [e["id"] for e in changes["version_changed"]] == ["plug"]
    assert changes["local_key_failed"] == [{"id": "lamp", "name": "Lamp"}]


def test_a_result_is_dropped_when_a_refresh_changes_its_key_mid_scan(webapp, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(lan_scan, "scan", FakeScan(
        {"plug": _ok("10.0.0.1"), "lamp": _ok("10.0.0.2")}, gate=gate))
    client = _lan_logged_in(webapp, monkeypatch)
    client.post("/api/lan/scan", json={"targets": "10.0.0.0/30"})

    rotated = [dict(d, local_key="ROTATED-KEY-0000") if d["id"] == "lamp" else dict(d)
               for d in LAN_DEVICES]
    monkeypatch.setattr(core, "devices_from_session", lambda s, p: rotated)
    client.get("/api/devices?refresh=1")
    gate.set()
    _wait_for_job(client)

    assert set(client.get("/api/lan").json["results"]) == {"plug"}


def test_a_saved_connection_needs_rechecking_after_key_rotation_across_refreshes(webapp, monkeypatch):
    monkeypatch.setattr(lan_scan, "scan", FakeScan(
        {"lamp": _ok("10.0.0.2")}, {"lamp": _ok("10.0.0.2")}))
    client = _lan_logged_in(webapp, monkeypatch)
    _scan(client)
    assert client.get("/api/lan").json["results"]["lamp"]["key_current"] is True

    rotated = [dict(d, local_key="ROTATED-KEY-0000") if d["id"] == "lamp" else dict(d)
               for d in LAN_DEVICES]
    monkeypatch.setattr(core, "devices_from_session", lambda s, p: rotated)
    for _ in range(2):
        assert client.get("/api/devices?refresh=1").status_code == 200
        result = client.get("/api/lan").json["results"]["lamp"]
        assert result["key_current"] is False
        assert (result["status"], result["ip"]) == ("ok", "10.0.0.2")

    _scan(client, device_id="lamp", ip="10.0.0.2")
    assert client.get("/api/lan").json["results"]["lamp"]["key_current"] is True


def test_legacy_lan_cache_has_no_current_key_proof(webapp, monkeypatch):
    client = _lan_logged_in(webapp, monkeypatch)
    session = core.load_session(webapp.settings.SESSION_FILE)
    with webapp.state.lan_lock:
        caches.save_lan(common.session_cache_key(session),
                         dict(caches.empty_lan_body(), results={"plug": _ok("10.0.0.1")}))

    result = client.get("/api/lan").json["results"]["plug"]
    assert result["key_current"] is False
    assert result["status"] == "ok", "historic LAN results remain available"


def test_a_child_connection_proof_depends_on_its_gateways_key(webapp, monkeypatch):
    monkeypatch.setattr(lan_scan, "scan", FakeScan({
        "plug": _ok("10.0.0.1", "3.4"),
        "sensor": dict(_ok("10.0.0.1", "3.4"), status="via_gateway", gateway_id="plug"),
    }))
    client = _lan_logged_in(webapp, monkeypatch)
    _scan(client)
    results = client.get("/api/lan").json["results"]
    assert results["plug"]["key_current"] and results["sensor"]["key_current"]

    rotated = [dict(d, local_key="ROTATED-KEY-0000") if d["id"] == "plug" else dict(d)
               for d in LAN_DEVICES]
    monkeypatch.setattr(core, "devices_from_session", lambda s, p: rotated)
    client.get("/api/devices?refresh=1")
    results = client.get("/api/lan").json["results"]
    assert not results["plug"]["key_current"] and not results["sensor"]["key_current"]


def test_a_child_inherits_no_proof_when_its_gateway_key_rotates_mid_scan(webapp, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(lan_scan, "scan", FakeScan({
        "plug": _ok("10.0.0.1", "3.4"),
        "sensor": dict(_ok("10.0.0.1", "3.4"), status="via_gateway", gateway_id="plug"),
    }, gate=gate))
    client = _lan_logged_in(webapp, monkeypatch)
    client.post("/api/lan/scan", json={"targets": "10.0.0.0/30"})

    rotated = [dict(d, local_key="ROTATED-KEY-0000") if d["id"] == "plug" else dict(d)
               for d in LAN_DEVICES]
    monkeypatch.setattr(core, "devices_from_session", lambda s, p: rotated)
    client.get("/api/devices?refresh=1")
    gate.set()
    _wait_for_job(client)

    results = client.get("/api/lan").json["results"]
    assert "plug" not in results
    assert results["sensor"]["key_current"] is False


@pytest.mark.parametrize("changed", [{"gateway_id": "elsewhere"}, {"node_id": "different-node"}])
def test_a_child_connection_proof_needs_its_original_relationship(webapp, monkeypatch, changed):
    monkeypatch.setattr(lan_scan, "scan", FakeScan({
        "plug": _ok("10.0.0.1", "3.4"),
        "sensor": dict(_ok("10.0.0.1", "3.4"), status="via_gateway", gateway_id="plug"),
    }))
    client = _lan_logged_in(webapp, monkeypatch)
    _scan(client)

    reassigned = [dict(d, **changed) if d["id"] == "sensor" else dict(d) for d in LAN_DEVICES]
    monkeypatch.setattr(core, "devices_from_session", lambda s, p: reassigned)
    client.get("/api/devices?refresh=1")
    results = client.get("/api/lan").json["results"]
    assert results["sensor"]["key_current"] is False
    assert results["plug"]["key_current"] is True


# As Tuya's sharing API lists gateways (issue #7): marked `sub`, with no key of
# their own, which sits on their sub-devices instead.
GATEWAY_DEVICES = LAN_DEVICES + [
    {"id": "gw", "name": "Gateway", "category": "wg2", "sub": True, "node_id": "0010"},
    {"id": "valve", "name": "Valve", "local_key": "valve-key-012345", "sub": True,
     "node_id": "a4c138ec2d57044b", "ip": ""},
]


def test_a_keyless_gateway_can_be_checked_with_its_sub_devices_keys(webapp, monkeypatch):
    fake = FakeScan({"gw": dict(_ok("10.0.0.8", "3.4"), key_from="valve")})
    monkeypatch.setattr(lan_scan, "scan", fake)
    client = _lan_logged_in(webapp, monkeypatch, devices=GATEWAY_DEVICES)

    job = _scan(client, device_id="gw", ip="10.0.0.8")

    assert job["result"]["status"] == "ok" and job["result"]["key_from"] == "valve"
    assert fake.calls[0]["only"] == ["gw"]


def test_a_borrowed_gateway_and_child_proof_follow_the_source_key(webapp, monkeypatch):
    monkeypatch.setattr(lan_scan, "scan", FakeScan({
        "gw": dict(_ok("10.0.0.8", "3.4"), key_from="valve"),
        "valve": dict(_ok("10.0.0.8", "3.4"), status="via_gateway", gateway_id="gw"),
    }))
    devices = [dict(d, gateway_id="gw") if d["id"] == "valve" else dict(d)
               for d in GATEWAY_DEVICES]
    client = _lan_logged_in(webapp, monkeypatch, devices=devices)
    _scan(client)
    results = client.get("/api/lan").json["results"]
    assert results["gw"]["key_current"] and results["valve"]["key_current"]

    rotated = [dict(d, local_key="ROTATED-KEY-0000") if d["id"] == "valve" else dict(d)
               for d in devices]
    monkeypatch.setattr(core, "devices_from_session", lambda s, p: rotated)
    client.get("/api/devices?refresh=1")
    results = client.get("/api/lan").json["results"]
    assert not results["gw"]["key_current"] and not results["valve"]["key_current"]


def test_a_keyless_gateway_with_no_sub_device_keys_cant_be_checked(webapp, monkeypatch):
    monkeypatch.setattr(lan_scan, "scan", FakeScan())
    client = _lan_logged_in(webapp, monkeypatch, devices=GATEWAY_DEVICES[:-1])

    response = client.post("/api/lan/scan", json={"device_id": "gw", "ip": "10.0.0.8"})

    assert (response.status_code, response.json) == (400, {"error": "no_local_key"})


def test_the_sub_device_key_a_gateway_answered_to_is_remembered(webapp, monkeypatch):
    fake = FakeScan({"gw": dict(_ok("10.0.0.8", "3.4"), key_from="valve"),
                     "plug": _ok("10.0.0.1")}, {})
    monkeypatch.setattr(lan_scan, "scan", fake)
    client = _lan_logged_in(webapp, monkeypatch, devices=GATEWAY_DEVICES)
    _scan(client)

    _scan(client, device_id="lamp", ip="10.0.0.2")

    known = fake.calls[1]["known"]
    assert known["gw"] == {"ip": "10.0.0.8", "version": "3.4", "device22": False, "key_from": "valve"}
    assert known["plug"]["ip"] == "10.0.0.1", "a check passes along what the rest answered to"
    assert known["lamp"] == {"ip": "10.0.0.2"}


def test_a_gateways_key_link_is_remembered_even_without_an_ip(webapp, monkeypatch):
    fake = FakeScan({"gw": dict(_ok(None), status="not_found", key_from="valve")}, {})
    monkeypatch.setattr(lan_scan, "scan", fake)
    client = _lan_logged_in(webapp, monkeypatch, devices=GATEWAY_DEVICES)
    _scan(client)

    _scan(client)

    assert fake.calls[1]["known"]["gw"] == {"key_from": "valve"}


TWO_GATEWAY_DEVICES = GATEWAY_DEVICES + [
    {"id": "gw-2", "name": "Mesh Gateway", "category": "wg2", "sub": True, "node_id": "00d8"},
    {"id": "timer", "name": "Water Timer", "local_key": "timer-key-012345", "sub": True, "ip": ""},
]


def test_a_check_that_names_a_gateway_takes_its_key_from_the_one_that_had_it(webapp, monkeypatch):
    via = lambda ip, gateway_id: dict(_ok(ip, "3.4"), status="via_gateway", gateway_id=gateway_id)
    monkeypatch.setattr(lan_scan, "scan", FakeScan(
        # A check typed with the wrong IP took the Mesh Gateway for "gw"...
        {"gw": dict(_ok("10.0.0.9", "3.4"), key_from="timer"), "timer": via("10.0.0.9", "gw")},
        # ...and the scan after it gave the Mesh Gateway the valve's key.
        {"gw": dict(_ok("10.0.0.9", "3.4"), key_from="timer"), "timer": via("10.0.0.9", "gw"),
         "gw-2": dict(_ok("10.0.0.8", "3.4"), key_from="valve"), "valve": via("10.0.0.8", "gw-2"),
         "plug": _ok("10.0.0.1"), "sensor": via("10.0.0.1", "plug")},
        # Checked at its real IP, "gw" answers to the valve's key.
        {"gw": dict(_ok("10.0.0.8", "3.4"), key_from="valve"), "valve": via("10.0.0.8", "gw")},
    ))
    client = _lan_logged_in(webapp, monkeypatch, devices=TWO_GATEWAY_DEVICES)
    _scan(client, device_id="gw", ip="10.0.0.9")
    _scan(client)

    _scan(client, device_id="gw", ip="10.0.0.8")

    results = client.get("/api/lan").json["results"]
    assert results["gw"]["key_from"] == "valve" and results["valve"]["gateway_id"] == "gw"
    assert "gw-2" not in results, "it waits to be named again"
    assert results["timer"]["gateway_id"] is None and results["timer"]["ip"] == "10.0.0.9"
    # Devices with keys of their own, and their sub-devices, are left as they were.
    assert results["plug"] == dict(_ok("10.0.0.1"), key_current=True)
    assert results["sensor"] == dict(via("10.0.0.1", "plug"), key_current=False)
    assert results["timer"]["key_current"] is False, "its old inferred gateway was undone"


def _via(ip, gateway_id=None):
    return dict(_ok(ip, "3.4"), status="via_gateway", gateway_id=gateway_id)


def test_a_check_that_names_a_gateway_also_checks_the_one_left(webapp, monkeypatch):
    fake = FakeScan(
        {"valve": _via("10.0.0.8"), "timer": _via("10.0.0.9")},   # the scan: two unnamed gateways
        {"gw": dict(_ok("10.0.0.8", "3.4"), key_from="valve"), "valve": _via("10.0.0.8", "gw")},
        {"gw-2": dict(_ok("10.0.0.9", "3.4"), key_from="timer"), "timer": _via("10.0.0.9", "gw-2")},
    )
    monkeypatch.setattr(lan_scan, "scan", fake)
    client = _lan_logged_in(webapp, monkeypatch, devices=TWO_GATEWAY_DEVICES)
    _scan(client)

    job = _scan(client, device_id="gw", ip="10.0.0.8")

    follow_up = fake.calls[2]
    assert (follow_up["targets"], follow_up["only"]) == (["10.0.0.9"], ["gw-2"]), \
        "where the only key left answered"
    assert follow_up["known"]["gw"]["key_from"] == "valve", "it knows the first gateway's key now"
    assert job["result"]["key_from"] == "valve"
    assert [(a["device_id"], a["result"]["ip"]) for a in job["also"]] == [("gw-2", "10.0.0.9")]
    results = client.get("/api/lan").json["results"]
    assert results["gw-2"]["key_from"] == "timer" and results["timer"]["gateway_id"] == "gw-2"


def test_a_failed_check_of_the_gateway_left_is_reported_but_not_saved(webapp, monkeypatch):
    monkeypatch.setattr(lan_scan, "scan", FakeScan(
        {"valve": _via("10.0.0.8"), "timer": _via("10.0.0.9")},
        {"gw": dict(_ok("10.0.0.8", "3.4"), key_from="valve"), "valve": _via("10.0.0.8", "gw")},
        {"gw-2": dict(_ok("10.0.0.9", "3.4"), status="busy", key_from="timer")},
    ))
    client = _lan_logged_in(webapp, monkeypatch, devices=TWO_GATEWAY_DEVICES)
    _scan(client)

    job = _scan(client, device_id="gw", ip="10.0.0.8")

    assert job["also"][0]["result"]["status"] == "busy"
    assert "gw-2" not in client.get("/api/lan").json["results"]


def test_no_gateway_is_checked_unasked_while_more_than_one_could_have_the_key(webapp, monkeypatch):
    fake = FakeScan(
        {"valve": _via("10.0.0.8"), "timer": _via("10.0.0.9")},
        {"gw": dict(_ok("10.0.0.8", "3.4"), key_from="valve"), "valve": _via("10.0.0.8", "gw")},
    )
    monkeypatch.setattr(lan_scan, "scan", fake)
    devices = TWO_GATEWAY_DEVICES + [
        {"id": "gw-3", "name": "Third Gateway", "category": "wg2", "sub": True}]
    client = _lan_logged_in(webapp, monkeypatch, devices=devices)
    _scan(client)

    job = _scan(client, device_id="gw", ip="10.0.0.8")

    assert len(fake.calls) == 2 and job["also"] == []


def test_a_scan_drops_what_3_0_stored_for_gateways_marked_sub(webapp, monkeypatch):
    # 3.0 took both gateways for sub-devices whose gateway it didn't find.
    missed = dict(_via(None), version=None)
    monkeypatch.setattr(lan_scan, "scan", FakeScan(
        {"gw": missed, "gw-2": missed, "valve": missed, "timer": missed, "sensor": missed},
        {"valve": _via("10.0.0.8"), "timer": _via("10.0.0.9")},   # two unnamed gateways
    ))
    client = _lan_logged_in(webapp, monkeypatch, devices=TWO_GATEWAY_DEVICES)
    _scan(client)

    _scan(client)

    results = client.get("/api/lan").json["results"]
    assert "gw" not in results and "gw-2" not in results, "so they show check needed"
    assert results["sensor"] == dict(missed, key_current=False), "a real sub-device keeps its last result"


def test_a_gateway_result_is_dropped_when_its_sub_devices_key_changes_mid_scan(webapp, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(lan_scan, "scan", FakeScan(
        {"gw": dict(_ok("10.0.0.8", "3.4"), key_from="valve"), "plug": _ok("10.0.0.1")}, gate=gate))
    client = _lan_logged_in(webapp, monkeypatch, devices=GATEWAY_DEVICES)
    client.post("/api/lan/scan", json={"targets": "10.0.0.0/28"})

    rotated = [dict(d, local_key="ROTATED-KEY-0000") if d["id"] == "valve" else dict(d)
               for d in GATEWAY_DEVICES]
    monkeypatch.setattr(core, "devices_from_session", lambda s, p: rotated)
    client.get("/api/devices?refresh=1")
    gate.set()
    _wait_for_job(client)

    assert set(client.get("/api/lan").json["results"]) == {"plug"}


def test_lan_results_survive_a_restart_and_are_encrypted(webapp, monkeypatch):
    monkeypatch.setattr(lan_scan, "scan", FakeScan({"plug": _ok("10.0.0.1", "3.4")}))
    client = _lan_logged_in(webapp, monkeypatch)
    _scan(client)

    blob = Path(webapp.settings.LAN_CACHE_FILE).read_bytes()
    restarted = _restart(webapp)

    assert b"10.0.0.1" not in blob and b"plug" not in blob
    assert restarted.app.test_client().get("/api/lan").json["results"]["plug"]["version"] == "3.4"
    assert restarted.app.test_client().get("/api/lan").json["results"]["plug"]["key_current"] is True


def test_lan_results_are_ignored_after_switching_accounts(webapp, monkeypatch):
    monkeypatch.setattr(lan_scan, "scan", FakeScan({"plug": _ok("10.0.0.1")}))
    client = _lan_logged_in(webapp, monkeypatch)
    _scan(client)

    core.save_session(os.environ["SESSION_FILE"], {"user_code": "someone-else", "token_info": {}})
    response = _restart(webapp).app.test_client().get("/api/lan")

    assert response.json["results"] == {}


def test_logout_removes_the_lan_results(webapp, monkeypatch):
    monkeypatch.setattr(lan_scan, "scan", FakeScan({"plug": _ok("10.0.0.1")}))
    client = _lan_logged_in(webapp, monkeypatch)
    _scan(client)
    assert os.path.exists(webapp.settings.LAN_CACHE_FILE)

    client.post("/api/logout")

    assert not os.path.exists(webapp.settings.LAN_CACHE_FILE)
    client = _lan_logged_in(webapp, monkeypatch)
    assert client.get("/api/lan").json["results"] == {}


def test_logging_in_again_clears_the_lan_results(webapp, monkeypatch):
    monkeypatch.setattr(lan_scan, "scan", FakeScan({"plug": _ok("10.0.0.1")}))
    client = _lan_logged_in(webapp, monkeypatch)
    _scan(client)
    monkeypatch.setattr(
        core, "poll_login", lambda token, user_code: {"token_info": {}})
    with webapp.state.pending_lock:
        webapp.state.pending["t"] = {"user_code": "u", "created_at": time.time()}

    assert client.post("/api/login/poll", json={"token": "t"}).json == {"status": "confirmed"}

    assert not os.path.exists(webapp.settings.LAN_CACHE_FILE)
    assert client.get("/api/lan").json["results"] == {}


def test_an_invalid_session_with_no_saved_list_clears_the_lan_results(webapp, monkeypatch):
    monkeypatch.setattr(lan_scan, "scan", FakeScan({"plug": _ok("10.0.0.1")}))
    client = _lan_logged_in(webapp, monkeypatch)
    _scan(client)
    with webapp.state.devices_cache_lock:
        webapp.state.devices_cache = None
    os.remove(webapp.settings.DEVICE_CACHE_FILE)
    monkeypatch.setattr(core, "devices_from_session",
                        lambda s, p: (_ for _ in ()).throw(KeyError("t")))

    assert client.get("/api/devices").status_code == 401

    assert not os.path.exists(webapp.settings.LAN_CACHE_FILE)


def test_a_scan_that_finishes_after_logout_saves_nothing(webapp, monkeypatch):
    gate = threading.Event()
    fake = FakeScan({"plug": _ok("10.0.0.1")}, gate=gate)
    monkeypatch.setattr(lan_scan, "scan", fake)
    client = _lan_logged_in(webapp, monkeypatch)
    client.post("/api/lan/scan", json={"targets": "10.0.0.1"})

    client.post("/api/logout")
    client = _lan_logged_in(webapp, monkeypatch)   # the same account, straight back in
    gate.set()
    for thread in threading.enumerate():
        if thread.name == "lan-scan":
            thread.join(5)

    assert fake.calls[0]["cancel"].is_set()
    assert client.get("/api/lan").json["results"] == {}
    assert client.get("/api/lan/scan").json["job"] is None
    assert not os.path.exists(webapp.settings.LAN_CACHE_FILE)


def test_device_cache_off_keeps_lan_results_in_memory_only(tmp_path, monkeypatch):
    monkeypatch.setenv("SESSION_FILE", str(tmp_path / "session.json"))
    monkeypatch.setenv("HASS_OPTIONS_FILE", str(tmp_path / "missing-options.json"))
    monkeypatch.setenv("DEVICE_CACHE", "off")
    import app

    app = importlib.reload(app)
    app.app.config.update(TESTING=True)
    monkeypatch.setattr(lan_scan, "scan", FakeScan({"plug": _ok("10.0.0.1")}))
    client = _lan_logged_in(app, monkeypatch)
    _scan(client)

    assert client.get("/api/lan").json["results"]["plug"]["status"] == "ok"
    assert not os.path.exists(app.settings.LAN_CACHE_FILE)


def test_no_key_appears_in_the_lan_responses(webapp, monkeypatch):
    monkeypatch.setattr(lan_scan, "scan", FakeScan({"plug": _ok("10.0.0.1")}))
    client = _lan_logged_in(webapp, monkeypatch)
    started = client.post("/api/lan/scan", json={"targets": "10.0.0.1"}).json
    _wait_for_job(client)

    text = json.dumps([started, client.get("/api/lan").json, client.get("/api/lan/scan").json])
    for device in LAN_DEVICES:
        assert device["local_key"] not in text
        assert webapp.lan._key_digest(device["local_key"]) not in text


def test_the_app_starts_and_lists_devices_without_tinytuya(webapp, monkeypatch):
    monkeypatch.setitem(sys.modules, "tinytuya", None)   # import now raises ImportError
    restarted = _restart(webapp)
    client = _lan_logged_in(restarted, monkeypatch)

    assert client.get("/api/devices").json["devices"][0]["local_key"] == LAN_DEVICES[0]["local_key"]
    assert client.get("/api/lan").status_code == 200

    response = client.post("/api/lan/scan", json={"targets": "10.0.0.1"})
    assert response.status_code == 503
    assert response.json == {"error": "scanner_unavailable"}
    assert client.get("/api/lan/scan").json["job"] is None


def test_a_scanner_failure_mid_scan_keeps_the_stored_results(webapp, monkeypatch):
    monkeypatch.setattr(lan_scan, "scan", FakeScan({"plug": _ok("10.0.0.1", "3.4")}))
    client = _lan_logged_in(webapp, monkeypatch)
    _scan(client)

    def broken(*args, **kwargs):
        raise lan_scan.ScannerUnavailable("tinytuya failed on every probe")

    monkeypatch.setattr(lan_scan, "scan", broken)
    client.post("/api/lan/scan", json={"targets": "10.0.0.1"})
    job = _wait_for_job(client)

    assert job["state"] == "failed" and job["error"] == "scanner_unavailable"
    assert client.get("/api/lan").json["results"]["plug"]["version"] == "3.4"
    assert client.get("/api/devices").status_code == 200


def test_an_unexpected_scan_error_is_contained_in_the_job(webapp, monkeypatch):
    def crash(*args, **kwargs):
        raise RuntimeError("anything at all")

    monkeypatch.setattr(lan_scan, "scan", crash)
    client = _lan_logged_in(webapp, monkeypatch)
    client.post("/api/lan/scan", json={"targets": "10.0.0.1"})

    job = _wait_for_job(client)
    assert job["state"] == "failed" and job["error"] == "scan_failed"
    assert client.get("/api/devices").status_code == 200


def test_a_device_without_a_local_key_cant_be_checked(webapp, monkeypatch):
    fake = FakeScan()
    monkeypatch.setattr(lan_scan, "scan", fake)
    client = _lan_logged_in(webapp, monkeypatch,
                            devices=LAN_DEVICES + [{"id": "ble", "name": "Bluetooth Lock"}])

    response = client.post("/api/lan/scan", json={"device_id": "ble", "ip": "10.0.0.9"})

    assert response.status_code == 400
    assert response.json == {"error": "no_local_key"}
    assert fake.calls == []


def _unreachable(ip, checked_at=2.0):
    return dict(_ok(ip, checked_at=checked_at), status="unreachable")


def test_a_failed_check_at_a_new_ip_keeps_the_saved_result(webapp, monkeypatch):
    monkeypatch.setattr(lan_scan, "scan", FakeScan(
        {"lamp": _ok("10.0.0.2")}, {"lamp": _unreachable("10.0.0.99")}))
    client = _lan_logged_in(webapp, monkeypatch)
    _scan(client)

    job = _scan(client, device_id="lamp", ip="10.0.0.99")   # a typo

    assert job["result"]["status"] == "unreachable", "the check still says what it found"
    stored = client.get("/api/lan").json["results"]["lamp"]
    assert (stored["status"], stored["ip"]) == ("ok", "10.0.0.2")


def test_a_failed_check_at_the_known_ip_is_saved(webapp, monkeypatch):
    monkeypatch.setattr(lan_scan, "scan", FakeScan(
        {"lamp": _ok("10.0.0.2")}, {"lamp": dict(_ok("10.0.0.2"), status="busy")}))
    client = _lan_logged_in(webapp, monkeypatch)
    _scan(client)

    _scan(client, device_id="lamp", ip="10.0.0.2")

    assert client.get("/api/lan").json["results"]["lamp"]["status"] == "busy"


def test_a_passing_check_clears_its_key_failed_entry(webapp, monkeypatch):
    monkeypatch.setattr(lan_scan, "scan", FakeScan(
        {"plug": _ok("10.0.0.1"), "lamp": _ok("10.0.0.2")},
        {"plug": _ok("10.0.0.1", "3.4"), "lamp": dict(_ok("10.0.0.2"), status="key_mismatch")},
        {"lamp": _ok("10.0.0.2")},
    ))
    client = _lan_logged_in(webapp, monkeypatch)
    _scan(client)
    _scan(client)
    before = client.get("/api/lan").json
    assert before["changes"]["local_key_failed"] == [{"id": "lamp", "name": "Lamp"}]

    _scan(client, device_id="lamp", ip="10.0.0.2")

    after = client.get("/api/lan").json
    assert after["changes"]["local_key_failed"] == []
    assert [e["id"] for e in after["changes"]["version_changed"]] == ["plug"], "the rest stays"
    assert after["changes_at"] == before["changes_at"], "nothing new, so a dismissed notice stays dismissed"


@pytest.mark.parametrize("path", ["/api/lan/scan", "/api/login/start", "/api/login/poll"])
def test_a_json_body_that_isnt_an_object_is_refused_not_a_crash(webapp, monkeypatch, path):
    monkeypatch.setattr(lan_scan, "scan", FakeScan())
    client = _lan_logged_in(webapp, monkeypatch)

    response = client.post(path, json=["10.0.0.1"])

    assert 400 <= response.status_code < 500


def test_a_failure_while_saving_doesnt_leave_the_job_running(webapp, monkeypatch):
    monkeypatch.setattr(lan_scan, "scan", FakeScan({"plug": _ok("10.0.0.1")}, {}))
    client = _lan_logged_in(webapp, monkeypatch)

    def broken(*args):
        raise OSError("disk full")

    monkeypatch.setattr(webapp.lan, "_merge_lan", broken)
    job = _scan(client)

    assert job["state"] == "failed" and job["error"] == "scan_failed"
    assert client.post("/api/lan/scan", json={"targets": "10.0.0.1"}).status_code == 202, "not stuck"
    _wait_for_job(client)


def test_a_scan_that_gets_no_thread_isnt_left_running(webapp, monkeypatch):
    monkeypatch.setattr(lan_scan, "scan", FakeScan({}))
    client = _lan_logged_in(webapp, monkeypatch)

    class NoThread:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            raise RuntimeError("can't start new thread")

    with monkeypatch.context() as m:
        m.setattr(threading, "Thread", NoThread)
        response = client.post("/api/lan/scan", json={"targets": "10.0.0.1"})

    assert response.status_code == 503 and response.json == {"error": "scan_failed"}
    assert client.get("/api/lan/scan").json["job"]["state"] == "failed"
    assert client.post("/api/lan/scan", json={"targets": "10.0.0.1"}).status_code == 202
    _wait_for_job(client)


def test_the_job_says_when_a_cancel_is_under_way(webapp, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(lan_scan, "scan", FakeScan({}, gate=gate))
    client = _lan_logged_in(webapp, monkeypatch)
    client.post("/api/lan/scan", json={"targets": "10.0.0.1"})
    assert client.get("/api/lan/scan").json["job"]["cancelling"] is False

    client.delete("/api/lan/scan")
    job = client.get("/api/lan/scan").json["job"]
    gate.set()

    assert job["state"] == "running" and job["cancelling"] is True
    assert _wait_for_job(client)["cancelling"] is False


PREFERENCE_SESSION = {"client_id": "client-id", "user_code": "account-a",
                      "endpoint": "https://openapi.tuyaeu.com", "terminal_id": "terminal-a",
                      "token_info": {"access_token": "secret"}}


def _exclusion_logged_in(webapp, monkeypatch, session=None, load_devices=True):
    session = dict(PREFERENCE_SESSION if session is None else session)
    core.save_session(webapp.settings.SESSION_FILE, session)
    monkeypatch.setattr(core, "devices_from_session", lambda s, p: [
        {"id": "plug", "name": "Plug", "local_key": "plug-key"},
        {"id": "lamp", "name": "Lamp", "local_key": "lamp-key"}])
    monkeypatch.setattr(core, "web_dict", lambda d: dict(d))
    client = webapp.app.test_client()
    if load_devices:
        assert client.get("/api/devices").status_code == 200
    return client


def _cloud_unavailable(*args, **kwargs):
    raise AssertionError("Device preferences must not contact Tuya")


def test_exclusions_require_a_saved_session(webapp):
    client = webapp.app.test_client()
    for method in (client.get, client.patch):
        response = method("/api/device-exclusions")
        assert response.status_code == 401 and response.json == {"error": "not_logged_in"}
        assert response.headers["Cache-Control"] == "no-store"


def test_exclusions_need_a_complete_account_identity(webapp):
    core.save_session(webapp.settings.SESSION_FILE, {"token_info": {}})
    client = webapp.app.test_client()
    assert client.get("/api/device-exclusions").status_code == 409
    response = client.patch("/api/device-exclusions", json={"exclude": ["plug"]})
    assert response.status_code == 409 and response.json["error"] == "account_identity_unavailable"
    assert not Path(webapp.settings.DEVICE_PREFERENCES_FILE).exists()


def test_preferences_read_without_a_snapshot_or_cloud_call(webapp, monkeypatch):
    client = _exclusion_logged_in(webapp, monkeypatch, load_devices=False)
    monkeypatch.setattr(core, "devices_from_session", _cloud_unavailable)
    response = client.get("/api/device-exclusions")
    assert response.status_code == 200
    assert response.json == {"excluded_ids": [], "revision": 0,
        "account_id": device_preferences.account_id(PREFERENCE_SESSION)}
    assert not Path(webapp.settings.DEVICE_PREFERENCES_FILE).exists()


def test_exclusion_deltas_are_idempotent_and_never_filter_server_devices(webapp, monkeypatch):
    client = _exclusion_logged_in(webapp, monkeypatch)
    digest = client.get("/api/device-exclusions").json["account_id"]
    first = client.patch("/api/device-exclusions", json={"exclude": ["plug", "plug"], "account_id": digest})
    assert first.status_code == 200
    assert first.json == {"excluded_ids": ["plug"], "revision": 1, "account_id": digest}
    assert client.patch("/api/device-exclusions", json={"exclude": ["plug"]}).json == first.json
    second = client.patch("/api/device-exclusions", json={"exclude": ["lamp"], "restore": ["plug"]})
    assert second.json == {"excluded_ids": ["lamp"], "revision": 2, "account_id": digest}
    assert client.patch("/api/device-exclusions", json={}).json == second.json
    assert [d["id"] for d in client.get("/api/devices").json["devices"]] == ["plug", "lamp"]
    assert [d["id"] for d in caches.session_devices(PREFERENCE_SESSION)] == ["plug", "lamp"]


@pytest.mark.parametrize("payload", [None, [], "plug", {"exclude": "plug"}, {"restore": None},
    {"exclude": [""]}, {"exclude": ["  "]}, {"exclude": [True]}, {"exclude": [123]},
    {"exclude": [{}]}, {"exclude": ["plug\n"]}, {"exclude": ["\ud800"]}, {"exclude": ["x" * 257]},
    {"exclude": ["plug"], "restore": ["plug"]}, {"excluded_ids": ["plug"]},
    {"restore_all": 1}, {"restore_all": "true"}, {"restore_all": True, "exclude": ["plug"]},
    {"restore_all": True, "restore": ["plug"]},
    {"exclude": ["plug"] * 2001}])
def test_invalid_exclusion_batches_fail_atomically(webapp, monkeypatch, payload):
    client = _exclusion_logged_in(webapp, monkeypatch)
    saved = client.patch("/api/device-exclusions", json={"exclude": ["plug"]}).json
    response = client.patch("/api/device-exclusions", data=json.dumps(payload), content_type="application/json")
    assert response.status_code == 400 and response.json["error"] == "invalid_exclusions"
    assert client.get("/api/device-exclusions").json == saved


@pytest.mark.parametrize("data, content_type", [("{", "application/json"),
    ('{"exclude": ["plug"]}', "text/plain"), (" " * (256 * 1024 + 1), "application/json"),
    ("[" * 1100 + "]" * 1100, "application/json")])
def test_invalid_or_oversized_exclusion_requests_are_bounded(webapp, monkeypatch, data, content_type):
    client = _exclusion_logged_in(webapp, monkeypatch)
    response = client.patch("/api/device-exclusions", data=data, content_type=content_type)
    assert response.status_code == 400 and response.json["error"] == "invalid_exclusions"
    assert client.get("/api/device-exclusions").json["revision"] == 0


def test_exclude_requires_an_account_snapshot_and_rejects_unknown_ids(webapp, monkeypatch):
    client = _exclusion_logged_in(webapp, monkeypatch, load_devices=False)
    response = client.patch("/api/device-exclusions", json={"exclude": ["plug"]})
    assert response.status_code == 409 and response.json["error"] == "device_snapshot_required"
    assert client.get("/api/devices").status_code == 200
    response = client.patch("/api/device-exclusions", json={"exclude": ["plug", "unknown"]})
    assert response.status_code == 400
    assert response.json == {"error": "unknown_device_ids", "unknown_ids": ["unknown"]}
    assert client.get("/api/device-exclusions").json["excluded_ids"] == []


def test_restore_allows_ids_missing_from_snapshot_and_needs_no_snapshot(webapp, monkeypatch):
    client = _exclusion_logged_in(webapp, monkeypatch)
    client.patch("/api/device-exclusions", json={"exclude": ["plug", "lamp"]})
    caches.clear_devices_cache()
    monkeypatch.setattr(core, "devices_from_session", _cloud_unavailable)
    response = client.patch("/api/device-exclusions", json={"restore": ["plug", "lamp", "absent"]})
    assert response.status_code == 200 and response.json["excluded_ids"] == []
    assert response.json["revision"] == 2


def test_preferences_and_account_context_are_current_for_cached_and_stale_devices(webapp, monkeypatch):
    client = _exclusion_logged_in(webapp, monkeypatch)
    before = client.get("/api/devices").json
    saved = client.patch("/api/device-exclusions", json={"exclude": ["plug"]}).json
    assert before["account_id"] == saved["account_id"]
    assert client.get("/api/devices").json == before
    monkeypatch.setattr(core, "devices_from_session", lambda *args: (_ for _ in ()).throw(RuntimeError("offline")))
    stale = client.get("/api/devices?refresh=1")
    assert stale.json["stale"] is True and stale.json["account_id"] == saved["account_id"]
    assert client.get("/api/device-exclusions").json == saved
    assert "account_id" not in webapp.state.devices_cache["body"]
    assert "changes" not in client.get("/api/devices").json
    assert "excluded_ids" not in webapp.state.devices_cache["body"]


def test_preferences_survive_restart_cache_off_and_qr_renewal(webapp, monkeypatch):
    client = _exclusion_logged_in(webapp, monkeypatch)
    saved = client.patch("/api/device-exclusions", json={"exclude": ["plug"]}).json
    client.post("/api/logout")
    assert Path(webapp.settings.DEVICE_PREFERENCES_FILE).exists()
    monkeypatch.setenv("DEVICE_CACHE", "off")
    restarted = _restart(webapp)
    renewed = dict(PREFERENCE_SESSION, terminal_id="new-terminal", token_info={"access_token": "new-token"})
    client = _exclusion_logged_in(restarted, monkeypatch, renewed)
    assert client.get("/api/device-exclusions").json == saved
    assert not Path(restarted.settings.DEVICE_CACHE_FILE).exists()
    assert not Path(restarted.settings.DEVICE_CACHE_KEY_FILE).exists()
    assert _restart(webapp).app.test_client().get("/api/device-exclusions").json == saved


def test_exclusions_are_separate_for_accounts_and_stale_tab_writes_are_rejected(webapp, monkeypatch):
    client = _exclusion_logged_in(webapp, monkeypatch)
    saved_a = client.patch("/api/device-exclusions", json={"exclude": ["plug"]}).json
    other = dict(PREFERENCE_SESSION, user_code="account-b")
    client = _exclusion_logged_in(webapp, monkeypatch, other)
    saved_b = client.get("/api/device-exclusions").json
    assert saved_b["excluded_ids"] == [] and saved_b["account_id"] != saved_a["account_id"]
    response = client.patch("/api/device-exclusions", json={"exclude": ["lamp"], "account_id": saved_a["account_id"]})
    assert response.status_code == 409 and response.json["error"] == "account_changed"
    assert client.patch("/api/device-exclusions", json={"exclude": ["lamp"]}).json["excluded_ids"] == ["lamp"]
    client = _exclusion_logged_in(webapp, monkeypatch)
    assert client.get("/api/device-exclusions").json == saved_a


def test_preferences_error_never_reports_a_successful_save_or_empty_set(webapp, monkeypatch):
    client = _exclusion_logged_in(webapp, monkeypatch)
    saved = client.patch("/api/device-exclusions", json={"exclude": ["plug"]}).json

    def fail(*args, **kwargs):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(device_preferences.core, "atomic_write", fail)
        response = client.patch("/api/device-exclusions", json={"exclude": ["lamp"]})
    assert response.status_code == 503 and response.json["error"] == "preferences_unavailable"
    assert client.get("/api/device-exclusions").json == saved
    Path(webapp.settings.DEVICE_PREFERENCES_FILE).write_text("corrupt")
    assert client.get("/api/device-exclusions").status_code == 503
    assert client.patch("/api/device-exclusions", json={"restore": ["plug"]}).status_code == 503
    assert Path(webapp.settings.DEVICE_PREFERENCES_FILE).read_text() == "corrupt"


def test_two_tabs_delta_updates_do_not_lose_either_selection(webapp, monkeypatch):
    _exclusion_logged_in(webapp, monkeypatch)
    barrier = threading.Barrier(2)
    responses = []

    def exclude(dev_id):
        barrier.wait(2)
        responses.append(webapp.app.test_client().patch("/api/device-exclusions", json={"exclude": [dev_id]}))

    threads = [threading.Thread(target=exclude, args=(dev_id,)) for dev_id in ("plug", "lamp")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(3)
    assert [response.status_code for response in responses] == [200, 200]
    final = webapp.app.test_client().get("/api/device-exclusions").json
    assert final["excluded_ids"] == ["lamp", "plug"] and final["revision"] == 2


def test_preferences_are_available_while_a_cloud_refresh_is_running(webapp, monkeypatch):
    client = _exclusion_logged_in(webapp, monkeypatch)
    started, release = threading.Event(), threading.Event()

    def blocking(*args):
        started.set()
        assert release.wait(3)
        return []

    monkeypatch.setattr(core, "devices_from_session", blocking)
    thread = threading.Thread(target=lambda: webapp.app.test_client().get("/api/devices?refresh=1"))
    thread.start()
    assert started.wait(2)
    try:
        assert client.get("/api/device-exclusions").status_code == 200
        assert client.patch("/api/device-exclusions", json={"exclude": ["plug"]}).status_code == 200
    finally:
        release.set()
        thread.join(3)


def test_logout_cannot_race_a_preference_save_into_a_new_account(webapp, monkeypatch):
    client = _exclusion_logged_in(webapp, monkeypatch)
    saving, release = threading.Event(), threading.Event()
    original_update = webapp.state.preferences.update

    def blocking_update(*args, **kwargs):
        saving.set()
        assert release.wait(3)
        return original_update(*args, **kwargs)

    monkeypatch.setattr(webapp.state.preferences, "update", blocking_update)
    results = {}
    writer = threading.Thread(target=lambda: results.update(save=webapp.app.test_client().patch(
        "/api/device-exclusions", json={"exclude": ["plug"]})))
    writer.start()
    assert saving.wait(2)
    logout_done = threading.Event()

    def logout():
        results["logout"] = webapp.app.test_client().post("/api/logout")
        logout_done.set()

    transition = threading.Thread(target=logout)
    transition.start()
    assert not logout_done.wait(0.05)
    release.set()
    writer.join(3)
    transition.join(3)
    assert results["save"].status_code == 200 and results["logout"].status_code == 200
    assert client.get("/api/device-exclusions").status_code == 401
    client = _exclusion_logged_in(webapp, monkeypatch, dict(PREFERENCE_SESSION, user_code="account-b"))
    assert client.get("/api/device-exclusions").json["excluded_ids"] == []
    client = _exclusion_logged_in(webapp, monkeypatch)
    assert client.get("/api/device-exclusions").json["excluded_ids"] == ["plug"]


def test_an_inflight_login_cannot_resurrect_a_logged_out_session(webapp, monkeypatch):
    started, release = threading.Event(), threading.Event()

    def blocking_login(*args):
        started.set()
        assert release.wait(3)
        return dict(PREFERENCE_SESSION)

    monkeypatch.setattr(core, "poll_login", blocking_login)
    with webapp.state.pending_lock:
        webapp.state.pending["token"] = {"user_code": "account-a", "created_at": time.time()}
    responses = []
    thread = threading.Thread(target=lambda: responses.append(webapp.app.test_client().post(
        "/api/login/poll", json={"token": "token"})))
    thread.start()
    assert started.wait(2)
    assert webapp.app.test_client().post("/api/logout").status_code == 200
    release.set()
    thread.join(3)
    assert responses[0].status_code == 409
    assert not Path(webapp.settings.SESSION_FILE).exists()


def test_real_qr_relogin_retains_only_the_same_accounts_preferences(webapp, monkeypatch):
    client = _exclusion_logged_in(webapp, monkeypatch)
    saved = client.patch("/api/device-exclusions", json={"exclude": ["plug"]}).json
    sessions = [dict(PREFERENCE_SESSION, terminal_id="qr-terminal"),
                dict(PREFERENCE_SESSION, user_code="account-b")]

    for index, session in enumerate(sessions):
        monkeypatch.setattr(core, "poll_login", lambda *args: session)
        token = f"token-{index}"
        with webapp.state.pending_lock:
            webapp.state.pending[token] = {"user_code": session["user_code"], "created_at": time.time()}
        assert client.post("/api/login/poll", json={"token": token}).json == {"status": "confirmed"}
        assert client.get("/api/device-exclusions").json["excluded_ids"] == (["plug"] if index == 0 else [])
    assert webapp.state.preferences.get(saved["account_id"]) == saved


def test_logout_waits_for_sdk_token_save_then_removes_the_old_session(webapp, monkeypatch):
    _exclusion_logged_in(webapp, monkeypatch)
    fetching, release, logged_out = threading.Event(), threading.Event(), threading.Event()
    responses = []

    def sdk_refresh(session, path):
        fetching.set()
        assert release.wait(3)
        core.save_session(path, dict(session, token_info={"access_token": "renewed"}))
        return []

    monkeypatch.setattr(core, "devices_from_session", sdk_refresh)
    ended = []
    monkeypatch.setattr(core, "revoke_session", lambda session: ended.append(session["token_info"]) or True)
    fetch = threading.Thread(target=lambda: responses.append(webapp.app.test_client().get("/api/devices?refresh=1")))
    fetch.start()
    assert fetching.wait(2)

    def logout():
        responses.append(webapp.app.test_client().post("/api/logout"))
        logged_out.set()

    transition = threading.Thread(target=logout)
    transition.start()
    assert not logged_out.wait(0.05)
    release.set()
    fetch.join(3)
    transition.join(3)
    assert len(responses) == 2 and all(response.status_code == 200 for response in responses)
    assert not Path(webapp.settings.SESSION_FILE).exists()
    assert ended == [{"access_token": "renewed"}], "Tuya is asked to end the token it still honours"
    assert webapp.app.test_client().get("/api/device-exclusions").status_code == 401


def test_restore_all_clears_large_sets_without_a_device_snapshot_or_cloud(webapp, monkeypatch):
    client = _exclusion_logged_in(webapp, monkeypatch, load_devices=False)
    digest = client.get("/api/device-exclusions").json["account_id"]
    webapp.state.preferences.update(digest, exclude=[f"device-{number}" for number in range(2100)])
    monkeypatch.setattr(core, "devices_from_session", _cloud_unavailable)
    result = client.patch("/api/device-exclusions", json={"restore_all": True, "account_id": digest})
    assert result.status_code == 200
    assert result.json == {"excluded_ids": [], "revision": 2, "account_id": digest}
    assert client.patch("/api/device-exclusions", json={"restore_all": True}).json == result.json


def test_lan_response_identifies_its_account_for_client_snapshot_pairing(webapp, monkeypatch):
    client = _exclusion_logged_in(webapp, monkeypatch)
    account_a = client.get("/api/device-exclusions").json["account_id"]
    assert client.get("/api/lan").json["account_id"] == account_a
    client = _exclusion_logged_in(webapp, monkeypatch, dict(PREFERENCE_SESSION, user_code="account-b"))
    account_b = client.get("/api/devices").json["account_id"]
    response = client.get("/api/lan")
    assert response.json["account_id"] == account_b and account_b != account_a


def test_scan_mutations_check_account_and_return_account_context(webapp, monkeypatch):
    client = _exclusion_logged_in(webapp, monkeypatch)
    digest = client.get("/api/device-exclusions").json["account_id"]
    gate = threading.Event()
    fake = FakeScan({}, gate=gate)
    monkeypatch.setattr(lan_scan, "scan", fake)
    response = client.post("/api/lan/scan", json={"targets": "10.0.0.1", "account_id": "stale-account"})
    assert response.status_code == 409 and response.json["error"] == "account_changed"
    assert fake.calls == []
    started = client.post("/api/lan/scan", json={"targets": "10.0.0.1", "account_id": digest})
    try:
        assert started.status_code == 202 and started.json["account_id"] == digest
        progress = client.get("/api/lan/scan")
        assert progress.json["account_id"] == digest
        job = webapp.state.lan_job
        refusal = client.delete("/api/lan/scan", json={"account_id": "stale-account"})
        assert refusal.status_code == 409 and refusal.json["error"] == "account_changed"
        assert not job["cancel"].is_set()
        cancelled = client.delete("/api/lan/scan", json={"account_id": digest})
        assert cancelled.status_code == 200 and cancelled.json["account_id"] == digest
        assert job["cancel"].is_set()
    finally:
        gate.set()
        _wait_for_job(client)


def test_scan_preparation_rechecks_account_before_registering_a_job(webapp, monkeypatch):
    client = _exclusion_logged_in(webapp, monkeypatch)
    digest = client.get("/api/device-exclusions").json["account_id"]
    fake = FakeScan({})
    monkeypatch.setattr(lan_scan, "scan", fake)

    def switch_account():
        with webapp.state.account_lock:
            core.save_session(webapp.settings.SESSION_FILE, dict(PREFERENCE_SESSION, user_code="account-b"))

    monkeypatch.setattr(lan_scan, "require_scanner", switch_account)
    response = client.post("/api/lan/scan", json={"targets": "10.0.0.1", "account_id": digest})
    assert response.status_code == 409 and response.json["error"] == "account_changed"
    assert webapp.state.lan_job is None and fake.calls == []


def _devices_with_homes(webapp):
    return core.Devices([
        {"id": "plug", "name": "Plug", "local_key": "plug-key", "owner_id": "not-a-home"},
        {"id": "lamp", "name": "Lamp", "local_key": "lamp-key"}],
        homes=[{"id": 101, "name": "Main home"}, {"id": "202", "name": "Other home"},
               {"id": "303", "name": "Empty home"}],
        home_ids={"plug": [101, "202"], "lamp": ["202"]})


def test_devices_adds_authoritative_home_memberships_and_keeps_full_snapshot(webapp, monkeypatch):
    client = _exclusion_logged_in(webapp, monkeypatch, load_devices=False)
    fetched = _devices_with_homes(webapp)
    monkeypatch.setattr(core, "devices_from_session", lambda *args: fetched)
    response = client.get("/api/devices")

    assert response.status_code == 200
    assert response.json["homes"] == [{"id": "101", "name": "Main home"},
        {"id": "202", "name": "Other home"}, {"id": "303", "name": "Empty home"}]
    plug, lamp = response.json["devices"]
    assert plug["home_ids"] == ["101", "202"] and plug["home_names"] == ["Main home", "Other home"]
    assert lamp["home_ids"] == ["202"] and lamp["home_names"] == ["Other home"]
    assert "home_ids" not in fetched[0], "web overlays leave source device records unchanged"
    assert [device["id"] for device in caches.session_devices(PREFERENCE_SESSION)] == ["plug", "lamp"]
    assert client.patch("/api/device-exclusions", json={"exclude": ["plug"]}).status_code == 200
    assert len(client.get("/api/devices").json["devices"]) == 2


def test_home_metadata_survives_cache_hits_and_restart(webapp, monkeypatch):
    client = _exclusion_logged_in(webapp, monkeypatch, load_devices=False)
    fetched = _devices_with_homes(webapp)
    calls = []

    def fetch(*args):
        calls.append(1)
        return fetched

    monkeypatch.setattr(core, "devices_from_session", fetch)
    first = client.get("/api/devices")
    assert client.get("/api/devices").json == first.json
    restarted = _restart(webapp)
    assert restarted.app.test_client().get("/api/devices").json == first.json
    assert calls == [1]


def test_failed_home_refresh_retains_the_complete_cached_membership(webapp, monkeypatch):
    client = _exclusion_logged_in(webapp, monkeypatch, load_devices=False)
    monkeypatch.setattr(core, "devices_from_session", lambda *args: _devices_with_homes(webapp))
    first = client.get("/api/devices").json

    def failed_fetch(*args):
        raise RuntimeError("Home device request failed")

    monkeypatch.setattr(core, "devices_from_session", failed_fetch)
    response = client.get("/api/devices?refresh=1")
    assert response.status_code == 200 and response.json["stale"] is True
    assert response.json["homes"] == first["homes"] and response.json["devices"] == first["devices"]
    assert response.json["refresh_failed"] is True


def test_old_cached_lists_have_no_home_metadata_until_explicit_refresh(webapp, monkeypatch):
    client = _exclusion_logged_in(webapp, monkeypatch)
    old = client.get("/api/devices").json
    assert "homes" not in old and all("home_ids" not in d for d in old["devices"])
    monkeypatch.setattr(core, "devices_from_session", lambda *args: _devices_with_homes(webapp))
    assert client.get("/api/devices").json == old
    refreshed = client.get("/api/devices?refresh=1").json
    assert len(refreshed["homes"]) == 3
    assert all(device["home_ids"] for device in refreshed["devices"])
    assert "changes" not in refreshed, "adding home metadata does not invent device changes"


def test_known_empty_homes_are_distinct_from_unavailable_home_metadata(webapp, monkeypatch):
    client = _exclusion_logged_in(webapp, monkeypatch, load_devices=False)
    monkeypatch.setattr(core, "devices_from_session", lambda *args: core.Devices(
        [], homes=[{"id": "empty", "name": "An empty home"}]))
    response = client.get("/api/devices").json
    assert response["devices"] == [] and response["homes"] == [{"id": "empty", "name": "An empty home"}]
    monkeypatch.setattr(core, "devices_from_session", lambda *args: core.Devices([]))
    refreshed = client.get("/api/devices?refresh=1").json
    assert refreshed["devices"] == [] and refreshed["homes"] == []


def _devices_with_rooms(webapp):
    fetched = _devices_with_homes(webapp)
    return core.Devices(list(fetched) + [{"id": "sensor", "name": "Sensor"}],
        homes=fetched.homes, home_ids=fetched.home_ids,
        device_rooms={"plug": {"id": 123, "name": "Kitchen", "display_order": 2}, "lamp": None})


def test_rooms_distinguish_assigned_unassigned_and_failed_lookups_without_mutating_source(webapp, monkeypatch):
    client = _exclusion_logged_in(webapp, monkeypatch, load_devices=False)
    fetched = _devices_with_rooms(webapp)
    monkeypatch.setattr(core, "devices_from_session", lambda *args: fetched)

    body = client.get("/api/devices").json

    assert body["rooms_loaded"] is True
    plug, lamp, sensor = body["devices"]
    assert (plug["room_status"], plug["room_id"], plug["room_name"], plug["room_display_order"]) == (
        "assigned", "123", "Kitchen", 2)
    assert lamp["room_status"] == "unassigned" and lamp["room_id"] is None
    assert sensor["room_status"] == "unknown" and "room_id" not in sensor
    assert all("room_status" not in device for device in fetched)
    assert client.patch("/api/device-exclusions", json={"exclude": ["plug"]}).status_code == 200
    assert len(client.get("/api/devices").json["devices"]) == 3
    assert len(caches.session_devices(PREFERENCE_SESSION)) == 3, "room filters cannot change scan inputs"


def test_rooms_survive_cache_hits_restart_and_failed_refresh_without_new_lookups(webapp, monkeypatch):
    client = _exclusion_logged_in(webapp, monkeypatch, load_devices=False)
    calls = []

    def fetch(*args):
        calls.append(1)
        return _devices_with_rooms(webapp)

    monkeypatch.setattr(core, "devices_from_session", fetch)
    first = client.get("/api/devices").json
    assert client.get("/api/devices").json == first
    restarted = _restart(webapp)
    assert restarted.app.test_client().get("/api/devices").json == first
    assert calls == [1]

    def fail(*args):
        raise RuntimeError("Tuya offline")

    monkeypatch.setattr(core, "devices_from_session", fail)
    snapshot = restarted.app.test_client().get("/api/devices?refresh=1").json
    assert snapshot["stale"] is True and snapshot["refresh_failed"] is True
    assert snapshot["rooms_loaded"] is True and snapshot["devices"] == first["devices"]


def test_legacy_home_cache_needs_explicit_refresh_for_rooms_without_inventing_changes(webapp, monkeypatch):
    client = _exclusion_logged_in(webapp, monkeypatch, load_devices=False)
    fetched = _devices_with_homes(webapp)
    monkeypatch.setattr(core, "devices_from_session", lambda *args: fetched)
    first = client.get("/api/devices").json
    assert "rooms_loaded" not in first and all("room_status" not in device for device in first["devices"])
    enriched = core.Devices(fetched, homes=fetched.homes, home_ids=fetched.home_ids,
        device_rooms={"plug": {"id": "123", "name": "Kitchen"}, "lamp": None})
    monkeypatch.setattr(core, "devices_from_session", lambda *args: enriched)
    assert client.get("/api/devices").json == first

    refreshed = client.get("/api/devices?refresh=1").json

    assert refreshed["rooms_loaded"] is True
    assert "changes" not in refreshed, "room enrichment alone must not report key/device changes"
