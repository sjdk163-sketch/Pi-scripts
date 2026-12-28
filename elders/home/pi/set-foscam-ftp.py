#!/usr/bin/env python3
"""
Zet de FTP-instellingen van de drie Foscam-camera's om naar het account 'foscam'.

Waarom dit script bestaat: de webinterface van oudere Foscams leunt op een
browser-plugin die niet meer werkt, waardoor de instellingenpagina blijft hangen.
Dit doet hetzelfde via de CGI-API van de camera.

Je camera-wachtwoord wordt interactief gevraagd (niet zichtbaar tijdens typen) en
komt niet in de shell-historie of in de procestabel terecht.

Gebruik:  python3 /home/pi/set-foscam-ftp.py
"""
import getpass
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

CAMERAS = ["192.168.1.185", "192.168.1.186", "192.168.1.79"]
PORT = 88
FTP_USER = "foscam"
FTP_PW_FILE = "/home/pi/foscam-ftp-wachtwoord.txt"
TIMEOUT = 15

# Foscam CGI-resultaatcodes
CODES = {
    "0": "OK",
    "-1": "CGI-verzoek verkeerd opgebouwd",
    "-2": "gebruikersnaam of wachtwoord onjuist",
    "-3": "toegang geweigerd",
    "-4": "uitvoeren mislukt",
    "-5": "time-out",
    "-7": "onbekende fout",
    "-8": "niet ondersteund door deze firmware",
}


def cgi(ip: str, params: dict) -> dict:
    """Roep de CGI-API aan en geef de XML-velden als dict terug."""
    url = f"http://{ip}:{PORT}/cgi-bin/CGIProxy.fcgi?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=TIMEOUT) as r:
        body = r.read().decode("utf-8", "replace")
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return {"result": "?", "_raw": body[:200]}
    return {child.tag: (child.text or "") for child in root}


def describe(res: dict) -> str:
    code = res.get("result", "?")
    return f"{code} ({CODES.get(code, 'onbekende code')})"


def decode_addr(raw: str) -> str:
    """Herhaald URL-decoderen tot het niet meer verandert.

    De camera levert ftpAddr al ge-encodeerd terug (soms dubbel). Zonder deze
    stap encodeert urlencode() het nog een keer en krijgt de camera een adres
    als 'ftp%253A%252F%252F...' te verwerken.
    """
    prev = None
    while raw != prev:
        prev = raw
        raw = urllib.parse.unquote(raw)
    return raw


def strip_path(addr: str) -> str:
    """Houd alleen scheme://host over; het pad moet weg.

    Het oude pad (/ftp/foscam/) hoorde bij gebruiker 'pi', wiens FTP-root
    /home/pi was. Gebruiker 'foscam' is gechroot op /home/pi/ftp/foscam, dus
    daar is dat pad al de wortel. Blijft het staan, dan lukt de login wel maar
    schrijft de camera naar .../ftp/foscam/ftp/foscam en mislukt de upload.
    """
    m = re.match(r"^\s*((?:ftp://)?[^/\s]+)", addr)
    base = m.group(1) if m else addr.strip()
    if not base.startswith("ftp://"):
        base = "ftp://" + base
    return base


def main() -> int:
    try:
        with open(FTP_PW_FILE) as f:
            ftp_pw = f.read().strip()
    except OSError as e:
        print(f"Kan het FTP-wachtwoord niet lezen uit {FTP_PW_FILE}: {e}")
        return 1
    if not ftp_pw:
        print(f"{FTP_PW_FILE} is leeg.")
        return 1

    doelen = sys.argv[1:] or CAMERAS
    onbekend = [ip for ip in doelen if ip not in CAMERAS]
    if onbekend:
        print(f"Onbekend IP: {', '.join(onbekend)}")
        print(f"Bekend zijn: {', '.join(CAMERAS)}")
        return 1

    print("Inloggegevens van de CAMERA'S (de admin van de webinterface),")
    print("niet die van de Pi.\n")
    if len(doelen) > 1:
        print("Hebben de camera's verschillende admin-wachtwoorden, geef dan")
        print("één IP mee, bijvoorbeeld:")
        print("  python3 /home/pi/set-foscam-ftp.py 192.168.1.79\n")
    print(f"Doel: {', '.join(doelen)}\n")
    cam_usr = input("Camera admin-gebruiker: ").strip()
    cam_pw = getpass.getpass("Camera admin-wachtwoord: ")
    if not cam_usr or not cam_pw:
        print("Afgebroken: geen inloggegevens opgegeven.")
        return 1

    fouten = 0
    for ip in doelen:
        print(f"\n=== {ip} " + "=" * (58 - len(ip)))
        auth = {"usr": cam_usr, "pwd": cam_pw}

        # 1. Huidige instellingen ophalen, zodat we alleen gebruiker+wachtwoord wijzigen
        try:
            cur = cgi(ip, {"cmd": "getFtpConfig", **auth})
        except Exception as e:
            print(f"  niet bereikbaar: {e}")
            fouten += 1
            continue

        if cur.get("result") != "0":
            print(f"  getFtpConfig mislukt: {describe(cur)}")
            if cur.get("_raw"):
                print(f"  antwoord: {cur['_raw']}")
            fouten += 1
            continue

        raw_addr = cur.get("ftpAddr", "ftp://192.168.1.151")
        oud_addr = decode_addr(raw_addr)
        addr = strip_path(oud_addr)
        port = cur.get("ftpPort", "21")
        mode = cur.get("mode", "0")
        print(f"  nu:      server={oud_addr} poort={port} mode={mode} gebruiker={cur.get('userName','')!r}")
        if addr != oud_addr:
            print(f"  wordt:   server={addr}   (pad eraf: hoort bij het oude account 'pi')")

        # 2. Nieuwe instellingen schrijven
        nieuw = {
            "cmd": "setFtpConfig",
            "ftpAddr": addr,
            "ftpPort": port,
            "mode": mode,
            "userName": FTP_USER,
            "password": ftp_pw,
            **auth,
        }
        try:
            res = cgi(ip, nieuw)
        except Exception as e:
            print(f"  setFtpConfig mislukt: {e}")
            fouten += 1
            continue
        print(f"  schrijven: {describe(res)}")
        if res.get("result") != "0":
            fouten += 1
            continue

        # 3. Camera zelf laten testen
        try:
            test = cgi(ip, {
                "cmd": "testFtpServer",
                "ftpAddr": addr, "ftpPort": port, "mode": mode,
                "userName": FTP_USER, "password": ftp_pw, **auth,
            })
            print(f"  test:      {describe(test)}")
        except Exception as e:
            print(f"  test niet uitgevoerd: {e}")

    print("\n" + "=" * 62)
    if fouten:
        print(f"{fouten} camera('s) niet gelukt — zie hierboven.")
        print("Bij code -2: verkeerde camera-admin. Bij -8: firmware ondersteunt")
        print("dit commando niet, dan is de webinterface de enige weg.")
    else:
        print("Alle camera's omgezet.")
    print("\nControleer nu de uploads:")
    print("  sudo tail -f /var/log/vsftpd.log | grep -E '192\\.168\\.1\\.(185|186|79)'")
    print("Je wilt [foscam] OK LOGIN zien in plaats van [pi] FAIL LOGIN.")
    return 1 if fouten else 0


if __name__ == "__main__":
    sys.exit(main())
