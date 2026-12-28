#!/bin/bash
# backup-systeem.sh - wekelijkse complete kopie van het systeem (NVMe) naar
# /mnt/backup/raspibackup met raspiBackup (instellingen:
# /usr/local/etc/raspiBackup.conf). Daarmee is een nieuwe schijf in één keer
# terug te zetten: sudo raspiBackup.sh -d /dev/nvme0n1 <map van de kopie>
#
# Docker (Immich-postgres) en MariaDB (webshop) gaan tijdens de kopie even
# uit, zodat hun databasebestanden consistent zijn; raspiBackup start ze
# daarna zelf weer. De batterijsturing en Domoticz blijven gewoon draaien.
# Aanroep met "--zonder-stop" slaat dat over (voor een run overdag).
set -u
LOG="/home/pi/backup-systeem.log"
exec >> "$LOG" 2>&1
echo "=== $(date '+%F %T') backup-systeem start ==="

if [ "$(id -u)" -ne 0 ]; then
    echo "FOUT: moet als root draaien (sudo)"
    exit 1
fi
if ! mountpoint -q /mnt/backup; then
    echo "FOUT: /mnt/backup is niet gemount — systeemkopie overgeslagen"
    /usr/local/bin/backup-melding.sh "❌ Wekelijkse systeemkopie overgeslagen: /mnt/backup niet gemount"
    exit 1
fi

if [ "${1:-}" = "--zonder-stop" ]; then
    STOP=":"; START=":"
else
    STOP="systemctl stop mariadb&&systemctl stop docker.socket docker"
    START="systemctl start docker&&systemctl start mariadb"
fi

/usr/local/bin/raspiBackup.sh -o "$STOP" -a "$START"
RC=$?
if [ "$RC" -eq 0 ]; then
    echo "=== $(date '+%F %T') klaar, geen fouten ==="
else
    echo "=== $(date '+%F %T') KLAAR MET FOUTEN (rc=$RC) ==="
    /usr/local/bin/backup-melding.sh "❌ Wekelijkse systeemkopie (raspiBackup) mislukt, rc=$RC — zie ~/backup-systeem.log"
fi
exit "$RC"
