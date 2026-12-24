# Solar monitoring globe

Turn your LIFX smart globe into a solar, battery and grid indicator!

| Globe | Meaning |
| --- | --- |
| Yellow through orange to red | Buying from the grid, redder as you buy more |
| Green through cyan to blue | Selling to the grid, bluer as you sell more |
| White | Nothing to or from the grid. Warm white means the battery is low, cool white means it is full |

The brightness shows how much power your house is using.

Works with Sigenergy systems, through the Sigenergy cloud. Solar from another
brand of inverter is included if it shows up in your mySigen app.

## Setup

You need Python 3.10 or later, and nothing else to install.

    cp settings.example.ini settings.ini
    chmod 600 settings.ini

Edit `settings.ini` to add your mySigen username and password, your system ID
(in mySigen under Settings > About) and the MAC address of your globe.

Check the globe with made-up readings, then start it for real:

    ./solar_globe.py --sample
    ./solar_globe.py

It updates every five minutes, which is the most often that Sigenergy's cloud
allows. Stop it with Ctrl+C.

## Tests

    python3 -m unittest

`flame.py` is a separate experiment with lighting the globe's zones one at a
time. It still needs the `lifxlan` library.
