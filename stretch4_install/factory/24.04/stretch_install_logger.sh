#!/bin/bash
# Usage: stretch_install_logger.sh [path/to/stretch-logger | --remove]
set -e
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
UNIT=stretch-logger.service
UNIT_PATH="$HOME/.config/systemd/user/$UNIT"
BINARY="$HOME/stretch_logger/bin/stretch-logger"

if ! systemctl --user show-environment >/dev/null 2>&1; then
    echo "Cannot connect to the user bus. Run this script from a login session." >&2
    exit 1
fi

if [ "$1" = "--remove" ]; then
    systemctl --user disable --now "$UNIT" || true
    rm -f "$UNIT_PATH" "$BINARY"
    systemctl --user daemon-reload
    exit 0
fi

if [ -z "$HELLO_FLEET_ID" ]; then
    . /etc/hello-robot/hello-robot.conf
fi
if [ -z "$HELLO_FLEET_ID" ]; then
    echo "HELLO_FLEET_ID is not set in the environment or /etc/hello-robot/hello-robot.conf." >&2
    exit 1
fi

echo "Installing Stretch logger user service..."
mkdir -p "$(dirname "$BINARY")" "$HOME/stretch_logger/data" "$(dirname "$UNIT_PATH")"
if [ -n "$1" ] && [ "$1" != "$BINARY" ]; then
    install -m 755 "$1" "$BINARY"
fi
chmod +x "$BINARY"
cp "$SCRIPT_DIR/$UNIT" "$UNIT_PATH"
sed -i "s|__HELLO_FLEET_ID__|$HELLO_FLEET_ID|g" "$UNIT_PATH"

echo "Enable user services at boot (linger)..."
sudo loginctl enable-linger "$USER"

systemctl --user daemon-reload
systemctl --user enable "$UNIT"
systemctl --user restart "$UNIT"
