"""The stored device list and network scan results, in memory and on disk (see device_cache)."""

import time

import device_cache
import tuya_devices as core
from web import common, settings, state


def load_persisted_cache():
    if state.devices_cache_loaded:
        return
    state.devices_cache_loaded = True
    if not settings.DEVICE_CACHE_PERSIST:
        # Turning the setting off should take any list already stored with it,
        # not leave one sitting there until the next logout.
        device_cache.clear(settings.DEVICE_CACHE_FILE, settings.DEVICE_CACHE_KEY_FILE, settings.LAN_CACHE_FILE)
        return
    if state.devices_cache is not None:
        return
    state.devices_cache = device_cache.load(settings.DEVICE_CACHE_FILE, settings.DEVICE_CACHE_KEY_FILE)
    _drop_sdk_only_fields(state.devices_cache)


def _drop_sdk_only_fields(cache):
    """A list saved by 4.2 or earlier still carries the SDK's bookkeeping as device fields."""
    devices = (cache or {}).get("body", {}).get("devices")
    for device in devices if isinstance(devices, list) else []:
        if isinstance(device, dict):
            for field in core.SDK_ONLY_ATTRS:
                device.pop(field, None)


def clear_devices_cache():
    # LAN results go with the device list. Drop the running scan first, so it
    # can't write its results back after the files below are gone.
    clear_lan()
    with state.devices_cache_lock:
        state.devices_cache = None
        state.devices_cache_loaded = True  # nothing left on disk worth reading
        device_cache.clear(settings.DEVICE_CACHE_FILE, settings.DEVICE_CACHE_KEY_FILE, settings.LAN_CACHE_FILE)


def devices_cache_for_session(session):
    load_persisted_cache()
    if not state.devices_cache:
        return None
    if state.devices_cache["session_key"] != common.session_cache_key(session):
        return None
    return state.devices_cache


def cached_devices_response(session, now):
    cache = devices_cache_for_session(session)
    if not cache:
        return None
    if now - cache["cached_at"] >= settings.DEVICE_CACHE_TTL_SECONDS:
        return None
    return cache["body"]


def session_devices(session):
    with state.devices_cache_lock:
        cache = devices_cache_for_session(session)
    if not cache:
        return None
    return [d for d in cache["body"].get("devices", []) if isinstance(d, dict)]


def empty_lan_body():
    return {"results": {}, "summary": None, "targets": "", "changes": None, "changes_at": None}


def lan_body_for(session_key):
    """The stored LAN results for this session, or None. Hold state.lan_lock."""
    if not state.lan_cache_loaded:
        state.lan_cache_loaded = True
        if settings.DEVICE_CACHE_PERSIST and state.lan_cache is None:
            state.lan_cache = device_cache.load(settings.LAN_CACHE_FILE, settings.DEVICE_CACHE_KEY_FILE)
    if not state.lan_cache or state.lan_cache["session_key"] != session_key:
        return None
    return state.lan_cache["body"]


def save_lan(session_key, body):
    """Hold state.lan_lock."""
    entry = {"body": body, "cached_at": time.time(), "session_key": session_key}
    state.lan_cache = entry
    state.lan_cache_loaded = True
    if settings.DEVICE_CACHE_PERSIST:
        device_cache.save(settings.LAN_CACHE_FILE, settings.DEVICE_CACHE_KEY_FILE, entry, prefix=".lan-")


def clear_lan():
    with state.lan_lock:
        if state.lan_job is not None:
            state.lan_job["cancel"].set()
        state.lan_job = None
        state.lan_cache = None
        state.lan_cache_loaded = True  # the caller removes the file
