#!/bin/bash
# Controleert of alles wat op 2026-07-26 gewijzigd is, correct opkomt na een herstart.
# Gebruik: bash /home/pi/na-reboot-check.sh

ok=0; fout=0
check() {  # check "omschrijving" "verwacht" "werkelijk"
    if [ "$2" = "$3" ]; then printf "  \e[32mOK\e[0m    %-42s %s\n" "$1" "$3"; ok=$((ok+1))
    else printf "  \e[31mFOUT\e[0m  %-42s %s (verwacht: %s)\n" "$1" "$3" "$2"; fout=$((fout+1)); fi
}

echo "=== Diensten ==="
for s in Marstek_API P1-collector Pi-energy mosquitto vsftpd mariadb tailscaled; do
    check "$s actief" "active" "$(systemctl is-active $s 2>&1)"
done
check "systeem-sshd UIT (bewust)" "inactive" "$(systemctl is-active ssh 2>&1)"
check "Tailscale SSH aan"       "true" "$(sudo tailscale debug prefs 2>/dev/null | grep -oP '"RunSSH": \K(true|false)')"
check "filebrowser UIT"         "inactive" "$(systemctl is-active filebrowser 2>&1)"

echo "=== Netwerk / DNS ==="
check "resolv.conf is een bestand" "ja" "$([ -f /etc/resolv.conf ] && [ ! -L /etc/resolv.conf ] && echo ja || echo nee)"
check "DNS resolveert"             "ja" "$(getent hosts controlplane.tailscale.com >/dev/null 2>&1 && echo ja || echo nee)"
check "tailscale online"           "true" "$(tailscale status --json 2>/dev/null | python3 -c 'import json,sys;print(str(json.load(sys.stdin)["Self"].get("Online")).lower())' 2>/dev/null)"
check "subnet-routes aangekondigd" "4" "$(sudo tailscale debug prefs 2>/dev/null | grep -c '192\.168\.1\.\(76\|79\|185\|186\)/32')"
check "3306 alleen op localhost"   "1" "$(sudo ss -ltn 2>/dev/null | grep -c '127\.0\.0\.1:3306')"
check "3306 niet op 0.0.0.0"       "0" "$(sudo ss -ltn 2>/dev/null | grep -cE '(0\.0\.0\.0|\*):3306')"

echo "=== Camera's / FTP ==="
check "bind-mount /srv/camera"  "1" "$(findmnt -n /srv/camera >/dev/null 2>&1 && echo 1 || echo 0)"
check "cameramappen aanwezig"   "3" "$(ls -1 /srv/camera 2>/dev/null | grep -c .)"
check "anonieme FTP dicht"      "NO" "$(sudo grep -oP '^anonymous_enable=\K.*' /etc/vsftpd.conf 2>/dev/null)"

echo "=== Verkeersmeting ==="
# Sinds de inbraak van 2026-07-26: zonder deze meting valt achteraf niet vast
# te stellen hoeveel data er het huis uit is gegaan.
check "vnstat actief"            "active" "$(systemctl is-active vnstat 2>&1)"
check "meet 3 interfaces"        "3"      "$(sudo vnstat --iflist 2>/dev/null >/dev/null; sudo vnstat 2>/dev/null | grep -cE '^ +(eth0|wlan0|tailscale0):')"
echo "  INFO  vandaag verzonden via eth0: $(sudo vnstat -i eth0 --oneline 2>/dev/null | cut -d';' -f4-5 | tr ';' ' ')"

echo "=== Rechten op geplande scripts ==="
# Een wereldschrijfbaar script dat via sudo in de crontab draait, is een
# achterdeur naar root. Hier hoort altijd 0 uit te komen.
ww=$(crontab -l 2>/dev/null | grep -vE '^\s*#|^\s*$' | grep -oE '(~|/)[A-Za-z0-9_./-]+\.(sh|py)' | sed "s|^~|/home/pi|" | sort -u | while read -r f; do
        [ -f "$f" ] && [ "$(stat -c '%A' "$f" | cut -c9)" = "w" ] && echo x
     done | grep -c x)
