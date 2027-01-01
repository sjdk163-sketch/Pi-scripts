"""
Flask webapp om de Denon AVC-A10H te bedienen via het telnet-protocol
(poort 23), naar het voorbeeld van Onkyo_Control. Toont de status
(bron, volume, surround-modus, inkomend signaal, Audyssey, kanaalniveaus,
zones) en bedient de functies die de HEOS-app niet of diep weggestopt
heeft. Draait op poort 5051, naast Onkyo_Control (5050).

Domoticz kan deze app aanroepen via een simpele HTTP POST, bv.:
    POST http://192.168.1.151:5051/api/command/power_on
    POST http://192.168.1.151:5051/api/send   {"cmd": "SIBD"}
"""

import logging
import os
import re
import threading
import time
from typing import Optional

import requests
from flask import Flask, jsonify, render_template, request

import denon_gebruik
from denon_client import DenonError, DenonTelnet, last_with_prefix

RECEIVER_HOST = os.environ.get("DENON_HOST", "192.168.1.7")
# Vangnet tegen een per ongeluk volle slider: 70 op de Denon-schaal = -10 dB.
VOLUME_MAX = float(os.environ.get("DENON_VOLUME_MAX", "70"))
INPUTS_CACHE_S = 600

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("denon")

app = Flask(__name__)
receiver = DenonTelnet(RECEIVER_HOST)

# Bronnen die niet in SSFUN staan maar wel kiesbaar zijn.
EXTRA_INPUTS = {"NET": "HEOS Music", "BT": "Bluetooth"}

SURROUND_MODES = [
    "AUTO", "MOVIE", "MUSIC", "GAME", "DIRECT", "PURE DIRECT", "STEREO",
    "MCH STEREO", "DOLBY SURROUND", "DTS NEURAL:X", "AURO3D", "VIRTUAL",
]

# Vaste commando's (handig voor Domoticz en de knoppen in de UI).
COMMANDS = {
    "power_on": "PWON",
    "power_off": "PWSTANDBY",
    "mute_on": "MUON",
    "mute_off": "MUOFF",
    "volume_up": "MVUP",
    "volume_down": "MVDOWN",
    "dynamic_eq_on": "PSDYNEQ ON",
    "dynamic_eq_off": "PSDYNEQ OFF",
    "zone2_on": "Z2ON",
    "zone2_off": "Z2OFF",
    "zone3_on": "Z3ON",
    "zone3_off": "Z3OFF",
}

# Toegestane commando's voor /api/send (geen open passthrough; die is /api/raw).
ALLOWED = [re.compile(p) for p in (
    r"PW(ON|STANDBY)", r"ZM(ON|OFF)", r"MU(ON|OFF)", r"MV(UP|DOWN|\d{2,3})",
    r"SI[A-Z0-9/]+", r"MS[A-Z0-9 :.]+", r"SLP(OFF|\d{3})", r"ECO(ON|OFF|AUTO)",
    r"STBY(OFF|15M|30M|60M)", r"DIM (BRI|DIM|DAR|OFF|SEL)",
    r"PSDYNEQ (ON|OFF)", r"PSDYNVOL (OFF|LIT|MED|HEV)",
    r"PSMULTEQ:(AUDYSSEY|BYP\.LR|FLAT|OFF)", r"PSREFLEV (0|5|10|15)",
    r"PSDRC (AUTO|LOW|MID|HI|OFF)", r"PSLFE \d{2}", r"PSTONE CTRL (ON|OFF)",
    r"PS(BAS|TRE) \d{2}", r"CV(FL|FR|C|SW|SL|SR) \d{2,3}", r"PSCES (ON|OFF)",
    r"PSNEURAL (ON|OFF)", r"PSLOM (ON|OFF)", r"PSCINEMA EQ\.(ON|OFF)",
    r"PSRSTR (OFF|LOW|MED|HI)", r"PSDEH (OFF|LOW|MED|HIGH)", r"VSMONI(AUTO|1|2)",
    r"Z[23](ON|OFF|UP|DOWN|MUON|MUOFF|\d{2}|SOURCE|[A-Z0-9/]+)",
)]

_ON_OFF = {"ON": "Aan", "OFF": "Uit"}
_inputs_cache = {"ts": 0.0, "inputs": {}}


def _vol(text: Optional[str]) -> Optional[float]:
    """'57' -> 57.0, '575' -> 57.5 (Denon-schaal 0-98, 80 = 0 dB)."""
    if not text or not text.isdigit():
        return None
    return int(text[:2]) + (0.5 if len(text) == 3 and text[2] == "5" else 0.0)


