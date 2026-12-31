#!/usr/bin/env python3
"""
media_import.py - nachtelijke import van torrents naar Films/Series/Muziek.

Wat het doet (cron, 's nachts):
  1. Vraagt qBittorrent (webinterface, LAN-whitelist) welke torrents klaar zijn
     en haalt die uit de lijst; de bestanden blijven staan (niet seeden).
  2. Herkent elke download aan de naam (guessit, zoals Radarr/Sonarr) en
     verplaatst hem met een nette naam:
        Films/Titel (Jaar)/Titel (Jaar).mkv
        Series/Serie/Season 01/Serie - S01E02.mkv
     Bestaat de serie al zonder Season-mappen, dan komen afleveringen direct in
     de seriemap (zoals de rest van die serie). Ondertitels gaan mee.
     Downloads zonder video maar met audio (flac/mp3/...) zijn muziek: die gaan
     als geheel naar Muziek/Artiest/Album (Jaar)/ (naam uit de tags). WAV's
     (ook DTS 5.1-cd's met .cue) worden losse, getagde FLAC-nummers
     (dts_cue_naar_flac.py); daarna wordt het origineel verwijderd.
     Bestaat het album al (zelfde artiest, albumnaam zonder 'Deluxe',
     '(2011)', '[FLAC]' e.d.), dan vervangt een download in betere kwaliteit
     (verliesvrij > lossy, daarna bits/samplerate/bitrate) met minstens
     evenveel nummers de oude versie; anders gaat hij naar _controleren.
  3. Zoekt ondertitels (subliminal, Engels en Nederlands) vóór het hernoemen,
     zodat de releasenaam helpt bij het matchen; talen die al in het bestand
     zitten worden overgeslagen.
  4. Zet met audio_standaard.py het standaard-audiospoor op wat de Samsung-tv
     direct afspeelt (DD+/AC-3/AAC); alle sporen blijven staan, zodat de Pi 4
     (Kodi) het beste spoor (TrueHD/DTS-HD/Atmos) kan kiezen.
  5. Nederlandse ondertitel (ondertitels_nl.py): een NL-bestand wordt op
     timing vergeleken met de Engelse die met de release meekwam en zo nodig
     verschoven of omgerekend; past hij niet of is er geen NL, dan vertaalt
     Claude Code (`claude -p`) de Engelse. Hooguit NL_MAX_PER_NACHT video's
     per nacht; de rest staat in de wachtrij voor de volgende nacht.
  6. Laat Jellyfin de bibliotheek scannen (als er een API-sleutel is).
  7. Stuurt een samenvatting via Telegram.

Twijfelgevallen (onherkenbaar, of het doel bestaat al) gaan naar
BTDownload/_controleren en worden gemeld; er wordt nooit iets overschreven.

Wekelijks (--ondertitels-inhalen): voor wat de afgelopen 8 weken is
geïmporteerd opnieuw zoeken naar ontbrekende Engelse/Nederlandse ondertitels
(nieuwe films hebben die vaak pas na een paar weken), met Telegram-melding.

Gebruik:
    python3 media_import.py --dry-run                # alleen laten zien wat er zou gebeuren
    python3 media_import.py                          # echt uitvoeren (nachtelijk)
    python3 media_import.py --ondertitels-inhalen    # wekelijks
"""

import argparse
import datetime
import fcntl
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request

from babelfish import Language
from guessit import guessit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import audio_standaard as audio_std  # noqa: E402
import dts_cue_naar_flac as wavconv  # noqa: E402
import ondertitels_nl  # noqa: E402
import jellyfin_labels  # noqa: E402
from fix_audio import DEFAULT_LANGS, iter_video_files  # noqa: E402

QBT_URL = "http://192.168.1.151:8090"
# Containerpad (qBittorrent) -> pad op de Pi
PAD_MAP = {"/downloads": "/media/HDD/BTDownload", "/films": "/media/HDD/Films"}
DOWNLOADS = "/media/HDD/BTDownload"
FILMS = "/media/HDD/Films"
SERIES = "/media/HDD/Series"
MUZIEK = "/media/HDD/Muziek"
CONTROLEREN = os.path.join(DOWNLOADS, "_controleren")
OVERSLAAN = {"transmission", "_controleren", "_ondertitels_backup"}  # mappen in BTDownload die we niet aanraken

SUBLIMINAL = "/home/pi/scripts/venv-subs/bin/subliminal"
SUB_TALEN = ["en", "nl"]
SUB_MIN_SCORE = 70   # lager gaf verkeerde matches (andere film/serie)
JELLYFIN_URL = "http://127.0.0.1:8096"
JELLYFIN_KEY_FILE = "/home/pi/scripts/jellyfin_api_key"
MELDING = "/usr/local/bin/backup-melding.sh"
LOG_FILE = "/home/pi/logs/media_import.log"
LOCK_FILE = "/tmp/media_import.lock"
STATE_FILE = "/home/pi/.media_import_state.json"
INHALEN_WEKEN = 8
NL_MAX_PER_NACHT = 6   # video's per nacht voor NL-controle/vertaling (Claude-limiet sparen)
TAAL_CODES = {"en": {"en", "eng"}, "nl": {"nl", "nld", "dut"}}

VIDEO_EXT = {".mkv", ".mp4", ".avi", ".m4v", ".mov", ".ts", ".m2ts", ".wmv"}
AUDIO_EXT = {".flac", ".mp3", ".m4a", ".ogg", ".opus", ".wav", ".wma", ".aac", ".ape", ".wv", ".aiff", ".dts"}
SUB_EXT = {".srt", ".ass", ".ssa", ".sub", ".idx", ".vtt"}
SAMPLE_MAX_BYTES = 150 * 1024 * 1024  # kleinere video met 'sample' in de naam = sample
ROMMEL_MAX_BYTES = 20 * 1024 * 1024   # kleinere video = reclame/promo (bv. RARBG.com.mp4)
BIJWERK_FRACTIE = 0.25                # bij een film: video < 25% van de grootste = bonusmateriaal

DRY_RUN = False


def log(msg):
    regel = f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {'(dry-run) ' if DRY_RUN else ''}{msg}"
    print(regel, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(regel + "\n")
    except OSError:
        pass


# ---------- qBittorrent ----------

def qbt(pad, data=None):
    url = QBT_URL + pad
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers={"Referer": QBT_URL})
    with urllib.request.urlopen(req, timeout=20) as r:
        tekst = r.read().decode()
    return json.loads(tekst) if tekst.startswith(("[", "{")) else tekst