check "geen wereldschrijfbare cron-scripts" "0" "$ww"
check "/home/pi niet doorzoekbaar"          "drwx------" "$(stat -c '%A' /home/pi)"
check "opruimscript is root-eigendom"       "root:root"  "$(stat -c '%U:%G' /home/pi/Delete_Foscam_14days.sh 2>/dev/null)"

echo "=== Samba ==="
check "smbd actief"              "active" "$(systemctl is-active smbd 2>&1)"
check "gasten geweigerd"         "never"  "$(sudo testparm -s 2>/dev/null | grep -oP 'map to guest = \K.*' || echo never)"
check "geen guest-shares"        "0"      "$(sudo testparm -s 2>/dev/null | grep -c 'guest ok = Yes')"
check "toegang beperkt tot LAN"  "1"      "$(sudo testparm -s 2>/dev/null | grep -c 'hosts allow = 127\.0\.0\.1 192\.168\.1\.0/24 100\.64\.0\.0/10')"
check "SMB1 uit"                 "SMB2"   "$(sudo testparm -s 2>/dev/null | grep -oP 'server min protocol = \K.*')"
check "anoniem geen toegang"     "1"      "$(smbclient -N //127.0.0.1/SSD1TB -c ls 2>&1 | grep -c 'NT_STATUS_ACCESS_DENIED')"

echo "=== MQTT ==="
check "allow_anonymous uit"     "false" "$(sudo grep -oP '^allow_anonymous \K.*' /etc/mosquitto/mosquitto.conf 2>/dev/null)"
n=$(sudo tail -200 /var/log/mosquitto/mosquitto.log 2>/dev/null | grep -c "New client connected.*u'")
echo "  INFO  MQTT-clients met wachtwoord in laatste 200 logregels: $n (verwacht 4 na enige tijd)"

echo "=== Energiesysteem ==="
curl -s --max-time 10 localhost:8088/status -o /tmp/nrc.json 2>/dev/null
check "API op 8088 antwoordt" "1" "$([ -s /tmp/nrc.json ] && echo 1 || echo 0)"
if [ -s /tmp/nrc.json ]; then
    python3 - <<'PY'
import json
d = json.load(open('/tmp/nrc.json'))
modes = {}
for v in d['batteries'].values():
    modes[v['mode']] = modes.get(v['mode'], 0) + 1
print(f"  INFO  SoC {d['avg_soc']}%  prijs EUR {d['current_price_eur_kwh']}  modi: {modes}")
PY
fi
curl -s --max-time 10 localhost:8088/schedule -o /tmp/nrs.json 2>/dev/null
if [ -s /tmp/nrs.json ]; then
    python3 - <<'PY'
import json, datetime
d = json.load(open('/tmp/nrs.json'))
now = datetime.datetime.now()
print(f"  INFO  schema: {d['count']} blokken")
for b in d['data'][:1]:
    print(f"  INFO  nu: {b['start'][11:16]}-{b['end'][11:16]} {b['status']} EUR {b['price']}")
PY
fi
rm -f /tmp/nrc.json /tmp/nrs.json

echo
echo "=================================================="
echo "  $ok in orde, $fout probleem/problemen"
[ "$fout" -gt 0 ] && echo "  Let op de FOUT-regels hierboven."
echo "Let op: dat de meeste batterijen op Passive staan terwijl het"
echo "schemablok 'auto' is, is GEEN fout. De CT-emulator houdt er maar"
echo "zoveel actief als de belasting vraagt (bij ~200W idle is dat er 1)."
echo "Controleer bij twijfel de regel [CT-EMUL-VERIFY] in het journaal:"
echo "  sudo journalctl -u Marstek_API -n 50 | grep CT-EMUL-VERIFY"
echo "Daar hoort 'actief=N, gewenst=N' te staan met gelijke getallen."
exit 0
