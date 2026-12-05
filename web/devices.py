"""The device list from Tuya, kept between fetches, and the devices an account excludes."""

import json
import time
import uuid

from flask import Blueprint, jsonify, request

import device_cache
import device_preferences
import tuya_devices as core
from web import caches, common, history, settings, state

blueprint = Blueprint("devices", __name__)


def _snapshot_body(cache, refresh, reason):
    body = dict(cache["body"])
    body["stale"] = True
    body["stale_reason"] = reason
    if refresh:
        body["refresh_failed"] = True
    return body


@blueprint.get("/api/devices")
def device_list():
    with state.account_lock:
        session = core.load_session(settings.SESSION_FILE)
    if not session:
        return jsonify({"error": "not_logged_in"}), 401
    refresh = request.args.get("refresh") in {"1", "true", "yes"}
    request_start = time.time()

    if not refresh:
        with state.devices_cache_lock:
            cached = caches.cached_devices_response(session, request_start)
        if cached:
            return common.devices_response(cached, session)

    with state.devices_fetch_lock:
        with state.account_lock:
            current = core.load_session(settings.SESSION_FILE)
            if not current:
                return jsonify({"error": "not_logged_in"}), 401
            if common.session_cache_key(current) != common.session_cache_key(session):
                return jsonify({"error": "account_changed"}), 409
        with state.devices_cache_lock:
            cache = caches.devices_cache_for_session(session)

            if cache and cache["cached_at"] >= request_start:
                return common.devices_response(cache["body"], session)
            if not refresh:
                cached = caches.cached_devices_response(session, request_start)
                if cached:
                    return common.devices_response(cached, session)
            previous = cache
        history_epoch = history.history_epoch(session)
        history_operation = "cloud:" + uuid.uuid4().hex

        try:
            devs = core.devices_from_session(session, settings.SESSION_FILE)
        except Exception as e:
            invalid = common.is_session_invalid_error(e)
            if previous:
                return common.devices_response(_snapshot_body(
                    previous, refresh, "session_invalid" if invalid else "fetch_failed"
                ), session)
            if invalid:
                caches.clear_devices_cache()
                return jsonify({"error": "session_invalid"}), 401
            return jsonify({"error": "fetch_failed"}), 502

        now = time.time()
        listed = [core.web_dict(d) for d in devs]
        body = {
            "devices": listed,
            "cached_at": now,
            "cache_expires_at": now + settings.DEVICE_CACHE_TTL_SECONDS,
        }
        if isinstance(devs, core.Devices):
            body["homes"] = devs.homes
            if devs.device_rooms is not None:
                body["rooms_loaded"] = True
            home_names = {home["id"]: home["name"] for home in devs.homes}
            for device in listed:
                device_id = str(device.get("id"))
                ids = devs.home_ids.get(device_id, [])
                device["home_ids"] = list(ids)
                device["home_names"] = [home_names.get(home_id, "") for home_id in ids]
                if devs.device_rooms is not None:
                    device["room_status"] = "unknown"
                    if device_id in devs.device_rooms:
                        room = devs.device_rooms[device_id]
                        device["room_status"] = "assigned" if room is not None else "unassigned"
                        device["room_id"] = room["id"] if room is not None else None
                        if room is not None:
                            device["room_name"] = room["name"]
                            device["room_display_order"] = room["display_order"]
        if previous:
            changes = core.diff_devices(previous["body"].get("devices", []), listed)
            if any(changes.values()):
                body["changes"] = changes
        entry = {
            "body": body,
            "cached_at": now,
            "session_key": common.session_cache_key(session),
        }
        with state.account_lock:
            history.record_cloud_history(session, listed, history_operation, history_epoch, previous)
        with state.devices_cache_lock:
            state.devices_cache = entry
            state.devices_cache_loaded = True
        if settings.DEVICE_CACHE_PERSIST:
            device_cache.save(settings.DEVICE_CACHE_FILE, settings.DEVICE_CACHE_KEY_FILE, entry)
        return common.devices_response(body, session)


@blueprint.get("/api/device-exclusions")
def device_exclusions():
    with state.account_lock:
        _, digest, error = common.preference_account()
        if error:
            return error
        try:
            return jsonify(state.preferences.get(digest))
        except device_preferences.PreferenceError:
            return jsonify({"error": "preferences_unavailable"}), 503


@blueprint.patch("/api/device-exclusions")
def update_device_exclusions():
    with state.account_lock:
        session, digest, error = common.preference_account()
        if error:
            return error
        if (request.content_length is not None
                and request.content_length > settings.MAX_EXCLUSION_REQUEST_BYTES):
            return jsonify({"error": "invalid_exclusions"}), 400
        payload = request.stream.read(settings.MAX_EXCLUSION_REQUEST_BYTES + 1)
        try:
            data = json.loads(payload)
        except (ValueError, UnicodeError, RecursionError):
            data = None
        if (len(payload) > settings.MAX_EXCLUSION_REQUEST_BYTES or not request.is_json
                or not isinstance(data, dict)
                or set(data) - {"exclude", "restore", "restore_all", "account_id"}):
            return jsonify({"error": "invalid_exclusions"}), 400
        exclude, restore = data.get("exclude", []), data.get("restore", [])
        restore_all = data.get("restore_all", False)
        if (not isinstance(exclude, list) or not isinstance(restore, list)
                or type(restore_all) is not bool or (restore_all and (exclude or restore))
                or len(exclude) + len(restore) > settings.MAX_EXCLUSION_BATCH
                or any(not device_preferences.valid_device_id(value)
                       for value in exclude + restore)):
            return jsonify({"error": "invalid_exclusions"}), 400
        exclude, restore = set(exclude), set(restore)
        if exclude & restore:
            return jsonify({"error": "invalid_exclusions"}), 400
        if "account_id" in data and data["account_id"] != digest:
            return jsonify({"error": "account_changed"}), 409
        if exclude:
            listed = caches.session_devices(session)
            if listed is None:
                return jsonify({"error": "device_snapshot_required"}), 409
            unknown = exclude - {device.get("id") for device in listed}
            if unknown:
                return jsonify({"error": "unknown_device_ids", "unknown_ids": sorted(unknown)}), 400
        try:
            return jsonify(state.preferences.update(
                digest, exclude=exclude, restore=restore, restore_all=restore_all))
        except device_preferences.PreferenceError:
            return jsonify({"error": "preferences_unavailable"}), 503