def host_pad(container_pad):
    for c, h in PAD_MAP.items():
        if container_pad == c or container_pad.startswith(c + "/"):
            return h + container_pad[len(c):]
    return None


def torrents_ophalen():
    """(klaar, bezig): lijsten met torrent-dicts (met 'host_pad')."""
    klaar, bezig = [], []
    for t in qbt("/api/v2/torrents/info"):
        t["host_pad"] = host_pad(t.get("content_path", ""))
        (klaar if t.get("progress", 0) >= 1 else bezig).append(t)
    return klaar, bezig


def torrent_verwijderen(t):
    if DRY_RUN:
        return
    qbt("/api/v2/torrents/delete", {"hashes": t["hash"], "deleteFiles": "false"})


# ---------- herkennen en namen ----------

def schoon(naam):
    """Geldige map-/bestandsnaam (ook voor Windows/Samba); ':' zoals in de bibliotheek."""
    naam = naam.replace(":", "꞉")
    naam = re.sub(r'[<>"/\\|?*]', "", naam)
    return re.sub(r"\s+", " ", naam).strip(" .")


def norm(naam):
    return re.sub(r"[^a-z0-9]", "", naam.lower())


def is_sample(pad):
    return "sample" in os.path.basename(pad).lower() and os.path.getsize(pad) < SAMPLE_MAX_BYTES


def herken(video, bron):
    """guessit op bestandsnaam, met de mapnaam als aanvulling."""
    g = dict(guessit(os.path.basename(video)))
    if bron != video:
        m = dict(guessit(os.path.basename(bron.rstrip("/"))))
        for k in ("title", "year", "season", "type"):
            if not g.get(k) and m.get(k):
                g[k] = m[k]
    return g


# Series waarvan de release per seizoen een andere naam draagt dan de serie zelf.
# HBO's Harry Potter: elk seizoen heet naar het boek ("Harry.Potter.and.the.
# Philosophers.Stone.S01E01"); de serie heet bij TMDB "Harry Potter" (2026).
SERIE_ALIAS = [
    (re.compile(r"(?i)^harry potter and the\b"), "Harry Potter (2026)"),
]


def serie_alias(titel):
    for patroon, naam in SERIE_ALIAS:
        if patroon.search(titel):
            return naam
    return titel


def bestaande_serie(titel):
    doel = norm(titel)
    for d in os.listdir(SERIES):
        p = os.path.join(SERIES, d)
        if os.path.isdir(p) and (norm(d) == doel or norm(re.sub(r"\s*\(\d{4}\)$", "", d)) == doel):
            return p
    return None


def serie_doelmap(titel, seizoen):
    titel = serie_alias(titel)
    bestaand = bestaande_serie(titel)
    if bestaand:
        inhoud = os.listdir(bestaand)
        heeft_seasons = any(re.match(r"(?i)season \d+", x) for x in inhoud)
        heeft_losse = any(os.path.splitext(x)[1].lower() in VIDEO_EXT for x in inhoud)
        if heeft_losse and not heeft_seasons:
            return bestaand, os.path.basename(bestaand)
        return os.path.join(bestaand, f"Season {seizoen:02d}"), os.path.basename(bestaand)
    naam = schoon(titel)
    return os.path.join(SERIES, naam, f"Season {seizoen:02d}"), naam


def doel_voor(video, bron):
    """(doelpad, soort, label) of (None, reden, None)."""
    g = herken(video, bron)
    ext = os.path.splitext(video)[1].lower()
    titel = g.get("title")
    if not titel:
        return None, "titel niet herkend", None
    # guessit leest een jaartal plus getal ("Film.1980.D+80") als seizoen 1980
    # aflevering 80. Een "seizoen" van 1900+ zonder echte SxxEyy in de naam is
    # een film.
    seizoen_g = g.get("season")
    if (g.get("type") == "episode" and isinstance(seizoen_g, int) and seizoen_g >= 1900
            and not re.search(r"(?i)\bS\d{1,4}[ ._-]?E\d{1,3}", os.path.basename(video) + " " + bron)):
        g["type"] = "movie"
        g.setdefault("year", seizoen_g)
    if g.get("country") and g.get("type") == "episode":
        titel = f"{titel} ({g['country'].alpha2})"
    if g.get("type") == "episode":
        seizoen, afl = g.get("season"), g.get("episode")
        if isinstance(seizoen, list):
            seizoen = seizoen[0]
        if seizoen is None or afl is None:
            return None, "seizoen/aflevering niet herkend", None
        afls = afl if isinstance(afl, list) else [afl]
        code = f"S{seizoen:02d}" + "".join(f"E{a:02d}" for a in afls[:1]) + \
               ("".join(f"-E{a:02d}" for a in afls[1:]) if len(afls) > 1 else "")
        map_, serie = serie_doelmap(titel, seizoen)
        return os.path.join(map_, f"{schoon(serie)} - {code}{ext}"), "serie", f"{serie} {code}"
    jaar = g.get("year")
    naam = schoon(f"{titel} ({jaar})" if jaar else titel)
    return os.path.join(FILMS, naam, naam + ext), "film", naam


# ---------- verplaatsen ----------

def verplaats(src, dst):
    if DRY_RUN:
        return
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.move(src, dst)


def naar_controleren(bron, reden, resultaat):
    naam = os.path.basename(bron.rstrip("/"))
    log(f"  ? {naam}: {reden} -> _controleren")
    resultaat["twijfel"].append(f"{naam} ({reden})")
    if os.path.dirname(bron.rstrip("/")) == CONTROLEREN:
        return
    verplaats(bron, os.path.join(CONTROLEREN, naam))


