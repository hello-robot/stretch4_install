# Connecting Stretch to Wi-Fi from a Phone

When Stretch has no Wi-Fi connection, it broadcasts its own Wi-Fi network. Join it with a phone or laptop to put Stretch on your Wi-Fi, without a monitor or keyboard:

1. Turn on Stretch and wait about a minute after Ubuntu has started.
2. On your phone or laptop, join the Wi-Fi network named after your robot, e.g. `stretch-se4-1234-setup`. It has no password.
3. A welcome page opens. If it doesn't, open `http://10.41.0.1` in a browser. On a phone you may have to turn off mobile data.
4. Press **Continue**. Your browser warns that the connection is not private, because Stretch made its certificate itself (see [Security](#security)). Accept it: on an iPhone or Mac, **Show Details**, then **visit this website**; elsewhere, **Advanced**, then **Proceed** or **Continue**. If the page doesn't open, stay on Stretch's Wi-Fi network and go to `https://10.41.0.1` in Safari or Chrome.
5. Choose your Wi-Fi network, enter its password and press **Connect**. If your network hides its name, choose **Other network…** and type it in.

Stretch then turns its own network off and connects to yours:

 * **If it stays off**, Stretch is connected. Join the same Wi-Fi network to reach Stretch at its hostname, e.g. `ssh hello-robot@stretch-se4-1234.local`.
 * **If it comes back** within about two minutes, connecting failed. Join it again to see why, and try again.

Stretch remembers the network and connects to it by itself from then on.

## Good to know

 * Only Wi-Fi counts: the access point also starts when Stretch is connected by Ethernet. It does not start while Wi-Fi is turned off in Ubuntu's settings.
 * Stretch can't look for its saved networks while it is an access point. So if it has any, the access point pauses for about 40 seconds every 5 minutes, unless someone is using the setup page. After a router restart, for example, Stretch reconnects by itself.
 * For the same reason the list shows the networks found before the access point started. **Scan again** turns the access point off for about 20 seconds.
 * Enterprise networks, which need a username or certificate (e.g. eduroam), and WEP networks can't be set up from the page. Use Ubuntu's Wi-Fi settings on Stretch.
 * Devices on the access point can reach the setup page only: not SSH, ROS 2, the Stretch Body Server or the internet.

## Security

The access point is open by default, so anyone nearby can join it and choose the network Stretch connects to. Set `AP_PASSWORD` (see below) to prevent that.

The Wi-Fi password you enter is sent over HTTPS only, so someone recording the Wi-Fi traffic can't read it. Stretch makes a new self-signed certificate each time the service starts. No authority vouches for it, so your browser warns about it and can't tell whether the page really comes from your Stretch: someone who sets up a fake access point with the same name could show a page like it. If that is a concern where you are, set `AP_PASSWORD` or use a monitor and keyboard instead.

## Changing the settings

The access point's name, password and timing are in `/etc/hello-robot/wifi_setup.conf`.

```bash
sudo nano /etc/hello-robot/wifi_setup.conf
sudo systemctl restart stretch-wifi-setup
```

To turn the access point off for good, or on again:

```bash
sudo systemctl disable --now stretch-wifi-setup
sudo systemctl enable --now stretch-wifi-setup
```

`stretch_update_services` installs and updates the service, and leaves it off if you turned it off.

## Troubleshooting

See what the service is doing with:

```bash
systemctl status stretch-wifi-setup
journalctl -u stretch-wifi-setup -b
```

------
<div align="center"> All materials are Copyright 2020-2026 by Hello Robot Inc. Hello Robot and Stretch are registered trademarks.</div>