def _level(text: Optional[str]) -> Optional[float]:
    """Niveau rond 50 = 0 dB: '52' -> +2.0, '475' -> -2.5."""
    v = _vol(text.strip() if text else None)
    return None if v is None else v - 50.0


def _volume_ok(cmd: str) -> bool:
    m = re.fullmatch(r"(?:MV|Z[23])(\d{2,3})", cmd)
    return m is None or (_vol(m.group(1)) or 0) <= VOLUME_MAX


def _inputs() -> dict:
    """Bronnen met hun (hernoemde) naam uit de receiver, verborgen bronnen weg."""
    if time.time() - _inputs_cache["ts"] < INPUTS_CACHE_S and _inputs_cache["inputs"]:
        return _inputs_cache["inputs"]
    lines = receiver.exchange(["SSFUN ?", "SSSOD ?"], settle=0.8)
    names, hidden = {}, set()
    for ln in lines:
        if ln.startswith("SSFUN") and ln != "SSFUN END":
            code, _, name = ln[5:].partition(" ")
            names[code] = name.strip() or code
        elif ln.startswith("SSSOD") and ln.endswith(" DEL"):
            hidden.add(ln[5:].split(" ")[0])
    inputs = {c: n for c, n in names.items() if c not in hidden}
    for code, name in EXTRA_INPUTS.items():
        if code not in hidden:
            inputs.setdefault(code, name)
    if inputs:
        _inputs_cache.update(ts=time.time(), inputs=inputs)
    return inputs


def _zone(lines: list, z: str, inputs: dict) -> dict:
    power = volume = source = None
    for ln in lines:
        if not ln.startswith(z) or ln.startswith(z + "MU") or ln.startswith(z + "CS"):
            continue
        val = ln[len(z):]
        if val in ("ON", "OFF"):
            power = _ON_OFF[val]
        elif val.isdigit():
            volume = _vol(val)
        elif val:
            source = "Volgt hoofdzone" if val == "SOURCE" else inputs.get(val, val)
    mute = last_with_prefix(lines, z + "MU")
    return {"power": power, "volume": volume, "source": source,
            "mute": _ON_OFF.get(mute or "")}


