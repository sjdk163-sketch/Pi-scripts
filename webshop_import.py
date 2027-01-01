#!/usr/bin/env python3
"""Webshop vullen vanuit een spreadsheet + fotomap (monstera-minima.com, WooCommerce).

Map: /home/pi/ftp/Webshop  (Samba-share "SSD" → Webshop)
  producten.xlsx   één regel per product (zie tabblad "Uitleg")
  fotos/           001-1.jpg, 001-2.jpg, 002-1.jpg ...  (nr-volgnummer; -1 = hoofdfoto)
                   of per product een submap fotos/7/ met foto's onder willekeurige namen
                   (volgorde = opnamedatum; "hoofd" in de bestandsnaam = hoofdfoto)

Werkwijze:
  webshop_import.py              droog: controleert de spreadsheet en foto's, verandert niets
  webshop_import.py --teksten    schrijft ontbrekende Engelse teksten (uit de steekwoorden,
                                 via `claude -p`) terug in producten.xlsx, om na te kijken
  webshop_import.py --uitvoeren  teksten + foto's verkleinen (zonder EXIF/GPS) + producten
                                 aanmaken/bijwerken in de shop (op SKU, dus nooit dubbel)

Alleen de producten in de spreadsheet worden aangeraakt. Nieuwe producten zijn "concept"
tenzij de kolom status "live" zegt. De import zelf draait op de webshop-Pi als www-data
(webshop_import.php), zodat er geen wachtwoord of API-sleutel nodig is.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

import openpyxl
from PIL import Image, ImageOps

MAP = "/home/pi/ftp/Webshop"
XLSX = os.path.join(MAP, "producten.xlsx")
FOTOS = os.path.join(MAP, "fotos")
STAGING = "/home/pi/.cache/webshop_import"
SHOP = "pi@192.168.40.10"
SHOP_MAP = "/var/tmp/webshop_import"   # www-data moet erbij kunnen (/home/pi is 700)
PHP = "/home/pi/scripts/webshop_import.php"
CLAUDE = "/home/pi/.npm-global/bin/claude"
MAX_PX = 1600
SKU_PREFIX = "MM-"

KOLOMMEN = ["nr", "type", "naam", "prijs", "aanbieding", "voorraad", "categorie", "steekwoorden",
            "korte tekst", "lange tekst", "hoogte cm", "pot cm", "gewicht kg", "status"]
FOTO_RE = re.compile(r"^0*(\d+)-(\d+)\.(jpe?g|png|webp)$", re.I)

PROMPT = """You write product texts for Monstera Minima, a small Dutch webshop selling \
Rhaphidophora tetrasperma ("Monstera minima") plants and cuttings to mostly international customers.

For each product below write, in natural British English:
- "short": 1-2 sentences for the product summary (max ~35 words).
- "long": 60-140 words of HTML using only <p>, <ul>, <li>, <strong>. Friendly, knowledgeable, not pushy.

Rules: base the text on the keywords and the given facts only. Do not invent numbers, variegation, \
rarity or guarantees that are not in the keywords; general, well-known care tips for this plant are fine. \
Mention height and pot size if given. If type is "unique", the customer receives exactly the plant in \
the photos; if type is "batch", the customer receives a plant similar to the one pictured (each plant \
is slightly different). No emojis, no price, no shipping promises.

Answer with ONLY a JSON object {{"<nr>": {{"short": "...", "long": "..."}}, ...}}, no code block.

