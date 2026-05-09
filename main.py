#!/usr/bin/env python3
"""
wifi-login — Auto-login CLI for college Wi-Fi captive portals.
Runs as a background daemon via systemd; triggered by NetworkManager dispatcher.
"""

import argparse
import configparser
import datetime
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

import requests
from bs4 import BeautifulSoup
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from rich import box
from rich.live import Live
from rich.spinner import Spinner
from rich.prompt import Prompt, Confirm
from rich.rule import Rule

# ──────────────────────────────────────────────
#  Constants & paths
# ──────────────────────────────────────────────

APP_NAME        = "wifi-login"
CONFIG_DIR      = Path.home() / ".config" / APP_NAME
CONFIG_FILE     = CONFIG_DIR / "config.ini"
STATE_FILE      = CONFIG_DIR / "state.json"
LOG_FILE        = CONFIG_DIR / "wifi-login.log"

CHECK_INTERVAL  = 20 * 60          # seconds between re-login attempts
PING_TARGET     = "1.1.1.1"
PING_TIMEOUT    = 5                 # seconds
HTTP_TIMEOUT    = 15                # seconds
CAPTIVE_PROBES  = [                 # common captive-portal probe URLs
    "http://connectivitycheck.gstatic.com/generate_204",
    "http://nmcheck.gnome.org/check_network_status.txt",
    "http://www.msftconnecttest.com/connecttest.txt",
    "http://captive.apple.com/hotspot-detect.html",
]

console = Console()

# ──────────────────────────────────────────────
#  Helpers — config & state
# ──────────────────────────────────────────────

def ensure_dirs() -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.touch(mode=0o600, exist_ok=True)
    STATE_FILE.touch(mode=0o600, exist_ok=True)

def load_config() -> configparser.ConfigParser:
    cfg = configparser.ConfigParser()
    cfg.read(CONFIG_FILE)
    return cfg

def save_config(cfg: configparser.ConfigParser) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    with open(CONFIG_FILE, "w") as f:
        cfg.write(f)
    os.chmod(CONFIG_FILE, 0o600)

def load_state() -> dict:
    try:
        text = STATE_FILE.read_text().strip()
        return json.loads(text) if text else {}
    except (json.JSONDecodeError, FileNotFoundError):
        return {}

def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2))
    os.chmod(STATE_FILE, 0o600)

def log(msg: str, level: str = "INFO") -> None:
    timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{timestamp}] [{level}] {msg}\n"
    try:
        with open(LOG_FILE, "a") as f:
            f.write(line)
    except OSError:
        pass
    # Also emit to stderr so journalctl captures it
    print(line.rstrip(), file=sys.stderr)

# ──────────────────────────────────────────────
#  Helpers — network
# ──────────────────────────────────────────────

def get_current_ssid() -> str | None:
    """Return the SSID of the currently connected Wi-Fi network, or None."""
    try:
        result = subprocess.run(
            ["nmcli", "-t", "-f", "active,ssid", "dev", "wifi"],
            capture_output=True, text=True, timeout=5,
        )
        for line in result.stdout.splitlines():
            parts = line.split(":", 1)
            if len(parts) == 2 and parts[0].strip().lower() == "yes":
                return parts[1].strip()
    except (subprocess.TimeoutExpired, FileNotFoundError):
        pass
    return None

def has_internet() -> bool:
    """Ping 1.1.1.1 to check real internet access."""
    try:
        result = subprocess.run(
            ["ping", "-c", "1", "-W", str(PING_TIMEOUT), PING_TARGET],
            capture_output=True, timeout=PING_TIMEOUT + 2,
        )
        return result.returncode == 0
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False

