[![Sponsor on GitHub](https://img.shields.io/badge/Sponsor%20on%20GitHub-EA4AAA?style=for-the-badge&logo=github&logoColor=white)](https://github.com/sponsors/vineetchoudhary)
[![Buy me a coffee](https://img.shields.io/badge/Buy%20me%20a%20coffee-FFDD00?style=for-the-badge&logo=buy-me-a-coffee&logoColor=black)](https://buymeacoffee.com/vineetchoudhary)
[![Build status](https://img.shields.io/github/actions/workflow/status/vineetchoudhary/tuya-local-key/docker-publish.yml?style=for-the-badge&logo=githubactions&logoColor=white&label=build)](https://github.com/vineetchoudhary/tuya-local-key/actions/workflows/docker-publish.yml)
[![Docker image downloads](https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fvineetchoudhary%2Ftuya-local-key%2Fbadges%2Fdownloads.json&style=for-the-badge&logo=docker&logoColor=white)](https://github.com/vineetchoudhary/tuya-local-key/pkgs/container/tuya-local-key)

# Tuya Local Key

Retrieve local keys for your Smart Life / Tuya devices with QR-code login. No Tuya IoT developer account or cloud project is needed. Use the web UI with Docker or Home Assistant, or run the CLI locally.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/header-devices-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/screenshots/header-devices-light.png">
  <img alt="Tuya Local Key device list preview with 60 demo devices" src="docs/screenshots/header-devices-light.png">
</picture>

## Features

- View and copy local keys, device details, Node IDs, and data points.
- Find local IP addresses and protocol versions, including across VLANs.
- Detect changed keys, IP addresses, protocol versions, and devices.
- Keep encrypted per-device change history across restarts, with change, source, and date filters.
- Search, filter or exclude devices, choose the columns you see, export CSV, and keep an encrypted cache across restarts.
- Get setup values for tuya-local, localtuya, and tinytuya.
- Troubleshoot local connections with a guided check, network scan, and suggested next steps.
- Read current values over the local network and compare them with the saved cloud snapshot.
- Download a support report for troubleshooting.

## Quick Start

### Home Assistant

On Home Assistant OS, add this repository, then install and start **Tuya Local Key** from the app store. Open it from the sidebar and [log in](docs/usage.md#web-login-flow).

[![Add repository to Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fvineetchoudhary%2Ftuya-local-key)

### Docker Compose

Run from this repository using [docker-compose.yml](docker-compose.yml):

```bash
docker compose up -d
```

Open [http://localhost:8000](http://localhost:8000) and [log in](docs/usage.md#web-login-flow).

### Docker

Run the published Docker image:

```bash
docker run -d --name tuya-local-key -p 8000:8000 -v tuya-session:/data ghcr.io/vineetchoudhary/tuya-local-key:latest
```

Open [http://localhost:8000](http://localhost:8000) and [log in](docs/usage.md#web-login-flow).

The web UI has no authentication by default, and these commands make port 8000 reachable from your network. Set both `AUTH_USERNAME` and `AUTH_PASSWORD`, or use `-p 127.0.0.1:8000:8000` for local access only. See the [security guidance](docs/configuration.md#security).

### CLI

Run from this repository:

```bash
./setup.sh
.venv/bin/python tuya_devices.py
```

Follow the QR login prompts. See the [CLI guide](docs/cli.md) for options.

## Documentation

Read it as a website at [tuya-local-key.dioss.org](https://tuya-local-key.dioss.org/), or here:

- [Installation](docs/installation.md): Home Assistant, Docker, Docker Compose, and source setup.
- [Using the app](docs/usage.md): QR login, filters, device details, local integrations, and Bluetooth devices.
- [Network scanning](docs/network-scanning.md): Local IPs, protocol versions, VLANs, gateways, and scan statuses.
- [Caching and changes](docs/caching-and-changes.md): Saved devices, offline snapshots, change detection, and change history.
- [Configuration](docs/configuration.md): Environment variables and security.
- [CLI](docs/cli.md): Terminal setup, commands, and flags.
- [Troubleshooting](docs/troubleshooting.md): Common login, key, and connection issues.
- [Screenshots](docs/screenshots.md): Light and dark previews.
- [Frontend structure](docs/frontend-structure.md): Templates, stylesheets, JavaScript modules, and development checks.

## License

Tuya Local Key is licensed under the [Apache License, Version 2.0](LICENSE). See [NOTICE](NOTICE) for attribution information.

## Support

If this project has been useful to you, consider supporting its continued development.

<a href="https://github.com/sponsors/vineetchoudhary">
  <img src="https://img.shields.io/badge/Sponsor%20on%20GitHub-EA4AAA?style=for-the-badge&logo=github&logoColor=white" alt="Sponsor on GitHub" height="50">
</a>

<a href="https://buymeacoffee.com/vineetchoudhary">
  <img src="https://img.shields.io/badge/Buy%20me%20a%20coffee-FFDD00?style=for-the-badge&logo=buy-me-a-coffee&logoColor=black" alt="Buy Me a Coffee" height="50">
</a>

Thank you for supporting open source! 🙏