def ondertitels_zoeken(video, resultaat, talen=None):
    """subliminal naast de video. Geeft het aantal gedownloade ondertitels terug."""
    if DRY_RUN or not os.path.exists(SUBLIMINAL):
        return 0
    cmd = [SUBLIMINAL, "download", "-m", str(SUB_MIN_SCORE)]
    for taal in (talen or SUB_TALEN):
        cmd += ["-l", taal]
    try:
        r = subprocess.run(cmd + [video], capture_output=True, text=True, timeout=300,
                           cwd=os.path.dirname(video))
        m = re.search(r"Downloaded (\d+) subtitle", r.stdout or "")
        n = int(m.group(1)) if m else 0
        log(f"  ondertitels: {n} gevonden")
        resultaat["subs"] += n
        return n
    except subprocess.TimeoutExpired:
        log("  ondertitels: zoeken duurde te lang, overgeslagen")
        return 0


def aanwezige_talen(video):
    """Talen (uit SUB_TALEN) waarvoor al een ondertitel is: los bestand of ingebakken."""
    basis = os.path.splitext(os.path.basename(video))[0]
    codes = set()
    for b in os.listdir(os.path.dirname(video)):
        stam, ext = os.path.splitext(b)
        if ext.lower() in SUB_EXT and stam.startswith(basis):
            codes.update(t.lower() for t in stam[len(basis):].split(".") if t)
    try:
        r = subprocess.run(["ffprobe", "-v", "quiet", "-select_streams", "s",
                            "-show_entries", "stream_tags=language", "-of", "csv=p=0", video],
                           capture_output=True, text=True, timeout=60)
        codes.update(x.strip().lower() for x in r.stdout.splitlines() if x.strip())
    except (OSError, subprocess.TimeoutExpired):
        pass
    return {taal for taal, varianten in TAAL_CODES.items() if codes & varianten}


def laad_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def bewaar_state(state):
    if DRY_RUN:
        return
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1, ensure_ascii=False)
    os.replace(tmp, STATE_FILE)


def ondertitels(map_, video_basis, alle_videos):
    """Ondertitels bij deze video: zelfde basisnaam, of alle subs als er maar één video is."""
    gevonden = []
    for wortel, _, bestanden in os.walk(map_):
        for b in bestanden:
            if os.path.splitext(b)[1].lower() not in SUB_EXT:
                continue
            p = os.path.join(wortel, b)
            if b.startswith(video_basis) or len(alle_videos) == 1:
                gevonden.append(p)
    return gevonden


def sub_achtervoegsel(sub, video_basis, i):
    basis, ext = os.path.splitext(os.path.basename(sub))
    rest = basis[len(video_basis):] if basis.startswith(video_basis) else ""
    if not rest:
        g = guessit(os.path.basename(sub))
        taal = g.get("subtitle_language") or g.get("language")
        if isinstance(taal, list):
            taal = taal[0] if taal else None
        if not taal:  # bv. Subs/Ara.srt of Subs/Vie.srt: de naam zelf is de taalcode
            taal = taal_uit_naam(basis)
        rest = f".{taal.alpha3}" if taal else (f".{i}" if i else "")
    return rest + ext.lower()


def taal_uit_naam(naam):
    """babelfish-taal als naam een taalcode (ara, vie, nl) of Engelse taalnaam is, anders None."""
    n = naam.strip().lower()
    for maak in (lambda: Language(n) if len(n) == 3 else None,
                 lambda: Language.fromalpha3b(n) if len(n) == 3 else None,
                 lambda: Language.fromietf(n) if len(n) == 2 else None,
                 lambda: Language.fromname(naam.strip().title())):
        try:
            taal = maak()
            if taal:
                return taal
        except Exception:
            pass
    return None


def talen_van(achter):
    """'nl', 'en' of None: de gewenste taal in een achtervoegsel als '.nld.srt'."""
    delen = {d.lower() for d in achter.split(".")[1:-1]}
    for taal, codes in TAAL_CODES.items():
        if delen & codes:
            return taal
    return None


def sub_taal_gewenst(achter):
    """True als de ondertitel Nederlands/Engels is of geen herkenbare taal heeft.
    achter is het achtervoegsel uit sub_achtervoegsel, bv. '.nld.srt' of '.ara.srt'."""
    delen = [d.lower() for d in achter.split(".")[1:-1]]
    bekend = set().union(*TAAL_CODES.values())
    talen = []
    for d in delen:
        if d in ("hi", "sdh", "cc", "forced"):  # vlaggen, geen taal (hi = slechthorend)
            continue
        if d in bekend:
            talen.append(d)
            continue
        try:
            Language.fromietf(d) if len(d) == 2 else Language(d)
            talen.append(d)
        except Exception:
            pass
    return not talen or any(t in bekend for t in talen)


def hoofdvideos(videos, bron):
    """(houden, weg). Reclame (< ROMMEL_MAX_BYTES) valt altijd af. Is de download
    een film (map herkend als film, geen video als aflevering herkend), dan
    vallen ook video's af die kleiner zijn dan BIJWERK_FRACTIE van de grootste
    (extra's/featurettes). Een filmcollectie heeft video's van vergelijkbare
    grootte en blijft dus heel."""
    if len(videos) <= 1:
        return list(videos), []
    maat = {v: os.path.getsize(v) for v in videos}
    weg = [v for v in videos if maat[v] < ROMMEL_MAX_BYTES]
    houden = [v for v in videos if v not in weg]
    if len(houden) > 1 and os.path.isdir(bron):
        map_type = dict(guessit(os.path.basename(bron.rstrip("/")))).get("type")
        afleveringen = any(herken(v, bron).get("type") == "episode" for v in houden)
        if map_type != "episode" and not afleveringen:
            grootste = max(maat[v] for v in houden)
            extra = [v for v in houden if maat[v] < BIJWERK_FRACTIE * grootste]
            weg += extra
            houden = [v for v in houden if v not in extra]
    return houden, weg


