"""Koppel een Google Photos Takeout aan foto's die al in Immich staan.

Er wordt niets geüpload. Het script herkent Takeout-bestanden aan hun
inhoud (SHA-1) en, als dat niet lukt, aan het opnamemoment. Daarna zet
het via de Immich-API albums, people-tags, favorieten, GPS en
beschrijvingen op de bestaande assets.

Stappen (alles is hervatbaar, resultaten staan in een SQLite-cache):
    scan-takeout      zips lezen en hashen (zonder uitpakken)
    scan-bibliotheek  bestanden van de externe bibliotheek hashen
    rapport           koppelen en een rapport schrijven (alleen lezen)
    koppel            wijzigingen via de API doorvoeren (proef tenzij --echt)
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath

BASIS = Path(__file__).resolve().parent
CACHE = BASIS / "cache.sqlite"
RAPPORT_DIR = BASIS / "rapport"
API_KEY_FILE = BASIS / "api_key"

TAKEOUT_DIR = Path("/media/HDD/Google Takeout 20260716")
SERVER = "http://localhost:2283"
IMMICH_USER = "Stephan Janbroers"
# Pad zoals Immich het ziet -> pad op de Pi
PAD_CONTAINER = "/mnt/media/fotos/"
PAD_HOST = "/mnt/data/fotos/"

JAAR_MAP = re.compile(r"^(Foto_s van|Photos from) \d{4}$")
DUPLICAAT_NR = re.compile(r"\((\d+)\)\.json$")
BEWERKT = re.compile(r"-(bewerkt|edited|EFFECTS|ANIMATION|COLLAGE)$", re.IGNORECASE)
# Tekst die camera's/printers zelf in het beschrijvingsveld zetten
CAMERA_TEKST = re.compile(
    r"^(canon .*|olympus digital camera|sony dsc|epson iprint|\d+|.)$", re.IGNORECASE
)
VIDEO_EXT = {
    ".mp4", ".mov", ".m4v", ".3gp", ".avi", ".mkv", ".mts", ".m2ts", ".wmv",
    ".mpg", ".mpeg", ".webm",
}
MEDIA_EXT = VIDEO_EXT | {
    ".jpg", ".jpeg", ".png", ".gif", ".heic", ".heif", ".webp", ".bmp",
    ".tif", ".tiff", ".dng", ".cr2", ".nef", ".arw", ".raw", ".avif",
}
# Volgorde waarin uurverschillen geprobeerd worden bij koppelen op tijd
UUR_OFFSETS = [0, 1, -1, 2, -2] + [h for n in range(3, 15) for h in (n, -n)]


def log(msg: str) -> None:
    print(msg, flush=True)


# --------------------------------------------------------------------- cache


def open_cache() -> sqlite3.Connection:
    db = sqlite3.connect(CACHE, timeout=600)
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS zip_klaar (zip TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS t_media (
            zip TEXT, pad TEXT, grootte INTEGER, sha1 TEXT,
            PRIMARY KEY (zip, pad));
        CREATE TABLE IF NOT EXISTS t_json (pad TEXT PRIMARY KEY, data TEXT);
        CREATE TABLE IF NOT EXISTS bib_hash (
            pad TEXT PRIMARY KEY, grootte INTEGER, mtime REAL, sha1 TEXT);
        """
    )
    return db


# ------------------------------------------------------------- scan-takeout


def scan_zip(zip_pad: str) -> tuple[str, list[tuple[str, int, str]], list[tuple[str, str]]]:
    """Hash alle media in één zip en verzamel de JSON-bestanden."""
    media: list[tuple[str, int, str]] = []
    jsons: list[tuple[str, str]] = []
    with zipfile.ZipFile(zip_pad) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            naam = info.filename
            ext = PurePosixPath(naam).suffix.lower()
            if ext == ".json":
                with zf.open(info) as fh:
                    jsons.append((naam, fh.read().decode("utf-8", "replace")))
            elif ext in MEDIA_EXT:
                h = hashlib.sha1()
                with zf.open(info) as fh:
                    while chunk := fh.read(1 << 20):
                        h.update(chunk)
                media.append((naam, info.file_size, h.hexdigest()))
    return zip_pad, media, jsons


