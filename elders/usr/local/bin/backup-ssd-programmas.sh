#!/bin/bash
# backup-ssd-programmas.sh - Nachtelijke backup van de SSD-data en de
# programma's naar de 4TB-backupschijf (/mnt/backup).
#
# Opzet (sluit aan op de bestaande foto-backup in rsync-backup.sh):
#   /mnt/backup/ssd/           spiegel van /home/pi/ftp   (de SSD)
#   /mnt/backup/programmas/    spiegel van de code- en configmappen op de SD
#   /mnt/backup/db-snapshots/  gedateerde, consistente SQLite-kopieën
#                              + Domoticz, Immich-postgres en MariaDB (webshop)
#   /mnt/backup/systeem/       /etc, /var/www, /usr/local/bin, certificaten
#                              (alleen root; aangevuld 08-11-2026)
# Bij een fout volgt een Telegram-melding (backup-melding.sh).
#
# Waarom de databases apart: nilm.db wordt elke 10 s beschreven en
# power_database.db elk kwartier — een kale rsync van zo'n bestand kan een
# corrupte kopie opleveren. sqlite3 ".backup" gebruikt de online-backup-API
# en levert altijd een consistent bestand. De live db's (en hun -wal/-shm)
# worden daarom uit de spiegel gehouden en als snapshot meegenomen.
#
# Bewust uitgesloten van de SSD-spiegel:
#   foscam/  56 GB camerabeelden met 14-dagen-rotatie (Delete_Foscam_14days):
#            vluchtig bewakingsmateriaal, zou de backup dagelijks laten churnen
#   swap     het 4 GB swapbestand
set -u

DOEL="/mnt/backup"
LOG="/home/pi/backup-ssd.log"
DATUM=$(date +%Y-%m-%d)
SNAPDIR="$DOEL/db-snapshots/$DATUM"
RETENTIE_DAGEN=30

exec >> "$LOG" 2>&1
echo "=== $(date '+%F %T') backup-ssd-programmas start ==="

# Als root draaien is noodzakelijk: delen van de te backuppen data zijn van
# root (ftp/hassio/.storage, domoticz/backups, domocookie.txt). Als pi geeft
# rsync dan exit 23 en slaat hij bovendien het opruimen van verwijderde
# bestanden over ("IO error encountered -- skipping file deletion").
if [ "$(id -u)" -ne 0 ]; then
    echo "FOUT: moet als root draaien (sudo) — anders onleesbare root-bestanden"
    exit 1
fi

# De backupschijf moet echt gemount zijn; anders vult dit stilletjes de SD.
if ! mountpoint -q "$DOEL"; then
    echo "FOUT: $DOEL is niet gemount — backup overgeslagen"
    /usr/local/bin/backup-melding.sh "❌ Nachtelijke backup overgeslagen: backupschijf $DOEL niet gemount"
    exit 1
fi

FOUTEN=0

# 1. Consistente snapshots van de live databases
mkdir -p "$SNAPDIR"
for db in /home/pi/ftp/nilm.db \
          /home/pi/ftp/nilm_analyse.db \
          /home/pi/ftp/power_database.db \
          /home/pi/ftp/IONIQ5.db \
          /home/pi/ftp/Mustang.db \
          /home/pi/ftp/AH.db \
          /home/pi/Denon_Control/denon_gebruik.db; do
    [ -f "$db" ] || continue
    naam=$(basename "$db")
    if sqlite3 "$db" ".backup '$SNAPDIR/$naam'"; then
        echo "snapshot: $naam ($(du -h "$SNAPDIR/$naam" | cut -f1))"
    else
        echo "FOUT: snapshot van $naam mislukt"
        FOUTEN=$((FOUTEN + 1))
    fi
done

# 1b. Immich-postgres. Die database staat als Docker-volume op de SD-KAART
# (/var/lib/docker/volumes/pgdata_v3), dus niet op de SSD en niet in de
# spiegel hieronder. De foto's zelf staan op /mnt/data en gaan mee in de
# 02:00-backup, maar albums, gezichtsherkenning en metadata leven hier —
# zonder deze dump ben je die kwijt als de SD sneuvelt.
# pg_dumpall i.p.v. een kopie van het volume: een lopende postgres kun je
# niet veilig wegkopiëren, en een dump is bovendien versie-onafhankelijk
# terug te zetten.
if docker ps --format '{{.Names}}' 2>/dev/null | grep -qx immich_db; then
    dump="$SNAPDIR/immich_pgdumpall.sql.gz"
    if docker exec immich_db pg_dumpall -U postgres 2>/dev/null | gzip > "$dump" \
       && [ -s "$dump" ] && gzip -t "$dump" 2>/dev/null; then
        echo "snapshot: immich_pgdumpall.sql.gz ($(du -h "$dump" | cut -f1))"
    else
        echo "FOUT: immich pg_dumpall mislukt"
        rm -f "$dump"
        FOUTEN=$((FOUTEN + 1))
    fi
else
    echo "overgeslagen: immich_db draait niet"
fi

# 1c. Domoticz. De oude route (domoticz_backup.sh: dump in ~/Documents en
# via FTP naar ftp/domoticz_backup) liep sinds 26-07-2026 stuk zonder dat
# iemand het merkte. Nu net als de andere SQLite-db's via de backup-API.
if [ -f /home/pi/domoticz/domoticz.db ]; then
    if sqlite3 /home/pi/domoticz/domoticz.db ".backup '$SNAPDIR/domoticz.db'" \
       && gzip -f "$SNAPDIR/domoticz.db"; then
        echo "snapshot: domoticz.db.gz ($(du -h "$SNAPDIR/domoticz.db.gz" | cut -f1))"
    else
        echo "FOUT: snapshot van domoticz.db mislukt"
        FOUTEN=$((FOUTEN + 1))
    fi
