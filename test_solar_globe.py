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
      self.colours.append(struct.unpack('<xHHHHI', data[36:]))
      self.sock.sendto(lifxpwrmtr.HEADER.pack(36, frame, source, target, 0, seq, 45), sender)


@mock.patch.object(lifxpwrmtr, 'WAIT', 0.05)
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
    self.assertEqual(hue, [224, 240, 0, 0, 48, 0])
    self.assertEqual(saturation, [65535, 65535, 0, 0, 65535, 65535])
    self.assertEqual(brightness, [13, 100, 25, 25, 38, 100])
    self.assertGreater(kelvin[2], kelvin[3])

  def test_high_load_is_capped(self):
    globe = FakeGlobe()
    solar_globe.show(self.light(globe), PowerFlow(0, 20, 0, -20, 50), scale())
    self.assertEqual(globe.colours[0][2], 65535)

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
