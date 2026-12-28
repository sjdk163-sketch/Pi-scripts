#!/usr/bin/env python3
"""
foto_sorteer.py - Sorteert foto's op opnamedatum.

Leest een directorystructuur recursief door, bepaalt de opnamedatum
(EXIF DateTimeOriginal, met fallbacks), hernoemt elk bestand naar
JJJJMMDD_UUMMSS en verplaatst het naar <doel>/<jaar>/.

Standaard draait het script in DRY-RUN: het laat alleen zien wat het
zou doen. Voeg --uitvoeren toe om echt te verplaatsen of te kopieren.

Voorbeelden:
    # Alleen tonen wat er zou gebeuren (veilig):
    python3 foto_sorteer.py ~/Foto-import ~/Foto-archief

    # Echt uitvoeren (verplaatsen):
    python3 foto_sorteer.py ~/Foto-import ~/Foto-archief --uitvoeren

    # Kopieren i.p.v. verplaatsen, en per jaar/maand indelen:
    python3 foto_sorteer.py ~/Foto-import ~/Foto-archief --kopieren --per-maand --uitvoeren

Afhankelijkheden:
    pip install Pillow
    pip install pillow-heif   # optioneel, voor HEIC/HEIF (iPhone-foto's)
"""

import argparse
import hashlib
import json
import re
import shutil
import struct
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

# --- EXIF uitlezen via Pillow ------------------------------------------------
try:
    from PIL import Image, ExifTags
except ImportError:
    print("Pillow ontbreekt. Installeer met: pip install Pillow", file=sys.stderr)
    sys.exit(1)

# Optioneel: HEIC/HEIF-ondersteuning (iPhone-foto's)
try:
    import pillow_heif
    pillow_heif.register_heif_opener()
    HEIC_OK = True
    HEIC_REDEN = ""
except Exception as _e:  # ImportError, maar ook DLL-/laadfouten
    HEIC_OK = False
    HEIC_REDEN = f"{type(_e).__name__}: {_e}"

# Bestandsextensies die we als foto beschouwen
FOTO_EXTS = {
    ".jpg", ".jpeg", ".png", ".tif", ".tiff",
    ".heic", ".heif", ".webp", ".bmp", ".gif", ".dng",
}

# Video-extensies. Datum uit metadata werkt voor MP4/MOV-varianten
# (ISO base media format); de rest valt terug op sidecar of bestandsdatum.
VIDEO_EXTS = {
    ".mp4", ".mov", ".m4v", ".3gp", ".3g2",
    ".avi", ".mkv", ".webm", ".wmv", ".mpg", ".mpeg",
    ".mts", ".m2ts", ".flv",
}

MEDIA_EXTS = FOTO_EXTS | VIDEO_EXTS

# EXIF-datumtags in voorkeursvolgorde
DATE_TAGS = ["DateTimeOriginal", "DateTimeDigitized", "DateTime"]

# EXIF-sub-IFD waar DateTimeOriginal en DateTimeDigitized in zitten
EXIF_IFD = 0x8769

# QuickTime/MP4 tellen seconden vanaf 1904-01-01 00:00:00 UTC
QT_EPOCH = datetime(1904, 1, 1, tzinfo=timezone.utc)


def parse_exif_datum(waarde) -> datetime | None:
    """Zet een EXIF-datumstring om naar een datetime-object."""
    tekst = str(waarde).strip()
    if not tekst or tekst.startswith(("0000", "    ")):
        return None
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(tekst[:19], fmt)
        except ValueError:
            continue
    return None


def lees_exif_datum(pad: Path) -> datetime | None:
    """Haalt de opnamedatum uit de EXIF-data, of None als die er niet is."""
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
                datum = parse_exif_datum(waarde) if waarde else None
                if datum:
                    return datum
    except Exception:
        return None
    return None


