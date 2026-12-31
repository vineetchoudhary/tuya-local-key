# Tools

Developer scripts. Nothing here is copied into the Docker image or needed at runtime.

## Screenshots

`screenshots.py` regenerates the images in the [README preview](../README.md) and the [screenshot gallery](../docs/screenshots.md). Some of them are also in the guides. It runs the real app against the fake account in `demo_fleet.py` (with a stubbed network scan), drives it with Playwright, and writes a light and a dark PNG per shot into `docs/screenshots/`.

```bash
python -m pip install -r requirements-dev.txt
python -m playwright install chromium
```

Chromium is optional. The script falls back to a system Edge or Chrome.

```bash
python tools/screenshots.py
```

```bash
python tools/screenshots.py setup-tuya-local setup-localtuya setup-tinytuya local-network
```

| Shot | Files | Where it appears |
|---|---|---|
| `login` | `login-{light,dark}.png` | [Login](../docs/screenshots.md#login) |
| `qr-login` | `qr-login-{light,dark}.png` | [QR Login](../docs/screenshots.md#qr-login) |
| `devices` | `devices-{light,dark}.png` | [Device Table](../docs/screenshots.md#device-table) |
| `columns` | `columns-{light,dark}.png` | [Columns](../docs/screenshots.md#columns) |
| `header-devices` | `header-devices-{light,dark}.png` | [README preview](../README.md) |
| `header-update` | `header-update-{light,dark}.png` | [Update Badge](../docs/screenshots.md#update-badge) |
| `update-available` | `update-available-{light,dark}.png` | [Update Available](../docs/screenshots.md#update-available) |
| `no-updates` | `no-updates-{light,dark}.png` | [No Updates Available](../docs/screenshots.md#no-updates-available) |
| `changes` | `changes-{light,dark}.png` | [Change Summary](../docs/screenshots.md#change-summary) |
| `scan` | `scan-{light,dark}.png` | [Network Scan](../docs/screenshots.md#network-scan) |
| `details` | `details-{light,dark}.png` | [Device Options](../docs/screenshots.md#device-options) |
| `device-information` | `device-information-{light,dark}.png` | [Device Information](../docs/screenshots.md#device-information) |
| `raw-json` | `raw-json-{light,dark}.png` | [Raw JSON](../docs/screenshots.md#raw-json) |
| `setup-tuya-local` | `setup-tuya-local-{light,dark}.png` | [tuya-local setup](../docs/screenshots.md#tuya-local) |
| `setup-localtuya` | `setup-localtuya-{light,dark}.png` | [localtuya setup](../docs/screenshots.md#localtuya) |
| `setup-tinytuya` | `setup-tinytuya-{light,dark}.png` | [tinytuya setup](../docs/screenshots.md#tinytuya) |
| `local-network` | `local-network-{light,dark}.png` | [Local Network](../docs/screenshots.md#local-network) |
| `fix-connection-details` | `fix-connection-details-{light,dark}.png` | [Fix connection details](../docs/screenshots.md#details) |
| `fix-connection-test` | `fix-connection-test-{light,dark}.png` | [Fix connection test](../docs/screenshots.md#test) |
| `fix-connection-result` | `fix-connection-result-{light,dark}.png` | [Fix connection next steps](../docs/screenshots.md#next-steps) |
| `current-values` | `current-values-{light,dark}.png` | [Current Values](../docs/screenshots.md#current-values) |
| `change-history` | `change-history-{light,dark}.png` | [Change History](../docs/screenshots.md#change-history) |
| `support-report` | `support-report-{light,dark}.png` | [Support Report](../docs/screenshots.md#support-report) |
| `filter` | `filter-{light,dark}.png` | [Search](../docs/screenshots.md#search) |

Device panel previews are cropped to the panel so their contents remain readable. Their height adapts to the content, and Raw JSON keeps a scrollable viewport. Local network runs a demo scan, and the wizard result runs a demo check. Current values uses a simulated local reply, and the support report preview exercises the real download with the fake account. Change history records two demo refreshes and two demo scans at fixed times.

## Documentation Site

[tuya-local-key.dioss.org](https://tuya-local-key.dioss.org/) is built from `docs/` with [MkDocs](https://www.mkdocs.org) and the Material theme. Its setup is in `mkdocs.yml`. To see it while writing, run this in the repository, then open `http://localhost:8010`:

```bash
docker run --rm -it -p 8010:8000 -v "$PWD:/docs" squidfunk/mkdocs-material:9.8.3
```

The pages are also read on GitHub, so write them in plain Markdown, without front matter. Only `docs/index.md`, the first page, is made for the site alone. `mkdocs_hooks.py` does the rest while building:

- It gives each page its title and description for search engines. Add a new page there, and to `nav` in `mkdocs.yml`.
- It makes the screenshots follow the site's light and dark switch. In a guide, a narrow one goes beside the text, and several without an empty line between them make a row.
- It points links to files outside `docs/` at GitHub.
- It turns `tuya_local_key/CHANGELOG.md` into the **What's new** page.

A push to `main` that changes the site publishes it. A pull request only builds it, and fails when a link or picture leads nowhere.

## Dependency Updates

`update_dependencies.py` looks for new releases of the two libraries the app is built on, tinytuya and tuya-device-sharing-sdk, and moves `requirements.txt` and `pyproject.toml` to them. Each keeps its operator: `>=` stays a minimum, and `==` stays a pin.

```bash
python tools/update_dependencies.py check
```

Then move to a version that `check` reports:

```bash
python tools/update_dependencies.py apply tinytuya==X.Y.Z
```
