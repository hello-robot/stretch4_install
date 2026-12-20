# shellcheck shell=bash
# Item: data-collector. stretch_data_collector from stretch4_body as a user service.
#
# It records robot and host health in Stretch records under
# ~/stretch_user/log/stretch_records (2 GB cap): the status stretch_body_server already
# publishes, network and USB counters, and kernel lines about links and USB. It sends
# nothing to the server and opens no device. Kept on the two low-power E-cores, lowest
# CPU and I/O priority, 200 MB of memory at most. What it records and how to read it:
# stretch4_body docs/primer_data_collector.md.
#
# Files, all ours: a user unit in /etc/systemd/user and its default.target.wants link.
# Kernel lines need the robot user in adm or systemd-journal, as the factory user is.
#
# Sourced by stretch_apply_settings. SAS_ROOT is empty on a robot and a fake root
# in the test harness.

# shellcheck disable=SC2034
ITEM_DESC="data collector: robot and host health in Stretch records, kept on the robot (user unit)"

DC_UNIT_NAME="hello-data-collector.service"
DC_UNIT="$SAS_ROOT/etc/systemd/user/$DC_UNIT_NAME"
DC_WANT="$SAS_ROOT/etc/systemd/user/default.target.wants/$DC_UNIT_NAME"
DC_WANT_TARGET="/etc/systemd/user/$DC_UNIT_NAME"
DC_USER="${SUDO_USER:-hello-robot}"

dc_unit_content() {
    cat <<'UNIT'
[Unit]
Description=Stretch data collector: robot and host health in Stretch records
After=stretch_body_server.service

[Service]
Type=simple
EnvironmentFile=/etc/hello-robot/hello-robot.conf
Environment=HELLO_FLEET_PATH=%h/stretch_user
ExecStart=%h/.local/bin/stretch_data_collector
CPUAffinity=12 13
Nice=19
IOSchedulingClass=idle
MemoryMax=200M
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
UNIT
}

dc_reload_user_manager() {
    # Tell the robot user's running manager about the unit; harmless when it is not up.
    if systemctl --user -M "$DC_USER@" daemon-reload >/dev/null 2>&1; then
        echo "user manager of $DC_USER reloaded"
    else
        echo "user manager of $DC_USER not reachable, the unit is read at the next login"
    fi
}

check() {
    if [ ! -f "$DC_UNIT" ] || ! cmp -s <(dc_unit_content) "$DC_UNIT"; then
        echo "unit $DC_UNIT missing or different"; return 1
    fi
    if [ ! -L "$DC_WANT" ] || [ "$(readlink "$DC_WANT")" != "$DC_WANT_TARGET" ]; then
        echo "unit not enabled ($DC_WANT)"; return 1
    fi
    echo "$DC_UNIT_NAME installed and enabled for the user session"
    return 0
}

plan() {
    cmp -s <(dc_unit_content) "$DC_UNIT" 2>/dev/null || echo "write $DC_UNIT"
    echo "ln -sfn $DC_WANT_TARGET $DC_WANT"
    echo "systemctl --user -M $DC_USER@ daemon-reload"
}

apply() {
    install -d "$(dirname "$DC_UNIT")" "$(dirname "$DC_WANT")"
    dc_unit_content > "$DC_UNIT"
    echo "wrote $DC_UNIT"
    ln -sfn "$DC_WANT_TARGET" "$DC_WANT"
    echo "enabled $DC_UNIT_NAME for default.target"
    dc_reload_user_manager
    echo "starts at the next login; systemctl --user start $DC_UNIT_NAME starts it now"
}

revert() {
    local f
    for f in "$DC_WANT" "$DC_UNIT"; do
        if [ -e "$f" ] || [ -L "$f" ]; then
            rm -f "$f"
            echo "removed $f"
        fi
    done
    dc_reload_user_manager
}