def lees_camera(pad: Path) -> str | None:
    """
    Leest het cameramerk uit de EXIF (Make, anders Model) als laatste redmiddel
    voor foto's zonder bruikbare datum. Geeft een schone mapnaam terug, bijv.
    'OLYMPUS OPTICAL CO.,LTD' -> 'Olympus'. None als er niets leesbaars is.
    """
    if pad.suffix.lower() in VIDEO_EXTS:
        return None
    try:
        with Image.open(pad) as img:
            exif = img.getexif()
            if not exif:
                return None
            make = exif.get(271)   # Make
            model = exif.get(272)  # Model
    except Exception:
        return None

    def schoon(waarde) -> str:
        if not waarde:
            return ""
        tekst = str(waarde).replace("\x00", "").strip()
        tekst = re.sub(r'[<>:"/\\|?*\r\n\t]', "", tekst)   # ongeldige mapnaam-tekens
        return re.sub(r"\s+", " ", tekst).strip(" .")

    make, model = schoon(make), schoon(model)
    if make:
        return make.split()[0].title()[:40]   # merk = eerste woord ('Olympus')
    if model:
        return model[:40]
    return None


def vind_sidecar(pad: Path) -> Path | None:
    """
    Zoekt het Google Takeout JSON-sidecarbestand bij een foto.

    Takeout gebruikt door de jaren heen wisselende namen:
      foto.jpg.json
      foto.jpg.supplemental-metadata.json   (nieuwer)
      foto.jpg.suppl.json / afgekapte varianten (lange namen)
      foto(1).jpg  ->  foto.jpg(1).json      (bewerkte duplicaten)
    """
    map_ = pad.parent
    naam = pad.name

    # 1. Directe kandidaten
    kandidaten = [
        map_ / f"{naam}.json",
        map_ / f"{naam}.supplemental-metadata.json",
    ]

    # 2. Duplicaat-patroon: foto(1).jpg -> foto.jpg(1).json
    m = re.match(r"^(.*?)(\(\d+\))(\.[^.]+)$", naam)
    if m:
        basis, teller, ext = m.groups()
        kandidaten.append(map_ / f"{basis}{ext}{teller}.json")
        kandidaten.append(map_ / f"{basis}{ext}{teller}.supplemental-metadata.json")

    for k in kandidaten:
        if k.exists():
            return k

    # 3. Afgekapte namen: Google kort lange bestandsnamen in de JSON in.
    #    Zoek een .json waarvan de kern een prefix is van de fotonaam.
    for j in map_.glob("*.json"):
        kern = j.name
        for suf in (".supplemental-metadata.json", ".suppl.json", ".json"):
            if kern.endswith(suf):
                kern = kern[: -len(suf)]
                break
        if len(kern) >= 6 and naam.startswith(kern):
            return j

    return None


def lees_sidecar_datum(pad: Path) -> datetime | None:
    """Leest photoTakenTime (Unix-epoch) uit het JSON-sidecarbestand."""
    sidecar = vind_sidecar(pad)
    if not sidecar:
        return None
    try:
        with open(sidecar, "r", encoding="utf-8") as f:
            data = json.load(f)
        for sleutel in ("photoTakenTime", "creationTime"):
            blok = data.get(sleutel)
            if isinstance(blok, dict) and blok.get("timestamp"):
                # Epoch is UTC; fromtimestamp geeft lokale tijd (fijn voor NL).
                return datetime.fromtimestamp(int(blok["timestamp"]))
    except Exception:
        return None
    return None


def _scan_atoms(f, start: int, end: int):
    """Levert (type, payload_start, payload_size) voor atomen in [start, end)."""
    pos = start
    while pos < end:
        f.seek(pos)
        kop = f.read(8)
        if len(kop) < 8:
            return
        grootte = struct.unpack(">I", kop[:4])[0]
        atype = kop[4:8]
        kop_len = 8
        if grootte == 1:  # 64-bit grootte
            ext = f.read(8)
            if len(ext) < 8:
                return
            grootte = struct.unpack(">Q", ext)[0]
            kop_len = 16
        elif grootte == 0:  # loopt tot einde
            grootte = end - pos
        if grootte < kop_len:
            return
        yield atype, pos + kop_len, grootte - kop_len
        pos += grootte


