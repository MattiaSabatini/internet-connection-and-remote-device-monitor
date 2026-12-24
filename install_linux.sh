#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
config_file="$project_dir/config.json"
env_file="$project_dir/.env"
venv_dir="$project_dir/.venv"
service_dir="$HOME/.config/systemd/user"
service_file="$service_dir/internet-connection-and-remote-device-monitor.service"
autostart_dir="$HOME/.config/autostart"
autostart_file="$autostart_dir/internet-connection-and-remote-device-monitor-gui.desktop"
desktop_dir="$HOME/Desktop"
legacy_service_file="$service_dir/remote-modem-monitor.service"
legacy_autostart_file="$autostart_dir/remote-modem-monitor-gui.desktop"
previous_service_file="$service_dir/remote-network-monitor.service"
previous_autostart_file="$autostart_dir/remote-network-monitor-gui.desktop"

if [[ ! -f "$config_file" ]]; then
    echo "Configuration is missing. Copy config.example.json to config.json and edit it first." >&2
    exit 1
fi
if [[ ! -f "$env_file" ]]; then
    echo "Notification configuration is missing. Copy .env.example to .env and edit it first." >&2
    exit 1
fi

python3 -m venv "$venv_dir"
"$venv_dir/bin/python" -m pip install --upgrade pip
"$venv_dir/bin/python" -m pip install -r "$project_dir/requirements.txt"

mkdir -p "$service_dir"
cat > "$service_file" <<EOF
[Unit]
Description=Internet Connection & Remote Device Monitor
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$project_dir
ExecStart="$venv_dir/bin/python" "$project_dir/monitor.py" --watchdog
WatchdogSec=105s
NotifyAccess=main
Restart=always
RestartSec=10
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=default.target
EOF

if systemctl --user list-unit-files remote-modem-monitor.service --no-legend 2>/dev/null | grep -q remote-modem-monitor; then
    systemctl --user disable --now remote-modem-monitor.service || true
fi
if systemctl --user list-unit-files remote-network-monitor.service --no-legend 2>/dev/null | grep -q remote-network-monitor; then
    systemctl --user disable --now remote-network-monitor.service || true
fi
rm -f -- "$legacy_service_file" "$legacy_autostart_file" "$previous_service_file" "$previous_autostart_file"
if [[ -d "$desktop_dir" ]]; then
    rm -f -- "$desktop_dir/remote-modem-monitor.desktop" "$desktop_dir/remote-network-monitor.desktop"
fi

systemctl --user daemon-reload
systemctl --user enable internet-connection-and-remote-device-monitor.service
systemctl --user restart internet-connection-and-remote-device-monitor.service

mkdir -p "$autostart_dir"
cat > "$autostart_file" <<EOF
[Desktop Entry]
Type=Application
Name=Internet Connection & Remote Device Monitor
Comment=Internet connection and remote device status, settings, and event logs
Exec="$venv_dir/bin/python" "$project_dir/gui.py" --minimized
Icon=$project_dir/assets/internet-connection-and-remote-device-monitor.png
Terminal=false
X-GNOME-Autostart-enabled=true
Categories=Network;Utility;
EOF
chmod +x "$autostart_file"

if [[ -d "$desktop_dir" ]]; then
    cp "$autostart_file" "$desktop_dir/internet-connection-and-remote-device-monitor.desktop"
    sed -i '/^X-GNOME-Autostart-enabled=/d' "$desktop_dir/internet-connection-and-remote-device-monitor.desktop"
    chmod +x "$desktop_dir/internet-connection-and-remote-device-monitor.desktop"
fi

echo "Internet Connection & Remote Device Monitor is installed and running as a systemd user service."
echo "The GUI will start automatically at the next graphical login."
echo "For monitoring before login, an administrator may run: sudo loginctl enable-linger $USER"
