"""Read live power flow from the Sigenergy cloud (OpenAPI).

Signs in with a mySigen username and password. That route only reads data and
does not need the system to be "onboarded", which can change its operating mode.
Docs: https://developer.sigencloud.com/user/api/document/36
"""

import json
import math
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

# The cloud allows one energy flow request per system every five minutes
MIN_INTERVAL = 300

AUTH_ERRORS = (11002, 11003)


class SigenergyError(Exception):
  """The cloud could not be reached or refused the request. Worth retrying."""


class LoginError(SigenergyError):
  """The username or password was rejected. Retrying can lock the account."""


@dataclass
class PowerFlow:
  """All powers are in kW."""
  solar: float
  load: float
  grid_export: float  # positive: selling to the grid, negative: buying
  battery: float      # positive: charging, negative: discharging
  battery_level: float  # percent


def parse_flow(data):
  try:
    solar, load, grid, battery, level = (
      float(data[k])
      for k in ('pvPower', 'loadPower', 'gridPower', 'batteryPower', 'batterySoc'))
  except (KeyError, TypeError, ValueError) as e:
    raise SigenergyError(f"unexpected energy flow data: {data}") from e

  # Sigenergy's docs say a positive gridPower is selling, but other projects
  # report the opposite. Take the direction from the energy balance instead:
  # whatever solar is left after the house and battery goes to the grid.
  grid_export = math.copysign(grid, solar - load - battery)
  return PowerFlow(solar, load, grid_export, battery, level)


class Sigenergy:

  def __init__(self, username, password, system_id, region='aus', base_url=None):
    self.username = username
    self.password = password
    self.system_id = system_id
    self.base_url = base_url or f"https://openapi-{region}.sigencloud.com"
    self.token = None
    self.token_expires = 0

  def get_power_flow(self):
    if time.time() >= self.token_expires:
      self._login()
    data = self._request(f"/openapi/systems/{self.system_id}/energyFlow")
    return parse_flow(data)

  def _login(self):
    self.token = None
    data = self._request('/openapi/auth/login/password',
                         {'username': self.username, 'password': self.password})
    try:
      self.token = data['accessToken']
      lifetime = float(data['expiresIn'])
    except (KeyError, TypeError, ValueError) as e:
      raise SigenergyError('unexpected login response') from e
    # renew ten minutes early
    self.token_expires = time.time() + lifetime - 600

  def _request(self, path, body=None):
    headers = {'Content-Type': 'application/json'}
    if self.token:
      headers['Authorization'] = f"Bearer {self.token}"
    request = urllib.request.Request(
      self.base_url + path,
      data=json.dumps(body).encode() if body else None,
      headers=headers)

    try:
      with urllib.request.urlopen(request, timeout=30) as response:
        reply = json.load(response)
      code = reply['code']
      data = reply.get('data')
      # some responses hold their data as a string of JSON
      if code == 0 and isinstance(data, str):
        data = json.loads(data)
    except urllib.error.HTTPError as e:
      if e.code == 401:
        self.token_expires = 0
      raise SigenergyError(f"HTTP {e.code} from {path}") from e
    except (OSError, ValueError, KeyError, TypeError) as e:
      raise SigenergyError(f"no usable reply from {path}: {e}") from e

    if code in AUTH_ERRORS:
      self.token_expires = 0
      # only a rejected password is final; a rejected token is renewed next time
      if body:
        raise LoginError(f"sign-in rejected: {reply.get('msg')} (code {code})")
    if code != 0:
      raise SigenergyError(f"{reply.get('msg')} (code {code})")
    return data
