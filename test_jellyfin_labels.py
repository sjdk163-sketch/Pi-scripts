import json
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
    assert jl.categorie([a("ac3"), a("dts", "DTS")]) == "dts"                  # DTS gaat voor kwaliteit
    assert jl.categorie([a("eac3", "Dolby Digital Plus + Dolby Atmos"), a("dts", "DTS")]) is None  # Atmos gaat voor
    assert jl.categorie([a("ac3"), a("dts", "DTS", titel="Commentary")]) is None  # DTS-commentaar telt niet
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
        self.namen = {}
        self.genres = {}

    def gebruiker(self):
        return "u"

    def titels(self):
        return self.items

    def afspeellijst(self, naam, uid, maken=True):
        if naam not in self.colls and maken:
            self.colls[naam] = set()
        return naam if naam in self.colls else None

    def leden(self, pid, uid):
        return {i: [f"regel-{i}"] for i in self.colls[pid]}

    def toevoegen(self, pid, uid, ids):
        self.colls[pid] |= set(ids)

    def weghalen(self, pid, regels):
        self.colls[pid] -= {r.removeprefix("regel-") for r in regels}

    def item_bijwerken(self, item_id, uid, tags, naam, sorteernaam, genres):
        self.tags[item_id] = tags
        self.genres[item_id] = genres
        self.namen[item_id] = (naam, sorteernaam)


def test_gelijktrekken():
    jf = NepJellyfin()
    nieuw = jl.gelijktrekken(jf, {"/F/Dune": "pi4", "/F/Skyfall": "dts", "/F/Weg": "dts"}, log=lambda t: None)
    assert jf.colls["Beter op de Pi 4"] == {"d"}
    assert jf.colls["DTS"] == {"s"}                      # "Oud" eruit, Skyfall erin
    assert jf.tags["d"] == ["Sci-Fi", "Pi4"]             # bestaande tag blijft
    assert jf.tags["o"] == []                            # DTS-tag weg
    assert sorted(nieuw) == ["Dune (Pi4)", "Skyfall (DTS)"]
    assert jf.namen["d"] == ("Dune · Pi4", "Dune")
    assert jf.namen["s"] == ("Skyfall · DTS", "Skyfall")
    assert jf.namen["o"] == ("Oud", "Oud")


def test_titel_wisselt_en_verdwijnt():
    jf = NepJellyfin()
    jf.items["/F/Dune"]["Name"] = "Dune · DTS"
    jf.items["/F/Dune"]["Tags"] = ["DTS"]
    jl.gelijktrekken(jf, {"/F/Dune": "pi4"}, log=lambda t: None)
    assert jf.namen["d"] == ("Dune · Pi4", "Dune") and jf.tags["d"] == ["Pi4"]
    jl.gelijktrekken(jf, {}, log=lambda t: None)
    assert jf.namen["d"] == ("Dune", "Dune") and jf.tags["d"] == []


def test_dry_run_wijzigt_niets():
    jf = NepJellyfin()
    jl.gelijktrekken(jf, {"/F/Dune": "pi4"}, dry_run=True, log=lambda t: None)
    assert "Beter op de Pi 4" not in jf.colls and jf.tags == {}


class NepCollecties(NepJellyfin):
    def __init__(self):
        super().__init__()
        self.bond = {"b1": "645", "b2": "645"}
        self.losse = {"x": None}
        self.toegevoegd = {}

    def collecties(self, uid):
        return [("bond", "James Bond Collection", self.bond), ("eigen", "Favorieten", self.losse)]

    def films_per_reeks(self):
        return {"645": {"b1": "Dr. No", "b2": "Goldfinger", "b3": "Skyfall"}, "10": {"s1": "Star Wars"}}

    def collectie_aanvullen(self, cid, ids):
        self.toegevoegd[cid] = set(ids)


def test_collectie_aanvullen():
    jf = NepCollecties()
    gemeld = jl.collecties_aanvullen(jf, log=lambda t: None)
    assert jf.toegevoegd == {"bond": {"b3"}}          # alleen de ontbrekende Bond-film
    assert gemeld == ["James Bond Collection: Skyfall"]
    jf2 = NepCollecties()
    jl.collecties_aanvullen(jf2, dry_run=True, log=lambda t: None)
    assert jf2.toegevoegd == {}


def test_atmos_genre():
    assert jl.heeft_atmos([a("eac3", "Dolby Digital Plus + Dolby Atmos")])
    assert not jl.heeft_atmos([a("eac3", "Dolby Digital Plus")])
    jf = NepJellyfin()
    jf.items["/F/Skyfall"]["Genres"] = ["Actie", "Atmos"]
    jf.items["/F/Dune"]["Genres"] = ["Sci-Fi"]
    jl.gelijktrekken(jf, {}, log=lambda t: None, atmos={"/F/Dune"})
    assert jf.genres["d"] == ["Sci-Fi", "Atmos"]
    assert jf.genres["s"] == ["Actie"]                  # Atmos weg, rest blijft


def test_genres_nl():
    assert jl.genres_nl(["Action", "Actie", "Drama", "Science Fiction"]) == ["Actie", "Drama", "Sciencefiction"]
    jf = NepJellyfin()
    jf.items["/F/Skyfall"]["Genres"] = ["Adventure", "Action", "Thriller"]
    jl.gelijktrekken(jf, {}, log=lambda t: None)
    assert jf.genres["s"] == ["Avontuur", "Actie", "Thriller"]


def test_handmatig_naamslot_blijft():
    class Nep(jl.Jellyfin):
        def __init__(self, item):
            self.item, self.gepost = item, None
        def _req(self, pad, data=None, method=None):
            if data is None:
                return dict(self.item)
            self.gepost = json.loads(data)
    hand = Nep({"Name": "Keeping Up Appearances", "LockedFields": ["Name"]})
    hand.item_bijwerken("x", "u", [], "Keeping Up Appearances", "Keeping Up Appearances", ["Komedie"])
    assert hand.gepost["LockedFields"] == ["Name"]
    # label eraf: het slot van het label gaat wel los
    label = Nep({"Name": "Dune · Pi4", "LockedFields": ["Name"]})
    label.item_bijwerken("x", "u", [], "Dune", "Dune", [])
    assert label.gepost["LockedFields"] == []
