#!/bin/bash
# Kopieert eigen scripts die elders op de Pi draaien naar elders/<pad>,
# zodat ze in deze repo zitten. Draai dit voor een commit.
# Niet opgenomen (token staat in het script zelf): duckdns/duck.sh, domoticz/scripts/python/IP.py
set -e
cd "$(dirname "$0")"
D=elders
rm -rf "$D"; mkdir -p "$D"
kopie() { for f in "$@"; do [ -f "$f" ] || continue; mkdir -p "$D$(dirname "$f")"; cp -p "$f" "$D$f"; done; }
kopie /usr/local/bin/backup-melding.sh /usr/local/bin/backup-offsite.sh /usr/local/bin/backup-ssd-programmas.sh \
      /usr/local/bin/backup-systeem.sh /usr/local/bin/backup-webshop.sh /usr/local/bin/rsync-backup.sh
H=/home/pi
kopie $H/na-reboot-check.sh $H/ssd-slijtage.sh $H/Delete_Foscam_14days.sh $H/set-foscam-ftp.py $H/install-jellyfin.py
kopie $H/Denon_Control/app.py $H/Denon_Control/denon_client.py $H/Denon_Control/denon_gebruik.py $H/Denon_Control/test_denon_gebruik.py $H/Denon_Control/Denon_Control.service $H/Denon_Control/README.md $H/Denon_Control/templates/*
kopie $H/Onkyo_Control/app.py $H/Onkyo_Control/eiscp_client.py $H/Onkyo_Control/README.md $H/Onkyo_Control/templates/*
kopie $H/ewelink/ewelink_lezer.py $H/ewelink/ewelink_sleutels.py $H/ewelink/_regions.py
kopie $H/immich-takeout/takeout_koppel.py
kopie $H/domoticz/scripts/dzVents/scripts/Fronius.lua $H/domoticz/scripts/dzVents/scripts/stroom2udp_timer.lua $H/domoticz/scripts/denon.sh
kopie $H/hyundai_kia_connect_monitor/*.py $H/hyundai_kia_connect_monitor/*.sh $H/hyundai_kia_connect_monitor/logging_config.ini \
      $H/hyundai_kia_connect_monitor/hyundai_kia_connect_api/*.py $H/hyundai_kia_connect_monitor/hyundai_kia_connect_api/*.sh
for u in /etc/systemd/system/*.service; do grep -q -E "/home/pi|/usr/local/bin" "$u" && kopie "$u"; done
echo "verzameld: $(find $D -type f | wc -l) bestanden"
