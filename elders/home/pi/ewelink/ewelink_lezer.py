#!/usr/bin/env python3
"""
eWeLink TH-stekkers (kassen) lokaal meelezen en temperatuur/vochtigheid naar Domoticz.

De stekkers zenden hun toestand versleuteld rond via mDNS (_ewelink._tcp).
Met de device keys uit apparaten.json (zie ewelink_sleutels.py) ontsleutelen we
die lokaal: geen cloud, geen polling. Alleen de apparaten in KOPPELING gaan naar
Domoticz (Temp+Hum, dummy-hardware 'Thuis').

Draait als systemd-service ewelink-lezer.service.
"""

import base64
import hashlib
import json
import logging
import os
import threading
import time

import requests
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from zeroconf import ServiceBrowser, ServiceListener, Zeroconf

HIER = os.path.dirname(os.path.abspath(__file__))
DOMOTICZ = "http://192.168.1.151:8080/json.htm"
# eWeLink deviceid -> Domoticz idx (Temp+Hum)
KOPPELING = {
    "10024be992": 577,   # KAS-1
    "10024bf2f6": 578,   # KAS-2
    "10024beeb9": 579,   # KAS-3
    "10024bf304": 580,   # Kas-4
    "1002ab7fe6": 581,   # Kas-5
}
MIN_INTERVAL_S = 60       # niet vaker naar Domoticz per stekker (tenzij waarde verandert)
HERHAAL_S = 300           # laatste waarde herhalen zodat Domoticz geen 'timeout' toont
MAX_OUDERDOM_S = 6 * 3600  # stekkers melden alleen bij verandering; na 6 u stilte niet meer herhalen

log = logging.getLogger("ewelink")


def laad_sleutels() -> dict:
    with open(os.path.join(HIER, "apparaten.json"), encoding="utf-8") as f:
        return {a["deviceid"]: a for a in json.load(f)["apparaten"] if a.get("devicekey")}


def ontsleutel(data: str, iv: str, devicekey: str) -> dict:
    key = hashlib.md5(devicekey.encode()).digest()
    dec = Cipher(algorithms.AES(key), modes.CBC(base64.b64decode(iv))).decryptor()
    padded = dec.update(base64.b64decode(data)) + dec.finalize()
    unpad = padding.PKCS7(128).unpadder()
    return json.loads(unpad.update(padded) + unpad.finalize())


def hum_status(h: float) -> int:
    """Domoticz: 0 normaal, 1 comfortabel, 2 droog, 3 nat."""
    if h < 30:
        return 2
    if h > 70:
        return 3
    if 40 <= h <= 60:
        return 1
    return 0


class Lezer(ServiceListener):
    def __init__(self, sleutels: dict):
        self.sleutels = sleutels
        self.laatst = {}   # deviceid -> {"t", "h", "gehoord", "verstuurd"}
        self.lock = threading.Lock()

    # --- zeroconf callbacks ---
    def add_service(self, zc, type_, name):
        self._verwerk(zc, type_, name)

    def update_service(self, zc, type_, name):
        self._verwerk(zc, type_, name)

    def remove_service(self, zc, type_, name):
        pass

    def _verwerk(self, zc, type_, name):
        try:
            info = zc.get_service_info(type_, name, timeout=3000)
            if not info or not info.properties:
                return
            p = {k.decode(): (v.decode() if isinstance(v, bytes) else v)
                 for k, v in info.properties.items()}
            did = p.get("id")
            if did not in KOPPELING or did not in self.sleutels:
                return
            raw = "".join(p.get(f"data{i}", "") for i in range(1, 5))
            if p.get("encrypt") != "true" or not raw or "iv" not in p:
                return
            data = ontsleutel(raw, p["iv"], self.sleutels[did]["devicekey"])
            t, h = data.get("currentTemperature"), data.get("currentHumidity")
            if t in (None, "unavailable") or h in (None, "unavailable"):
                return
            self.nieuw(did, float(t), float(h))
        except Exception as e:
            log.warning(f"{name}: verwerken mislukt: {e}")

    # --- naar Domoticz ---
    def nieuw(self, did, t, h):
        now = time.time()
        with self.lock:
            v = self.laatst.get(did, {})
            veranderd = (v.get("t"), v.get("h")) != (t, h)
            self.laatst[did] = {**v, "t": t, "h": h, "gehoord": now}
            if not veranderd and now - v.get("verstuurd", 0) < MIN_INTERVAL_S:
                return
        self.stuur(did)

    def stuur(self, did):
        v = self.laatst[did]
        svalue = f"{v['t']:.1f};{v['h']:.0f};{hum_status(v['h'])}"
        try:
            r = requests.get(DOMOTICZ, params={"type": "command", "param": "udevice",
                                               "idx": KOPPELING[did], "nvalue": 0,
                                               "svalue": svalue}, timeout=5)
            ok = r.json().get("status") == "OK"
        except Exception as e:
            log.warning(f"{self.sleutels[did]['naam']}: Domoticz-update mislukt: {e}")
            return
        if ok:
            with self.lock:
                eerste = "verstuurd" not in self.laatst[did]
                self.laatst[did]["verstuurd"] = time.time()
            # alleen de eerste meting per stekker loggen; daarna zou elke 1 % vocht een regel geven
            (log.info if eerste else log.debug)(f"{self.sleutels[did]['naam']}: {svalue}")

    def herhaal(self):
        """Laatste waarde opnieuw sturen: de stekker meldt alleen bij verandering."""
        now = time.time()
        for did, v in list(self.laatst.items()):
            if now - v.get("gehoord", 0) > MAX_OUDERDOM_S:
                continue
            if now - v.get("verstuurd", 0) >= HERHAAL_S:
                self.stuur(did)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    sleutels = laad_sleutels()
    ontbreekt = [d for d in KOPPELING if d not in sleutels]
    if ontbreekt:
        log.warning(f"Geen device key voor {ontbreekt}; draai ewelink_sleutels.py opnieuw")
    lezer = Lezer(sleutels)
    zc = Zeroconf()
    ServiceBrowser(zc, "_ewelink._tcp.local.", lezer)
    log.info(f"Luistert naar {len(KOPPELING)} TH-stekkers")
    try:
        while True:
            time.sleep(60)
            lezer.herhaal()
    finally:
        zc.close()


if __name__ == "__main__":
    main()