def detect_captive_portal() -> str | None:
    """
    Try each probe URL. If we get a redirect to a non-probe address,
    that redirect URL is the captive portal login page.
    Returns the portal URL or None if no captive portal detected.
    """
    for probe in CAPTIVE_PROBES:
        try:
            resp = requests.get(
                probe,
                allow_redirects=False,
                timeout=HTTP_TIMEOUT,
                headers={"User-Agent": "Mozilla/5.0 (wifi-login bot)"},
            )
            if resp.status_code in (301, 302, 303, 307, 308):
                location = resp.headers.get("Location", "")
                if location and not location.startswith(probe):
                    return location
            # 204 or 200 with matching content → no captive portal for this probe
        except requests.RequestException:
            continue
    return None

# ──────────────────────────────────────────────
#  Core — login logic
# ──────────────────────────────────────────────

def fetch_csrf(session: requests.Session, portal_url: str) -> dict:
    """
    GET the login page and scrape any hidden form fields (CSRF tokens, etc.).
    Returns a dict of {field_name: field_value}.
    """
    extra_fields: dict = {}
    try:
        resp = session.get(portal_url, timeout=HTTP_TIMEOUT, verify=False)
        soup = BeautifulSoup(resp.text, "html.parser")
        for tag in soup.find_all("input", {"type": "hidden"}):
            name  = tag.get("name")
            value = tag.get("value", "")
            if name:
                extra_fields[name] = value
        log(f"Scraped hidden fields from login page: {list(extra_fields.keys())}")
    except requests.RequestException as e:
        log(f"Warning: could not fetch login page ({e})", "WARN")
    return extra_fields

def do_login(cfg: configparser.ConfigParser) -> bool:
    """
    Perform the captive-portal login.
    Returns True on success, False on failure.
    """
    portal = cfg.get("portal", "login_url",    fallback="")
    method = cfg.get("portal", "method",        fallback="POST").upper()
    user_f = cfg.get("portal", "username_field", fallback="username")
    pass_f = cfg.get("portal", "password_field", fallback="password")
    username = cfg.get("credentials", "username", fallback="")
    password = cfg.get("credentials", "password", fallback="")

    # Extra custom fields (e.g. magic=1&dst=...)
    extra_raw = cfg.get("portal", "extra_fields", fallback="")
    extra_fields: dict = {}
    if extra_raw:
        try:
            for pair in extra_raw.split("&"):
                k, _, v = pair.partition("=")
                extra_fields[k.strip()] = v.strip()
        except Exception:
            pass

    if not portal or not username or not password:
        log("Incomplete config — run: wifi-login setup", "ERROR")
        return False

    session = requests.Session()
    session.verify = False  # many campus portals use self-signed certs

    # Step 1: detect portal URL if not explicitly configured
    actual_portal = portal
    if not actual_portal or actual_portal == "auto":
        log("Login URL set to 'auto' — detecting captive portal …")
        actual_portal = detect_captive_portal()
        if not actual_portal:
            log("Could not detect captive portal URL.", "ERROR")
            return False
        log(f"Detected portal: {actual_portal}")

    # Step 2: fetch CSRF / hidden fields
    csrf_fields = fetch_csrf(session, actual_portal)

    # Step 3: build payload
    payload = {
        user_f: username,
        pass_f: password,
        **csrf_fields,
        **extra_fields,
    }
    log(f"Posting to {actual_portal} with fields: {list(payload.keys())}")

    # Step 4: POST (or GET) to login endpoint
    try:
        if method == "GET":
            resp = session.get(actual_portal, params=payload, timeout=HTTP_TIMEOUT)
        else:
            resp = session.post(actual_portal, data=payload, timeout=HTTP_TIMEOUT)

        log(f"Login response: HTTP {resp.status_code}")

        # Heuristic success check — look for common failure phrases
        body_lower = resp.text.lower()
        failure_phrases = [
            "invalid", "incorrect", "wrong", "failed", "error",
            "authentication failed", "login failed",
        ]
        for phrase in failure_phrases:
            if phrase in body_lower:
                log(f"Login likely failed — found '{phrase}' in response.", "WARN")
                return False

        return True

    except requests.exceptions.Timeout:
        log("Login request timed out.", "ERROR")
    except requests.exceptions.ConnectionError as e:
        log(f"Connection error during login: {e}", "ERROR")
    except requests.RequestException as e:
        log(f"Unexpected request error: {e}", "ERROR")

    return False

