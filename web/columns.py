"""Which columns of the device table are hidden. It is kept here, so every browser shows the same ones.

This is how the table looks, not account data: one choice for the whole app,
which outlives a logout. Nothing else depends on it, so a file that can't be
read counts as no hidden columns.
"""

import json
import threading

from flask import Blueprint, jsonify

import tuya_devices as core
from web import common, settings

blueprint = Blueprint("columns", __name__)

# The columns that can be hidden, by their keys in static/js/features/devices.js. The name always shows.
OPTIONAL = ("online", "id", "local_key", "local_ip", "protocol_version",
            "product_id", "product_name", "update_time")
_lock = threading.Lock()   # around each read, change and write


def _saved():
    try:
        with open(settings.TABLE_COLUMNS_FILE, encoding="utf-8") as file:
            hidden = json.load(file)["hidden"]
    except (OSError, ValueError, LookupError, TypeError, RecursionError):
        return set()
    return {name for name in OPTIONAL if name in hidden} if isinstance(hidden, list) else set()


def _view(hidden):
    return jsonify({"hidden": [name for name in OPTIONAL if name in hidden]})


@blueprint.before_request
def _require_login():
    if not core.load_session(settings.SESSION_FILE):
        return jsonify({"error": "not_logged_in"}), 401
    return None


@blueprint.get("/api/table-columns")
def table_columns():
    with _lock:
        return _view(_saved())


@blueprint.patch("/api/table-columns")
def change_table_columns():
    """Takes what changed, not the whole list, so two browsers don't undo each other's changes."""
    data = common.json_object()
    hide, show = data.get("hide", []), data.get("show", [])
    if (not data or set(data) - {"hide", "show"}
            or any(not isinstance(names, list) or any(name not in OPTIONAL for name in names)
                   for names in (hide, show))
            or set(hide) & set(show)):
        return jsonify({"error": "invalid_columns"}), 400
    with _lock:
        saved = _saved()
        hidden = (saved | set(hide)) - set(show)
        if hidden != saved:
            try:
                core.atomic_write(settings.TABLE_COLUMNS_FILE,
                                  json.dumps({"hidden": sorted(hidden)}).encode("utf-8"), prefix=".columns-")
            except OSError:
                return jsonify({"error": "columns_not_saved"}), 503
        return _view(hidden)
