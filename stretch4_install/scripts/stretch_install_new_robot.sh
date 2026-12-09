#!/bin/bash
set -o pipefail

# Paths are relative to this script, so it runs the same from a git clone of
# stretch4_install and from the installed hello-robot-stretch4-install package
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
FACTORY_DIR="$(cd "$SCRIPT_DIR/../factory" && pwd)"

# Stretch 4 is the only model this installs
MODEL='stretch-se4'
PROG='stretch_install_new_robot'

do_factory_install='false'
do_golden_image_setup='false'
hello_fleet_id=''
fleet_number=''

# Print usage and exit with status $1 (default 0)
show_help() {
    echo "Usage: $PROG [options]"
    echo
    echo "Installs the Stretch 4 software on a fresh Ubuntu install. To update the software"
    echo "of an installed robot, use stretch_update instead."
    echo
    echo "Options:"
    echo "  -h           Display this help message"
    echo "  -i ID        Set the robot's 4-digit serial number (fleet ID $MODEL-ID)"
    echo "  -H ID        Set the complete fleet ID (e.g., $MODEL-1234)"
    echo "  -f           Run factory install (Hello Robot HQ only)"
    echo "  -g           Run golden image setup (Hello Robot HQ only)"
    echo
    echo "Environment Variables:"
    echo "  SETUP_FLEET_ID        Set the complete fleet ID (same as -H)"
    echo "  SETUP_FLEET_NUMBER    Set the 4-digit serial number (same as -i)"
    echo
    echo "Without a fleet ID, the install asks for the serial number."
    echo
    echo "Examples:"
    echo "  $PROG -i 1234"
    echo "  $PROG -H $MODEL-1234"
    echo "  SETUP_FLEET_ID=$MODEL-1234 $PROG"
    echo "  SETUP_FLEET_NUMBER=1234 $PROG"
    exit "${1:-0}"
}

while getopts ":fhgi:H:" opt; do
    case $opt in
        h)
            show_help
            ;;
        f)
            do_factory_install='true'
            ;;
        g)
            do_golden_image_setup='true'
            ;;
        i)
            fleet_number="$OPTARG"
            ;;
        H)
            hello_fleet_id="$OPTARG"
            ;;
        \?)
            echo "Invalid option: -$OPTARG" >&2
            show_help 1
            ;;
        :)
            echo "Option -$OPTARG requires an argument." >&2
            show_help 1
            ;;
    esac
done

# Prepare SETUP_FLEET_ID for the child setup scripts
if [[ -n "$hello_fleet_id" ]]; then
    # From command-line flag -H
    export SETUP_FLEET_ID="$hello_fleet_id"
    echo "Using fleet ID from command-line argument: $SETUP_FLEET_ID"
elif [[ -n "$fleet_number" ]]; then
    # From command-line flag -i
    export SETUP_FLEET_ID="${MODEL}-${fleet_number}"
    export SETUP_FLEET_NUMBER="$fleet_number"
    echo "Using fleet ID constructed from command-line arguments: $SETUP_FLEET_ID"
# Check environment variables if no command-line flags were provided
elif [[ -n "$SETUP_FLEET_ID" ]]; then
    # From environment variable SETUP_FLEET_ID
    echo "Using fleet ID from environment variable SETUP_FLEET_ID: $SETUP_FLEET_ID"
elif [[ -n "$SETUP_FLEET_NUMBER" ]]; then
    # From environment variable SETUP_FLEET_NUMBER
    export SETUP_FLEET_ID="${MODEL}-${SETUP_FLEET_NUMBER}"
    echo "Using fleet ID constructed from environment variables: $SETUP_FLEET_ID"
fi

# Validate SETUP_FLEET_ID if provided
if [[ -n "$SETUP_FLEET_ID" ]]; then
    if [[ ! $SETUP_FLEET_ID =~ ^${MODEL}-[0-9]{4}$ ]]; then
        echo "Error: Fleet ID '$SETUP_FLEET_ID' does not match required format ${MODEL}-XXXX."
        echo "Run 'stretch_install_new_robot -h' for help."
        exit 1
    fi
