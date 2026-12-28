"""
Flask webapp om de Onkyo TX-NR929 te bedienen via eISCP, inclusief
functies die de officiële app niet blootlegt (Dynamic EQ, Dynamic
Volume, MultEQ, HDMI-output, Zone 2, toon, sleep-timer, ...). Draait
standaard op poort 5050 zodat het niet botst met Domoticz (8080) of
andere services op de Pi.

Domoticz kan deze app aanroepen via een simpele HTTP GET/POST vanuit
een dzVents script, bv.:
    HTTPClient.post('http://192.168.1.151:5050/api/command/dynamic_eq_on', ...)
"""
import os
from flask import Flask, jsonify, render_template, request

from eiscp_client import (
    OnkyoEiscp,
    EiscpError,
    COMMANDS,
    STATUS_QUERIES,
    SETTABLE_PREFIXES,
    SLI_INPUTS,
    LISTENING_MODES,
)

RECEIVER_HOST = os.environ.get("ONKYO_HOST", "192.168.1.50")

app = Flask(__name__)
receiver = OnkyoEiscp(RECEIVER_HOST)

_ON_OFF = {"00": "Uit", "01": "Aan"}


def _hex_to_int(text, prefix_len):
    """Haal een 2-cijferig hex-getal na de prefix uit een antwoord, bv. 'MVL2A' -> 42."""
    try:
        return int(text[prefix_len:prefix_len + 2], 16)
    except (TypeError, ValueError, IndexError):
        return None


def _signed_decimal_to_int(text, prefix_len):
    """
    Haal een ondertekend DECIMAAL getal na de prefix, bv. 'CTL-3' -> -3.
    Andere schaal dan MVL/ZVL (hex) of TFR (teken+hex-cijfer) — live
    bevestigd tegen CTL/SWL op 2026-08-31: gewoon een normaal geheel getal.
    """
    try:
        return int(text[prefix_len:])
    except (TypeError, ValueError):
        return None