def verwerk(bron, resultaat):
    """Eén download (bestand of map) in BTDownload verwerken."""
    if os.path.isfile(bron):
        videos = [bron] if os.path.splitext(bron)[1].lower() in VIDEO_EXT else []
    else:
        videos = sorted(
            os.path.join(w, b) for w, _, bs in os.walk(bron) for b in bs
            if os.path.splitext(b)[1].lower() in VIDEO_EXT)
    videos = [v for v in videos if not is_sample(v)]
    videos, overgeslagen = hoofdvideos(videos, bron)
    if overgeslagen:
        namen = [os.path.basename(v) for v in overgeslagen]
        log(f"  niet geïmporteerd (reclame/extra's): {', '.join(namen)}")
        resultaat.setdefault("overgeslagen", []).extend(namen)
    if not videos and muziek_bestanden(bron):
        verwerk_muziek(bron, resultaat)
        return
    if not videos:
        naar_controleren(bron, "geen video gevonden", resultaat)
        return

    plan = []
    for v in videos:
        doel, soort, label = doel_voor(v, bron)
        if doel is None:
            naar_controleren(bron, f"{os.path.basename(v)}: {soort}", resultaat)
            return
        if os.path.exists(doel):
            naar_controleren(bron, f"bestaat al: {os.path.relpath(doel, '/media/HDD')}", resultaat)
            return
        plan.append((v, doel, soort, label))
    if len({d for _, d, _, _ in plan}) != len(plan):
        naar_controleren(bron, "meerdere video's met dezelfde doelnaam", resultaat)
        return

    for v, doel, soort, label in plan:
        log(f"  {soort}: {os.path.basename(v)} -> {os.path.relpath(doel, '/media/HDD')}")
        doel_basis = os.path.splitext(doel)[0]
        video_basis = os.path.splitext(os.path.basename(v))[0]

        def subs_bij_video():
            if os.path.isdir(bron):
                return ondertitels(bron, video_basis, videos)
            map_ = os.path.dirname(v)
            return [os.path.join(map_, b) for b in os.listdir(map_)
                    if b.startswith(video_basis) and os.path.splitext(b)[1].lower() in SUB_EXT]

        # Alleen online zoeken naar talen die de download zelf niet al heeft
        meegeleverd = {talen_van(sub_achtervoegsel(s, video_basis, i))
                       for i, s in enumerate(subs_bij_video())}
        ontbreekt = [t for t in SUB_TALEN if t not in meegeleverd]
        if ontbreekt:
            ondertitels_zoeken(v, resultaat, ontbreekt)
        subs = subs_bij_video()
        verplaats(v, doel)
        gebruikt = set()
        for i, s in enumerate(subs):
            achter = sub_achtervoegsel(s, video_basis, i)
            if not sub_taal_gewenst(achter):
                continue  # andere taal: blijft achter en gaat weg met het opruimen
            while doel_basis + achter in gebruikt:
                achter = f".{i}{achter}"
            gebruikt.add(doel_basis + achter)
            if not os.path.exists(doel_basis + achter):
                verplaats(s, doel_basis + achter)
        resultaat["films" if soort == "film" else "series"].append(label)
        resultaat["nieuwe_mappen"].add(os.path.dirname(doel))
        resultaat["geimporteerd"].append(doel)

    # Rest (nfo, txt, samples, plaatjes) opruimen
    if os.path.isdir(bron):
        log(f"  opruimen: {os.path.basename(bron)}/")
        if not DRY_RUN:
            shutil.rmtree(bron, ignore_errors=True)


# ---------- muziek ----------

def muziek_bestanden(bron):
    if os.path.isfile(bron):
        return [bron] if os.path.splitext(bron)[1].lower() in AUDIO_EXT else []
    return sorted(os.path.join(w, b) for w, _, bs in os.walk(bron) for b in bs
                  if os.path.splitext(b)[1].lower() in AUDIO_EXT)


def muziek_tags(bestand):
    """Tags (kleine letters) van een audiobestand via ffprobe; {} bij een fout."""
    try:
        uit = subprocess.run(["ffprobe", "-v", "quiet", "-show_entries", "format_tags", "-of", "json", bestand],
                             capture_output=True, text=True, timeout=30).stdout
        return {k.lower(): v.strip() for k, v in json.loads(uit).get("format", {}).get("tags", {}).items()}
    except Exception:
        return {}


def schoon_muziek(naam):
    """Als schoon(), maar een punt aan het eind blijft (R.E.M.): Jellyfin koppelt de
    artiestmap op naam aan de tags; 'R.E.M' werd een tweede, lege artiest."""
    schoon_naam = schoon(naam)
    return schoon_naam + "." if naam.strip().endswith(".") and schoon_naam else schoon_naam


