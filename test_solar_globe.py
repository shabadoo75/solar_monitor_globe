import configparser
import json
import socket
import struct
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

import lifxpwrmtr
import sigenergy
import solar_globe
from sigenergy import PowerFlow

MAC = 'D0:73:D5:00:00:01'
FLOW = {'pvPower': 5, 'loadPower': 1, 'gridPower': 3, 'batteryPower': 1, 'batterySoc': 80}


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


class SigenergyTest(unittest.TestCase):

  def setUp(self):
    self.requests = requests = []
    self.login = {'code': 0, 'data': json.dumps({'accessToken': 'T', 'expiresIn': 43199})}
    self.flow = {'code': 0, 'data': FLOW}
    test = self

    class Handler(BaseHTTPRequestHandler):
      def reply(self, body):
        requests.append((self.path, self.headers.get('Authorization')))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

      def do_POST(self):
        self.rfile.read(int(self.headers['Content-Length']))
        self.reply(test.login)

      def do_GET(self):
        self.reply(test.flow)

      def log_message(self, *args):
        pass

    server = HTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    self.addCleanup(server.server_close)
    self.addCleanup(server.shutdown)
    self.source = sigenergy.Sigenergy(
      'user', 'pass', 'SYS', base_url=f"http://127.0.0.1:{server.server_port}")

  def test_reads_flow_and_signs_in_once(self):
    self.assertEqual(self.source.get_power_flow(), PowerFlow(5, 1, 3, 1, 80))
    self.flow = {'code': 0, 'data': json.dumps(FLOW)}
    self.source.get_power_flow()
    energy = ('/openapi/systems/SYS/energyFlow', 'Bearer T')
    self.assertEqual(self.requests,
                     [('/openapi/auth/login/password', None), energy, energy])

  def test_rejected_password_is_final(self):
    self.login = {'code': 11003, 'msg': 'authentication failed', 'data': None}
    with self.assertRaises(sigenergy.LoginError):
      self.source.get_power_flow()

  def test_rejected_token_signs_in_again(self):
    self.source.get_power_flow()
    self.flow = {'code': 11003, 'msg': 'authentication failed', 'data': None}
    with self.assertRaises(sigenergy.SigenergyError) as caught:
      self.source.get_power_flow()
    self.assertNotIsInstance(caught.exception, sigenergy.LoginError)
    self.flow = {'code': 0, 'data': FLOW}
    self.source.get_power_flow()
    self.assertEqual(sum('login' in path for path, _ in self.requests), 2)

  def test_rate_limit_does_not_stop_the_loop(self):
    self.flow = {'code': 1110, 'msg': 'access restriction', 'data': None}
    with self.assertLogs('solar_globe', 'WARNING'):
      self.assertFalse(solar_globe.update(self.source, None, scale()))

  def test_grid_direction_comes_from_the_balance(self):
    for grid in (2, -2):
      buying = dict(FLOW, pvPower=0, loadPower=3, batteryPower=-1, gridPower=grid)
      self.assertEqual(sigenergy.parse_flow(buying).grid_export, -2)
      selling = dict(FLOW, pvPower=4, loadPower=1, batteryPower=1, gridPower=grid)
      self.assertEqual(sigenergy.parse_flow(selling).grid_export, 2)

  def test_missing_reading_is_an_error(self):
    with self.assertRaises(sigenergy.SigenergyError):
      sigenergy.parse_flow(dict(FLOW, gridPower=None))


if __name__ == '__main__':
  unittest.main()