def _decode(lines: list, inputs: dict) -> dict:
    get = lambda p: last_with_prefix(lines, p)  # noqa: E731
    mv = next((ln[2:] for ln in reversed(lines)
               if ln.startswith("MV") and ln[2:].isdigit()), None)
    mvmax = get("MVMAX ")
    si = get("SI")
    volume = _vol(mv)
    cv = {}
    for ln in lines:
        if ln.startswith("CV") and ln != "CVEND" and " " in ln:
            ch, _, val = ln[2:].partition(" ")
            cv[ch] = _level(val)
    out = {
        "power": {"PWON": "Aan", "PWSTANDBY": "Uit"}.get("PW" + (get("PW") or "")),
        "main_zone": _ON_OFF.get(get("ZM") or ""),
        "mute": _ON_OFF.get(get("MU") or ""),
        "volume": volume,
        "volume_db": None if volume is None else volume - 80.0,
        "volume_max": min(VOLUME_MAX, _vol(mvmax) or 98.0),
        "input": si,
        "input_name": inputs.get(si or "", si),
        "surround": next((ln[2:] for ln in reversed(lines)
                          if ln.startswith("MS") and not ln.startswith("MSQUICK")), None),
        "signal": (get("SYSDA") or get("SYSMI") or "").strip() or None,
        "sample_rate": get("SSINFAISFSV "),
        "video_in": (get("SSINFSIGRES I") or "").strip("- ") or None,
        "video_out": (get("SSINFSIGRES O") or "").strip("- ") or None,
        "sleep": None,
        "eco": {"ON": "Aan", "OFF": "Uit", "AUTO": "Auto"}.get(get("ECO") or ""),
        "auto_standby": {"OFF": "Uit"}.get(get("STBY") or "", (get("STBY") or "").lower() or None),
        "dimmer": {"BRI": "Helder", "DIM": "Gedimd", "DAR": "Donker", "OFF": "Uit"}.get(get("DIM ") or ""),
        "dynamic_eq": _ON_OFF.get(get("PSDYNEQ ") or ""),
        "dynamic_vol": {"OFF": "Uit", "LIT": "Licht", "MED": "Gemiddeld", "HEV": "Zwaar"}.get(
            get("PSDYNVOL ") or ""),
        "multeq": {"AUDYSSEY": "Reference", "BYP.LR": "L/R Bypass", "FLAT": "Flat",
                   "MANUAL": "Handmatig", "OFF": "Uit"}.get(get("PSMULTEQ:") or ""),
        "ref_level": get("PSREFLEV "),
        "drc": {"AUTO": "Auto", "LOW": "Laag", "MID": "Midden", "HI": "Hoog", "OFF": "Uit"}.get(
            get("PSDRC ") or ""),
        "lfe": None,
        "tone_ctrl": _ON_OFF.get(get("PSTONE CTRL ") or ""),
        "bass": _level(get("PSBAS ")),
        "treble": _level(get("PSTRE ")),
        "channels": cv,
        "center_spread": _ON_OFF.get(get("PSCES ") or ""),
        "dirac": _ON_OFF.get(get("PSDIRAC ") or "", get("PSDIRAC ")),
        "neural_x": _ON_OFF.get(get("PSNEURAL ") or ""),
        "loudness_mgmt": _ON_OFF.get(get("PSLOM ") or ""),
        "cinema_eq": _ON_OFF.get(get("PSCINEMA EQ.") or ""),
        "restorer": {"OFF": "Uit", "LOW": "Laag", "MED": "Midden", "HI": "Hoog"}.get(get("PSRSTR ") or ""),
        "audio_delay_ms": int(get("PSDEL ")) if (get("PSDEL ") or "").isdigit() else None,
        "dialog": {"OFF": "Uit", "LOW": "Laag", "MED": "Midden", "HIGH": "Hoog"}.get(get("PSDEH ") or ""),
        "hdmi_monitor": {"AUTO": "Auto", "1": "Out 1", "2": "Out 2"}.get(get("VSMONI") or ""),
        "zone2": _zone(lines, "Z2", inputs),
        "zone3": _zone(lines, "Z3", inputs),
    }
    slp = get("SLP")
    out["sleep"] = "Uit" if slp == "OFF" else (f"{int(slp)} min" if slp and slp.isdigit() else None)
    lfe = get("PSLFE ")
    out["lfe"] = -int(lfe) if lfe and lfe.isdigit() else None
    return out


@app.route("/")
def index():
    try:
        inputs = _inputs()
    except DenonError as exc:
        log.warning("Bronnen ophalen mislukt: %s", exc)
        inputs = dict(EXTRA_INPUTS)
    return render_template("index.html", inputs=inputs, surround_modes=SURROUND_MODES,
                           host=RECEIVER_HOST)


@app.route("/api/status")
def status():
    try:
        inputs = _inputs()
        lines = receiver.status_lines()
    except DenonError as exc:
        log.warning("Status mislukt: %s", exc)
        return jsonify({"ok": False, "error": str(exc)}), 502
    out = _decode(lines, inputs)
    out["ok"] = True
    if request.args.get("debug"):
        out["raw"] = lines
    return jsonify(out)


def _do(cmd: str):
    if not _volume_ok(cmd):
        return jsonify({"ok": False, "error": f"volume boven het maximum ({VOLUME_MAX:g})"}), 400
    try:
        reply = receiver.send(cmd)
    except DenonError as exc:
        log.warning("Commando %r mislukt: %s", cmd, exc)
        return jsonify({"ok": False, "error": str(exc)}), 502
    log.info("Commando %r -> %s", cmd, reply)
    return jsonify({"ok": True, "cmd": cmd, "reply": reply})


@app.route("/api/command/<name>", methods=["POST"])
def command(name: str):
    if name not in COMMANDS:
        return jsonify({"ok": False, "error": f"onbekend commando '{name}'"}), 400
    return _do(COMMANDS[name])


@app.route("/api/send", methods=["POST"])
def send():
    """Commando uit de whitelist (ALLOWED), als JSON {"cmd": "..."}."""
    cmd = str((request.get_json(silent=True) or {}).get("cmd", "")).strip()
    if not any(p.fullmatch(cmd) for p in ALLOWED):
        return jsonify({"ok": False, "error": f"commando '{cmd}' niet toegestaan"}), 400
    return _do(cmd)


@app.route("/api/raw", methods=["POST"])
def raw():
    """Willekeurig telnet-commando (testen), als JSON {"cmd": "PSDYNEQ ?"}."""
    cmd = str((request.get_json(silent=True) or {}).get("cmd", "")).strip()
    if not cmd or len(cmd) > 64 or not cmd.isascii():
        return jsonify({"ok": False, "error": "ongeldig commando"}), 400
    return _do(cmd)


