#!/usr/bin/env python3
"""DVD-ondertitels (VobSub, codec dvd_subtitle) uit een video omzetten naar .srt.

DVD-ondertitels zijn plaatjes, geen tekst: Jellyfin kan ze tonen, maar ze zijn niet
te vertalen. Dit script haalt de ruwe ondertitelpakketten met hun tijden via
ffprobe op, decodeert elk pakket (SPU: run-length gecodeerd, twee velden) tot een
zwart-op-wit plaatje en laat tesseract de tekst lezen.

Gebruikt door ondertitels_nl.py als er geen Engelse tekstondertitel is, zodat de
vertaling naar het Nederlands ook voor zulke downloads werkt.

Los gebruik: vobsub_ocr.py video.mkv spoor-index uit.srt
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter

from PIL import Image

FFPROBE = next((p for p in ("/usr/lib/jellyfin-ffmpeg/ffprobe", "/usr/bin/ffprobe")
                if os.path.exists(p)), "ffprobe")
TESSERACT = shutil.which("tesseract") or "/usr/bin/tesseract"
TESSERACT_TIMEOUT_S = 1800
STANDAARD_DUUR_S = 3.0       # als een pakket geen stoptijd heeft
MARGE = 20                   # witte rand rond de tekst, helpt tesseract


def beschikbaar() -> bool:
    return os.path.exists(TESSERACT)


def pakketten(video: str, index: int) -> list:
    """[(pts_s, duur_s | None, bytes)] van één ondertitelspoor."""
    out = subprocess.run([FFPROBE, "-v", "error", "-select_streams", str(index), "-show_packets",
                          "-show_data", "-of", "default", "-i", video],
                         capture_output=True, text=True, check=True, timeout=600).stdout
    res = []
    for blok in out.split("[/PACKET]"):
        m = re.search(r"pts_time=([\d.]+)", blok)
        if not m:
            continue
        dm = re.search(r"duration_time=([\d.]+)", blok)
        data = bytearray()
        for regel in blok.split("data=", 1)[-1].splitlines() if "data=" in blok else []:
            h = re.match(r"[0-9a-f]{8}: ((?:[0-9a-f]{2,4} ?){1,8})", regel.strip())
            if h:
                data += bytes.fromhex(h.group(1).replace(" ", ""))
        res.append((float(m.group(1)), float(dm.group(1)) if dm else None, bytes(data)))
    return res


def decodeer(spu: bytes):
    """Eén SPU-pakket -> (start_s, stop_s | None, pixels[y][x] met kleurindex 0-3, alpha[4])
    of None als het pakket niet te lezen is. Tijden zijn relatief aan het pakket."""
    if len(spu) < 4:
        return None
    ctrl = int.from_bytes(spu[2:4], "big")
    alpha = [0, 15, 15, 15]
    x1 = x2 = y1 = y2 = 0
    off = [0, 0]
    start, stop = 0.0, None
    pos, gezien = ctrl, set()
    while pos + 4 <= len(spu) and pos not in gezien:
        gezien.add(pos)
        delay = int.from_bytes(spu[pos:pos + 2], "big") * 1024 / 90000
        volgende = int.from_bytes(spu[pos + 2:pos + 4], "big")
        i = pos + 4
        while i < len(spu):
            c = spu[i]
            i += 1
            if c in (0x00, 0x01):
                start = delay
            elif c == 0x02:
                stop = delay
            elif c == 0x03:
                i += 2                      # palet: voor OCR niet nodig
            elif c == 0x04:
                b = spu[i:i + 2]
                alpha = [b[1] & 15, b[1] >> 4, b[0] & 15, b[0] >> 4]
                i += 2
            elif c == 0x05:
                b = spu[i:i + 6]
                x1, x2 = (b[0] << 4) | (b[1] >> 4), ((b[1] & 15) << 8) | b[2]
                y1, y2 = (b[3] << 4) | (b[4] >> 4), ((b[4] & 15) << 8) | b[5]
                i += 6
            elif c == 0x06:
                off = [int.from_bytes(spu[i:i + 2], "big"), int.from_bytes(spu[i + 2:i + 4], "big")]
                i += 4
            else:                           # 0xFF of onbekend: einde van dit blok
                break
        if volgende == pos:
            break
        pos = volgende
    w, h = x2 - x1 + 1, y2 - y1 + 1
    if not (0 < w <= 2000 and 0 < h <= 2000):
        return None
    pix = [[0] * w for _ in range(h)]
    for veld in (0, 1):
        p = off[veld] * 2                   # positie in nibbles

        def nib():
            nonlocal p
            b = spu[p // 2] if p // 2 < len(spu) else 0
            p += 1
            return (b >> 4) if p % 2 else (b & 15)

        for y in range(veld, h, 2):
            x = 0
            while x < w:
                v = nib()                   # codes van 1 tot 4 nibbles lang
                if v < 0x4:
                    v = (v << 4) | nib()
                    if v < 0x10:
                        v = (v << 4) | nib()
                        if v < 0x40:
                            v = (v << 4) | nib()
                n, kleur = v >> 2, v & 3
                if n == 0:
                    n = w - x               # tot het einde van de regel
                for _ in range(min(n, w - x)):
                    pix[y][x] = kleur
                    x += 1
            if p % 2:
                p += 1                      # elke regel begint op een hele byte
    return start, stop, pix, alpha


def tekstkleuren(subs: list) -> set:
    """Welke kleurindexen de letters zijn: alle zichtbare, behalve de rand
    (de index die relatief het vaakst aan het transparante grenst)."""
    telling, rand = Counter(), Counter()
    for _, _, pix, alpha in subs[:40]:
        for rij in pix:
            for x, c in enumerate(rij):
                if alpha[c] == 0:
                    continue
                telling[c] += 1
                if x + 1 < len(rij) and alpha[rij[x + 1]] == 0:
                    rand[c] += 1
    zichtbaar = set(telling)
    if len(zichtbaar) <= 1:
        return zichtbaar
    return zichtbaar - {max(zichtbaar, key=lambda c: rand[c] / telling[c])}


def naar_beeld(pix: list, kleuren: set) -> Image.Image:
    h, w = len(pix), len(pix[0])
    img = Image.new("L", (w + 2 * MARGE, h + 2 * MARGE), 255)
    px = img.load()
    for y, rij in enumerate(pix):
        for x, c in enumerate(rij):
            if c in kleuren:
                px[x + MARGE, y + MARGE] = 0
    return img.resize((img.width * 2, img.height * 2))


def _tijd(s: float) -> str:
    ms = int(round(s * 1000))
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"


def ocr_naar_srt(video: str, index: int, uit: str) -> int:
    """Spoor `index` van `video` als .srt naar `uit`. Geeft het aantal regels terug."""
    subs = []
    for pts, duur, data in pakketten(video, index):
        d = decodeer(data)
        if d:
            start, stop, pix, alpha = d
            subs.append((pts + start, pts + (stop if stop else (duur or STANDAARD_DUUR_S)), pix, alpha))
    if not subs:
        return 0
    kleuren = tekstkleuren(subs)
    with tempfile.TemporaryDirectory() as tmp:
        lijst = os.path.join(tmp, "lijst.txt")
        with open(lijst, "w") as f:
            for n, (_, _, pix, _) in enumerate(subs):
                pad = os.path.join(tmp, f"{n:05}.png")
                naar_beeld(pix, kleuren).save(pad)
                f.write(pad + "\n")
        tekst = subprocess.run([TESSERACT, lijst, "stdout", "-l", "eng", "--psm", "6"],
                               capture_output=True, text=True, timeout=TESSERACT_TIMEOUT_S).stdout
    regels = []
    for (b, e, _, _), pagina in zip(subs, tekst.split("\f")):
        t = "\n".join(r.strip() for r in pagina.strip().splitlines() if r.strip()).replace("|", "I")
        if t:
            regels.append((b, e, t))
    with open(uit, "w", encoding="utf-8") as f:
        for n, (b, e, t) in enumerate(regels, 1):
            f.write(f"{n}\n{_tijd(b)} --> {_tijd(e)}\n{t}\n\n")
    return len(regels)


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    print(ocr_naar_srt(sys.argv[1], int(sys.argv[2]), sys.argv[3]), "regels")
