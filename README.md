# Solar monitoring globe

Turn your LIFX smart globe into a solar, battery and grid indicator!

| Globe | Meaning |
| --- | --- |
| Yellow through orange to red | Buying from the grid, redder as you buy more |
| Green through cyan to blue | Selling to the grid, bluer as you sell more |
| Fire | Buying more than 5 kW |
| Freezing to ice | Selling more than 2 kW |
| White | Nothing to or from the grid. Warm white means the battery is low, cool white means it is full |

Outside the fire and ice animations, a bright band climbs while the battery charges and
sinks while it discharges. The faster it moves, the more power is going in or out.
It stays still when the battery is idle.

The brightness shows how much power your house is using, except during the fire
and ice animations. Change when those start with `fire_above` and `ice_above` in
`settings.ini`, and how fast the light climbs and sinks with `max_battery`. The
animations need a light with a grid of zones, such as a LIFX Candle.

The globe runs the fire and the ice shimmer by itself. The climbing and sinking is
sent to it ten times a second, so it only moves while `solar_globe.py` is running.

Works with Sigenergy systems, read directly over your home network. Solar from
another brand of inverter is included if it shows up in your mySigen app.

## Setup

You need Python 3.10 or later, and nothing else to install.

1. In the mySigen app, open Settings > Modbus TCP Server Settings and switch it
   on. Leave the operating mode as it is. Modbus has no password, so never
   forward port 502 from the internet.
2. Reserve the inverter's IP address in your router, so that it doesn't change.
3. Run `cp settings.example.ini settings.ini`, then edit `settings.ini` to add
   the inverter's IP address and the MAC address of your globe.

Check the globe with made-up readings, then start it for real:

    ./solar_globe.py --sample
    ./solar_globe.py

Stop it with Ctrl+C.

## Keep it running

To keep the globe up to date all the time, install the program on a computer that
is always on, such as a Raspberry Pi. It needs Linux with systemd, and the Pi
doesn't need git. From this folder, over SSH:

    ./install.sh pi@raspberrypi

That puts the program in `/opt/solar-globe` with a copy of your `settings.ini`,
and starts it. It doesn't start again after a reboot unless you add `--boot`.
Leave out `pi@raspberrypi` to install on the computer you are using.

Run the same command again to update the program. That keeps the installed
settings, so to change those, edit `/opt/solar-globe/settings.ini` there and run
`sudo systemctl restart solar-globe`.

Only one copy should control the globe, so don't also run `./solar_globe.py`.

    sudo systemctl stop solar-globe        # on the Pi, stop it (or start it)
    sudo systemctl disable solar-globe     # on the Pi, undo --boot
    journalctl -u solar-globe -f           # on the Pi, see what it is doing
    ./uninstall.sh pi@raspberrypi          # remove it, but keep its settings
    ./uninstall.sh --purge pi@raspberrypi  # remove the settings too

## Tests

    python3 -m unittest

`flame.py` is a separate experiment with lighting the globe's zones one at a
time. It still needs the `lifxlan` library.
