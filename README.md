# Onkyo TX-NR929 web control

Kleine Flask-app die rechtstreeks via eISCP (TCP poort 60128) met de
receiver praat, met functies die de officiële Onkyo-app niet blootlegt
(Dynamic EQ, Dynamic Volume).

## Installatie op de Raspberry Pi

```bash
cd onkyo-web
python3 -m venv venv
source venv/bin/activate
pip install flask
export ONKYO_HOST=192.168.1.50   # vervang door het echte IP van de receiver
python app.py
```

De app draait dan op `http://192.168.1.151:5050/`.

## Als achtergrondservice (systemd)

Maak `/etc/systemd/system/onkyo-web.service`:

```ini
[Unit]
Description=Onkyo TX-NR929 web control
After=network.target

[Service]
WorkingDirectory=/home/pi/onkyo-web
Environment=ONKYO_HOST=192.168.1.50
ExecStart=/home/pi/onkyo-web/venv/bin/python app.py
Restart=on-failure
User=pi

[Install]
WantedBy=multi-user.target
```

Daarna:
```bash
sudo systemctl enable --now onkyo-web
```

## Domoticz-koppeling

Vanuit een dzVents-script kun je commando's sturen met een HTTP-call, bv.:

```lua
local http = require('HTTP')
-- of Domoticz's ingebouwde HTTPClient:
domoticz.openURL({
    url = 'http://127.0.0.1:5050/api/command/dynamic_eq_on',
    method = 'POST'
})
```

Zo kun je een virtuele Domoticz-switch koppelen aan deze app, terwijl de
receiver zelf via de bestaande Onkyo-plugin voor basisfuncties (power,
volume, input) gekoppeld blijft.

## Extra commando's uitproberen

Voor commando's die niet in `eiscp_client.COMMANDS` staan, gebruik je de
raw-route, bv. om input te wisselen naar HDMI 1:
```bash
curl -X POST http://192.168.1.151:5050/api/raw/SLI01
```
De volledige ISCP-commandolijst (o.a. voor surround-modes, Audyssey
opties, per-zone commando's) is terug te vinden in de publiek
gedocumenteerde Onkyo/Integra ISCP-specificatie.

## elders/
Kopieën van eigen scripts die op een andere plek op de Pi draaien
(`/usr/local/bin`, `/home/pi/...`, systemd-units). Het pad onder `elders/` is
het echte pad. Bijwerken: `./verzamel.sh` en dan committen.
Bewust niet opgenomen omdat er een token in staat: `duckdns/duck.sh` en
`domoticz/scripts/python/IP.py`.
