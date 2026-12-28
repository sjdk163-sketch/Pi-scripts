#!/bin/bash
# Verwijdert Foscam-opnames ouder dan 14 dagen en schrijft één regel per nacht
# naar het logbestand. Draait als root via de crontab van pi:
#   0 1 * * * sudo ~/Delete_Foscam_14days.sh
#
# Let op: -mtime +14 betekent "ouder dan 14 volle etmalen", dus in de praktijk
# blijft er 15 tot 16 dagen staan. De mtime van de opnames ligt ongeveer een uur
# na het tijdstip in de bestandsnaam, waardoor de oudste clips net een nacht
# later meegaan. Dat is bekend gedrag, geen fout.
#
# Alleen *.mkv wordt verwijderd; mappen blijven staan. Het origineel van vóór
# 2026-07-26 staat in /home/pi/quarantine-20260726/

set -u

DIR=/home/pi/ftp/foscam
DAGEN=14
LOG=/home/pi/logs/delete_foscam.log

log() { printf '%s  %s\n' "$(date '+%F %T')" "$*" >>"$LOG"; }

if [ ! -d "$DIR" ]; then
    log "FOUT: $DIR bestaat niet, niets verwijderd"
    exit 1
fi

voor_aantal=$(find "$DIR" -type f -name '*.mkv' | wc -l)
voor_mb=$(du -sm "$DIR" | cut -f1)

verwijderd=$(find "$DIR" -type f -name '*.mkv' -mtime +"$DAGEN" -print -delete | wc -l)

na_aantal=$(find "$DIR" -type f -name '*.mkv' | wc -l)
na_mb=$(du -sm "$DIR" | cut -f1)
vrij_mb=$(df -m "$DIR" | awk 'NR==2 {print $4}')

log "$(printf 'verwijderd %4d opnames | %5d -> %5d bestanden | %5d -> %5d MB | %d MB vrij' \
        "$verwijderd" "$voor_aantal" "$na_aantal" "$voor_mb" "$na_mb" "$vrij_mb")"

# Logbestand kort houden: alleen de laatste 400 regels bewaren.
if [ "$(wc -l <"$LOG")" -gt 400 ]; then
    tail -400 "$LOG" >"$LOG.tmp" && mv "$LOG.tmp" "$LOG"
fi