# ──────────────────────────────────────────────
#  Daemon loop
# ──────────────────────────────────────────────

def daemon_loop(cfg: configparser.ConfigParser) -> None:
    """
    Main daemon loop: called by the systemd service.
    Checks connectivity every CHECK_INTERVAL seconds.
    """
    target_ssid = cfg.get("wifi", "ssid", fallback="")
    log(f"Daemon started. Target SSID: '{target_ssid}'. Interval: {CHECK_INTERVAL}s")

    def _graceful_exit(signum, frame):
        log("Received shutdown signal — daemon exiting.")
        sys.exit(0)

    signal.signal(signal.SIGTERM, _graceful_exit)
    signal.signal(signal.SIGINT,  _graceful_exit)

    while True:
        current_ssid = get_current_ssid()

        if target_ssid and current_ssid != target_ssid:
            log(f"Not on target SSID (current: '{current_ssid}') — sleeping.")
            time.sleep(60)
            continue

        if has_internet():
            log("Internet access OK — no login needed.")
            state = load_state()
            # Record last-checked time even if we didn't log in
            save_state({**state, "last_checked": datetime.datetime.now().isoformat()})
        else:
            log("No internet access — attempting portal login …")
            success = do_login(cfg)
            state = load_state()
            now   = datetime.datetime.now().isoformat()
            if success:
                log("Login succeeded ✓")
                save_state({**state, "last_login": now, "last_checked": now, "status": "ok"})
            else:
                log("Login failed ✗", "ERROR")
                save_state({**state, "last_checked": now, "status": "failed"})

        time.sleep(CHECK_INTERVAL)

# ──────────────────────────────────────────────
#  CLI commands
# ──────────────────────────────────────────────

def cmd_setup(_args) -> None:
    """Interactive setup wizard."""
    ensure_dirs()
    cfg = load_config()

    console.print(Rule("[bold cyan]wifi-login Setup Wizard[/bold cyan]"))
    console.print()

    # ── Wi-Fi SSID ──
    console.print("[bold yellow]Step 1/4[/bold yellow] — [white]Wi-Fi Network[/white]")
    ssid = Prompt.ask(
        "  Enter the exact SSID of your college Wi-Fi",
        default=cfg.get("wifi", "ssid", fallback="College_WiFi"),
    )
    if not cfg.has_section("wifi"):
        cfg.add_section("wifi")
    cfg.set("wifi", "ssid", ssid)
    console.print()

    # ── Credentials ──
    console.print("[bold yellow]Step 2/4[/bold yellow] — [white]Credentials[/white]")
    username = Prompt.ask(
        "  Username (student ID / email)",
        default=cfg.get("credentials", "username", fallback=""),
    )
    import getpass
    password = getpass.getpass("  Password: ")
    if not cfg.has_section("credentials"):
        cfg.add_section("credentials")
    cfg.set("credentials", "username", username)
    cfg.set("credentials", "password", password)
    console.print()

    # ── Portal URL ──
    console.print("[bold yellow]Step 3/4[/bold yellow] — [white]Captive Portal[/white]")
    console.print(
        "  [dim]Set to [bold]auto[/bold] to let the tool detect the redirect URL automatically.\n"
        "  Or paste the exact POST URL found via Browser DevTools (see README).[/dim]"
    )
    login_url = Prompt.ask(
        "  Login URL",
        default=cfg.get("portal", "login_url", fallback="auto"),
    )
    console.print()

    console.print("[bold yellow]Step 4/4[/bold yellow] — [white]Form Field Names[/white]")
    console.print(
        "  [dim]These are the [bold]name[/bold] attributes of the username/password inputs\n"
        "  in the portal's HTML form (check DevTools → Network → Form Data).[/dim]"
    )
    user_field = Prompt.ask(
        "  Username field name",
        default=cfg.get("portal", "username_field", fallback="username"),
    )
    pass_field = Prompt.ask(
        "  Password field name",
        default=cfg.get("portal", "password_field", fallback="password"),
    )
    method = Prompt.ask(
        "  Request method",
        choices=["POST", "GET"],
        default=cfg.get("portal", "method", fallback="POST"),
    )
    extra = Prompt.ask(
        "  Extra fields (key=value&key2=value2, leave blank if none)",
        default=cfg.get("portal", "extra_fields", fallback=""),
    )

    if not cfg.has_section("portal"):
        cfg.add_section("portal")
    cfg.set("portal", "login_url",      login_url)
    cfg.set("portal", "username_field", user_field)
    cfg.set("portal", "password_field", pass_field)
    cfg.set("portal", "method",         method)
    cfg.set("portal", "extra_fields",   extra)

    save_config(cfg)
    console.print()
    console.print(
        Panel(
            f"[green]✓[/green] Configuration saved to [cyan]{CONFIG_FILE}[/cyan]\n\n"
            "Next steps:\n"
            "  1. Run [bold]sudo bash setup.sh[/bold] to install the systemd service.\n"
            "  2. Run [bold]wifi-login status[/bold] to verify everything is working.",
            title="[bold green]Setup Complete[/bold green]",
            border_style="green",
        )
    )

