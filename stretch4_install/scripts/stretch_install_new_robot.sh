#!/bin/bash
set -o pipefail

# Paths are relative to this script, so it runs the same from a git clone of
# stretch4_install and from the installed hello-robot-stretch4-install package
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
FACTORY_DIR="$(cd "$SCRIPT_DIR/../factory" && pwd)"

do_factory_install='false'
do_update='false'
do_golden_image_setup='false'
hello_fleet_id=''
hello_model=''
fleet_number=''

# Display help function
show_help() {
    echo "Usage: $0 [options]"
    echo
    echo "Options:"
    echo "  -h           Display this help message"
    echo "  -f           Run factory install (Hello Robot HQ only)"
    echo "  -u           Run system update only"
    echo "  -g           Run golden image setup (Hello Robot HQ only)"
    echo "  -m MODEL     Set model type (stretch-re1, stretch-re2, stretch-se3, stretch-se4)"
    echo "  -i ID        Set 4-digit fleet ID"
    echo "  -H ID        Set complete fleet ID (e.g., stretch-re2-1234)"
    echo
    echo "Environment Variables:"
    echo "  SETUP_FLEET_ID        Set complete fleet ID (same as -H flag)"
    echo "  SETUP_MODEL           Model type (used with SETUP_FLEET_NUMBER)"
    echo "  SETUP_FLEET_NUMBER    4-digit ID (used with SETUP_MODEL)"
    echo
    echo "Examples:"
    echo "  $0 -m stretch-re2 -i 1234"
    echo "  $0 -H stretch-re2-1234"
    echo "  SETUP_FLEET_ID=stretch-re2-1234 $0"
    echo "  SETUP_MODEL=stretch-re2 SETUP_FLEET_NUMBER=1234 $0"
    exit 0
}

while getopts ":fuhgm:i:H:" opt; do
    case $opt in
        h)
            show_help
            ;;
        f)
            do_factory_install='true'
            ;;
        u)
            do_update='true'
            ;;
        g)
            do_golden_image_setup='true'
            ;;
        m)
            hello_model="$OPTARG"
            ;;
        i)
            fleet_number="$OPTARG"
            ;;
        H)
            hello_fleet_id="$OPTARG"
            ;;
        \?)
            echo "Invalid option: -$OPTARG" >&2
            show_help
            ;;
        :)
            echo "Option -$OPTARG requires an argument." >&2
            show_help
            ;;
    esac
done

if $do_factory_install && $do_update; then
    echo "Cannot both do_factory_install and do_update."
    exit 1
fi

# Prepare SETUP_FLEET_ID for the child setup scripts
if [[ -n "$hello_fleet_id" ]]; then
    # From command-line flag -H
    export SETUP_FLEET_ID="$hello_fleet_id"
    echo "Using fleet ID from command-line argument: $SETUP_FLEET_ID"
elif [[ -n "$hello_model" && -n "$fleet_number" ]]; then
    # From command-line flags -m and -i
    export SETUP_FLEET_ID="${hello_model}-${fleet_number}"
    export SETUP_MODEL="$hello_model"
    export SETUP_FLEET_NUMBER="$fleet_number"
    echo "Using fleet ID constructed from command-line arguments: $SETUP_FLEET_ID"
# Check environment variables if no command-line flags were provided
elif [[ -n "$SETUP_FLEET_ID" ]]; then
    # From environment variable SETUP_FLEET_ID
    echo "Using fleet ID from environment variable SETUP_FLEET_ID: $SETUP_FLEET_ID"
elif [[ -n "$SETUP_MODEL" && -n "$SETUP_FLEET_NUMBER" ]]; then
    # From environment variables SETUP_MODEL and SETUP_FLEET_NUMBER
    export SETUP_FLEET_ID="${SETUP_MODEL}-${SETUP_FLEET_NUMBER}"
    echo "Using fleet ID constructed from environment variables: $SETUP_FLEET_ID"
fi

# Validate SETUP_FLEET_ID if provided
if [[ -n "$SETUP_FLEET_ID" ]]; then
    if [[ ! $SETUP_FLEET_ID =~ ^stretch-(re1|re2|se3|se4)-[0-9]{4}$ ]]; then
        echo "Error: Fleet ID '$SETUP_FLEET_ID' does not match required format stretch-(re1|re2|se3|se4)-XXXX."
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
    echo "Look at the troubleshooting guide for solutions to common issues: https://docs.hello-robot.com/0.3/installation/robot_install/#troubleshooting"
    echo "or contact Hello Robot support and include $logzip"
    echo "#############################################"
    echo ""
    exit 1
}

if $do_update; then
    # -u: Only run system update (lightweight repo pull)
    echo ""
    cd "$FACTORY_DIR/$factory_osdir"
    bash ./stretch_system_update.sh -l $logdir |& tee $logfile_update
    if [ $? -ne 0 ]; then
        echo_failure_help
    fi
elif $do_golden_image_setup; then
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
# TODO: echo "Perform post install steps: https://docs.hello-robot.com/0.3/installation/robot_install/#post-install-steps"
echo "#############################################"
echo ""