def muziek_doel(bron, bestanden):
    """(doelmap, label, info) of (None, reden, None): Muziek/Artiest/Album (Jaar).

    Artiest/album/jaar komen uit de tags (meest voorkomende waarde over de
    nummers), dan uit een .cue (PERFORMER/TITLE/REM DATE), en anders uit een
    mapnaam als 'Artiest - Album (2011) Flac'. Een DTS-wav-album krijgt
    ' [DTS 5.1]' achter de albumnaam (anders valt het samen met de stereoversie).
    """
    tellingen = {"artiest": {}, "album": {}, "jaar": {}}
    for b in bestanden[:30]:
        t = muziek_tags(b)
        artiest = t.get("album_artist") or t.get("albumartist") or t.get("album artist") or t.get("artist")
        jaar = re.match(r"\d{4}", t.get("date") or t.get("year") or "")
        for k, v in (("artiest", artiest), ("album", t.get("album")), ("jaar", jaar and jaar.group())):
            if v:
                tellingen[k][v] = tellingen[k].get(v, 0) + 1
    kies = {k: max(v, key=v.get) if v else None for k, v in tellingen.items()}
    muziek_tags_aanwezig = bool(kies["artiest"])
    artiest, album, jaar = kies["artiest"], kies["album"], kies["jaar"]
    if artiest and artiest.lower() in ("various artists", "various", "va"):
        artiest = "Various Artists"
    if not (artiest and album) and os.path.isdir(bron):
        for cue in sorted(glob.glob(os.path.join(glob.escape(bron), "**", "*.cue"), recursive=True))[:1]:
            kop = open(cue, encoding="utf-8", errors="replace").read().split("TRACK")[0]
            m_art = re.search(r'^PERFORMER\s+"?(.*?)"?\s*$', kop, re.M)
            m_alb = re.search(r'^TITLE\s+"?(.*?)"?\s*$', kop, re.M)
            m_jr = re.search(r"^REM DATE\s+(\d{4})", kop, re.M)
            artiest = artiest or (m_art and m_art.group(1).strip()) or None
            if not album and m_alb:
                album = re.sub(r"\s*[\[(]?disc\s*\d+[\])]?\s*$", "", m_alb.group(1), flags=re.I).strip() or None
            jaar = jaar or (m_jr and m_jr.group(1))
    if not (artiest and album):
        naam = os.path.basename(bron.rstrip("/"))
        if os.path.isfile(bron):
            naam = os.path.splitext(naam)[0]
        naam = re.sub(r"[\[(]?\b(flac|mp3|\d{3}\s*kbps|320|256|192|kbps|cbr|vbr|web|cd|16bit|24bit|hi-?res"
                      r"|wav|dts|5\.1|sacd|dvd-audio|audio)\b[\])]?", " ", naam, flags=re.I)
        naam = re.sub(r"(\s*-\s*)+$", "", re.sub(r"(\s+-)+(\s+-\s+)", r"\2", naam))
        m = re.match(r"\s*(.+?)\s+-\s+(.+?)\s*(?:[\[(](\d{4})[\])])?\s*$", naam)
        if not m:
            return None, "artiest/album niet herkend (geen tags)", None
        m_art, m_alb, m_jr = m.group(1), m.group(2), m.group(3)
        if re.fullmatch(r"(19|20)\d{2}", m_art.strip()):
            # '1972 - Machine head': jaar vooraan; artiest uit 'Deep Purple - 01 - Titel.ext'
            m_jr, m_art = m_art.strip(), None
            namen = [os.path.splitext(os.path.basename(b))[0] for b in bestanden]
            prefixen = {re.match(r"(.+?)\s+-\s+\d{1,3}\s*[-.]", n).group(1).strip()
                        for n in namen if re.match(r"(.+?)\s+-\s+\d{1,3}\s*[-.]", n)}
            if len(prefixen) == 1:
                m_art = prefixen.pop()
        if not (artiest or m_art):
            return None, "artiest niet herkend (geen tags)", None
        artiest, album, jaar = artiest or m_art, album or m_alb, jaar or m_jr
    # Bestaande artiestmap hergebruiken (hoofdletters kunnen verschillen)
    artiest_map = schoon_muziek(artiest)
    if os.path.isdir(MUZIEK):
        for bestaand in os.listdir(MUZIEK):
            if norm(bestaand) == norm(artiest_map) and os.path.isdir(os.path.join(MUZIEK, bestaand)):
                artiest_map = bestaand
                if not muziek_tags_aanwezig:
                    artiest = bestaand  # cue/mapnaam 'REM' -> bestaande 'R.E.M.' (zelfde artiest in Kodi)
                break
    dts = os.path.isdir(bron) and wavconv.is_dts_map(bron)
    if os.path.isfile(bron) and bron.lower().endswith(wavconv.OMZET_EXT):
        dts = wavconv.codec(bron) == "dts"
    achter = " [DTS 5.1]" if dts and "dts" not in album.lower() else ""
    album_map = schoon_muziek((f"{album} ({jaar})" if jaar and jaar not in album else album) + achter)
    info = {"artiest": artiest, "album": album + achter, "jaar": jaar or ""}
    return os.path.join(MUZIEK, artiest_map, album_map), f"{artiest} - {album_map}", info


VERLIESVRIJ = {"flac", "alac", "wavpack", "ape", "tta"} | {f"pcm_{x}" for x in ("s16le", "s24le", "s32le", "s16be")}


def album_kern(naam):
    """Albumnaam zonder toevoegingen, om versies te vergelijken:
    'Birdy (Deluxe Version) (2011) [FLAC]' -> 'birdy'."""
    naam = re.sub(r"[\[(][^\])]*[\])]", " ", naam or "")
    naam = re.sub(r"\b(remaster(ed)?|deluxe|edition|version|expanded|bonus|flac|mp3|\d{3}\s*kbps|cd\s*\d)\b", " ",
                  naam, flags=re.I)
    return norm(naam)


def kwaliteit(bestanden):
    """(verliesvrij, bits, samplerate, kbps) van de eerste paar nummers; hoger = beter."""
    beste = None
    for b in bestanden[:3]:
        try:
            uit = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                                  "stream=codec_name,sample_rate,bits_per_raw_sample,bits_per_sample,bit_rate:"
                                  "format=bit_rate", "-of", "json", b], capture_output=True, text=True, timeout=30).stdout
            d = json.loads(uit)
            st = (d.get("streams") or [{}])[0]
            codec = st.get("codec_name", "")
            bits = int(st.get("bits_per_raw_sample") or st.get("bits_per_sample") or 16)
            rate = int(st.get("sample_rate") or 0)
            kbps = int(int(st.get("bit_rate") or d.get("format", {}).get("bit_rate") or 0) / 1000)
            k = (codec in VERLIESVRIJ, bits if codec in VERLIESVRIJ else 0, rate if codec in VERLIESVRIJ else 0, kbps)
            beste = max(beste, k) if beste else k
        except Exception:
            continue
    return beste


def kwaliteit_tekst(k):
    if not k:
        return "onbekend"
    return f"verliesvrij {k[1]}-bit/{k[2] / 1000:g} kHz" if k[0] else f"{k[3]} kbps"


def bestaande_versies(artiest, album, dts):
    """Albummappen in Muziek van dezelfde artiest met (vrijwel) dezelfde albumnaam.
    Een map CD1/CD2/Disc 2 telt bij de bovenliggende map. Geeft [(map, bestanden)]."""
    kern, art = album_kern(album), norm(artiest)
    if not kern or not art or not os.path.isdir(MUZIEK):
        return []
    eenheden = {}
    for top in os.listdir(MUZIEK):
        if art not in norm(top):          # alleen mappen waar de artiest in de naam staat
            continue
        for w, _, bs in os.walk(os.path.join(MUZIEK, top)):
            audio = [os.path.join(w, b) for b in bs if os.path.splitext(b)[1].lower() in AUDIO_EXT]
            if not audio:
                continue
            eenheid = os.path.dirname(w) if re.match(r"(cd|dis[ck])\s*\d", os.path.basename(w), re.I) else w
            eenheden.setdefault(eenheid, []).extend(audio)
    gevonden = []
    for map_, audio in eenheden.items():
        t = muziek_tags(sorted(audio)[0])
        tag_art = t.get("album_artist") or t.get("albumartist") or t.get("artist") or ""
        tag_alb = t.get("album") or os.path.basename(map_)
        if norm(tag_art) != art and art not in norm(map_):
            continue
        if album_kern(tag_alb) != kern:
            continue
        if ("dts" in tag_alb.lower()) != dts:   # DTS 5.1 en stereo zijn aparte versies
            continue
        gevonden.append((map_, sorted(audio)))
    return gevonden


