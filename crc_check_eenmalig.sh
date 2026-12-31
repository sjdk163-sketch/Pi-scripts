#!/bin/bash
# Eenmalige controle 2027-01-07: loopt de UDMA_CRC-teller van de WD-backupschijf
# (WD40NDZW, serie WD-WX62D16DH5U0) nog op? Stand op 2026-12-31 was 23.
[ "$(date +%Y-%m-%d)" = "2027-01-07" ] || exit 0
DEV=$(lsblk -dn -o NAME,SERIAL | awk '$2=="WD-WX62D16DH5U0"{print "/dev/"$1}')
if [ -z "$DEV" ]; then
  /usr/local/bin/backup-melding.sh "CRC-controle backupschijf: schijf WD 4 TB niet gevonden (los of ontkoppeld?)"; exit 0
fi
N=$(sudo smartctl -A "$DEV" | awk '/UDMA_CRC_Error_Count/{print $10}')
if [ "$N" = "23" ]; then
  T="CRC-controle backupschijf: teller nog op 23, geen nieuwe overdrachtsfouten sinds 31-12. Kabel is in orde."
else
  T="CRC-controle backupschijf: teller nu ${N:-onbekend} (was 23 op 31-12). Er zijn nieuwe overdrachtsfouten: vervang de USB-kabel of probeer een andere poort."
fi
echo "$(date) $T" >> /home/pi/logs/crc_check.log
/usr/local/bin/backup-melding.sh "$T"
