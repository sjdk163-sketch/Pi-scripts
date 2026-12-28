#!/usr/bin/env python3
"""
fix_audio.py

Controleert film- en seriebestanden op meerdere audiosporen en behoudt alleen
de voorkeurstaal via streamcopy (geen kwaliteitsverlies, geen re-encode).
Zo kan Jellyfin op de Pi5 Direct Play/remux doen i.p.v. zwaar te transcoderen.

Slim: houdt een state-bestand bij (JSON). Elk gecontroleerd bestand wordt
geregistreerd op pad + grootte + wijzigingsdatum. Bij een volgende run worden
reeds gecontroleerde, ongewijzigde bestanden overgeslagen - alleen nieuwe of
gewijzigde bestanden worden opnieuw bekeken.

Gebruik:
    Dry run (controleert en toont, wijzigt niets, vult wel de state niet):
        python3 fix_audio.py

    Echt verwerken:
        python3 fix_audio.py --execute

    Andere mappen / opties:
        python3 fix_audio.py --dirs /media/HDD/Films /media/HDD/Series --execute
        python3 fix_audio.py --langs eng en nld nl --execute
        python3 fix_audio.py --recheck-all --execute   # negeer state, controleer alles opnieuw

Vereist: ffprobe en ffmpeg (sudo apt install ffmpeg), python3
"""

import os
import re
import sys
import json
import subprocess
import argparse
import datetime

# ==== STANDAARDINSTELLINGEN (via argumenten te overschrijven) ====
DEFAULT_DIRS = ["/media/HDD/Films", "/media/HDD/Series"]
DEFAULT_LANGS = ["eng", "en", "nld", "nl", "dut"]
STATE_FILE = os.path.expanduser("~/.fix_audio_state.json")
LOG_DIR = os.path.expanduser("~/logs")
FFMPEG_TIMEOUT_PER_GB = 60  # seconden per GB; vangnet tegen vastlopers
FFMPEG_TIMEOUT_MIN = 600    # minimaal 10 minuten per bestand
VIDEO_EXTENSIONS = {".mkv", ".mp4", ".avi", ".m4v", ".mov", ".ts", ".m2ts", ".wmv"}
# ================================================================

log_file_handle = None


def log(msg):
    line = "[" + datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S") + "] " + msg
    print(line, flush=True)
    if log_file_handle:
        log_file_handle.write(line + "\n")
        log_file_handle.flush()


def load_state():
    if os.path.isfile(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            log("WAARSCHUWING: state-bestand onleesbaar, begin met lege state")
    return {}


def save_state(state):
    tmp = STATE_FILE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
        os.replace(tmp, STATE_FILE)
    except OSError as e:
        log("FOUT bij opslaan state: " + str(e))


def file_signature(path):
    """Grootte + mtime als vingerafdruk om wijzigingen te detecteren."""
    st = os.stat(path)
    return {"size": st.st_size, "mtime": int(st.st_mtime)}


def already_processed(path, state):
    """True als het bestand al gecontroleerd is en niet is gewijzigd sinds toen."""
    rec = state.get(path)
    if not rec:
        return False
    try:
        sig = file_signature(path)
    except OSError:
        return False
    return rec.get("size") == sig["size"] and rec.get("mtime") == sig["mtime"]


def get_audio_streams(path):
    """Retourneert lijst van (relatieve audio-index, taal, ffprobe-stream) of None bij leesfout."""
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_streams", path],
            capture_output=True, text=True, timeout=120,
        )
    except (subprocess.TimeoutExpired, OSError) as e:
        log("  FOUT: ffprobe faalde: " + str(e))
        return None

    if result.returncode != 0 or not result.stdout:
        return None

    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None

    audio = []
    idx = 0
    for s in data.get("streams", []):
        if s.get("codec_type") == "audio":
            lang = s.get("tags", {}).get("language", "und")
            audio.append((idx, lang, s))
            idx += 1
    return audio


LOSSLESS = {"truehd", "flac", "alac", "mlp"}


def _tags(s):
    return {k.lower(): str(v) for k, v in (s.get("tags") or {}).items()}


def is_commentaar(s):
    titel = _tags(s).get("title", "").lower()
    return bool((s.get("disposition") or {}).get("comment")) or "comment" in titel


def is_atmos(s):
    tekst = ((s.get("profile") or "") + " " + _tags(s).get("title", "")).lower()
    return "atmos" in tekst or "dts:x" in tekst or "dts-x" in tekst


def bitrate(s):
    for waarde in [s.get("bit_rate")] + [v for k, v in _tags(s).items() if k.startswith("bps")]:
        try:
            return int(waarde)
        except (TypeError, ValueError):
            continue
    return 0


