#!/usr/bin/env python3
"""Show home solar, battery and grid status on a LIFX smart globe."""

import argparse
import configparser
import dataclasses
import logging
import statistics
import sys
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import lifxpwrmtr
import sigenergy
from sigenergy import PowerFlow

SETTINGS = Path(__file__).with_name('settings.ini')

SAMPLES = {
  'sunny, selling 1.5 kW':        PowerFlow(5.0, 1.0, 1.5, 2.5, 80),
  'selling an extreme 7 kW':      PowerFlow(8.0, 1.0, 7.0, 0.0, 100),
  'running on a full battery':    PowerFlow(0.0, 2.0, 0.0, -2.0, 95),
  'running on a low battery':     PowerFlow(0.0, 2.0, 0.0, -2.0, 10),
  'buying 1 kW':                  PowerFlow(0.0, 3.0, -1.0, -2.0, 30),
  'buying 4.5 kW':                PowerFlow(0.0, 4.5, -4.5, 0.0, 5),
  'buying an extreme 9 kW':       PowerFlow(0.0, 9.0, -9.0, 0.0, 5),
  'charging slowly':              PowerFlow(1.4, 1.0, 0.0, 0.4, 50),
  'charging quickly':             PowerFlow(6.0, 1.0, 0.0, 5.0, 50),
  'discharging slowly':           PowerFlow(0.0, 0.4, 0.0, -0.4, 50),
  'discharging quickly':          PowerFlow(0.0, 5.0, 0.0, -5.0, 50),
}

# An animation carries on until the power is this far below where it started, so
# that it doesn't keep restarting when the power hovers around that point
KEEP_ANIMATION = 0.9

# How fast the light climbs or sinks, in rows of the globe per second
SLOWEST = 0.6
FASTEST = 3  # any faster looks jerky when wifi loses frames

log = logging.getLogger('solar_globe')


def battery_speed(battery, scale):
  """Rows per second: up while charging, down while discharging, or 0 to stay still."""
  power = abs(battery)
  if power <= scale.getfloat('battery_deadband'):
    return 0
  share = min(1, power / scale.getfloat('max_battery'))
  speed = SLOWEST + (FASTEST - SLOWEST) * share
  return speed if battery > 0 else -speed


def show(light, flow, scale):
  """Set the light from a power reading and return a description of it."""
  brightness = max(scale.getfloat('min_brightness'),
                   min(100, flow.load / scale.getfloat('max_load') * 100))
  grid = abs(flow.grid_export)
  intensity = grid / scale.getfloat('max_grid') * 100

  fire_above = scale.getfloat('fire_above')
  ice_above = scale.getfloat('ice_above')
  if light.effect == lifxpwrmtr.EFFECT_FLAME:
    fire_above *= KEEP_ANIMATION
  if light.effect == lifxpwrmtr.EFFECT_MORPH:
    ice_above *= KEEP_ANIMATION

  if -flow.grid_export > fire_above:
    light.flame_on()
    return 'on fire'
  if flow.grid_export > ice_above:
    light.blizzard()
    return 'frozen'

  light.speed = battery_speed(flow.battery, scale)
  movement = ', filling' if light.speed > 0 else ', emptying' if light.speed < 0 else ''
  if grid <= scale.getfloat('grid_deadband'):
    light.set_white(flow.battery_level, brightness)
    return 'white' + movement
  if flow.grid_export < 0:
    light.set_heat(intensity, brightness)
    return 'yellow to red' + movement
  light.set_cool(intensity, brightness)
  return 'green to blue' + movement


def describe(flow):
  return (f"solar {flow.solar:.2f} kW, house {flow.load:.2f} kW, "
          f"grid {'selling' if flow.grid_export > 0 else 'buying'} "
          f"{abs(flow.grid_export):.2f} kW, "
          f"battery {flow.battery_level:.0f}% "
          f"{'charging' if flow.battery > 0 else 'discharging'} "
          f"{abs(flow.battery):.2f} kW")


def animate_until(done, light):
  """Keep the light moving until done() is true."""
  while not done():
    try:
      light.animate()
    except lifxpwrmtr.LightError as e:
      log.warning('animation stopped: %s', e)
    time.sleep(lifxpwrmtr.FRAME)


def animate_for(seconds, light):
  end = time.monotonic() + seconds
  animate_until(lambda: time.monotonic() >= end, light)


def run_samples(light, scale):
  for name, flow in SAMPLES.items():
    try:
      print(f"{name}: {show(light, flow, scale)}")
    except lifxpwrmtr.LightError as e:
      print(f"{name}: failed, {e}")
    animate_for(15 if light.effect or light.speed else 5, light)  # longer for the animations
  light.stop_effect()
  light.stop_wave()


def run(source, light, scale, interval):
  # Read the inverter in the background, because it can be slow to answer and the
  # light has to keep moving
  battery = deque(maxlen=3)
  with ThreadPoolExecutor(1) as background:
    try:
      while True:
        reading = background.submit(source.get_power_flow)
        animate_until(reading.done, light)
        update(reading.result, light, scale, battery)
        animate_for(interval, light)
    except KeyboardInterrupt:
      print('Stopping')
      light.stop_effect()
      light.stop_wave()


def update(read, light, scale, recent_battery):
  """Returns True if the light now shows a fresh reading.

  When the house load jumps, the inverter's figures disagree for one reading and the
  battery seems to charge or discharge. The middle of the recent readings ignores that.
  """
  try:
    flow = read()
    recent_battery.append(flow.battery)
    steady = dataclasses.replace(flow, battery=statistics.median(recent_battery))
    log.info('%s: %s', describe(flow), show(light, steady, scale))
    return True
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

  settings = configparser.ConfigParser()
  settings.read(SETTINGS.with_name('settings.example.ini'))
  if not settings.read(SETTINGS):
    sys.exit('settings.ini is missing: copy settings.example.ini and fill it in')
  required = [('light', 'mac')]
  if not args.sample:
    required += [('sigenergy', 'host')]
  missing = [k for section, k in required if not settings[section][k]]
  if missing:
    sys.exit(f"settings.ini has no value for: {', '.join(missing)}")

  light = lifxpwrmtr.Light(settings['light']['mac'], settings['light']['ip'] or None)
  scale = settings['scale']

  if args.sample:
    run_samples(light, scale)
    return

  source = sigenergy.Sigenergy(settings['sigenergy']['host'])
  if args.once:
    updated = update(source.get_power_flow, light, scale, [])
    sys.exit(0 if updated else 1)
  run(source, light, scale, settings['sigenergy'].getfloat('interval'))


if __name__ == '__main__':
  main()
