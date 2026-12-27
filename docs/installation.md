# Installation

Choose Home Assistant, Docker, or a local source checkout. For terminal use, see the [CLI guide](cli.md).

## Home Assistant App

Home Assistant OS users can install Tuya Local Key as a Home Assistant app.

1. Go to Settings > Apps > App Store.
2. Open the menu in the top-right and choose Repositories.
3. Add this repository URL:

    ```text
    https://github.com/vineetchoudhary/tuya-local-key
    ```

4. Install and start Tuya Local Key, then open it from the sidebar.

The app opens through Home Assistant ingress. The direct `8000/tcp` port stays disabled unless you enable it in the app's network settings.

## Web UI with Docker Compose

The included [docker-compose.yml](../docker-compose.yml) runs the published GHCR image and keeps its data in a named Docker volume.

Download it, unless you have cloned the repository:

```bash
curl -fLO https://raw.githubusercontent.com/vineetchoudhary/tuya-local-key/main/docker-compose.yml
```

Start the app:

```bash
docker compose up -d
```

Open the web UI:

```text
http://localhost:8000
```

To use the `tuyaSmart` QR scheme, edit `QR_SCHEME` in [docker-compose.yml](../docker-compose.yml). Other settings are listed in [Configuration](configuration.md).

## Web UI with Docker

Run the published image directly:

```bash
docker run -d --name tuya-local-key -p 8000:8000 -v tuya-session:/data ghcr.io/vineetchoudhary/tuya-local-key:latest
```

Build and run locally, from a clone of the repository:

```bash
docker build -t tuya-local-key .
docker run -d --name tuya-local-key -p 8000:8000 -v tuya-session:/data tuya-local-key
```

Then open `http://localhost:8000`. The port is reachable from your network. To limit it to this machine, use `-p 127.0.0.1:8000:8000`, or set a login as described in [Security](configuration.md#security).

## Web UI from Source

Requires Python 3.10 or newer.

Get the source and set up the local environment, then add the web dependencies:

```bash
git clone https://github.com/vineetchoudhary/tuya-local-key.git
cd tuya-local-key
./setup.sh
.venv/bin/python -m pip install -r requirements-web.txt
```

Serve it with waitress, the same server the Docker image uses:

```bash
.venv/bin/waitress-serve --listen=127.0.0.1:8000 app:app
```

Then open `http://localhost:8000`. It shares the CLI's saved login in `~/.config/tuya-smartlife/session.json`. To reach it from other devices, listen on `0.0.0.0:8000` instead, and read the [security note](configuration.md#security) first.
