#!/usr/bin/env bash
# setup.sh — Install wifi-login on KDE Neon / Ubuntu
# Run with: sudo bash setup.sh
set -euo pipefail

# ─── Colour helpers ───────────────────────────────────────────────────────────
GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; CYAN='\033[0;36m'; NC='\033[0m'
ok()   { echo -e "${GREEN}  ✓ $*${NC}"; }
info() { echo -e "${CYAN}  → $*${NC}"; }
warn() { echo -e "${YELLOW}  ⚠ $*${NC}"; }
die()  { echo -e "${RED}  ✗ $*${NC}" >&2; exit 1; }

echo -e "\n${CYAN}╔══════════════════════════════════════╗"
echo    "║   wifi-login  ·  Setup Script        ║"
echo -e "╚══════════════════════════════════════╝${NC}\n"

# ─── Must be root ─────────────────────────────────────────────────────────────
[[ $EUID -eq 0 ]] || die "Please run as root: sudo bash setup.sh"

# ─── Detect the real user ─────────────────────────────────────────────────────
if [[ -n "${SUDO_USER:-}" ]]; then
    REAL_USER="$SUDO_USER"
else
    REAL_USER=$(getent passwd | awk -F: '$3 >= 1000 && $3 < 65534 {print $1; exit}')
fi
REAL_HOME=$(getent passwd "$REAL_USER" | cut -d: -f6)
info "Installing for user: ${REAL_USER} (home: ${REAL_HOME})"

# ─── Check Python 3 ───────────────────────────────────────────────────────────
python3 --version &>/dev/null || die "Python 3 is not installed."
ok "Python 3 found: $(python3 --version)"

# ─── Install Python dependencies ─────────────────────────────────────────────
info "Installing Python dependencies (requests, beautifulsoup4, rich) …"
if command -v pip3 &>/dev/null; then
    sudo -u "$REAL_USER" pip3 install --user requests beautifulsoup4 rich \
        || warn "pip install had issues — dependencies may already be present."
else
    warn "pip3 not found — install manually: pip3 install requests beautifulsoup4 rich"
fi
ok "Python dependencies installed."

# ─── Install main script ──────────────────────────────────────────────────────
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
install -m 755 "${SCRIPT_DIR}/main.py" /usr/local/bin/wifi-login
ok "Installed /usr/local/bin/wifi-login"

# ─── Install systemd user service ────────────────────────────────────────────
SYSTEMD_USER_DIR="${REAL_HOME}/.config/systemd/user"
mkdir -p "$SYSTEMD_USER_DIR"
cp "${SCRIPT_DIR}/wifi-login.service" "${SYSTEMD_USER_DIR}/wifi-login.service"
chown -R "${REAL_USER}:${REAL_USER}" "${SYSTEMD_USER_DIR}"
ok "Installed systemd user unit → ${SYSTEMD_USER_DIR}/wifi-login.service"

# Enable lingering so user services survive logout
loginctl enable-linger "$REAL_USER" 2>/dev/null && ok "Enabled loginctl linger for ${REAL_USER}"

# Reload systemd for that user
sudo -u "$REAL_USER" \
    XDG_RUNTIME_DIR="/run/user/$(id -u "$REAL_USER")" \
    systemctl --user daemon-reload 2>/dev/null && ok "systemd user daemon reloaded."

# ─── Install NetworkManager dispatcher ───────────────────────────────────────
NM_DISPATCHER_DIR="/etc/NetworkManager/dispatcher.d"
mkdir -p "$NM_DISPATCHER_DIR"
install -m 755 "${SCRIPT_DIR}/wifi-login-dispatcher.sh" \
    "${NM_DISPATCHER_DIR}/99-wifi-login"
ok "Installed NM dispatcher → ${NM_DISPATCHER_DIR}/99-wifi-login"

# Create the runtime flag directory
mkdir -p /run/wifi-login
ok "Created /run/wifi-login flag directory."

echo -e "\n${GREEN}╔══════════════════════════════════════════════════╗"
echo    "║  Setup complete!  Next steps:                    ║"
echo    "║                                                  ║"
echo    "║  1. Run:  wifi-login setup                       ║"
echo    "║     (enter your SSID, username, password)        ║"
echo    "║                                                  ║"
echo    "║  2. Connect to your college Wi-Fi.               ║"
echo    "║     The daemon will start automatically.         ║"
echo    "║                                                  ║"
echo    "║  3. Check:  wifi-login status                    ║"
echo    "║             wifi-login logs                      ║"
echo -e "╚══════════════════════════════════════════════════╝${NC}\n"
