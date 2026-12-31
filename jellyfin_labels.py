#!/usr/bin/env python3
"""
jellyfin_labels.py - films en series waar de Pi 4 (Kodi) beter klinkt dan de
Samsung-app, als afspeellijst en tag in Jellyfin.

- "Beter op de Pi 4" (tag Pi4): een lossless- of Atmos-spoor dat de tv niet zelf
  kan afspelen (TrueHD, DTS-HD MA, DTS:X, FLAC/PCM). De Pi 4 stuurt het origineel
  naar de Denon; de Samsung krijgt een omgezette AAC- of het AC-3-spoor.
- "DTS" (tag DTS): een gewoon DTS-spoor. Ook als er daarnaast een spoor is dat
  de tv zelf afspeelt (AC-3, AAC): het gaat om de beste kwaliteit, en die geeft
  de Pi 4 met DTS naar de Denon. Alleen een E-AC-3 Atmos-spoor (tv) gaat voor.

Per film (map in Films) of serie (map in Series) telt het beste bestand: één
aflevering met lossless maakt de hele serie "Pi4". ffprobe-uitkomsten worden per
bestand onthouden (pad + grootte + wijzigtijd), zodat een nachtelijke run alleen
nieuwe bestanden bekijkt. De afspeellijsten en tags worden daarna gelijkgetrokken
met die indeling: toevoegen wat erbij hoort, weghalen wat er niet (meer) bij hoort.
Wat Jellyfin nog niet kent (net geïmporteerd), komt de volgende run mee.

Afspeellijsten en geen collecties: met "films groeperen in collecties" (aan in
de Samsung-app) verdwijnt een film in een collectie uit de filmlijst, en een
collectie krijgt het jaar van de oudste film. Een afspeellijst verbergt niets.
Bij een serie zet Jellyfin alle afleveringen in de lijst.

Titels met een Atmos-spoor krijgen het genre "Atmos" (genreveld op slot), ook
als de tv het zelf kan (E-AC-3 Atmos): zo vind je ze via Genres in de app.

Engelse genrenamen worden naar het Nederlands vertaald (GENRE_NL), zodat elk
genre maar één keer in de lijst staat.

Daarnaast: collecties compleet houden. Jellyfin koppelt een film aan een collectie
via het bestandspad; na een hernoeming valt hij er stil uit (zo misten op
30-12-2026 12 Bond-films). Per collectie bepaalt het script de TMDB-reeks waar de
meeste leden bij horen, en voegt films uit die reeks toe die ontbreken. Er wordt
nooit iets uit een collectie gehaald.

Gebruik:
    python3 jellyfin_labels.py              # bijwerken
    python3 jellyfin_labels.py --dry-run    # alleen tonen
"""
import argparse
import json
import os
import subprocess
import sys
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fix_audio import LOSSLESS, is_atmos, is_commentaar  # noqa: E402

FFPROBE = next((p for p in ("/usr/lib/jellyfin-ffmpeg/ffprobe", "/usr/bin/ffprobe")
                if os.path.exists(p)), "ffprobe")
JELLYFIN_URL = "http://127.0.0.1:8096"
JELLYFIN_KEY_FILE = "/home/pi/scripts/jellyfin_api_key"
STATE_FILE = "/home/pi/.jellyfin_labels_state.json"
BIBLIOTHEEK = ("/media/HDD/Films", "/media/HDD/Series")
VIDEO_EXT = (".mkv", ".mp4", ".avi", ".m4v", ".mov", ".wmv", ".ts", ".m2ts", ".mpg")
EXTRA_MAPPEN = {"extras", "featurettes", "behind the scenes", "deleted scenes", "trailers"}

# Wat de Samsung-app zelf afspeelt (mp3: alleen in oude avi's, speelt ook direct)
TV_GELUID = {"eac3", "ac3", "aac", "mp3"}
LABELS = {  # categorie -> (naam afspeellijst, tag); volgorde = rangorde
    "pi4": ("Beter op de Pi 4", "Pi4"),
    "dts": ("DTS", "DTS"),
}


def categorie(sporen) -> str | None:
    """'pi4', 'dts' of None voor één bestand, uit de ffprobe-audiosporen."""
    sporen = [s for s in sporen or [] if not is_commentaar(s)]
    codecs = {(s.get("codec_name") or "").lower() for s in sporen}
    for s in sporen:
        codec = (s.get("codec_name") or "").lower()
        profiel = (s.get("profile") or "").lower()
        if codec in TV_GELUID:
            continue  # wat de tv zelf kan (ook E-AC-3 Atmos) telt hier niet
        if (codec in LOSSLESS or codec.startswith("pcm_") or is_atmos(s)
                or (codec == "dts" and "ma" in profiel)):
            return "pi4"
    if "dts" in codecs and not any(is_atmos(s) for s in sporen):
        return "dts"
    return None


