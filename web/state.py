"""What the app's requests share while it runs: logins in progress, the stored
device list and scan results, the scan job, and the stores behind them.

app.py calls reset() as it starts, after settings.load(), and so does a test
that reloads app. Use each as state.NAME, never by importing the name: reset()
and many requests replace them.
"""

import os
import threading

import change_history
import device_preferences
import updates
from web import settings


def reset():
    """Start afresh, from the current settings."""
    global pending, pending_lock, devices_cache, devices_cache_loaded, devices_cache_lock
    global devices_fetch_lock, account_lock, account_generation, preferences, history_store
    global history_reset_secret, lan_cache, lan_cache_loaded, lan_job, lan_lock, lan_read_lock
    global update_checker

    # token -> login info, for in-flight logins (single-process; guarded by pending_lock).
    pending = {}
    pending_lock = threading.Lock()
    devices_cache = None
    devices_cache_loaded = False
    devices_cache_lock = threading.Lock()
    devices_fetch_lock = threading.Lock()
    # Account transitions take the fetch lock first, so an SDK token renewal cannot
    # write an old session back after logout/login. Preference reads and writes use
    # only the short account lock and never wait for a cloud request.
    account_lock = threading.Lock()
    account_generation = 0
    preferences = device_preferences.PreferenceStore(settings.DEVICE_PREFERENCES_FILE)
    history_store = change_history.HistoryStore(
        settings.HISTORY_FILE, settings.HISTORY_KEY_FILE, enabled=settings.CHANGE_HISTORY,
        persist=settings.DEVICE_CACHE_PERSIST, retention_days=settings.HISTORY_RETENTION_DAYS,
        forbidden_paths=(settings.SESSION_FILE, settings.DEVICE_CACHE_FILE, settings.DEVICE_CACHE_KEY_FILE,
                         settings.LAN_CACHE_FILE, settings.DEVICE_PREFERENCES_FILE,
                         settings.TABLE_COLUMNS_FILE, settings.UPDATE_CACHE_FILE, settings.OPTIONS_FILE))
    history_reset_secret = os.urandom(32)
    # LAN scan results, stored like the device list and cleared with it. One scan
    # job at a time, on its own thread; lan_lock guards both.
    lan_cache = None
    lan_cache_loaded = False
    lan_job = None
    lan_lock = threading.Lock()
    # A manual value read and a scan must never compete for a local socket.
    lan_read_lock = threading.Lock()
    update_checker = (updates.UpdateChecker(settings.UPDATE_CACHE_FILE)
                      if settings.CHECK_FOR_UPDATES else None)
