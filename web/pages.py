"""The page itself, its files at versioned addresses, the app icon, and update checks."""

import hashlib
import os
import re
from pathlib import Path

from flask import (Blueprint, current_app, jsonify, make_response, render_template, request, send_file,
                   send_from_directory)

import lan_scan
import support_report
from web import settings, state

blueprint = Blueprint("pages", __name__)

APP_ICON = Path(__file__).resolve().parents[1] / "tuya_local_key" / "icon.png"

# A year: a file at a versioned address never changes, so a browser need not ask again.
ASSET_MAX_AGE_SECONDS = 365 * 24 * 60 * 60
_assets_seen = None   # (the folder, each file's path, size and time, the version they hash to)


def assets_version(folder):
    """A name for the files under the static folder as they are now.

    The page links every file under this name, so a changed file gets a new
    address and a browser can keep what it has without asking again. Every call
    looks at the files, so an edit made while the app runs shows on reload and
    is never kept under the old name. Their contents are hashed once, and again
    only when one of them changed.
    """
    global _assets_seen
    listed = []
    for parent, _, names in os.walk(folder):
        for name in names:
            path = os.path.join(parent, name)
            stat = os.stat(path)
            listed.append((os.path.relpath(path, folder), stat.st_size, stat.st_mtime_ns))
    listed.sort()
    if _assets_seen is None or _assets_seen[:2] != (folder, listed):
        digest = hashlib.sha256()
        for name, _, _ in listed:
            content = Path(folder, name).read_bytes()
            digest.update(f"{Path(name).as_posix()}\0{len(content)}\0".encode() + content)
        _assets_seen = (folder, listed, digest.hexdigest()[:16])
    return _assets_seen[2]


@blueprint.get("/")
def index():
    version = support_report.app_version()
    release_version = re.sub(r"^(\d+\.\d+)\.0$", r"\1", version)
    response = make_response(render_template(
        "index.html", gateway_categories=sorted(lan_scan.GATEWAY_CATEGORIES),
        app_version=version, app_release_tag="v" + release_version,
        check_for_updates=settings.CHECK_FOR_UPDATES, history_enabled=settings.CHANGE_HISTORY,
        assets="assets/" + assets_version(current_app.static_folder)))
    # The page names the current files, so it is the one thing always asked for again.
    response.headers["Cache-Control"] = "no-cache"
    return response


@blueprint.get("/assets/<version>/<path:filename>")
def versioned_asset(version, filename):
    """A file under the static folder, at the address the page gave it."""
    folder = current_app.static_folder
    current = version == assets_version(folder)
    response = send_from_directory(folder, filename,
                                   max_age=ASSET_MAX_AGE_SECONDS if current else None)
    if current:
        response.cache_control.immutable = True
        # Not for a shared cache: the app may sit behind a login.
        response.cache_control.public = False
        response.cache_control.private = True
    return response


@blueprint.get("/icon.png")
def app_icon():
    return send_file(APP_ICON, mimetype="image/png", max_age=86400)


@blueprint.get("/api/updates")
def update_status():
    return _update_status(manual=False)


@blueprint.post("/api/updates/check")
def check_updates_manually():
    return _update_status(manual=True)


def _update_status(manual):
    if not settings.CHECK_FOR_UPDATES:
        return jsonify({"enabled": False, "available": False, "status": "disabled"})
    token = os.environ.get("SUPERVISOR_TOKEN") or os.environ.get("HASSIO_TOKEN")
    home_assistant = bool(token or request.headers.get("X-Ingress-Path"))
    return jsonify(state.update_checker.status(support_report.app_version(), home_assistant=home_assistant,
                                               supervisor_token=token, manual=manual))
