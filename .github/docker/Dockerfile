# Dockerfile for Stretch Robot Installation
# Can be executed in GitHub Actions workflows or manually
# Usage:
#   docker build -t stretch-install -f .github/docker/Dockerfile .
#   docker run --rm stretch-install

FROM ubuntu:24.04

# Prevent interactive prompts during package installation
ENV DEBIAN_FRONTEND=noninteractive
ENV TZ=UTC

# Set the FLEET_ID environment variable
# This will be used by the installation scripts
ARG SETUP_FLEET_ID=stretch-se4-0000
ENV SETUP_FLEET_ID=${SETUP_FLEET_ID}
ENV USER=hello-robot

# Install basic dependencies required by the installation scripts
# Including systemd and dbus packages for init daemon capability inside Docker
RUN apt-get update && apt-get install -y \
    sudo \
    git \
    curl \
    wget \
    ca-certificates \
    gnupg \
    lsb-release \
    iputils-ping \
    expect \
    gcc \
    zip \
    software-properties-common \
    apt-utils \
    iproute2 \
    systemd \
    systemd-sysv \
    dbus \
    dbus-user-session \
    && rm -rf /var/lib/apt/lists/*

# Pre-create necessary directories that don't exist by default in basic Docker images
# Also mock udevadm, update-initramfs, nmcli, and netplan which are not useful inside Docker or fail/warn in container environments
# Keep track of the real systemctl by backing it up to /usr/bin/systemctl.real before creating the mock
RUN mkdir -p /etc/udev/rules.d /etc/modprobe.d /etc/apt/keyrings /etc/netplan && \
    printf '#!/bin/sh\nexit 0\n' > /usr/sbin/ufw && \
    chmod +x /usr/sbin/ufw && \
    printf '#!/bin/sh\nexit 0\n' > /usr/sbin/update-initramfs && \
    chmod +x /usr/sbin/update-initramfs && \
    printf '#!/bin/sh\nexit 0\n' > /usr/bin/udevadm && \
    chmod +x /usr/bin/udevadm && \
    printf '#!/bin/sh\nexit 0\n' > /usr/bin/nmcli && \
    chmod +x /usr/bin/nmcli && \
    printf '#!/bin/sh\nexit 0\n' > /usr/sbin/netplan && \
    chmod +x /usr/sbin/netplan && \
    if [ -f /usr/bin/systemctl ]; then mv /usr/bin/systemctl /usr/bin/systemctl.real; fi && \
    printf '#!/bin/sh\nexit 0\n' > /usr/bin/systemctl && \
    chmod +x /usr/bin/systemctl

# Pre-compile a getlogin spoofing library to prevent crash in non-tty environments (e.g. Docker build)
# The spoofed getlogin() returns NULL if the calling process is 'logname', so logname fails as expected in non-interactive/Docker build environments.
RUN printf '#include <stdio.h>\n#include <string.h>\n#include <stdlib.h>\nchar *getlogin(void) {\n    FILE *f = fopen("/proc/self/comm", "r");\n    if (f) {\n        char comm[64];\n        if (fgets(comm, sizeof(comm), f)) {\n            comm[strcspn(comm, "\\n")] = 0;\n            if (strcmp(comm, "logname") == 0) {\n                fclose(f);\n                return NULL;\n            }\n        }\n        fclose(f);\n    }\n    char *user = getenv("USER");\n    return user ? user : "hello-robot";\n}\n' > /tmp/spoof_getlogin.c && \
    gcc -shared -fPIC -o /usr/local/lib/libspoof_getlogin.so /tmp/spoof_getlogin.c && \
    rm /tmp/spoof_getlogin.c

ENV LD_PRELOAD=/usr/local/lib/libspoof_getlogin.so

# Create a non-root user 'hello-robot' with sudo privileges and add them to the users group
# The installation scripts expect to run as a regular user with sudo access
RUN useradd -m -s /bin/bash hello-robot && \
    usermod -aG sudo,users hello-robot && \
    echo "hello-robot ALL=(ALL) NOPASSWD:ALL" >> /etc/sudoers && \
    echo "%sudo ALL=(ALL) NOPASSWD:ALL" >> /etc/sudoers

# Switch to the hello-robot user
USER hello-robot
WORKDIR /home/hello-robot

# Copy the entire stretch_install repository to the container
# This must be in the home directory as expected by the scripts
COPY --chown=hello-robot:hello-robot . /home/hello-robot/stretch4_install

# Patch the stretch_initial_setup.sh script to skip git checks and network connectivity checks in Docker
# This is necessary because:
# 1. The git remote check won't work in a Docker build context (no .git directory is copied due to .dockerignore)
# 2. Network connectivity checks (pinging google.com) may fail in some Docker build environments
RUN cd /home/hello-robot/stretch4_install/stretch4_install/factory/24.04 && \
    cp stretch_initial_setup.sh stretch_initial_setup.sh.orig && \
    sed -i '/^echo "Checking install repo is up-to-date..."/,/^fi$/d' stretch_initial_setup.sh && \
    sed -i '/^echo "Waiting to get online..."/,/^done$/c\echo "Skipping network check in Docker environment..."' stretch_initial_setup.sh

# Create the calibration data directory structure
# The installation script expects calibration data in $HOME/<FLEET_ID>
# For Docker builds, we'll create a minimal structure to satisfy the script
RUN mkdir -p /home/hello-robot/${SETUP_FLEET_ID}/udev && \
    echo '# Minimal udev rules for Docker build' > /home/hello-robot/${SETUP_FLEET_ID}/udev/stretch-device.rules && \
    printf 'robot:\n  batch_name: NA\n  serial_no: "%s"\n  model_name: SE4\n  tool: eoa_wrist_dw4_tool_sg4\n' "${SETUP_FLEET_ID##*-}" > /home/hello-robot/${SETUP_FLEET_ID}/stretch_configuration_params.yaml && \
    touch /home/hello-robot/${SETUP_FLEET_ID}/stretch_user_params.yaml && \
    chmod -R a+r /home/hello-robot/${SETUP_FLEET_ID}

# Pre-create required directories to ensure proper permissions
RUN mkdir -p /home/hello-robot/stretch_user/log && \
    mkdir -p /home/hello-robot/stretch_user/debug && \
    mkdir -p /home/hello-robot/stretch_user/maps && \
    mkdir -p /home/hello-robot/stretch_user/models && \
    mkdir -p /home/hello-robot/.local/bin

# Set up error handling for the installation
# The script already uses 'set -e' and 'set -o pipefail' for error propagation
# We'll use shell options to ensure any errors cause the build to fail
SHELL ["/bin/bash", "-e", "-o", "pipefail", "-c"]

# Run the installation script with the FLEET_ID environment variable
# The -H flag passes the complete fleet ID to the script
# We redirect stderr to stdout to capture all output
# Only the install script's exit status (PIPESTATUS[1]) is checked: with pipefail, `yes` exiting
# on SIGPIPE (141) once the script finishes would otherwise fail the step even on a successful install.
RUN cd /home/hello-robot/stretch4_install && \
    set +e; \
    yes | ./stretch_install_new_robot.sh -H ${SETUP_FLEET_ID} 2>&1 | tee /home/hello-robot/stretch_user/log/docker_install.log; \
    install_status=${PIPESTATUS[1]}; \
    set -e; \
    if [ "$install_status" -ne 0 ]; then \
        echo "========================================================================"; \
        echo "INSTALLATION FAILED (exit code $install_status)! SURFACING REDIRECTED LOG FILES:"; \
        echo "========================================================================"; \
        for f in /home/hello-robot/stretch_user/log/stretch4_install_*/*redirected.txt; do \
            if [ -f "$f" ]; then \
                echo "=== CONTENT OF $f ==="; \
                cat "$f"; \
                echo "========================================================================"; \
            fi; \
        done; \
        if [ -d /home/hello-robot/ament_ws/log ]; then \
            echo "=== COLCON STDERR LOGS (non-empty only) ==="; \
            find /home/hello-robot/ament_ws/log/ -name "stderr.log" -size +0 | while read -r log_file; do \
                echo "=== Log: $log_file ==="; \
                cat "$log_file"; \
                echo "========================================================================"; \
            done; \
        fi; \
        exit "$install_status"; \
    fi

