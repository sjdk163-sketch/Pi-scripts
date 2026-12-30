#!/usr/bin/env python3
"""
ondertitels_nl.py - Nederlandse ondertitel controleren en zo nodig maken.

Per video (aangeroepen vanuit media_import.py na de import):

1. Referentie: de Engelse ondertitel die met de release meekwam. Eerst een
   ingebakken tekstspoor (subrip/ass in de mkv), anders een los .en/.eng-
   bestand. Is er alleen een Engelse DVD-ondertitel (VobSub, plaatjes), dan
   leest vobsub_ocr.py die met tesseract en komt hij als .en.srt naast de
   video. PGS (Blu-ray) wordt nog niet gelezen.
2. Is er een Nederlandse .srt, dan wordt de timing vergeleken met de Engelse:
   een tijdlijn met "er staat tekst" per 0,1 s, kruiscorrelatie voor de beste
   verschuiving, ook bij omrekenen tussen 23,976/24/25 fps. Loopt de NL vast
   verschoven of op een andere framerate, dan wordt hij gecorrigeerd (het
   origineel gaat naar BACKUP_MAP). Past hij helemaal niet (andere montage),
   dan wordt hij vervangen door een vertaling van de Engelse.
3. Is er geen Nederlandse maar wel een Engelse, dan vertaalt Claude Code
   (`claude -p`, abonnement, geen API-sleutel) de Engelse. Tijdcodes worden
   niet door Claude aangeraakt: alleen de teksten gaan heen en weer, per blok
   genummerd, en een blok wordt pas gebruikt als elk nummer terugkomt.

Gebruik los:
    python3 ondertitels_nl.py VIDEO [VIDEO ...]           # alleen rapporteren
    python3 ondertitels_nl.py --uitvoeren VIDEO [...]     # echt wijzigen
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass

import numpy as np

import vobsub_ocr

CLAUDE = "/home/pi/.npm-global/bin/claude"
FFSUBSYNC = "/home/pi/scripts/venv-ffsubsync/bin/ffsubsync"
FFSUBSYNC_TIMEOUT_S = 900
AUDIO_MAX_VERSCHUIVING_S = 30   # grotere uitkomst van ffsubsync vertrouwen we niet
FFMPEG = "ffmpeg"
FFPROBE = next((p for p in ("/usr/lib/jellyfin-ffmpeg/ffprobe", "/usr/bin/ffprobe")
                if os.path.exists(p)), "ffprobe")
BACKUP_MAP = "/media/HDD/BTDownload/_ondertitels_backup"
EN_CODES = {"en", "eng"}
NL_CODES = {"nl", "nld", "dut"}
TEKST_CODECS = {"subrip", "ass", "ssa", "mov_text", "webvtt", "text"}
BEELD_CODECS = {"dvd_subtitle"}   # plaatjes; via OCR (vobsub_ocr.py) naar tekst

RESOLUTIE_S = 0.1
MAX_VERSCHUIVING_S = 120
SCHALEN = {  # omrekenen tussen framerates (NL-tijd × factor)
    "gelijk": 1.0,
    "25→23,976": 25 / (24000 / 1001),
    "23,976→25": (24000 / 1001) / 25,
    "24→23,976": 24 / (24000 / 1001),
    "23,976→24": (24000 / 1001) / 24,
    "25→24": 25 / 24,
    "24→25": 24 / 25,
}
GOED_S = 0.25          # verschuiving kleiner dan dit = synchroon
MIN_WINST = 0.05       # corrigeren alleen als de overlap minstens zoveel beter wordt
MIN_PAST = 0.70        # na correctie minstens zoveel overlap (echte films: 85-94 %)
PAST_NIET = 0.55       # zelfs de beste overlap lager → andere montage (toeval geeft ~40-50 %)
BLOK = 150             # ondertitels per vertaalverzoek
CLAUDE_TIMEOUT_S = 900


@dataclass
class Cue:
    start: float
    eind: float
    tekst: str


# ---------------------------------------------------------------- SRT

_TIJD = re.compile(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)")


def _sec(h, m, s, ms):
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")[:3]) / 1000


def lees_srt(pad: str) -> list:
    with open(pad, "rb") as f:
        ruw = f.read()
    for codering in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            tekst = ruw.decode(codering)
            break
        except UnicodeDecodeError:
            continue
    cues = []
    for blok in re.split(r"\r?\n\s*\r?\n", tekst.replace("\r\n", "\n")):
        regels = [r for r in blok.strip().split("\n")]
        for i, r in enumerate(regels[:2]):
            m = _TIJD.search(r)
            if m:
                g = m.groups()
                t = "\n".join(regels[i + 1:]).strip()
                if t:
                    cues.append(Cue(_sec(*g[:4]), _sec(*g[4:]), t))
                break
    return cues


def _tijd(s: float) -> str:
    s = max(0.0, s)
    ms = int(round(s * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def schrijf_srt(pad: str, cues: list) -> None:
    tmp = pad + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for i, c in enumerate(cues, 1):
            f.write(f"{i}\n{_tijd(c.start)} --> {_tijd(c.eind)}\n{c.tekst}\n\n")
    os.replace(tmp, pad)


# ---------------------------------------------------------------- vinden

def _talen_uit_naam(sub: str, basis: str) -> set:
    stam = os.path.splitext(os.path.basename(sub))[0]
    return {t.lower() for t in stam[len(basis):].split(".") if t} if stam.startswith(basis) else set()


def losse_subs(video: str) -> dict:
    """{'en': [paden], 'nl': [paden]} van .srt-bestanden naast de video."""
    basis = os.path.splitext(os.path.basename(video))[0]
    map_ = os.path.dirname(video)
    uit = {"en": [], "nl": []}
    for b in sorted(os.listdir(map_)):
        if not b.lower().endswith(".srt") or not b.startswith(basis):
            continue
        talen = _talen_uit_naam(b, basis)
        if {"hi", "sdh", "forced"} & talen:
            continue
        if talen & EN_CODES:
            uit["en"].append(os.path.join(map_, b))
        elif talen & NL_CODES:
            uit["nl"].append(os.path.join(map_, b))
    return uit


def ingebakken_en(video: str, doel: str) -> bool:
    """Eerste Engelse tekstondertitel uit de video naar doel (.srt). True als gelukt."""
    try:
        r = subprocess.run([FFPROBE, "-v", "quiet", "-select_streams", "s", "-show_entries",
                            "stream=index,codec_name:stream_tags=language,title:stream_disposition=forced,hearing_impaired",
                            "-of", "json", video], capture_output=True, text=True, timeout=60)
        sporen = json.loads(r.stdout or "{}").get("streams", [])
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False
    kandidaten = [s for s in sporen
                  if s.get("codec_name") in TEKST_CODECS
                  and (s.get("tags") or {}).get("language", "").lower() in EN_CODES
                  and not (s.get("disposition") or {}).get("forced")]
    # Liefst niet de SDH/doven-versie (geluidsbeschrijvingen tussen haken)
    kandidaten.sort(key=lambda s: bool((s.get("disposition") or {}).get("hearing_impaired"))
                    or "sdh" in (s.get("tags") or {}).get("title", "").lower())
    for s in kandidaten:
        try:
            subprocess.run([FFMPEG, "-v", "error", "-y", "-i", video, "-map", f"0:{s['index']}",
                            "-c:s", "srt", doel], check=True, timeout=600, capture_output=True)
            if lees_srt(doel):
                return True
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
            continue
    return False


def ocr_en(video: str, doel: str) -> bool:
    """Engelse DVD-ondertitel (plaatjes) met OCR naar doel (.srt). True als gelukt.
    Alleen als laatste redmiddel: duurt ongeveer een minuut per aflevering."""
    if not vobsub_ocr.beschikbaar():
        return False
    try:
        r = subprocess.run([FFPROBE, "-v", "quiet", "-select_streams", "s", "-show_entries",
                            "stream=index,codec_name:stream_tags=language:stream_disposition=forced",
                            "-of", "json", video], capture_output=True, text=True, timeout=60)
        sporen = json.loads(r.stdout or "{}").get("streams", [])
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False
    for s in sporen:
        if (s.get("codec_name") in BEELD_CODECS
                and (s.get("tags") or {}).get("language", "").lower() in EN_CODES
                and not (s.get("disposition") or {}).get("forced")):
            try:
                if vobsub_ocr.ocr_naar_srt(video, s["index"], doel) >= 20:
                    return True
            except (OSError, subprocess.SubprocessError, ValueError):
                continue
    return False


# ---------------------------------------------------------------- sync

def _masker(cues: list, lengte: int, schaal: float = 1.0) -> np.ndarray:
    m = np.zeros(lengte, dtype=np.float32)
    for c in cues:
        a, b = int(c.start * schaal / RESOLUTIE_S), int(c.eind * schaal / RESOLUTIE_S)
        if b > 0 and a < lengte:
            m[max(a, 0):min(b, lengte)] = 1.0
    return m


def sync_analyse(nl: list, en: list) -> dict:
    """Beste (schaal, verschuiving) om NL op EN te leggen, met overlapscores
    (0..1, overlap gedeeld door de kleinste totale tekstduur)."""
    duur = max(max(c.eind for c in nl) * 1.05, max(c.eind for c in en)) + MAX_VERSCHUIVING_S
    n = int(duur / RESOLUTIE_S) + 1
    em = _masker(en, n)
    e_som = em.sum()
    fft_n = 1 << int(np.ceil(np.log2(2 * n)))
    ef = np.fft.rfft(em, fft_n)
    max_bins = int(MAX_VERSCHUIVING_S / RESOLUTIE_S)

    def score(m, verschuiving_bins):
        noemer = min(m.sum(), e_som) or 1
        return float(np.dot(np.roll(m, verschuiving_bins), em) / noemer)

    basis = score(_masker(nl, n), 0)
    beste = {"naam": "gelijk", "schaal": 1.0, "verschuiving_s": 0.0, "score": basis}
    for naam, schaal in SCHALEN.items():
        m = _masker(nl, n, schaal)
        corr = np.fft.irfft(ef * np.conj(np.fft.rfft(m, fft_n)), fft_n)
        # corr[k] = overlap als NL k bins later komt; negatieve k achteraan
        kandidaten = np.concatenate([corr[:max_bins + 1], corr[-max_bins:]])
        k = int(np.argmax(kandidaten))
        k = k if k <= max_bins else k - len(kandidaten)
        s = score(m, k)
        if s > beste["score"] + 1e-6:
            beste = {"naam": naam, "schaal": schaal, "verschuiving_s": k * RESOLUTIE_S, "score": s}
    return {"basis": basis, **beste}


def oordeel(a: dict) -> str:
    """'synchroon', 'corrigeren', 'past_niet' of 'twijfel'."""
    klein = a["naam"] == "gelijk" and abs(a["verschuiving_s"]) <= GOED_S
    if klein or a["score"] - a["basis"] < MIN_WINST:
        return "synchroon" if a["basis"] >= MIN_PAST else ("past_niet" if a["score"] < PAST_NIET else "twijfel")
    if a["score"] >= MIN_PAST:
        return "corrigeren"
    return "past_niet" if a["score"] < PAST_NIET else "twijfel"


def pas_toe(cues: list, a: dict) -> list:
    return [Cue(c.start * a["schaal"] + a["verschuiving_s"], c.eind * a["schaal"] + a["verschuiving_s"], c.tekst)
            for c in cues]


# ---------------------------------------------------------------- tegen het geluid

def audio_sync(video: str, srt: str) -> dict | None:
    """ffsubsync: ondertitel tegen de spraak in het geluid leggen.
    {'verschuiving_s', 'schaal', 'cues'} met de gecorrigeerde cues, of None."""
    if not os.path.exists(FFSUBSYNC):
        return None
    with tempfile.TemporaryDirectory() as tmp:
        uit = os.path.join(tmp, "uit.srt")
        try:
            r = subprocess.run([FFSUBSYNC, video, "-i", srt, "-o", uit], capture_output=True,
                               text=True, timeout=FFSUBSYNC_TIMEOUT_S)
        except (OSError, subprocess.TimeoutExpired):
            return None
        log = (r.stdout or "") + (r.stderr or "")
        m_off = re.search(r"offset seconds:\s*(-?[\d.]+)", log)
        m_sch = re.search(r"framerate scale factor:\s*([\d.]+)", log)
        if r.returncode != 0 or not m_off or not os.path.exists(uit):
            return None
        return {"verschuiving_s": float(m_off.group(1)), "schaal": float(m_sch.group(1)) if m_sch else 1.0,
                "cues": lees_srt(uit)}


def corrigeer_op_geluid(video: str, srt: str, uitvoeren: bool) -> str | None:
    """Losse ondertitel op het geluid controleren; zo nodig corrigeren (origineel
    naar BACKUP_MAP). Tekst voor de melding als er iets gecorrigeerd is of
    zou worden, anders None."""
    a = audio_sync(video, srt)
    if a is None:
        return None
    klein = abs(a["verschuiving_s"]) < 0.3 and abs(a["schaal"] - 1) < 0.001
    if klein or abs(a["verschuiving_s"]) > AUDIO_MAX_VERSCHUIVING_S or len(a["cues"]) < 20:
        return None
    if uitvoeren:
        _backup(srt)
        schrijf_srt(srt, a["cues"])
    taal = "EN" if any(f".{c}." in os.path.basename(srt).lower() for c in EN_CODES) else "NL"
    sch = f", framerate ×{a['schaal']:.3f}" if abs(a["schaal"] - 1) >= 0.001 else ""
    return f"{taal} tegen het geluid {a['verschuiving_s']:+.1f} s{sch} gecorrigeerd"


# ---------------------------------------------------------------- vertalen

PROMPT = """Vertaal deze Engelse filmondertitels naar natuurlijk, gesproken Nederlands, \
zoals een professionele ondertitelaar dat doet: kort en leesbaar, spreektaal, \
jij/je tenzij de situatie formeel is, namen en eigennamen niet vertalen. \
Houd regelafbrekingen (\\n) ongeveer gelijk en de tekst niet langer dan het origineel. \
Laat opmaaktags zoals <i> en </i> staan. Context: {titel}.