def vervang_of_niet(bron, bestanden, info, resultaat):
    """None = geen bestaande versie (gewoon importeren); 'stop' = al afgehandeld
    (naar _controleren); anders een lijst oude mappen die na de import weg moeten."""
    dts = "[DTS 5.1]" in info["album"]
    oud = [(m, a) for m, a in bestaande_versies(info["artiest"], info["album"], dts) if not m.startswith(bron)]
    if not oud:
        return None
    nieuw_k = kwaliteit(bestanden)
    for map_, audio in oud:
        oud_k = kwaliteit(audio)
        rel = os.path.relpath(map_, "/media/HDD")
        if not nieuw_k or not oud_k or nieuw_k <= oud_k:
            naar_controleren(bron, f"bestaat al als {rel} ({kwaliteit_tekst(oud_k)}; download "
                                   f"{kwaliteit_tekst(nieuw_k)}, niet beter)", resultaat)
            return "stop"
        if len(bestanden) < len(audio):
            naar_controleren(bron, f"betere kwaliteit dan {rel}, maar minder nummers "
                                   f"({len(bestanden)} tegen {len(audio)}); zelf kiezen", resultaat)
            return "stop"
    for map_, audio in oud:
        log(f"  muziek: vervangt {os.path.relpath(map_, '/media/HDD')} ({kwaliteit_tekst(kwaliteit(audio))}, "
            f"{len(audio)} nummers) door {kwaliteit_tekst(nieuw_k)}")
    return [m for m, _ in oud]


def verwerk_muziek(bron, resultaat):
    """Album (map) of los nummer naar Muziek/Artiest/Album (Jaar)/; mapindeling (CD1/CD2) blijft."""
    bestanden = muziek_bestanden(bron)
    doel, label, info = muziek_doel(bron, bestanden)
    if doel is None:
        naar_controleren(bron, label, resultaat)
        return
    vervangen = vervang_of_niet(bron, bestanden, info, resultaat)
    if vervangen == "stop":
        return
    tijdelijk = None
    if vervangen and doel in vervangen and os.path.isdir(bron):
        tijdelijk = doel + ".nieuw"          # oude map heeft dezelfde naam: eerst ernaast zetten
    if os.path.isfile(bron):
        doel_bestand = os.path.join(doel, os.path.basename(bron))
        if os.path.exists(doel_bestand):
            naar_controleren(bron, f"bestaat al: {os.path.relpath(doel_bestand, '/media/HDD')}", resultaat)
            return
        log(f"  muziek: {os.path.basename(bron)} -> {os.path.relpath(doel_bestand, '/media/HDD')}")
        verplaats(bron, doel_bestand)
    else:
        if os.path.exists(doel) and not tijdelijk:
            naar_controleren(bron, f"bestaat al: {os.path.relpath(doel, '/media/HDD')}", resultaat)
            return
        log(f"  muziek: {os.path.basename(bron)}/ ({len(bestanden)} nummers) -> {os.path.relpath(doel, '/media/HDD')}/")
        verplaats(bron, tijdelijk or doel)
    if vervangen:
        for oud in vervangen:
            log(f"  oude versie verwijderd: {os.path.relpath(oud, '/media/HDD')}")
            if not DRY_RUN:
                shutil.rmtree(oud, ignore_errors=True)
                ouder = os.path.dirname(oud)
                if ouder != MUZIEK and os.path.isdir(ouder) and not muziek_bestanden(ouder):
                    shutil.rmtree(ouder, ignore_errors=True)   # lege artiest/discografie-map
        if tijdelijk and not DRY_RUN:
            os.rename(tijdelijk, doel)
        resultaat.setdefault("vervangen", []).append(
            f"{label}: " + ", ".join(os.path.relpath(o, MUZIEK) for o in vervangen))
    wavs = [b for b in bestanden if b.lower().endswith(wavconv.OMZET_EXT)]
    if wavs:
        aantal = wav_naar_flac(doel, label, info, resultaat)
        bestanden = muziek_bestanden(doel) if not DRY_RUN else bestanden
        if aantal is None:
            return
    resultaat["muziek"].append(f"{label} ({len(bestanden)} nummers)")


def wav_naar_flac(doel, label, info, resultaat):
    """WAV's (DTS of PCM, met of zonder .cue) in de albummap omzetten naar getagde
    FLAC; daarna worden de originelen verwijderd (wens gebruiker 2026-12-28: FLAC
    klinkt gelijk). Alleen bronnen waarvan elk nummer gelukt is; bij een mislukt
    nummer blijven die bron en de .cue staan (en volgt een melding)."""
    if DRY_RUN:
        log(f"  wav: zou omzetten naar FLAC in {os.path.relpath(doel, '/media/HDD')}")
        return 0
    try:
        gemaakt, overgeslagen, gebruikt = wavconv.zet_om(doel, doel, info["artiest"], info["album"], info["jaar"],
                                                         log=log)
    except Exception as e:
        resultaat["fout"].append(f"{label}: wav-omzetting mislukt: {e}")
        log(f"  wav-omzetting mislukt: {e}")
        return None
    if overgeslagen:
        resultaat["twijfel"].append(f"{label}: niet omgezet: " + "; ".join(overgeslagen))
    if gemaakt:
        weg = sorted(gebruikt)
        if not overgeslagen:
            weg += glob.glob(os.path.join(glob.escape(doel), "**", "*.cue"), recursive=True)
        for pad in weg:
            os.remove(pad)
        log(f"  wav: {gemaakt} nummer(s) naar FLAC; {len(weg)} origine(e)l(en) verwijderd")
        resultaat.setdefault("wav", []).append(f"{label}: {gemaakt} nummers")
    return gemaakt


# ---------- nazorg ----------

def audio_standaard(mappen):
    """Zet per nieuw bestand het standaard-audiospoor op wat de tv direct
    afspeelt (audio_standaard.py); sporen blijven allemaal staan."""
    gezet, fouten, pi4 = [], [], []
    if not mappen:
        return gezet, fouten, pi4
    log(f"audio_standaard op {len(mappen)} map(pen)")
    for pad in iter_video_files(sorted(mappen)):
        try:
            status, tekst = audio_std.verwerk(pad, DEFAULT_LANGS, not DRY_RUN)
        except Exception as e:
            status, tekst = "fout", f"{os.path.basename(pad)}: {e}"
        log(f"  audio: {status}: {tekst}")
        if status == "gezet":
            gezet.append(tekst)
        elif status == "geen_tv":
            pi4.append(tekst.split(":")[0])
        elif status == "fout":
            fouten.append(tekst)
    return gezet, fouten, pi4


