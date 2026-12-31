"""The web app's routes and the code they share. app.py builds the Flask app from them.

  settings.py  how the app is configured
  state.py     what requests share while the app runs
  common.py    the saved login, the account it belongs to, and request bodies
  caches.py    the stored device list and network scan results
  security.py  login for direct access, and refusing cross-site changes
  pages.py     the page, its files, the app icon, and update checks
  accounts.py  login state, QR login and logout
  devices.py   the device list and device exclusions
  columns.py   which columns of the device table are hidden
  history.py   change history
  lan.py       network scans and current values
  support.py   support reports
"""
