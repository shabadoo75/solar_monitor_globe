"""Show power readings on a LIFX light, over the local network.

Speaks the LIFX LAN protocol directly: https://lan.developer.lifx.com/docs
"""

import random
import socket
import struct
import time

PORT = 56700
GET_SERVICE = 2
STATE_SERVICE = 3
ACKNOWLEDGEMENT = 45
SET_COLOR = 102

# Weak wifi can drop packets for many seconds, so keep trying for half a minute
TRIES = 20
WAIT = 1.5  # seconds to listen after each try

HEADER = struct.Struct('<HHI8s6xBB8xH2x')

TRANSITION_MS = 3000
WHITE_KELVIN = 4500

# White shade when nothing flows to or from the grid
EMPTY_KELVIN = 2500  # warm
FULL_KELVIN = 9000   # cool

RED = (0, 100, 100, 3500)
BLUE = (240, 100, 100, 3500)


class LightError(Exception):
  """The light did not answer."""


def clamp(value, low, high):
  return max(low, min(high, value))


def scale16(value, full):
  """Convert 0..full to the whole number from 0 to 65535 that LIFX expects."""
  return round(clamp(value / full, 0, 1) * 65535)


class Light:

  def __init__(self, mac, ip=None):
    self.target = bytes.fromhex(mac.replace(':', '')) + b'\0\0'
    self.address = (ip, PORT) if ip else None
    self.source = random.randrange(2, 2**32)
    self.sequence = 0

  ##
  # hot colours, for when you're drawing power from the grid
  # intensity - 0 to 100, how much power is coming from the grid
  # magnitude - 0 to 100, how much power the house is using in total
  def set_heat(self, intensity, magnitude):
    # yellow - orange - red
    hue = 64 - 64 * clamp(intensity, 0, 100) / 100
    self.set_color(hue, 100, magnitude, WHITE_KELVIN)

  def set_cool(self, intensity, magnitude):
    # green - cyan - blue
    hue = 128 + 128 * clamp(intensity, 0, 100) / 100
    self.set_color(hue, 100, magnitude, WHITE_KELVIN)

  ##
  # white, for when nothing flows to or from the grid
  # battery_level - 0 to 100, warm white when empty and cool white when full
  def set_white(self, battery_level, magnitude):
    kelvin = EMPTY_KELVIN + (FULL_KELVIN - EMPTY_KELVIN) * clamp(battery_level, 0, 100) / 100
    self.set_color(0, 0, magnitude, kelvin)

  ##
  # when drawing above max power from the grid
  def flame_on(self):
    self.set_color(*RED)

  ##
  # when feeding in above max power to the grid
  def blizzard(self):
    self.set_color(*BLUE)

  def set_color(self, hue, saturation, brightness, kelvin):
    """Hue in degrees, saturation and brightness in percent."""
    payload = struct.pack('<xHHHHI', scale16(hue, 360), scale16(saturation, 100),
                          scale16(brightness, 100), round(kelvin), TRANSITION_MS)
    if self.address and self._send(self.address, SET_COLOR, payload, ACKNOWLEDGEMENT):
      return
    # no known address, or the light has moved to a new one
    self.address = self._find()
    if not self._send(self.address, SET_COLOR, payload, ACKNOWLEDGEMENT):
      raise LightError(f"no answer from the light at {self.address[0]}")

  def _find(self):
    address = self._send(('255.255.255.255', PORT), GET_SERVICE, b'', STATE_SERVICE)
    if not address:
      raise LightError('the light was not found on this network')
    return address

  def _send(self, address, kind, payload, reply_kind):
    """Send until the light replies. Returns the address it replied from."""
    self.sequence = (self.sequence + 1) % 256
    broadcast = kind == GET_SERVICE
    # protocol 1024 + addressable bit, and the tagged bit to reach every light
    frame = 1024 | 1 << 12 | broadcast << 13
    flags = 0 if broadcast else 2  # 2 asks for an acknowledgement
    packet = HEADER.pack(HEADER.size + len(payload), frame, self.source,
                         bytes(8) if broadcast else self.target,
                         flags, self.sequence, kind) + payload

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
      sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
      for _ in range(TRIES):
        try:
          sock.sendto(packet, address)
          deadline = time.monotonic() + WAIT
          while (left := deadline - time.monotonic()) > 0:
            sock.settimeout(left)
            data, sender = sock.recvfrom(1024)
            if len(data) < HEADER.size:
              continue
            _, _, source, target, _, sequence, got = HEADER.unpack_from(data)
            if (source, target, sequence, got) == (
                self.source, self.target, self.sequence, reply_kind):
              return sender
        except TimeoutError:
          continue
        except OSError as e:
          raise LightError(f"network error: {e}") from e
    return None
