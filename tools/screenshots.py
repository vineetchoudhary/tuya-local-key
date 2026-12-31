#!/usr/bin/env python3
"""Regenerate the README and documentation screenshots in docs/screenshots/.

    python -m pip install -r requirements-dev.txt
    python -m playwright install chromium        # or have Edge/Chrome installed

    python tools/screenshots.py                  # all of them
    python tools/screenshots.py filter details   # just these two

Runs the real app against the fake account in tools/demo_fleet.py, drives it
with Playwright, and writes a light and a dark PNG per shot. Both themes come
from the same run, so the pair always shows the same state.

Nothing here reaches the network and no real session is touched: the session
file lives in a temp directory and the two Tuya calls the UI can make are
stubbed. Run it after UI changes to refresh the previews.
"""

import argparse
import copy
import importlib
import json
import os
import shutil
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tools")]

import demo_fleet                                                    # noqa: E402
import device_cache                                                  # noqa: E402
import device_values                                                 # noqa: E402
import lan_scan                                                      # noqa: E402
import support_report                                                # noqa: E402
import tuya_devices as core                                          # noqa: E402
import updates                                                       # noqa: E402
from playwright.sync_api import Error as PlaywrightError             # noqa: E402
from playwright.sync_api import sync_playwright                      # noqa: E402
from web import caches, common                                       # noqa: E402
from werkzeug.serving import make_server                             # noqa: E402

OUT_DIR = os.path.join(ROOT, "docs", "screenshots")
WIDTH, HEIGHT = 1440, 1000
TIMEZONE = "Asia/Kolkata"           # fixed, so the rendered times never move
BROWSER_CHANNELS = (None, "msedge", "chrome")   # None = playwright's own Chromium

DEMO_USER_CODE = "abcdef123456"
DEMO_QR_TOKEN = "demo0000-0000-4000-8000-000000000000"

# The hero crop: the header and the top of the device list, in a narrower window.
HERO_WIDTH, HERO_HEIGHT = 1120, 560
# The column picker and the part of the table it opens over.
COLUMNS_WIDTH = 560
# Breathing room under the last panel row, so it is not flush with the frame.
PANEL_TAIL = 28
# Enough of the table under the change summary to show the badged rows.
CHANGES_ROWS = 13
# The same for the scan: the summary, the scan box and the first rows under them.
SCAN_ROWS = 8
# Change history: a baseline, then Bedroom Plug 02's re-pair shows up as a new
# key in a refresh and a new IP in a scan. Fixed times, so the entries never move.
HISTORY_STARTED = demo_fleet.UPDATED - 10 * 86400       # the first list and scan
HISTORY_KEY_CHANGED = demo_fleet.UPDATED - 2 * 86400    # a refresh after the re-pair
HISTORY_MOVED = demo_fleet.LAN_CHECKED                  # a scan finds the new IP
HISTORY_NEW_IP = "192.168.2.86"


def changed_fleet():
    """What a later refresh returns: one key rotated, one of each other change.

    The new device is spliced in near the top rather than appended, so its badge
    lands in frame; Tuya does not promise an order anyway.
    """
    devices = copy.deepcopy(demo_fleet.fleet())
    devices[1].local_key = "3vps@n2FwxR8?df%"     # Bedroom Plug 02, re-paired
    devices[2].name = "Pantry Strip 03"           # was Kitchen Strip 03
    devices.pop(8)                                # Guest Room Strip 09, unpaired
    arrived = demo_fleet.device(61)
    arrived.name = "Study Desk Lamp 61"
    arrived.update_time = demo_fleet.UPDATED + demo_fleet.UPDATE_STEP
    devices.insert(4, arrived)
    return devices


