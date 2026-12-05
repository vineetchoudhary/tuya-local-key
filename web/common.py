"""What every area of the app uses: the saved login, the account it belongs to, and request bodies."""

import hashlib
import json

from flask import jsonify, request

import device_preferences
import tuya_devices as core
from web import settings, state

# Whether an SDK error means the login no longer works. The CLI's logout asks too.
is_session_invalid_error = core.is_session_invalid_error


def json_object():
    """The request's JSON body when it is an object, else {} (never a 500)."""
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def session_cache_key(session):
    """Identity of the logged-in session, digested.

    Hashed rather than kept as-is because it is stored with the cache, and the
    identity includes the account's user code.
    """
    identity = json.dumps([
        settings.SESSION_FILE,
        session.get("client_id"),
        session.get("user_code"),
        session.get("terminal_id"),
        session.get("endpoint"),
    ])
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def preference_account():
    """Resolve the saved account while holding state.account_lock."""
    session = core.load_session(settings.SESSION_FILE)
    if not session:
        return None, None, (jsonify({"error": "not_logged_in"}), 401)
    try:
        digest = device_preferences.account_id(session)
    except device_preferences.AccountIdentityError:
        return None, None, (jsonify({"error": "account_identity_unavailable"}), 409)
    return session, digest, None


def lan_session():
    session = core.load_session(settings.SESSION_FILE)
    return session, (session_cache_key(session) if session else None)


def scan_account(data):
    """(session, its cache key, refusal) for a request about a scan. Hold state.account_lock.

    A tab may supply its account, so a login in another tab cannot redirect it.
    """
    session, session_key = lan_session()
    if not session:
        return None, None, (jsonify({"error": "not_logged_in"}), 401)
    if "account_id" not in data:
        return session, session_key, None
    try:
        digest = device_preferences.account_id(session)
    except device_preferences.AccountIdentityError:
        return session, session_key, (jsonify({"error": "account_identity_unavailable"}), 409)
    if data["account_id"] != digest:
        return session, session_key, (jsonify({"error": "account_changed"}), 409)
    return session, session_key, None


def devices_response(body, session):
    """Tie device/LAN responses, including old cache snapshots, to an account."""
    try:
        digest = device_preferences.account_id(session)
    except device_preferences.AccountIdentityError:
        # Old/incomplete sessions can still report their existing device error;
        # the preferences endpoint explicitly asks them to log in again.
        return jsonify(body)
    response = dict(body, account_id=digest)
    if settings.CHANGE_HISTORY and state.history_store.error:
        response["history_error"] = state.history_store.error
    return jsonify(response)
