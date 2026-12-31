"""How the app is configured: Home Assistant's options.json first, then environment variables.

app.py calls load() as it starts, and so does a test that reloads app after
changing the environment. Read each setting as settings.NAME where it is used,
never by importing the name, so a reload or a test's change reaches it.
"""

import json
import os
from pathlib import Path

OFF = {"off", "0", "false", "no"}
DEVICE_CACHE_TTL_SECONDS = 3 * 24 * 60 * 60
PENDING_LOGIN_TTL_SECONDS = 180
MAX_EXCLUSION_REQUEST_BYTES = 256 * 1024
MAX_EXCLUSION_BATCH = 2000


def _options(path):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return {}


def load():
    """Read every setting into this module."""
    global SESSION_FILE, OPTIONS_FILE, QR_SCHEME, LAN_SUBNET, AUTH_USERNAME, AUTH_PASSWORD
    global CHECK_FOR_UPDATES, DEVICE_CACHE_PERSIST, CHANGE_HISTORY, HISTORY_RETENTION_DAYS
    global DEVICE_CACHE_FILE, DEVICE_CACHE_KEY_FILE, LAN_CACHE_FILE, DEVICE_PREFERENCES_FILE
    global TABLE_COLUMNS_FILE, UPDATE_CACHE_FILE, HISTORY_FILE, HISTORY_KEY_FILE

    SESSION_FILE = os.environ.get(
        "SESSION_FILE", os.path.expanduser("~/.config/tuya-smartlife/session.json")
    )
    OPTIONS_FILE = Path(os.environ.get("HASS_OPTIONS_FILE", "/data/options.json"))
    options = _options(OPTIONS_FILE)

    def setting(name, default=""):
        """HA's options.json (if present) wins over the env var."""
        value = options.get(name)
        if value is None or value == "":
            value = options.get(name.lower())
        return str(value).strip() if value is not None and value != "" else os.environ.get(name, default)

    QR_SCHEME = setting("QR_SCHEME", "smartlife")
    LAN_SUBNET = setting("LAN_SUBNET")
    AUTH_USERNAME = setting("AUTH_USERNAME")
    AUTH_PASSWORD = setting("AUTH_PASSWORD")
    CHECK_FOR_UPDATES = setting("CHECK_FOR_UPDATES", "true").strip().lower() not in OFF

    session_dir = os.path.dirname(SESSION_FILE) or "."
    DEVICE_CACHE_FILE = os.environ.get(
        "DEVICE_CACHE_FILE", os.path.join(session_dir, "devices.cache")
    )
    DEVICE_CACHE_KEY_FILE = os.environ.get(
        "DEVICE_CACHE_KEY_FILE", os.path.join(session_dir, "cache.key")
    )
    LAN_CACHE_FILE = os.environ.get(
        "LAN_CACHE_FILE", os.path.join(session_dir, "lan.cache")
    )
    DEVICE_PREFERENCES_FILE = os.environ.get(
        "DEVICE_PREFERENCES_FILE", os.path.join(session_dir, "device-preferences.json")
    )
    TABLE_COLUMNS_FILE = os.environ.get("TABLE_COLUMNS_FILE", os.path.join(session_dir, "table-columns.json"))
    UPDATE_CACHE_FILE = os.environ.get("UPDATE_CACHE_FILE", os.path.join(session_dir, "update-check.json"))
    DEVICE_CACHE_PERSIST = setting("DEVICE_CACHE", "on").lower() not in OFF
    history_setting = setting("CHANGE_HISTORY", "on").strip().lower()
    CHANGE_HISTORY = history_setting not in OFF
    try:
        HISTORY_RETENTION_DAYS = int(setting("HISTORY_RETENTION_DAYS", "90"))
    except ValueError:
        HISTORY_RETENTION_DAYS = 0  # reported by the store; never erase on bad configuration
    if history_setting not in {"", "on", "off", "0", "1", "false", "true", "no", "yes"}:
        HISTORY_RETENTION_DAYS = 0
    HISTORY_FILE = os.environ.get("HISTORY_FILE", os.path.join(session_dir, "change-history.enc"))
    HISTORY_KEY_FILE = os.environ.get("HISTORY_KEY_FILE", os.path.join(session_dir, "history.key"))
