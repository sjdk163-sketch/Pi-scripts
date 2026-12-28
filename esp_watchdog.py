#!/usr/bin/env python3
"""
esp_watchdog.py

Bewaakt ESPEasy-modules die hun meetwaarden naar Domoticz sturen. Krijgt een
Domoticz-device langer dan MAX_AGE_MIN geen update, dan wordt de ESP herstart
(via de Tools-pagina; /control?cmd=reboot is op deze builds geblokkeerd) en
komt er een Telegram-melding via SWL20bot (kanaal SWL).

Aanleiding: de sauna-ESP (192.168.1.192) mat nog wel, maar stuurde van
24-10-2026 tot 27-11-2026 niets naar Domoticz; een reboot loste het op.

Draait één keer per dag. Na een reboot wacht het script tot VERIFY_MIN op een
nieuwe waarde in Domoticz en meldt dan in één bericht of de reboot geholpen heeft.

Gebruik (cron, dagelijks):
    python3 /home/pi/scripts/esp_watchdog.py
    python3 /home/pi/scripts/esp_watchdog.py --dry-run   # niets herstarten/melden
"""

import argparse
import datetime
import importlib.util
import logging
import sqlite3
import sys
import time
from typing import Optional

import requests

# ==== INSTELLINGEN ====
WATCHED = [
    {"name": "Sauna/Pergola (ESP_Easy_144)", "ip": "192.168.1.192", "idx": [135, 136]},
]
MAX_AGE_MIN = 60
VERIFY_MIN = 15  # ESP stuurt elke 5 minuten
DOMOTICZ_DB = "/home/pi/domoticz/domoticz.db"
SECRETS_FILE = "/home/pi/energy_controller/local_secrets.py"
# ======================

logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(levelname)s %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S")
log = logging.getLogger("esp_watchdog")


def last_updates(idx: list) -> dict:
    """{idx: (naam, LastUpdate)} uit de Domoticz-database (alleen lezen)."""
    marks = ",".join("?" * len(idx))
    con = sqlite3.connect(f"file:{DOMOTICZ_DB}?mode=ro", uri=True, timeout=10)
    try:
        rows = con.execute(
            f"SELECT ID, Name, LastUpdate FROM DeviceStatus WHERE ID IN ({marks})", idx
        ).fetchall()
    finally:
        con.close()
    return {r[0]: (r[1], datetime.datetime.strptime(r[2], "%Y-%m-%d %H:%M:%S")) for r in rows}


def esp_uptime(ip: str) -> Optional[int]:
    """Uptime in minuten, of None als de ESP niet antwoordt."""
    try:
        r = requests.get(f"http://{ip}/json", timeout=8)
        r.raise_for_status()
        return int(r.json()["System"]["Uptime"])
    except (requests.RequestException, ValueError, KeyError, TypeError) as e:
        log.warning("ESP %s niet bereikbaar: %s", ip, e)
        return None


def reboot(ip: str) -> bool:
    try:
        r = requests.get(f"http://{ip}/tools", params={"cmd": "reboot"}, timeout=8)
        return r.status_code == 200
    except requests.RequestException as e:
        # De ESP verbreekt soms de verbinding tijdens het herstarten
        log.warning("Reboot-verzoek naar %s: %s", ip, e)
        return False


def telegram(text: str) -> None:
    try:
        spec = importlib.util.spec_from_file_location("local_secrets", SECRETS_FILE)
        secrets = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(secrets)
        token, chat = secrets.TELEGRAM_BOT_TOKEN, secrets.TELEGRAM_CHAT_ID
    except (OSError, AttributeError, ImportError) as e:
        log.error("Telegram-gegevens niet te laden: %s", e)
        return
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          data={"chat_id": chat, "text": text}, timeout=15)
        if not r.ok:
            log.error("Telegram gaf %s", r.status_code)
    except requests.RequestException as e:
        log.error("Telegram mislukt: %s", e)


def wait_for_update(idx: list, since: datetime.datetime) -> bool:
    """Wacht tot alle devices na `since` een update hebben (max VERIFY_MIN)."""
    deadline = time.time() + VERIFY_MIN * 60
    while time.time() < deadline:
        time.sleep(30)
        try:
            if all(t > since for _n, t in last_updates(idx).values()):
                return True
        except sqlite3.Error as e:
            log.warning("Domoticz lezen mislukt: %s", e)
    return False


def check(esp: dict, now: datetime.datetime, dry_run: bool) -> None:
    ups = last_updates(esp["idx"])
    stale = {i: v for i, v in ups.items() if now - v[1] > datetime.timedelta(minutes=MAX_AGE_MIN)}
    name, ip = esp["name"], esp["ip"]
    if not stale:
        log.info("%s OK", name)
        return

    desc = ", ".join(f"{n} sinds {t:%d-%m %H:%M}" for n, t in stale.values())
    log.warning("%s: geen update: %s", name, desc)

    uptime = esp_uptime(ip)
    if uptime is None:
        if not dry_run:
            telegram(f"⚠️ {name} ({ip}) stuurt niets naar Domoticz ({desc}) en is niet "
                     "bereikbaar; reboot niet mogelijk.")
        return
    if dry_run:
        log.info("DRY RUN: zou %s (%s) herstarten (uptime %d min)", name, ip, uptime)
        return

    reboot(ip)
    log.info("%s herstart na %d min uptime", name, uptime)
    if wait_for_update(esp["idx"], datetime.datetime.now()):
        log.info("%s stuurt weer waarden", name)
        telegram(f"🔄 {name} ({ip}) stuurde niets meer naar Domoticz ({desc}). "
                 f"Automatisch herstart na {uptime // 1440} dagen uptime; werkt weer ✅")
    else:
        log.warning("%s stuurt na de reboot nog niets", name)
        telegram(f"⚠️ {name} ({ip}) stuurde niets meer naar Domoticz ({desc}). "
                 f"Herstart, maar na {VERIFY_MIN} minuten nog steeds geen waarden. Even zelf kijken?")


def main() -> None:
    parser = argparse.ArgumentParser(description="Herstart ESPEasy-modules die Domoticz niet meer bijwerken")
    parser.add_argument("--dry-run", action="store_true", help="Niets herstarten of melden")
    args = parser.parse_args()

    now = datetime.datetime.now()
    for esp in WATCHED:
        try:
            check(esp, now, args.dry_run)
        except (sqlite3.Error, ValueError) as e:
            log.error("%s: controle mislukt: %s", esp["name"], e)


if __name__ == "__main__":
    sys.exit(main())