GENRE_ATMOS = "Atmos"

# Engelse genres (opgehaald toen Jellyfin nog op Engels stond) -> de Nederlandse
# namen die TMDB zelf gebruikt. Alleen de genres: een volledige metadata-
# vernieuwing zou ook titels vertalen ("The Lion King" -> "De Leeuwenkoning").
GENRE_NL = {
    "Action": "Actie", "Adventure": "Avontuur", "Animation": "Animatie",
    "Comedy": "Komedie", "Crime": "Misdaad", "Documentary": "Documentaire",
    "Family": "Familie", "Fantasy": "Fantasie", "History": "Historisch",
    "Music": "Muziek", "Mystery": "Mysterie", "Romance": "Romantiek",
    "Science Fiction": "Sciencefiction", "War": "Oorlog", "TV Movie": "TV Film",
    # Seriegenres "Action & Adventure", "Sci-Fi & Fantasy" en "War & Politics"
    # heten bij TMDB ook in het Nederlands zo: niet vertalen.
}


def genres_nl(genres) -> list:
    """Genres vertaald naar het Nederlands, zonder dubbele, volgorde behouden."""
    uit = []
    for g in genres or []:
        g = GENRE_NL.get(g, g)
        if g not in uit:
            uit.append(g)
    return uit


def heeft_atmos(sporen) -> bool:
    """Een Atmos-spoor (E-AC-3 JOC, TrueHD Atmos of DTS:X), geen commentaar."""
    return any(is_atmos(s) and not is_commentaar(s) for s in sporen or [])


def beste(categorieen) -> str | None:
    """Hoogste categorie van een film/serie (pi4 > dts > None)."""
    for c in LABELS:
        if c in categorieen:
            return c
    return None


def audiosporen(pad):
    """Audiosporen van een bestand; None als het onleesbaar is of geen beeld heeft
    (een kapot bestand leest ffprobe soms als "alleen een DTS-spoor")."""
    try:
        r = subprocess.run([FFPROBE, "-v", "quiet", "-print_format", "json", "-show_streams", pad],
                           capture_output=True, text=True, timeout=120)
        sporen = json.loads(r.stdout).get("streams", []) if r.returncode == 0 else []
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    beeld = [s for s in sporen if s.get("codec_type") == "video"
             and not (s.get("disposition") or {}).get("attached_pic")]
    return [s for s in sporen if s.get("codec_type") == "audio"] if beeld else None


def videos():
    """(titelmap, bestand) voor alle video's in de bibliotheek."""
    for root in BIBLIOTHEEK:
        if not os.path.isdir(root):
            continue
        for titel in sorted(os.listdir(root)):
            top = os.path.join(root, titel)
            if not os.path.isdir(top):
                continue
            for d, ds, fs in os.walk(top):
                if os.path.exists(os.path.join(d, ".ignore")):
                    ds[:] = []
                    continue
                ds[:] = [x for x in ds if x.lower() not in EXTRA_MAPPEN]
                for f in fs:
                    if f.lower().endswith(VIDEO_EXT):
                        yield top, os.path.join(d, f)


def indeling(cache: dict, probe=audiosporen, atmos: set | None = None) -> dict:
    """{titelmap: categorie} voor titels met een label. Werkt de cache bij.
    Titelmappen met een Atmos-spoor komen in `atmos` (als die is meegegeven)."""
    per_titel, gezien = {}, set()
    for top, pad in videos():
        gezien.add(pad)
        try:
            st = os.stat(pad)
        except OSError:
            continue
        sleutel = [st.st_size, int(st.st_mtime)]
        oud = cache.get(pad)
        if oud and oud[:2] == sleutel and len(oud) >= 4:
            cat, met_atmos = oud[2], oud[3]
        else:
            sporen = probe(pad)
            cat, met_atmos = categorie(sporen), heeft_atmos(sporen)
            cache[pad] = sleutel + [cat, met_atmos]
        per_titel.setdefault(top, set()).add(cat)
        if met_atmos and atmos is not None:
            atmos.add(top)
    for pad in set(cache) - gezien:
        cache.pop(pad)
    return {top: c for top, cs in per_titel.items() if (c := beste(cs))}


