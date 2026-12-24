# Solar monitoring globe

Turn your LIFX smart globe into a solar, battery and grid indicator!

| Globe | Meaning |
| --- | --- |
| Yellow through orange to red | Buying from the grid, redder as you buy more |
| Green through cyan to blue | Selling to the grid, bluer as you sell more |
| Fire | Buying more than 5 kW |
| Freezing to ice | Selling more than 2 kW |
| White | Nothing to or from the grid. Warm white means the battery is low, cool white means it is full |

The brightness shows how much power your house is using, except during the fire
and ice animations. Change when those start with `fire_above` and `ice_above` in
`settings.ini`. They need a light with a grid of zones, such as a LIFX Candle.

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

## Tests

    python3 -m unittest

`flame.py` is a separate experiment with lighting the globe's zones one at a
time. It still needs the `lifxlan` library.
