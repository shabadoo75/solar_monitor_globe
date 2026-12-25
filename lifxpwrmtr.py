"""Show power readings on a LIFX light, over the local network.

Speaks the LIFX LAN protocol directly: https://lan.developer.lifx.com/docs
"""

import math
import random
import socket
import struct
import time

PORT = 56700
GET_SERVICE = 2
STATE_SERVICE = 3
ACKNOWLEDGEMENT = 45
SET_COLOR = 102
SET_64 = 715
GET_TILE_EFFECT = 718
SET_TILE_EFFECT = 719
STATE_TILE_EFFECT = 720

# Animations that the light runs by itself once started
EFFECT_OFF = 0
EFFECT_MORPH = 2
EFFECT_FLAME = 3

# Weak wifi can drop packets for many seconds, so keep trying for half a minute
TRIES = 20
WAIT = 1.5  # seconds to listen after each try

HEADER = struct.Struct('<HHI8s6xBB8xH2x')
COLOR = struct.Struct('<HHHH')
# instance, type, speed in ms, duration in ns (0 is forever), palette size, palette
TILE_EFFECT = struct.Struct('<2xIBIQ40xB128s')

TRANSITION_MS = 3000
WHITE_KELVIN = 4500

# White shade when nothing flows to or from the grid
EMPTY_KELVIN = 2500  # warm
FULL_KELVIN = 9000   # cool

# The zones of the light. The top row is a single zone, set by the row's first colour
COLUMNS = 5
ROWS = 6

FLAME_MS = 3000
EMBERS = (20, 100, 100, 3500)

FREEZE_STEP_MS = 1500  # for the frost to climb one row
WATER = (225, 100, 40, 6500)
FROST = (195, 15, 100, 9000)
ICE = [
  (195, 15, 100, 9000),
  (200, 45, 85, 9000),
  (190, 30, 100, 9000),
  (210, 70, 70, 9000),
]
SHIMMER_MS = 8000

# The wave that climbs or sinks while the battery charges or discharges. No LIFX
# effect does this on a globe, so each frame is sent separately
FRAME = 0.1  # seconds between frames, LIFX allows 20 messages a second
FRAME_FADE_MS = 200  # longer than a frame, to smooth over late and lost ones
# Brightness of the band and of the rest, compared to the same colour when solid. The
# band is narrow, so the globe as a whole gives about as much light as before
BAND = 2
BACKGROUND = 0.05
WAVE_EASE = 1  # seconds, roughly, for the wave to take on a new colour
WAVE_TIMEOUT = 30  # seconds without an answer before giving up


class LightError(Exception):
  """The light did not answer."""


def clamp(value, low, high):
  return max(low, min(high, value))


def scale16(value, full):
  """Convert 0..full to the whole number from 0 to 65535 that LIFX expects."""
  return round(clamp(value / full, 0, 1) * 65535)


def pack_color(hue, saturation, brightness, kelvin):
  """Hue in degrees, saturation and brightness in percent."""
  return COLOR.pack(scale16(hue, 360), scale16(saturation, 100),
                    scale16(brightness, 100), round(kelvin))


def zones_payload(zones, transition_ms):
  colors = b''.join(pack_color(*zone) for zone in zones)
  # first tile, one tile, visible frame, from the top left
  return struct.pack('<BBBBBBI512s', 0, 1, 0, 0, 0, COLUMNS, transition_ms, colors)


def freeze_frames():
  """Zone colours for each step of ice climbing from the bottom row to the top."""
  for edge in reversed(range(ROWS)):
    yield [WATER if row < edge else FROST if row == edge else ICE[(row + column) % len(ICE)]
           for row in range(ROWS) for column in range(COLUMNS)]


def blend(old, new, amount):
  """Move a colour part of the way to another, amount is from 0 to 1."""
  # white has no hue of its own, so don't pass through other hues on the way
  if old[1] == 0:
    old = (new[0], *old[1:])
  if new[1] == 0:
    new = (old[0], *new[1:])
  return tuple(a + (b - a) * amount for a, b in zip(old, new))


def wave_frame(color, height, depth):
  """Zone colours for a bright band this many rows up. Depth is 0 for solid to 1."""
  hue, saturation, brightness, kelvin = color
  zones = []
  for row in range(ROWS):
    distance = (ROWS - 1 - row - height) / ROWS
    band = ((1 + math.cos(2 * math.pi * distance)) / 2) ** 2  # squared to narrow it
    level = BACKGROUND + (BAND - BACKGROUND) * band
    row_brightness = min(100, brightness * (1 + depth * (level - 1)))
    zones += [(hue, saturation, row_brightness, kelvin)] * COLUMNS
  return zones


class Wave:
  """Where the moving wave is up to."""

  def __init__(self, color):
    now = time.monotonic()
    self.color = self.target = color
    self.depth = 0
    self.height = 0
    self.time = now + TRANSITION_MS / 1000  # let the light reach the colour first
    self.answered = self.time

  def advance(self, speed):
    now = time.monotonic()
    elapsed = now - self.time
    self.time = now
    amount = 1 - math.exp(-elapsed / WAVE_EASE)
    self.color = blend(self.color, self.target, amount)
    self.depth += (1 - self.depth) * amount
    self.height = (self.height + speed * elapsed) % ROWS