def cmd_status(_args) -> None:
    """Show current connectivity and last-login info."""
    ensure_dirs()
    cfg   = load_config()
    state = load_state()

    # Gather info
    ssid       = cfg.get("wifi",        "ssid",      fallback="[not set]")
    username   = cfg.get("credentials", "username",  fallback="[not set]")
    portal_url = cfg.get("portal",      "login_url", fallback="[not set]")

    current_ssid = get_current_ssid()
    on_target    = current_ssid == ssid if ssid != "[not set]" else False
    internet_ok  = has_internet()
    last_login   = state.get("last_login",   "Never")
    last_checked = state.get("last_checked", "Never")
    login_status = state.get("status",       "unknown")

    # Build the status table
    table = Table(box=box.ROUNDED, show_header=False, padding=(0, 2))
    table.add_column("Field",  style="bold cyan",  min_width=20)
    table.add_column("Value",  style="white")

    table.add_row("Target SSID",    ssid)
    table.add_row("Current SSID",   current_ssid or "[dim]disconnected[/dim]")
    table.add_row(
        "On Target Network",
        "[green]Yes ✓[/green]" if on_target else "[red]No ✗[/red]",
    )
    table.add_row(
        "Internet Access",
        "[green]Yes ✓[/green]" if internet_ok else "[red]No ✗[/red]",
    )
    table.add_row("Username",       username)
    table.add_row("Portal URL",     portal_url)
    table.add_row("Last Login",     last_login)
    table.add_row("Last Checked",   last_checked)
    table.add_row(
        "Last Login Result",
        "[green]ok[/green]"     if login_status == "ok"
        else "[red]failed[/red]" if login_status == "failed"
        else f"[dim]{login_status}[/dim]",
    )

    # Systemd service status
    try:
        svc_result = subprocess.run(
            ["systemctl", "--user", "is-active", "wifi-login.service"],
            capture_output=True, text=True,
        )
        svc_active = svc_result.stdout.strip()
    except FileNotFoundError:
        svc_active = "unknown"

    table.add_row(
        "Daemon Service",
        "[green]active[/green]" if svc_active == "active"
        else f"[yellow]{svc_active}[/yellow]",
    )

    console.print()
    console.print(
        Panel(table, title="[bold cyan]wifi-login Status[/bold cyan]", border_style="cyan")
    )
    console.print()

