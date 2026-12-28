"""
Minimale eISCP-client voor Onkyo/Integra/Pioneer AVR's.
Geen externe dependency nodig (geen 'onkyo-eiscp' package) - het
protocol is eenvoudig genoeg om zelf te implementeren en dat scheelt
onderhoud van een niet meer actief bijgehouden library.

Protocol referentie: eISCP header (16 bytes) + ISCP command string.
"""
import logging
import socket
import struct
import threading
import time

logger = logging.getLogger(__name__)

EISCP_PORT = 60128
MAGIC = b"ISCP"


class EiscpError(Exception):
    pass


class _ConnectionBroken(Exception):
    """Interne marker: de socket zelf is stuk (dicht/reset), niet zomaar een timeout."""
    pass


def _pack_command(command: str) -> bytes:
    """Verpakt een ISCP-commando (bv. 'ADQ01') in een eISCP-frame."""
    iscp_msg = f"!1{command}\r"
    data = iscp_msg.encode("ascii")
    header = struct.pack(
        "!4sIIcxxx",
        MAGIC,
        16,          # header size
        len(data),   # data size
        b"\x01",     # version
    )
    return header + data


def _unpack_response(raw: bytes) -> str | None:
    """Haalt het ISCP-commando uit een ontvangen eISCP-frame."""
    if len(raw) < 16 or raw[:4] != MAGIC:
        return None
    data_size = struct.unpack("!I", raw[8:12])[0]
    data = raw[16:16 + data_size]
    text = data.decode("ascii", errors="ignore").strip()
    # Antwoorden beginnen met '!1', daarna het commando
    if text.startswith("!1"):
        text = text[2:]
    return text.strip("\r\n\x1a")


class OnkyoEiscp:
    """
    Houdt één langlevende TCP-verbinding met de receiver aan i.p.v. voor elk
    commando een nieuwe op te zetten.

    Eerdere versie opende per send() een verse socket. Bij normaal gebruik
    (losse klikken + de statuspagina die om de 15s ~15 losse queries doet)
    bleek de eISCP-poort van de TX-NR929 dat rapid-fire open/dicht-gedrag
    niet te verdragen: reset-by-peer errors, en antwoorden die niet meer bij
    het zojuist gestuurde commando hoorden (bv. 'MVL2A' sturen, 'MVL22'
    terugkrijgen) — geconstateerd 2026-08-30 tijdens live gebruik. Eén
    hergebruikte verbinding, geserialiseerd via een lock (nooit twee
    threads tegelijk lezen/schrijven op dezelfde socket), met automatisch
    herverbinden bij een fout, lost dat op en scheelt de receiver bovendien
    fors aan verbindingsoverhead.
    """

    def __init__(self, host: str, port: int = EISCP_PORT, timeout: float = 3.0):
        self.host = host
        self.port = port
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._lock = threading.Lock()

    def _connect(self) -> socket.socket:
        sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        return sock

    def _close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def send(self, command: str, expect_reply: bool = True, timeout: float | None = None) -> str | None:
        """
        Stuurt één ISCP-commando en geeft (optioneel) het antwoord terug.

        De receiver stuurt over dezelfde verbinding ook ongevraagde
        status-broadcasts (bv. NLT/NLS/NTM — NET-metadata van de huidige
        stream), die niets met ons commando te maken hebben. Eén enkele
        recv() pakt dus soms toevallig zo'n broadcast in plaats van ons
        eigen antwoord. Daarom lezen we pakketten totdat er één binnenkomt
        wiens 3-letter prefix overeenkomt met wat we zelf stuurden (bv.
        'PWRQSTN' -> verwacht een reply die met 'PWR' begint), met een
        harde deadline zodat we nooit langer wachten dan self.timeout.
        """
        expected_prefix = command[:3]
        effective_timeout = timeout if timeout is not None else self.timeout
        with self._lock:
            last_exc = None
            for attempt in (1, 2):  # 1 herverbind-poging bij een écht kapotte socket
                try:
                    if self._sock is None:
                        self._sock = self._connect()
                    self._sock.sendall(_pack_command(command))
                    if not expect_reply:
                        return None
                    return self._read_matching_reply(expected_prefix, effective_timeout)
                except (_ConnectionBroken, OSError) as e:
                    last_exc = e
                    logger.warning(
                        f"[EISCP] Poging {attempt} voor '{command}' — "
                        f"verbinding kapot ({e}), opnieuw opzetten"
                    )
                    self._close()
            raise EiscpError(
                f"Kan receiver niet bereiken op {self.host}:{self.port}: {last_exc}"
            ) from last_exc

    def _read_matching_reply(self, expected_prefix: str, timeout: float) -> str | None:
        """
        Leest pakketten tot er één met de juiste prefix binnenkomt, of tot de
        deadline verstrijkt. Een timeout zonder passend antwoord is GEEN
        verbindingsfout (de receiver heeft simpelweg niets te melden op deze
        specifieke vraag, bv. ZSL/ZVL terwijl Zone2 uit staat) — alleen een
        écht gesloten/kapotte socket (leeg recv(), of een OS-fout) telt als
        _ConnectionBroken en triggert herverbinden in send(). Zonder dit
        onderscheid werd een simpele 'geen antwoord' eerder onterecht
        behandeld als kapotte verbinding, wat de wachttijd verdubbelde en de
        net-gerepareerde persistente verbinding weer onnodig liet resetten.
        """
        deadline = time.monotonic() + timeout
        last_reply = None
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            self._sock.settimeout(max(0.1, remaining))
            try:
                raw = self._sock.recv(1024)
            except socket.timeout:
                break
            except OSError as e:
                raise _ConnectionBroken(str(e)) from e
            if not raw:
                # Receiver sloot de verbinding aan hun kant.
                raise _ConnectionBroken("verbinding door receiver gesloten")
            reply = _unpack_response(raw)
            if reply is None:
                continue
            last_reply = reply
            if reply.startswith(expected_prefix):
                return reply
        # Timeout zonder passend antwoord — geef desnoods het laatst
        # ontvangen (niet-matchende) pakket terug voor debugging, of None.
        return last_reply

    def query(self, prefix: str, timeout: float | None = None) -> str | None:
        """Vraagt de huidige status op, bv. query('ADQ') -> 'ADQ01'."""
        return self.send(f"{prefix}QSTN", timeout=timeout)


