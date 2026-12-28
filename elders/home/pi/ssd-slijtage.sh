#!/bin/bash
# ssd-slijtage.sh - Slijtage- en gezondheidsstand van alle drie de SSD's in de Pi.
#
# Aangemaakt 2026-08-01, na de overstap van SD-kaart naar NVMe; uitgebreid met
# de SATA-schijven omdat juist dáár de continue schrijflast zit (nilm.db schrijft
# elke seconde een rij, power_database.db elk kwartier).
# Op 2026-08-02 gecorrigeerd (de NVMe bleek toch echt een SanDisk te zijn, niet
# een WD Green) en aangevuld met de tweede SATA-SSD, die over het hoofd was
# gezien bij het schrijven van dit script.
#
#   /dev/nvme0n1  SanDisk SSD Plus 250GB NVMe (model SDSSDA3N-250G), bootschijf.
#                 Bevestigd via `smartctl -i`/`nvme id-ctrl`: model, serienummer
#                 en PCI-vendor (0x15b7 = SanDisk) komen overeen met een echte
#                 SanDisk SSD Plus NVMe, geen rebrand. Fabrieksopgave (datasheet
#                 SDSSDA3N-250G-G26): 40 TB.
#   /dev/sda      Crucial BX500 240GB, gemount als /mnt/SSD en via bind-mount
#                 zichtbaar als /home/pi/ftp. Fabrieksopgave ~80 TB.
#   /dev/sdb      "S5-1TB", 1 TB SATA-SSD, tweede toegevoegde drive van
#                 2026-08-01. Generiek/OEM-merk, niet in de smartctl-database en
#                 geen officiële TBW-opgave vindbaar -- daarom hieronder géén
#                 verzonnen schrijfbudget, wel de eigen wear-attributen van de
#                 schijf (169 en 232; zie sata_rapport hieronder).
#
# De maatstaf die telt is wat de schijf zélf over zijn slijtage rapporteert
# (NVMe: percentage_used, SATA: attribuut 202 Percent_Lifetime_Remain waar
# aanwezig). Dat is betrouwbaarder dan het geschreven volume naast een
# TBW-opgave leggen -- en bij sdb hebben we sowieso geen TBW-opgave.
set -u

NVME_DEV="/dev/nvme0n1"
NVME_TBW=40
SATA_DEV="/dev/sda"
SATA_TBW=80
SATA_DEV2="/dev/sdb"
SATA_TBW2=""   # onbekend voor dit OEM-merk; laat leeg

if [ "$(id -u)" -ne 0 ]; then
    echo "FOUT: moet als root draaien: sudo $0"
    exit 1
fi

echo
echo "== NVMe (bootschijf) =================================================="

if ! command -v nvme >/dev/null 2>&1; then
    echo "  nvme-cli ontbreekt (sudo apt install nvme-cli)"
elif [ ! -e "$NVME_DEV" ]; then
    echo "  $NVME_DEV niet gevonden"
else
nvme smart-log "$NVME_DEV" -o json 2>/dev/null | TBW="$NVME_TBW" DEV="$NVME_DEV" python3 -c '
import json, os, sys

d = json.load(sys.stdin)

def num(v):
    if isinstance(v, str):
        return int(v, 16) if v.startswith("0x") else int(v.replace(",", ""))
    return v

def get(*namen, standaard=0):
    "nvme-cli wisselt van sleutelnaam tussen versies (percent_used/percentage_used)."
    for n in namen:
        if n in d:
            return num(d[n])
    return standaard

tbw = float(os.environ["TBW"])
naam = os.environ["DEV"]
# Eén data unit = 1000 sectoren van 512 byte = 512.000 byte.
gb_w = get("data_units_written") * 512000 / 1e9
gebruikt = get("percent_used", "percentage_used")
spare = get("avail_spare", "available_spare")
drempel = get("spare_thresh", "available_spare_threshold", standaard=10)
uren = get("power_on_hours")
warn = get("critical_warning")

print(f"  schijf          : {naam}  (SanDisk SSD Plus 250GB NVMe)")
print(f"  slijtage        : {gebruikt}% verbruikt van de opgegeven levensduur")
print(f"  reserveblokken  : {spare}% over (alarm onder {drempel}%)")
print(f"  geschreven      : {gb_w/1000:.2f} TB van ~{tbw:.0f} TB budget ({gb_w/1000/tbw*100:.2f}%)")
temp_c = get("temperature") - 273
print(f"  temperatuur     : {temp_c}°C")
print(f"  bedrijfsuren    : {uren:,}".replace(",", "."))
fouten = get("media_errors")
print(f"  mediafouten     : {fouten}")

# Pas prognosticeren na een week draaien. Daarvoor domineert het eenmalige
# klonen het gemiddelde en komt er onzin uit.
if uren >= 168:
    per_dag = gb_w / uren * 24
    if per_dag > 0:
        print(f"  tempo           : {per_dag:.1f} GB/dag gemiddeld")
        print(f"  prognose        : ~{(tbw*1000-gb_w)/per_dag/365:.0f} jaar tot het budget op is")
else:
    print(f"  tempo           : nog niet te zeggen ({uren} bedrijfsuren; vanaf 168)")

