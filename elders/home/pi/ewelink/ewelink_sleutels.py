#!/usr/bin/env python3
"""
Eenmalig: device keys van je eWeLink-apparaten ophalen.

Start dit zelf in een terminal:   python3 /home/pi/ewelink/ewelink_sleutels.py
Het vraagt je eWeLink-e-mail en -wachtwoord. Het wachtwoord wordt nergens
opgeslagen of getoond; alleen de apparaatlijst (id, naam, model, device key)
komt in /home/pi/ewelink/apparaten.json (alleen leesbaar voor jou).

Login en handtekening werken zoals in AlexxIT/SonoffLAN (MIT): eWeLink API v2
met de app-id van die integratie; geen developer-account nodig.
Opnieuw draaien na het opnieuw koppelen van een stekker (de key kan dan wijzigen).
"""

import base64
import getpass
import hashlib
import hmac
import json
import os
import sys

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _regions import REGIONS  # noqa: E402

APP_ID = "R8Oq3y0eSZSYdKccHlrQzT1ACCOUT9Gv"
API = {
    "cn": "https://cn-apia.coolkit.cn",
    "as": "https://as-apia.coolkit.cc",
    "us": "https://us-apia.coolkit.cc",
    "eu": "https://eu-apia.coolkit.cc",
}
UIT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "apparaten.json")


def _app_secret() -> bytes:
    a = base64.b64encode(str(REGIONS).encode())
    s = "L8KDAMO6wpomxpYZwrHhu4AuEjQKBy8nwoMHNB7DmwoWwrvCsSYGw4wDAxs="
    return bytes(a[ord(c)] for c in base64.b64decode(s).decode())


def login(email: str, wachtwoord: str, landcode: str) -> tuple[str, str]:
    regio = REGIONS[landcode][1]
    data = json.dumps({"password": wachtwoord, "countryCode": landcode, "email": email}).encode()
    headers = {
        "Authorization": "Sign " + base64.b64encode(
            hmac.new(_app_secret(), data, hashlib.sha256).digest()).decode(),
        "Content-Type": "application/json",
        "X-CK-Appid": APP_ID,
    }
    for _ in range(2):
        r = requests.post(API[regio] + "/v2/user/login", data=data, headers=headers, timeout=10)
        resp = r.json()
        if resp.get("error") == 10004:          # account zit in een andere regio
            regio = resp["data"]["region"]
            continue
        break
    if resp.get("error") != 0:
        raise SystemExit(f"Inloggen mislukt: {resp.get('msg')} (code {resp.get('error')})")
    return regio, resp["data"]["at"]


def apparaten(regio: str, token: str) -> list[dict]:
    h = {"Authorization": "Bearer " + token, "X-CK-Appid": APP_ID}
    r = requests.get(API[regio] + "/v2/family", headers=h, timeout=10).json()
    huizen = [f["id"] for f in (r.get("data") or {}).get("familyList", [])] or [None]
    uit, gezien = [], set()
    for huis in huizen:
        params = {"num": 0, "familyid": huis} if huis else {"num": 0}
        r = requests.get(API[regio] + "/v2/device/thing", headers=h, params=params, timeout=10).json()
        if r.get("error") != 0:
            raise SystemExit(f"Apparaten ophalen mislukt: {r.get('msg')}")
        for item in r["data"]["thingList"]:
            d = item.get("itemData") or {}
            if "deviceid" not in d or d["deviceid"] in gezien:
                continue
            gezien.add(d["deviceid"])
            extra = d.get("extra") or {}
            uit.append({
                "deviceid": d["deviceid"],
                "naam": d.get("name"),
                "devicekey": d.get("devicekey"),
                "uiid": extra.get("uiid"),
                "model": extra.get("model") or d.get("productModel"),
                "online": d.get("online"),
            })
    return uit


def main():
    print("eWeLink-device keys ophalen. Je wachtwoord wordt niet opgeslagen.\n")
    email = input("eWeLink e-mail: ").strip()
    wachtwoord = getpass.getpass("eWeLink wachtwoord (onzichtbaar): ")
    landcode = input("Landcode [+31]: ").strip() or "+31"
    if landcode not in REGIONS:
        raise SystemExit(f"Onbekende landcode {landcode}")
    regio, token = login(email, wachtwoord, landcode)
    del wachtwoord
    lijst = apparaten(regio, token)
    oud = os.umask(0o077)
    try:
        with open(UIT, "w", encoding="utf-8") as f:
            json.dump({"regio": regio, "apparaten": lijst}, f, indent=2, ensure_ascii=False)
    finally:
        os.umask(oud)
    os.chmod(UIT, 0o600)
    print(f"\nRegio: {regio}. {len(lijst)} apparaten opgeslagen in {UIT}:")
    for d in lijst:
        print(f"  {d['deviceid']}  {str(d['naam'])[:28]:28}  {d['model'] or ''}  "
              f"{'key ✓' if d['devicekey'] else 'GEEN key'}  {'online' if d['online'] else 'offline'}")


if __name__ == "__main__":
    main()
