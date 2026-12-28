#!/usr/bin/env python3
"""
schijf_slaap.py - HDD's in standby na IDLE_S seconden zonder lees/schrijfactiviteit.

Waarom zelf: hd-idle 1.05 (Debian) stuurt een SCSI-stopcommando en dat negeert
de ASMedia-USB-behuizing van de WD Red; `hdparm -y` (ATA via SAT) werkt wel.
Tot 27-12-2026 stond `hdparm -y` elke 10 minuten blind in crontab; dit
script stuurt het alleen als de tellers in /sys/block/<dev>/stat IDLE_S lang
niet veranderd zijn, en één keer per stille periode.

Draait als root via schijf-slaap.service.
"""

import logging
import os
import subprocess
import sys
import time

SCHIJVEN = {  # vaste ID → naam in de log
    "/dev/disk/by-id/ata-WDC_WD30EFRX-68EUZN0_WD-WCC4N0918668": "media (WD Red 3 TB)",
    "/dev/disk/by-id/ata-WDC_WD40NDZW-11BYXS0_WD-WX62D16DH5U0": "backup (WD 4 TB)",
}
IDLE_S = 600
INTERVAL_S = 30

logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
log = logging.getLogger("schijf_slaap")


def tellers(pad: str):
    """(sectoren gelezen, sectoren geschreven) of None als de schijf er niet is."""
    try:
        dev = os.path.basename(os.path.realpath(pad))
        with open(f"/sys/block/{dev}/stat") as f:
            v = f.read().split()
        return int(v[2]), int(v[6])
    except (OSError, IndexError, ValueError):
        return None


def main():
    staat = {p: {"tellers": tellers(p), "sinds": time.monotonic(), "slaapt": False} for p in SCHIJVEN}
    log.info(f"Gestart: standby na {IDLE_S // 60} min stilte voor " + ", ".join(SCHIJVEN.values()))
    while True:
        time.sleep(INTERVAL_S)
        nu = time.monotonic()
        for pad, naam in SCHIJVEN.items():
            s, t = staat[pad], tellers(pad)
            if t is None:
                continue
            if t != s["tellers"]:
                if s["slaapt"]:
                    log.info(f"{naam}: weer actief")
                s.update(tellers=t, sinds=nu, slaapt=False)
            elif not s["slaapt"] and nu - s["sinds"] >= IDLE_S:
                r = subprocess.run(["hdparm", "-y", pad], capture_output=True, text=True)
                s["slaapt"] = True
                s["tellers"] = tellers(pad) or t   # hdparm zelf telt niet als activiteit
                if r.returncode == 0:
                    log.info(f"{naam}: {IDLE_S // 60} min stil → standby")
                else:
                    log.warning(f"{naam}: hdparm -y mislukt: {(r.stderr or r.stdout).strip()[:120]}")


if __name__ == "__main__":
    main()
