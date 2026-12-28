#!/bin/bash
# backup-webshop.sh - nachtelijke backup van de webshop-Pi 4 (192.168.40.10, DMZ).
#
# De Pi 5 haalt de backup op (de Pi 4 mag vanuit de DMZ niet naar binnen).
# Draait als gebruiker pi (alleen pi's SSH-sleutel staat op de Pi 4); op de
# Pi 4 is sudo zonder wachtwoord, dus de bestanden worden als root ingepakt
# en tar bewaart eigenaars en rechten (www-data e.d.) voor het terugzetten.
#
# Per dag in /mnt/backup/webshop/JJJJ-MM-DD/:
#   monstera_db.sql.gz   database (mysqldump --single-transaction)
#   bestanden.tar.gz     /var/www/html + Apache/PHP/MariaDB/fail2ban/ufw/ssh-
#                        instellingen, sudoers.d, crontabs en /home/pi
#                        (o.a. ~/.acme.sh met de certificaten)
# Bewaard: RETENTIE_DAGEN dagen. Fout -> Telegram via backup-melding.sh.
#
# Terugzetten (op een verse Pi OS met Apache/PHP/MariaDB):
#   sudo tar xzpf bestanden.tar.gz -C /
#   gunzip -c monstera_db.sql.gz | sudo mysql
#   (en: a2enmod rewrite ssl headers expires; systemctl reload apache2)
set -u
PI4="pi@192.168.40.10"
DOEL="/mnt/backup/webshop"
DATUM=$(date +%Y-%m-%d)
DIR="$DOEL/$DATUM"
LOG="/home/pi/backup-webshop.log"
RETENTIE_DAGEN=30
# Eén gedeelde verbinding voor alle stappen (snel opeenvolgende losse
# verbindingen bleven op 22-12 een keer hangen) en nooit eindeloos wachten.
SSH="ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=4 \
     -o ControlMaster=auto -o ControlPath=/tmp/backup-webshop-%C -o ControlPersist=120"
exec >> "$LOG" 2>&1
echo "=== $(date '+%F %T') backup-webshop start ==="

meld() { /usr/local/bin/backup-melding.sh "❌ Webshop-backup (Pi 4): $1"; }

# stap NAAM FUNCTIE: voert de functie uit, bij een fout na 30 s nog één keer.
stap() {
    local naam="$1" f="$2"
    "$f" && return 0
    echo "  $naam mislukt, over 30 s opnieuw"; sleep 30
    "$f"
}

if ! mountpoint -q /mnt/backup; then
    echo "FOUT: /mnt/backup is niet gemount"; meld "backupschijf niet gemount"; exit 1
fi
if ! $SSH "$PI4" true && ! { sleep 30; $SSH "$PI4" true; }; then
    echo "FOUT: Pi 4 niet bereikbaar"; meld "Pi 4 niet bereikbaar via SSH"; exit 1
fi
mkdir -p "$DIR" && chmod 700 "$DOEL" "$DIR"
FOUTEN=0

db="$DIR/monstera_db.sql.gz"
dump_db() {
    $SSH "$PI4" "sudo mysqldump --single-transaction --routines --events --databases monstera_db | gzip" > "$db.tmp" \
      && gzip -t "$db.tmp" 2>/dev/null \
      && [ "$(gunzip -c "$db.tmp" | grep -c 'CREATE TABLE')" -gt 0 ]
}
if stap database dump_db; then
    mv "$db.tmp" "$db"; chmod 600 "$db"
    echo "database: $(du -h "$db" | cut -f1)"
else
    rm -f "$db.tmp"; echo "FOUT: mysqldump mislukt"; FOUTEN=$((FOUTEN + 1))
fi

tarf="$DIR/bestanden.tar.gz"
pak_in() {
    $SSH "$PI4" "sudo tar czpf - --warning=no-file-changed --ignore-failed-read \
        /var/www/html /etc/apache2 /etc/php /etc/mysql /etc/fail2ban /etc/ufw \
        /etc/ssh/sshd_config.d /etc/sudoers.d /etc/cron.d /var/spool/cron/crontabs \
        /etc/hosts /etc/fstab /boot/firmware/cmdline.txt /boot/firmware/config.txt \
        /home/pi 2>/dev/null" > "$tarf.tmp" \
      && gzip -t "$tarf.tmp" 2>/dev/null && tar tzf "$tarf.tmp" | grep -q '^var/www/html/'
}
if stap bestanden pak_in; then
    mv "$tarf.tmp" "$tarf"; chmod 600 "$tarf"
    echo "bestanden: $(du -h "$tarf" | cut -f1)"
else
    rm -f "$tarf.tmp"; echo "FOUT: bestanden inpakken mislukt"; FOUTEN=$((FOUTEN + 1))
fi
$SSH -O exit "$PI4" 2>/dev/null

find "$DOEL" -mindepth 1 -maxdepth 1 -type d -name '20*' -mtime +"$RETENTIE_DAGEN" \
     -exec rm -rf {} \; -exec echo "opgeruimd: {}" \;

if [ "$FOUTEN" -eq 0 ]; then
    echo "=== $(date '+%F %T') klaar, geen fouten ==="
else
    echo "=== $(date '+%F %T') KLAAR MET $FOUTEN FOUT(EN) ==="
    meld "$FOUTEN onderdeel/onderdelen mislukt, zie ~/backup-webshop.log"
fi
exit "$FOUTEN"
