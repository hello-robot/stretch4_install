#!/bin/bash
set -e

# Paths are relative to this script, so it runs the same from a git clone of
# stretch4_install and from the installed hello-robot-stretch4-install package
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
PKG_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
FACTORY_DIR="$PKG_DIR/factory"
REPO_ROOT="$(cd "$PKG_DIR/.." && pwd)"
if [ -f "$REPO_ROOT/pyproject.toml" ] && grep -q 'hello-robot-stretch4-install' "$REPO_ROOT/pyproject.toml"; then
    FROM_CLONE=true
else
    FROM_CLONE=false
fi

REDIRECT_LOGDIR="$HOME/stretch_user/log"
CREATE_USER=""
declare -a FORWARD_ARGS
OPTIND=1

while getopts ":l:u:" opt; do
  case $opt in
    l)
      if [[ -d $OPTARG ]]; then
          REDIRECT_LOGDIR=$OPTARG
          FORWARD_ARGS+=("-l" "$OPTARG")
      fi
      ;;
    u)
      CREATE_USER=$OPTARG
      ;;
    \?)
      echo "Invalid option: -$OPTARG" >&2
      exit 1
      ;;
  esac
done

if [ -n "$CREATE_USER" ]; then
    if id "$CREATE_USER" &>/dev/null; then
        echo "User $CREATE_USER already exists."
        read -p "Continue running the rest of the script for the $CREATE_USER user? [y/N] " response
        if [[ ! "$response" =~ ^[Yy]$ ]]; then
            echo "Exiting."
            exit 1
        fi
    else
        echo "Creating admin user $CREATE_USER..."
        sudo useradd -m -s /bin/bash -G sudo "$CREATE_USER"
        
        echo "Please set a password for the new user $CREATE_USER:"
        if [ -t 0 ]; then
            sudo passwd "$CREATE_USER"
        else
            echo "Non-interactive environment detected, setting default password for $CREATE_USER..."
            echo "$CREATE_USER:$CREATE_USER" | sudo chpasswd
        fi
    fi
    
    # Give the new user their own copy to install from: the whole clone, or the
    # installed package laid out the same way (stretch4_install/stretch4_install/...)
    DEST="/home/$CREATE_USER/stretch4_install"
    echo "Copying stretch4_install to $DEST..."
    sudo mkdir -p "$DEST"
    if $FROM_CLONE; then
        sudo cp -r "$REPO_ROOT/." "$DEST/"
    else
        sudo cp -r "$PKG_DIR" "$DEST/"
    fi
    sudo chown -R "$CREATE_USER:$CREATE_USER" "$DEST"

    echo "Switching execution to $CREATE_USER..."
    exec sudo -i -u "$CREATE_USER" bash -c "cd \"$DEST\" && IS_SECONDARY_USER_INSTALL=1 bash \"$DEST/stretch4_install/scripts/stretch_install_new_user.sh\" ${FORWARD_ARGS[*]}"
fi
REDIRECT_LOGFILE="$REDIRECT_LOGDIR/stretch_install_new_user.`date '+%Y%m%d%H%M'`_redirected.txt"


function on_failure {
    local failed_line=$1
    local failed_command=$2

    echo ""
    echo "#############################################"
    echo "FAILURE. INSTALL DID NOT COMPLETE."
    echo "Failed at line: $failed_line"
    echo "Failed command: $failed_command"
    echo "Check $REDIRECT_LOGFILE for more details."
    echo "#############################################"
    echo ""
}

trap 'on_failure $LINENO "$BASH_COMMAND"' ERR

# TODO: no prompting in scripts included inside new_robot_install
# "$FACTORY_DIR/setup_git.sh"

source /etc/os-release
factory_osdir="$VERSION_ID"
if [[ ! $factory_osdir =~ ^(24.04)$ ]]; then
    echo "Could not identify OS. Please contact Hello Robot Support."
    exit 1
fi

if [ "$HELLO_FLEET_ID" ]; then
    UPDATING=true
    echo "###########################################"
    echo "UPDATING USER SOFTWARE"
    echo "###########################################"