{producten}"""


def lees(pad=XLSX):
    wb = openpyxl.load_workbook(pad)
    ws = wb["Producten"]
    kop = [str(c.value or "").strip().lower() for c in ws[1]]
    ontbreekt = [k for k in KOLOMMEN if k not in kop]
    if ontbreekt:
        raise SystemExit(f"Kolommen ontbreken in {pad}: {', '.join(ontbreekt)}")
    rijen = []
    for r in range(2, ws.max_row + 1):
        w = {k: ws.cell(r, kop.index(k) + 1).value for k in KOLOMMEN}
        if all(v in (None, "") for v in w.values()):
            continue
        w["_rij"] = r
        rijen.append(w)
    return wb, ws, kop, rijen


def _getal(v, veld, fouten, rij, verplicht=False):
    if v in (None, ""):
        if verplicht:
            fouten.append(f"rij {rij}: {veld} ontbreekt")
        return None
    try:
        return float(str(v).replace(",", "."))
    except ValueError:
        fouten.append(f"rij {rij}: {veld} '{v}' is geen getal")
        return None


def controleer(rijen, fotos):
    """Geeft (producten, fouten, waarschuwingen)."""
    producten, fouten, waarsch, gezien = [], [], [], set()
    for w in rijen:
        r = w["_rij"]
        try:
            nr = int(float(w["nr"]))
        except (TypeError, ValueError):
            fouten.append(f"rij {r}: nr '{w['nr']}' is geen nummer")
            continue
        if nr in gezien:
            fouten.append(f"rij {r}: nr {nr} staat dubbel")
        gezien.add(nr)
        typ = str(w["type"] or "").strip().lower()
        if typ not in ("uniek", "batch"):
            fouten.append(f"rij {r}: type moet 'uniek' of 'batch' zijn, niet '{w['type'] or ''}'")
        naam = str(w["naam"] or "").strip()
        if not naam:
            fouten.append(f"rij {r}: naam ontbreekt")
        prijs = _getal(w["prijs"], "prijs", fouten, r, verplicht=True)
        aanb = _getal(w["aanbieding"], "aanbieding", fouten, r)
        if prijs is not None and aanb is not None and aanb >= prijs:
            fouten.append(f"rij {r}: aanbieding ({aanb}) moet lager zijn dan prijs ({prijs})")
        voorraad = _getal(w["voorraad"], "voorraad", fouten, r)
        if typ == "uniek":
            voorraad = 1 if voorraad is None else voorraad
            if voorraad not in (0, 1):
                fouten.append(f"rij {r}: een unieke plant heeft voorraad 1 (of 0 = verkocht)")
        status = str(w["status"] or "concept").strip().lower()
        if status not in ("concept", "live", "verborgen"):
            fouten.append(f"rij {r}: status moet concept, live of verborgen zijn")
        eigen = sorted(fotos.get(nr, []))
        if not eigen:
            waarsch.append(f"nr {nr}: geen foto's gevonden (fotos/{nr:03d}-1.jpg ... of map fotos/{nr}/)")
        if not (w["korte tekst"] and w["lange tekst"]) and not w["steekwoorden"]:
            waarsch.append(f"nr {nr}: geen steekwoorden en geen tekst")
        producten.append({
            "nr": nr, "sku": f"{SKU_PREFIX}{nr:03d}", "type": typ, "naam": naam,
            "prijs": prijs, "aanbieding": aanb,
            "voorraad": None if voorraad is None else int(voorraad),
            "categorieen": [c.strip() for c in str(w["categorie"] or "Monstera Minima").split(",") if c.strip()],
            "steekwoorden": str(w["steekwoorden"] or "").strip(),
            "korte_tekst": str(w["korte tekst"] or "").strip(),
            "lange_tekst": str(w["lange tekst"] or "").strip(),
            "hoogte": _getal(w["hoogte cm"], "hoogte cm", fouten, r),
            "pot": _getal(w["pot cm"], "pot cm", fouten, r),
            "gewicht": _getal(w["gewicht kg"], "gewicht kg", fouten, r),
            "status": status, "_rij": r, "_fotos": [p for _, p in eigen],
        })
    return producten, fouten, waarsch


MAP_RE = re.compile(r"^0*(\d+)(?:\D.*)?$")          # submap "7", "007" of "7 grote klimmer"
BEELD = (".jpg", ".jpeg", ".png", ".webp")


def _opnamedatum(pad):
    """EXIF-opnamedatum (DateTimeOriginal), anders de bestandsdatum; als sorteersleutel."""
    try:
        with Image.open(pad) as im:
            exif = im.getexif()
            d = exif.get_ifd(0x8769).get(36867) or exif.get(306)   # DateTimeOriginal / DateTime
            if d:
                return str(d).replace(":", "-", 2)
    except Exception:
        pass
    import datetime
    return datetime.datetime.fromtimestamp(os.path.getmtime(pad)).strftime("%Y-%m-%d %H:%M:%S")


def zoek_fotos(map_=FOTOS):
    """Geeft ({nr: [(volgorde, pad), ...]}, overgeslagen, fouten).

    Twee manieren, per product te kiezen:
      fotos/007-1.jpg, 007-2.jpg ...   volgorde = het getal na het streepje
      fotos/7/<willekeurige namen>     volgorde = opnamedatum; een bestand met "hoofd" in
                                       de naam wordt altijd de hoofdfoto
    """
    plat, mappen, vreemd, fouten = {}, {}, [], []
    for f in sorted(os.listdir(map_)) if os.path.isdir(map_) else []:
        pad = os.path.join(map_, f)
        if f.startswith("."):
            continue
        if os.path.isdir(pad):
            m = MAP_RE.match(f)
            if not m:
                vreemd.append(f + "/ (mapnaam moet met het productnummer beginnen)")
                continue
            nr = int(m.group(1))
            if nr in mappen:
                fouten.append(f"twee fotomappen voor nr {nr}: {mappen[nr][0]} en {f}")
                continue
            bestanden = []
            for g in sorted(os.listdir(pad)):
                gp = os.path.join(pad, g)
                if g.startswith(".") or not os.path.isfile(gp):
                    continue
                if g.lower().endswith(BEELD):
                    bestanden.append(((0 if "hoofd" in g.lower() else 1, _opnamedatum(gp), g), gp))
                else:
                    vreemd.append(f"{f}/{g}" + (" (HEIC: zet de camera op JPEG of exporteer als JPG)"
                                                 if g.lower().endswith((".heic", ".heif")) else ""))
            mappen[nr] = (f, [gp for _, gp in sorted(bestanden)])
            continue
        m = FOTO_RE.match(f)
        if m:
            plat.setdefault(int(m.group(1)), []).append((int(m.group(2)), pad))
        else:
            vreemd.append(f)
    fotos = {nr: sorted(lijst) for nr, lijst in plat.items()}
    for nr, (naam, paden) in mappen.items():
        if nr in fotos:
            fouten.append(f"nr {nr} heeft zowel losse foto's ({nr:03d}-1.jpg ...) als de map {naam}/: kies er één")
            continue
        if paden:
            fotos[nr] = list(enumerate(paden, 1))
    return fotos, vreemd, fouten


def _claude(prompt):
    env = dict(os.environ)
    env["PATH"] = os.path.dirname(CLAUDE) + ":/usr/local/bin:/usr/bin:/bin:" + env.get("PATH", "")
    with tempfile.TemporaryDirectory() as leeg:
        r = subprocess.run([CLAUDE, "-p", "--output-format", "text"], input=prompt, text=True,
                           capture_output=True, timeout=600, cwd=leeg, env=env)
    if r.returncode != 0:
        raise RuntimeError(f"claude -p faalde: {(r.stderr or r.stdout).strip()[:200]}")
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", r.stdout.strip())
    return json.loads(t[t.find("{"):t.rfind("}") + 1])


def schrijf_teksten(wb, ws, kop, producten, claude=_claude):
    nodig = [p for p in producten if not (p["korte_tekst"] and p["lange_tekst"]) and p["steekwoorden"]]
    for i in range(0, len(nodig), 8):
        blok = nodig[i:i + 8]
        invoer = [{"nr": p["nr"], "name": p["naam"], "type": "unique" if p["type"] == "uniek" else "batch",
                   "keywords": p["steekwoorden"], "height_cm": p["hoogte"], "pot_cm": p["pot"]} for p in blok]
        antw = claude(PROMPT.format(producten=json.dumps(invoer, ensure_ascii=False, indent=1)))
        for p in blok:
            t = antw.get(str(p["nr"])) or {}
            if not p["korte_tekst"] and t.get("short"):
                p["korte_tekst"] = t["short"].strip()
                ws.cell(p["_rij"], kop.index("korte tekst") + 1).value = p["korte_tekst"]
            if not p["lange_tekst"] and t.get("long"):
                p["lange_tekst"] = t["long"].strip()
                ws.cell(p["_rij"], kop.index("lange tekst") + 1).value = p["lange_tekst"]
    if nodig:
        bewaar(wb)
    return len(nodig)


def bewaar(wb):
    shutil.copy2(XLSX, XLSX + ".bak")
    tmp = XLSX + ".tmp"
    wb.save(tmp)
    os.replace(tmp, XLSX)


def _zelfde(oud, nieuw):
    a = "" if oud is None else str(oud).strip().lower()
    b = "" if nieuw is None else str(nieuw).strip().lower()
    if a == b:
        return True
    try:
        return float(a) == float(b)
    except ValueError:
        return False


def terugschrijven(ws, kop, producten, uitslag):
    """Zet de echte voorraad en status uit de shop terug in de spreadsheet (verkopen, automatisch
    verborgen unieke planten). De shop onthoudt wat er teruggeschreven is; alleen wat jij daarna in
    de spreadsheet verandert wordt bij de volgende import overgenomen."""
    per_sku = {u["sku"]: u for u in uitslag if "fout" not in u}
    veranderd = 0
    for p in producten:
        u = per_sku.get(p["sku"])
        if not u:
            continue
        for kol, nieuw in (("voorraad", u.get("sheet_voorraad")), ("status", u.get("sheet_status"))):
            cel = ws.cell(p["_rij"], kop.index(kol) + 1)
            oud = cel.value
            if not _zelfde(oud, nieuw):
                cel.value = nieuw
                veranderd += 1
    return veranderd


def _slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:50] or "product"


def maak_fotos(producten, doel=STAGING):
    if os.path.isdir(doel):
        shutil.rmtree(doel)
    os.makedirs(doel)
    for p in producten:
        p["fotos"] = []
        for i, bron in enumerate(p["_fotos"], 1):
            with open(bron, "rb") as fh:
                sha = hashlib.sha1(fh.read() + f"|{MAX_PX}".encode()).hexdigest()
            naam = f"{_slug(p['naam'])}-{p['nr']:03d}-{i}.jpg"
            with Image.open(bron) as im:
                im = ImageOps.exif_transpose(im).convert("RGB")
                im.thumbnail((MAX_PX, MAX_PX), Image.LANCZOS)
                im.save(os.path.join(doel, naam), "JPEG", quality=85, optimize=True, progressive=True)
            p["fotos"].append({"bestand": naam, "sha1": sha})


def importeer(producten, doel=STAGING):
    schoon = [{k: v for k, v in p.items() if not k.startswith("_") and k != "steekwoorden"} for p in producten]
    with open(os.path.join(doel, "producten.json"), "w") as fh:
        json.dump({"producten": schoon}, fh, ensure_ascii=False, indent=1)
    sock = os.path.join(tempfile.gettempdir(), f"webshop-ssh-{os.getpid()}")
    ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15", "-o", "ControlMaster=auto",
           "-o", f"ControlPath={sock}", "-o", "ControlPersist=60"]
    for poging in (1, 2):   # snelle opeenvolgende verbindingen naar de DMZ-Pi hangen soms: 1x opnieuw
        if subprocess.run(ssh + [SHOP, f"mkdir -p {SHOP_MAP}"]).returncode == 0:
            break
        if poging == 2:
            raise RuntimeError("geen SSH-verbinding met de webshop-Pi")
    try:
        subprocess.run(["rsync", "-a", "--delete", "--chmod=Da+rx,Fa+r", "-e", " ".join(ssh), PHP, doel + "/",
                        f"{SHOP}:{SHOP_MAP}/"], check=True)
        r = subprocess.run(ssh + [SHOP, f"sudo -u www-data php {SHOP_MAP}/webshop_import.php "
                                        f"{SHOP_MAP}/producten.json"], capture_output=True, text=True)
    finally:
        subprocess.run(ssh + ["-O", "exit", SHOP], capture_output=True)
    uit = [json.loads(l) for l in r.stdout.splitlines() if l.startswith("{")]
    if r.returncode not in (0, 3) or (r.stderr.strip() and not uit):
        raise RuntimeError(f"import op de shop faalde ({r.returncode}): {r.stderr.strip()[:300]}")
    return uit


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--teksten", action="store_true", help="ontbrekende teksten laten schrijven")
    ap.add_argument("--uitvoeren", action="store_true", help="teksten + foto's + import in de shop")
    a = ap.parse_args()

    wb, ws, kop, rijen = lees()
    fotos, vreemd, fotofouten = zoek_fotos()
    producten, fouten, waarsch = controleer(rijen, fotos)
    fouten += fotofouten
    for v in vreemd:
        waarsch.append(f"'{v}' wordt overgeslagen (geen foto volgens nr-volgnummer.jpg of nr-map)")
    zonder_rij = sorted(set(fotos) - {p["nr"] for p in producten})
    for nr in zonder_rij:
        waarsch.append(f"foto's voor nr {nr}, maar dat nr staat niet in de spreadsheet")

    print(f"{len(producten)} producten, {sum(len(p['_fotos']) for p in producten)} foto's")
    for p in producten:
        tekst = "tekst ok" if p["korte_tekst"] and p["lange_tekst"] else "tekst nog schrijven"
        print(f"  {p['sku']} {p['type']:5} {p['naam'][:40]:40} €{p['prijs']} voorraad={p['voorraad']} "
              f"{len(p['_fotos'])} foto's, {tekst}, {p['status']}")
    for w in waarsch:
        print("  let op:", w)
    if fouten:
        for f in fouten:
            print("  FOUT:", f)
        sys.exit(1)
    if not (a.teksten or a.uitvoeren):
        print("(droog: niets veranderd)")
        return
    n = schrijf_teksten(wb, ws, kop, producten)
    print(f"{n} teksten geschreven in producten.xlsx" if n else "alle teksten waren er al")
    if not a.uitvoeren:
        return
    maak_fotos(producten)
    uitslag = importeer(producten)
    for u in uitslag:
        if "fout" in u:
            print(f"   {u['sku']}: FOUT {u['fout']}")
            continue
        extra = [w for w, k in (("voorraad", "voorraad_overgenomen"), ("status", "status_overgenomen")) if u.get(k)]
        print(f"   {u['sku']}: {'nieuw' if u['nieuw'] else 'bijgewerkt'}, {u['status']}, "
              f"voorraad {u['sheet_voorraad']}, {u['fotos']} foto's"
              + (f" (uit spreadsheet overgenomen: {', '.join(extra)})" if extra else ""))
    n = terugschrijven(ws, kop, producten, uitslag)
    if n:
        bewaar(wb)
        print(f"{n} cel(len) voorraad/status bijgewerkt in producten.xlsx")
    if any("fout" in u for u in uitslag):
        sys.exit(3)


if __name__ == "__main__":
    main()
