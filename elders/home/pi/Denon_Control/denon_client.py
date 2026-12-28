"""
Kleine client voor het Denon/Marantz telnet-protocol (TCP poort 23).

Elk commando is ASCII afgesloten met CR, bv. 'MV?' of 'PSDYNEQ ON'. De
receiver antwoordt met regels als 'MV57' of 'PSDYNEQ ON', maar stuurt
daarnaast ook ongevraagde statusregels (SYSDA, SSINFAISSIG, ...). We lezen
daarom per sessie álle regels en kiezen er per prefix de laatste uit.

De receiver accepteert maar één telnet-verbinding tegelijk. Daarom maken we
per verzoek een korte verbinding (met een lock) i.p.v. er één open te houden:
zo blijft poort 23 vrij voor andere tools tussen de polls door.
"""

import socket
import threading
import time
from typing import Optional

PORT = 23
CMD_GAP_S = 0.06  # Denon vraagt >= 50 ms tussen commando's

# Statusvragen voor /api/status. Eén vraag kan meerdere regels opleveren
# (bv. 'CV?' geeft alle kanaalniveaus, 'SI?' ook SV/VS-regels).
STATUS_QUERIES = [
    "PW?", "ZM?", "MV?", "MU?", "SI?", "MS?", "SLP?", "ECO?", "STBY?", "DIM ?",
    "PSDYNEQ ?", "PSDYNVOL ?", "PSMULTEQ: ?", "PSREFLEV ?", "PSDRC ?", "PSLFE ?",
    "PSBAS ?", "PSTRE ?", "PSTONE CTRL ?", "CV?", "PSSWL ?", "PSCES ?",
    "PSDIRAC ?", "PSNEURAL ?", "PSLOM ?", "PSCINEMA EQ. ?", "PSRSTR ?",
    "PSDEL ?", "PSDEH ?", "VSMONI ?", "SSINFAISFSV ?", "SSINFSIGRES ?",
    "Z2?", "Z2MU?", "Z3?", "Z3MU?",
]


class DenonError(Exception):
    pass


class DenonTelnet:
    def __init__(self, host: str, port: int = PORT, timeout: float = 3.0) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self._lock = threading.Lock()

    def exchange(self, commands: list, settle: float = 0.8) -> list:
        """
        Stuur de commando's achter elkaar en geef alle ontvangen regels terug.
        `settle`: hoe lang na het laatste commando nog op antwoorden wachten.
        """
        with self._lock:
            try:
                sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
            except OSError as exc:
                raise DenonError(f"geen verbinding met {self.host}:{self.port} ({exc})") from exc
            buf = b""
            try:
                sock.settimeout(0.05)
                for cmd in commands:
                    sock.sendall((cmd + "\r").encode("ascii"))
                    buf += self._drain(sock, CMD_GAP_S)
                buf += self._drain(sock, settle)
            except OSError as exc:
                raise DenonError(f"communicatie mislukt: {exc}") from exc
            finally:
                sock.close()
        return [ln.strip() for ln in buf.decode("ascii", errors="replace").split("\r") if ln.strip()]

    @staticmethod
    def _drain(sock: socket.socket, duration: float) -> bytes:
        out = b""
        end = time.time() + duration
        while time.time() < end:
            try:
                data = sock.recv(4096)
            except socket.timeout:
                continue
            if not data:
                break
            out += data
        return out

    def send(self, command: str) -> list:
        """Eén (set-)commando; geeft de regels terug die de receiver erop stuurde."""
        return self.exchange([command], settle=0.5)

    def status_lines(self) -> list:
        return self.exchange(STATUS_QUERIES, settle=0.6)


def last_with_prefix(lines: list, prefix: str) -> Optional[str]:
    """De laatste regel die met `prefix` begint, zonder die prefix (of None)."""
    for ln in reversed(lines):
        if ln.startswith(prefix):
            return ln[len(prefix):]
    return None
