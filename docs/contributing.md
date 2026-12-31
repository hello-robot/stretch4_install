# Contributing to Stretch Install

Thank you for considering contributing to this repository. Stretch Install houses bash scripts and tutorials that enable users to setup/configure their robots. This guide explains the layout of this repo and how best to make and test changes.

## Repo Layout

 * `README.md` & `LICENSE.md` - includes info about the repo and a table of tutorials available
 * `stretch_install_new_*.sh` - entry points for running the install scripts from a git clone (a fresh OS has no pip)
 * `pyproject.toml` - packaging for `hello-robot-stretch4-install`, published to PyPI
 * `stretch4_install/` - the Python package
   * `cli.py` - the console scripts (`stretch_install_new_*`, `stretch_update`, `stretch_update_*`)
   * `gui.py` - the `stretch_update` GUI
   * `updaters/` - one module per `stretch_update_*` tool, sharing `base.py` for the `--check` / `--auto_install` / `--yes` / `--tag` command line; `tag_undo.py` records where repos were for `--undo_tag`
   * `ufw_rules.py` - compares ufw's rules with the ones in `stretch_configure_firewall.sh`
   * `releases.py` - release tags (`vYYYY.M.D_N`), shared by `stretch_update --tag` and `REx_create_git_release`
   * `scripts/stretch_install_new_*.sh` - the high level install scripts
   * `factory/` - subscripts and assets not meant to be run by the user. Shipped inside the package, so scripts locate them relative to themselves rather than in `~/stretch4_install`
     * `stretch_copy_calibration.sh` - copies a user's calibration data to another user
     * `REx_create_git_release.py` - creates and removes releases (see [Creating a release](#creating-a-release))
     * `24.04/` - subscripts and assets specific to performing a Ubuntu 24.04 software install
       * `stretch_initial_setup.sh` - a bunch of checks and initial setup that are run before performing a robot install
       * `stretch_install_*.sh` - helper scripts that install a specific set of packages
       * `stretch_create_*_workspace.sh` - creates a ROS/ROS2 workspace
       * `stretch_ros*.repos` - the ROS packages that are included and compiled in the ROS workspace by the `stretch_create_*_workspace.sh` script
       * `wifi_setup/` - the [Wi-Fi setup](./wifi_setup.md) service and its page, which `stretch_install_wifi_setup.sh` copies to `/usr/local/lib/stretch-wifi-setup`
       * `hello_robot_*.desktop` - autostarts programs to run when the robot boots up
     * `<>.04/` - Ubuntu <>.04 software install related subscripts/assets. Similar in layout to 24.04/
 * `tests/` - unit tests; they change nothing on the computer. Run them with `uvx --with-editable . pytest tests` (or `python3 -m pytest tests` where pytest is installed)
 * `docs/` - contains tutorials for using the scripts in this repo

Once you're ready to make changes to this repo, you can [fork it on Github](https://github.com/hello-robot/stretch_docs/fork).

## Contributing to the tutorials

The tutorials in the `docs/` folder are markdown files. You can make additions or changes to the source markdown files and see the changes reflected live on Github.

## Contributing to the installation scripts

If you are looking to change scripts/assets of an existing software installation (e.g. Ubuntu 24.04), look within the `stretch4_install/factory/<>.04/` directory and make changes to the appriopriate files. If you're looking to add support for a new Ubuntu distro (e.g. Ubuntu 25.04), create `factory/25.04` with assets from a previous installation and tweak the scripts until they works correctly for the Ubuntu distro you are targeting. Then, edit the high level scripts (e.g. `stretch4_install/scripts/stretch_install_new_*.sh`) and `SUPPORTED_OS_VERSIONS` in `stretch4_install/paths.py` to call your distro's specific assets correctly. Ensuring that the tutorials in the `docs/` work for your new distro is a good way to ensure that your `factory/<>.04/` directory works correctly. Since bash scripts change behavior based on the underlying system, it can be helpful to use containers to create reproducible behaviors while you're developing support for the new distro. [Multipass](https://multipass.run/install) works well on Ubuntu systems. You can create a new container emulating any Ubuntu distro using the command:

```bash
multipass launch -c 6 -d 30G -m 16G -n <container-name> 25.04
```

Swap `25.04` in the above command with the distro you're targeting. The above command creates a containers with 30GB disk space, 16GB swap, 6 cores, and the name `<container-name>`. We've found that at least 16GB swap and 30GB disk space is needed for the Ubuntu 24.04 installation.

Then, you can access the shell of your new container using:

```bash
multipass shell <container-name>
```

Other helpful multipass subcommand include `transfer`, which allows you to transfer files to the container, and `delete`, which allows you to delete the container. See the [multipass docs](https://multipass.run/docs) for more details.

## Creating a release

A release tags the head of the default branch of every repo the `stretch_update_*` tools install from: the core Python packages' repos, the hello-robot repos in the ROS 2 `.repos` file, `stretch_firmware_ii`, and `stretch4_install`. Robots install one with `stretch_update --tag` (see [Updating](./updating.md#installing-a-release)).

`REx_create_git_release` isn't installed on the PATH. Run it with `gh` logged in to an account that can push to those repos:

```bash
python3 -m stretch4_install.factory.REx_create_git_release --dry-run        # show the repos, commits and tag
python3 -m stretch4_install.factory.REx_create_git_release                  # tag them, after asking
python3 -m stretch4_install.factory.REx_create_git_release --remove v2026.12.9_1
```

The tag is today's date with the next free revision, e.g. `v2026.12.9_2` for the day's second release. If any repo can't be tagged, the tags already created are removed. `stretch4_install` is tagged last and untagged first, since `stretch_update --list-tags` lists its tags. Third-party repos in the `.repos` file aren't tagged.

## Filing a Pull Request

Once your changes are committed to your fork, you can [open a pull request](https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/proposing-changes-to-your-work-with-pull-requests/creating-a-pull-request) towards the Stretch Install main branch. A member of Hello Robot's software team will review your new PR and get it merged and available for all Stretch users.

------
<div align="center"> All materials are Copyright 2020-2026 by Hello Robot Inc. Hello Robot and Stretch are registered trademarks.</div>