def nl_ondertitels(nieuw):
    """NL-ondertitel controleren/vertalen voor nieuwe imports plus de wachtrij
    van eerdere nachten. Geeft {status: [teksten]} terug."""
    state = laad_state()
    wachtrij = [p for p in state.get("nl_wachtrij", []) if os.path.exists(p)]
    wachtrij += [p for p in nieuw if p not in wachtrij]
    uit = {}
    gedaan = 0
    rest = []
    for pad in wachtrij:
        if gedaan >= NL_MAX_PER_NACHT:
            rest.append(pad)
            continue
        gedaan += 1
        try:
            status, tekst = ondertitels_nl.verwerk(pad, uitvoeren=not DRY_RUN)
        except Exception as e:
            status, tekst = "fout", f"{os.path.splitext(os.path.basename(pad))[0]}: {e}"
            if "limit" in str(e).lower() or "claude -p" in str(e):
                rest.append(pad)  # volgende nacht opnieuw
        log(f"  NL-ondertitel: {status}: {tekst}")
        uit.setdefault(status, []).append(tekst)
    if rest:
        uit.setdefault("wachtrij", []).append(f"{len(rest)} video('s) volgende nacht")
    state["nl_wachtrij"] = rest
    bewaar_state(state)
    return uit


def jellyfin_scan():
    try:
        with open(JELLYFIN_KEY_FILE, encoding="utf-8") as f:
            sleutel = f.read().strip()
    except OSError:
        log("Jellyfin: geen API-sleutel; scan overgeslagen (Jellyfin scant zelf periodiek)")
        return False
    if DRY_RUN:
        return True
    try:
        req = urllib.request.Request(JELLYFIN_URL + "/Library/Refresh", data=b"", method="POST",
                                     headers={"Authorization": f'MediaBrowser Token="{sleutel}"'})
        urllib.request.urlopen(req, timeout=20)
        log("Jellyfin: bibliotheekscan gestart")
        return True
    except Exception as e:
        log(f"Jellyfin: scan mislukt: {e}")
        return False


def telegram(resultaat):
    delen = []
    if resultaat["films"]:
        delen.append(f"🎬 {len(resultaat['films'])} film(s): " + ", ".join(resultaat["films"]))
    if resultaat["series"]:
        delen.append(f"📺 {len(resultaat['series'])} aflevering(en): " + ", ".join(resultaat["series"]))
    if resultaat.get("muziek"):
        delen.append(f"🎵 {len(resultaat['muziek'])} album(s): " + ", ".join(resultaat["muziek"]))
    if resultaat.get("vervangen"):
        delen.append("♻️ Oude versie vervangen door betere kwaliteit: " + "; ".join(resultaat["vervangen"]))
    if resultaat.get("wav"):
        delen.append("🔄 WAV/DTS omgezet naar FLAC (origineel verwijderd): " + ", ".join(resultaat["wav"]))
    if resultaat["subs"]:
        delen.append(f"💬 {resultaat['subs']} ondertitel(s) gedownload")
    if resultaat.get("audio"):
        delen.append("🔊 Standaard-audiospoor gezet (alle sporen blijven):\n  "
                     + "\n  ".join(resultaat["audio"]))
    if resultaat.get("audio_pi4"):
        delen.append("🎧 Geen tv-spoor (alleen DTS/TrueHD), kijken via de Pi 4: "
                     + ", ".join(resultaat["audio_pi4"]))
    if resultaat.get("labels"):
        delen.append("🎧 Jellyfin bijgewerkt (afspeellijst Pi4/DTS, collecties aangevuld): "
                     + ", ".join(resultaat["labels"]))
    nl = resultaat.get("nl") or {}
    for status, kop in (("vertaald", "🇳🇱 NL-ondertitel vertaald (Claude)"),
                        ("vervangen", "🇳🇱 NL paste niet bij deze versie, vervangen door vertaling"),
                        ("gecorrigeerd", "⏱️ NL-ondertitel gesynchroniseerd"),
                        ("twijfel", "❓ NL-ondertitel twijfelachtig (niet gewijzigd)"),
                        ("fout", "⚠️ NL-ondertitel mislukt"),
                        ("wachtrij", "⏳ NL-ondertitels")):
        if nl.get(status):
            delen.append(kop + ":\n  " + "\n  ".join(nl[status]))
    if resultaat.get("audio_fout"):
        delen.append("⚠️ Audio-standaard mislukt: " + "; ".join(resultaat["audio_fout"]))
    if resultaat["twijfel"]:
        delen.append("❓ Controleren (BTDownload/_controleren): " + "; ".join(resultaat["twijfel"]))
    if resultaat.get("overgeslagen"):
        delen.append("🗑️ Niet geïmporteerd (reclame/extra's): " + ", ".join(resultaat["overgeslagen"]))
    if resultaat["fout"]:
        delen.append("⚠️ " + "; ".join(resultaat["fout"]))
    if not delen:
        return
    tekst = "Media-import\n" + "\n".join(delen)
    log(tekst.replace("\n", " | "))
    if not DRY_RUN:
        subprocess.run([MELDING, tekst], check=False)


