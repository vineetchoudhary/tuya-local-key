#!/usr/bin/env python3
"""
Web interface for tuya_devices — QR-login to Smart Life and list your devices.

This module builds the Flask app. The routes and the code they share live in
the web package, one module per area (see web/__init__.py).

Endpoints (JSON unless noted), by the module that serves them:

web/pages.py
  GET  /                    -> the single-page UI (HTML)
  GET  /api/updates         -> cached release status and installation-specific update link
  POST /api/updates/check   -> manually refresh release status
web/accounts.py
  GET  /api/state           -> {"logged_in": bool}
  POST /api/login/start     -> {"token", "qr"} (qr is a data: PNG) | {"error"}
  POST /api/login/poll      -> {"status": "pending"|"confirmed"|"expired"}
  POST /api/logout          -> {"ok": true, "revoked"?: bool}
web/devices.py
  GET  /api/devices         -> {"devices": [...], "cached_at": ts,
                                "changes"?: {...}, "stale"?: true} | 401/502 {"error"}
  GET/PATCH /api/device-exclusions -> {"excluded_ids": [...], "revision", "account_id"}
web/columns.py
  GET/PATCH /api/table-columns -> {"hidden": [...]}; PATCH takes {"hide"?: [...], "show"?: [...]}
web/lan.py
  GET  /api/lan             -> {"results", "summary", "changes", "changes_at",
                                "targets", "job"} | 401
  POST /api/lan/scan        -> 202 {"job"} for {"targets": "..."} or
                               {"device_id", "ip"?} | 400/401/404/409/503 {"error"}
  GET  /api/lan/scan        -> {"job": {...} | null}
  DELETE /api/lan/scan      -> {"ok": true}
  POST /api/lan/read        -> {"device_id", "status", "dps"?, "read_at"?}
web/support.py
  POST /api/support-report  -> {"report", "account_id"} for {"device_id", "account_id"?}
web/history.py
  GET  /api/history         -> saved events, filtered by device, change, source and dates
  DELETE /api/history      -> clear {"device_id", "account_id", "epoch"}, preserving other devices
  POST /api/history/reset  -> confirmed recovery of an unreadable journal
"""

import os

from flask import Flask

from web import accounts, columns, devices, history, lan, pages, security, settings, state, support

settings.load()
state.reset()

app = Flask(__name__)
# Keep core.web_dict()'s field order (name/id/local key first, specs last); the
# UI and the CSV export follow it.
app.json.sort_keys = False
# The web package logs to the "app" logger, which is this app's. Asking for
# app.logger gives it Flask's handler, as the first warning used to.
_ = app.logger
# Security first: its checks run before every other request handler.
for blueprint in (security.blueprint, pages.blueprint, accounts.blueprint, devices.blueprint,
                  columns.blueprint, history.blueprint, lan.blueprint, support.blueprint):
    app.register_blueprint(blueprint)


def run_dev_server():
    """Flask's development server, for working on the app from source.
    """
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "8000")))


if __name__ == "__main__":
    run_dev_server()
