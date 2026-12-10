#!/bin/bash
# Installs, enables and (re)starts the system-wide ROS 2 zenoh router service, run as
# the current user from that user's ~/ament_ws.
set -e
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
UNIT=stretch-ros2-zenoh-router.service

echo "Installing Zenoh router system service..."
sudo cp "$SCRIPT_DIR/$UNIT" /etc/systemd/system/
sudo sed -i "s|__USER__|$USER|g" /etc/systemd/system/$UNIT
sudo sed -i "s|__USER_HOME__|$HOME|g" /etc/systemd/system/$UNIT

sudo systemctl daemon-reload
sudo systemctl enable $UNIT
sudo systemctl restart $UNIT