else
    UPDATING=false
    . /etc/hello-robot/hello-robot.conf
    export HELLO_FLEET_ID="${HELLO_FLEET_ID}"
    export HELLO_FLEET_PATH="${HOME}/stretch_user"
    echo "###########################################"
    echo "NEW INSTALLATION OF USER SOFTWARE"
    echo "###########################################"
    echo "Update ~/.bashrc dotfile..."
    echo "" >> ~/.bashrc
    echo "######################" >> ~/.bashrc
    echo "# STRETCH BASHRC SETUP" >> ~/.bashrc
    echo "######################" >> ~/.bashrc
    echo "export HELLO_FLEET_PATH=${HOME}/stretch_user" >> ~/.bashrc
    echo "export HELLO_FLEET_ID=${HELLO_FLEET_ID}">> ~/.bashrc
    echo "export PATH=\${PATH}:~/.local/bin" >> ~/.bashrc
    echo "export LRS_LOG_LEVEL=None #Debug" >> ~/.bashrc
    echo "export PYTHONWARNINGS='ignore:setup.py install is deprecated,ignore:Invalid dash-separated options,ignore:pkg_resources is deprecated as an API,ignore:Usage of dash-separated'" >> ~/.bashrc
    if [[ $factory_osdir = "24.04" ]]; then
        echo "export PIP_BREAK_SYSTEM_PACKAGES=1" >> ~/.bashrc
        echo "export RMW_IMPLEMENTATION=rmw_zenoh_cpp" >> ~/.bashrc
        echo "source /opt/ros/jazzy/setup.bash" >> ~/.bashrc
    fi
fi


echo "Prevent screen dimming..."
gsettings set org.gnome.desktop.session idle-delay 0 &> /dev/null || true
gsettings set org.gnome.settings-daemon.plugins.power sleep-inactive-ac-timeout 0 &> /dev/null || true
gsettings set org.gnome.settings-daemon.plugins.power idle-dim false &> /dev/null || true

echo "Creating repos and stretch_user directories..."
mkdir -p ~/.local/bin
mkdir -p ~/repos
mkdir -p ~/stretch_user
mkdir -p ~/stretch_user/log
mkdir -p ~/stretch_user/debug
mkdir -p ~/stretch_user/maps
mkdir -p ~/stretch_user/models

echo "Setting up user copy of robot factory data (if not already there)..."
if [ "$UPDATING" = true ]; then
    echo "~/stretch_user/$HELLO_FLEET_ID data present: not updating"
