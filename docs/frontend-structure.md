# Frontend structure

The web UI uses Flask/Jinja, CSS, and native JavaScript modules. It runs directly from source and in Docker without a frontend build step or additional dependencies.

## HTML and styles

`templates/index.html` is the document shell. The files in `templates/partials/` contain the header, footer, login/QR/loading screens, device list, scan form, device panel, and dialogs. The footer version uses the same project metadata as support reports. Data-dependent markup stays in the JavaScript renderer for its feature.

Styles live in `static/css/`. Load them in the order listed in the main template: base, header, footer, auth, devices, panel, setup, network, troubleshoot, values, history, then utilities. Base styles define the light/dark theme and shared controls. Footer styles keep the page at least as tall as the viewport, with the footer following the content. Utilities load last so `.hidden` keeps its precedence. Keep fixed styles in CSS classes. Only calculated popover coordinates are set from JavaScript.

## JavaScript ownership

`static/js/app.js` composes the application. It reads the inert JSON configuration, registers panel pages, connects feature callbacks, binds shared copy/key visibility/keyboard handling, and starts loading the current session. Initialization runs once.

| Module in `static/js/features/` | Owns |
| --- | --- |
| `shell.js` | Top-level views and the error banner |
| `auth.js` | QR login, login polling, and logout confirmation |
| `devices.js` | Device loading and refresh, search indexing, table rendering, sorting, gateway grouping, row-click routing, selection highlighting, CSV export, and cache-age updates |
| `columns.js` | The column picker at the end of the table heading, and loading and saving which columns are hidden |
| `filters.js` | Home, room, status, and category filters, saved exclusions, selection state, and exclusion/restoration requests |
| `notices.js` | Cloud and LAN change notices, scan summaries, and dismissal preferences |
| `panel.js` | Panel navigation, back stack, focus, scroll, and disclosure state |
| `device-menu.js` | The device options list, its page entries, the Restore device action for excluded devices, and the support report download |
| `details.js` | Device fields, shared data point definitions, and masked raw JSON |
| `setup.js` | Integration tabs, setup values, snippets, and inline guidance |
| `network.js` | LAN results, scan/check requests, scan polling, and the Local network page |
| `troubleshoot.js` | The Fix connection wizard, recovery guidance, and inline scan forms using the network controller |
| `values.js` | Manual local status reads, temporary readings, and the cloud/local value comparison |
| `support.js` | Support report download, retry feedback, and rejection of replies from an older device/account snapshot |
| `header.js` | App name/logo home action, responsive action placement, and the More actions menu |
| `updates.js` | Release checks, badges, and result dialogs |
| `history.js` | Per-device change history in the side panel, four collapsed filters, pagination, device-scoped clearing, recovery dialogs, and stale-response rejection |

Cross-feature data lives in `shared/state.js` as `appState`. Features keep their timers and private caches in their own modules. Modules in `shared/` provide the API helper, DOM lookup, device/gateway/connection derivations, category labels, constants, HTML/field renderers, popover placement, formatting, icons, and clipboard support.

Feature controllers import shared modules directly. Actions from other controllers are passed to their `init…` function by `app.js`, avoiding circular feature imports. Importing a feature or shared module does not bind DOM events or start requests. The application entrypoint starts the UI. The table routes selection interactions to the filters controller, which updates selection state and asks the table to synchronize checkboxes and row classes.

To add a table column, add it to `COLUMNS` in `devices.js` and its key to `OPTIONAL` in `web/columns.py`, which saves the hidden ones. The picker lists every column but the name.

To add a panel page, provide its renderer and register its body element, title, back label, and optional initial focus selector with `registerPanelPage` in `app.js`. Existing panel navigation and Back handling then apply to it. A page with internal steps can provide `back` and `stepBackLabel` callbacks so the same Back button and Escape key return through those steps before leaving the page. History uses a persistent `staticBody` with `enter`, `leave`, and `capture` hooks to preserve its form controls and load saved entries asynchronously. Its `context` hook also supports removed devices. This context is limited to history and does not restore old device records into setup pages.

The initial panel page is `menu`, rendered in `menuBody`. Its buttons use `data-panel-page` and the panel's delegated click handler. Device information (`panelBody`) and raw JSON (`rawBody`) are independent pages alongside setup, network, troubleshooting, current values and change history. Saved data points and their definitions are part of Current values (`valuesBody`). The header keeps the page title and device identity separate. Inactive page bodies are cleared, so the menu contains no hidden copies of device fields or local keys.

The support report entry uses `data-support-report` to download directly without opening another page. `POST api/support-report` builds an allowlisted report from the server's account-scoped snapshots in `support_report.py`. The browser saves only the returned `report` object, not its account response envelope.

## URLs and configuration

Stylesheet and entrypoint URLs are relative to the document. JavaScript imports are relative to their module. The API helper keeps requests relative to the document by stripping leading slashes, preserving Home Assistant ingress prefixes. It also sends `X-Requested-With: tuya-local-key`, which the server's cross-site check accepts behind a proxy that rewrites Host. Avoid root-relative asset or API URLs.

The page links its stylesheets and entrypoint under `assets/<version>/`. The version is a hash of the files in `static/`, so a changed file gets a new address. A browser keeps the files at the current address for a year without asking again. The page itself is always requested, and an address from another version is never kept. A test or tool that imports a module resolves it against the entrypoint's address, for example `new URL('shared/state.js', document.querySelector('script[type=module]').src)`. Importing it by its `static/js/` address loads a second copy with its own state.

Treat a 401 as a logout only through `loggedOut` in `shared/api.js`. Home Assistant answers 401 itself while its ingress session is expired, for up to a minute after the device wakes. Only the app's own JSON 401 means the Tuya login is gone.

Gateway categories and the update-check and change-history flags come from Flask through the `app-config` JSON block. Static JavaScript is served unchanged and contains no Jinja expressions. Static assets use the same direct-access and ingress authentication rules as the rest of the app. Docker includes both the templates and static directories.

## Verification

Install `requirements-dev.txt`, then run `.venv/bin/python -m pytest -n auto`, which runs the tests in parallel, one process per CPU. Leave out `-n auto` to debug a single test. Browser tests also need Playwright and a supported browser, and skip themselves without one. They exercise the real app with fake device data, including startup through a simulated ingress prefix. Tests that inspect internal state import the owning module instead of relying on browser globals. Most scan tests replace TinyTuya with fakes, so `tests/test_tinytuya_protocol.py` runs the real TinyTuya against a stand-in device on 127.0.0.1 (`tests/local_tuya_device.py`). It catches a TinyTuya release that breaks the local protocol. `./tests/test.sh` runs the tests, then builds and starts the Docker image. To regenerate screenshots, see [Tools](../tools/README.md).
