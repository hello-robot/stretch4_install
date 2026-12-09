#!/bin/bash
# Installs the Stretch 4 software on a fresh Ubuntu install, from a git clone of this repo.
# A fresh OS has no pip, so this runs the packaged script directly; once installed,
# the same script is available as the stretch_install_new_robot command.
exec bash "$(dirname "$(readlink -f "$0")")/stretch4_install/scripts/stretch_install_new_robot.sh" "$@"