# ============================================================
# Domoticz-koppeling: lichte status (aan/uit, demping, bron, volume) periodiek
# naar Domoticz. Alleen bij verandering, zodat het Domoticz-log de echte
# aan/uit-momenten bevat. Loopt via dezelfde receiver-lock: nooit een tweede
# telnetverbinding. Bediening vanuit Domoticz: scripts/denon.sh -> /api/command.
# ============================================================
DOMOTICZ_URL = os.environ.get("DOMOTICZ_URL", "http://192.168.1.151:8080/json.htm")
DZ_POWER_IDX = int(os.environ.get("DZ_DENON_POWER_IDX", "582"))
DZ_MUTE_IDX = int(os.environ.get("DZ_DENON_MUTE_IDX", "583"))
DZ_SOURCE_IDX = int(os.environ.get("DZ_DENON_SOURCE_IDX", "584"))
DZ_SYNC_S = float(os.environ.get("DZ_DENON_SYNC_S", "20"))
BASIS_QUERIES = ["PW?", "MU?", "MV?", "SI?"]


def basis_status() -> dict:
    """Alleen aan/uit, demping, volume en bron: 4 vragen in plaats van ~35."""
    lines = receiver.exchange(BASIS_QUERIES, settle=0.4)
    get = lambda p: last_with_prefix(lines, p)  # noqa: E731
    mv = next((ln[2:] for ln in reversed(lines) if ln.startswith("MV") and ln[2:].isdigit()), None)
    try:
        inputs = _inputs()
    except DenonError:
        inputs = dict(EXTRA_INPUTS)
    si = get("SI")
    return {
        "power": {"ON": True, "STANDBY": False}.get(get("PW") or ""),
        "mute": {"ON": True, "OFF": False}.get(get("MU") or ""),
        "volume": _vol(mv),
        "input": si,
        "input_name": inputs.get(si or "", si),
    }


@app.route("/api/basis")
def basis():
    try:
        out = basis_status()
    except DenonError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502
    out["ok"] = True
    return jsonify(out)


@app.route("/api/gebruik")
def gebruik():
    return jsonify(denon_gebruik.overzicht())


def _dz(params: dict) -> bool:
    try:
        r = requests.get(DOMOTICZ_URL, params={"type": "command", **params}, timeout=5)
        return r.json().get("status") == "OK"
    except Exception as exc:
        log.warning("Domoticz-update mislukt: %s", exc)
        return False


def _domoticz_sync():
    laatst = {}
    while True:
        try:
            st = basis_status()
        except DenonError as exc:
            log.debug("Denon-sync: %s", exc)
            st = None
        if st and st["power"] is not None:
            try:
                denon_gebruik.waarneming(st["power"], st["input_name"] or st["input"])
            except Exception as exc:  # gebruikslog mag de Domoticz-sync niet stoppen
                log.warning("Denon-gebruik niet bijgewerkt: %s", exc)
            # udevice wijzigt alleen de stand; de On/Off-acties (denon.sh) worden niet uitgevoerd
            if st["power"] != laatst.get("power"):
                if _dz({"param": "udevice", "idx": DZ_POWER_IDX,
                        "nvalue": 1 if st["power"] else 0, "svalue": ""}):
                    laatst["power"] = st["power"]
                    log.info("Domoticz: Denon %s", "aan" if st["power"] else "stand-by")
            if st["mute"] is not None and st["mute"] != laatst.get("mute"):
                if _dz({"param": "udevice", "idx": DZ_MUTE_IDX,
                        "nvalue": 1 if st["mute"] else 0, "svalue": ""}):
                    laatst["mute"] = st["mute"]
            tekst = "Stand-by" if not st["power"] else (
                f"{st['input_name'] or '?'} · volume {st['volume']:g}" if st["volume"] is not None
                else (st["input_name"] or "?"))
            if tekst != laatst.get("tekst"):
                if _dz({"param": "udevice", "idx": DZ_SOURCE_IDX, "nvalue": 0, "svalue": tekst}):
                    laatst["tekst"] = tekst
        time.sleep(DZ_SYNC_S)


if os.environ.get("DZ_DENON_SYNC", "1") == "1":
    threading.Thread(target=_domoticz_sync, daemon=True, name="domoticz-sync").start()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5051, debug=False, threaded=True)
