#!/usr/bin/env python3
"""
foto_exif.py - Zet de datum uit de BESTANDSNAAM in de EXIF.

Bedoeld als vervolg op foto_sorteer.py: de bestandsnaam is inmiddels correct
(JJJJMMDD_UUMMSS), maar de EXIF-opnamedatum staat soms nog verkeerd (bijv. 2026).
Immich en andere fotobeheerders sorteren op EXIF DateTimeOriginal, niet op de
bestandsnaam - vandaar dat die datum moet worden bijgewerkt.

Voor JPEG wordt alleen het EXIF-blok vervangen; de beeldpixels blijven exact
gelijk (geen hercompressie, geen kwaliteitsverlies).
Voor bestanden waar dat niet kan (PNG/HEIC/video) wordt alleen de
bestandsdatum (mtime) gelijkgezet - veel tools vallen daarop terug.

Standaard DRY-RUN. Voeg --uitvoeren toe om echt te schrijven.

Voorbeelden:
    # Tonen wat er zou gebeuren:
    python3 foto_exif.py C:\\Fotos

    # Echt uitvoeren:
    python3 foto_exif.py C:\\Fotos --uitvoeren

    # Alleen een paar jaarmappen, stil met voortgangsbalk:
    python3 foto_exif.py C:\\Fotos\\20?? --uitvoeren --stil

Afhankelijkheden:
    python3 -m pip install piexif Pillow
"""

import argparse
import os
import re
import sys
from datetime import datetime
from pathlib import Path

try:
    import piexif
except ImportError:
    print("piexif ontbreekt. Installeer met: python3 -m pip install piexif",
          file=sys.stderr)
    sys.exit(1)

# Bestandstypen waarin we EXIF kunnen schrijven zonder hercompressie
EXIF_EXTS = {".jpg", ".jpeg"}

# Overige media: alleen mtime gelijkzetten
OVERIGE_EXTS = {
    ".png", ".tif", ".tiff", ".heic", ".heif", ".webp", ".bmp", ".gif", ".dng",
    ".mp4", ".mov", ".m4v", ".3gp", ".3g2", ".avi", ".mkv", ".webm", ".wmv",
    ".mpg", ".mpeg", ".mts", ".m2ts", ".flv",
}

MEDIA_EXTS = EXIF_EXTS | OVERIGE_EXTS


UUID_PAT = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def datum_uit_naam(naam: str) -> datetime | None:
    """
    Haalt de datum uit de bestandsnaam. Herkent o.a.:
      20120103_211213      IMG_20120103_211213     PXL_20120103_211213xxx
      2012-01-03 21.12.13  Screenshot_2012-01-03-21-12-13
      20120103   2012-01-03   IMG-20120103-WA0001  (datum-only -> 00:00:00)

    Weigert bewust:
      - UUID-namen (bijv. 20711117-a387-4e3a-9134-290d13bd1fcb): die zien er
        toevallig uit als een datum maar zijn het niet.
      - datums in de toekomst.
    """
    if UUID_PAT.search(naam):
        return None

    grens = datetime.now().year + 1
    dt_pat = re.compile(
        r"(?<!\d)(\d{4})[-_.]?(\d{2})[-_.]?(\d{2})[ _T-]+(\d{2})[-_.:]?(\d{2})"
        r"[-_.:]?(\d{2})(?:\d{1,3})?(?!\d)")
    d_pat = re.compile(r"(?<!\d)(\d{4})[-_.]?(\d{2})[-_.]?(\d{2})(?!\d)")

    nu = datetime.now()
    for m in dt_pat.finditer(naam):
        j, mnd, dag, uur, minu, sec = (int(x) for x in m.groups())
        if 1990 <= j <= grens:
            try:
                d = datetime(j, mnd, dag, uur, minu, sec)
                if d <= nu:
                    return d
            except ValueError:
                pass
    for m in d_pat.finditer(naam):
        j, mnd, dag = (int(x) for x in m.groups())
        if 1990 <= j <= grens:
            try:
                d = datetime(j, mnd, dag)
                if d <= nu:
                    return d
            except ValueError:
                pass
    return None


def huidige_exif_datum(pad: Path) -> datetime | None:
    """Leest de bestaande EXIF DateTimeOriginal (of DateTimeDigitized/DateTime)."""
    try:
        exif = piexif.load(str(pad))
    except Exception:
        return None
    for ifd, tag in (("Exif", piexif.ExifIFD.DateTimeOriginal),
                     ("Exif", piexif.ExifIFD.DateTimeDigitized),
                     ("0th", piexif.ImageIFD.DateTime)):
        waarde = exif.get(ifd, {}).get(tag)
        if not waarde:
            continue
        tekst = waarde.decode("ascii", "ignore").strip() if isinstance(waarde, bytes) else str(waarde)
        try:
            return datetime.strptime(tekst[:19], "%Y:%m:%d %H:%M:%S")
        except ValueError:
            continue
    return None


