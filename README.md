The stretch4_install repository provides the scripts that install the Stretch 4 software, and the `hello-robot-stretch4-install` Python package with the tools that keep it up to date:

```bash
python3 -m pip install -U hello-robot-stretch4-install
stretch_update            # GUI: every available update
stretch_update --check    # The same, in the terminal
```

## Guides

| Guide                                                                                                                      | Purpose                                                                    |
|----------------------------------------------------------------------------------------------------------------------------| -------------------------------------------------------------------------- |
| [Updating Stretch's Software](./docs/updating.md)                                                                          | Checking for and installing updates to the Python packages, ROS workspace, services and firmware |
| [Connecting Stretch to Wi-Fi from a Phone](./docs/wifi_setup.md) | Putting Stretch on a Wi-Fi network without a monitor, through the access point it broadcasts |
| [Adding a New User](./docs/add_new_user.md)                                                                                | Creating a new Ubuntu user and setting it up with Stretch packages and robot configuration |
| [Updating your ROS Workspace](./docs/ros_workspace.md)                                                                    | Creating and compiling a new ROS workspace |
| [Upgrading your Operating System](./docs/robot_install.md)                                                                      | Installing a new operating system and setting it up with the full Stretch software stack |

## Contributing

Thank you for considering contributing to this repo! Please take a look at the [contribution guide](./docs/contributing.md) for more details.

## License

All Hello Robot installation materials are released under the GNU General Public License v3.0 (GNU GPLv3). Details can be found in the LICENSE file.
