#!/bin/sh
# Install the globe program as a service that keeps running, or update it.
set -eu

DIR=/opt/solar-globe
SERVICE=solar-globe
UNIT=/etc/systemd/system/$SERVICE.service
FILES='solar_globe.py lifxpwrmtr.py sigenergy.py settings.example.ini'

usage() {
  cat <<END
Usage: ./install.sh [--no-boot] [user@host]

Installs on this computer, or on another one over SSH, such as pi@raspberrypi.
The program starts straight away and at every boot. Run it again to update.

  --no-boot  install without starting now or at boot
END
}

boot=yes
host=
for arg in "$@"; do
  case $arg in
    --no-boot) boot=no ;;
    -h|--help) usage; exit ;;
    -*) usage >&2; exit 2 ;;
    *) [ -z "$host" ] || { usage >&2; exit 2; }; host=$arg ;;
  esac
done

cd "$(dirname "$0")"

if [ -n "$host" ]; then
  settings=
  [ ! -f settings.ini ] || settings=settings.ini
  # Unquoted on purpose: these are lists of file names without spaces
  # shellcheck disable=SC2086
  tmp=$(tar -cf - install.sh $FILES $settings |
        ssh "$host" 'd=$(mktemp -d) && tar -xf - -C "$d" && echo "$d"')
  [ -n "$tmp" ] || { echo "Could not copy the files to $host" >&2; exit 1; }
  option=
  [ "$boot" = yes ] || option=--no-boot
  # -t lets sudo ask for a password
  exec ssh -t "$host" "'$tmp/install.sh' $option; status=\$?; rm -rf '$tmp'; exit \$status"
fi

command -v systemctl >/dev/null || { echo 'This needs a Linux system with systemd' >&2; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' ||
  { echo 'This needs Python 3.10 or later' >&2; exit 1; }

user=${SUDO_USER:-$(id -un)}

sudo mkdir -p "$DIR"
# shellcheck disable=SC2086
sudo install -m 644 $FILES "$DIR"
sudo chmod 755 "$DIR" "$DIR/solar_globe.py"

# Settings that are already installed are never replaced
if ! sudo test -e "$DIR/settings.ini"; then
  source=settings.example.ini
  [ ! -f settings.ini ] || source=settings.ini
  sudo install -m 600 -o "$user" "$source" "$DIR/settings.ini"
fi

# SIGINT is Ctrl+C, which lets the program stop its animation before it exits
sudo tee "$UNIT" >/dev/null <<END
[Unit]
Description=Solar monitoring globe
Wants=network-online.target
After=network-online.target

[Service]
User=$user
ExecStart=/usr/bin/env python3 -u $DIR/solar_globe.py
KillSignal=SIGINT
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
END
sudo systemctl daemon-reload

echo "Installed in $DIR"

if [ "$boot" = no ]; then
  # Also applies when updating an installation that did start at boot
  sudo systemctl disable --now "$SERVICE"
  echo "Not started. Start it with: sudo systemctl start $SERVICE"
  exit
fi

for name in host mac; do
  if ! sudo grep -Eq "^$name *= *[^ ]" "$DIR/settings.ini"; then
    echo "Not started: fill in $name in $DIR/settings.ini, then run:"
    echo "  sudo systemctl enable --now $SERVICE"
    exit
  fi
done

sudo systemctl enable "$SERVICE"
sudo systemctl restart "$SERVICE"
echo "Running now and at every boot. See what it is doing with: journalctl -u $SERVICE -f"