def lees_video_datum(pad: Path) -> datetime | None:
    """Leest de creation_time uit de mvhd-atoom van een MP4/MOV-bestand."""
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
            if versie == 1:
                secs = struct.unpack(">Q", data[4:12])[0]
            else:
                secs = struct.unpack(">I", data[4:8])[0]
            if not secs:
                return None
            dt = QT_EPOCH + timedelta(seconds=secs)
            # UTC -> lokale tijd, daarna naive (consistent met EXIF/sidecar)
            return dt.astimezone().replace(tzinfo=None)
    except Exception:
        return None


def epoch_uit_naam(naam: str) -> datetime | None:
    """
    Herkent een Unix-tijdstempel als bestandsnaam (veel bij Google/WhatsApp):
      1406881750449.jpg   -> milliseconden -> 2014-08-01
      1406881750.jpg      -> seconden
    Alleen een leidend 10- of 13-cijferig getal, met plausibel jaartal.
    """
    stam = Path(naam).stem
    m = re.match(r"^(\d{13}|\d{10})(?!\d)", stam)
    if not m:
        return None
    cijfers = m.group(1)
    secs = int(cijfers) / 1000 if len(cijfers) == 13 else int(cijfers)
    try:
        dt = datetime.fromtimestamp(secs)
    except (OSError, ValueError, OverflowError):
        return None
    if 2000 <= dt.year <= datetime.now().year + 1:
        return dt
    return None


def datum_uit_naam(naam: str) -> datetime | None:
    """
    Haalt een datum uit de bestandsnaam. Herkent o.a.:
      20120103_211213      IMG_20120103_211213     PXL_20120103_211213xxx
      2012-01-03 21.12.13  Screenshot_2012-01-03-21-12-13
      20120103   2012-01-03   IMG-20120103-WA0001  (datum-only -> 00:00:00)
    """
    # Eerst datum+tijd, daarna datum-only.
    dt_pat = re.compile(
        r"(?<!\d)(\d{4})[-_.]?(\d{2})[-_.]?(\d{2})[ _T-]+(\d{2})[-_.:]?(\d{2})[-_.:]?(\d{2})(?:\d{1,3})?(?!\d)")
    d_pat = re.compile(r"(?<!\d)(\d{4})[-_.]?(\d{2})[-_.]?(\d{2})(?!\d)")

    for m in dt_pat.finditer(naam):
        j, mnd, dag, uur, minu, sec = (int(x) for x in m.groups())
        if 1990 <= j <= 2100:
            try:
                return datetime(j, mnd, dag, uur, minu, sec)
            except ValueError:
                pass
    for m in d_pat.finditer(naam):
        j, mnd, dag = (int(x) for x in m.groups())
        if 1990 <= j <= 2100:
            try:
                return datetime(j, mnd, dag)
            except ValueError:
                pass
    return None


def map_jaar_maand(rel_parts) -> tuple[int | None, int | None]:
    """
    Zoekt een jaar (en evt. maand) in de mapnamen. Herkent ook mappen die met
    een jaar BEGINNEN, zoals Takeout's '2006-20161001T113239Z'. Als de map na
    het jaar een maand is (\\2006\\01\\), wordt die meegenomen.
    Neemt de diepste (aan het bestand dichtste) jaar-map.
    """
    jaar = maand = None
    for i, deel in enumerate(rel_parts):
        # Een los jaartal ergens in de mapnaam: '2006', '2006-2016...', 'Foto2006'.
        # (?<!\d)...(?!\d) voorkomt dat we in een lange cijferreeks happen.
        m = re.search(r"(?<!\d)(\d{4})(?!\d)", deel)
        if not m:
            continue
        j = int(m.group(1))
        if not (1990 <= j <= 2100):
            continue
        mnd = None
        if i + 1 < len(rel_parts):
            mm = re.fullmatch(r"(\d{1,2})", rel_parts[i + 1])
            if mm and 1 <= int(mm.group(1)) <= 12:
                mnd = int(mm.group(1))
        jaar, maand = j, mnd  # diepste match wint
    return jaar, maand


