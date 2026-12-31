---
title: Tuya local keys without a developer account
description: Copy the local keys of your Smart Life and Tuya devices after a QR-code login. No Tuya developer account. For Home Assistant, Docker and the command line.
hide:
  - navigation
  - toc
---

<div class="hero" markdown>
<div class="hero-text" markdown>

# Tuya local keys, without a developer account

Scan a QR code with the Smart Life app, and copy the local keys of your devices. No Tuya IoT developer account or cloud project is needed.

[Home Assistant](installation.md#home-assistant-app){ .md-button .md-button--primary }
[Docker](installation.md#web-ui-with-docker){ .md-button }
[Command line](cli.md){ .md-button }

</div>
<figure markdown>

![The device list with local keys, local IPs, protocol versions and what the network scan found](screenshots/header-devices-light.png#only-light){ width=1120 height=560 loading=lazy }
![The device list with local keys, local IPs, protocol versions and what the network scan found](screenshots/header-devices-dark.png#only-dark){ width=1120 height=560 loading=lazy }

</figure>
</div>

## Keys, addresses and changes { .center }

<div class="grid cards jobs" markdown>

-   :material-key-variant:{ .lg } __Local keys__

    View and copy them, with the device details, Node IDs and data points. Search and filter the list, choose its columns, or export it as CSV.

    [Using the app](usage.md) · [Screenshots](screenshots.md)

-   :material-lan:{ .lg } __Network scan__

    Finds the local IP addresses and protocol versions of your devices, also across VLANs. A guided check helps when a connection fails.

    [Network scanning](network-scanning.md) · [Fix connection](network-scanning.md#fix-connection)

-   :material-history:{ .lg } __Changes__

    Shows which keys, IP addresses, protocol versions and devices have changed, and keeps an encrypted history for each device.

    [Change detection](caching-and-changes.md#change-detection) · [Change history](caching-and-changes.md#change-history)

</div>

## Quick installation { .center }

<div class="steps" markdown>

In Home Assistant OS, add this repository with the button, or paste its address into **Settings > Apps > App Store > ⋮ > Repositories**.

[:simple-homeassistant: Add it to my Home Assistant](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fvineetchoudhary%2Ftuya-local-key){ .md-button .md-button--primary }

```text
https://github.com/vineetchoudhary/tuya-local-key
```

1. Install and start **Tuya Local Key**, then open it from the sidebar.
2. Enter your Smart Life [user code](usage.md#finding-your-user-code).
3. Scan the QR code with the Smart Life app, and confirm the login.

</div>

[The full setup, with pictures :material-arrow-right:](usage.md){ .more }

Not using Home Assistant OS? [Run it with Docker](installation.md#web-ui-with-docker) or [on the command line](cli.md).
{ .center }

## Ready for your integration { .center }

Copy the setup values for tuya-local, localtuya and tinytuya, which control your devices without the cloud. Read a device's current values, and see what has changed since.

<div class="panels" markdown>
<figure class="panel" markdown>

![Everything the app can do for a device](screenshots/details-light.png#only-light){ width=440 height=783 loading=lazy }
![Everything the app can do for a device](screenshots/details-dark.png#only-dark){ width=440 height=783 loading=lazy }

</figure>
<figure class="panel" markdown>

![The values for tuya-local, each with a copy button](screenshots/setup-tuya-local-light.png#only-light){ width=440 height=684 loading=lazy }
![The values for tuya-local, each with a copy button](screenshots/setup-tuya-local-dark.png#only-dark){ width=440 height=684 loading=lazy }

</figure>
<figure class="panel" markdown>

![The change history of a device](screenshots/change-history-light.png#only-light){ width=440 height=934 loading=lazy }
![The change history of a device](screenshots/change-history-dark.png#only-dark){ width=440 height=934 loading=lazy }

</figure>
</div>

[All screenshots :material-arrow-right:](screenshots.md){ .more }

<div class="grid cards facts" markdown>

-   __A community project.__ It isn't made or supported by Tuya.

-   __Yours.__ It runs on your own machine. The device list, scan results and change history are encrypted on disk.

-   __Open source.__ Free, under the [Apache License 2.0](https://github.com/vineetchoudhary/tuya-local-key/blob/main/LICENSE). You can [report an issue](https://github.com/vineetchoudhary/tuya-local-key/issues/new/choose).

</div>

The devices, keys and addresses in these pictures are made up.
{ .small-print }
