#!/bin/bash
# Sets up an Ubuntu user for the robot, from a git clone of this repo. Once
# hello-robot-stretch4-install is installed, the same script is available as the
# stretch_install_new_user command.
exec bash "$(dirname "$(readlink -f "$0")")/stretch4_install/scripts/stretch_install_new_user.sh" "$@"
