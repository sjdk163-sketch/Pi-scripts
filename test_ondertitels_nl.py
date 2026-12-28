import json
import os
import random
import tempfile
import unittest

import ondertitels_nl as o


def _film(n=400, seed=1):
    rnd, t, cues = random.Random(seed), 30.0, []
    for i in range(n):
        t += rnd.uniform(0.5, 8)
        d = rnd.uniform(1, 4)
        cues.append(o.Cue(t, t + d, f"regel {i}"))
        t += d
    return cues


class TestSync(unittest.TestCase):
    def test_gelijk_is_synchroon(self):
        en = _film()
        self.assertEqual(o.oordeel(o.sync_analyse(en, en)), "synchroon")

    def test_vaste_verschuiving_wordt_gevonden(self):
        en = _film()
        nl = [o.Cue(c.start - 3.4, c.eind - 3.4, c.tekst) for c in en]
        a = o.sync_analyse(nl, en)
        self.assertEqual(o.oordeel(a), "corrigeren")
        self.assertAlmostEqual(a["verschuiving_s"], 3.4, delta=0.15)

    def test_framerate_25_naar_23976(self):
        en = _film()
        f = (24000 / 1001) / 25
        nl = [o.Cue(c.start * f, c.eind * f, c.tekst) for c in en]
        a = o.sync_analyse(nl, en)
        self.assertEqual(a["naam"], "25→23,976")
        gecorrigeerd = o.pas_toe(nl, a)
        self.assertAlmostEqual(gecorrigeerd[-1].start, en[-1].start, delta=0.3)

    def test_andere_film_past_niet(self):
        self.assertEqual(o.oordeel(o.sync_analyse(_film(seed=2), _film(seed=3))), "past_niet")


class TestVertaal(unittest.TestCase):
    def test_tijden_blijven_en_alle_nummers_terug(self):
        en = _film(n=320)

        def nep(prompt):
            blok = json.loads(prompt[prompt.rfind("{", 0, prompt.find('"1"')):])
            return "```json\n" + json.dumps({k: "NL " + v for k, v in blok.items()}) + "\n```"
        nl = o.vertaal(en, "test", claude=nep)
        self.assertEqual(len(nl), 320)
        self.assertTrue(all(a.start == b.start and b.tekst == "NL " + a.tekst for a, b in zip(en, nl)))

    def test_ontbrekend_nummer_faalt(self):
        def nep(prompt):
            return json.dumps({"1": "alleen een"})
        with self.assertRaises(RuntimeError):
            o.vertaal(_film(n=5), "test", claude=nep)


class TestSrt(unittest.TestCase):
    def test_schrijven_en_lezen(self):
        pad = os.path.join(tempfile.mkdtemp(), "x.srt")
        o.schrijf_srt(pad, [o.Cue(1.5, 3.25, "Hallo\n<i>daar</i>")])
        c = o.lees_srt(pad)[0]
        self.assertEqual((c.start, c.eind, c.tekst), (1.5, 3.25, "Hallo\n<i>daar</i>"))


if __name__ == "__main__":
    unittest.main()