Je krijgt een JSON-object {{"nummer": "tekst", ...}}. Antwoord met ALLEEN een JSON-object \
met precies dezelfde nummers en de Nederlandse tekst, zonder uitleg en zonder codeblok.

{blok}"""


def _claude(prompt: str) -> str:
    env = dict(os.environ)
    env["PATH"] = os.path.dirname(CLAUDE) + ":/usr/local/bin:/usr/bin:/bin:" + env.get("PATH", "")
    with tempfile.TemporaryDirectory() as leeg:  # geen projectinstructies inladen
        r = subprocess.run([CLAUDE, "-p", "--output-format", "text"], input=prompt, text=True,
                           capture_output=True, timeout=CLAUDE_TIMEOUT_S, cwd=leeg, env=env)
    if r.returncode != 0:
        raise RuntimeError(f"claude -p faalde ({r.returncode}): {(r.stderr or r.stdout).strip()[:200]}")
    return r.stdout


def _json_uit(tekst: str) -> dict:
    tekst = tekst.strip()
    tekst = re.sub(r"^```(?:json)?\s*|\s*```$", "", tekst)
    begin, eind = tekst.find("{"), tekst.rfind("}")
    return json.loads(tekst[begin:eind + 1])


def vertaal(cues: list, titel: str, claude=_claude) -> list:
    """Nieuwe cues met Nederlandse tekst; tijden ongewijzigd. Elk blok wordt
    hooguit twee keer geprobeerd; ontbreekt daarna een nummer, dan faalt het."""
    uit = []
    for start in range(0, len(cues), BLOK):
        deel = cues[start:start + BLOK]
        invoer = {str(i): c.tekst for i, c in enumerate(deel, 1)}
        for poging in (1, 2):
            try:
                antwoord = _json_uit(claude(PROMPT.format(titel=titel, blok=json.dumps(invoer, ensure_ascii=False))))
                if set(antwoord) == set(invoer) and all(str(v).strip() for v in antwoord.values()):
                    break
                fout = f"{len(set(invoer) - set(antwoord))} ondertitels ontbreken"
            except (ValueError, RuntimeError, subprocess.TimeoutExpired) as e:
                fout = str(e)[:150]
            if poging == 2:
                raise RuntimeError(f"vertaling blok {start // BLOK + 1}: {fout}")
        uit += [Cue(c.start, c.eind, str(antwoord[str(i)]).strip()) for i, c in enumerate(deel, 1)]
    return uit


# ---------------------------------------------------------------- per video

def _backup(pad: str) -> str:
    os.makedirs(BACKUP_MAP, exist_ok=True)
    doel = os.path.join(BACKUP_MAP, os.path.basename(pad))
    i = 1
    while os.path.exists(doel):
        doel = os.path.join(BACKUP_MAP, f"{i}.{os.path.basename(pad)}")
        i += 1
    shutil.copy2(pad, doel)
    return doel


def _titel(video: str) -> str:
    return os.path.splitext(os.path.basename(video))[0]


def _met(noot, status, tekst):
    """Melding over een EN-correctie tegen het geluid vooraan de tekst zetten."""
    return status, (tekst.replace(": ", f": {noot}; ", 1) if noot else tekst)


def verwerk(video: str, uitvoeren: bool = False, vertalen: bool = True, claude=_claude) -> tuple:
    """(status, tekst). status: synchroon, gecorrigeerd, vertaald, vervangen,
    twijfel, geen_en, overslaan, fout."""
    titel = _titel(video)
    subs = losse_subs(video)
    if not subs["nl"] and not vertalen:
        return "overslaan", f"{titel}: geen NL-ondertitel"
    with tempfile.TemporaryDirectory() as tmp:
        en_pad = os.path.join(tmp, "en.srt")
        noot = None
        if ingebakken_en(video, en_pad):
            bron = "ingebakken"
        elif subs["en"]:
            # Losse EN (vaak ook gedownload): eerst zelf tegen het geluid leggen
            en_pad, bron = subs["en"][0], os.path.basename(subs["en"][0])
            noot = corrigeer_op_geluid(video, en_pad, uitvoeren)
            if noot and not uitvoeren:   # proefrun: verder met de gecorrigeerde versie
                a = audio_sync(video, en_pad)
                en_pad = os.path.join(tmp, "en_audio.srt")
                schrijf_srt(en_pad, a["cues"])
        elif ocr_en(video, en_pad):
            # Alleen een Engelse DVD-ondertitel (plaatjes): via OCR naar tekst. Als
            # losse .en.srt bewaren, zodat Jellyfin hem als tekst toont en de OCR
            # maar één keer nodig is.
            bron = "Engelse DVD-ondertitel (OCR)"
            if uitvoeren:
                shutil.copyfile(en_pad, os.path.join(os.path.dirname(video), titel + ".en.srt"))
        elif subs["nl"]:
            # Alleen NL: die tegen het geluid leggen
            noot = corrigeer_op_geluid(video, subs["nl"][0], uitvoeren)
            if noot:
                return "gecorrigeerd", f"{titel}: {noot} (geen Engelse referentie)"
            return "synchroon", f"{titel}: NL past op het geluid (ffsubsync, geen Engelse referentie)"
        else:
            return "geen_en", f"{titel}: geen Engelse ondertitel om te vertalen"
        en = lees_srt(en_pad)
        if len(en) < 20:
            return _met(noot, "overslaan", f"{titel}: Engelse ondertitel te kort ({len(en)})")

        nl_doel = os.path.join(os.path.dirname(video), titel + ".nl.srt")
        if subs["nl"]:
            nl_pad = subs["nl"][0]
            nl = lees_srt(nl_pad)
            if len(nl) < 20:
                return _met(noot, "overslaan", f"{titel}: NL-ondertitel te kort")
            a = sync_analyse(nl, en)
            o = oordeel(a)
            detail = (f"overlap {a['basis']:.0%} → {a['score']:.0%}, {a['naam']}, "
                      f"{a['verschuiving_s']:+.1f} s (referentie: {bron})")
            if o == "synchroon":
                return _met(noot, "gecorrigeerd" if noot else "synchroon", f"{titel}: NL loopt synchroon ({a['basis']:.0%})")
            if o == "twijfel":
                return _met(noot, "twijfel", f"{titel}: NL twijfelachtig, niets gewijzigd ({detail})")
            if o == "corrigeren":
                if uitvoeren:
                    _backup(nl_pad)
                    schrijf_srt(nl_pad, pas_toe(nl, a))
                wat = a["naam"] if a["naam"] != "gelijk" else ""
                return _met(noot, "gecorrigeerd", (f"{titel}: NL verschoven {a['verschuiving_s']:+.1f} s"
                                        + (f", framerate {wat}" if wat else "")
                                        + f" (overlap {a['basis']:.0%} → {a['score']:.0%})"))
            # past niet: vervangen door vertaling
            if not vertalen:
                return _met(noot, "twijfel", f"{titel}: NL past niet bij deze versie ({detail})")
            if uitvoeren:
                nieuw = vertaal(en, titel, claude)
                _backup(nl_pad)
                os.remove(nl_pad)
                schrijf_srt(nl_doel, nieuw)
            return _met(noot, "vervangen", f"{titel}: NL paste niet ({a['score']:.0%}), vervangen door vertaling")

        if not vertalen:
            return _met(noot, "overslaan", f"{titel}: geen NL, vertalen staat uit")
        if uitvoeren:
            schrijf_srt(nl_doel, vertaal(en, titel, claude))
        return _met(noot, "vertaald", f"{titel}: NL vertaald uit het Engels ({len(en)} regels, {bron})")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("videos", nargs="+")
    ap.add_argument("--uitvoeren", action="store_true")
    ap.add_argument("--niet-vertalen", action="store_true")
    a = ap.parse_args()
    for v in a.videos:
        try:
            print(*verwerk(v, a.uitvoeren, not a.niet_vertalen), sep="\t")
        except Exception as e:
            print("fout", f"{_titel(v)}: {e}", sep="\t")


if __name__ == "__main__":
    sys.exit(main())
