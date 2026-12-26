#!/usr/bin/env bash
# Installs the plane logger beside the PhoneBox plane-radar add-on and
# starts it as a systemd user service. radar.py itself is not modified
# (a timestamped backup copy is made anyway, just in case).
set -euo pipefail

RADAR_DIR="$HOME/Phone-box-plugins/phonebox-plane-radar-master"
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ ! -f "$RADAR_DIR/radar.py" ]; then
  echo "Couldn't find radar.py in $RADAR_DIR"
  echo "If your add-on lives somewhere else, edit RADAR_DIR at the top of this script."
  exit 1
fi
if [ ! -f "$RADAR_DIR/config.json" ]; then
  echo "No config.json in $RADAR_DIR yet — run the radar's install.py first."
  exit 1
fi

cp "$RADAR_DIR/radar.py" "$RADAR_DIR/radar.py.bak-$(date +%Y%m%d-%H%M%S)"
cp "$SRC_DIR/plane_logger.py" "$RADAR_DIR/plane_logger.py"

mkdir -p "$HOME/.config/systemd/user"
cat > "$HOME/.config/systemd/user/phonebox-plane-logger.service" <<EOF
[Unit]
Description=PhoneBox plane visit logger
After=network-online.target

[Service]
WorkingDirectory=$RADAR_DIR
ExecStart=/usr/bin/python3 $RADAR_DIR/plane_logger.py
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now phonebox-plane-logger

echo
echo "Logger installed and running. Give it a few minutes, then try:"
echo "  cd $RADAR_DIR"
echo "  python3 plane_logger.py today"
echo "  python3 plane_logger.py top"
echo "  python3 plane_logger.py recent"
echo
systemctl --user --no-pager status phonebox-plane-logger | head -n 8
