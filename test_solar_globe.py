import configparser
import socket
import socketserver
import struct
import threading
import unittest
from pathlib import Path
from unittest import mock

import lifxpwrmtr
import sigenergy
import solar_globe
from sigenergy import PowerFlow

MAC = 'D0:73:D5:00:00:01'


def scale():
  settings = configparser.ConfigParser()
  settings.read(Path(__file__).with_name('settings.example.ini'))
  return settings['scale']


class FakeGlobe:
  """Answers on localhost like a LIFX light and records the colours it is sent."""

  def __init__(self, ignore=0):
    self.ignore = ignore
    self.colours = []
    self.zones = []
    self.effects = []
    self.running = 0
    self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    self.sock.bind(('127.0.0.1', 0))
    self.address = self.sock.getsockname()
    threading.Thread(target=self.serve, daemon=True).start()

  def serve(self):
    while True:
      try:
        data, sender = self.sock.recvfrom(1024)
      except OSError:
        return
      if self.ignore:
        self.ignore -= 1
        continue
      size, frame, source, target, flags, seq, kind = lifxpwrmtr.HEADER.unpack_from(data)
      assert size == len(data) and frame & 0xfff == 1024
      payload = data[36:]
      reply_kind, reply = 45, b''
      if kind == 102:
        self.colours.append(struct.unpack('<xHHHHI', payload))
      elif kind == 715:
        assert len(payload) == 522
        self.zones.append(list(struct.iter_unpack('<HHHH', payload[10:])))
      elif kind == 719:
        assert len(payload) == 188
        self.running = payload[6]
        self.effects.append(self.running)
      elif kind == 718:
        reply_kind, reply = 720, struct.pack('<xIB181x', 0, self.running)
      self.sock.sendto(lifxpwrmtr.HEADER.pack(36 + len(reply), frame, source, target, 0, seq,
                                              reply_kind) + reply, sender)


@mock.patch.object(lifxpwrmtr, 'WAIT', 0.05)
@mock.patch.object(lifxpwrmtr, 'TRANSITION_MS', 0)
@mock.patch.object(lifxpwrmtr, 'FREEZE_STEP_MS', 0)
class LightTest(unittest.TestCase):

  def light(self, globe):
    self.addCleanup(globe.sock.close)
    light = lifxpwrmtr.Light(MAC)
    light.address = globe.address
    return light

  def test_header_is_the_size_lifx_defines(self):
    self.assertEqual(lifxpwrmtr.HEADER.size, 36)

  def test_colours_for_samples(self):
    globe = FakeGlobe()
    light = self.light(globe)
    for flow in solar_globe.SAMPLES.values():
      solar_globe.show(light, flow, scale())
    hue = [round(c[0] / 65535 * 360) for c in globe.colours]
    saturation = [c[1] for c in globe.colours]
    brightness = [round(c[2] / 655.35) for c in globe.colours]
    kelvin = [c[3] for c in globe.colours]
    self.assertEqual(hue, [176, 225, 0, 0, 48, 0, 20])
    self.assertEqual(saturation, [65535, 65535, 0, 0, 65535, 65535, 65535])
    self.assertEqual(brightness, [13, 40, 25, 25, 38, 56, 100])
    self.assertGreater(kelvin[2], kelvin[3])

  def test_high_load_is_capped(self):
    globe = FakeGlobe()
    solar_globe.show(self.light(globe), PowerFlow(0, 20, 0, -20, 50), scale())
    self.assertEqual(globe.colours[0][2], 65535)

  def grid(self, light, kw):
    return solar_globe.show(light, PowerFlow(0, 5, kw, 0, 50), scale())

  def test_fire_starts_once_and_stops(self):
    globe = FakeGlobe()
    light = self.light(globe)
    self.assertEqual(self.grid(light, -5), 'yellow to red')
    for kw in (-5.1, -6, -4.6):
      self.assertEqual(self.grid(light, kw), 'on fire')
    self.assertEqual(self.grid(light, -4.4), 'yellow to red')
    self.assertEqual(globe.effects, [0, 3, 0])

  def test_freezes_from_the_bottom_up_then_shimmers(self):
    globe = FakeGlobe()
    light = self.light(globe)
    self.assertEqual(self.grid(light, 2), 'green to blue')
    for kw in (2.1, 3, 1.9):
      self.assertEqual(self.grid(light, kw), 'frozen')
    self.assertEqual(globe.effects, [0, 2])
    water = struct.unpack('<HHHH', lifxpwrmtr.pack_color(*lifxpwrmtr.WATER))
    self.assertEqual([zones[:30].count(water) for zones in globe.zones],
                     [25, 20, 15, 10, 5, 0])
    self.assertEqual(globe.zones[0][:25], [water] * 25)
    self.assertEqual(self.grid(light, 1.7), 'green to blue')
    self.assertEqual(globe.running, 0)

  def test_fire_to_ice(self):
    globe = FakeGlobe()
    light = self.light(globe)
    self.grid(light, -6)
    self.grid(light, 3)
    self.assertEqual(globe.effects, [0, 3, 0, 2])

  def test_restarts_when_the_light_lost_power(self):
    globe = FakeGlobe()
    light = self.light(globe)
    self.grid(light, -6)
    globe.running = 0
    self.grid(light, -6)
    self.assertEqual(globe.running, 3)

  def test_resends_when_a_packet_is_lost(self):
    globe = FakeGlobe(ignore=10)
    self.light(globe).set_white(50, 50)
    self.assertEqual(len(globe.colours), 1)

  def test_finds_light_that_moved(self):
    old, new = FakeGlobe(ignore=99), FakeGlobe()
    self.addCleanup(new.sock.close)
    light = self.light(old)
    with mock.patch.object(light, '_find', return_value=new.address):
      light.set_white(50, 50)
    self.assertEqual(len(new.colours), 1)


