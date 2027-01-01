"""
Gebruik van de Denon bijhouden: sessies (aan -> stand-by) met tijd per bron.

De Domoticz-sync in app.py pollt elke ~20 s; die roept `waarneming()` aan met de
actuele stand. Een sessie begint bij de eerste "aan"-waarneming en eindigt bij
de eerste "stand-by". Tijdens een sessie wordt `laatst` bij elke poll
bijgewerkt: valt de app of de Pi weg, dan eindigt een open sessie bij het laatst
geziene moment (en niet bij de herstart). De tijd per bron telt per poll het
verstreken interval bij de bron van dat moment op.

Opslag: SQLite (denon_gebruik.db naast de app), zodat de geschiedenis niet van
de logbewaartermijn van Domoticz afhangt.
"""

import json
import os
import sqlite3
import threading
from datetime import datetime, timedelta

DB_PAD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "denon_gebruik.db")
# Langer dan dit geen waarneming (app/Pi weg): de sessie is bij `laatst` geëindigd.
MAX_GAT_S = 180
# Korter dan dit telt niet als gebruik (aan/uit-tikken, herstart van de receiver).
MIN_SESSIE_S = 60

_lock = threading.Lock()


def _db(pad=None):
    con = sqlite3.connect(pad or DB_PAD, timeout=10)
    con.execute("""CREATE TABLE IF NOT EXISTS sessies (
        id INTEGER PRIMARY KEY, start TEXT NOT NULL, eind TEXT, laatst TEXT NOT NULL,
        bronnen TEXT NOT NULL DEFAULT '{}')""")
    return con


def _ts(t: datetime) -> str:
    return t.strftime("%Y-%m-%d %H:%M:%S")


def waarneming(aan: bool, bron: str | None, nu: datetime | None = None, pad=None) -> None:
    """Eén poll: de receiver staat aan (met bron) of in stand-by."""
    nu = nu or datetime.now()
    with _lock, _db(pad) as con:
        rij = con.execute("SELECT id, laatst, bronnen FROM sessies WHERE eind IS NULL "
                          "ORDER BY id DESC LIMIT 1").fetchone()
        if rij:
            sid, laatst_s, bronnen_s = rij
            laatst = datetime.fromisoformat(laatst_s)
            gat = (nu - laatst).total_seconds()
            if gat > MAX_GAT_S:  # weggevallen: sessie eindigde bij de laatste waarneming
                con.execute("UPDATE sessies SET eind=laatst WHERE id=?", (sid,))
                rij = None
            elif not aan:
                con.execute("UPDATE sessies SET eind=? WHERE id=?", (_ts(nu), sid))
                return
            else:
                bronnen = json.loads(bronnen_s)
                naam = bron or "?"
                bronnen[naam] = round(bronnen.get(naam, 0) + max(gat, 0), 1)
                con.execute("UPDATE sessies SET laatst=?, bronnen=? WHERE id=?",
                            (_ts(nu), json.dumps(bronnen), sid))
                return
        if aan and not rij:
            con.execute("INSERT INTO sessies (start, laatst, bronnen) VALUES (?, ?, '{}')",
                        (_ts(nu), _ts(nu)))


def _sessies(pad=None, nu=None):
    """[(start, eind, bronnen)]; een open sessie loopt tot nu (of tot `laatst` bij een gat)."""
    nu = nu or datetime.now()
    with _db(pad) as con:
        rijen = con.execute("SELECT start, eind, laatst, bronnen FROM sessies ORDER BY start").fetchall()
    uit = []
    for start_s, eind_s, laatst_s, bronnen_s in rijen:
        start = datetime.fromisoformat(start_s)
        if eind_s:
            eind = datetime.fromisoformat(eind_s)
        else:
            laatst = datetime.fromisoformat(laatst_s)
            eind = nu if (nu - laatst).total_seconds() <= MAX_GAT_S else laatst
        if (eind - start).total_seconds() >= MIN_SESSIE_S:
            uit.append((start, eind, json.loads(bronnen_s), eind_s is None and eind == nu))
    return uit