def _decode_status(raw):
    """
    Vertaalt de rauwe ISCP-antwoorden uit STATUS_QUERIES naar een leesbare
    vorm voor de UI (getallen, Aan/Uit, namen i.p.v. hex-codes), met de
    rauwe waarde er steeds naast voor wie het wil verifiëren/debuggen.
    """
    out = {}

    def raw_of(key):
        """
        Alleen een waarde teruggeven als de receiver écht antwoordde met de
        verwachte prefix. eiscp_client.send() valt bij een timeout terug op
        het laatst ontvangen pakket (ongeacht prefix) als debug-hulpmiddel —
        prima voor de raw-testbox, maar voor de gedecodeerde status willen
        we liever '–' tonen dan een ongerelateerd broadcast-pakket (bv. een
        NLS-regel) als een geldige waarde presenteren. Gebeurt vooral bij
        Zone2-queries terwijl Zone2 uit staat (geen antwoord op ZSL/ZVL).
        """
        val = raw.get(key)
        if not isinstance(val, str):
            return None
        expected_prefix = STATUS_QUERIES[key]
        return val if val.startswith(expected_prefix) else None

    pwr = raw_of("power")
    out["power"] = {"value": _ON_OFF.get(pwr[3:5]) if pwr else None, "raw": pwr}

    mute = raw_of("mute")
    out["mute"] = {"value": _ON_OFF.get(mute[3:5]) if mute else None, "raw": mute}

    adq = raw_of("dynamic_eq")
    out["dynamic_eq"] = {"value": _ON_OFF.get(adq[3:5]) if adq else None, "raw": adq}

    adv = raw_of("dynamic_vol")
    adv_map = {"00": "Uit", "01": "Licht", "02": "Gemiddeld", "03": "Zwaar"}
    out["dynamic_vol"] = {"value": adv_map.get(adv[3:5]) if adv else None, "raw": adv}

    ady = raw_of("multeq")
    ady_map = {"00": "Uit", "01": "Movie", "02": "Music"}
    out["multeq"] = {"value": ady_map.get(ady[3:5]) if ady else None, "raw": ady}

    # MVL is de rauwe ISCP-waarde (0-100), maar de receiver zelf werkt/toont
    # dit in stappen van 0,5 (protocolwaarde = 2x het weergegeven volume,
    # bv. raw 76 -> "38.0", raw 77 -> "38.5"). Zonder deze omrekening bleef
    # de UI een heel getal tonen dat pas na 2 klikken zichtbaar veranderde,
    # terwijl de receiver zelf allang wel had gereageerd.
    mvl = raw_of("volume")
    mvl_raw_int = _hex_to_int(mvl, 3) if mvl else None
    out["volume"] = {
        "value": (mvl_raw_int / 2.0) if mvl_raw_int is not None else None,
        "max": 50.0,
        "raw": mvl,
    }

    sli = raw_of("input")
    sli_code = sli[3:5] if sli else None
    out["input"] = {"value": SLI_INPUTS.get(sli_code, sli_code), "raw": sli}

    # LMD is een DSP-modus-CODE, geen vaste naam — dezelfde code kan op het
    # front display verschillende namen krijgen afhankelijk van het
    # binnenkomende signaal (bv. code 80 = "PLIIx Movie" bij het ene
    # signaal, maar iets anders bij een ander signaal). Onze statische
    # LISTENING_MODES-tabel is dus een educated guess, geen waarheid.
    # "value" wordt hieronder, na het uitlezen van IFA, overschreven met de
    # ECHTE naam die de receiver zelf momenteel toont — "code_guess" blijft
    # als transparante fallback staan voor als IFA niets teruggeeft.
    lmd = raw_of("listening_mode")
    lmd_code = lmd[3:5] if lmd else None
    lmd_code_guess = LISTENING_MODES.get(lmd_code, lmd_code)
    out["listening_mode"] = {"value": lmd_code_guess, "code_guess": lmd_code_guess, "raw": lmd}

    slp = raw_of("sleep")
    slp_min = _hex_to_int(slp, 3) if slp else None
    out["sleep"] = {
        "value": "Uit" if slp_min == 0 else (f"{slp_min} min" if slp_min is not None else None),
        "raw": slp,
    }

    hdo = raw_of("hdmi_out")
    hdo_map = {"00": "Analoog", "01": "Main", "02": "Sub", "03": "Beide"}
    out["hdmi_out"] = {"value": hdo_map.get(hdo[3:5]) if hdo else None, "raw": hdo}

    tfr = raw_of("tone")  # bv. 'TFRB00T00' -> bass 00, treble 00
    bass_val = treble_val = None
    if tfr and "B" in tfr and "T" in tfr:
        try:
            b_part = tfr.split("B", 1)[1].split("T", 1)[0]
            t_part = tfr.rsplit("T", 1)[1]
            bass_val = int(b_part, 16) if not b_part.startswith(("+", "-")) else int(b_part[1:], 16) * (
                -1 if b_part[0] == "-" else 1
            )
            treble_val = int(t_part, 16) if not t_part.startswith(("+", "-")) else int(t_part[1:], 16) * (
                -1 if t_part[0] == "-" else 1
            )
        except (ValueError, IndexError):
            pass
    out["tone"] = {"bass": bass_val, "treble": treble_val, "raw": tfr}

    zpw = raw_of("zone2_power")
    out["zone2_power"] = {"value": _ON_OFF.get(zpw[3:5]) if zpw else None, "raw": zpw}

    zvl = raw_of("zone2_volume")
    zvl_raw_int = _hex_to_int(zvl, 3) if zvl else None
    out["zone2_volume"] = {
        "value": (zvl_raw_int / 2.0) if zvl_raw_int is not None else None,
        "max": 50.0,
        "raw": zvl,
    }

    zmt = raw_of("zone2_mute")
    out["zone2_mute"] = {"value": _ON_OFF.get(zmt[3:5]) if zmt else None, "raw": zmt}

    zsl = raw_of("zone2_input")
    zsl_code = zsl[3:5] if zsl else None
    out["zone2_input"] = {"value": SLI_INPUTS.get(zsl_code, zsl_code), "raw": zsl}

    # IFA: bitstroom-info van de huidige bron (formaat, sample-rate, kanalen).
    # Bij Netwerk/Chromecast-streams zijn deze velden vaak leeg (de bron geeft
    # geen codec-info door) — pas echt gevuld bij bv. een schijfje met Dolby/DTS.
    ifa = raw_of("audio_info")
    ifa_listening_mode = None
    if ifa:
        parts = ifa[3:].split(",")
        parts += [""] * (6 - len(parts))
        ifa_listening_mode = parts[4] or None
        out["audio_info"] = {
            "input_port": parts[0] or None,
            "format": parts[1] or None,
            "sample_rate": parts[2] or None,
            "input_channels": parts[3] or None,
            "output_channels": parts[5] or None,
            "raw": ifa,
        }
    else:
        out["audio_info"] = {"input_port": None, "format": None, "sample_rate": None,
                              "input_channels": None, "output_channels": None, "raw": ifa}

    # De écht actieve naam (uit IFA) heeft voorrang boven onze code_guess —
    # zie toelichting bij de LMD-decodering hierboven.
    if ifa_listening_mode:
        out["listening_mode"]["value"] = ifa_listening_mode

    # IFV: video-info van de huidige bron (resolutie/framerate, beeldmodus).
    ifv = raw_of("video_info")
    if ifv:
        parts = ifv[3:].split(",")
        parts += [""] * (9 - len(parts))
        out["video_info"] = {
            "input_res": parts[1] or None,
            "output_res": parts[5] or None,
            "picture_mode": parts[8] or None,
            "raw": ifv,
        }
    else:
        out["video_info"] = {"input_res": None, "output_res": None, "picture_mode": None, "raw": ifv}

    # TUN: tuner-frequentie, alleen zinvol als input daadwerkelijk Tuner is.
    # FM/AM zijn niet uit elkaar te houden puur op basis van dit antwoord —
    # we tonen 'm daarom alleen als FM-MHz-schatting (÷100) wanneer op Tuner.
    tun = raw_of("tuner_freq")
    tun_val = None
    if tun and (raw.get("input") or "") == "SLI26":
        digits = tun[3:]
        if digits.isdigit():
            tun_val = f"{int(digits) / 100:.2f} MHz (FM, aanname)"
    out["tuner_freq"] = {"value": tun_val, "raw": tun}

    # CTL/SWL: kanaalniveau-trim in stappen van 0,5dB (raw/2 = echte dB).
    ctl = raw_of("center_level")
    ctl_raw_int = _signed_decimal_to_int(ctl, 3) if ctl else None
    out["center_level"] = {
        "value": (ctl_raw_int / 2.0) if ctl_raw_int is not None else None,
        "raw": ctl,
    }

    swl = raw_of("sub_level")
    swl_raw_int = _signed_decimal_to_int(swl, 3) if swl else None
    out["sub_level"] = {
        "value": (swl_raw_int / 2.0) if swl_raw_int is not None else None,
        "raw": swl,
    }

    # PMB (Phase Matching Bass): lijnt de faseresponse van de subwoofer af op
    # die van de hoofdspeakers, zodat lage tonen die via beide paden komen
    # elkaar versterken i.p.v. deels uitdoven — geeft strakkere, minder
    # "wollige" bas. MOT (Music Optimizer): compenseert verlies door lossy
    # compressie (mp3/streaming) door het signaal te herstellen/verrijken.
    pmb = raw_of("phase_matching_bass")
    out["phase_matching_bass"] = {"value": _ON_OFF.get(pmb[3:5]) if pmb else None, "raw": pmb}

    mot = raw_of("music_optimizer")
    out["music_optimizer"] = {"value": _ON_OFF.get(mot[3:5]) if mot else None, "raw": mot}

    return out


