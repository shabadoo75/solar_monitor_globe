"""Read live power flow from a Sigenergy system over the home network.

Uses Modbus TCP, which the owner can switch on in mySigen under
Settings > Modbus TCP Server Settings. This only ever reads.
"""

import socket
import struct
from dataclasses import dataclass

PORT = 502
TIMEOUT = 5
TRIES = 4
PLANT_UNIT = 247  # the unit number that answers for the whole system
READ_INPUT_REGISTERS = 4

# register addresses, all powers are in watts
GRID_POWER = 30005         # positive: buying, negative: selling
BATTERY_LEVEL = 30014      # tenths of a percent
SIGENERGY_SOLAR = 30035
THIRD_PARTY_SOLAR = 30194  # another brand of inverter, such as SolarEdge
LOAD_POWER = 30284


class SigenergyError(Exception):
  """The inverter could not be read."""


@dataclass
class PowerFlow:
  """All powers are in kW."""
  solar: float
  load: float
  grid_export: float  # positive: selling to the grid, negative: buying
  battery: float      # positive: charging, negative: discharging
  battery_level: float  # percent


class Sigenergy:

  def __init__(self, host, port=PORT):
    self.address = (host, port)

  def get_power_flow(self):
    for attempt in range(TRIES):
      try:
        return self._read_power_flow()
      except (OSError, EOFError) as e:
        error = e
    raise SigenergyError(f"no answer from the inverter at {self.address[0]}: {error}")

  def _read_power_flow(self):
    with (socket.create_connection(self.address, TIMEOUT) as sock,
          sock.makefile('rwb') as stream):
      solar = (read_kw(stream, SIGENERGY_SOLAR) + read_kw(stream, THIRD_PARTY_SOLAR))
      grid = read_kw(stream, GRID_POWER)
      load = read_kw(stream, LOAD_POWER)
      level, = struct.unpack('>H', read_registers(stream, BATTERY_LEVEL, 1))
    # The inverter's own battery reading includes what the system itself uses,
    # so take the battery to be whatever balances the rest, as mySigen does
    return PowerFlow(solar, load, -grid, solar + grid - load, level / 10)


def read_kw(stream, address):
  watts, = struct.unpack('>i', read_registers(stream, address, 2))
  return watts / 1000


def read_registers(stream, address, count):
  """Read registers from the plant and return their raw bytes."""
  request = struct.pack('>BBHH', PLANT_UNIT, READ_INPUT_REGISTERS, address, count)
  stream.write(struct.pack('>HHH', address, 0, len(request)) + request)
  stream.flush()

  transaction, _, length = struct.unpack('>HHH', read_exactly(stream, 6))
  reply = read_exactly(stream, length)
  if len(reply) == 3 and reply[1] == READ_INPUT_REGISTERS | 0x80:
    raise SigenergyError(f"the inverter refused to read register {address} (code {reply[2]})")
  expected = bytes([PLANT_UNIT, READ_INPUT_REGISTERS, count * 2])
  if transaction != address or reply[:3] != expected or len(reply) != 3 + count * 2:
    raise SigenergyError(f"unexpected reply for register {address}")
  return reply[3:]


def read_exactly(stream, size):
  data = stream.read(size)
  if len(data) != size:
    raise EOFError('connection closed early')
  return data
