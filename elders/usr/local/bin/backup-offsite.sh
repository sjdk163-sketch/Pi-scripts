#!/bin/bash
# backup-offsite.sh - versleutelde kopie van het belangrijkste naar Google
# Drive (rclone), voor als de Pi én de backupschijf tegelijk weg zijn (brand,
# diefstal, ransomware). Dagelijks 05:00 (crontab pi), na de 03:00-backup.
#
# rclone-remotes (root: /root/.config/rclone/rclone.conf):
#   gdrive      Google Drive, scope drive.file (ziet alleen eigen bestanden)
#   pi-backup   crypt op gdrive:Pi-backup — inhoud én bestandsnamen versleuteld
# ZONDER de twee crypt-wachtwoorden is deze kopie onbruikbaar: die staan
# (ook) in de wachtwoordmanager, niet alleen op de Pi.
#
# Indeling op Drive (versleuteld):
#   huidig/systeem, huidig/programmas   spiegel van /mnt/backup/...
#   oud/<datum>/...                     wat die dag gewijzigd/verwijderd werd (14 dagen)
#   db/dagelijks                        databases van vandaag
#   db/week-<datum>                     zondag-kopie van de databases (4 weken)
# Foto's en films gaan bewust NIET mee: te groot voor Drive.
set -u
LOG="/home/pi/backup-offsite.log"
BRON="/mnt/backup"
DOEL="pi-backup:"
DATUM=$(date +%F)
exec >> "$LOG" 2>&1
echo "=== $(date '+%F %T') backup-offsite start ==="

meld() { /usr/local/bin/backup-melding.sh "❌ Offsite-backup (Google Drive): $1 — zie ~/backup-offsite.log"; }

if [ "$(id -u)" -ne 0 ]; then echo "FOUT: moet als root draaien (sudo)"; exit 1; fi
if ! mountpoint -q "$BRON"; then echo "FOUT: $BRON niet gemount"; meld "backupschijf niet gemount"; exit 1; fi
if ! rclone listremotes | grep -qx "$DOEL"; then
    echo "FOUT: rclone-remote $DOEL ontbreekt (sudo rclone config)"; meld "rclone niet ingesteld"; exit 1
fi

OPTS=(--transfers 2 --checkers 4 --retries 3 --low-level-retries 10 --stats-one-line --stats 0 -v)
FOUTEN=0

for map in systeem programmas; do
    rclone sync "$BRON/$map" "${DOEL}huidig/$map" --backup-dir "${DOEL}oud/$DATUM/$map" \
        --exclude 'immich/backups/**' --exclude 'domoticz/backups/**' --exclude '*.log' \
        "${OPTS[@]}" 2>&1 | grep -vE '^\s*$' | tail -5
    [ "${PIPESTATUS[0]}" -eq 0 ] && echo "$map klaar" || { echo "FOUT: $map"; FOUTEN=$((FOUTEN + 1)); }
done

SNAP="$BRON/db-snapshots/$DATUM"
if [ -d "$SNAP" ]; then
    rclone sync "$SNAP" "${DOEL}db/dagelijks" "${OPTS[@]}" 2>&1 | tail -3
    [ "${PIPESTATUS[0]}" -eq 0 ] && echo "db/dagelijks klaar" || { echo "FOUT: db/dagelijks"; FOUTEN=$((FOUTEN + 1)); }
    if [ "$(date +%u)" -eq 7 ]; then
        rclone copy "$SNAP" "${DOEL}db/week-$DATUM" "${OPTS[@]}" 2>&1 | tail -3
        [ "${PIPESTATUS[0]}" -eq 0 ] && echo "db/week-$DATUM klaar" || { echo "FOUT: db/week"; FOUTEN=$((FOUTEN + 1)); }
    fi
else
    echo "FOUT: geen databasekopie van vandaag ($SNAP)"; FOUTEN=$((FOUTEN + 1))
fi

# Opruimen: oud/ na 14 dagen, weekkopieën na 28 dagen (mapnaam = datum).
GRENS_OUD=$(date -d '-14 days' +%F); GRENS_WEEK=$(date -d '-28 days' +%F)
for d in $(rclone lsf --dirs-only "${DOEL}oud" 2>/dev/null); do
    d=${d%/}; [[ "$d" < "$GRENS_OUD" ]] && rclone purge "${DOEL}oud/$d" && echo "opgeruimd: oud/$d"
done
for d in $(rclone lsf --dirs-only "${DOEL}db" 2>/dev/null | grep '^week-'); do
    d=${d%/}; [[ "${d#week-}" < "$GRENS_WEEK" ]] && rclone purge "${DOEL}db/$d" && echo "opgeruimd: db/$d"
done

rclone about gdrive: 2>/dev/null | sed 's/^/drive: /'
if [ "$FOUTEN" -gt 0 ]; then
    echo "=== $(date '+%F %T') KLAAR MET $FOUTEN FOUT(EN) ==="; meld "$FOUTEN fout(en)"; exit 1
fi
echo "=== $(date '+%F %T') klaar, geen fouten ==="