def schrijf_exif_datum(pad: Path, datum: datetime) -> tuple[bool, str]:
    """
    Schrijft de datum in DateTimeOriginal, DateTimeDigitized en DateTime.
    Vervangt alleen het EXIF-blok; de beeldpixels blijven ongewijzigd.
    Geeft (gelukt, melding).
    """
    stempel = datum.strftime("%Y:%m:%d %H:%M:%S").encode("ascii")
    try:
        try:
            exif = piexif.load(str(pad))
        except Exception:
            exif = {"0th": {}, "Exif": {}, "GPS": {}, "1st": {}, "thumbnail": None}

        for sleutel in ("0th", "Exif", "GPS", "1st"):
            exif.setdefault(sleutel, {})
        exif["Exif"][piexif.ExifIFD.DateTimeOriginal] = stempel
        exif["Exif"][piexif.ExifIFD.DateTimeDigitized] = stempel
        exif["0th"][piexif.ImageIFD.DateTime] = stempel

        try:
            blok = piexif.dump(exif)
        except Exception:
            # Beschadigde velden (komt voor bij oude camera's): opnieuw met
            # alleen de datumvelden, rest laten vallen.
            schoon = {"0th": {piexif.ImageIFD.DateTime: stempel},
                      "Exif": {piexif.ExifIFD.DateTimeOriginal: stempel,
                               piexif.ExifIFD.DateTimeDigitized: stempel},
                      "GPS": {}, "1st": {}, "thumbnail": None}
            blok = piexif.dump(schoon)

        piexif.insert(blok, str(pad))
        return True, "exif"
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


def zet_mtime(pad: Path, datum: datetime) -> tuple[bool, str]:
    """
    Zet de bestandsdatum gelijk aan de opnamedatum.
    Geeft (gelukt, melding); crasht niet op rechtenproblemen.
    """
    try:
        ts = datum.timestamp()
        os.utime(pad, (ts, ts))
        return True, ""
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


def vind_bronmappen(patroon: str) -> list[Path]:
    """Zet een bronopgave om in een lijst mappen; jokertekens toegestaan."""
    p = Path(patroon)
    if not any(teken in p.name for teken in "*?["):
        return [p] if p.is_dir() else []
    ouder = p.parent if str(p.parent) else Path(".")
    return sorted(k for k in ouder.glob(p.name) if k.is_dir())


# Interne mappen van Immich e.d.: nooit aankomen (door de app beheerd)
BEHEERDE_MAPPEN = {
    "thumbs", "encoded-video", "profile", "backups", "upload",
    ".immich", "@eaDir", "#recycle",
}


def verzamel(bronnen: list[Path], recursief: bool) -> list[Path]:
    """Verzamelt mediabestanden uit de bronmappen (verborgen mappen overslaan)."""
    gevonden, gezien = [], set()
    for bron in bronnen:
        it = bron.rglob("*") if recursief else bron.glob("*")
        for pad in it:
            if not pad.is_file() or pad.suffix.lower() not in MEDIA_EXTS:
                continue
            rel = pad.relative_to(bron)
            mappen = rel.parts[:-1]
            if any(deel.startswith(".") for deel in mappen):
                continue
            if any(deel in BEHEERDE_MAPPEN for deel in mappen):
                continue
            sleutel = str(pad.resolve())
            if sleutel in gezien:
                continue
            gezien.add(sleutel)
            gevonden.append(pad)
    return sorted(gevonden)