class FakeInverter(socketserver.StreamRequestHandler):
  """Answers Modbus reads of the plant from the server's registers."""

  def handle(self):
    self.server.connections += 1
    if self.server.drop:
      self.server.drop -= 1
      return
    while request := self.rfile.read(12):
      transaction, _, _, unit, function, address, count = struct.unpack('>HHHBBHH', request)
      assert (unit, function) == (247, 4)
      if address in self.server.registers:
        data = self.server.registers[address]
        assert len(data) == count * 2
        reply = bytes([unit, function, len(data)]) + data
      else:
        reply = bytes([unit, function | 0x80, 2])
      self.wfile.write(struct.pack('>HHH', transaction, 0, len(reply)) + reply)


class SigenergyTest(unittest.TestCase):

  def setUp(self):
    self.server = socketserver.ThreadingTCPServer(('127.0.0.1', 0), FakeInverter)
    self.server.connections = 0
    self.server.drop = 0
    self.server.registers = {30014: struct.pack('>H', 701)}
    self.set_watts(grid=-3000, solar=0, other_solar=5000, load=1000)
    threading.Thread(target=self.server.serve_forever, daemon=True).start()
    self.addCleanup(self.server.server_close)
    self.addCleanup(self.server.shutdown)
    self.source = sigenergy.Sigenergy(*self.server.server_address)

  def set_watts(self, grid, solar, other_solar, load):
    for address, watts in ((30005, grid), (30035, solar), (30194, other_solar), (30284, load)):
      self.server.registers[address] = struct.pack('>i', watts)

  def test_selling_while_charging(self):
    self.assertEqual(self.source.get_power_flow(), PowerFlow(5, 1, 3, 1, 70.1))

  def test_buying_while_discharging(self):
    self.set_watts(grid=1000, solar=0, other_solar=0, load=3000)
    self.assertEqual(self.source.get_power_flow(), PowerFlow(0, 3, -1, -2, 70.1))

  def test_both_solar_inverters_are_added(self):
    self.set_watts(grid=0, solar=1000, other_solar=2000, load=3000)
    self.assertEqual(self.source.get_power_flow().solar, 3)

  def test_tries_again_when_the_connection_drops(self):
    self.server.drop = 2
    self.source.get_power_flow()
    self.assertEqual(self.server.connections, 3)

  def test_failed_reading_does_not_stop_the_loop(self):
    self.server.drop = 99
    with self.assertLogs('solar_globe', 'WARNING'):
      self.assertFalse(solar_globe.update(self.source, None, scale()))

  def test_missing_register_is_an_error(self):
    del self.server.registers[30194]
    with self.assertRaisesRegex(sigenergy.SigenergyError, '30194'):
      self.source.get_power_flow()


if __name__ == '__main__':
  unittest.main()