# Command-map: menselijke naam -> vast ISCP-commando (geen parameter nodig).
# Codes geverifieerd tegen de eiscp-commands.yaml (miracle2k/onkyo-eiscp) en
# waar mogelijk live afgelezen tegen de eigen TX-NR929 (2026-08-30).
COMMANDS = {
    "power_on": "PWR01",
    "power_off": "PWR00",
    "mute_on": "AMT01",
    "mute_off": "AMT00",
    "mute_toggle": "AMTTG",
    "dynamic_eq_on": "ADQ01",
    "dynamic_eq_off": "ADQ00",
    "dynamic_vol_off": "ADV00",
    "dynamic_vol_light": "ADV01",
    "dynamic_vol_medium": "ADV02",
    "dynamic_vol_heavy": "ADV03",
    "multeq_off": "ADY00",
    "multeq_movie": "ADY01",
    "multeq_music": "ADY02",
    # MVLUP1/MVLDOWN1 (expliciete 1-stap-variant) i.p.v. kale MVLUP/MVLDOWN:
    # die laatste bleek in de praktijk maar een halve raw-eenheid te
    # verplaatsen, waardoor de weergegeven waarde (raw/2) pas om de andere
    # klik zichtbaar veranderde. Live geverifieerd 2026-08-30: MVLUP1
    # beweegt wél elke klik een volle, zichtbare 0,5-stap.
    "volume_up": "MVLUP1",
    "volume_down": "MVLDOWN1",
    "sleep_off": "SLP00",
    "hdmi_out_analog": "HDO00",
    "hdmi_out_main": "HDO01",
    "hdmi_out_sub": "HDO02",
    "hdmi_out_both": "HDO03",
    "zone2_on": "ZPW01",
    "zone2_off": "ZPW00",
    "zone2_mute_toggle": "ZMTTG",
    "phase_matching_bass_on": "PMB01",
    "phase_matching_bass_off": "PMB00",
    "music_optimizer_on": "MOT01",
    "music_optimizer_off": "MOT00",
}

