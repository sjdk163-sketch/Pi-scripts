#!/bin/bash
# backup-melding.sh "tekst" - stuurt een Telegram-melding via SWL20bot naar
# kanaal SWL. Token en chat staan in energy_controller/local_secrets.py (niet
# in git); zo staat het token maar op één plek. Faalt stil: een kapotte
# melding mag een backup niet laten mislukken.
TEKST="${1:-backup: (geen tekst)}"
/usr/bin/python3 - "$TEKST" <<'PY' >/dev/null 2>&1 || true
import sys
sys.path.insert(0, "/home/pi/energy_controller")
import requests
from local_secrets import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
requests.post(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
              data={"chat_id": TELEGRAM_CHAT_ID, "text": sys.argv[1]}, timeout=15)
PY
