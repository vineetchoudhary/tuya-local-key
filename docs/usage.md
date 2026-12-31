# Using the App

Log in with your Smart Life account using a QR code.

## Finding Your User Code

In Smart Life, go to **Me > Settings > Account and Security > User Code**.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/login-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="screenshots/login-light.png">
  <img alt="Login screen" src="screenshots/login-light.png" width="900">
</picture>

## Scanning the QR Code

In Smart Life, tap **+ > Scan**, scan the QR code, and confirm login. The confirmation may say "Home Assistant" because this tool uses Home Assistant's Tuya app registration.

If the QR code expires, start the login again.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/qr-login-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="screenshots/qr-login-light.png">
  <img alt="QR login screen" src="screenshots/qr-login-light.png" width="900">
</picture>

## Web Login Flow

1. Enter your Smart Life user code.
2. Scan the QR code and confirm login in Smart Life.
3. Select a device to view its details or copy its local integration settings.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/header-devices-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="screenshots/header-devices-light.png">
  <img alt="Device list with the local key, local IP, protocol version and network status of each device" src="screenshots/header-devices-light.png">
</picture>

The saved device list is reused for up to 3 days. Use **Refresh** to fetch it from Tuya sooner. See [Caching and Changes](caching-and-changes.md).

## Filtering

Use **Filter** to narrow the list. Filters combine with search. **Clear all** resets filters and search, and restores excluded devices.

- **Home** shows devices from one home.
- **Room** shows devices in a room of the selected home. **No room** means unassigned. **Unknown room** means room information could not be loaded. Room groups are not supported.
- **Status** filters by cloud status or local network status. A cloud-offline device may still be reachable locally. See [network statuses](network-scanning.md#what-the-status-column-shows).
- **Device category** filters by type of device.

Use **Refresh** after changing homes or rooms in Smart Life.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/filter-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="screenshots/filter-light.png">
  <img alt="Device table filtered by a search for plug" src="screenshots/filter-light.png">
</picture>

## Choosing Columns

Use the button at the end of the table heading to choose which columns show. The choice is saved in the app and shared everywhere you open it. Where the app is already open, a change shows when you return to it.

**Local IP** and **Protocol** show a dash until a [network scan](network-scanning.md) or a check finds them. A sub-device shows the address of its gateway, marked **Gateway IP**. Select a column heading to sort, for example by address.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/columns-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="screenshots/columns-light.png">
  <img alt="Column picker at the end of the table heading, with Product ID and Product Name hidden" src="screenshots/columns-light.png" width="440">
</picture>

## Excluding Devices

1. Open **Filter > Select devices**.
2. Select the devices to hide, then choose **Exclude selected**.
3. To bring them back, open **Filter > Excluded devices**, then **Filter > Select devices**, select them, and choose **Restore selected**.

Selecting a gateway does not select its sub-devices. Exclusions are saved per account and shared everywhere you open the app. They hide devices in this app without removing them from Tuya or network scans.

CSV export follows the current view, filters, search, and sort order. It always includes every field, also those of hidden columns.

## Device Details

Select a device to open its options:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/details-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="screenshots/details-light.png">
  <img alt="Device panel options list with setup, local network, current values, change history, device information, raw JSON and support report download" src="screenshots/details-light.png" width="300">
</picture>

| Option | Purpose |
|---|---|
| Set up in… | Connection settings for tuya-local, localtuya, and tinytuya. |
| Local network | Local IP, protocol version, and connection checks. |
| Current values | Saved cloud values, local readings, and data point definitions. |
| Change history | Saved configuration changes for the device and its gateway. Hidden when `CHANGE_HISTORY=off`. |
| Device information | Identity, keys, connectivity, and timestamps. |
| Raw JSON | View or copy the saved device record. |
| Download a support report | Save diagnostics for a bug report. |

Use **Back** or Escape to return to the previous page. Local keys are hidden by default and can still be copied while hidden.

Web timestamps use your timezone. CSV exports and the CLI use UTC.

### Set up a local integration

Open **Set up in…**, choose your integration, and copy the settings into it. If the local IP or protocol is missing, use **Local network** to find them. For connection problems, use [Fix connection](network-scanning.md#fix-connection).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/setup-tuya-local-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="screenshots/setup-tuya-local-light.png">
  <img alt="Tuya-local setup page with IP address, device ID, local key and protocol version" src="screenshots/setup-tuya-local-light.png" width="250" align="top">
</picture>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/setup-localtuya-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="screenshots/setup-localtuya-light.png">
  <img alt="Localtuya setup page with edition selection and copyable device values" src="screenshots/setup-localtuya-light.png" width="250" align="top">
</picture>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/setup-tinytuya-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="screenshots/setup-tinytuya-light.png">
  <img alt="Tinytuya setup page with connection values and a copyable Python snippet" src="screenshots/setup-tinytuya-light.png" width="250" align="top">
</picture>

### Download a Support Report

Reports include app and library versions, device capabilities, and connection diagnostics. Keys, credentials, identifiers, names, network addresses, and current readings are left out. A report uses saved data only, without contacting Tuya or the device.

To report a problem:

1. Select the affected device and choose **Download a support report**.
2. Open a [bug report](https://github.com/vineetchoudhary/tuya-local-key/issues/new?template=bug_report.yml).
3. Attach the downloaded `tuya-local-key-support-*.json` file in the **Support report** field.

If you cannot generate a report, explain why and include the app version or image tag.

### Read Current Values

Open **Current values > Read from device** to compare the saved cloud snapshot with a local reading. These snapshots are taken at different times, so their values may differ. **Value definitions** lists each data point's type, access, and range from Tuya.

Local reads use the saved IP, protocol, and key. If these are missing, open **Local network** first. Sub-devices also need an identified gateway and a Node ID.

Reads are manual and do not change device settings. **Read again** takes another snapshot. Local readings are cleared when you refresh the device list, reload the page, or log out.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/current-values-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="screenshots/current-values-light.png">
  <img alt="Current values comparing saved cloud values with a local device reply, followed by value definitions" src="screenshots/current-values-light.png" width="300">
</picture>

### Browse Change History

Open **Change history** to see the changes recorded for the device and its gateway. See [Change History](caching-and-changes.md#change-history).

## Bluetooth Devices

Bluetooth-only devices have no LAN local key in Tuya's response. Use **Raw JSON** to inspect the data Tuya provided.

### Bluetooth Devices Behind a Gateway

For a Bluetooth device paired through a gateway, use the gateway's IP, protocol, and local key together with the sub-device's **Node ID**. The key belongs to the gateway and cannot be used for a direct Bluetooth connection.
