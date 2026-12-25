#!/bin/sh
# Remove what install.sh installed.
set -eu

DIR=/opt/solar-globe
SERVICE=solar-globe
UNIT=/etc/systemd/system/$SERVICE.service

usage() {
  cat <<END
Usage: ./uninstall.sh [--purge] [user@host]

Stops the globe program and removes it from this computer, or from another one
over SSH. Your settings.ini is kept, in case you install again.

  --purge  remove settings.ini too
END
}

purge=no
host=
for arg in "$@"; do
  case $arg in
    --purge) purge=yes ;;
    -h|--help) usage; exit ;;
    -*) usage >&2; exit 2 ;;
    *) [ -z "$host" ] || { usage >&2; exit 2; }; host=$arg ;;
  esac
done

if [ -n "$host" ]; then
  tmp=$(ssh "$host" 'f=$(mktemp) && cat >"$f" && echo "$f"' <"$0")
  [ -n "$tmp" ] || { echo "Could not copy the script to $host" >&2; exit 1; }
  option=
  [ "$purge" = no ] || option=--purge
  # -t lets sudo ask for a password
  exec ssh -t "$host" "sh '$tmp' $option; status=\$?; rm -f '$tmp'; exit \$status"
fi

if [ -e "$UNIT" ]; then
  sudo systemctl disable --now "$SERVICE"
  sudo rm "$UNIT"
  sudo systemctl daemon-reload
fi

if [ "$purge" = yes ]; then
  sudo rm -rf "$DIR"
elif [ -d "$DIR" ]; then
  sudo find "$DIR" -mindepth 1 ! -name settings.ini -delete
  # Fails if settings.ini is still there, which is fine
  sudo rmdir "$DIR" 2>/dev/null || echo "Kept $DIR/settings.ini. Remove it with --purge."
fi
echo 'Uninstalled'