@app.route("/")
def index():
    return render_template(
        "index.html",
        sli_inputs=SLI_INPUTS,
        listening_modes=LISTENING_MODES,
    )


@app.route("/api/status")
def status():
    # Kortere timeout dan de default (3s): bij status pollen we ~15 velden
    # ACHTER ELKAAR over dezelfde verbinding, en sommige (bv. ZSL/ZVL
    # terwijl Zone2 uit staat) krijgen structureel gewoon geen antwoord —
    # met de volle timeout duwt dat één statuspoll zomaar naar 5-9s. Een
    # geldig antwoord komt in de praktijk vrijwel meteen; 1.2s is ruim
    # genoeg voor een écht antwoord en voorkomt dat structureel-stille
    # velden de hele pagina laten hangen.
    raw = {}
    for name, prefix in STATUS_QUERIES.items():
        try:
            raw[name] = receiver.query(prefix, timeout=1.2)
        except (OSError, EiscpError) as exc:
            raw[name] = f"error: {exc}"
    return jsonify(_decode_status(raw))


@app.route("/api/command/<name>", methods=["POST"])
def command(name):
    if name not in COMMANDS:
        return jsonify({"ok": False, "error": f"unknown command '{name}'"}), 400
    try:
        reply = receiver.send(COMMANDS[name])
        return jsonify({"ok": True, "reply": reply})
    except (OSError, EiscpError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502


@app.route("/api/set/<prefix>/<value>", methods=["POST"])
def set_value(prefix, value):
    """
    Generieke 'prefix+waarde'-commando's voor functies met een instelbare
    waarde (volume, input, listening mode, sleep-timer, toon, zone2...)
    i.p.v. een vaste aan/uit-knop. Prefix moet in de whitelist staan —
    dit is dus geen open passthrough (die bestaat apart via /api/raw).
    """
    if prefix not in SETTABLE_PREFIXES:
        return jsonify({"ok": False, "error": f"prefix '{prefix}' niet toegestaan"}), 400
    try:
        reply = receiver.send(f"{prefix}{value}")
        return jsonify({"ok": True, "reply": reply})
    except (OSError, EiscpError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502


@app.route("/api/raw/<cmd>", methods=["POST"])
def raw_command(cmd):
    """Stuur een willekeurig ISCP-commando, bv. voor testen (ADQQSTN, MVL45, ...)."""
    try:
        reply = receiver.send(cmd)
        return jsonify({"ok": True, "reply": reply})
    except (OSError, EiscpError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5050, debug=False)