class Light:

  def __init__(self, mac, ip=None):
    self.target = bytes.fromhex(mac.replace(':', '')) + b'\0\0'
    self.address = (ip, PORT) if ip else None
    self.source = random.randrange(2, 2**32)
    self.sequence = 0
    self.effect = None  # not known until the light has been told
    self.speed = 0  # of the wave, in rows per second: positive is up, 0 is no wave
    self.wave = None
    self.wave_sock = None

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
  # fire, for when you're drawing an extreme amount from the grid
  def flame_on(self):
    if self._is_running(EFFECT_FLAME):
      return
    self.set_color(*EMBERS)
    self._set_effect(EFFECT_FLAME, FLAME_MS)

  ##
  # freezing to ice, for when you're feeding an extreme amount in to the grid
  def blizzard(self):
    if self._is_running(EFFECT_MORPH):
      return
    self.set_color(*WATER)
    time.sleep(TRANSITION_MS / 1000)
    for zones in freeze_frames():
      self._set_zones(zones, FREEZE_STEP_MS)
      time.sleep(FREEZE_STEP_MS / 1000)
    self._set_effect(EFFECT_MORPH, SHIMMER_MS, ICE)

  def stop_effect(self):
    if self.effect != EFFECT_OFF:
      self._set_effect(EFFECT_OFF)

  def set_color(self, hue, saturation, brightness, kelvin):
    """Hue in degrees, saturation and brightness in percent.

    With a speed set, a wave then moves through the colour as animate is called.
    """
    self.stop_effect()
    color = (hue, saturation, brightness, kelvin)
    if self.speed and self.wave:
      self.wave.target = color  # the next frames take it on
      return
    self.wave = None
    self._request(SET_COLOR, b'\0' + pack_color(*color) + struct.pack('<I', TRANSITION_MS))
    if self.speed:
      self.wave = Wave(color)

  def animate(self):
    """Send the next frame of the wave, if there is one. Call this every FRAME seconds."""
    if not self.wave or time.monotonic() < self.wave.time:
      return
    self.wave.advance(self.speed)
    frame = wave_frame(self.wave.color, self.wave.height, self.wave.depth)
    if self._send_frame(zones_payload(frame, FRAME_FADE_MS)):
      self.wave.answered = time.monotonic()
    elif time.monotonic() - self.wave.answered > WAVE_TIMEOUT:
      self.wave = None  # so that the next colour looks for the light again
      raise LightError('the light stopped answering')

  def stop_wave(self):
    """Leave the light on a solid colour."""
    self.speed = 0
    if self.wave:
      self.set_color(*self.wave.target)

  def _set_zones(self, zones, transition_ms):
    self._request(SET_64, zones_payload(zones, transition_ms))

  def _set_effect(self, effect, cycle_ms=0, palette=()):
    self.wave = None
    self.effect = None  # if this fails, the light may or may not have changed
    colors = b''.join(pack_color(*color) for color in palette)
    self._request(SET_TILE_EFFECT, TILE_EFFECT.pack(
        random.randrange(1, 2**32), effect, cycle_ms, 0, len(palette), colors))
    self.effect = effect

  def _is_running(self, effect):
    """Ask the light, because it forgets its effect when it loses power."""
    if self.effect != effect:
      return False
    reply = self._request(GET_TILE_EFFECT, bytes(2), STATE_TILE_EFFECT)
    return reply[5] == effect

  def _request(self, kind, payload, reply_kind=ACKNOWLEDGEMENT):
    """Returns the payload of the light's reply."""
    if self.address and (reply := self._send(self.address, kind, payload, reply_kind)):
      return reply[1]
    # no known address, or the light has moved to a new one
    self.address = self._find()
    if reply := self._send(self.address, kind, payload, reply_kind):
      return reply[1]
    raise LightError(f"no answer from the light at {self.address[0]}")

  def _find(self):
    reply = self._send(('255.255.255.255', PORT), GET_SERVICE, b'', STATE_SERVICE)
    if not reply:
      raise LightError('the light was not found on this network')
    return reply[0]

  def _send_frame(self, payload):
    """Send once without waiting. Returns True if the light answered an earlier frame.

    A lost frame is not worth repeating, because the next one replaces it.
    """
    if not self.wave_sock:
      self.wave_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
      self.wave_sock.setblocking(False)
    answered = False
    try:
      while True:
        data, _ = self.wave_sock.recvfrom(1024)
        if len(data) >= HEADER.size:
          _, _, source, target, _, _, kind = HEADER.unpack_from(data)
          answered |= (source, target, kind) == (self.source, self.target, ACKNOWLEDGEMENT)
    except OSError:
      pass  # nothing more to read
    try:
      self.wave_sock.sendto(self._packet(SET_64, payload, ACKNOWLEDGEMENT), self.address)
    except OSError:
      pass  # the same as a lost frame
    return answered

  def _packet(self, kind, payload, reply_kind):
    self.sequence = (self.sequence + 1) % 256
    broadcast = kind == GET_SERVICE
    # protocol 1024 + addressable bit, and the tagged bit to reach every light
    frame = 1024 | 1 << 12 | broadcast << 13
    flags = 2 if reply_kind == ACKNOWLEDGEMENT else 0
    return HEADER.pack(HEADER.size + len(payload), frame, self.source,
                       bytes(8) if broadcast else self.target,
                       flags, self.sequence, kind) + payload

  def _send(self, address, kind, payload, reply_kind):
    """Send until the light replies. Returns the reply's address and payload."""
    packet = self._packet(kind, payload, reply_kind)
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
              return sender, data[HEADER.size:]
        except TimeoutError:
          continue
        except OSError as e:
          raise LightError(f"network error: {e}") from e
    return None