def _mapdatum(jaar: int, maand: int | None) -> datetime:
    return datetime(jaar, maand or 1, 1)


def aanmaaktijd(pad: Path) -> datetime | None:
    """Aanmaaktijd ('Gemaakt'). Op Windows de creation time; anders st_ctime."""
    try:
        st = pad.stat()
        ts = getattr(st, "st_birthtime", None)  # macOS/BSD
        if ts is None:
            ts = st.st_ctime  # Windows: aanmaaktijd
        return datetime.fromtimestamp(ts)
    except Exception:
        return None


def bepaal_datum(pad: Path, gebruik_mtime: bool,
                 gebruik_sidecar: bool = True,
                 gebruik_naam: bool = True,
                 maphint_jaar: int | None = None,
                 maphint_maand: int | None = None) -> tuple[datetime | None, str]:
    """
    Datum bepalen in volgorde:
      EXIF/video -> JSON-sidecar -> epoch/naam -> jaarmap vs. gewijzigd-datum.

    Bij een botsing tussen jaarmap en gewijzigd-datum (mtime) wint de VROEGSTE:
    een foto kan niet bewerkt/gescand/geimporteerd zijn voor hij gemaakt is, dus
    de oudste aanwijzing ligt het dichtst bij de opnamedatum. Dat lost zowel
    'oude foto in te nieuwe map' als het 2026-importprobleem in een keer op.
    """
    if pad.suffix.lower() in VIDEO_EXTS:
        datum = lees_video_datum(pad)
        if datum:
            return datum, "video"
    else:
        datum = lees_exif_datum(pad)
        if datum:
            return datum, "exif"

    if gebruik_sidecar:
        datum = lees_sidecar_datum(pad)
        if datum:
            return datum, "sidecar"

    if gebruik_naam:
        # Epoch-tijdstempel in de naam is precies -> vertrouw hem boven het mapjaar.
        datum = epoch_uit_naam(pad.name)
        if datum:
            return datum, "epoch"
        # Los datumpatroon: alleen vertrouwen als het jaar met de map klopt.
        datum = datum_uit_naam(pad.name)
        if datum and (maphint_jaar is None or datum.year == maphint_jaar):
            return datum, "naam"

    mtime = datetime.fromtimestamp(pad.stat().st_mtime) if gebruik_mtime else None

    # Jaarmap en mtime tegen elkaar afwegen: de vroegste wint.
    if maphint_jaar is not None and mtime is not None:
        if maphint_jaar < mtime.year:
            bron = "mapmaand" if maphint_maand else "mapjaar"
            return _mapdatum(maphint_jaar, maphint_maand), bron
        return mtime, "mtime"  # mtime even oud of ouder -> gebruik de precisie

    if maphint_jaar is not None:
        bron = "mapmaand" if maphint_maand else "mapjaar"
        return _mapdatum(maphint_jaar, maphint_maand), bron

    if mtime is not None:
        # Geen jaarmap als ijkpunt: mtime is de beste gok. Markeer onzeker als
        # hij in het importvenster valt (gewijzigd ~ gemaakt, geen oude datum).
        aanmaak = aanmaaktijd(pad) or datetime.now()
        historisch = (mtime.year < aanmaak.year) or (mtime < aanmaak - timedelta(days=180))
        return (mtime, "mtime") if historisch else (mtime, "mtime?")

    return None, "geen"


def bestand_hash(pad: Path, blok: int = 1 << 20) -> str:
    """SHA-256 van een bestand, voor duplicaatdetectie."""
    h = hashlib.sha256()
    with open(pad, "rb") as f:
        for stuk in iter(lambda: f.read(blok), b""):
            h.update(stuk)
    return h.hexdigest()