else
    if [ "$USER" != "hello-robot" ]; then
        echo "Non-hello-robot user detected. Attempting to copy calibration data from hello-robot account..."
        if [ -f "$FACTORY_DIR/stretch_copy_calibration.sh" ] && sudo bash "$FACTORY_DIR/stretch_copy_calibration.sh" --force -u "$USER"; then
            echo "Successfully copied calibration data from hello-robot."
        else
            echo "Failed to copy hello-robot calibration data or copy utility not found. Falling back to factory defaults..."
            sudo cp -rf /etc/hello-robot/$HELLO_FLEET_ID $HOME/stretch_user
            sudo chown -R $USER:$USER $HOME/stretch_user/$HELLO_FLEET_ID
            chmod a-w $HOME/stretch_user/$HELLO_FLEET_ID/udev/*.rules
        fi
    else
        sudo cp -rf /etc/hello-robot/$HELLO_FLEET_ID $HOME/stretch_user
        sudo chown -R $USER:$USER $HOME/stretch_user/$HELLO_FLEET_ID
        chmod a-w $HOME/stretch_user/$HELLO_FLEET_ID/udev/*.rules
    fi
fi
chmod -R a-x,o-w,+X ~/stretch_user

# TODO: Figure out which of these are needed in Stretch 4
# echo "Setting up this user to start the robot's code automatically on boot..."
# mkdir -p ~/.config/autostart
# cp "$FACTORY_DIR/$factory_osdir/hello_robot_audio.desktop" ~/.config/autostart/

echo "Setting up stretch_gamepad_teleop to run on startup..."
mkdir -p ~/.config/autostart
cat << 'EOF' > ~/.config/autostart/stretch_gamepad_teleop.desktop
[Desktop Entry]
Type=Application
Exec=gnome-terminal -- bash -ic "stretch_gamepad_teleop"
Hidden=false
NoDisplay=false
X-GNOME-Autostart-enabled=true
Name[en_US]=Stretch Gamepad Teleop
Name=Stretch Gamepad Teleop
Comment=Start Stretch Gamepad Teleop
EOF
chmod +x ~/.config/autostart/stretch_gamepad_teleop.desktop

echo "Updating media assets..."
sudo cp "$FACTORY_DIR/$factory_osdir/stretch_about.png" /etc/hello-robot

echo "Install uv"
curl -LsSf https://astral.sh/uv/install.sh | sh &>> $REDIRECT_LOGFILE

echo "Adding user to the dialout group to access Arduino..."
sudo adduser $USER dialout >> $REDIRECT_LOGFILE
echo "Adding user to the plugdev group to access serial..."
sudo adduser $USER plugdev >> $REDIRECT_LOGFILE
echo "Adding user to the input group to access input devices (e.g. gamepad)..."
sudo adduser $USER input >> $REDIRECT_LOGFILE
echo "Adding user to the audio group to access audio (needed for RDP and recording)..."
sudo adduser $USER audio >> $REDIRECT_LOGFILE
echo "Adding user to the video group..."
sudo adduser $USER video >> $REDIRECT_LOGFILE
echo "Adding user to the render group..."
sudo adduser $USER render >> $REDIRECT_LOGFILE
echo "Adding user to the users group..."
sudo adduser $USER users >> $REDIRECT_LOGFILE
echo ""

if [[ $factory_osdir = "24.04" ]]; then
    echo "Disabling audio suppression"
    python3 "$FACTORY_DIR/$factory_osdir/hello_robot_audio_disable_suspension.py" &>> $REDIRECT_LOGFILE
fi

export PIP_BREAK_SYSTEM_PACKAGES=1
export PATH="$HOME/.local/bin:$PATH"
# Tools that write their own logs put them next to this install's
export STRETCH_INSTALL_LOGDIR="$REDIRECT_LOGDIR"

echo "###########################################"
echo "INSTALLATION OF USER LEVEL PIP3 PACKAGES"
echo "###########################################"
echo "Upgrade pip3"
python3 -m pip -q install --no-warn-script-location --user --upgrade pip &>> $REDIRECT_LOGFILE

if $FROM_CLONE; then
    echo "Install Stretch 4 Install (stretch_update_* tools) from $REPO_ROOT"
    python3 -m pip -q install --no-warn-script-location --upgrade "$REPO_ROOT" &>> $REDIRECT_LOGFILE
elif ! command -v stretch_update_python_packages &>/dev/null; then
    # A user created with -u from the installed package gets a copy of the package but not
    # its console scripts, and the copy has no pyproject.toml to install from
    echo "Install Stretch 4 Install (stretch_update_* tools) from PyPI"
    python3 -m pip -q install --no-warn-script-location --upgrade hello-robot-stretch4-install &>> $REDIRECT_LOGFILE
fi

echo "Install Stretch 4 Python packages"
stretch_update_python_packages --auto_install --yes &>> $REDIRECT_LOGFILE

echo ""
echo "###########################################"
echo "CREATING ROS WORKSPACE"
echo "###########################################"
stretch_update_ros_workspace --auto_install --yes

echo ""
echo "###########################################"
echo "INSTALLING SERVICES"
echo "###########################################"
# The services that run as this user need this user's systemd session, which doesn't
# exist when installing for another account (-u). Install what can be installed now,
# and anything left over on this user's first login.
if ! stretch_update_services --auto_install --yes &>> $REDIRECT_LOGFILE; then
    echo "Not every service installed now; see $REDIRECT_LOGFILE"
fi
if ! stretch_update_services --check &>> $REDIRECT_LOGFILE; then
    bash "$FACTORY_DIR/$factory_osdir/background_services_installer.sh" --register
fi

echo ""
echo "###########################################"
echo "CHECKING FIRMWARE"
echo "###########################################"
if ! stretch_update_firmware --check; then
    echo "Firmware is not up to date, or could not be checked (see above). Update it with: stretch_update_firmware"
fi
