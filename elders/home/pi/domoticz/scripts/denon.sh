#!/bin/sh
# Domoticz-actie voor de Denon-schakelaars: stuurt het commando via Denon_Control (poort 5051),
# zodat er maar één telnetverbinding met de receiver is. Alleen deze vier commando's.
case "$1" in
  power_on|power_off|mute_on|mute_off) ;;
  *) echo "onbekend commando: $1" >&2; exit 1 ;;
esac
exec /usr/bin/curl -s -m 8 -X POST "http://127.0.0.1:5051/api/command/$1" >/dev/null