class Fixture:
    """The app under a real HTTP server, with the levers a shot needs."""

    def __init__(self, tmp):
        self.session_file = os.path.join(tmp, "session.json")
        os.environ.update(SESSION_FILE=self.session_file,
                          CHECK_FOR_UPDATES="true",
                          HASS_OPTIONS_FILE=os.path.join(tmp, "no-options.json"))
        for name in ("AUTH_USERNAME", "AUTH_PASSWORD"):
            os.environ.pop(name, None)

        import app
        self.app = importlib.reload(app)     # picks up the env above
        self.serve(demo_fleet.fleet())
        core.devices_from_session = lambda session, path: self._devices
        core.mint_qr_token = lambda user_code: DEMO_QR_TOKEN
        core.poll_login = lambda token, user_code: None   # stays pending
        lan_scan.scan = self._scan
        self._moved = {}
        device_values.read = self._read
        self.app.state.update_checker.status = lambda current_version, **kwargs: {
            "current_version": current_version, "available": False, "check_after_seconds": 86400,
            "status": "ok", "last_check_succeeded": True,
        }

        self._server = make_server("127.0.0.1", 0, self.app.app, threaded=True)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        self.url = f"http://127.0.0.1:{self._server.server_port}/"

    def serve(self, devices):
        self._devices = devices

    def log_in(self):
        with open(self.session_file, "w") as fh:
            json.dump({"client_id": "demo", "user_code": DEMO_USER_CODE,
                       "terminal_id": "terminal", "endpoint": "https://example.test",
                       "token_info": {"access_token": "demo"}}, fh)

    def log_out(self):
        try:
            os.remove(self.session_file)
        except OSError:
            pass

    def forget_devices(self):
        """Drop both caches, so the next list is a first list with no summary."""
        state, settings = self.app.state, self.app.settings
        with state.devices_fetch_lock:
            with state.devices_cache_lock:
                state.devices_cache = None
                state.devices_cache_loaded = True
        caches.clear_lan()
        device_cache.clear(settings.DEVICE_CACHE_FILE,
                           settings.DEVICE_CACHE_KEY_FILE,
                           settings.LAN_CACHE_FILE)
        if os.path.exists(settings.TABLE_COLUMNS_FILE):     # every shot starts with all columns
            os.remove(settings.TABLE_COLUMNS_FILE)

    def remember_scan(self):
        """Store a finished scan, as if one ran earlier: results, no notice."""
        with open(self.session_file) as fh:
            key = common.session_cache_key(json.load(fh))
        with self.app.state.lan_lock:
            caches.save_lan(key, {
                "results": demo_fleet.lan_results(), "summary": None,
                "targets": demo_fleet.LAN_SUBNET, "changes": None, "changes_at": None,
            })

    def history_at(self, when):
        """Record change history as if it were this time."""
        self.app.state.history_store.clock = lambda: when

    def scan_now(self, page, moved=None):
        """Run a scan the way Scan network does, and wait until it is saved.

        moved: {device id: result fields} that this scan alone reports.
        """
        self._moved = moved or {}
        try:
            response = page.request.post(self.url + "api/lan/scan", data={"targets": demo_fleet.LAN_SUBNET})
            assert response.status == 202, response.text()
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                job = page.request.get(self.url + "api/lan/scan").json()["job"]
                if job and job["state"] != "running":
                    assert job["state"] == "done", job
                    return
                time.sleep(0.05)
            raise AssertionError("the demo scan did not finish")
        finally:
            self._moved = {}

    def _scan(self, targets, devices, known, progress=None, cancel=None, only=None, routers=None):
        results = demo_fleet.lan_results()
        for device_id, fields in self._moved.items():
            results[device_id].update(fields)
        checked_at = time.time()
        for result in results.values():
            result["checked_at"] = checked_at
        summary = demo_fleet.lan_summary(results)
        summary["finished_at"] = checked_at
        return {"results": results, "summary": summary}

    def _read(self, context):
        return {"status": "ok", "read_at": self.app.state.devices_cache["cached_at"] + 1,
                "dps": {"1": True, "9": 0, "19": 785, "20": 3410, "21": 2302, "22": 1284}}

    def close(self):
        self._server.shutdown()
        self._thread.join(5)


# --- the shots ---------------------------------------------------------------
# Each takes the page and the fixture, leaves the UI in the state to capture,
# and returns the keyword arguments to screenshot it with.

def open_list(page, fx, scanned=True):
    """Log in and land on the device table, local keys revealed."""
    fx.log_in()
    fx.serve(demo_fleet.fleet())
    fx.forget_devices()
    if scanned:
        fx.remember_scan()
    page.goto(fx.url, wait_until="networkidle")
    page.wait_for_selector("#rows tr")
    page.click("#thead [data-key-toggle]")


def shot_login(page, fx):
    fx.log_out()
    page.goto(fx.url, wait_until="networkidle")
    page.wait_for_selector("#login:not(.hidden)")
    return {}


