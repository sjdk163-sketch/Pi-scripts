#!/bin/bash
# rsync-backup.sh - Nachtelijke spiegel van de datadisk naar de backupschijf:
#   /mnt/data/  ->  /mnt/backup/backup/
#
# Aangepast 2026-08-01. Het script draaide als 'pi' en faalde daardoor elke
# nacht met exit 23: /mnt/data/fotos/upload/ is eigendom van root (daar
# schrijft Immich in), dus rsync kon er niet in schrijven, geen tijden zetten
# en verwijderde bestanden niet opruimen. De spiegel liep dus stil achter.
# Nu draait het als root, precies zoals backup-ssd-programmas.sh.
#
# Verder gewijzigd:
#   - geen -v meer: het logbestand was 805 MB aan bestandsnamen. Met --stats
#     krijg je per run een compacte samenvatting van ~20 regels. De rotatie
#     van dit log doet /etc/logrotate.d/pi-eigen-logs (wekelijks, of eerder
#     bij 10 MB) — niet nog eens in dit script, dat werkt elkaar tegen.
#   - exitcode 24 (bestanden verdwenen tijdens de run) telt niet als fout:
#     Immich schrijft door terwijl de backup loopt, dat is normaal.
#   - mountpoint-check: zonder die check vult een niet-gemounte backupschijf
#     stilletjes de systeemdisk.
#   - 11-12-2026: ook de bron controleren (gemount, leesbaar, niet leeg) en
#     --max-delete=5000, nadat de datadisk tijdens gebruik uit het dock viel.
set -u

BRON="/mnt/data/"
DOEL="/mnt/backup/backup/"
LOG="/home/pi/rsync-backup.log"

exec >> "$LOG" 2>&1
echo "=== $(date '+%F %T') rsync-backup start ==="

if [ "$(id -u)" -ne 0 ]; then
    echo "FOUT: moet als root draaien (sudo) — anders onleesbare root-bestanden"
    echo "=== $(date '+%F %T') afgebroken ==="
    exit 1
fi

# De backupschijf moet echt gemount zijn; anders vult dit stilletjes de root-disk.
if ! mountpoint -q /mnt/backup; then
    echo "FOUT: /mnt/backup is niet gemount — backup overgeslagen"
    /usr/local/bin/backup-melding.sh "❌ Foto/data-backup overgeslagen: /mnt/backup niet gemount"
    echo "=== $(date '+%F %T') afgebroken ==="
    exit 1
fi

# De bron moet ook echt werken (11-12-2026: de datadisk viel om 19:02 weg uit
# het USB-dock). Zonder deze checks kan rsync --delete een lege of kapotte
# bron "spiegelen" en daarmee de backup leegmaken.
MIN_BRON_GB=100   # /mnt/data had op 11-12-2026 145 GB in gebruik
bron_fout=""
if ! mountpoint -q /mnt/data; then
    bron_fout="/mnt/data is niet gemount"
elif ! ls /mnt/data/fotos >/dev/null 2>&1; then
    bron_fout="/mnt/data/fotos is niet leesbaar (schijf weg of I/O-fouten?)"
else
    bron_gb=$(df --output=used -BG /mnt/data | tail -1 | tr -dc '0-9')
    if [ "${bron_gb:-0}" -lt "$MIN_BRON_GB" ]; then
        bron_fout="/mnt/data bevat maar ${bron_gb:-0} GB (minimaal $MIN_BRON_GB GB verwacht)"
    fi
fi
if [ -n "$bron_fout" ]; then
    echo "FOUT: $bron_fout — backup overgeslagen"
    /usr/local/bin/backup-melding.sh "❌ Foto/data-backup overgeslagen: $bron_fout"
    echo "=== $(date '+%F %T') afgebroken ==="
    exit 1
fi

# --max-delete: nooit meer dan 5000 bestanden in één nacht weggooien in de
# backup (rsync stopt dan met code 25 en er komt een melding).
/usr/bin/rsync -a --delete --max-delete=5000 --stats --human-readable "$BRON" "$DOEL"
RC=$?

case "$RC" in
    0)  echo "=== $(date '+%F %T') klaar, geen fouten ===" ;;
    24) echo "=== $(date '+%F %T') klaar (rc=24: bestanden verdwenen tijdens de run, normaal bij Immich) ===" ;;
    *)  echo "=== $(date '+%F %T') KLAAR MET FOUTEN (rc=$RC) ==="
        /usr/local/bin/backup-melding.sh "❌ Nachtelijke foto/data-backup: rsync gaf code $RC, zie ~/rsync-backup.log" ;;
esac

exit "$RC"