# Statuswaarden die /api/status in één keer uitleest.
STATUS_QUERIES = {
    "power": "PWR",
    "mute": "AMT",
    "dynamic_eq": "ADQ",
    "dynamic_vol": "ADV",
    "multeq": "ADY",
    "volume": "MVL",
    "input": "SLI",
    "listening_mode": "LMD",
    "sleep": "SLP",
    "hdmi_out": "HDO",
    "tone": "TFR",
    "zone2_power": "ZPW",
    "zone2_volume": "ZVL",
    "zone2_mute": "ZMT",
    "zone2_input": "ZSL",
    "audio_info": "IFA",
    "video_info": "IFV",
    "tuner_freq": "TUN",
    "center_level": "CTL",
    "sub_level": "SWL",
    "phase_matching_bass": "PMB",
    "music_optimizer": "MOT",
}

# Prefixen die via /api/set/<prefix>/<value> een vrije waarde mogen krijgen
# (i.p.v. een vaste knop uit COMMANDS) — whitelist, dus geen open passthrough.
SETTABLE_PREFIXES = {
    "MVL",   # volume: 00-64 (hex, 0-100)
    "SLI",   # input select: zie SLI_INPUTS
    "LMD",   # listening mode: zie LISTENING_MODES
    "SLP",   # sleep timer: 00 = uit, 01-5A = minuten (hex)
    "ZVL",   # zone2 volume: zelfde schaal als MVL
    "ZSL",   # zone2 input: zelfde codes als SLI
    "TFRB",  # front bass: "00", of teken+hex-cijfer bv. "+3"/"-5" (-10..+10)
    "TFRT",  # front treble: idem
    "CTL",   # center-kanaal niveau: ondertekend DECIMAAL (geen hex!), bv.
             # "-3"/"+2"/"00" = stappen van 0,5dB (live bevestigd 2026-08-31)
    "SWL",   # subwoofer niveau: zelfde ondertekende-decimaal-formaat als CTL
}

# Curated subset van SLI-inputcodes (volledige lijst is >30 entries, dit zijn
# de bruikbare voor een 2017 9.2ch AVR met netwerk/streaming). 2B=network
# live bevestigd tegen de TX-NR929.
SLI_INPUTS = {
    "2B": "Netwerk / Chromecast",
    "2E": "Bluetooth",
    "01": "TV / CBL-SAT",
    "02": "Game",
    "10": "BD / DVD",
    "23": "CD",
    "26": "Tuner (FM/AM)",
    "29": "USB",
    "2D": "AirPlay",
    "05": "PC",
    "44": "Optical",
    "45": "Coaxial",
}

# Curated subset van LMD-listening-modes (volledige lijst >80 entries).
# LET OP: een LMD-code is een DSP-modus-SLOT, geen vaste naam — welke naam
# de receiver er echt aan geeft hangt af van het binnenkomende signaal (zie
# _decode_status in app.py, die voor de STATUS-weergave daarom de live
# naam uit IFA gebruikt i.p.v. deze tabel). Deze labels zijn dus een
# educated guess voor de KEUZELIJST (je kiest een modus-slot, geen naam).
# De TX-NR929 is bovendien een 2013-model: 80/82 zijn hier altijd de
# oudere matrix-upmix-modi (PLII/PLIIx, Neo:6/Neo:X) — geen objectgebaseerde
# Dolby Atmos/DTS:X (dat bestond nog niet toen dit toestel uitkwam),
# gecorrigeerd 2026-08-30 na live vergelijk met de echte IFA-uitlezing.
LISTENING_MODES = {
    "00": "Stereo",
    "01": "Direct",
    "02": "Surround",
    "0F": "Mono",
    "0C": "All Channel Stereo",
    "11": "Pure Audio",
    "40": "Straight Decode",
    "80": "Dolby PLII/PLIIx Movie",
    "82": "DTS Neo:6/Neo:X Cinema",
    "FF": "Auto Surround",
}


if __name__ == "__main__":
    import sys
    host = sys.argv[1] if len(sys.argv) > 1 else "192.168.1.50"
    r = OnkyoEiscp(host)
    print("Power status:", r.query("PWR"))
    time.sleep(0.2)
    print("Dynamic EQ status:", r.query("ADQ"))