def vrij_pad(map_: Path, naam: str, gepland: dict) -> Path:
    """Eerste vrije pad in map_ (op schijf en niet gepland deze run), met _1, _2 ..."""
    stam, ext = Path(naam).stem, Path(naam).suffix
    kandidaat = map_ / naam
    n = 0
    while str(kandidaat) in gepland or kandidaat.exists():
        n += 1
        kandidaat = map_ / f"{stam}_{n}{ext}"
    return kandidaat


def plan_bestemming(basis_pad: Path, bron: Path,
                    gepland: dict) -> tuple[Path | None, bool]:
    """
    Bepaalt het doelpad in het archief.

    Geeft (doel_pad, is_duplicaat):
      - is_duplicaat=True: er ligt (op schijf of gepland deze run) al een
        bestand met identieke inhoud -> hoort naar de dubbel-map.
      - anders: een vrij pad; bij naambotsing met ANDER bestand komt er
        _1, _2, ... achter.

    gepland: {doel_pad_str: bron_pad dat daar terechtkomt}. Zo werkt de
    detectie ook in dry-run, waarin nog niets echt verplaatst is.
    """
    bron_h = None
    kandidaat = basis_pad
    n = 0
    while True:
        sleutel = str(kandidaat)
        incumbent = gepland.get(sleutel)
        op_schijf = kandidaat.exists()
        if incumbent is None and not op_schijf:
            return kandidaat, False  # vrij

        if bron_h is None:
            bron_h = bestand_hash(bron)
        # Kies een pad dat echt bestaat om de inhoud mee te vergelijken:
        # na een echte move staat het bestand op de doellocatie, in dry-run
        # nog op de oorspronkelijke bronlocatie van de eerdere foto.
        vergelijk = kandidaat if op_schijf else incumbent
        try:
            bestaande_h = bestand_hash(vergelijk) if vergelijk else None
        except OSError:
            bestaande_h = None

        if bestaande_h == bron_h:
            return None, True  # echte duplicaat
        n += 1
        kandidaat = basis_pad.with_name(f"{basis_pad.stem}_{n}{basis_pad.suffix}")


def vind_bronmappen(patroon: str) -> list[Path]:
    """
    Zet een bronopgave om in een lijst mappen. Ondersteunt jokertekens in het
    laatste deel van het pad, bijv:
        C:\\Data\\Foto*      -> alle mappen die met 'Foto' beginnen
        C:\\Takeout\\20??    -> 2006, 2012, ...
    Zonder joker gewoon de map zelf. Windows expandeert niet zelf, dus het
    patroon komt hier ongewijzigd binnen.
    """
    p = Path(patroon)
    if not any(teken in p.name for teken in "*?["):
        return [p] if p.is_dir() else []
    ouder = p.parent if str(p.parent) else Path(".")
    return sorted(k for k in ouder.glob(p.name) if k.is_dir())


def verzamel_fotos(bronnen: list[Path], doel: Path,
                   recursief: bool) -> list[tuple[Path, Path]]:
    """
    Verzamelt fotobestanden uit een of meer bronmappen.
    Geeft paren (bestandspad, bronmap) terug; de bronmap is nodig om het
    relatieve pad (en dus het jaar/maand uit de mapnamen) te bepalen.
    """
    doel_res = doel.resolve()
    gevonden: list[tuple[Path, Path]] = []
    gezien: set[str] = set()
    for bron in bronnen:
        it = bron.rglob("*") if recursief else bron.glob("*")
        for pad in it:
            if not pad.is_file():
                continue
            if pad.suffix.lower() not in MEDIA_EXTS:
                continue
            # Sla verborgen mappen over (bijv. .dtrash, .thumbnails)
            rel = pad.relative_to(bron)
            if any(deel.startswith(".") for deel in rel.parts[:-1]):
                continue
            # Sla bestanden over die al binnen de doelmap liggen
            opgelost = pad.resolve()
            if doel_res in opgelost.parents or opgelost == doel_res:
                continue
            sleutel = str(opgelost)
            if sleutel in gezien:      # overlappende bronmappen
                continue
            gezien.add(sleutel)
            gevonden.append((pad, bron))
    return sorted(gevonden, key=lambda t: str(t[0]))