def cmd_scan_takeout(args: argparse.Namespace) -> None:
    db = open_cache()
    klaar = {r[0] for r in db.execute("SELECT zip FROM zip_klaar")}
    zips = sorted(str(p) for p in Path(args.takeout).glob("takeout-*.zip"))
    todo = [z for z in zips if Path(z).name not in klaar]
    log(f"{len(zips)} zips, {len(todo)} nog te scannen")
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(scan_zip, z) for z in todo]
        for n, fut in enumerate(as_completed(futures), 1):
            try:
                zip_pad, media, jsons = fut.result()
            except (OSError, zipfile.BadZipFile) as exc:
                print(f"FOUT bij zip: {exc}", file=sys.stderr)
                continue
            naam = Path(zip_pad).name
            db.executemany(
                "INSERT OR REPLACE INTO t_media VALUES (?,?,?,?)",
                [(naam, p, g, s) for p, g, s in media],
            )
            db.executemany("INSERT OR REPLACE INTO t_json VALUES (?,?)", jsons)
            db.execute("INSERT OR REPLACE INTO zip_klaar VALUES (?)", (naam,))
            db.commit()
            log(f"[{n}/{len(todo)}] {naam}: {len(media)} media, {len(jsons)} json")


# ------------------------------------------------------------------ immich db