def shot_qr_login(page, fx):
    fx.log_out()
    page.goto(fx.url, wait_until="networkidle")
    page.fill("#usercode", DEMO_USER_CODE)
    page.click("#startBtn")
    page.wait_for_selector("#qr:not(.hidden)")
    page.wait_for_function("document.getElementById('qrImg').complete")
    return {}


def shot_devices(page, fx):
    open_list(page, fx)
    return {"full_page": True}


def shot_header_devices(page, fx):
    # A window the width of the crop, so the header's actions are in frame.
    page.set_viewport_size({"width": HERO_WIDTH, "height": HEIGHT})
    open_list(page, fx)
    return {"clip": {"x": 0, "y": 0, "width": HERO_WIDTH, "height": HERO_HEIGHT}}


def shot_columns(page, fx):
    # The end of the table's heading, close enough to read, with two columns hidden.
    page.set_viewport_size({"width": HERO_WIDTH, "height": HERO_HEIGHT})
    open_list(page, fx)
    page.click("#columnsBtn")
    for title in ("Product ID", "Product Name"):
        with page.expect_response("**/api/table-columns"):
            page.locator("#columnChoices").get_by_label(title, exact=True).uncheck()
    table, picker = page.locator("#tableScroll").bounding_box(), page.locator("#columnsPopover").bounding_box()
    top, bottom = round(table["y"]) - 14, round(picker["y"] + picker["height"]) + 24
    return {"clip": {"x": HERO_WIDTH - COLUMNS_WIDTH, "y": top, "width": COLUMNS_WIDTH, "height": bottom - top}}


def demo_update():
    version = support_report.app_version()
    major, minor, _ = updates.version_parts(version)
    latest = f"{major}.{minor + 1}"
    return {
        "available": True, "current_version": version, "latest_version": latest,
        "installation": "standalone", "check_after_seconds": 86400,
        "update_url": f"https://github.com/vineetchoudhary/tuya-local-key/releases/tag/v{latest}",
        "status": "ok", "last_check_succeeded": True,
    }


def shot_header_update(page, fx):
    page.route("**/api/updates", lambda route: route.fulfill(json=demo_update()))
    options = shot_header_devices(page, fx)
    page.wait_for_selector("#updateBadge:not(.hidden)")
    return options


def shot_update_available(page, fx):
    page.route("**/api/updates/check", lambda route: route.fulfill(json=demo_update()))
    open_list(page, fx)
    page.click("#footerCheckUpdates")
    page.wait_for_selector("#updateDialog[open]")
    page.wait_for_selector("#updateDialogLink:not(.hidden)")
    return {"element": "#updateDialog"}


def shot_no_updates(page, fx):
    open_list(page, fx)
    page.click("#footerCheckUpdates")
    page.wait_for_selector("#updateDialog[open]")
    page.wait_for_selector("#updateDialogTitle:text-is('No updates available')")
    return {"element": "#updateDialog"}


def shot_filter(page, fx):
    open_list(page, fx)
    page.fill("#filter", "plug")
    page.wait_for_function("document.querySelectorAll('#rows tr').length === 10")
    return {}


def open_device_panel(page):
    # The name cell, not the row: a click on the key column is a copy, not a row click.
    page.locator("#rows tr", has_text="Bedroom Plug 02").locator("td").first.click()
    page.wait_for_function("""() => {
        const panel = document.getElementById('panel');
        return panel.getAttribute('aria-hidden') === 'false' &&
            panel.getBoundingClientRect().right <= innerWidth + 0.5;
    }""")


def fit_panel(page, body_id, content=None):
    # The panel is a fixed, scrolling column: grow the window to fit it whole.
    # content names the last visible part when a hidden dialog follows it.
    height = page.evaluate("""([id, content]) => {
        const body = document.getElementById(id);
        const last = content ? body.querySelector(content) : body.lastElementChild;
        return Math.ceil(last.getBoundingClientRect().bottom +
            body.scrollTop + parseFloat(getComputedStyle(body).paddingBottom));
    }
    """, [body_id, content]) + PANEL_TAIL
    page.set_viewport_size({"width": WIDTH, "height": height})
    page.wait_for_timeout(300)      # panel and body width transitions settle
    body = page.locator(f"#{body_id}")
    assert body.evaluate("el => el.scrollHeight <= el.clientHeight"), "panel content must fit in the shot"
    assert body.evaluate("el => el.scrollWidth <= el.clientWidth"), "panel content must not overflow"


