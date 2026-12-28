#!/usr/bin/env python3
"""
dts_cue_naar_flac.py - DTS 5.1-cd's (DTS in .wav, vaak één bestand + .cue) omzetten
naar losse, getagde FLAC 5.1-nummers die Jellyfin/Kodi gewoon tonen.

Waarom: een DTS-wav heeft geen tags; Jellyfin leest geen .cue, dus zo'n album
verschijnt als één naamloos 'nummer' zonder artiest. Het decoderen van DTS naar
FLAC (24-bit) voegt geen verlies toe; de Pi 4/Denon krijgt 5.1 als PCM.

Gebruik:
    python3 dts_cue_naar_flac.py BRONMAP --artiest "R.E.M." --album "Automatic For The People" --jaar 1992
    (--dry-run om alleen te tonen)

Uitvoer: Muziek/Artiest/Album (Jaar) [DTS 5.1]/[D-]NN - Titel.flac, albumtag
"Album [DTS 5.1]" zodat het niet samenvalt met de stereoversie. Gewone
(PCM-)wav's worden ook FLAC, dan zonder het [DTS 5.1]-achtervoegsel.
media_import.py gebruikt zet_om() voor wav's in nieuwe muziekdownloads. De bronmap
gaat daarna naar /media/HDD/Muziek_origineel_dts/ (buiten de bibliotheek).
"""

import argparse
import glob
import os
import re
import shutil
import subprocess
import sys

OMZET_EXT = (".wav", ".dts")  # DTS-cd's komen ook als .dts (RIFF/WAV met DTS, of kale DTS-stroom)

MUZIEK = "/media/HDD/Muziek"
ORIGINEEL = "/media/HDD/Muziek_origineel_dts"


def schoon(naam):
    naam = naam.replace(":", "꞉")
    naam = re.sub(r'[<>"/\\|?*]', "", naam)
    return re.sub(r"\s+", " ", naam).strip(" ")


def cue_tijd(t):
    m, s, f = (int(x) for x in t.split(":"))
    return m * 60 + s + f / 75


def lees_cue(pad):
    """[(bestand, titel, performer, start_s)] in volgorde."""
    tekst = open(pad, encoding="utf-8", errors="replace").read()
    map_ = os.path.dirname(pad)
    sporen, bestand, huidig = [], None, None
    for regel in tekst.splitlines():
        r = regel.strip()
        m = re.match(r'FILE\s+"?(.+?)"?\s+\w+$', r)
        if m:
            bestand = os.path.join(map_, m.group(1))
            continue
        if r.startswith("TRACK"):
            huidig = {"bestand": bestand, "titel": None, "performer": None, "start": None}
            sporen.append(huidig)
            continue
        if huidig is None:
            continue
        m = re.match(r'TITLE\s+"?(.*?)"?$', r)
        if m:
            huidig["titel"] = m.group(1)
        m = re.match(r'PERFORMER\s+"?(.*?)"?$', r)
        if m:
            huidig["performer"] = m.group(1)
        m = re.match(r"INDEX\s+01\s+(\d+:\d+:\d+)", r)
        if m:
            huidig["start"] = cue_tijd(m.group(1))
    return sporen


def duur(bestand):
    uit = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", bestand],
                         capture_output=True, text=True).stdout.strip()
    return float(uit) if uit else None


def codec(bestand):
    return subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                           "stream=codec_name", "-of", "csv=p=0", bestand],
                          capture_output=True, text=True).stdout.strip()


def flac_cmd(bron, start, lengte, doelpad, tags):
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-y"]
    if start:
        cmd += ["-ss", f"{start:.4f}"]
    cmd += ["-i", bron]
    if lengte is not None:
        cmd += ["-t", f"{lengte:.4f}"]
    cmd += ["-map", "0:a:0", "-c:a", "flac"]
    if codec(bron) == "dts":
        cmd += ["-sample_fmt", "s32", "-bits_per_raw_sample", "24"]
    cmd += ["-map_metadata", "-1"]
    for k, v in tags.items():
        if v:
            cmd += ["-metadata", f"{k}={v}"]
    return cmd + [doelpad]


def is_dts_map(map_):
    return any(codec(w) == "dts" for w in wav_bestanden(map_)[:3])


def wav_bestanden(map_):
    return sorted(os.path.join(w, b) for w, _, bs in os.walk(map_) for b in bs if b.lower().endswith(OMZET_EXT))


