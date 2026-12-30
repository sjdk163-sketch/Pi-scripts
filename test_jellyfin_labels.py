import os
import tempfile

import jellyfin_labels as jl


def a(codec, profiel=None, titel=None):
    s = {"codec_type": "audio", "codec_name": codec}
    if profiel:
        s["profile"] = profiel
    if titel:
        s["tags"] = {"title": titel}
    return s


def test_categorie():
    assert jl.categorie([a("dts", "DTS-HD MA")]) == "pi4"                      # The Odyssey
    assert jl.categorie([a("ac3"), a("dts", "DTS-HD MA"), a("truehd")]) == "pi4"  # Dune
    assert jl.categorie([a("eac3", "Dolby Digital Plus + Dolby Atmos")]) is None  # tv kan dit zelf
    assert jl.categorie([a("dts", "DTS")]) == "dts"
    assert jl.categorie([a("ac3"), a("dts", "DTS")]) is None                   # tv-spoor aanwezig
    assert jl.categorie([a("mp3")]) is None                                     # oude avi
    assert jl.categorie([a("aac"), a("truehd", titel="Commentary")]) is None   # commentaar telt niet
    assert jl.categorie(None) is None                                           # kapot/geen beeld


def test_beste_per_titel():
    assert jl.beste({None, "dts", "pi4"}) == "pi4"
    assert jl.beste({None, "dts"}) == "dts"
    assert jl.beste({None}) is None


def test_indeling_met_cache(monkeypatch):
    with tempfile.TemporaryDirectory() as d:
        films = os.path.join(d, "Films")
        for naam in ("Dune (2021)", "Skyfall (2012)", "Spy (2015)"):
            os.makedirs(os.path.join(films, naam, "extras"))
            open(os.path.join(films, naam, naam + ".mkv"), "w").close()
            open(os.path.join(films, naam, "extras", "trailer.mkv"), "w").close()
        monkeypatch.setattr(jl, "BIBLIOTHEEK", (films,))
        sporen = {"Dune": [a("truehd")], "Skyfall": [a("dts")], "Spy": [a("ac3")]}
        gevraagd = []

        def probe(pad):
            gevraagd.append(pad)
            return sporen[os.path.basename(pad).split(" (")[0]]

        cache = {}
        doel = jl.indeling(cache, probe)
        assert doel == {os.path.join(films, "Dune (2021)"): "pi4",
                        os.path.join(films, "Skyfall (2012)"): "dts"}
        assert len(gevraagd) == 3                       # extras niet bekeken
        jl.indeling(cache, probe)
        assert len(gevraagd) == 3                       # tweede keer uit de cache


class NepJellyfin:
    def __init__(self):
        self.items = {"/F/Dune": {"Id": "d", "Name": "Dune", "Tags": ["Sci-Fi"]},
                      "/F/Skyfall": {"Id": "s", "Name": "Skyfall", "Tags": []},
                      "/F/Oud": {"Id": "o", "Name": "Oud", "Tags": ["DTS"]}}
        self.colls = {"DTS": {"o"}}
        self.tags = {}

    def gebruiker(self):
        return "u"

    def titels(self):
        return self.items

    def collectie(self, naam, maken=True):
        if naam not in self.colls and maken:
            self.colls[naam] = set()
        return naam if naam in self.colls else None

    def leden(self, cid, uid):
        return set(self.colls[cid])

    def leden_wijzigen(self, cid, ids, erbij):
        self.colls[cid] = self.colls[cid] | set(ids) if erbij else self.colls[cid] - set(ids)

    def tags_zetten(self, item_id, uid, tags):
        self.tags[item_id] = tags


def test_gelijktrekken():
    jf = NepJellyfin()
    nieuw = jl.gelijktrekken(jf, {"/F/Dune": "pi4", "/F/Skyfall": "dts", "/F/Weg": "dts"}, log=lambda t: None)
    assert jf.colls["Beter op de Pi 4"] == {"d"}
    assert jf.colls["DTS"] == {"s"}                      # "Oud" eruit, Skyfall erin
    assert jf.tags["d"] == ["Sci-Fi", "Pi4"]             # bestaande tag blijft
    assert jf.tags["o"] == []                            # DTS-tag weg
    assert sorted(nieuw) == ["Dune (Pi4)", "Skyfall (DTS)"]


def test_dry_run_wijzigt_niets():
    jf = NepJellyfin()
    jl.gelijktrekken(jf, {"/F/Dune": "pi4"}, dry_run=True, log=lambda t: None)
    assert "Beter op de Pi 4" not in jf.colls and jf.tags == {}