def ondertitels_inhalen():
    """Recente imports zonder (alle) ondertitels: opnieuw zoeken; na INHALEN_WEKEN opgeven."""
    log("=== Start ondertitels inhalen ===")
    state = laad_state()
    lijst = state.get("inhalen", {})
    vandaag = datetime.date.today()
    gevonden, nog_open, opgegeven = [], [], []
    for pad, sinds in sorted(lijst.items()):
        naam = os.path.splitext(os.path.basename(pad))[0]
        if not os.path.exists(pad):
            log(f"  {naam}: bestand bestaat niet meer, van de lijst")
            lijst.pop(pad)
            continue
        ontbreekt = [t for t in SUB_TALEN if t not in aanwezige_talen(pad)]
        if ontbreekt:
            voor = set(aanwezige_talen(pad))
            ondertitels_zoeken(pad, {"subs": 0}, ontbreekt)
            nieuw = sorted(set(aanwezige_talen(pad)) - voor)
            if nieuw:
                gevonden.append(f"{naam} ({', '.join(nieuw)})")
            if "nl" in nieuw:
                try:
                    st, tekst = ondertitels_nl.verwerk(pad, uitvoeren=not DRY_RUN, vertalen=False)
                    log(f"  NL-ondertitel: {st}: {tekst}")
                    if st in ("gecorrigeerd", "twijfel"):
                        gevonden.append(f"⏱️ {tekst}" if st == "gecorrigeerd" else f"❓ {tekst}")
                except Exception as e:
                    log(f"  NL-controle mislukt: {e}")
            ontbreekt = [t for t in SUB_TALEN if t not in aanwezige_talen(pad)]
        if not ontbreekt:
            log(f"  {naam}: compleet, van de lijst")
            lijst.pop(pad)
        elif (vandaag - datetime.date.fromisoformat(sinds)).days >= INHALEN_WEKEN * 7:
            log(f"  {naam}: na {INHALEN_WEKEN} weken nog zonder {', '.join(ontbreekt)}, opgegeven")
            opgegeven.append(f"{naam} ({', '.join(ontbreekt)})")
            lijst.pop(pad)
        else:
            nog_open.append(f"{naam} ({', '.join(ontbreekt)})")
    state["inhalen"] = lijst
    bewaar_state(state)

    if gevonden and not DRY_RUN:
        jellyfin_scan()
    if gevonden or nog_open or opgegeven:
        delen = ["Ondertitels (wekelijks)"]
        delen.append("💬 Nieuw: " + "; ".join(gevonden) if gevonden else "💬 Geen nieuwe ondertitels gevonden")
        if nog_open:
            delen.append(f"⏳ Nog zonder ondertitel (blijft {INHALEN_WEKEN} weken proberen): " + "; ".join(nog_open))
        if opgegeven:
            delen.append("🚫 Opgegeven: " + "; ".join(opgegeven))
        tekst = "\n".join(delen)
        log(tekst.replace("\n", " | "))
        if not DRY_RUN:
            subprocess.run([MELDING, tekst], check=False)
    log("=== Klaar ===")
    return 0


def main():
    global DRY_RUN
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="niets wijzigen, alleen tonen")
    ap.add_argument("--ondertitels-inhalen", action="store_true",
                    help="wekelijks: ontbrekende ondertitels van recente imports opnieuw zoeken")
    args = ap.parse_args()
    DRY_RUN = args.dry_run

    lock = open(LOCK_FILE, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("media_import draait al", file=sys.stderr)
        return 1

    if args.ondertitels_inhalen:
        return ondertitels_inhalen()

    resultaat = {"films": [], "series": [], "twijfel": [], "fout": [], "nieuwe_mappen": set(), "subs": 0,
                 "geimporteerd": [], "muziek": []}
    log("=== Start media-import ===")

    try:
        klaar, bezig = torrents_ophalen()
    except Exception as e:
        log(f"qBittorrent niet bereikbaar ({e}); gestopt zonder iets te doen")
        resultaat["fout"].append(f"qBittorrent niet bereikbaar: {e}")
        telegram(resultaat)
        return 1

    # Wat nog downloadt nooit aanraken: hoogste map in BTDownload per lopende torrent.
    def topnaam(pad):
        if not pad or not pad.startswith(DOWNLOADS + "/"):
            return None
        return os.path.relpath(pad, DOWNLOADS).split(os.sep)[0]

    bezig_namen = {topnaam(t["host_pad"]) for t in bezig} - {None}

    for t in klaar:
        log(f"Klaar in qBittorrent: {t['name']} -> uit de lijst")
        try:
            torrent_verwijderen(t)
        except Exception as e:
            log(f"  verwijderen uit qBittorrent mislukt: {e}")
            bezig_namen.add(topnaam(t["host_pad"]))  # dan nu niet verplaatsen

    # Downloads in Films (als de opslagmap daar stond): alleen klare torrent-mappen
    # met een releasenaam verwerken, nooit de bestaande bibliotheek.
    kandidaten = []
    for t in klaar:
        p = t["host_pad"]
        if p and p.startswith(FILMS + "/") and os.path.exists(p) and topnaam(p) is None:
            top = os.path.join(FILMS, os.path.relpath(p, FILMS).split(os.sep)[0])
            if top not in kandidaten:
                kandidaten.append(top)
    for naam in sorted(os.listdir(DOWNLOADS)):
        if naam in OVERSLAAN or naam in bezig_namen or naam.startswith("."):
            continue
        if naam.endswith((".!qB", ".parts")):
            continue
        kandidaten.append(os.path.join(DOWNLOADS, naam))

    for bron in kandidaten:
        log(f"Verwerk: {os.path.relpath(bron, '/media/HDD')}")
        try:
            verwerk(bron, resultaat)
        except Exception as e:
            log(f"  FOUT: {e}")
            resultaat["fout"].append(f"{os.path.basename(bron)}: {e}")

    resultaat["audio"], resultaat["audio_fout"], resultaat["audio_pi4"] = \
        audio_standaard(resultaat["nieuwe_mappen"])
    resultaat["nl"] = nl_ondertitels(resultaat["geimporteerd"])
    if resultaat["geimporteerd"]:
        state = laad_state()
        vandaag = datetime.date.today().isoformat()
        for pad in resultaat["geimporteerd"]:
            state.setdefault("inhalen", {})[pad] = vandaag
        bewaar_state(state)
    # Afspeellijsten "Beter op de Pi 4" / "DTS" bijwerken (wat Jellyfin nog niet kent: volgende nacht)
    try:
        resultaat["labels"] = [] if DRY_RUN else jellyfin_labels.bijwerken(log=lambda t: log(t))
    except Exception as e:
        log(f"Pi 4-labels mislukt: {e}")
    nl_gewijzigd = any(resultaat["nl"].get(k) for k in ("vertaald", "vervangen", "gecorrigeerd"))
    if resultaat["films"] or resultaat["series"] or resultaat["muziek"] or nl_gewijzigd:
        jellyfin_scan()
    telegram(resultaat)
    log("=== Klaar ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
