#!/usr/bin/env python3
"""
jellyfin_labels.py - films en series waar de Pi 4 (Kodi) beter klinkt dan de
Samsung-app, als collectie en tag in Jellyfin.

- "Beter op de Pi 4" (tag Pi4): een lossless- of Atmos-spoor dat de tv niet zelf
  kan afspelen (TrueHD, DTS-HD MA, DTS:X, FLAC/PCM). De Pi 4 stuurt het origineel
  naar de Denon; de Samsung krijgt een omgezette AAC- of het AC-3-spoor.
- "DTS" (tag DTS): geen spoor dat de tv zelf afspeelt, alleen gewone DTS. De
  Samsung krijgt dan AAC 5.1 (640 kbps): iets minder, maar wel surround.

Per film (map in Films) of serie (map in Series) telt het beste bestand: één
aflevering met lossless maakt de hele serie "Pi4". ffprobe-uitkomsten worden per
bestand onthouden (pad + grootte + wijzigtijd), zodat een nachtelijke run alleen
nieuwe bestanden bekijkt. De collecties en tags worden daarna gelijkgetrokken
met die indeling: toevoegen wat erbij hoort, weghalen wat er niet (meer) bij hoort.
Wat Jellyfin nog niet kent (net geïmporteerd), komt de volgende run mee.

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
LABELS = {  # categorie -> (collectienaam, tag); volgorde = rangorde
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
    if "dts" in codecs and not codecs & TV_GELUID:
        return "dts"
    return None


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


def indeling(cache: dict, probe=audiosporen) -> dict:
    """{titelmap: categorie} voor titels met een label. Werkt de cache bij."""
    per_titel, gezien = {}, set()
    for top, pad in videos():
        gezien.add(pad)
        try:
            st = os.stat(pad)
        except OSError:
            continue
        sleutel = [st.st_size, int(st.st_mtime)]
        oud = cache.get(pad)
        if oud and oud[:2] == sleutel:
            cat = oud[2]
        else:
            cat = categorie(probe(pad))
            cache[pad] = sleutel + [cat]
        per_titel.setdefault(top, set()).add(cat)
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
                          "&Fields=Path,Tags&CollapseBoxSetItems=false")["Items"]
        uit = {}
        for i in items:
            p = i.get("Path") or ""
            top = p if i["Type"] == "Series" else os.path.dirname(p)
            uit.setdefault(top, i)
        return uit

    def collectie(self, naam, maken=True):
        for c in self._req("/Items?Recursive=true&IncludeItemTypes=BoxSet")["Items"]:
            if c["Name"] == naam:
                return c["Id"]
        if not maken:
            return None
        return self._req("/Collections?" + urllib.parse.urlencode({"Name": naam}), data=b"")["Id"]

    def leden(self, cid, uid):
        return {i["Id"] for i in self._req(f"/Users/{uid}/Items?ParentId={cid}")["Items"]}

    def leden_wijzigen(self, cid, ids, erbij):
        if ids:
            self._req(f"/Collections/{cid}/Items?Ids={','.join(sorted(ids))}", data=b"",
                      method="POST" if erbij else "DELETE")

    def tags_zetten(self, item_id, uid, tags):
        vol = self._req(f"/Users/{uid}/Items/{item_id}")
        vol["Tags"] = tags
        self._req(f"/Items/{item_id}", data=json.dumps(vol).encode())


def gelijktrekken(jf, doel: dict, dry_run=False, log=print) -> list:
    """Collecties en tags gelijk aan doel ({titelmap: categorie}). Geeft de
    namen van nieuw gelabelde titels terug (voor de melding)."""
    uid = jf.gebruiker()
    titels = jf.titels()
    nieuw = []
    for cat, (naam, tag) in LABELS.items():
        hoort = {titels[t]["Id"]: titels[t]["Name"] for t, c in doel.items() if c == cat and t in titels}
        cid = jf.collectie(naam, maken=not dry_run and bool(hoort))
        nu = jf.leden(cid, uid) if cid else set()
        erbij, eraf = set(hoort) - nu, nu - set(hoort)
        for i in sorted(erbij):
            log(f"  {naam}: + {hoort[i]}")
            nieuw.append(f"{hoort[i]} ({tag})")
        for i in sorted(eraf):
            log(f"  {naam}: - {i}")
        if not dry_run and cid:
            jf.leden_wijzigen(cid, erbij, True)
            jf.leden_wijzigen(cid, eraf, False)
        # Tags: alleen deze tag van dit script, andere tags blijven staan
        for top, item in titels.items():
            tags = item.get("Tags") or []
            moet = item["Id"] in hoort
            if moet != (tag in tags):
                nieuwe_tags = tags + [tag] if moet else [t for t in tags if t != tag]
                if not dry_run:
                    jf.tags_zetten(item["Id"], uid, nieuwe_tags)
                item["Tags"] = nieuwe_tags
    return nieuw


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
    doel = indeling(cache)
    if not dry_run:
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cache, f)
        os.replace(tmp, STATE_FILE)
    return gelijktrekken(Jellyfin(sleutel), doel, dry_run, log)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    nieuw = bijwerken(a.dry_run)
    print(f"{len(nieuw)} titel(s) nieuw gelabeld")
