# wifi-login

> Auto-login daemon for college Wi-Fi captive portals — designed for **KDE Neon / Ubuntu**.

Automatically logs you into your college's captive portal every 20 minutes, runs silently as a `systemd` user service, and only activates when connected to the target SSID.

---

## Features

| Feature | Detail |
|---|---|
| **Auto-login** | Checks connectivity every 20 min; logs in if needed |
| **CSRF-aware** | Fetches the login page first to scrape hidden tokens |
| **SSID-aware** | Starts/stops automatically via NetworkManager dispatcher |
| **Systemd daemon** | Runs in the background; restarts on crash |
| **Rich CLI** | `setup`, `status`, `logs`, `login-now` commands |
| **Secure config** | Credentials stored in `~/.config/wifi-login/` (mode 600) |

---

## Quick Start

### 1. Install dependencies & files

```bash
sudo bash setup.sh
```

This will:
- Install `main.py` → `/usr/local/bin/wifi-login`
- Install the systemd user unit → `~/.config/systemd/user/wifi-login.service`
- Install the NM dispatcher → `/etc/NetworkManager/dispatcher.d/99-wifi-login`
- `pip install requests beautifulsoup4 rich` for your user

### 2. Configure credentials

```bash
wifi-login setup
```

The wizard asks for:
- Your college SSID (e.g. `College_WiFi`)
- Your username / password
- The login URL (or `auto` to detect automatically)
- The HTML field names for the login form

### 3. Check status

```bash
wifi-login status    # connectivity, last-login time, daemon state
wifi-login logs      # tail journalctl output
wifi-login login-now # force an immediate login attempt
```

---

## How to Find Your Portal's POST Parameters (Browser DevTools)

The captive portal submits your credentials via an HTML form. You need to find the **POST URL** and **form field names**.

### Step-by-step

1. Open your browser and connect to the college Wi-Fi. The login page should appear automatically (or visit `http://example.com` to trigger the redirect).

2. Open **DevTools** — press `F12` or `Ctrl+Shift+I`.

3. Go to the **Network** tab. Make sure **Preserve log** is checked.

4. Type your credentials and click **Login / Submit**.

5. In the Network tab, look for a **POST** request (or GET). Click it.

6. In the **Headers** panel, note:
   - **Request URL** — this is your `login_url`
   - **Request Method** — `POST` or `GET`

7. Scroll down to **Form Data** (Chrome) or **Request Payload** (Firefox). You'll see something like:
   ```
   username: yourStudentID
   password: yourPassword
   csrf_token: abc123xyz
   dst: http://example.com
   ```
   The field names (left of the colon) are `username_field` and `password_field`.
   Any other fields like `csrf_token` or `dst` should be added as `extra_fields`.

8. Enter these values during `wifi-login setup`.

> **Tip:** If the portal uses CSRF tokens that change every session, `wifi-login` handles this automatically — it fetches the login page first and scrapes all hidden `<input>` fields before posting.

---

## Configuration File

Stored at `~/.config/wifi-login/config.ini` (mode 600):

```ini
[wifi]
ssid = College_WiFi

[credentials]
username = yourStudentID
password = yourPassword

[portal]
login_url      = https://wifi.college.edu/login    ; or "auto"
username_field = username
password_field = password
method         = POST
extra_fields   = dst=http://example.com&magic=1   ; optional
```

Edit directly or re-run `wifi-login setup`.

---

## Systemd Service

The service runs as a **user** service (no root needed after install):

```bash
# Start manually
systemctl --user start wifi-login.service

# Enable at login
systemctl --user enable wifi-login.service

# Check status
systemctl --user status wifi-login.service

# View logs
journalctl --user -u wifi-login.service -f
```

The NetworkManager dispatcher script automatically starts/stops the service when you connect to or disconnect from the target SSID — no manual intervention needed.

---

## File Layout

```
wifi-login/
├── main.py                    # Main CLI + daemon (installed to /usr/local/bin/wifi-login)
├── wifi-login.service         # systemd user unit
├── wifi-login-dispatcher.sh   # NM dispatcher script
├── setup.sh                   # One-shot install script
└── README.md                  # This file
```

After `setup.sh`:
```
/usr/local/bin/wifi-login
~/.config/wifi-login/config.ini
~/.config/wifi-login/state.json
~/.config/systemd/user/wifi-login.service
/etc/NetworkManager/dispatcher.d/99-wifi-login
```

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `wifi-login: command not found` | Run `sudo bash setup.sh` again |
| Login always fails | Run `wifi-login login-now` and check the output; verify field names in DevTools |
| Service won't start | Check `journalctl --user -u wifi-login.service` |
| Portal uses HTTPS with self-signed cert | Already handled — `requests` has `verify=False` |
| Need to update password | Run `wifi-login setup` again |
| Dispatcher not firing | Check `sudo journalctl -t wifi-login` after reconnecting |

---

## Requirements

- Python 3.8+
- `requests`, `beautifulsoup4`, `rich` (installed by `setup.sh`)
- NetworkManager (`nmcli`)
- systemd

Tested on **KDE Neon 6 / Ubuntu 22.04+**.