def main() -> int:
    p = argparse.ArgumentParser(
        description="Sorteert foto's op opnamedatum naar een mappenstructuur per jaar.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("bron", nargs="+",
                   help="Bronmap(pen) met foto's. Jokertekens toegestaan, bijv. "
                        "Foto* of C:\\Takeout\\20??  (meerdere mappen mag ook)")
    p.add_argument("doel", type=Path, help="Doelmap voor het archief")
    p.add_argument("--uitvoeren", action="store_true",
                   help="Voer de actie echt uit (zonder deze vlag: dry-run)")
    p.add_argument("--kopieren", action="store_true",
                   help="Kopieer i.p.v. verplaatsen")
    p.add_argument("--per-maand", action="store_true",
                   help="Deel in per jaar/maand (JJJJ/MM) i.p.v. alleen jaar")
    p.add_argument("--geen-recursie", action="store_true",
                   help="Verwerk alleen de bronmap zelf, niet de submappen")
    p.add_argument("--geen-sidecar", action="store_true",
                   help="Negeer Google Takeout JSON-sidecars (photoTakenTime)")
    p.add_argument("--geen-filenaam", action="store_true",
                   help="Lees geen datum uit de bestandsnaam (bijv. 20120103_211213)")
    p.add_argument("--geen-mapjaar", action="store_true",
                   help="Gebruik de jaarmap (\\2012\\) niet als ijkpunt/terugval")
    p.add_argument("--geen-camera", action="store_true",
                   help="Zet datumloze foto's NIET in oud\\<cameramerk>\\ (dan overslaan)")
    p.add_argument("--klein-kb", type=float, default=10,
                   help="Verplaats bestanden kleiner dan dit (KB) naar map 'klein'. "
                        "0 = uit. Standaard: 10")
    p.add_argument("--stil", action="store_true",
                   help="Geen regel per bestand; alleen een voortgangsbalk (sneller)")
    p.add_argument("--toon", default="mtime,mtime?",
                   help="In --stil: welke bronnen toch tonen (komma-gescheiden). "
                        "Bijv. 'mtime,mtime?,mapjaar,camera,overslaan'. Standaard: mtime,mtime?")
    p.add_argument("--geen-mtime-fallback", action="store_true",
                   help="Sla foto's zonder EXIF/sidecar/naam-datum over i.p.v. bestandsdatum te gebruiken")
    args = p.parse_args()

    bronmappen: list[Path] = []
    for patroon in args.bron:
        treffers = vind_bronmappen(patroon)
        if not treffers:
            print(f"Geen bestaande map gevonden voor: {patroon}", file=sys.stderr)
        bronmappen.extend(treffers)
    # dubbele opgaven eruit, volgorde behouden
    uniek, gezien_map = [], set()
    for b in bronmappen:
        s = str(b.resolve())
        if s not in gezien_map:
            gezien_map.add(s)
            uniek.append(b)
    bronmappen = uniek
    if not bronmappen:
        print("Geen bronmappen om te verwerken.", file=sys.stderr)
        return 1
    if len(bronmappen) > 1 or any(t in args.bron[0] for t in "*?["):
        print(f"Bronmappen ({len(bronmappen)}):")
        for b in bronmappen:
            print(f"  {b}")
        print()

    if not HEIC_OK:
        print("Let op: HEIC/HEIF wordt overgeslagen voor EXIF "
              "(python3 -m pip install pillow-heif).")
        print(f"       Reden: {HEIC_REDEN}\n")

    droog = not args.uitvoeren
    actie = "KOPIEREN" if args.kopieren else "VERPLAATSEN"
    modus = "DRY-RUN (niets wordt gewijzigd)" if droog else f"UITVOEREN - {actie}"
    print(f"== {modus} ==\n")

    fotos = verzamel_fotos(bronmappen, args.doel, recursief=not args.geen_recursie)
    if not fotos:
        print("Geen foto's gevonden.")
        return 0

    stat = {"verwerkt": 0, "exif": 0, "video": 0, "sidecar": 0, "epoch": 0,
            "naam": 0, "mapjaar": 0, "mapmaand": 0, "mtime": 0, "mtime?": 0,
            "camera": 0, "klein": 0, "overgeslagen": 0, "duplicaat": 0}
    gepland: dict = {}  # doel_pad_str -> bron_pad (voor dedup, ook in dry-run)

    def verplaats(bron: Path, doel: Path):
        """Voert de daadwerkelijke actie uit (of niets in dry-run)."""
        if droog:
            return
        doel.parent.mkdir(parents=True, exist_ok=True)
        if args.kopieren:
            shutil.copy2(bron, doel)
        else:
            shutil.move(str(bron), str(doel))

    totaal = len(fotos)
    stap = max(1, totaal // 200)  # ~200 verversingen, houdt de console snel
    toon_set = {s.strip() for s in args.toon.split(",") if s.strip()}
    klein_drempel = int(args.klein_kb * 1024)  # bytes; 0 = uit
    _laatste_lengte = [0]  # onthoudt breedte voortgangsregel om te wissen

    def toon_voortgang(i: int):
        pct = i * 100 // totaal if totaal else 100
        klaar = stat["verwerkt"] + stat["duplicaat"] + stat["camera"]
        regel = (f"{i}/{totaal} ({pct}%)  ingedeeld:{klaar} "
                 f"dubbel:{stat['duplicaat']} camera:{stat['camera']} "
                 f"klein:{stat['klein']} overgeslagen:{stat['overgeslagen']}")
        _laatste_lengte[0] = len(regel)
        print(f"\r{regel}   ", end="", flush=True)

    def toon_regel(tekst: str):
        """Permanente regel; wist eerst de voortgangsbalk in stil-modus."""
        if args.stil:
            print("\r" + " " * (_laatste_lengte[0] + 4) + "\r" + tekst)
        else:
            print(tekst)

    def zichtbaar(cat: str) -> bool:
        return (not args.stil) or (cat in toon_set)

    for i, (bron_pad, basis_map) in enumerate(fotos, 1):
        pijl = "kopie ->" if args.kopieren else "->"

        # Piepkleine bestanden (thumbnails/icoontjes) apart zetten -> map 'klein'.
        if klein_drempel and bron_pad.stat().st_size < klein_drempel:
            kleinmap = args.doel / "klein"
            doel_pad = vrij_pad(kleinmap, bron_pad.name, gepland)
            gepland[str(doel_pad)] = bron_pad
            if zichtbaar("klein"):
                toon_regel(f"[klein] {bron_pad}  {pijl}  klein/{doel_pad.name}")
            stat["klein"] += 1
            verplaats(bron_pad, doel_pad)
            if args.stil and (i % stap == 0 or i == totaal):
                toon_voortgang(i)
            continue

        hint_jaar = hint_maand = None
        if not args.geen_mapjaar:
            rel = bron_pad.relative_to(basis_map)
            # Naam van de bronmap zelf meenemen: bij een joker als 20?? is
            # die map juist het jaar (C:\Takeout\2006).
            delen = (basis_map.name,) + rel.parts[:-1]
            hint_jaar, hint_maand = map_jaar_maand(delen)
        datum, herkomst = bepaal_datum(
            bron_pad,
            gebruik_mtime=not args.geen_mtime_fallback,
            gebruik_sidecar=not args.geen_sidecar,
            gebruik_naam=not args.geen_filenaam,
            maphint_jaar=hint_jaar,
            maphint_maand=hint_maand,
        )

        if datum is None:
            # Laatste redmiddel: cameramerk uit EXIF -> oud\<merk>\ met originele naam.
            camera = None if args.geen_camera else lees_camera(bron_pad)
            if camera:
                oudmap = args.doel / "oud" / camera
                doel_pad = vrij_pad(oudmap, bron_pad.name, gepland)
                gepland[str(doel_pad)] = bron_pad
                if zichtbaar("camera"):
                    toon_regel(f"[camera] {bron_pad}  {pijl}  oud/{camera}/{doel_pad.name}")
                stat["camera"] += 1
                verplaats(bron_pad, doel_pad)
            else:
                if zichtbaar("overslaan"):
                    toon_regel(f"[overslaan] geen datum: {bron_pad}")
                stat["overgeslagen"] += 1
            if args.stil and (i % stap == 0 or i == totaal):
                toon_voortgang(i)
            continue

        submap = (f"{datum:%Y}" if not args.per_maand else f"{datum:%Y}/{datum:%m}")
        nieuwe_naam = f"{datum:%Y%m%d_%H%M%S}{bron_pad.suffix.lower()}"
        doelmap = args.doel / submap
        doel_pad, is_dubbel = plan_bestemming(doelmap / nieuwe_naam, bron_pad, gepland)

        if is_dubbel:
            dubbelmap = args.doel / "dubbel"
            doel_pad = vrij_pad(dubbelmap, nieuwe_naam, gepland)
            gepland[str(doel_pad)] = bron_pad
            if zichtbaar("dubbel"):
                toon_regel(f"[dubbel] {bron_pad}  {pijl}  dubbel/{doel_pad.name}")
            stat["duplicaat"] += 1
            verplaats(bron_pad, doel_pad)
            if args.stil and (i % stap == 0 or i == totaal):
                toon_voortgang(i)
            continue

        gepland[str(doel_pad)] = bron_pad
        if zichtbaar(herkomst):
            merk = "" if herkomst == "exif" else f"  ({herkomst})"
            toon = (doel_pad.relative_to(args.doel.parent)
                    if args.doel.parent in doel_pad.parents else doel_pad)
            toon_regel(f"{bron_pad}  {pijl}  {toon}{merk}")

        stat["verwerkt"] += 1
        stat[herkomst] = stat.get(herkomst, 0) + 1
        verplaats(bron_pad, doel_pad)

        if args.stil and (i % stap == 0 or i == totaal):
            toon_voortgang(i)

    if args.stil:
        print()  # voortgangsregel afsluiten met een nieuwe regel

    print(f"\n== Samenvatting ==")
    print(f"Verwerkt:      {stat['verwerkt']}  "
          f"(EXIF: {stat['exif']}, video: {stat['video']}, sidecar: {stat['sidecar']}, "
          f"epoch: {stat['epoch']}, naam: {stat['naam']}, gewijzigd: {stat['mtime']}, "
          f"mapjaar: {stat['mapjaar']}, mapmaand: {stat['mapmaand']}, onzeker: {stat['mtime?']})")
    print(f"Duplicaten:    {stat['duplicaat']}  (verplaatst naar map 'dubbel')")
    print(f"Op cameramerk: {stat['camera']}  (verplaatst naar map 'oud\\<merk>')")
    print(f"Klein (<{args.klein_kb:g}KB): {stat['klein']}  (verplaatst naar map 'klein')")
    print(f"Overgeslagen:  {stat['overgeslagen']}  (blijven in de bronmap staan)")
    if stat["mapjaar"] or stat["mapmaand"]:
        print(f"\nLet op: {stat['mapjaar'] + stat['mapmaand']} bestanden kregen alleen "
              "jaar/maand (uit de mapnaam) met tijd 00:00:00 - een preciezere datum was er niet.")
    if stat["mtime?"]:
        print(f"\nLet op: {stat['mtime?']} foto's leunen op een ONZEKERE bestandsdatum "
              "(gewijzigd-datum in het importvenster, geen mapjaar als ijkpunt).")
    if droog:
        print("\nDit was een dry-run. Voeg --uitvoeren toe om het echt te doen.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