# Wat de Jellyfin-app op de Samsung-tv direct afspeelt (en via eARC doorgeeft
# aan de Denon). TrueHD en DTS kan de tv niet: dan zet Jellyfin het geluid live
# om en haperen grote bestanden (daarvoor is dit script ooit gemaakt).
TV_DIRECT = {"eac3", "ac3", "aac"}


def kwaliteit(s):
    """Sorteersleutel, hoger = beter:
    1. E-AC-3 Atmos (direct af te spelen, Atmos komt aan op de Denon)
    2. E-AC-3 / AC-3 (direct af te spelen), dan AAC
    3. pas als er niets direct af te spelen is: Atmos/DTS:X > lossless > rest
    binnen een klasse: meeste kanalen, dan hoogste bitrate."""
    codec = (s.get("codec_name") or "").lower()
    profiel = (s.get("profile") or "").lower()
    lossless = codec in LOSSLESS or codec.startswith("pcm_") or (codec == "dts" and "ma" in profiel)
    if codec == "eac3" and is_atmos(s):
        klasse = 6
    elif codec in ("eac3", "ac3"):
        klasse = 5
    elif codec in TV_DIRECT:
        klasse = 4
    elif is_atmos(s):
        klasse = 3
    elif lossless:
        klasse = 2
    else:
        klasse = 1
    return (klasse, int(s.get("channels") or 0), bitrate(s))


def omschrijving(s):
    codec = (s.get("codec_name") or "?").lower()
    naam = {"truehd": "TrueHD", "eac3": "E-AC-3", "ac3": "AC-3", "dts": "DTS", "aac": "AAC",
            "flac": "FLAC", "opus": "Opus", "mp3": "MP3"}.get(codec, codec)
    if codec == "dts" and "ma" in (s.get("profile") or "").lower():
        naam = "DTS-HD MA"
    kanalen = int(s.get("channels") or 0)
    layout = {1: "1.0", 2: "2.0", 6: "5.1", 8: "7.1"}.get(kanalen, f"{kanalen}ch")
    m = re.search(r"\b(\d\.\d(?:\.\d)?)\b", _tags(s).get("title", ""))
    if m:
        layout = m.group(1)
    return f"{naam}{' Atmos' if is_atmos(s) else ''} {layout}" + (" commentaar" if is_commentaar(s) else "")


def choose_audio_index(audio_streams, preferred_langs):
    """Beste spoor in de eerste voorkeurstaal die voorkomt (geen commentaarspoor);
    beste = wat de tv direct afspeelt (E-AC-3 Atmos > E-AC-3/AC-3 > AAC), anders
    TrueHD Atmos/DTS:X > lossless > rest; daarbinnen meeste kanalen, hoogste bitrate.
    Geen voorkeurstaal aanwezig: beste spoor van allemaal."""
    def beste(kandidaten):
        zonder = [a for a in kandidaten if not is_commentaar(a[2])] or kandidaten
        return max(zonder, key=lambda a: (kwaliteit(a[2]), -a[0]))
    for pref in preferred_langs:
        kandidaten = [a for a in audio_streams if a[1].lower() == pref.lower()]
        if kandidaten:
            idx, lang, s = beste(kandidaten)
            return idx, f"{lang}, {omschrijving(s)}"
    idx, lang, s = beste(audio_streams)
    return idx, f"{lang}, {omschrijving(s)} (geen voorkeurstaal)"