def zet_om(bron, doel, artiest, album_tag, jaar, dry_run=False, log=print):
    """Alle .wav in bron (DTS of PCM) als getagde FLAC in doel.

    Met .cue: knippen op de cue-tijden (meerdere cue's = meerdere discs).
    Zonder .cue: elk wav-bestand wordt één nummer; titel/nummer uit de
    bestandsnaam ('01 - Titel.wav', '01 Titel.wav').
    Geeft (gemaakt, overgeslagen, gebruikte_bronbestanden).
    """
    cues = sorted(glob.glob(os.path.join(glob.escape(bron), "**", "*.cue"), recursive=True))
    werk = []  # (bestand, start, lengte, naam, tags)
    meer_discs = len(cues) > 1
    for disc, cue in enumerate(cues, 1):
        sporen = [s for s in lees_cue(cue) if s["bestand"] and s["bestand"].lower().endswith(OMZET_EXT)]
        for i, s in enumerate(sporen):
            volgende = sporen[i + 1] if i + 1 < len(sporen) else None
            eind = volgende["start"] if volgende and volgende["bestand"] == s["bestand"] else None
            titel = s["titel"] or f"Track {i + 1}"
            naam = (f"{disc}-" if meer_discs else "") + f"{i + 1:02d} - {schoon(titel)}.flac"
            performer = s["performer"]
            if not performer or re.sub(r"[^a-z0-9]", "", performer.lower()) == re.sub(r"[^a-z0-9]", "", artiest.lower()):
                performer = artiest  # 'REM' vs 'R.E.M.': anders koppelt Kodi de nummers aan geen artiest
            tags = {"TITLE": titel, "ARTIST": performer, "ALBUMARTIST": artiest,
                    "ALBUM": album_tag, "DATE": jaar, "TRACKNUMBER": str(i + 1), "TRACKTOTAL": str(len(sporen))}
            if meer_discs:
                tags.update(DISCNUMBER=str(disc), DISCTOTAL=str(len(cues)))
            werk.append((s["bestand"], s["start"], None if eind is None else eind - (s["start"] or 0), naam, tags))
    via_cue = {w[0] for w in werk}
    losse = [w for w in wav_bestanden(bron) if w not in via_cue]
    for i, w in enumerate(losse, 1):
        stam = os.path.splitext(os.path.basename(w))[0]
        # '01 - Titel', '01 Titel', 'Artiest - 01 - Titel'
        m = re.match(r"\s*(\d{1,3})[\s.\-_]*(.*)$", stam) or re.match(r".*?\s-\s*(\d{1,3})\s*[-.]\s*(.+)$", stam)
        nr, titel = (int(m.group(1)), m.group(2).strip() or stam) if m else (i, stam)
        tags = {"TITLE": titel, "ARTIST": artiest, "ALBUMARTIST": artiest, "ALBUM": album_tag,
                "DATE": jaar, "TRACKNUMBER": str(nr)}
        werk.append((w, None, None, f"{nr:02d} - {schoon(titel)}.flac", tags))

    gemaakt, overgeslagen, gebruikt, mislukt = 0, [], set(), set()
    for bestand, start, lengte, naam, tags in werk:
        if not os.path.exists(bestand) or codec(bestand) not in ("dts",) and not codec(bestand).startswith("pcm"):
            overgeslagen.append(f"{naam} (bron ontbreekt of onleesbaar)")
            mislukt.add(bestand)
            continue
        doelpad = os.path.join(doel, naam)
        if os.path.exists(doelpad):
            overgeslagen.append(f"{naam} (bestaat al)")
            continue
        log(f"    wav -> {naam}")
        if not dry_run:
            os.makedirs(doel, exist_ok=True)
            r = subprocess.run(flac_cmd(bestand, start, lengte, doelpad, tags), capture_output=True, text=True)
            if r.returncode != 0:
                overgeslagen.append(f"{naam} (ffmpeg: {r.stderr.strip()[:100]})")
                if os.path.exists(doelpad):
                    os.remove(doelpad)
                mislukt.add(bestand)
                continue
        gemaakt += 1
        gebruikt.add(bestand)
    # Alleen bronnen waarvan elk nummer gelukt is, gelden als 'gebruikt' (mogen weg)
    return gemaakt, overgeslagen, gebruikt - mislukt


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("bron")
    ap.add_argument("--artiest", required=True)
    ap.add_argument("--album", required=True)
    ap.add_argument("--jaar", required=True)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    bron = a.bron.rstrip("/")
    dts = is_dts_map(bron)
    achter = " [DTS 5.1]" if dts else ""
    doel = os.path.join(MUZIEK, schoon(a.artiest), schoon(f"{a.album} ({a.jaar}){achter}"))
    if os.path.exists(doel):
        sys.exit("bestaat al: " + doel)
    print(f"{bron} -> {doel}")
    gemaakt, overgeslagen, _ = zet_om(bron, doel, a.artiest, a.album + achter, a.jaar, a.dry_run)
    print(f"{gemaakt} nummers")
    # hoes
    plaatjes = sorted(glob.glob(os.path.join(glob.escape(bron), "*.jpg")) + glob.glob(os.path.join(glob.escape(bron), "*.png")),
                      key=lambda p: (not re.search(r"front|cover|folder", p, re.I), -os.path.getsize(p)))
    if plaatjes and not a.dry_run and gemaakt:
        shutil.copy2(plaatjes[0], os.path.join(doel, "cover" + os.path.splitext(plaatjes[0])[1].lower()))
    if overgeslagen:
        print("OVERGESLAGEN:", "; ".join(overgeslagen))
    if not a.dry_run and gemaakt:
        os.makedirs(ORIGINEEL, exist_ok=True)
        shutil.move(bron, os.path.join(ORIGINEEL, os.path.basename(bron)))
        print("origineel ->", os.path.join(ORIGINEEL, os.path.basename(bron)))


if __name__ == "__main__":
    main()
