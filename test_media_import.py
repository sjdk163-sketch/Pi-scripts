"""Tests voor het kiezen van de hoofdvideo en het taalfilter op ondertitels."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import media_import as m  # noqa: E402

MB = 1024 * 1024


def _video(map_, naam, mb):
    pad = os.path.join(map_, naam)
    os.makedirs(os.path.dirname(pad), exist_ok=True)
    with open(pad, "wb") as f:
        f.truncate(int(mb * MB))  # leeg bestand van de juiste grootte
    return pad


def test_reclame_valt_af(tmp_path):
    bron = tmp_path / "Oceans.Eleven.2001.1080p.BluRay.H264.AAC-RARBG"
    film = _video(bron, "Oceans.Eleven.2001.1080p.BluRay.H264.AAC-RARBG.mp4", 2300)
    promo = _video(bron, "RARBG.com.mp4", 1)
    houden, weg = m.hoofdvideos([film, promo], str(bron))
    assert houden == [film] and weg == [promo]


def test_extras_bij_film_vallen_af(tmp_path):
    bron = tmp_path / "Bridge of Spies (2015) (1080p BluRay x265 HEVC 10bit AAC 7.1 Silence)"
    film = _video(bron, "Bridge of Spies (2015) (1080p BluRay x265 Silence).mkv", 6400)
    extras = [_video(bron, n, 400) for n in ("A Case of the Cold War - Bridge of Spies.mkv",
                                             "Berlin 1961 Re-Creating - The Divide.mkv", "U-2 Spy Plane.mkv")]
    houden, weg = m.hoofdvideos([film] + extras, str(bron))
    assert houden == [film] and sorted(weg) == sorted(extras)


def test_filmcollectie_blijft_heel(tmp_path):
    bron = tmp_path / "Rambo Collection 1982-2008 1080p"
    films = [_video(bron, f"Rambo.{j}.1080p.mkv", mb) for j, mb in ((1982, 2000), (1985, 2200), (1988, 2100))]
    houden, weg = m.hoofdvideos(films, str(bron))
    assert sorted(houden) == sorted(films) and weg == []


def test_seriepakket_houdt_korte_afleveringen(tmp_path):
    bron = tmp_path / "Fawlty.Towers.S01.DVDRip"
    afl = [_video(bron, f"Fawlty.Towers.S01E0{i}.avi", 350) for i in range(1, 6)]
    kort = _video(bron, "Fawlty.Towers.S01E06.avi", 60)
    houden, weg = m.hoofdvideos(afl + [kort], str(bron))
    assert kort in houden and weg == []


def test_losse_video_ongemoeid(tmp_path):
    film = _video(tmp_path, "Film.2020.mkv", 10)
    assert m.hoofdvideos([film], str(film)) == ([film], [])


def test_taalfilter_ondertitels():
    assert m.sub_taal_gewenst(".nl.srt") and m.sub_taal_gewenst(".nld.srt")
    assert m.sub_taal_gewenst(".eng.srt") and m.sub_taal_gewenst(".en.forced.srt")
    assert m.sub_taal_gewenst(".srt") and m.sub_taal_gewenst(".1.srt") and m.sub_taal_gewenst(".nl.hi.srt")
    assert m.sub_taal_gewenst(".hi.srt")  # slechthorend zonder taal: houden
    for vreemd in (".ara.srt", ".sv.srt", ".deu.srt", ".zho.srt"):
        assert not m.sub_taal_gewenst(vreemd)


def test_taal_uit_kale_bestandsnaam():
    assert m.sub_achtervoegsel("/x/Subs/Ara.srt", "Film", 1) == ".ara.srt"
    assert m.sub_achtervoegsel("/x/Subs/Dut.srt", "Film", 1) == ".nld.srt"
    assert m.sub_achtervoegsel("/x/Subs/English.srt", "Film", 1) == ".eng.srt"


def test_talen_van():
    assert m.talen_van(".nld.srt") == "nl" and m.talen_van(".nl.srt") == "nl"
    assert m.talen_van(".eng.srt") == "en" and m.talen_van(".en.forced.srt") == "en"
    assert m.talen_van(".srt") is None and m.talen_van(".ara.srt") is None


def test_alleen_ontbrekende_talen_zoeken(tmp_path, monkeypatch):
    """Download met Subs/Dut.srt en Subs/English.srt: niet online zoeken, en geen dubbele ondertitels."""
    bron = tmp_path / "BTDownload" / "Oceans.Eleven.2001.1080p.BluRay.H264.AAC-RARBG"
    _video(bron, "Oceans.Eleven.2001.1080p.BluRay.H264.AAC-RARBG.mp4", 30)
    for taal in ("Dut", "English", "Ara"):
        (bron / "Subs").mkdir(exist_ok=True)
        (bron / "Subs" / f"{taal}.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nx\n")
    films = tmp_path / "Films"
    monkeypatch.setattr(m, "FILMS", str(films))
    monkeypatch.setattr(m, "DRY_RUN", False)
    monkeypatch.setattr(m, "log", lambda msg: None)  # niet in het echte media_import.log schrijven
    gezocht = []
    monkeypatch.setattr(m, "ondertitels_zoeken", lambda v, r, talen=None: gezocht.append(talen) or 0)
    resultaat = {"films": [], "series": [], "twijfel": [], "fout": [], "nieuwe_mappen": set(), "subs": 0,
                 "geimporteerd": []}
    m.verwerk(str(bron), resultaat)
    doel = films / "Oceans Eleven (2001)"
    assert gezocht == []
    assert sorted(os.listdir(doel)) == ["Oceans Eleven (2001).eng.srt", "Oceans Eleven (2001).mp4",
                                        "Oceans Eleven (2001).nld.srt"]


def test_jaartal_als_seizoen_is_film():
    naam = "The.Empire.Strikes.Back.1980.D+80.v2.3.2160p.UHD.BluRay.x265.HEVC.DTS-SARTRE"
    doel, soort, label = m.doel_voor(f"/x/{naam}/{naam}.mkv", f"/x/{naam}")
    assert soort == "film"
    assert doel.endswith("The Empire Strikes Back (1980)/The Empire Strikes Back (1980).mkv")


def test_echte_jaarseizoen_blijft_serie():
    doel, soort, _ = m.doel_voor("/x/Show.S2023E05.1080p.mkv", "/x/Show.S2023E05.1080p.mkv")
    assert soort == "serie"