# Verify that the FLEET_ID was properly configured in both locations
RUN if [ ! -f /etc/hello-robot/hello-robot.conf ]; then \
        echo "ERROR: /etc/hello-robot/hello-robot.conf not found"; \
        exit 1; \
    fi && \
    if ! grep -q "HELLO_FLEET_ID=${SETUP_FLEET_ID}" /etc/hello-robot/hello-robot.conf; then \
        echo "ERROR: FLEET_ID not properly configured in /etc/hello-robot/hello-robot.conf"; \
        cat /etc/hello-robot/hello-robot.conf; \
        exit 1; \
    fi && \
    if [ ! -d /home/hello-robot/stretch_user/${SETUP_FLEET_ID} ]; then \
        echo "ERROR: /home/hello-robot/stretch_user/${SETUP_FLEET_ID} directory not found"; \
        exit 1; \
    fi && \
    echo "SUCCESS: FLEET_ID properly configured in all required locations"

# Run the secondary user installation test
RUN cd /home/hello-robot/stretch4_install && \
    ./stretch_install_new_user.sh -u second_user

USER root

# Verify that the secondary user 'second_user' was installed correctly and calibration files were copied
RUN if [ ! -d /home/second_user/stretch_user/${SETUP_FLEET_ID} ]; then \
        echo "ERROR: /home/second_user/stretch_user/${SETUP_FLEET_ID} directory not found"; \
        exit 1; \
    fi && \
    if [ "$(stat -c '%U:%G' /home/second_user/stretch_user/${SETUP_FLEET_ID})" != "second_user:second_user" ]; then \
        echo "ERROR: Incorrect ownership on secondary user calibration directory"; \
        exit 1; \
    fi && \
    diff -r /home/hello-robot/stretch_user/${SETUP_FLEET_ID} /home/second_user/stretch_user/${SETUP_FLEET_ID} && \
    echo "SUCCESS: Secondary user installation and calibration copy verified"

# Print the installation summary (previously the container's CMD, which now runs systemd)
RUN echo "Stretch Robot Installation Complete" && \
    echo "Fleet ID: ${SETUP_FLEET_ID}" && \
    echo "Configuration verified in:" && \
    echo "  - /etc/hello-robot/hello-robot.conf" && \
    echo "  - /home/hello-robot/stretch_user/${SETUP_FLEET_ID}" && \
    echo "  - /home/second_user/stretch_user/${SETUP_FLEET_ID}"

# Restore the real systemctl and set up lingering/systemd configuration
RUN if [ -f /usr/bin/systemctl.real ]; then \
        rm -f /usr/bin/systemctl && \
        mv /usr/bin/systemctl.real /usr/bin/systemctl; \
    fi && \
    mkdir -p /var/lib/systemd/linger && \
    touch /var/lib/systemd/linger/hello-robot && \
    systemctl mask \
        systemd-logind.service \
        getty.target \
        console-getty.service \
        sys-fs-fuse-connections.mount

ENV container=docker
STOPSIGNAL SIGRTMIN+3

# Set the default command to run systemd init daemon
CMD ["/lib/systemd/systemd", "--log-level=info", "--log-target=journal"]

