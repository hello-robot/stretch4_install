#!/bin/bash
# Installs Stretch's background services with stretch_update_services.
#
# A user's systemd session doesn't exist while stretch_install_new_user runs for another
# account (sudo -u), so the per-user services can't be installed then. The install
# registers this script in ~/.bashrc with --register instead, and it runs once on the
# user's first login, in a terminal window so the user sees the progress. It removes
# itself from ~/.bashrc after that one run.
#
# Usage:
#   background_services_installer.sh                 Install the services now
#   background_services_installer.sh --register      Run once on this user's next login
#   background_services_installer.sh --auto-startup  (used by the ~/.bashrc hook)
set -e
set -o pipefail

SCRIPT_PATH="$(readlink -f "$0")"
MARKER="# Stretch: install services once on first login"

run_install() {
    export PATH="$HOME/.local/bin:$PATH"
    if [ -f /etc/hello-robot/hello-robot.conf ]; then
        . /etc/hello-robot/hello-robot.conf
        export HELLO_FLEET_ID="${HELLO_FLEET_ID}"
        export HELLO_FLEET_PATH="${HOME}/stretch_user"
    fi
    stretch_update_services --auto_install --yes
}

unregister() {
    sed -i "/^$MARKER\$/,+1d" "$HOME/.bashrc"
}

case "$1" in
    --register)
        if ! grep -qxF "$MARKER" "$HOME/.bashrc" 2>/dev/null; then
            printf '\n%s\nbash "%s" --auto-startup &\n' "$MARKER" "$SCRIPT_PATH" >> "$HOME/.bashrc"
        fi
        echo "Services will be installed on the first login of $USER."
        ;;
    --auto-startup)
        # Unregister first, so a failure doesn't repeat in every new terminal
        unregister
        if [ -n "$DISPLAY" ] && command -v gnome-terminal &> /dev/null; then
            gnome-terminal -- bash "$SCRIPT_PATH" --in-terminal
        else
            bash "$SCRIPT_PATH" --in-terminal
        fi
        ;;
    --in-terminal)
        echo "========================================================================"
        echo "Installing Stretch's background services on your first login."
        echo "========================================================================"
        echo ""
        mkdir -p "$HOME/stretch_user/log"
        if run_install 2>&1 | tee -a "$HOME/stretch_user/log/service_install_redirected.log"; then
            echo "Services installed."
            sleep 3
        else
            echo ""
            echo "########################################################################"
            echo "FAILURE. Not every background service installed (see above)."
            echo "Fix the problem, then install them by running:"
            echo ""
            echo "  stretch_update_services"
            echo "########################################################################"
            echo ""
            read -p "Press Enter to close this window..."
        fi
        ;;
    *)
        run_install
        ;;
esac
