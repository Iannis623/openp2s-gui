# OpenP2S GUI

A Linux desktop interface for [OpenP2S](https://github.com/wyruweso/openp2s). It imports Azure VPN Client XML profiles and lets you connect to Azure VPN Gateway with Microsoft Entra ID. The app shows tunnel status, the assigned address, and recent connection activity.

## Screenshots

These screenshots show the app in a simulated studio network. Profiles, gateway names, addresses, and activity are fictional.

### Tunnel dashboard

![OpenP2S GUI connected to the fictional Northstar Studio profile, showing three saved profiles and the assigned tunnel address](docs/screenshots/connected.png)

| Browser sign-in | Connection activity |
| --- | --- |
| [![OpenP2S GUI waiting for Microsoft Entra sign-in in the browser](docs/screenshots/browser-sign-in.png)](docs/screenshots/browser-sign-in.png) | [![Activity window showing simulated authentication, certificate verification, Azure routes, and DNS setup](docs/screenshots/connection-activity.png)](docs/screenshots/connection-activity.png) |
| The connection screen shows when to finish Microsoft sign-in in the browser. | The Activity window shows the steps behind the connection status. |

## Install on Ubuntu

Use an x86-64 Ubuntu desktop with Python 3, PyQt6, `dpkg-deb`, and a desktop password dialog helper such as Zenity. The application and its menu entry install for the current user.

```sh
sudo apt install python3-pyqt6 zenity
python3 tools/build-installer.py
dist/install-openp2s-gui.pyz
```

Open **OpenP2S GUI** from the application menu, import the original Azure VPN Client XML file from your VPN administrator, and click **Connect**. Complete Microsoft sign-in in your browser. Ubuntu may open a separate window to authorize the VPN tunnel.

Keep Azure VPN profiles private. They can contain the shared `serversecret` used by the gateway. When reporting an issue, share the error text with credentials, tenant identifiers, gateway names, and account details removed.

## Backend

The GUI runs the OpenP2S CLI and prefers a system copy in `/usr/bin` or `/usr/local/bin` when available. The installer also provides OpenP2S 0.3.0 as a portable fallback. This independent client uses a bundled OpenVPN build and stores Entra session material as documented in its [security notes](https://github.com/wyruweso/openp2s/blob/v0.3.0/docs/SECURITY.md). Newer OpenVPN and Node.js releases have security fixes beyond those bundled in 0.3.0.

To run from source against a system copy of OpenP2S:

```sh
/usr/bin/python3 app/openp2s-desktop.py
```

To use a portable copy, add `--backend /absolute/path/to/openp2s`. The GUI passes authorization through the system `sudo` program and a desktop password helper. Microsoft Entra credentials are entered through the browser.

## License

OpenP2S GUI is licensed under GPL-2.0-only. The installer includes the separately distributed OpenP2S release and the corresponding source archives for OpenP2S and its OpenVPN build. Original notices and license terms are included with the upstream package.
