#!/usr/bin/env python3
"""
foto_telefoon.py - Dagelijkse import van de telefoonmap naar de jaarstructuur.

Bedoeld voor cron. Leest de telefoon-syncmap (bijv. /mnt/data/fotos/fotos-S22),
bepaalt per bestand de opnamedatum (EXIF eerst, daarna bestandsnaam), en KOPIEERT
het naar <doel>/<jaar>/JJJJMMDD_UUMMSS.jpg. De originelen in de telefoonmap
blijven staan, zodat de telefoonsync ongemoeid blijft.

Gemaakt om herhaald te draaien:
  - bestanden die al gekopieerd zijn worden overgeslagen (geen 'dubbel'-map)
  - een statusbestand onthoudt wat al gedaan is, dus volgende runs zijn snel
  - een lockbestand voorkomt dat twee runs door elkaar lopen
  - alles wordt met tijdstempel gelogd

Standaard DRY-RUN. Voeg --uitvoeren toe om echt te kopieren.

Voorbeelden:
    python3 foto_telefoon.py /mnt/data/fotos/fotos-S22 /mnt/data/fotos
    python3 foto_telefoon.py /mnt/data/fotos/fotos-S22 /mnt/data/fotos --uitvoeren

Cron (elke dag om 03:30):
    30 3 * * * /usr/bin/python3 /home/pi/scripts/foto_telefoon.py \\
        /mnt/data/fotos/fotos-S22 /mnt/data/fotos --uitvoeren \\
        --log /home/pi/scripts/foto_telefoon.log

Afhankelijkheden:
    python3 -m pip install Pillow
    python3 -m pip install pillow-heif   # optioneel, voor HEIC
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    from PIL import Image, ExifTags
except ImportError:
    print("Pillow ontbreekt: python3 -m pip install Pillow", file=sys.stderr)
    sys.exit(1)

try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except Exception:
    pass

FOTO_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".heic", ".heif",
             ".webp", ".bmp", ".gif", ".dng"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".3gp", ".3g2", ".avi", ".mkv", ".webm",
              ".wmv", ".mpg", ".mpeg", ".mts", ".m2ts", ".flv"}
MEDIA_EXTS = FOTO_EXTS | VIDEO_EXTS

DATE_TAGS = ["DateTimeOriginal", "DateTimeDigitized", "DateTime"]
EXIF_IFD = 0x8769

UUID_PAT = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                      r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def log(tekst: str, logbestand: Path | None):
    regel = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {tekst}"
    print(regel, flush=True)
    if logbestand:
        try:
            with open(logbestand, "a", encoding="utf-8") as f:
                f.write(regel + "\n")
        except OSError:
            pass


def lees_exif_datum(pad: Path) -> datetime | None:
    try:
        with Image.open(pad) as img:
            exif = img.getexif()
            if not exif:
                return None
            basis = {ExifTags.TAGS.get(k, k): v for k, v in exif.items()}
            try:
                sub = exif.get_ifd(EXIF_IFD)
                sub_named = {ExifTags.TAGS.get(k, k): v for k, v in sub.items()}
            except Exception:
                sub_named = {}
            for tag in DATE_TAGS:
                waarde = sub_named.get(tag) or basis.get(tag)
                if not waarde:
                    continue
                tekst = str(waarde).strip()
                for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
                    try:
                        return datetime.strptime(tekst[:19], fmt)
                    except ValueError:
                        continue
    except Exception:
        return None
    return None


def datum_uit_naam(naam: str) -> datetime | None:
    if UUID_PAT.search(naam):
        return None
    nu = datetime.now()
    dt_pat = re.compile(
        r"(?<!\d)(\d{4})[-_.]?(\d{2})[-_.]?(\d{2})[ _T-]+(\d{2})[-_.:]?(\d{2})"
        r"[-_.:]?(\d{2})(?:\d{1,3})?(?!\d)")
    d_pat = re.compile(r"(?<!\d)(\d{4})[-_.]?(\d{2})[-_.]?(\d{2})(?!\d)")
    for m in dt_pat.finditer(naam):
        j, mnd, dag, uur, minu, sec = (int(x) for x in m.groups())
        if 1990 <= j <= nu.year + 1:
            try:
                d = datetime(j, mnd, dag, uur, minu, sec)
                if d <= nu:
                    return d
            except ValueError:
                pass
    for m in d_pat.finditer(naam):
        j, mnd, dag = (int(x) for x in m.groups())
        if 1990 <= j <= nu.year + 1:
            try:
                d = datetime(j, mnd, dag)
                if d <= nu:
                    return d
            except ValueError:
                pass
    return None


QT_EPOCH = datetime(1904, 1, 1, tzinfo=timezone.utc)


def _scan_atoms(f, start: int, end: int):
    """Levert (type, payload_start, payload_size) voor MP4/MOV-atomen."""
    pos = start
    while pos < end:
        f.seek(pos)
        kop = f.read(8)
        if len(kop) < 8:
            return
        grootte = struct.unpack(">I", kop[:4])[0]
        atype = kop[4:8]
        kop_len = 8
        if grootte == 1:
            ext = f.read(8)
            if len(ext) < 8:
                return
            grootte = struct.unpack(">Q", ext)[0]
            kop_len = 16
        elif grootte == 0:
            grootte = end - pos
        if grootte < kop_len:
            return
        yield atype, pos + kop_len, grootte - kop_len
        pos += grootte


def lees_video_datum(pad: Path) -> datetime | None:
    """Opnamedatum uit de mvhd-atoom van een MP4/MOV-bestand."""
    try:
        grootte = pad.stat().st_size
        with open(pad, "rb") as f:
            moov = next((a for a in _scan_atoms(f, 0, grootte) if a[0] == b"moov"), None)
            if not moov:
                return None
            _, moov_off, moov_sz = moov
            mvhd = next((a for a in _scan_atoms(f, moov_off, moov_off + moov_sz)
                         if a[0] == b"mvhd"), None)
            if not mvhd:
                return None
            _, off, _ = mvhd
            f.seek(off)
            data = f.read(20)
            versie = data[0]
            secs = (struct.unpack(">Q", data[4:12])[0] if versie == 1
                    else struct.unpack(">I", data[4:8])[0])
            if not secs:
                return None
            dt = QT_EPOCH + timedelta(seconds=secs)
            return dt.astimezone().replace(tzinfo=None)
    except Exception:
        return None


def epoch_uit_naam(naam: str) -> datetime | None:
    """
    Unix-tijdstempel als bestandsnaam, zoals telefoons en apps die maken:
      175647241900214.mp4  -> eerste 13 cijfers = milliseconden
      1406881750.jpg       -> 10 cijfers = seconden
    """
    stam = Path(naam).stem
    m = re.match(r"^(\d{10,})", stam)
    if not m:
        return None
    cijfers = m.group(1)
    nu = datetime.now()
    for lengte in (13, 10):
        if len(cijfers) < lengte:
            continue
        kop = cijfers[:lengte]
        secs = int(kop) / 1000 if lengte == 13 else int(kop)
        try:
            d = datetime.fromtimestamp(secs)
        except (OSError, ValueError, OverflowError):
            continue
        if 2000 <= d.year <= nu.year + 1 and d <= nu:
            return d.replace(microsecond=0)
    return None


def bepaal_datum(pad: Path) -> tuple[datetime | None, str]:
    """Video-metadata / EXIF eerst, dan het tijdstempel of de datum in de naam."""
    if pad.suffix.lower() in VIDEO_EXTS:
        d = lees_video_datum(pad)
        if d:
            return d, "video"
    else:
        d = lees_exif_datum(pad)
        if d:
            return d, "exif"
    d = epoch_uit_naam(pad.name)
    if d:
        return d, "epoch"
    d = datum_uit_naam(pad.name)
    if d:
        return d, "naam"
    return None, "geen"


def bestand_hash(pad: Path, blok: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(pad, "rb") as f:
        for stuk in iter(lambda: f.read(blok), b""):
            h.update(stuk)
    return h.hexdigest()


def pixel_hash(pad: Path) -> str | None:
    """
    Hash van de BEELDINHOUD (gedecodeerde pixels), niet van het bestand.

    Nodig omdat foto_exif.py de EXIF herschrijft: het bestand verandert dan wel
    op byte-niveau, maar het beeld niet. Zo herkennen we 'zelfde foto, andere
    metadata' en voorkomen we _1-kopieen.
    Geeft None voor video's of onleesbare bestanden.
    """
    if pad.suffix.lower() in VIDEO_EXTS:
        return None
    try:
        with Image.open(pad) as img:
            img.draft(None, None)          # geen versnelde herschaling
            return hashlib.sha256(
                f"{img.mode}{img.size}".encode() + img.tobytes()).hexdigest()
    except Exception:
        return None


try:
    import imagehash
    PHASH_OK = True
except ImportError:
    PHASH_OK = False


def perceptuele_hash(pad: Path):
    """
    Perceptuele hash: beschrijft hoe de foto ERUITZIET. Ongevoelig voor
    hercompressie (Google Photos maakt kleinere JPEG's van dezelfde foto),
    maar onderscheidt wel echt verschillende opnamen.
    """
    if not PHASH_OK or pad.suffix.lower() in VIDEO_EXTS:
        return None
    try:
        with Image.open(pad) as img:
            img.draft("L", (256, 256))     # snel laden op lage resolutie
            return imagehash.phash(img.convert("L"))
    except Exception:
        return None


def zelfde_verhouding(a: tuple, b: tuple, marge: float = 0.02) -> bool:
    if not a or not b or 0 in a or 0 in b:
        return False
    va, vb = a[0] / a[1], b[0] / b[1]
    return abs(va - vb) / max(va, vb) <= marge


def afmetingen(pad: Path) -> tuple | None:
    try:
        with Image.open(pad) as img:
            return img.size
    except Exception:
        return None


def zelfde_foto(a: Path, b: Path, cache: dict, phash_drempel: int = 6) -> bool:
    """
    Is dit dezelfde foto? In oplopende mate van tolerantie:
      1. identiek bestand      (snel)
      2. identieke pixels      (zelfde beeld, andere metadata)
      3. perceptueel gelijk    (zelfde beeld, opnieuw gecomprimeerd)
    Stap 3 vereist gelijke beeldverhouding, zodat een staande foto nooit
    verward wordt met een panorama.
    """
    try:
        if bestand_hash(a) == bestand_hash(b):
            return True
    except OSError:
        return False

    ha = cache.get(("pix", a))
    if ha is None:
        ha = pixel_hash(a)
        cache[("pix", a)] = ha
    hb = pixel_hash(b)
    if ha is not None and ha == hb:
        return True

    # Verschillende beeldverhouding -> zeker een andere foto
    aa = cache.get(("afm", a))
    if aa is None:
        aa = afmetingen(a)
        cache[("afm", a)] = aa
    if not zelfde_verhouding(aa, afmetingen(b)):
        return False

    pa = cache.get(("ph", a))
    if pa is None:
        pa = perceptuele_hash(a)
        cache[("ph", a)] = pa
    pb = perceptuele_hash(b)
    if pa is None or pb is None:
        return False
    return (pa - pb) <= phash_drempel


def laad_status(pad: Path) -> dict:
    try:
        return json.loads(pad.read_text(encoding="utf-8"))
    except Exception:
        return {}


def bewaar_status(pad: Path, status: dict):
    tijdelijk = pad.with_suffix(pad.suffix + ".tmp")
    tijdelijk.write_text(json.dumps(status), encoding="utf-8")
    tijdelijk.replace(pad)


def ruim_varianten(doel: Path, droog: bool, verwijderen: bool,
                   logb: Path | None) -> int:
    """
    Ruimt eerder aangemaakte _1/_2-kopieen op die qua BEELD identiek zijn aan
    het basisbestand (ontstaan doordat de EXIF herschreven was).
    """
    pat = re.compile(r"^(\d{8}_\d{6})_(\d+)(\.[^.]+)$")
    stat = {"gevonden": 0, "opgeruimd": 0, "verschillend": 0}
    for pad in sorted(doel.rglob("*")):
        if not pad.is_file():
            continue
        m = pat.match(pad.name)
        if not m:
            continue
        basis = pad.with_name(m.group(1) + m.group(3))
        if not basis.exists():
            continue
        stat["gevonden"] += 1
        if not zelfde_foto(basis, pad, {}):
            stat["verschillend"] += 1
            continue
        log(f"  dubbel: {pad.relative_to(doel)}  (gelijk aan {basis.name})", logb)
        stat["opgeruimd"] += 1
        if droog:
            continue
        try:
            if verwijderen:
                pad.unlink()
            else:
                dmap = doel / "dubbel"
                dmap.mkdir(parents=True, exist_ok=True)
                bestemming = dmap / pad.name
                k = 0
                while bestemming.exists():
                    k += 1
                    bestemming = dmap / f"{pad.stem}_{k}{pad.suffix}"
                shutil.move(str(pad), str(bestemming))
        except OSError as e:
            log(f"  ! mislukt: {pad} ({e})", logb)
    log(f"Varianten: gevonden={stat['gevonden']} opgeruimd={stat['opgeruimd']} "
        f"echt-verschillend={stat['verschillend']}"
        + ("  (DRY-RUN)" if droog else ""), logb)
    return 0


def beschrijf(pad: Path) -> str:
    """Korte beschrijving van een bestand voor diagnose."""
    try:
        grootte = pad.stat().st_size
    except OSError:
        return "onleesbaar"
    afm = "?"
    try:
        with Image.open(pad) as img:
            afm = f"{img.size[0]}x{img.size[1]} {img.mode}"
    except Exception as e:
        afm = f"niet te openen ({type(e).__name__})"
    ph = pixel_hash(pad)
    return f"{grootte:>9} bytes  {afm:<18} pixhash={ph[:12] if ph else 'None'}"


def main() -> int:
    p = argparse.ArgumentParser(
        description="Dagelijkse import van de telefoonmap naar de jaarstructuur.")
    p.add_argument("bron", type=Path, help="Telefoonmap, bijv. /mnt/data/fotos/fotos-S22")
    p.add_argument("doel", type=Path, help="Basis van de jaarstructuur, bijv. /mnt/data/fotos")
    p.add_argument("--uitvoeren", action="store_true",
                   help="Kopieer echt (zonder deze vlag: dry-run)")
    p.add_argument("--verplaatsen", action="store_true",
                   help="Verplaats i.p.v. kopieren (leegt de telefoonmap)")
    p.add_argument("--per-maand", action="store_true",
                   help="Indelen per jaar/maand i.p.v. alleen jaar")
    p.add_argument("--status", type=Path, default=None,
                   help="Statusbestand. Standaard: <bron>/.foto_telefoon_status.json")
    p.add_argument("--log", type=Path, default=None, help="Logbestand")
    p.add_argument("--lock", type=Path, default=None,
                   help="Lockbestand. Standaard: <bron>/.foto_telefoon.lock")
    p.add_argument("--stil", action="store_true",
                   help="Log alleen de samenvatting, niet elk bestand")
    p.add_argument("--ruim-varianten", action="store_true",
                   help="Ruim eerder gemaakte _1/_2-kopieen op die qua beeld "
                        "identiek zijn aan het basisbestand")
    p.add_argument("--verwijderen", action="store_true",
                   help="Bij --ruim-varianten: verwijderen i.p.v. naar 'dubbel'")
    p.add_argument("--diagnose", type=int, default=0, metavar="N",
                   help="Toon voor de eerste N naambotsingen waarom bron en doel "
                        "als verschillend worden gezien (verandert niets)")
    p.add_argument("--phash-drempel", type=int, default=6,
                   help="Tolerantie voor 'zelfde foto, opnieuw gecomprimeerd'. "
                        "Lager = strenger. Standaard: 6")
    p.add_argument("--vervang-slechtere", action="store_true",
                   help="Is de telefoonversie van dezelfde foto duidelijk groter "
                        "(betere kwaliteit)? Vervang dan het doelbestand; het oude "
                        "gaat naar 'dubbel'.")
    args = p.parse_args()

    logb = args.log
    if args.ruim_varianten:
        if not args.doel.is_dir():
            log(f"FOUT: doelmap bestaat niet: {args.doel}", logb)
            return 1
        log(f"Varianten opruimen in {args.doel}"
            f"{' (DRY-RUN)' if not args.uitvoeren else ''}", logb)
        return ruim_varianten(args.doel, not args.uitvoeren, args.verwijderen, logb)

    if not args.bron.is_dir():
        log(f"FOUT: bronmap bestaat niet: {args.bron}", logb)
        return 1

    status_pad = args.status or (args.bron / ".foto_telefoon_status.json")
    lock_pad = args.lock or (args.bron / ".foto_telefoon.lock")
    droog = not args.uitvoeren

    # Lock: voorkom overlappende runs
    lock_fd = None
    if not droog:
        try:
            lock_fd = os.open(str(lock_pad), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(lock_fd, str(os.getpid()).encode())
        except FileExistsError:
            try:
                leeftijd = datetime.now().timestamp() - lock_pad.stat().st_mtime
            except OSError:
                leeftijd = 0
            if leeftijd > 6 * 3600:      # oude lock van een vastgelopen run
                log(f"Oude lock ({int(leeftijd/3600)}u) genegeerd en vervangen.", logb)
                lock_pad.unlink(missing_ok=True)
                lock_fd = os.open(str(lock_pad), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            else:
                log("Er draait al een import (lock aanwezig). Gestopt.", logb)
                return 0

    try:
        status = laad_status(status_pad)
        stat = {"nieuw": 0, "overgeslagen": 0, "al_gedaan": 0,
                "geen_datum": 0, "fout": 0, "vervangen": 0}
        diagnose_gedaan = [0]

        bestanden = sorted(p for p in args.bron.rglob("*")
                           if p.is_file() and p.suffix.lower() in MEDIA_EXTS
                           and not p.name.startswith("."))
        log(f"Start: {len(bestanden)} bestanden in {args.bron}"
            f"{' (DRY-RUN)' if droog else ''}", logb)

        for bron_pad in bestanden:
            try:
                st = bron_pad.stat()
            except OSError:
                continue
            sleutel = str(bron_pad.relative_to(args.bron))
            vinger = f"{st.st_size}:{int(st.st_mtime)}"

            # Al eerder verwerkt en onveranderd -> direct door
            if status.get(sleutel) == vinger:
                stat["al_gedaan"] += 1
                continue

            datum, herkomst = bepaal_datum(bron_pad)
            if datum is None:
                stat["geen_datum"] += 1
                if not args.stil:
                    log(f"  geen datum: {bron_pad.name}", logb)
                continue

            submap = f"{datum:%Y}" if not args.per_maand else f"{datum:%Y}/{datum:%m}"
            doelmap = args.doel / submap
            naam = f"{datum:%Y%m%d_%H%M%S}{bron_pad.suffix.lower()}"
            doel_pad = doelmap / naam

            # Bestaat er al iets op die naam? Zelfde foto (ook na EXIF-herschrijving)
            # -> overslaan in plaats van een _1-kopie maken.
            pix_cache: dict = {}
            n = 0
            klaar = False
            eerste_botsing = True
            while doel_pad.exists():
                if args.diagnose and diagnose_gedaan[0] < args.diagnose and eerste_botsing:
                    diagnose_gedaan[0] += 1
                    log(f"  DIAGNOSE {diagnose_gedaan[0]}: {bron_pad.name}", logb)
                    log(f"    bron : {beschrijf(bron_pad)}", logb)
                    log(f"    doel : {beschrijf(doel_pad)}  ({doel_pad.name})", logb)
                    _pa, _pb = perceptuele_hash(bron_pad), perceptuele_hash(doel_pad)
                    _afst = (_pa - _pb) if (_pa is not None and _pb is not None) else None
                    log(f"    phash-afstand: {_afst}  (drempel {args.phash_drempel}"
                        f"{'' if PHASH_OK else ', imagehash NIET geinstalleerd'})", logb)
                    eerste_botsing = False
                if zelfde_foto(bron_pad, doel_pad, pix_cache, args.phash_drempel):
                    # Zelfde foto. Telefoonversie duidelijk beter? Dan vervangen.
                    beter = (args.vervang_slechtere and
                             st.st_size > doel_pad.stat().st_size * 1.2)
                    if beter:
                        if not args.stil:
                            log(f"  vervang: {submap}/{doel_pad.name} door betere "
                                f"versie ({doel_pad.stat().st_size} -> {st.st_size} bytes)",
                                logb)
                        stat["vervangen"] += 1
                        if not droog:
                            try:
                                dmap = args.doel / "dubbel"
                                dmap.mkdir(parents=True, exist_ok=True)
                                oud = dmap / doel_pad.name
                                k = 0
                                while oud.exists():
                                    k += 1
                                    oud = dmap / f"{doel_pad.stem}_{k}{doel_pad.suffix}"
                                shutil.move(str(doel_pad), str(oud))
                                shutil.copy2(bron_pad, doel_pad)
                                status[sleutel] = vinger
                            except OSError as e:
                                stat["fout"] += 1
                                log(f"  ! vervangen mislukt: {doel_pad} ({e})", logb)
                    else:
                        stat["overgeslagen"] += 1
                        status[sleutel] = vinger   # niet nog eens bekijken
                    klaar = True
                    break
                n += 1
                doel_pad = doelmap / f"{datum:%Y%m%d_%H%M%S}_{n}{bron_pad.suffix.lower()}"
            if klaar:
                continue

            if not args.stil:
                actie = "verplaats" if args.verplaatsen else "kopieer"
                log(f"  {actie}: {bron_pad.name} -> {submap}/{doel_pad.name} ({herkomst})",
                    logb)
            stat["nieuw"] += 1
            if droog:
                continue
            try:
                doelmap.mkdir(parents=True, exist_ok=True)
                if args.verplaatsen:
                    shutil.move(str(bron_pad), str(doel_pad))
                else:
                    shutil.copy2(bron_pad, doel_pad)
                    status[sleutel] = vinger
            except OSError as e:
                stat["fout"] += 1
                log(f"  ! mislukt: {bron_pad} ({e})", logb)

        if not droog:
            try:
                bewaar_status(status_pad, status)
            except OSError as e:
                log(f"Kon status niet opslaan: {e}", logb)

        log(f"Klaar. nieuw={stat['nieuw']} al-aanwezig={stat['overgeslagen']} "
            f"vervangen={stat['vervangen']} eerder-gedaan={stat['al_gedaan']} "
            f"geen-datum={stat['geen_datum']} fouten={stat['fout']}"
            + ("  (DRY-RUN, niets gewijzigd)" if droog else ""), logb)
        return 0
    finally:
        if lock_fd is not None:
            os.close(lock_fd)
            lock_pad.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())