fi

source /etc/os-release
factory_osdir="$VERSION_ID"
if [[ ! $factory_osdir =~ ^(24.04)$ ]]; then
    echo "Could not identify OS. Please contact Hello Robot Support."
    exit 1
fi


sudo echo "#############################################"
echo "STARTING NEW ROBOT INSTALL"
echo "#############################################"

timestamp='stretch4_install_'`date '+%Y%m%d%H%M'`;
logdir="$HOME/stretch_user/log/$timestamp"
logfile_initial="$logdir/stretch_initial_configuration.txt"
logfile_system="$logdir/stretch_system_install.txt"
logfile_user="$logdir/stretch_user_install.txt"
logfile_dev_tools="$logdir/stretch_dev_tools_install.txt"
logfile_firmware="$logdir/stretch_firmware_install.txt"
logfile_update="$logdir/stretch_system_update.txt"
logfile_golden_image="$logdir/stretch_fleet_configure.txt"
logzip="$logdir/stretch_robot_install_logs.zip"
mkdir -p $logdir

function echo_failure_help {
    zip -r $logzip $logdir/ > /dev/null
    echo ""
    echo "#############################################"
    echo "FAILURE. INSTALLATION DID NOT COMPLETE."
    echo "Look at the troubleshooting guide for solutions to common issues: https://docs.hello-robot.com/stretch4_install/docs/robot_install#troubleshooting"
    echo "or contact Hello Robot support and include $logzip"
    echo "#############################################"
    echo ""
    exit 1
}

if $do_golden_image_setup; then
    # -g: Run system update + system install + user install + golden image setup
    echo ""
    cd "$FACTORY_DIR/$factory_osdir"
    bash ./stretch_system_update.sh -l $logdir |& tee $logfile_update
    if [ $? -ne 0 ]; then
        echo_failure_help
    fi

    echo ""
    cd "$FACTORY_DIR/$factory_osdir"
    bash ./stretch_install_system.sh -l $logdir |& tee $logfile_system
    if [ $? -ne 0 ]; then
        echo_failure_help
    fi

    echo ""
    bash "$SCRIPT_DIR/stretch_install_new_user.sh" -l $logdir |& tee $logfile_user
    if [ $? -ne 0 ]; then
        echo_failure_help
    fi

    echo ""
    cd "$FACTORY_DIR/$factory_osdir"
    bash ./stretch_fleet_configure.sh -l $logdir |& tee $logfile_golden_image
    if [ $? -ne 0 ]; then
        echo_failure_help
    fi
else
    # Default: Run initial setup + system install + user install
    cd "$FACTORY_DIR/$factory_osdir"
    bash ./stretch_initial_setup.sh $do_factory_install |& tee $logfile_initial
    if [ $? -ne 0 ]; then
        echo_failure_help
    fi

    echo ""
    cd "$FACTORY_DIR/$factory_osdir"
    bash ./stretch_install_system.sh -l $logdir |& tee $logfile_system
    if [ $? -ne 0 ]; then
        echo_failure_help
    fi

    echo ""
    bash "$SCRIPT_DIR/stretch_install_new_user.sh" -l $logdir |& tee $logfile_user
    if [ $? -ne 0 ]; then
        echo_failure_help
    fi
fi

if $do_factory_install; then
    echo ""
    cd "$FACTORY_DIR/$factory_osdir"
    bash ./stretch_install_dev_tools.sh -l $logdir |& tee $logfile_dev_tools
    if [ $? -ne 0 ]; then
        echo_failure_help
    fi

    echo ""
    cd "$FACTORY_DIR/$factory_osdir"
    bash ./stretch_system_update.sh -l $logdir |& tee $logfile_update
    if [ $? -ne 0 ]; then
        echo_failure_help
    fi

fi


zip -r $logzip $logdir/ > /dev/null

echo ""
echo "#############################################"
echo "DONE! INSTALLATION COMPLETED SUCCESSFULLY."
echo "Please power cycle your robot"
echo "#############################################"
echo ""