class Jellyfin:
    def __init__(self, sleutel, url=JELLYFIN_URL):
        self.url, self.h = url, {"Authorization": f'MediaBrowser Token="{sleutel}"',
                                 "Content-Type": "application/json"}

    def _req(self, pad, data=None, method=None):
        r = urllib.request.Request(self.url + pad, headers=self.h, data=data,
                                   method=method or ("POST" if data is not None else "GET"))
        with urllib.request.urlopen(r, timeout=60) as f:
            t = f.read()
            return json.loads(t) if t else None

    def gebruiker(self):
        return self._req("/Users")[0]["Id"]

    def titels(self):
        """{titelmap: item} voor films en series."""
        items = self._req("/Items?Recursive=true&IncludeItemTypes=Movie,Series"
                          "&Fields=Path,Tags,Genres&CollapseBoxSetItems=false")["Items"]
        uit = {}
        for i in items:
            p = i.get("Path") or ""
            top = p if i["Type"] == "Series" else os.path.dirname(p)
            uit.setdefault(top, i)
        return uit

    def afspeellijst(self, naam, uid, maken=True):
        for p in self._req(f"/Users/{uid}/Items?Recursive=true&IncludeItemTypes=Playlist")["Items"]:
            if p["Name"] == naam:
                return p["Id"]
        if not maken:
            return None
        return self._req("/Playlists", data=json.dumps(
            {"Name": naam, "UserId": uid, "MediaType": "Video", "Ids": []}).encode())["Id"]

    def leden(self, pid, uid):
        """{film- of serie-id: [regel-id's in de lijst]} (afleveringen tellen bij hun serie)."""
        uit = {}
        for i in self._req(f"/Playlists/{pid}/Items?UserId={uid}")["Items"]:
            uit.setdefault(i.get("SeriesId") or i["Id"], []).append(i["PlaylistItemId"])
        return uit

    def toevoegen(self, pid, uid, ids):
        if ids:
            self._req(f"/Playlists/{pid}/Items?Ids={','.join(sorted(ids))}&UserId={uid}", data=b"")

    def weghalen(self, pid, regels):
        if regels:
            self._req(f"/Playlists/{pid}/Items?EntryIds={','.join(regels)}", method="DELETE")

    def collecties(self, uid):
        """[(id, naam, {lid-id: TMDB-reeks})] van alle collecties."""
        uit = []
        for b in self._req(f"/Users/{uid}/Items?Recursive=true&IncludeItemTypes=BoxSet")["Items"]:
            leden = self._req(f"/Users/{uid}/Items?ParentId={b['Id']}&Fields=ProviderIds")["Items"]
            uit.append((b["Id"], b["Name"].strip(),
                        {l["Id"]: (l.get("ProviderIds") or {}).get("TmdbCollection") for l in leden}))
        return uit

    def films_per_reeks(self):
        """{TMDB-reeks: {film-id: naam}}."""
        uit = {}
        for f in self._req("/Items?Recursive=true&IncludeItemTypes=Movie&Fields=ProviderIds"
                           "&CollapseBoxSetItems=false")["Items"]:
            c = (f.get("ProviderIds") or {}).get("TmdbCollection")
            if c:
                uit.setdefault(c, {})[f["Id"]] = f["Name"]
        return uit

    def collectie_aanvullen(self, cid, ids):
        if ids:
            self._req(f"/Collections/{cid}/Items?Ids={','.join(sorted(ids))}", data=b"")

    def item_bijwerken(self, item_id, uid, tags, naam, sorteernaam, genres):
        """Tags, titel en genres zetten. Met een label gaat het naamveld op slot (en
        met Atmos het genreveld), zodat een metadata-vernieuwing het niet weghaalt."""
        vol = self._req(f"/Users/{uid}/Items/{item_id}")
        # Een met de hand vastgezette naam (zonder label-achtervoegsel) blijft op slot
        handmatig = ("Name" in (vol.get("LockedFields") or [])
                     and TITEL_SCHEIDING not in vol.get("Name", ""))
        vol["Tags"] = tags
        vol["Name"] = naam
        vol["ForcedSortName"] = sorteernaam
        vol["Genres"] = genres
        slot = [v for v in vol.get("LockedFields") or [] if v not in ("Name", "Genres")]
        vol["LockedFields"] = (slot + (["Name"] if naam != sorteernaam or handmatig else [])
                               + (["Genres"] if GENRE_ATMOS in genres else []))
        self._req(f"/Items/{item_id}", data=json.dumps(vol).encode())


TITEL_SCHEIDING = " · "


def kale_titel(naam: str) -> str:
    """Titel zonder " · Pi4" / " · DTS" van dit script."""
    for _, tag in LABELS.values():
        if naam.endswith(TITEL_SCHEIDING + tag):
            return naam[: -len(TITEL_SCHEIDING + tag)]
    return naam