def remux_single_audio(path, audio_index):
    """Remuxt bestand naar 1 audiospoor via streamcopy. Vervangt origineel bij succes."""
    base, ext = os.path.splitext(path)
    tmp = base + ".tmp" + ext
    timeout = max(FFMPEG_TIMEOUT_MIN, os.path.getsize(path) // 10**9 * FFMPEG_TIMEOUT_PER_GB)
    log("  Remux (" + str(os.path.getsize(path) // 10**9) + " GB, tijdslimiet " + str(timeout) + "s)")
    cmd = [
        "ffmpeg", "-y", "-nostdin", "-i", path,
        "-map", "0:v", "-map", "0:a:" + str(audio_index), "-map", "0:s?",
        "-c", "copy", tmp,
    ]
    try:
        with open(os.devnull, "rb") as devnull:
            result = subprocess.run(
                cmd, stdin=devnull,
                stdout=(log_file_handle or subprocess.DEVNULL),
                stderr=subprocess.STDOUT,
                timeout=timeout,
            )
    except subprocess.TimeoutExpired:
        log("  FOUT: ffmpeg timeout na " + str(timeout) + "s, origineel NIET aangeraakt")
        if os.path.exists(tmp):
            os.remove(tmp)
        return False
    except OSError as e:
        log("  FOUT: ffmpeg kon niet starten: " + str(e))
        if os.path.exists(tmp):
            os.remove(tmp)
        return False

    if result.returncode == 0 and os.path.exists(tmp) and os.path.getsize(tmp) > 0:
        os.replace(tmp, path)
        return True
    else:
        log("  FOUT: ffmpeg remux mislukt (returncode " + str(result.returncode) + "), origineel NIET aangeraakt")
        if os.path.exists(tmp):
            os.remove(tmp)
        return False


def iter_video_files(dirs):
    for d in dirs:
        if not os.path.isdir(d):
            log("WAARSCHUWING: map niet gevonden, overslaan: " + d)
            continue
        for root, _dirs, files in os.walk(d):
            for name in sorted(files):
                if os.path.splitext(name)[1].lower() in VIDEO_EXTENSIONS:
                    yield os.path.join(root, name)


def main():
    global log_file_handle

    parser = argparse.ArgumentParser(description="Fix meerdere audiosporen in film-/seriebestanden")
    parser.add_argument("--dirs", nargs="+", default=DEFAULT_DIRS, help="Mappen om te scannen")
    parser.add_argument("--langs", nargs="+", default=DEFAULT_LANGS, help="Voorkeurstalen in volgorde")
    parser.add_argument("--execute", action="store_true", help="Daadwerkelijk verwerken (anders dry run)")
    parser.add_argument("--recheck-all", action="store_true", help="Negeer state, controleer alles opnieuw")
    args = parser.parse_args()

    os.makedirs(LOG_DIR, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = os.path.join(LOG_DIR, "fix_audio_" + stamp + ".log")
    log_file_handle = open(log_path, "w", encoding="utf-8")

    log("=== Start fix_audio ===")
    log("Mappen:  " + ", ".join(args.dirs))
    log("Talen:   " + ", ".join(args.langs))
    log("Modus:   " + ("ECHT VERWERKEN" if args.execute else "DRY RUN (geen wijzigingen)"))
    log("State:   " + STATE_FILE + ("  (genegeerd: recheck-all)" if args.recheck_all else ""))
    log("-" * 70)

    state = {} if args.recheck_all else load_state()

    total = 0
    skipped_state = 0
    single_audio = 0
    to_fix = 0
    fixed = 0
    errors = 0
    unreadable = 0

    for path in iter_video_files(args.dirs):
        total += 1

        if not args.recheck_all and already_processed(path, state):
            skipped_state += 1
            continue

        log("--- Controleer: " + path)
        audio = get_audio_streams(path)

        if audio is None:
            log("  FOUT: onleesbaar, overslaan (niet naar state)")
            unreadable += 1
            continue

        if len(audio) <= 1:
            log("  OK: " + str(len(audio)) + " audiospoor, geen actie")
            single_audio += 1
            # markeer als gecontroleerd zodat het niet opnieuw wordt bekeken
            if args.execute:
                try:
                    state[path] = file_signature(path)
                except OSError:
                    pass
            continue

        langs_str = ", ".join(str(i) + ":" + l + " " + omschrijving(st) for i, l, st in audio)
        log("  " + str(len(audio)) + " audiosporen gevonden -> " + langs_str)
        chosen_idx, chosen_lang = choose_audio_index(audio, args.langs)
        log("  Gekozen audiospoor index " + str(chosen_idx) + " (" + chosen_lang + ")")
        to_fix += 1

        if not args.execute:
            log("  DRY RUN: zou remuxen naar audiospoor " + str(chosen_idx))
            continue

        if remux_single_audio(path, chosen_idx):
            log("  SUCCES: geremuxt naar 1 audiospoor")
            fixed += 1
            try:
                state[path] = file_signature(path)  # nieuwe grootte/mtime na remux
            except OSError:
                pass
        else:
            errors += 1

    if args.execute:
        save_state(state)

    log("-" * 70)
    log("Totaal video's:        " + str(total))
    log("Overgeslagen (state):  " + str(skipped_state))
    log("1 audiospoor (OK):     " + str(single_audio))
    log("Meerdere audiosporen:  " + str(to_fix))
    log("Daadwerkelijk gefixt:  " + str(fixed))
    log("Onleesbaar:            " + str(unreadable))
    log("Fouten:                " + str(errors))
    log("Log: " + log_path)

    if not args.execute:
        log("")
        log("Dit was een DRY RUN. Er is niets gewijzigd en de state is niet bijgewerkt.")
        log("Als het klopt: python3 fix_audio.py --execute")

    log_file_handle.close()


if __name__ == "__main__":
    main()
