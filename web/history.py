"""Change history: what the app records, and the routes that show and clear it (see change_history)."""

import hashlib
import hmac
import json
import logging
from pathlib import Path

from flask import Blueprint, jsonify, request

import change_history
import device_preferences
from web import common, settings, state

blueprint = Blueprint("history", __name__)
log = logging.getLogger("app")   # Flask's app.logger


def history_not_saved():
    if settings.CHANGE_HISTORY and state.history_store.error is None:
        state.history_store.error = "history_save_failed"


def history_unexpected(error):
    """A bug in history must never fail a page load, refresh or scan."""
    # The type only: a message could carry device data.
    log.warning("Change history failed: %s", type(error).__name__)
    history_not_saved()


def history_epoch(session):
    try:
        return state.history_store.epoch(device_preferences.account_id(session))
    except (change_history.HistoryError, device_preferences.AccountIdentityError, OSError):
        return "unavailable"
    except Exception as error:
        history_unexpected(error)
        return "unavailable"


def record_cloud_history(session, listed, operation, epoch, previous):
    try:
        account = device_preferences.account_id(session)
    except device_preferences.AccountIdentityError:
        return
    if not settings.CHANGE_HISTORY:
        return
    try:
        # Upgrade baseline: use only the matching cache, with its original date.
        if previous and state.history_store.view(account, limit=1)["last_cloud_at"] is None:
            state.history_store.observe_cloud(account, previous["body"].get("devices", []),
                                              "seed:" + operation, epoch=epoch,
                                              observed_at=previous["cached_at"], seed=True)
        state.history_store.observe_cloud(account, listed, operation, epoch=epoch)
    except change_history.HistoryError as error:
        state.history_store.error = str(error)
    except OSError:
        # A history failure must not discard successfully fetched device data.
        history_not_saved()
    except Exception as error:
        history_unexpected(error)


def purge_history():
    try:
        state.history_store.purge()
        return None
    except change_history.HistoryError:
        return "history_delete_failed"


# A journal nothing can read stays for Reset saved history, which offers to
# delete it. Whose it is cannot be told either way.
UNREADABLE_HISTORY = frozenset({"history_invalid", "history_version", "history_key_unavailable"})


def resume_history_after_login(previous_session, session):
    """Keep saved history only for the account it belongs to. Hold the account lock."""
    try:
        account = device_preferences.account_id(session)
    except device_preferences.AccountIdentityError:
        # Nothing ties this login to the saved history.
        purge_history()
        return

    try:
        previous_account = device_preferences.account_id(previous_session)
    except device_preferences.AccountIdentityError:
        previous_account = None

    if previous_account is not None:
        if previous_account != account:
            purge_history()
        return

    # No saved login: Home Assistant can restore the journal and its key
    # without one. Keep the journal once it reads as this account's. Anything
    # else, such as a journal another process holds, could be another account's.
    try:
        error = state.history_store.activate(account, recheck=True)
    except Exception as unexpected:
        history_unexpected(unexpected)
        error = "history_unexpected"
    if error is not None and error not in UNREADABLE_HISTORY:
        purge_history()


def _history_reset_token(account):
    stamps = []
    for path in (Path(settings.HISTORY_FILE), Path(settings.HISTORY_KEY_FILE)):
        try:
            stat = path.stat()
            stamps.append([stat.st_ino, stat.st_size, stat.st_mtime_ns])
        except OSError:
            stamps.append(None)
    return hmac.new(state.history_reset_secret, json.dumps(
        [account, state.account_generation, stamps]).encode(), hashlib.sha256).hexdigest()


@blueprint.get("/api/history")
def history_list():
    with state.account_lock:
        _, account, error = common.preference_account()
        if error:
            return error
        if request.args.get("account_id", account) != account:
            return jsonify({"error": "account_changed"}), 409
        if not settings.CHANGE_HISTORY:
            return jsonify({"account_id": account, "enabled": False,
                            "events": [], "recording_error": state.history_store.error})
        try:
            result = state.history_store.view(
                account, limit=int(request.args.get("limit", "50")),
                cursor=request.args.get("cursor"), device_id=request.args.get("device_id", ""),
                kind=request.args.get("kind", ""), source=request.args.get("source", ""),
                query=request.args.get("q", ""),
                since=float(request.args["since"]) if "since" in request.args else None,
                until=float(request.args["until"]) if "until" in request.args else None)
        except (ValueError, OverflowError):
            return jsonify({"error": "invalid_history_query"}), 400
        except change_history.HistoryError as exc:
            code = str(exc)
            status = 400 if code == "invalid_history_query" else 409 if code in {"account_changed", "history_cursor_expired"} else 503
            failure = {"error": code, "account_id": account}
            if code in {"history_invalid", "history_version", "history_key_unavailable", "history_delete_failed"}:
                failure["reset_token"] = _history_reset_token(account)
            return jsonify(failure), status
        return jsonify(result)


@blueprint.delete("/api/history")
def history_clear():
    data = _history_payload()
    if data is None:
        return jsonify({"error": "invalid_history_request"}), 400
    with state.account_lock:
        _, account, error = common.preference_account()
        if error:
            return error
        if data.get("account_id") != account:
            return jsonify({"error": "account_changed"}), 409
        if not settings.CHANGE_HISTORY:
            return jsonify({"error": "history_disabled"}), 409
        device_id = data.get("device_id")
        if not device_preferences.valid_device_id(device_id):
            return jsonify({"error": "invalid_device"}), 400
        try:
            state.history_store.clear(account, data.get("epoch"), device_id=device_id)
        except change_history.HistoryError as exc:
            code = str(exc)
            status = 409 if code == "history_cursor_expired" else 404 if code == "unknown_device" else 503
            return jsonify({"error": code}), status
        return jsonify({"ok": True, "account_id": account, "device_id": device_id})


@blueprint.post("/api/history/reset")
def history_reset():
    data = _history_payload()
    if data is None:
        return jsonify({"error": "invalid_history_request"}), 400
    with state.account_lock:
        _, account, error = common.preference_account()
        if error:
            return error
        if data.get("account_id") != account:
            return jsonify({"error": "account_changed"}), 409
        supplied = data.get("reset_token")
        if (data.get("confirm_reset") is not True or not isinstance(supplied, str)
                or not hmac.compare_digest(supplied, _history_reset_token(account))):
            return jsonify({"error": "history_cursor_expired"}), 409
        error = purge_history()
        if error:
            return jsonify({"error": error}), 503
        return jsonify({"ok": True, "account_id": account})


def _history_payload():
    """Bound JSON even for chunked requests without a Content-Length."""
    if not request.is_json or request.content_length is not None and request.content_length > 2048:
        return None
    payload = request.stream.read(2049)
    if len(payload) > 2048:
        return None
    try:
        value = json.loads(payload)
    except (ValueError, UnicodeError, RecursionError):
        return None
    return value if isinstance(value, dict) else None
