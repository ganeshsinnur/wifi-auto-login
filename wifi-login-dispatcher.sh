#!/bin/bash
# /etc/NetworkManager/dispatcher.d/99-wifi-login
# Starts/stops the wifi-login daemon based on connected SSID.
# NM passes: $1=interface  $2=action
# NM environment includes: $CONNECTION_ID

INTERFACE="$1"
ACTION="$2"

# Find the first human user (UID >= 1000)
REAL_USER=$(getent passwd | awk -F: '$3 >= 1000 && $3 < 65534 {print $1; exit}')
CONFIG_FILE="/home/${REAL_USER}/.config/wifi-login/config.ini"

TARGET_SSID="College_WiFi"
if [[ -f "$CONFIG_FILE" ]]; then
    PARSED=$(python3 -c "
import configparser
cfg = configparser.ConfigParser()
cfg.read('$CONFIG_FILE')
print(cfg.get('wifi', 'ssid', fallback='College_WiFi'))
" 2>/dev/null)
    [[ -n "$PARSED" ]] && TARGET_SSID="$PARSED"
fi

CURRENT_SSID=$(nmcli -t -f active,ssid dev wifi 2>/dev/null | awk -F: '/^yes:/{print $2; exit}')
ACTIVE_FLAG_DIR="/run/wifi-login"
ACTIVE_FLAG="$ACTIVE_FLAG_DIR/active"

start_service() {
    local user="$1"
    local uid; uid=$(id -u "$user" 2>/dev/null) || return
    mkdir -p "$ACTIVE_FLAG_DIR"
    touch "$ACTIVE_FLAG"
    su -c "XDG_RUNTIME_DIR=/run/user/${uid} systemctl --user start wifi-login.service" "$user"
    logger -t wifi-login "Started daemon for SSID: $TARGET_SSID (user: $user)"
}

stop_service() {
    local user="$1"
    local uid; uid=$(id -u "$user" 2>/dev/null) || return
    rm -f "$ACTIVE_FLAG"
    su -c "XDG_RUNTIME_DIR=/run/user/${uid} systemctl --user stop wifi-login.service" "$user"
    logger -t wifi-login "Stopped daemon (left target SSID or disconnected)"
}

case "$ACTION" in
    up|connectivity-change)
        [[ "$CURRENT_SSID" == "$TARGET_SSID" ]] && start_service "$REAL_USER"
        ;;
    down|pre-down)
        stop_service "$REAL_USER"
        ;;
esac

exit 0
