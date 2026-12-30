import os
import tempfile
import unittest
from unittest import mock

import ondertitels_nl as o
import vobsub_ocr as v


def _rle_regel(rij):
    """Eén pixelregel als SPU-run-lengtes (nibbles)."""
    nibs, x = [], 0
    while x < len(rij):
        kleur, n = rij[x], 1
        while x + n < len(rij) and rij[x + n] == kleur and n < 255:
            n += 1
        code = (n << 2) | kleur
        if n < 4:
            nibs += [code]
        elif n < 16:
            nibs += [code >> 4, code & 15]
        elif n < 64:
            nibs += [code >> 8, (code >> 4) & 15, code & 15]
        else:
            nibs += [0, code >> 8, (code >> 4) & 15, code & 15]
        x += n
    if len(nibs) % 2:
        nibs.append(0)
    return bytes((nibs[i] << 4) | nibs[i + 1] for i in range(0, len(nibs), 2))


def _spu(pix, start_ticks=0, stop_ticks=300):
    """Bouw een SPU-pakket: velden (even/oneven regels) + besturingsblokken."""
    w, h = len(pix[0]), len(pix)
    veld0 = b"".join(_rle_regel(pix[y]) for y in range(0, h, 2))
    veld1 = b"".join(_rle_regel(pix[y]) for y in range(1, h, 2))
    off0, off1 = 4, 4 + len(veld0)
    ctrl = 4 + len(veld0) + len(veld1)
    x1, y1, x2, y2 = 100, 400, 100 + w - 1, 400 + h - 1
    blok2 = ctrl + 0  # wordt hieronder gezet
    eerste = bytearray()
    eerste += start_ticks.to_bytes(2, "big")
    blok1_len = 4 + 1 + 3 + 3 + 7 + 5 + 1
    blok2 = ctrl + blok1_len
    eerste += blok2.to_bytes(2, "big")
    eerste += b"\x01"                                  # start
    eerste += b"\x03\x01\x23"                          # palet
    eerste += b"\x04\xff\xf0"                          # alpha: index 0 transparant
    eerste += bytes([0x05, x1 >> 4, ((x1 & 15) << 4) | (x2 >> 8), x2 & 255,
                     y1 >> 4, ((y1 & 15) << 4) | (y2 >> 8), y2 & 255])
    eerste += b"\x06" + off0.to_bytes(2, "big") + off1.to_bytes(2, "big")
    eerste += b"\xff"
    tweede = stop_ticks.to_bytes(2, "big") + blok2.to_bytes(2, "big") + b"\x02\xff"
    lichaam = veld0 + veld1 + bytes(eerste) + tweede
    return (4 + len(lichaam)).to_bytes(2, "big") + ctrl.to_bytes(2, "big") + lichaam


class TestDecodeer(unittest.TestCase):
    def test_plaatje_komt_terug(self):
        # rand (1) rond letters (2), achtergrond transparant (0), met lange en korte runs
        w, h = 90, 9
        pix = [[0] * w for _ in range(h)]
        for y in range(2, 7):
            for x in range(5, 85):
                pix[y][x] = 1
            for x in range(8, 82, 3):
                pix[y][x] = 2
        d = v.decodeer(_spu(pix))
        self.assertIsNotNone(d)
        start, stop, terug, alpha = d
        self.assertEqual(terug, pix)
        self.assertEqual(alpha[0], 0)
        self.assertAlmostEqual(stop, 300 * 1024 / 90000)

    def test_rommel_geeft_none(self):
        self.assertIsNone(v.decodeer(b"\x00\x01"))

    def test_tekstkleur_is_niet_de_rand(self):
        pix = [[0, 1, 2, 2, 2, 1, 0]] * 3
        self.assertEqual(v.tekstkleuren([(0, 1, pix, [0, 15, 15, 15])]), {2})


class TestVerwerkOcr(unittest.TestCase):
    def _video(self, d):
        pad = os.path.join(d, "Serie - S01E01 - Test.mkv")
        open(pad, "w").close()
        return pad

    def test_ocr_alleen_als_er_geen_engelse_tekst_is(self):
        with tempfile.TemporaryDirectory() as d:
            video = self._video(d)
            with open(os.path.join(d, "Serie - S01E01 - Test.en.srt"), "w") as f:
                f.write("".join(f"{i}\n00:00:{i:02},000 --> 00:00:{i:02},500\nhallo\n\n" for i in range(1, 30)))
            with mock.patch.object(o, "ingebakken_en", return_value=False), \
                 mock.patch.object(o, "corrigeer_op_geluid", return_value=None), \
                 mock.patch.object(o, "ocr_en") as ocr:
                o.verwerk(video, uitvoeren=False)
            ocr.assert_not_called()

    def test_ocr_levert_en_srt_en_vertaling(self):
        with tempfile.TemporaryDirectory() as d:
            video = self._video(d)

            def nep_ocr(_video, doel):
                o.schrijf_srt(doel, [o.Cue(i, i + 0.5, f"line {i}") for i in range(1, 30)])
                return True

            def nep_claude(prompt):
                import json
                import re
                nrs = re.findall(r'"(\d+)":', prompt)
                return json.dumps({n: f"regel {n}" for n in nrs})

            with mock.patch.object(o, "ingebakken_en", return_value=False), \
                 mock.patch.object(o, "ocr_en", side_effect=nep_ocr), \
                 mock.patch.object(o, "vertaal", side_effect=lambda en, t, c: en):
                st, tekst = o.verwerk(video, uitvoeren=True, claude=nep_claude)
            self.assertEqual(st, "vertaald")
            self.assertIn("OCR", tekst)
            self.assertTrue(os.path.exists(os.path.join(d, "Serie - S01E01 - Test.en.srt")))
            self.assertTrue(os.path.exists(os.path.join(d, "Serie - S01E01 - Test.nl.srt")))


if __name__ == "__main__":
    unittest.main()