def main() -> int:
    p = argparse.ArgumentParser(
        description="Zet de datum uit de bestandsnaam in de EXIF (voor Immich e.d.).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("bron", nargs="+",
                   help="Map(pen) met foto's. Jokertekens toegestaan, bijv. C:\\Fotos\\20??")
    p.add_argument("--uitvoeren", action="store_true",
                   help="Schrijf echt (zonder deze vlag: dry-run)")
    p.add_argument("--alleen-ontbrekend", action="store_true",
                   help="Alleen schrijven als er nog GEEN EXIF-datum is (niets overschrijven)")
    p.add_argument("--marge-sec", type=int, default=2,
                   help="Verschil in seconden dat als 'gelijk' telt. Standaard: 2")
    p.add_argument("--geen-mtime", action="store_true",
                   help="Pas de bestandsdatum (mtime) niet aan")
    p.add_argument("--geen-recursie", action="store_true",
                   help="Alleen de opgegeven map zelf, niet de submappen")
    p.add_argument("--stil", action="store_true",
                   help="Alleen een voortgangsbalk i.p.v. een regel per bestand")
    p.add_argument("--forceer", action="store_true",
                   help="Ga toch door als de bronmap op app-beheerde opslag lijkt")
    args = p.parse_args()

    bronmappen, gezien_map = [], set()
    for patroon in args.bron:
        treffers = vind_bronmappen(patroon)
        if not treffers:
            print(f"Geen bestaande map gevonden voor: {patroon}", file=sys.stderr)
        for b in treffers:
            s = str(b.resolve())
            if s not in gezien_map:
                gezien_map.add(s)
                bronmappen.append(b)
    if not bronmappen:
        print("Geen bronmappen om te verwerken.", file=sys.stderr)
        return 1
    if len(bronmappen) > 1 or any(t in args.bron[0] for t in "*?["):
        print(f"Bronmappen ({len(bronmappen)}):")
        for b in bronmappen:
            print(f"  {b}")
        print()

    droog = not args.uitvoeren

    # Waarschuwen bij Immich's eigen opslag: die is door de app beheerd.
    verdacht = [b for b in bronmappen
                if any(deel in BEHEERDE_MAPPEN for deel in b.parts)]
    if verdacht:
        print("LET OP: dit lijkt op de interne opslag van Immich (thumbs/, "
              "encoded-video/, upload/).", file=sys.stderr)
        print("Die bestanden worden door Immich zelf beheerd - pas ze niet aan.",
              file=sys.stderr)
        print("Draai dit script op je ORIGINELE fotomap en laat Immich daarna "
              "opnieuw scannen.\n", file=sys.stderr)
        if not args.forceer:
            print("Afgebroken. Gebruik --forceer als je zeker weet wat je doet.",
                  file=sys.stderr)
            return 1

    print(f"== {'DRY-RUN (niets wordt gewijzigd)' if droog else 'UITVOEREN - EXIF SCHRIJVEN'} ==\n")

    bestanden = verzamel(bronmappen, recursief=not args.geen_recursie)
    if not bestanden:
        print("Geen mediabestanden gevonden.")
        return 0

    stat = {"aangepast": 0, "klopte_al": 0, "alleen_mtime": 0,
            "geen_naamdatum": 0, "fout": 0}
    totaal = len(bestanden)
    stap = max(1, totaal // 200)
    _breedte = [0]

    def voortgang(i: int):
        pct = i * 100 // totaal if totaal else 100
        regel = (f"{i}/{totaal} ({pct}%)  aangepast:{stat['aangepast']} "
                 f"ok:{stat['klopte_al']} mtime:{stat['alleen_mtime']} "
                 f"geen-datum:{stat['geen_naamdatum']} fout:{stat['fout']}")
        _breedte[0] = len(regel)
        print(f"\r{regel}   ", end="", flush=True)

    def regel(tekst: str):
        if args.stil:
            print("\r" + " " * (_breedte[0] + 4) + "\r" + tekst)
        else:
            print(tekst)

    for i, pad in enumerate(bestanden, 1):
        datum = datum_uit_naam(pad.name)
        if datum is None:
            stat["geen_naamdatum"] += 1
            if not args.stil:
                regel(f"[geen datum in naam] {pad}")
            if args.stil and (i % stap == 0 or i == totaal):
                voortgang(i)
            continue

        is_jpeg = pad.suffix.lower() in EXIF_EXTS
        huidig = huidige_exif_datum(pad) if is_jpeg else None

        if is_jpeg:
            if huidig and args.alleen_ontbrekend:
                stat["klopte_al"] += 1
                if args.stil and (i % stap == 0 or i == totaal):
                    voortgang(i)
                continue
            if huidig and abs((huidig - datum).total_seconds()) <= args.marge_sec:
                stat["klopte_al"] += 1
                if not args.geen_mtime and not droog:
                    zet_mtime(pad, datum)
                if args.stil and (i % stap == 0 or i == totaal):
                    voortgang(i)
                continue

            was = huidig.strftime("%Y-%m-%d %H:%M:%S") if huidig else "geen EXIF-datum"
            regel(f"{pad}  |  {was}  ->  {datum:%Y-%m-%d %H:%M:%S}")
            if droog:
                stat["aangepast"] += 1
            else:
                gelukt, melding = schrijf_exif_datum(pad, datum)
                if gelukt:
                    stat["aangepast"] += 1
                    if not args.geen_mtime:
                        zet_mtime(pad, datum)
                else:
                    stat["fout"] += 1
                    regel(f"   ! mislukt: {melding}")
        else:
            # Geen JPEG: alleen de bestandsdatum gelijkzetten
            if not args.stil:
                regel(f"[mtime] {pad}  ->  {datum:%Y-%m-%d %H:%M:%S}")
            if not droog and not args.geen_mtime:
                gelukt, melding = zet_mtime(pad, datum)
                if gelukt:
                    stat["alleen_mtime"] += 1
                else:
                    stat["fout"] += 1
                    regel(f"   ! mtime mislukt: {melding}")
            else:
                stat["alleen_mtime"] += 1

        if args.stil and (i % stap == 0 or i == totaal):
            voortgang(i)

    if args.stil:
        print()

    print("\n== Samenvatting ==")
    print(f"EXIF aangepast:     {stat['aangepast']}")
    print(f"Klopte al:          {stat['klopte_al']}")
    print(f"Alleen mtime gezet: {stat['alleen_mtime']}  (geen JPEG)")
    print(f"Geen datum in naam: {stat['geen_naamdatum']}  (overgeslagen)")
    print(f"Fouten:             {stat['fout']}")
    if droog:
        print("\nDit was een dry-run. Voeg --uitvoeren toe om echt te schrijven.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