def panel_clip(page):
    box = page.locator("#panel").bounding_box()
    return {"clip": {key: round(value) for key, value in box.items()}}


def shot_details(page, fx):
    open_list(page, fx)
    open_device_panel(page)
    fit_panel(page, "menuBody")
    return panel_clip(page)


def shot_device_information(page, fx):
    open_list(page, fx)
    open_device_panel(page)
    page.click("#panelInfoOpen")
    fit_panel(page, "panelBody")
    return panel_clip(page)


def shot_raw_json(page, fx):
    open_list(page, fx)
    open_device_panel(page)
    page.click("#panelRawOpen")
    page.set_viewport_size({"width": WIDTH, "height": HEIGHT})
    return panel_clip(page)


def shot_current_values(page, fx):
    open_list(page, fx)
    open_device_panel(page)
    page.click("#panelValuesOpen")
    page.click("#valuesBody [data-values-action='read']")
    page.wait_for_selector("#valuesBody [data-values-action='read']:text-is('Read again')")
    page.click("#valuesBody .values-specs summary")
    fit_panel(page, "valuesBody")
    return panel_clip(page)


def shot_change_history(page, fx):
    fx.log_in()
    fx.serve(demo_fleet.fleet())
    fx.forget_devices()
    fx.app.state.history_store.purge()     # so the light and dark runs record the same entries
    refresh = fx.url + "api/devices?refresh=1"
    fx.history_at(HISTORY_STARTED)
    assert page.request.get(refresh).ok
    fx.scan_now(page)
    fx.history_at(HISTORY_KEY_CHANGED)
    fx.serve(changed_fleet())
    assert page.request.get(refresh).ok
    fx.history_at(HISTORY_MOVED)
    fx.scan_now(page, moved={demo_fleet.device_id(2): {"ip": HISTORY_NEW_IP}})
    page.goto(fx.url, wait_until="networkidle")
    page.wait_for_selector("#rows tr")
    open_device_panel(page)
    page.click("#panelHistoryOpen")
    page.wait_for_selector("#historyEntries .history-entry")
    page.click("#historyFilterOptions .history-filter-label")
    page.wait_for_selector("#historyFilters", state="visible")
    fit_panel(page, "historyBody", "#history")
    return panel_clip(page)


def fix_connection_panel(page, fx, step):
    open_list(page, fx, scanned=False)
    open_device_panel(page)
    page.click("#panelNetworkOpen")
    page.click("#networkBody [data-network-action='fix']")
    if step >= 1:
        page.click("#fixBody [data-fix-action='test']")
        page.wait_for_selector("#fixCheckIP")
    if step >= 2:
        device_id = demo_fleet.fleet()[1].id
        page.fill("#fixCheckIP", demo_fleet.lan_results()[device_id]["ip"])
        page.click("#fixBody [data-lan-check] button")
        page.wait_for_selector("#fixBody [data-fix-heading]:text-is('Connection checked')")
    fit_panel(page, "fixBody")
    return panel_clip(page)


def shot_fix_connection_details(page, fx):
    return fix_connection_panel(page, fx, 0)


def shot_fix_connection_test(page, fx):
    return fix_connection_panel(page, fx, 1)


def shot_fix_connection_result(page, fx):
    return fix_connection_panel(page, fx, 2)


def shot_support_report(page, fx):
    open_list(page, fx)
    open_device_panel(page)
    with page.expect_download() as downloaded:
        page.click("#panelSupportDownload")
    assert downloaded.value.failure() is None
    page.wait_for_selector("#menuBody [role='status']:text-is('Support report downloaded.')")
    fit_panel(page, "menuBody")
    return panel_clip(page)


def setup_panel(page, fx, tool):
    shot_scan(page, fx)
    open_device_panel(page)
    page.click("#panelSetupOpen")
    page.click(f"#setupBody [data-setup-tool='{tool}']")
    # Show the demo key explicitly; the panel's eye is separate from the table's.
    page.click("#setupBody [data-key-toggle]")
    if tool == "tinytuya":
        page.wait_for_selector("#setupBody [data-setup-snippet]")
    assert not page.locator("#setupBody [data-setup-readiness]").count()
    fit_panel(page, "setupBody")
    return panel_clip(page)


def shot_setup_tuya_local(page, fx):
    return setup_panel(page, fx, "tuya-local")


def shot_setup_localtuya(page, fx):
    return setup_panel(page, fx, "localtuya")