if warn != 0:
    print(f"  >> LET OP: critical_warning = {warn}")
elif spare <= drempel or gebruikt >= 90:
    print("  >> LET OP: nadert einde opgegeven levensduur")
else:
    print("  status          : gezond")
'
fi

sata_rapport() {
    local dev="$1" tbw="$2" label="$3"

    if ! command -v smartctl >/dev/null 2>&1; then
        echo "  smartmontools ontbreekt (sudo apt install smartmontools)"
        return
    elif [ ! -e "$dev" ]; then
        echo "  $dev niet gevonden"
        return
    fi

    smartctl -A -H -i -j "$dev" 2>/dev/null | TBW="$tbw" DEV="$dev" python3 -c '
import json, os, sys

d = json.load(sys.stdin)
attr = {a["id"]: a for a in d.get("ata_smart_attributes", {}).get("table", [])}

def raw(i, standaard=0):
    return attr[i]["raw"]["value"] if i in attr else standaard

def heeft(i):
    return i in attr

tbw_str = os.environ["TBW"]
tbw = float(tbw_str) if tbw_str else None
model = d.get("model_name", "onbekend")
uren = raw(9)
# Total_LBAs_Written zit bij de meeste merken op ID 246, bij sommige op 241;
# eenheid (sectoren van 512 byte) is niet bij elk OEM-merk gegarandeerd.
lbas_id = 246 if heeft(246) else 241
gb_w = raw(lbas_id) * 512 / 1e9
lbas_zeker = heeft(246)  # 246 is de gedocumenteerde ID; 241 is een gok

crc = raw(199)
herplaatst = raw(5)
temp = attr.get(194, {}).get("raw", {}).get("string", "?").split()[0]
gezond = d.get("smart_status", {}).get("passed")

if heeft(202):
    over = raw(202, 100)          # Percent_Lifetime_Remain: 100 = ongebruikt
    slijtage_bron = "attribuut 202 (Percent_Lifetime_Remain)"
elif heeft(169):
    over = raw(169, 100)          # gangbare conventie op o.a. SM2258-controllers
    slijtage_bron = "attribuut 169 (fabrikant-specifiek, niet in smartctl-database)"
else:
    over = None
    slijtage_bron = None

naam = os.environ["DEV"]
print(f"  schijf          : {naam}  ({model})")
if over is not None:
    print(f"  slijtage        : {100-over}% verbruikt van de opgegeven levensduur  [{slijtage_bron}]")
else:
    print("  slijtage        : geen bruikbaar slijtage-attribuut gevonden voor dit merk")
if heeft(232):
    print(f"  reserveblokken  : {raw(232)}% over")

if tbw is not None:
    print(f"  geschreven      : {gb_w/1000:.2f} TB van ~{tbw:.0f} TB budget ({gb_w/1000/tbw*100:.2f}%)")
else:
    teller = f"{raw(lbas_id):,}".replace(",", ".")
    eenheid_note = "" if lbas_zeker else "  (eenheid voor dit merk niet bevestigd, dus indicatief)"
    print(f"  geschreven      : ruwe teller {teller} -- geen TBW-opgave bekend voor dit merk{eenheid_note}")
print(f"  temperatuur     : {temp}°C")
print(f"  bedrijfsuren    : {uren:,}".replace(",", ".") + f"  ({uren/24/365:.1f} jaar)")
print(f"  herplaatste blokken : {herplaatst}")
print(f"  SATA CRC-fouten : {crc}")

if tbw is not None and uren >= 168:
    per_dag = gb_w / uren * 24
    if per_dag > 0:
        print(f"  tempo           : {per_dag:.2f} GB/dag gemiddeld")
        print(f"  prognose        : ~{(tbw*1000-gb_w)/per_dag/365:.0f} jaar tot het budget op is")

print()
if gezond is False:
    print("  >> LET OP: SMART-zelftest meldt een probleem")
elif herplaatst > 0 or (over is not None and over <= 10):
    print("  >> LET OP: nadert einde levensduur of herplaatst blokken")
else:
    print("  status          : gezond")

if crc > 0:
    print(f"  >> {crc} CRC-fouten op de SATA-verbinding. Dat zijn kabel-/adapter-")
    print("     storingen, geen schijfslijtage. Blijft het getal staan: prima.")
    print("     Loopt het op, dan is de kabel of de USB-SATA-adapter verdacht.")

# Attribuut 194 heeft bij sommige merken (o.a. Crucial) een drempel van 50, zodat
# elke temperatuur boven 50 gr. C als "FAILING_NOW" wordt gemarkeerd. Dat is een
# eigenaardigheid van de fabrikant, geen storing -- daarom hier niet als alarm
# behandeld.
'
}

echo
echo "== SATA-SSD 1: Crucial BX500 (nilm.db, power_database.db, foscam, FTP/Samba) ==="
sata_rapport "$SATA_DEV" "$SATA_TBW" "Crucial BX500"
echo

echo "== SATA-SSD 2: S5-1TB (toegevoegd 2026-08-01) ========================="
sata_rapport "$SATA_DEV2" "$SATA_TBW2" "S5-1TB"
echo