def gewenst(item: dict, tag: str | None) -> tuple:
    """(tags, titel) zoals ze moeten zijn: andere tags blijven, titel krijgt het label."""
    eigen = {t for _, t in LABELS.values()}
    tags = [t for t in item.get("Tags") or [] if t not in eigen] + ([tag] if tag else [])
    kaal = kale_titel(item["Name"])
    return tags, kaal + (TITEL_SCHEIDING + tag if tag else "")


def gelijktrekken(jf, doel: dict, dry_run=False, log=print, atmos=frozenset()) -> list:
    """Afspeellijsten en tags gelijk aan doel ({titelmap: categorie}). Geeft de
    namen van nieuw gelabelde titels terug (voor de melding)."""
    uid = jf.gebruiker()
    titels = jf.titels()
    nieuw = []
    for cat, (naam, tag) in LABELS.items():
        hoort = {titels[t]["Id"]: kale_titel(titels[t]["Name"]) for t, c in doel.items() if c == cat and t in titels}
        pid = jf.afspeellijst(naam, uid, maken=not dry_run and bool(hoort))
        nu = jf.leden(pid, uid) if pid else {}
        erbij, eraf = set(hoort) - set(nu), set(nu) - set(hoort)
        for i in sorted(erbij):
            log(f"  {naam}: + {hoort[i]}")
            nieuw.append(f"{hoort[i]} ({tag})")
        for i in sorted(eraf):
            log(f"  {naam}: - {i}")
        if not dry_run and pid:
            jf.toevoegen(pid, uid, erbij)
            jf.weghalen(pid, [r for i in eraf for r in nu[i]])
    # Tags en titel per film/serie: " · Pi4" of " · DTS" achter de naam
    tag_van = {titels[t]["Id"]: LABELS[c][1] for t, c in doel.items() if t in titels}
    atmos_ids = {titels[t]["Id"] for t in atmos if t in titels}
    for item in titels.values():
        tags, naam = gewenst(item, tag_van.get(item["Id"]))
        oude_genres = item.get("Genres") or []
        genres = ([g for g in genres_nl(oude_genres) if g != GENRE_ATMOS]
                  + ([GENRE_ATMOS] if item["Id"] in atmos_ids else []))
        if tags != (item.get("Tags") or []) or naam != item["Name"] or genres != oude_genres:
            if naam != item["Name"]:
                log(f"  titel: {item['Name']} -> {naam}")
            if genres_nl(oude_genres) != oude_genres:
                log(f"  genres NL: {kale_titel(naam)}")
            if (GENRE_ATMOS in genres) != (GENRE_ATMOS in oude_genres):
                log(f"  genre Atmos: {'+' if GENRE_ATMOS in genres else '-'} {kale_titel(naam)}")
            if not dry_run:
                jf.item_bijwerken(item["Id"], uid, tags, naam, kale_titel(naam), genres)
            item["Tags"], item["Name"], item["Genres"] = tags, naam, genres
    return nieuw


def collecties_aanvullen(jf, dry_run=False, log=print) -> list:
    """Ontbrekende films van de eigen TMDB-reeks aan elke collectie toevoegen.
    Geeft "Collectie: film" terug voor de melding."""
    uid = jf.gebruiker()
    per_reeks = jf.films_per_reeks()
    gemeld = []
    for cid, naam, leden in jf.collecties(uid):
        reeksen = [r for r in leden.values() if r]
        if not reeksen:
            continue
        reeks = max(set(reeksen), key=reeksen.count)
        if reeksen.count(reeks) < 2:
            continue  # geen duidelijke reeks (bijv. één losse film)
        mist = {i: n for i, n in per_reeks.get(reeks, {}).items() if i not in leden}
        for i, n in sorted(mist.items(), key=lambda x: x[1]):
            log(f"  collectie {naam}: + {n}")
            gemeld.append(f"{naam}: {n}")
        if mist and not dry_run:
            jf.collectie_aanvullen(cid, set(mist))
    return gemeld


def bijwerken(dry_run=False, log=print) -> list:
    """Hele run: indeling bepalen (met cache) en Jellyfin gelijktrekken."""
    try:
        with open(JELLYFIN_KEY_FILE, encoding="utf-8") as f:
            sleutel = f.read().strip()
    except OSError:
        log("Pi 4-labels: geen Jellyfin-sleutel, overgeslagen")
        return []
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            cache = json.load(f)
    except (OSError, ValueError):
        cache = {}
    atmos = set()
    doel = indeling(cache, atmos=atmos)
    if not dry_run:
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cache, f)
        os.replace(tmp, STATE_FILE)
    jf = Jellyfin(sleutel)
    return gelijktrekken(jf, doel, dry_run, log, atmos) + collecties_aanvullen(jf, dry_run, log)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    nieuw = bijwerken(a.dry_run)
    print(f"{len(nieuw)} titel(s) nieuw gelabeld")