def cmd_logs(args) -> None:
    """Tail the journalctl log for the service."""
    lines = getattr(args, "lines", 50)
    console.print(Rule("[bold cyan]wifi-login Journal Logs[/bold cyan]"))
    try:
        subprocess.run(
            ["journalctl", "--user", "-u", "wifi-login.service",
             "-n", str(lines), "--no-pager", "--output=short-iso"],
        )
    except FileNotFoundError:
        # Fallback: show the local log file
        console.print("[yellow]journalctl not available — showing local log file.[/yellow]\n")
        if LOG_FILE.exists():
            log_lines = LOG_FILE.read_text().splitlines()
            for line in log_lines[-lines:]:
                console.print(line)
        else:
            console.print("[dim]No logs yet.[/dim]")

def cmd_run(_args) -> None:
    """Start the daemon loop (called by systemd unit)."""
    ensure_dirs()
    cfg = load_config()
    log("=== wifi-login daemon starting ===")
    daemon_loop(cfg)

def cmd_login_now(_args) -> None:
    """Trigger an immediate login attempt (useful for testing)."""
    ensure_dirs()
    cfg = load_config()
    with console.status("[cyan]Checking connectivity …[/cyan]"):
        internet = has_internet()

    if internet:
        console.print("[green]✓ Internet access is already available.[/green]")
        return

    console.print("[yellow]No internet — attempting login …[/yellow]")
    with console.status("[cyan]Logging in …[/cyan]"):
        success = do_login(cfg)

    if success:
        console.print("[green]✓ Login successful![/green]")
        state = load_state()
        now = datetime.datetime.now().isoformat()
        save_state({**state, "last_login": now, "last_checked": now, "status": "ok"})
    else:
        console.print("[red]✗ Login failed. Check your config with: wifi-login setup[/red]")

def cmd_version(_args) -> None:
    console.print(
        Panel(
            "[bold cyan]wifi-login[/bold cyan]  [white]v1.0.0[/white]\n"
            "[dim]Auto-login daemon for college Wi-Fi captive portals.\n"
            "Written in Python 3 · systemd + NetworkManager integration[/dim]",
            border_style="cyan",
        )
    )

# ──────────────────────────────────────────────
#  Entry-point
# ──────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wifi-login",
        description="Auto-login daemon for college Wi-Fi captive portals.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  wifi-login setup          # interactive setup wizard\n"
            "  wifi-login status         # show current state\n"
            "  wifi-login logs           # tail journalctl logs\n"
            "  wifi-login login-now      # force an immediate login attempt\n"
            "  wifi-login run            # start the daemon (called by systemd)\n"
        ),
    )
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    sub.add_parser("setup",      help="Interactive setup wizard")
    sub.add_parser("login-now",  help="Trigger an immediate login attempt")

    p_status = sub.add_parser("status", help="Show connectivity and last-login info")

    p_logs = sub.add_parser("logs", help="View journalctl logs for the service")
    p_logs.add_argument("-n", "--lines", type=int, default=50, help="Number of lines to show (default: 50)")

    sub.add_parser("run",     help="Start the background daemon (used by systemd)")
    sub.add_parser("version", help="Show version info")

    return parser

def main() -> None:
    # Print a compact banner on every interactive call
    if len(sys.argv) > 1 and sys.argv[1] not in ("run",):
        console.print(
            Text("  wifi-login  ", style="bold white on #0066cc")
            + Text(" auto captive-portal login  ", style="dim"),
            highlight=False,
        )
        console.print()

    parser  = build_parser()
    args    = parser.parse_args()

    dispatch = {
        "setup":      cmd_setup,
        "status":     cmd_status,
        "logs":       cmd_logs,
        "run":        cmd_run,
        "login-now":  cmd_login_now,
        "version":    cmd_version,
    }

    if args.command in dispatch:
        dispatch[args.command](args)
    else:
        parser.print_help()

if __name__ == "__main__":
    main()