def _uren_in(sessies, van: datetime, tot: datetime):
    """(aantal sessies dat in de periode begint, uren binnen de periode)."""
    n, sec = 0, 0.0
    for start, eind, _, _ in sessies:
        if van <= start < tot:
            n += 1
        a, b = max(start, van), min(eind, tot)
        if b > a:
            sec += (b - a).total_seconds()
    return n, sec / 3600


def overzicht(pad=None, nu: datetime | None = None) -> dict:
    nu = nu or datetime.now()
    s = _sessies(pad, nu)
    vandaag = datetime.combine(nu.date(), datetime.min.time())
    week = vandaag - timedelta(days=nu.weekday())
    maand = vandaag.replace(day=1)
    jaar = vandaag.replace(month=1, day=1)
    perioden = {}
    for sleutel, van in (("vandaag", vandaag), ("week", week), ("maand", maand), ("jaar", jaar)):
        n, u = _uren_in(s, van, nu + timedelta(seconds=1))
        perioden[sleutel] = {"keer": n, "uren": round(u, 2)}
    dagen = []
    for i in range(13, -1, -1):
        d = vandaag - timedelta(days=i)
        n, u = _uren_in(s, d, d + timedelta(days=1))
        dagen.append({"dag": d.date().isoformat(), "keer": n, "uren": round(u, 2)})
    maanden = []
    eerste = datetime.combine(s[0][0].date().replace(day=1), datetime.min.time()) if s else maand
    m = max(eerste, (maand - timedelta(days=334)).replace(day=1))   # hooguit 12 maanden terug
    while m <= maand:
        volgende = (m.replace(day=28) + timedelta(days=4)).replace(day=1)
        n, u = _uren_in(s, m, min(volgende, nu + timedelta(seconds=1)))
        maanden.append({"maand": m.strftime("%Y-%m"), "keer": n, "uren": round(u, 1)})
        m = volgende
    bron_tot = {}
    for start, eind, bronnen, _ in s:
        if start >= jaar:
            for b, sec in bronnen.items():
                bron_tot[b] = bron_tot.get(b, 0) + sec
    totaal_n, totaal_u = len(s), sum((e - b).total_seconds() for b, e, _, _ in s) / 3600
    laatste = [{
        "start": _ts(b), "eind": None if loopt else _ts(e), "loopt": loopt,
        "minuten": round((e - b).total_seconds() / 60),
        "bron": max(br, key=br.get) if br else None,
    } for b, e, br, loopt in reversed(s[-10:])]
    return {
        "perioden": perioden,
        "dagen": dagen,
        "maanden": maanden,
        "bronnen_jaar": {k: round(v / 3600, 1) for k, v in sorted(bron_tot.items(), key=lambda x: -x[1])},
        "laatste": laatste,
        "totaal": {"keer": totaal_n, "uren": round(totaal_u, 1),
                   "sinds": _ts(s[0][0]) if s else None},
        "gem_sessie_min": round(totaal_u * 60 / totaal_n) if totaal_n else None,
    }


def importeer(paren, pad=None) -> int:
    """Oude aan/uit-momenten (bv. het Domoticz-log) als afgesloten sessies, zonder bron.
    `paren` = [(start, eind)] als datetime. Slaat over wat al overlapt."""
    n = 0
    with _lock, _db(pad) as con:
        for start, eind in paren:
            if con.execute("SELECT 1 FROM sessies WHERE start < ? AND COALESCE(eind, laatst) > ?",
                           (_ts(eind), _ts(start))).fetchone():
                continue
            con.execute("INSERT INTO sessies (start, eind, laatst, bronnen) VALUES (?, ?, ?, '{}')",
                        (_ts(start), _ts(eind), _ts(eind)))
            n += 1
    return n


if __name__ == "__main__":
    print(json.dumps(overzicht(), indent=1, ensure_ascii=False))
