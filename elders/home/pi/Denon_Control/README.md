# Denon AVC-A10H web control

Flask-app (poort 5051) die via het Denon telnet-protocol (TCP 23) met de
receiver op 192.168.1.7 praat; zelfde opzet als ../Onkyo_Control.

- Pagina: http://192.168.1.151:5051/
- Status (JSON): GET /api/status  (`?debug=1` toont ook de rauwe regels)
- Commando uit de whitelist: POST /api/send  `{"cmd": "PSDYNEQ ON"}`
- Vaste commando's (Domoticz): POST /api/command/power_on, volume_up, ...
- Vrij commando (testen): POST /api/raw  `{"cmd": "PSDEH ?"}`

Volume boven DENON_VOLUME_MAX (standaard 70 = -10 dB) wordt geweigerd.
De receiver staat maar één telnet-verbinding tegelijk toe; de app opent er
per verzoek kort één.

Service: `sudo cp Denon_Control.service /etc/systemd/system/ &&
sudo systemctl daemon-reload && sudo systemctl enable --now Denon_Control`
