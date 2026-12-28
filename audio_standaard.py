#!/usr/bin/env python3
"""
audio_standaard.py - zet het standaard-audiospoor goed, zonder sporen weg te gooien.

Opvolger van fix_audio.py (dat alle sporen op één na verwijderde en het hele
bestand opnieuw schreef). Nu:
  * alle audiosporen blijven in het bestand;
  * het spoor dat de Samsung-tv (Jellyfin-app) direct afspeelt krijgt de
    standaardmarkering: E-AC-3 Atmos > E-AC-3/AC-3 > AAC, in de voorkeurstaal,
    nooit een commentaarspoor; daarbinnen meeste kanalen, hoogste bitrate;
  * de Pi 4 (Kodi) speelt alles direct af en kan met de audioknop het beste
    spoor (TrueHD/DTS-HD) kiezen;
  * alleen mkv-bestanden; mkvpropedit past alleen de kop aan (seconden, geen
    herschrijven van het bestand);
  * heeft een film geen spoor dat de tv direct afspeelt (alleen DTS/TrueHD),
    dan verandert er niets: kijken via de Pi 4.

Gebruik:
    python3 audio_standaard.py --dirs MAP [MAP ...]            # dry run
    python3 audio_standaard.py --execute --dirs MAP [MAP ...]  # echt aanpassen
"""
import argparse
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fix_audio import (DEFAULT_LANGS, TV_DIRECT, is_commentaar,  # noqa: E402
                       iter_video_files, kwaliteit, omschrijving)


# ffprobe van Jellyfin (8.x) herkent DD+ Atmos (JOC); die van Debian (5.1) niet
FFPROBE = next((p for p in ("/usr/lib/jellyfin-ffmpeg/ffprobe", "/usr/bin/ffprobe")
                if os.path.exists(p)), "ffprobe")


def audiosporen(pad):
    """Lijst van ffprobe-audiostreams in bestandsvolgorde, of None bij leesfout."""
    try:
        r = subprocess.run([FFPROBE, "-v", "quiet", "-print_format", "json",
                            "-show_streams", "-select_streams", "a", pad],
                           capture_output=True, text=True, timeout=120)
        return json.loads(r.stdout).get("streams", []) if r.returncode == 0 else None
    except (subprocess.TimeoutExpired, OSError, json.JSONDecodeError):
        return None


def taal(s):
    return ((s.get("tags") or {}).get("language") or "und").lower()


def kies_tv_spoor(sporen, talen):
    """Index (0-based binnen de audiosporen) van het beste tv-spoor, of None."""
    tv = [(i, s) for i, s in enumerate(sporen)
          if (s.get("codec_name") or "").lower() in TV_DIRECT and not is_commentaar(s)]
    if not tv:
        return None
    for t in talen:
        kandidaten = [(i, s) for i, s in tv if taal(s) == t.lower()]
        if kandidaten:
            return max(kandidaten, key=lambda a: (kwaliteit(a[1]), -a[0]))[0]
    # Geen tv-spoor in een voorkeurstaal: alleen kiezen als er ook geen ander
    # spoor in een voorkeurstaal is (anders zou de taal verspringen).
    if any(taal(s) in [t.lower() for t in talen] for s in sporen):
        return None
    return max(tv, key=lambda a: (kwaliteit(a[1]), -a[0]))[0]


def verwerk(pad, talen, uitvoeren):
    """Geeft (status, tekst): status 'gezet', 'al_goed', 'geen_tv', 'overslaan' of 'fout'."""
    naam = os.path.splitext(os.path.basename(pad))[0]
    if not pad.lower().endswith(".mkv"):
        return "overslaan", f"{naam}: geen mkv"
    sporen = audiosporen(pad)
    if sporen is None:
        return "fout", f"{naam}: onleesbaar"
    if not sporen:
        return "overslaan", f"{naam}: geen audio"
    keuze = kies_tv_spoor(sporen, talen)
    alles = ", ".join(f"{taal(s)} {omschrijving(s)}" for s in sporen)
    if keuze is None:
        return "geen_tv", f"{naam}: geen tv-spoor ({alles}) → via Pi 4"
    gekozen = f"{taal(sporen[keuze])} {omschrijving(sporen[keuze])}"
    huidig = [bool((s.get("disposition") or {}).get("default")) for s in sporen]
    gewenst = [i == keuze for i in range(len(sporen))]
    if len(sporen) == 1 or huidig == gewenst:  # één spoor: speler kiest dat toch
        return "al_goed", f"{naam}: standaard was al {gekozen}"
    if uitvoeren:
        cmd = ["mkvpropedit", "--quiet", pad]
        for i in range(len(sporen)):
            cmd += ["--edit", f"track:a{i + 1}", "--set", f"flag-default={1 if i == keuze else 0}"]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if r.returncode not in (0, 1):  # 1 = alleen waarschuwingen
            return "fout", f"{naam}: mkvpropedit fout: {(r.stdout + r.stderr).strip()[:200]}"
    extra = f" (van {len(sporen)} sporen)" if len(sporen) > 1 else ""
    return "gezet", f"{naam}: standaard → {gekozen}{extra}"


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    p.add_argument("--dirs", nargs="+", required=True)
    p.add_argument("--langs", nargs="+", default=DEFAULT_LANGS)
    p.add_argument("--execute", action="store_true")
    a = p.parse_args()
    fout = False
    for pad in iter_video_files(a.dirs):
        status, tekst = verwerk(pad, a.langs, a.execute)
        print(f"{status.upper()}\t{tekst}", flush=True)
        fout |= status == "fout"
    return 1 if fout else 0


if __name__ == "__main__":
    sys.exit(main())
