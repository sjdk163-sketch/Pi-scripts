from datetime import datetime, timedelta

import denon_gebruik as g

T0 = datetime(2027, 1, 1, 20, 0, 0)


def poll(pad, aan, bron, minuten):
    g.waarneming(aan, bron, T0 + timedelta(minutes=minuten), pad=pad)


def test_sessie_met_bronnen(tmp_path):
    pad = tmp_path / "d.db"
    for m in range(0, 61):           # 20:00-21:00 aan: eerst TV, vanaf 20:30 Pi 4
        poll(pad, True, "TV" if m < 30 else "Pi 4", m)
    poll(pad, False, None, 61)
    o = g.overzicht(pad, nu=T0 + timedelta(hours=2))
    assert o["perioden"]["vandaag"] == {"keer": 1, "uren": 1.02}
    assert o["laatste"][0]["minuten"] == 61 and o["laatste"][0]["bron"] in ("TV", "Pi 4")
    assert set(o["bronnen_jaar"]) == {"TV", "Pi 4"}


def test_weggevallen_eindigt_bij_laatst(tmp_path):
    pad = tmp_path / "d.db"
    for m in range(0, 11):
        poll(pad, True, "TV", m)
    for m in range(120, 125):        # na 2 uur weer waarnemingen: nieuwe sessie
        poll(pad, True, "TV", m)
    poll(pad, False, None, 125)
    o = g.overzicht(pad, nu=T0 + timedelta(hours=3))
    assert o["perioden"]["vandaag"]["keer"] == 2
    assert abs(o["perioden"]["vandaag"]["uren"] - (10 + 5) / 60) < 0.01


def test_korte_tik_telt_niet(tmp_path):
    pad = tmp_path / "d.db"
    g.waarneming(True, "TV", T0, pad=pad)
    g.waarneming(False, None, T0 + timedelta(seconds=20), pad=pad)
    assert g.overzicht(pad, nu=T0 + timedelta(hours=1))["totaal"]["keer"] == 0


def test_open_sessie_loopt_tot_nu(tmp_path):
    pad = tmp_path / "d.db"
    poll(pad, True, "TV", 0)
    poll(pad, True, "TV", 1)
    o = g.overzicht(pad, nu=T0 + timedelta(minutes=2))
    assert o["laatste"][0]["loopt"] and o["laatste"][0]["eind"] is None


def test_sessie_over_middernacht_gesplitst(tmp_path):
    pad = tmp_path / "d.db"
    g.importeer([(datetime(2027, 1, 1, 23, 0), datetime(2027, 1, 2, 1, 0))], pad=pad)
    o = g.overzicht(pad, nu=datetime(2027, 1, 2, 12, 0))
    assert o["dagen"][-1] == {"dag": "2027-01-02", "keer": 0, "uren": 1.0}
    assert o["dagen"][-2] == {"dag": "2027-01-01", "keer": 1, "uren": 1.0}


def test_importeer_slaat_overlap_over(tmp_path):
    pad = tmp_path / "d.db"
    p = [(datetime(2026, 12, 30, 20), datetime(2026, 12, 30, 22))]
    assert g.importeer(p, pad=pad) == 1
    assert g.importeer(p, pad=pad) == 0