def shot_setup_tinytuya(page, fx):
    return setup_panel(page, fx, "tinytuya")


def shot_local_network(page, fx):
    # Exercise the scan flow so current-key verification comes from a check,
    # rather than presenting an older saved result as newly verified.
    shot_scan(page, fx)
    open_device_panel(page)
    page.click("#panelNetworkOpen")
    page.wait_for_selector("#networkBody [data-network-summary] h3:text-is('Connection checked')")
    fit_panel(page, "networkBody")
    return panel_clip(page)


def shot_scan(page, fx):
    open_list(page, fx, scanned=False)
    page.click("#scanBtn")
    page.fill("#scanTargets", demo_fleet.LAN_SUBNET)
    page.click("#scanStart")
    page.wait_for_selector("#lanSummaryNotice")
    page.wait_for_function("""async () => {
        const { isWatchingScan } = await import(new URL('features/network.js', document.querySelector('script[type=module]').src).href);
        return !isWatchingScan();
    }""")
    height = page.evaluate(
        "n => Math.round(document.querySelectorAll('#rows tr')[n - 1]"
        ".getBoundingClientRect().bottom)", SCAN_ROWS)
    return {"clip": {"x": 0, "y": 0, "width": WIDTH, "height": height}}


def shot_changes(page, fx):
    open_list(page, fx)
    fx.serve(changed_fleet())
    page.click("#refreshBtn")
    page.wait_for_selector("#changesNotice")
    # Cut on a row boundary, so the table runs off the frame cleanly.
    height = page.evaluate(
        "n => Math.round(document.querySelectorAll('#rows tr')[n - 1]"
        ".getBoundingClientRect().bottom)", CHANGES_ROWS)
    return {"clip": {"x": 0, "y": 0, "width": WIDTH, "height": height}}


SHOTS = {
    "login": shot_login,
    "qr-login": shot_qr_login,
    "devices": shot_devices,
    "columns": shot_columns,
    "header-devices": shot_header_devices,
    "header-update": shot_header_update,
    "update-available": shot_update_available,
    "no-updates": shot_no_updates,
    "changes": shot_changes,
    "scan": shot_scan,
    "details": shot_details,
    "device-information": shot_device_information,
    "raw-json": shot_raw_json,
    "setup-tuya-local": shot_setup_tuya_local,
    "setup-localtuya": shot_setup_localtuya,
    "setup-tinytuya": shot_setup_tinytuya,
    "local-network": shot_local_network,
    "fix-connection-details": shot_fix_connection_details,
    "fix-connection-test": shot_fix_connection_test,
    "fix-connection-result": shot_fix_connection_result,
    "current-values": shot_current_values,
    "change-history": shot_change_history,
    "support-report": shot_support_report,
    "filter": shot_filter,
}


def capture(browser, fx, name, scheme):
    context = browser.new_context(viewport={"width": WIDTH, "height": HEIGHT},
                                  timezone_id=TIMEZONE, color_scheme=scheme)
    try:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        options = SHOTS[name](page, fx)
        page.mouse.move(0, 0)
        page.evaluate("document.activeElement.blur()")
        path = os.path.join(OUT_DIR, f"{name}-{scheme}.png")
        element = options.pop("element", None)
        target = page.locator(element) if element else page
        target.screenshot(path=path, **options)
        assert not errors, f"{name} raised browser errors: {errors}"
        return path
    finally:
        context.close()


def launch(playwright):
    for channel in BROWSER_CHANNELS:
        try:
            return playwright.chromium.launch(channel=channel)
        except PlaywrightError:
            continue
    raise SystemExit("no Chromium-family browser: run `python -m playwright install chromium`")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("shots", nargs="*", metavar="SHOT",
                        help=f"shots to regenerate (default: all of {', '.join(SHOTS)})")
    names = parser.parse_args().shots or list(SHOTS)
    unknown = [name for name in names if name not in SHOTS]
    if unknown:
        parser.error(f"no such shot: {', '.join(unknown)}")

    os.makedirs(OUT_DIR, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="tuya-screenshots-")
    fx = Fixture(tmp)
    try:
        with sync_playwright() as playwright:
            browser = launch(playwright)
            try:
                for name in names:
                    for scheme in ("light", "dark"):
                        path = capture(browser, fx, name, scheme)
                        print(os.path.relpath(path, ROOT))
            finally:
                browser.close()
    finally:
        fx.close()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
