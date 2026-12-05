"""Whether someone is logged in, QR login, and logout."""

import base64
import logging
import os
import time

from flask import Blueprint, jsonify

import device_preferences
import tuya_devices as core
from web import caches, common, history, settings, state

blueprint = Blueprint("accounts", __name__)
log = logging.getLogger("app")   # Flask's app.logger


def _cleanup_pending(now=None):
    now = now or time.time()
    expired = [
        token for token, info in state.pending.items()
        if now - info["created_at"] > settings.PENDING_LOGIN_TTL_SECONDS
    ]
    for token in expired:
        state.pending.pop(token, None)


@blueprint.get("/api/state")
def login_state():
    with state.account_lock:
        session = core.load_session(settings.SESSION_FILE)
        if session:
            try:
                state.history_store.activate(device_preferences.account_id(session))
            except device_preferences.AccountIdentityError:
                pass
            except Exception as error:
                # A failed reply here would show the login screen.
                history.history_unexpected(error)
    return jsonify({"logged_in": os.path.isfile(settings.SESSION_FILE)})


@blueprint.post("/api/login/start")
def login_start():
    data = common.json_object()
    user_code = str(data.get("user_code") or "").strip()
    if not user_code:
        return jsonify({"error": "A user code is required."}), 400
    try:
        token = core.mint_qr_token(user_code)
    except core.LoginError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:  # network/SDK error
        return jsonify({"error": f"Could not reach Tuya: {e}"}), 502

    with state.pending_lock:
        _cleanup_pending()
        state.pending[token] = {"user_code": user_code, "created_at": time.time()}

    png = base64.b64encode(
        core.qr_png_bytes(f"{settings.QR_SCHEME}--qrLogin?token={token}")
    ).decode()
    return jsonify({"token": token, "qr": f"data:image/png;base64,{png}"})


@blueprint.post("/api/login/poll")
def login_poll():
    data = common.json_object()
    token = str(data.get("token") or "").strip()
    with state.pending_lock:
        _cleanup_pending()
        login = state.pending.get(token)
        user_code = login["user_code"] if login else None
    if not user_code:
        return jsonify({"status": "expired"}), 404
    with state.account_lock:
        generation = state.account_generation
    session = core.poll_login(token, user_code)
    if session:
        with state.devices_fetch_lock, state.account_lock:
            with state.pending_lock:
                if generation != state.account_generation or token not in state.pending:
                    return jsonify({"status": "expired"}), 409
            old_session = core.load_session(settings.SESSION_FILE)
            try:
                core.save_session(settings.SESSION_FILE, session)
            except Exception as e:
                return jsonify({"error": f"session_save_failed: {e}"}), 500
            state.account_generation += 1
            try:
                same_account = bool(old_session) and device_preferences.account_id(old_session) == device_preferences.account_id(session)
            except device_preferences.AccountIdentityError:
                same_account = False
            if not same_account:
                history.purge_history()
            with state.pending_lock:
                state.pending.pop(token, None)
            caches.clear_devices_cache()
        return jsonify({"status": "confirmed"})
    return jsonify({"status": "pending"})


def _end_tuya_login(session):
    """True when this login no longer works at Tuya: ended now, or already expired there."""
    try:
        # It tells an already expired login from one Tuya did not answer for.
        return core.revoke_session(session)
    except Exception as error:
        # The type only: a message could carry the refresh token in a URL.
        log.warning("Tuya did not confirm the logout: %s", type(error).__name__)
        return False


@blueprint.post("/api/logout")
def logout():
    with state.devices_fetch_lock, state.account_lock:
        # Read under the fetch lock, so a token the SDK renewed during a fetch
        # is the one Tuya is asked to end.
        session = core.load_session(settings.SESSION_FILE)
        try:
            os.remove(settings.SESSION_FILE)
        except FileNotFoundError:
            pass
        except OSError:
            return jsonify({"error": "logout_failed"}), 503
        state.account_generation += 1
        with state.pending_lock:
            state.pending.clear()
        caches.clear_devices_cache()
        history_error = history.purge_history()
    body = {"ok": True}
    if session:
        # After the locks: nothing else may wait on this cloud request, and the
        # login is already gone from this app whatever Tuya answers.
        body["revoked"] = _end_tuya_login(session)
    if history_error:
        body["history_error"] = history_error
        return jsonify(body), 207
    return jsonify(body)
