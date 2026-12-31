#!/bin/bash
# Installs, enables and (re)starts the Wi-Fi setup service: while the robot has no Wi-Fi
# connection, it broadcasts an access point whose page connects the robot to a network.
#
# The service runs as root, so it runs from a root-owned copy rather than from this package,
# which is in a user's home.
set -e
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
UNIT=stretch-wifi-setup.service
LIB_DIR=/usr/local/lib/stretch-wifi-setup
CONF=/etc/hello-robot/wifi_setup.conf

if ! command -v dnsmasq &> /dev/null || ! command -v iptables &> /dev/null || ! command -v openssl &> /dev/null; then
    echo "Install dnsmasq-base, iptables and openssl"
    source "$SCRIPT_DIR/stretch_apt_common.sh"
    apt_configure
    retry_cmd sudo apt-get update > /dev/null
    # dnsmasq-base is the program only: the dnsmasq package also runs a DNS server at boot
    retry_cmd sudo apt-get install -y dnsmasq-base iptables openssl > /dev/null
fi

echo "Installing Wi-Fi setup system service..."
sudo install -d -m 755 "$LIB_DIR" /etc/hello-robot
sudo install -m 644 "$SCRIPT_DIR/wifi_setup/stretch_wifi_setup.py" "$SCRIPT_DIR/wifi_setup/index.html" "$LIB_DIR/"
sudo install -m 644 "$SCRIPT_DIR/$UNIT" /etc/systemd/system/
if ! sudo test -e "$CONF"; then
    # Readable by root only, since it can have a password for the access point
    sudo install -m 600 "$SCRIPT_DIR/wifi_setup/wifi_setup.conf" "$CONF"
fi

sudo systemctl daemon-reload
sudo systemctl enable $UNIT
sudo systemctl restart $UNIT