fi

# 1d. MariaDB (webshop monstera_db). --single-transaction geeft een
# consistente dump zonder de shop te blokkeren. Bevat klantgegevens → 600.
if systemctl is-active -q mariadb; then
    dump="$SNAPDIR/mariadb_all.sql.gz"
    if mysqldump --all-databases --single-transaction --routines --events 2>/dev/null \
         | gzip > "$dump" && [ -s "$dump" ] && gzip -t "$dump" 2>/dev/null; then
        chmod 600 "$dump"
        echo "snapshot: mariadb_all.sql.gz ($(du -h "$dump" | cut -f1))"
    else
        echo "FOUT: mysqldump mislukt"
        rm -f "$dump"
        FOUTEN=$((FOUTEN + 1))
    fi
fi

# Retentie op de snapshots (mappen ouder dan RETENTIE_DAGEN weg)
find "$DOEL/db-snapshots" -mindepth 1 -maxdepth 1 -type d \
     -mtime +"$RETENTIE_DAGEN" -exec rm -rf {} \; -exec echo "opgeruimd: {}" \;

# 2. SSD-spiegel (zonder live db's, wal/shm, swap en camerarotatie)
rsync -a --delete \
    --exclude 'swap' \
    --exclude 'foscam/' \
    --exclude 'lost+found/' \
    --exclude 'nilm.db' --exclude 'nilm.db-*' \
    --exclude 'nilm_analyse.db' --exclude 'nilm_analyse.db-*' \
    --exclude 'power_database.db' --exclude 'power_database.db-*' \
    --exclude 'IONIQ5.db' --exclude 'IONIQ5.db-*' \
    --exclude 'Mustang.db' --exclude 'Mustang.db-*' \
    --exclude 'AH.db' --exclude 'AH.db-*' \
    /home/pi/ftp/ "$DOEL/ssd/" \
    && echo "ssd-spiegel klaar" \
    || { echo "FOUT: ssd-spiegel rsync gaf code $?"; FOUTEN=$((FOUTEN + 1)); }

# 3. Programma's en configuratie (code-repo's incl. .git, dus met historie)
mkdir -p "$DOEL/programmas"
for map in Pi-energy energy_controller hyundai_kia_connect_monitor scripts immich \
           immich-takeout Denon_Control; do
    rsync -a --delete \
        --exclude '__pycache__/' \
        --exclude '.cache/' \
        --exclude '*.pyc' \
        --exclude '/api_key' \
        "/home/pi/$map/" "$DOEL/programmas/$map/" \
        && echo "programmas/$map klaar" \
        || { echo "FOUT: $map rsync gaf code $?"; FOUTEN=$((FOUTEN + 1)); }
done

# Domoticz: config en scripts wél, de live domoticz.db niet (die heeft zijn
# eigen dagelijkse gz-dump in ftp/domoticz_backup, die via de ssd-spiegel
# meekomt) en de logs niet.
rsync -a --delete \
    --exclude 'domoticz.db*' \
    --exclude '*.log' --exclude 'log/' \
    /home/pi/domoticz/ "$DOEL/programmas/domoticz/" \
    && echo "programmas/domoticz klaar" \
    || { echo "FOUT: domoticz rsync gaf code $?"; FOUTEN=$((FOUTEN + 1)); }

# 3b. Systeemconfiguratie die niet in een programmamap staat. Sinds de
# overstap van SD naar NVMe ging dit nergens heen. Bevat wachtwoorden en
# sleutels (/etc/shadow, wp-config.php, acme-sleutels) → map alleen voor root.
mkdir -p "$DOEL/systeem"
chmod 700 "$DOEL/systeem"
for pad in /etc /var/www /usr/local/bin /root \
           /home/pi/.acme.sh /home/pi/bazarr/config /home/pi/duckdns; do
    [ -e "$pad" ] || continue
    rsync -aR --delete --exclude 'logs/' --exclude '*.log' "$pad/" "$DOEL/systeem/" \
        && echo "systeem$pad klaar" \
        || { echo "FOUT: systeem$pad rsync gaf code $?"; FOUTEN=$((FOUTEN + 1)); }
done

# 4. Crontab en pakketlijst — de dingen die je bij herbouw altijd mist
crontab -u pi -l > "$DOEL/programmas/crontab-pi.txt" 2>/dev/null
crontab -l > "$DOEL/programmas/crontab-root.txt" 2>/dev/null
dpkg --get-selections > "$DOEL/programmas/dpkg-selections.txt" 2>/dev/null
pip3 list --format=freeze > "$DOEL/programmas/pip3-list.txt" 2>/dev/null

# Groottes in de log, zodat je aan één blik ziet of er iets ontbreekt.
du -sh "$DOEL/ssd" "$DOEL/programmas" "$SNAPDIR" 2>/dev/null | sed 's/^/omvang: /'

if [ "$FOUTEN" -gt 0 ]; then
    echo "=== $(date '+%F %T') KLAAR MET $FOUTEN FOUT(EN) ==="
    /usr/local/bin/backup-melding.sh "❌ Nachtelijke backup (SSD/programma's/databases): $FOUTEN fout(en), zie ~/backup-ssd.log"
    exit 1
fi
echo "=== $(date '+%F %T') klaar, geen fouten ==="