def psql(sql: str) -> list[list[str]]:
    """Alleen-lezen query op de Immich-database, resultaat als CSV-rijen."""
    cmd = [
        "docker", "exec", "-i", "immich_db", "psql", "-U", "postgres",
        "-d", "immich", "-v", "ON_ERROR_STOP=1", "-c",
        f"COPY ({sql}) TO STDOUT WITH CSV",
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    except subprocess.CalledProcessError as exc:
        print(f"FOUT in database-query: {exc.stderr}", file=sys.stderr)
        raise
    return list(csv.reader(res.stdout.splitlines()))


@dataclass
class Asset:
    id: str
    type: str
    pad: str
    algoritme: str
    checksum: str
    datum: datetime | None
    favoriet: bool
    heeft_gps: bool
    beschrijving: str


def laad_assets(user: str) -> list[Asset]:
    rows = psql(
        f"""
        SELECT a.id, a.type, a."originalPath", a."checksumAlgorithm",
               encode(a.checksum, 'hex'),
               extract(epoch from e."dateTimeOriginal")::bigint,
               a."isFavorite", e.latitude IS NOT NULL,
               coalesce(e.description, '')
        FROM asset a
        JOIN "user" u ON u.id = a."ownerId"
        LEFT JOIN asset_exif e ON e."assetId" = a.id
        WHERE u.name = '{user}' AND a."deletedAt" IS NULL
        """
    )
    return [
        Asset(
            id=r[0], type=r[1], pad=r[2], algoritme=r[3], checksum=r[4],
            datum=datetime.fromtimestamp(int(r[5])) if r[5] else None,
            favoriet=r[6] == "t", heeft_gps=r[7] == "t", beschrijving=r[8],
        )
        for r in rows
    ]


# --------------------------------------------------------- scan-bibliotheek


def hash_bestand(pad: str) -> tuple[str, int, float, str | None]:
    try:
        st = os.stat(pad)
        h = hashlib.sha1()
        with open(pad, "rb") as fh:
            while chunk := fh.read(1 << 20):
                h.update(chunk)
        return pad, st.st_size, st.st_mtime, h.hexdigest()
    except OSError as exc:
        print(f"FOUT bij {pad}: {exc}", file=sys.stderr)
        return pad, 0, 0.0, None


def host_pad(container_pad: str) -> str:
    if container_pad.startswith(PAD_CONTAINER):
        return PAD_HOST + container_pad[len(PAD_CONTAINER):]
    return container_pad


def cmd_scan_bibliotheek(args: argparse.Namespace) -> None:
    db = open_cache()
    bekend = {
        r[0]: (r[1], r[2]) for r in db.execute("SELECT pad, grootte, mtime FROM bib_hash")
    }
    todo = []
    for a in laad_assets(args.user):
        if a.algoritme == "sha1":
            continue  # Immich heeft hier al de echte inhoud-hash
        pad = host_pad(a.pad)
        try:
            st = os.stat(pad)
        except OSError:
            continue
        if bekend.get(pad) != (st.st_size, st.st_mtime):
            todo.append(pad)
    log(f"{len(todo)} bibliotheekbestanden te hashen")
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for n, (pad, grootte, mtime, sha1) in enumerate(pool.map(hash_bestand, todo), 1):
            if sha1:
                db.execute(
                    "INSERT OR REPLACE INTO bib_hash VALUES (?,?,?,?)",
                    (pad, grootte, mtime, sha1),
                )
            if n % 1000 == 0:
                db.commit()
                log(f"  {n}/{len(todo)}")
    db.commit()
    log("klaar")


# ----------------------------------------------------------------- koppelen


@dataclass
class TakeoutItem:
    sha1: str
    paden: list[str] = field(default_factory=list)
    albums: set[str] = field(default_factory=set)
    meta: dict | None = None


def album_titels(db: sqlite3.Connection) -> dict[str, str]:
    """Map met albummap -> albumtitel (uit metadata.json)."""
    titels = {}
    for pad, data in db.execute("SELECT pad, data FROM t_json"):
        p = PurePosixPath(pad)
        if p.name != "metadata.json":
            continue
        try:
            titel = json.loads(data).get("title") or p.parent.name
        except json.JSONDecodeError:
            titel = p.parent.name
        titels[str(p.parent)] = titel.strip()
    return titels


def koppel_json_aan_media(
    db: sqlite3.Connection, media_paden: set[str]
) -> dict[str, dict]:
    """Zoek bij elk mediabestand de bijbehorende supplemental-metadata JSON."""
    per_map: dict[str, set[str]] = defaultdict(set)
    for pad in media_paden:
        p = PurePosixPath(pad)
        per_map[str(p.parent)].add(p.name)

    resultaat: dict[str, dict] = {}
    for pad, data in db.execute("SELECT pad, data FROM t_json"):
        p = PurePosixPath(pad)
        if p.name == "metadata.json":
            continue
        try:
            meta = json.loads(data)
        except json.JSONDecodeError:
            continue
        titel = meta.get("title")
        if not isinstance(titel, str) or "photoTakenTime" not in meta:
            continue
        namen = per_map.get(str(p.parent), set())
        stam, ext = os.path.splitext(titel)
        kandidaten = []
        if m := DUPLICAAT_NR.search(p.name):
            kandidaten.append(f"{stam}({m.group(1)}){ext}")
        kandidaten.append(titel)
        gevonden = next((k for k in kandidaten if k in namen), None)
        if gevonden is None:
            # Google kort lange namen in; zoek op het begin van de naam
            prefix = p.name.split(".supplemental")[0].split(".json")[0]
            opties = [n for n in namen if n.startswith(os.path.splitext(prefix)[0][:30])
                      and titel.startswith(os.path.splitext(n)[0][:30])]
            if len(opties) == 1:
                gevonden = opties[0]
        if gevonden:
            resultaat[f"{p.parent}/{gevonden}"] = meta

    # Bewerkte versies (-bewerkt, -edited) gebruiken de JSON van het origineel
    for pad in media_paden:
        if pad in resultaat:
            continue
        p = PurePosixPath(pad)
        stam = BEWERKT.sub("", p.stem)
        if stam != p.stem:
            orig = f"{p.parent}/{stam}{p.suffix}"
            if orig in resultaat:
                resultaat[pad] = resultaat[orig]
    return resultaat


def takeout_items(db: sqlite3.Connection) -> dict[str, TakeoutItem]:
    titels = album_titels(db)
    rows = db.execute("SELECT pad, sha1 FROM t_media").fetchall()
    metas = koppel_json_aan_media(db, {r[0] for r in rows})
    items: dict[str, TakeoutItem] = {}
    for pad, sha1 in rows:
        item = items.setdefault(sha1, TakeoutItem(sha1))
        item.paden.append(pad)
        map_ = str(PurePosixPath(pad).parent)
        if map_ in titels and not JAAR_MAP.match(PurePosixPath(map_).name):
            item.albums.add(titels[map_])
        if item.meta is None and pad in metas:
            item.meta = metas[pad]
    return items


def is_video(pad: str) -> bool:
    return PurePosixPath(pad).suffix.lower() in VIDEO_EXT


@dataclass
class Koppeling:
    item: TakeoutItem
    asset: Asset
    methode: str  # "inhoud" of "tijd+Nu"


def koppel(db: sqlite3.Connection, user: str, op_tijd: bool) -> tuple[list[Koppeling], list[TakeoutItem]]:
    assets = laad_assets(user)
    bib = {r[0]: r[1] for r in db.execute("SELECT pad, sha1 FROM bib_hash")}
    op_hash: dict[str, Asset] = {}
    op_datum: dict[tuple[str, int], list[Asset]] = defaultdict(list)
    for a in assets:
        sha1 = a.checksum if a.algoritme == "sha1" else bib.get(host_pad(a.pad))
        if sha1:
            op_hash.setdefault(sha1, a)
        if a.datum:
            op_datum[(a.type, int(a.datum.timestamp()))].append(a)

    koppelingen: list[Koppeling] = []
    niet_gevonden: list[TakeoutItem] = []
    gebruikt: set[str] = set()
    items = takeout_items(db)
    rest = []
    for item in items.values():
        a = op_hash.get(item.sha1)
        if a:
            koppelingen.append(Koppeling(item, a, "inhoud"))
            gebruikt.add(a.id)
        else:
            rest.append(item)

    for item in rest:
        gekoppeld = False
        if op_tijd and item.meta:
            try:
                ts = int(item.meta["photoTakenTime"]["timestamp"])
            except (KeyError, TypeError, ValueError):
                ts = 0
            soort = "VIDEO" if is_video(item.paden[0]) else "IMAGE"
            for uur in UUR_OFFSETS if ts else []:
                kandidaten = [
                    a for a in op_datum.get((soort, ts + uur * 3600), [])
                    if a.id not in gebruikt
                ]
                if len(kandidaten) == 1:
                    koppelingen.append(Koppeling(item, kandidaten[0], f"tijd{uur:+d}u"))
                    gebruikt.add(kandidaten[0].id)
                    gekoppeld = True
                    break
                if len(kandidaten) > 1:
                    break  # dubbelzinnig, liever niet gokken
        if not gekoppeld:
            niet_gevonden.append(item)
    return koppelingen, niet_gevonden


# ---------------------------------------------------------- wijzigingen


@dataclass
class Plan:
    albums: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    tags: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    favoriet: set[str] = field(default_factory=set)
    gps: dict[str, tuple[float, float]] = field(default_factory=dict)
    beschrijving: dict[str, str] = field(default_factory=dict)


def maak_plan(koppelingen: list[Koppeling]) -> Plan:
    plan = Plan()
    for k in koppelingen:
        a, meta = k.asset, k.item.meta or {}
        for album in k.item.albums:
            plan.albums[album].add(a.id)
        for persoon in meta.get("people", []) or []:
            naam = (persoon.get("name") or "").strip()
            if naam:
                plan.tags[f"people/{naam}"].add(a.id)
        if meta.get("favorited") and not a.favoriet:
            plan.favoriet.add(a.id)
        geo = meta.get("geoData") or {}
        lat, lon = geo.get("latitude", 0.0), geo.get("longitude", 0.0)
        if not a.heeft_gps and (lat or lon):
            plan.gps[a.id] = (lat, lon)
        tekst = (meta.get("description") or "").strip()
        if tekst and not CAMERA_TEKST.match(tekst) and not a.beschrijving:
            plan.beschrijving[a.id] = tekst
    return plan


def cmd_rapport(args: argparse.Namespace) -> None:
    db = open_cache()
    koppelingen, niet_gevonden = koppel(db, args.user, not args.geen_tijd)
    plan = maak_plan(koppelingen)
    RAPPORT_DIR.mkdir(exist_ok=True)

    methodes: dict[str, int] = defaultdict(int)
    for k in koppelingen:
        methodes["inhoud" if k.methode == "inhoud" else "tijd"] += 1
    totaal = len(koppelingen) + len(niet_gevonden)
    log(f"\nTakeout: {totaal} unieke bestanden")
    log(f"  gekoppeld op inhoud : {methodes['inhoud']}")
    log(f"  gekoppeld op tijd   : {methodes['tijd']}")
    log(f"  niet in Immich      : {len(niet_gevonden)}")
    log(f"\nAlbums ({len(plan.albums)}):")
    for naam, ids in sorted(plan.albums.items(), key=lambda x: -len(x[1])):
        log(f"  {len(ids):5d}  {naam}")
    log(f"\nPeople-tags ({len(plan.tags)}):")
    for naam, ids in sorted(plan.tags.items(), key=lambda x: -len(x[1]))[:25]:
        log(f"  {len(ids):5d}  {naam}")
    log(f"\nFavorieten erbij   : {len(plan.favoriet)}")
    log(f"GPS aanvullen      : {len(plan.gps)}")
    log(f"Beschrijving erbij : {len(plan.beschrijving)}")

    with open(RAPPORT_DIR / "gekoppeld.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["methode", "takeout_pad", "immich_pad", "albums"])
        for k in koppelingen:
            w.writerow([k.methode, k.item.paden[0], k.asset.pad, "; ".join(sorted(k.item.albums))])
    with open(RAPPORT_DIR / "niet_in_immich.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["takeout_pad", "albums", "genomen_op"])
        for item in niet_gevonden:
            ts = ((item.meta or {}).get("photoTakenTime") or {}).get("formatted", "")
            w.writerow([item.paden[0], "; ".join(sorted(item.albums)), ts])
    log(f"\nDetails: {RAPPORT_DIR}/gekoppeld.csv en niet_in_immich.csv")


# ----------------------------------------------------------------- api


class Immich:
    def __init__(self, server: str, key: str, echt: bool) -> None:
        self.server = server.rstrip("/")
        self.key = key
        self.echt = echt

    def call(self, methode: str, pad: str, body: object | None = None) -> object:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            f"{self.server}/api{pad}", data=data, method=methode,
            headers={"x-api-key": self.key, "Content-Type": "application/json",
                     "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                tekst = resp.read()
        except urllib.error.HTTPError as exc:
            fout = exc.read().decode("utf-8", "replace")
            raise RuntimeError(f"{methode} {pad}: HTTP {exc.code} {fout}") from exc
        return json.loads(tekst) if tekst else None

    def schrijf(self, methode: str, pad: str, body: object) -> object:
        if not self.echt:
            return None
        return self.call(methode, pad, body)


def blokken(ids: list[str], n: int = 500) -> list[list[str]]:
    return [ids[i:i + n] for i in range(0, len(ids), n)]


def cmd_koppel(args: argparse.Namespace) -> None:
    key = os.environ.get("IMMICH_API_KEY") or API_KEY_FILE.read_text().strip()
    api = Immich(args.server, key, args.echt)
    ik = api.call("GET", "/users/me")
    if ik["name"] != args.user:
        sys.exit(f"API-sleutel hoort bij '{ik['name']}', niet bij '{args.user}'")
    log(f"Ingelogd als {ik['name']} ({'ECHT' if args.echt else 'PROEF, er verandert niets'})")

    db = open_cache()
    koppelingen, _ = koppel(db, args.user, not args.geen_tijd)
    plan = maak_plan(koppelingen)
    fouten = 0

    bestaande = {
        al["albumName"]: al["id"]
        for al in api.call("GET", "/albums")
        if al.get("ownerId") == ik["id"]
    }
    for naam, ids in sorted(plan.albums.items()):
        try:
            album_id = bestaande.get(naam)
            if album_id is None:
                res = api.schrijf("POST", "/albums", {"albumName": naam})
                album_id = res["id"] if res else None
            for blok in blokken(sorted(ids)):
                if album_id:
                    api.schrijf("PUT", f"/albums/{album_id}/assets", {"ids": blok})
            log(f"album  {naam}: {len(ids)} foto's {'(nieuw)' if naam not in bestaande else ''}")
        except RuntimeError as exc:
            fouten += 1
            print(f"FOUT album {naam}: {exc}", file=sys.stderr)

    if plan.tags:
        try:
            tags = api.schrijf("PUT", "/tags", {"tags": sorted(plan.tags)}) or []
            tag_ids = {t["value"]: t["id"] for t in tags}
            for naam, ids in sorted(plan.tags.items()):
                for blok in blokken(sorted(ids)):
                    if naam in tag_ids:
                        api.schrijf("PUT", "/tags/assets",
                                    {"tagIds": [tag_ids[naam]], "assetIds": blok})
                log(f"tag    {naam}: {len(ids)} foto's")
        except RuntimeError as exc:
            fouten += 1
            print(f"FOUT tags: {exc}", file=sys.stderr)

    try:
        for blok in blokken(sorted(plan.favoriet)):
            api.schrijf("PUT", "/assets", {"ids": blok, "isFavorite": True})
        log(f"favoriet: {len(plan.favoriet)}")
    except RuntimeError as exc:
        fouten += 1
        print(f"FOUT favorieten: {exc}", file=sys.stderr)

    if not args.zonder_gps:
        for n, (asset_id, (lat, lon)) in enumerate(plan.gps.items(), 1):
            try:
                api.schrijf("PUT", f"/assets/{asset_id}", {"latitude": lat, "longitude": lon})
            except RuntimeError as exc:
                fouten += 1
                print(f"FOUT gps {asset_id}: {exc}", file=sys.stderr)
            if n % 500 == 0:
                log(f"  gps {n}/{len(plan.gps)}")
        log(f"gps: {len(plan.gps)}")

    if not args.zonder_beschrijving:
        for asset_id, tekst in plan.beschrijving.items():
            try:
                api.schrijf("PUT", f"/assets/{asset_id}", {"description": tekst})
            except RuntimeError as exc:
                fouten += 1
                print(f"FOUT beschrijving {asset_id}: {exc}", file=sys.stderr)
        log(f"beschrijving: {len(plan.beschrijving)}")

    log(f"\nKlaar, {fouten} fouten.")


# ----------------------------------------------------------------- main


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--user", default=IMMICH_USER, help="naam van de Immich-gebruiker")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("scan-takeout")
    p.add_argument("--takeout", default=str(TAKEOUT_DIR))
    p.add_argument("--workers", type=int, default=2)
    p.set_defaults(func=cmd_scan_takeout)

    p = sub.add_parser("scan-bibliotheek")
    p.add_argument("--workers", type=int, default=2)
    p.set_defaults(func=cmd_scan_bibliotheek)

    for naam, func in (("rapport", cmd_rapport), ("koppel", cmd_koppel)):
        p = sub.add_parser(naam)
        p.add_argument("--geen-tijd", action="store_true",
                       help="alleen koppelen op inhoud, niet op opnamemoment")
        p.set_defaults(func=func)
    p.add_argument("--server", default=SERVER)
    p.add_argument("--echt", action="store_true", help="wijzigingen echt doorvoeren")
    p.add_argument("--zonder-gps", action="store_true")
    p.add_argument("--zonder-beschrijving", action="store_true")

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
