# Tuya Smart Lock

[![HACS](https://img.shields.io/badge/HACS-Custom-orange?style=flat-square)](https://hacs.xyz/)
[![GitHub Release](https://img.shields.io/github/v/release/emidelgo/tuya-smart-lock-edg?style=flat-square)](https://github.com/emidelgo/tuya-smart-lock-edg/releases)
[![License](https://img.shields.io/github/license/nicolasglg/tuya-smart-lock?style=flat-square)](LICENSE)
[![Buy Me A Beer](https://img.shields.io/badge/Buy%20Me%20A%20Beer-support-yellow?style=flat-square&logo=buy-me-a-coffee)](https://buymeacoffee.com/nicolasglg)

**Control your Tuya smart lock directly from Home Assistant.**

The official Tuya integration doesn't support lock/unlock — it only exposes a binary sensor (open/closed state). This integration fills the gap by using the Tuya Smart Lock Cloud API to add a proper `lock` entity with lock/unlock control.

## Why this integration?

The official Home Assistant Tuya integration uses the `tuya-device-sharing-sdk` which does not implement the Smart Lock API. Lock devices (categories `mk`, `ms`, `jtmsbh`, etc.) only get a `binary_sensor` with no control capability.

Tuya Smart Lock uses the Cloud API ticket-based flow to send lock/unlock commands — the same mechanism the Tuya and Smart Life mobile apps use.

## What you get

| Entity | Type | What it does |
|--------|------|--------------|
| Lock | `lock` | Lock and unlock your door via Tuya Cloud API |

The lock entity is linked to your existing Tuya device in Home Assistant. It appears alongside the `binary_sensor` from the official Tuya integration, all grouped under the same device.

## Prerequisites

Before installing, you need to set up a few things on the Tuya IoT Platform. This takes about 10 minutes.

### 1. Create a Tuya IoT project

1. Go to [iot.tuya.com](https://iot.tuya.com) and create an account (or log in)
2. Go to **Cloud** > **Development** > **Create Cloud Project**
3. Give it a name (e.g. "Home Assistant")
4. Select the **Data Center** that matches your region (Western Europe, US East, etc.)
5. For **Development Method**, select **Smart Home**
6. Click **Create**

### 2. Link your Tuya / Smart Life app account

1. In your project, go to **Devices** > **Link Tuya App Account**
2. Click **Add App Account**
3. Open the Tuya or Smart Life app on your phone
4. Go to **Me** > tap the scan icon in the top right
5. Scan the QR code displayed on iot.tuya.com
6. Confirm the linking in the app
7. Your devices should now appear in the **All Devices** tab

### 3. Subscribe to required API services

1. In your project, go to **Service API**
2. Click **Go to Authorize** (or find the service list)
3. Search for and subscribe to **IoT Core** (Free Trial)
4. Search for and subscribe to **Smart Lock Open Service** (Free Trial)

Both services are free for personal use. They may require periodic renewal (every ~6 months) — you'll get an email when it's time.

### 4. Enable remote unlock on your device

1. Open the **Tuya** or **Smart Life** app on your phone
2. Go to your lock device
3. Open the device **Settings**
4. Enable **Remote Unlock** (sometimes called "Remote Unlock Without Password")

### 5. Note your credentials

1. Go back to [iot.tuya.com](https://iot.tuya.com) > **Cloud** > your project > **Overview**
2. Copy your **Access ID** and **Access Secret** — you'll need them during setup

## EDG fork

Based on [the original Tuya Smart Lock project](https://github.com/nicolasglg/tuya-smart-lock) by nicolasglg (MIT license). See [CHANGELOG-EDG.md](CHANGELOG-EDG.md) for the security changes and limitations. Do not install both repositories at once: they share the same integration domain.

## Installation

**EDG 1.2.0 is a release candidate, not a production-ready release.** Read the [Italian installation and commissioning guide](docs/INSTALLAZIONE-E-COLLAUDO.md) before publishing or installing it.

### HACS (recommended)

1. Open HACS in Home Assistant
2. Click the 3 dots menu > **Custom repositories**
3. Add `emidelgo/tuya-smart-lock-edg` as **Integration**
4. Search for and install **Tuya Smart Lock**
5. Restart Home Assistant
6. Go to **Settings** > **Integrations** > **Add Integration** > search for **Tuya Smart Lock**
7. Want to make my day? Buy me a beer :) [![Buy Me A Beer](https://img.shields.io/badge/Buy%20Me%20A%20Beer-support-yellow?style=flat&logo=buy-me-a-coffee)](https://buymeacoffee.com/nicolasglg)

### Manual

1. Copy the `custom_components/tuya_smart_lock` folder to your Home Assistant `custom_components/` directory
2. Restart Home Assistant
3. Go to **Settings** > **Integrations** > **Add Integration** > search for **Tuya Smart Lock**

## Configuration

The integration uses a UI-based config flow — no YAML needed.

### Step 1: Enter your Tuya credentials

- **Access ID**: from your Tuya IoT project overview
- **Access Secret**: from your Tuya IoT project overview
- **API Region**: select the data center of your Tuya IoT project (Central Europe, Western Europe, Western America, Eastern America, China, India or Singapore). It is shown on your project overview on iot.tuya.com.

### Step 2: Select your device

The integration will automatically discover lock devices linked to your Tuya account. Select the device you want to control.

If you have multiple locks, add the integration once per device.

### Optional experimental push (EDG 1.2.0)

The existing configuration is preserved. After enabling production Message Service rules and AES-GCM in the Tuya project, enable **Enable experimental Tuya push** in the integration options. Read the [Italian push commissioning guide](docs/PUSH-1.2.0.md) before enabling this feature. It uses the project-level default production subscription; do not share that subscription with another consumer. A confirmed fresh motor event is required before reducing REST requests. No push event can initiate lock or unlock commands.

## Supported devices

**Reported tested by upstream (not independently validated for EDG 1.2.0):**
- Tuya Access Control (category `mk`, model WIFI_A)

**Should work with any Tuya lock/access control device that supports the Smart Lock Cloud API, including categories:**
- `mk` — Access control
- `ms` — Smart lock
- `jtmsbh` — Smart lock (legacy)
- `jtmspro` — Smart lock pro
- `gyms` — Gym locker
- `hotelms` — Hotel lock
- `videolock` — Video lock
- `photolock` — Photo lock

If your lock device uses the Tuya ticket-based unlock flow, it should work. If it doesn't, please [open an issue](https://github.com/emidelgo/tuya-smart-lock-edg/issues) with your device model and category.

## Limitations

- **Cloud-only**: Tuya locks do not support local control. Commands go through the Tuya Cloud API. If your internet is down, you can still use the physical keypad/badge/fingerprint on the device itself.
- **API trial renewal**: IoT Core and Smart Lock Open Service are free but require renewal approximately every 6 months on iot.tuya.com.
- **Conservative state (EDG 1.2.0 candidate)**: A command is treated as accepted only when both `success` and `result` are Boolean true. Acceptance by the cloud is not confirmation of physical movement. Both lock and unlock invalidate the previous state. No inferred locked state from auto-lock.
- **Timestamped reports**: `lock_motor_state` must be a Boolean in a timestamped shadow report (positive, not in the future). A successful read may return the same historical report indefinitely, including at startup. After a command, only a report strictly newer than the recorded operating attempt and the previous observed report floor can establish the displayed state. Reports produced before the response arrives can be accepted; old, out-of-order, conflicting, or untimestamped reports cannot establish a new state. A failed read clears the displayed state immediately; an already available entity becomes unavailable after three consecutive failed reads. A transport failure during a command still makes it unavailable immediately. Successful reads recover availability. The attributes `last_successful_read`, `last_reported_state`, `last_reported_at`, `consecutive_read_failures`, and `last_read_status` expose the distinction. An old report is not proof of present physical bolt position or device connectivity: the cloud may retain it even while the lock is offline. Keep the host clock synchronized.
- **Polling fallback**: When push is disabled or not confirmed, Home Assistant is configured to read approximately every 30 seconds. After a successful unlock, read at nominal offsets 1, 3 and 7 seconds plus auto-lock delay + 1, + 4 and + 10 seconds (deduplicated, at most six reads); stop on a usable locked report at or after the expected auto-lock window. After a successful lock, read at nominal offsets 1, 3, 7 and 15 seconds, stopping on a usable locked report. Actual timing includes cloud request duration. These reads never send another command. The polling interval is fixed in this candidate. Fallback is not real-time push and may consume 2,880 or more API requests per day per entity; check your API quota. Short external unlocks may not be observed at all.
- **Experimental push**: The timer checks every 30 seconds, but while push is active REST reads are suppressed until one-hour resynchronization or a necessary safety check. Disconnects resume fallback; a valid new motor report is required to activate push again. Only production IoT Core protocols 1000/1001 with AES-GCM and valid signatures are used. The pinned native dependency `pulsar-client==3.13.0` requires a compatible wheel. Push is off by default. See the [limitations and setup](docs/PUSH-1.2.0.md).
- **Concurrent actions**: A second command arriving while the first is running is rejected by the same entity, not queued by this integration. Later commands, other integrations, and remote cloud clients are not blocked. Do not retry an uncertain command automatically.
- **Bluetooth locks behind a gateway**: Commands may be delayed while the lock wakes. The cloud response alone does not establish that the door opened or closed.
- **Doorbell / visitor-request locks**: some Wi-Fi video and photo locks (often `jtmspro` / `photolock`) only accept a remote unlock while a visitor request (doorbell press or live video) is active. Outside that window, the cloud ignores unlock commands. The integration cannot open that window.
- **Remote locking**: many models only support remote unlocking. On those, the lock button has no effect and the lock re-locks itself through its own auto-lock.

- **Setup validation**: Remote unlock must be explicitly confirmed by Tuya. If verification fails, setup stops or offers a retry; some models may therefore no longer be configurable. Discovery is capped at 100 pages and rejects repeating cursors. Device identifiers must be alphanumeric with optional underscores and hyphens.

## Development and security

Run offline tests with `python -m unittest discover -s tests -v` (minimal suite needs no additional test packages; five AES-GCM tests require cryptography, already supplied by Home Assistant). The automatic CI uses pinned checkout and setup-python actions, read-only permissions and job timeouts. Dependabot proposes action updates for manual review. The HACS and hassfest workflow examples are deliberately outside `.github/workflows` until their upstream references and mutable container images can be reviewed and pinned. They are not active workflows. See [validator review](docs/VALIDATOR-REVIEW.md). See [SECURITY.md](SECURITY.md) and [CHANGELOG-EDG.md](CHANGELOG-EDG.md). Never commit credentials or raw device logs.

## Troubleshooting

| Problem | Fix |
|---------|-----|
| `uri path invalid` on lock/unlock | Your IoT Core or Smart Lock Open Service subscription has expired. Renew it on [iot.tuya.com](https://iot.tuya.com). |
| `permission deny` | Your Smart Life / Tuya app account is not linked to the IoT project. See Prerequisites step 2. |
| No devices found during setup | Make sure your app account is linked, the API Region matches your project's data center, and your device is a supported lock category. Enable debug logging for `custom_components.tuya_smart_lock` and retry: the log lists how many devices the project sees and their categories. |
| `not support this device` on unlock | The integration retries with Tuya's password-free open-door endpoint only for the exact legacy unsupported-device message. Never automatically retry uncertain commands. If both are refused, your lock model does not accept cloud remote unlocking. Please open an issue with the category and model and a minimal redacted log excerpt; never include credentials, tokens, tickets or device identifiers. |
| Unlock command succeeds but door doesn't open | Enable Remote Unlock in the Tuya / Smart Life app settings for your device. |
| `invalid_auth` during setup | Double-check your Access ID and Access Secret. Make sure you're using the credentials from the correct project. |

## Support

If this integration is useful to you, consider buying me a coffee!

[![Buy Me A Beer](https://www.buymeacoffee.com/assets/img/custom_images/orange_img.png)](https://buymeacoffee.com/nicolasglg)

## License

MIT License - see [LICENSE](LICENSE) for details.
