#!/usr/bin/env python3
"""Show home solar, battery and grid status on a LIFX smart globe."""

import argparse
import configparser
import logging
import sys
import time
from pathlib import Path

import lifxpwrmtr
import sigenergy
from sigenergy import PowerFlow

SETTINGS = Path(__file__).with_name('settings.ini')

SAMPLES = {
  'sunny, selling 3 kW':          PowerFlow(5.0, 1.0, 3.0, 1.0, 80),
  'sunny, selling over the max':  PowerFlow(8.0, 1.0, 7.0, 0.0, 100),
  'running on a full battery':    PowerFlow(0.0, 2.0, 0.0, -2.0, 95),
  'running on a low battery':     PowerFlow(0.0, 2.0, 0.0, -2.0, 10),
  'buying 1 kW':                  PowerFlow(0.0, 3.0, -1.0, -2.0, 30),
  'buying over the max':          PowerFlow(0.0, 9.0, -9.0, 0.0, 5),
}

log = logging.getLogger('solar_globe')


def show(light, flow, scale):
  """Set the light from a power reading and return a description of it."""
  max_grid = scale.getfloat('max_grid')
  brightness = max(scale.getfloat('min_brightness'),
                   min(100, flow.load / scale.getfloat('max_load') * 100))
  grid = abs(flow.grid_export)
  intensity = grid / max_grid * 100

  if grid <= scale.getfloat('grid_deadband'):
    light.set_white(flow.battery_level, brightness)
    return 'white'
  if flow.grid_export < 0:
    if grid > max_grid:
      light.flame_on()
      return 'full red'
    light.set_heat(intensity, brightness)
    return 'yellow to red'
  if grid > max_grid:
    light.blizzard()
    return 'full blue'
  light.set_cool(intensity, brightness)
  return 'green to blue'


def describe(flow):
  return (f"solar {flow.solar:.2f} kW, house {flow.load:.2f} kW, "
          f"grid {'selling' if flow.grid_export > 0 else 'buying'} "
          f"{abs(flow.grid_export):.2f} kW, "
          f"battery {flow.battery_level:.0f}% "
          f"{'charging' if flow.battery > 0 else 'discharging'} "
          f"{abs(flow.battery):.2f} kW")


def run_samples(light, scale):
  for name, flow in SAMPLES.items():
    try:
      print(f"{name}: {show(light, flow, scale)}")
    except lifxpwrmtr.LightError as e:
      print(f"{name}: failed, {e}")
    time.sleep(5)


def update(source, light, scale):
  """Returns True if the light now shows a fresh reading."""
  try:
    flow = source.get_power_flow()
    log.info('%s: %s', describe(flow), show(light, flow, scale))
    return True
  except sigenergy.LoginError:
    raise
  except (sigenergy.SigenergyError, lifxpwrmtr.LightError) as e:
    log.warning('not updated: %s', e)
    return False


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  mode = parser.add_mutually_exclusive_group()
  mode.add_argument('--once', action='store_true', help='update the globe once and exit')
  mode.add_argument('--sample', action='store_true',
                    help='show made-up readings on the globe, without Sigenergy')
  args = parser.parse_args()
  logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')

  # no interpolation, so that a password can contain a % sign
  settings = configparser.ConfigParser(interpolation=None)
  settings.read(SETTINGS.with_name('settings.example.ini'))
  if not settings.read(SETTINGS):
    sys.exit('settings.ini is missing: copy settings.example.ini and fill it in')
  required = [('light', 'mac')]
  if not args.sample:
    required += [('sigenergy', k) for k in ('username', 'password', 'system_id')]
  missing = [k for section, k in required if not settings[section][k]]
  if missing:
    sys.exit(f"settings.ini has no value for: {', '.join(missing)}")

  light = lifxpwrmtr.Light(settings['light']['mac'], settings['light']['ip'] or None)
  scale = settings['scale']

  if args.sample:
    run_samples(light, scale)
    return

  account = settings['sigenergy']
  source = sigenergy.Sigenergy(account['username'], account['password'],
                               account['system_id'], account['region'])
  try:
    while True:
      updated = update(source, light, scale)
      if args.once:
        sys.exit(0 if updated else 1)
      time.sleep(sigenergy.MIN_INTERVAL)
  except sigenergy.LoginError as e:
    sys.exit(f"{e}. Check the username and password in settings.ini")
  except KeyboardInterrupt:
    pass


if __name__ == '__main__':
  main()
