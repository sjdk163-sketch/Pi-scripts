#!/usr/bin/env python3
"""
immich_ontbreekt.py - Lijst de assets waarvan het BESTAND op schijf ontbreekt.

Externe assets waarvan het bestand verdwenen is, blijven in Immich in de
prullenbak staan. "Herstellen" doet daar niets ("nul bestanden"): Immich kan
het bestand niet terugtoveren. Je moet het bestand zelf terugzetten en daarna
de library opnieuw laten scannen.

Dit script haalt die assets op, rekent het containerpad om naar het pad op je
Pi, controleert of het bestand echt ontbreekt, en schrijft een lijst weg die je
direct aan rsync kunt voeren.

Gebruik:
    export IMMICH_URL=http://192.168.1.151:2283
    export IMMICH_API_KEY=xxxxxxxx

    python3 immich_ontbreekt.py --host-pad /mnt/data/fotos

    # Daarna gericht terugzetten uit je back-up:
    rsync -av --files-from=ontbrekend.txt /pad/naar/backup/ /mnt/data/fotos/

Afhankelijkheid:
    python3 -m pip install requests
"""

import argparse
import os
import sys
from pathlib import Path

try:
    import requests
except ImportError:
    print("requests ontbreekt: python3 -m pip install requests", file=sys.stderr)
    sys.exit(1)


def haal_assets(sessie, basis: str, paginagrootte: int = 1000):
    """Haalt alle assets op, inclusief weggegooide, met paginering."""
    pagina = 1
    while True:
        r = sessie.post(basis.rstrip("/") + "/api/search/metadata",
                        json={"page": pagina, "size": paginagrootte,
                              "withDeleted": True},
                        timeout=180)
        r.raise_for_status()
        data = r.json()
        items = (data.get("assets") or {}).get("items", [])
        if not items:
            return
        for a in items:
            yield a
        volgende = (data.get("assets") or {}).get("nextPage")
        if not volgende:
            return
        pagina = int(volgende)


def naar_hostpad(container_pad: str, container_prefix: str, host_pad: str) -> str:
    if container_pad.startswith(container_prefix):
        rest = container_pad[len(container_prefix):].lstrip("/")
        return str(Path(host_pad) / rest)
    return container_pad


def batch_actie(sessie, basis: str, methode: str, pad: str, ids: list,
                sleutel: str, extra: dict, batch: int, label: str) -> int:
    """Voert een actie in batches uit en toont voortgang."""
    gedaan = 0
    for i in range(0, len(ids), batch):
        stuk = ids[i:i + batch]
        body = {sleutel: stuk}
        body.update(extra)
        try:
            r = sessie.request(methode, basis.rstrip("/") + pad,
                               json=body, timeout=300)
            r.raise_for_status()
            gedaan += len(stuk)
        except Exception as e:
            print(f"\nFout in batch {i // batch + 1}: {e}", file=sys.stderr)
        print(f"\r  {label}: {gedaan}/{len(ids)}", end="", flush=True)
    print()
    return gedaan


def main() -> int:
    p = argparse.ArgumentParser(
        description="Lijst Immich-assets waarvan het bestand op schijf ontbreekt.")
    p.add_argument("--url", default=os.environ.get("IMMICH_URL", ""))
    p.add_argument("--api-key", default=os.environ.get("IMMICH_API_KEY", ""))
    p.add_argument("--container-pad", default="/usr/src/app/upload",
                   help="Pad binnen de container, bijv. /mnt/media/fotos")
    p.add_argument("--host-pad", required=True,
                   help="Bijbehorend pad op de Pi, bijv. /mnt/data/fotos")
    p.add_argument("--uit", default="ontbrekend.txt",
                   help="Bestand met relatieve paden voor rsync --files-from")
    p.add_argument("--uit-volledig", default="ontbrekend_volledig.txt",
                   help="Bestand met de volledige paden (ter controle)")
    p.add_argument("--herstel", action="store_true",
                   help="Haal assets waarvan het bestand ER NOG IS uit de prullenbak")
    p.add_argument("--opruimen", action="store_true",
                   help="Verwijder definitief de records waarvan het bestand WEG is "
                        "(verweesde records; raakt geen bestanden op schijf)")
    p.add_argument("--opruimen-aanwezig", action="store_true",
                   help="Verwijder ook records waarvan het bestand nog bestaat maar "
                        "door een uitsluitingspatroon buiten de library valt "
                        "(bijv. oud/ en klein/). Vereist een read-only koppeling.")
    p.add_argument("--uitvoeren", action="store_true",
                   help="Voer --herstel/--opruimen echt uit (anders: dry-run)")
    p.add_argument("--batch", type=int, default=200,
                   help="Aantal assets per verzoek. Standaard: 200")
    args = p.parse_args()

    if not args.url or not args.api_key:
        print("Geef --url en --api-key (of IMMICH_URL / IMMICH_API_KEY).",
              file=sys.stderr)
        return 1

    sessie = requests.Session()
    sessie.headers.update({"x-api-key": args.api_key,
                           "Content-Type": "application/json",
                           "Accept": "application/json"})

    totaal = trashed = offline = ontbreekt = aanwezig = 0
    relatief, volledig = [], []
    ids_aanwezig, ids_weg = [], []
    paden_aanwezig = []

    print("Assets ophalen (dit kan bij grote bibliotheken even duren)...")
    try:
        for a in haal_assets(sessie, args.url):
            totaal += 1
            if totaal % 5000 == 0:
                print(f"\r  {totaal} bekeken...", end="", flush=True)
            if not (a.get("isTrashed") or a.get("isOffline")):
                continue
            if a.get("isTrashed"):
                trashed += 1
            if a.get("isOffline"):
                offline += 1
            cpad = a.get("originalPath", "")
            hpad = naar_hostpad(cpad, args.container_pad, args.host_pad)
            if Path(hpad).exists():
                aanwezig += 1
                ids_aanwezig.append(a["id"])
                paden_aanwezig.append(hpad)
                continue
            ontbreekt += 1
            ids_weg.append(a["id"])
            volledig.append(hpad)
            try:
                relatief.append(str(Path(hpad).relative_to(args.host_pad)))
            except ValueError:
                relatief.append(hpad)
    except Exception as e:
        print(f"\nFout bij ophalen: {e}", file=sys.stderr)
        return 1

    print(f"\r  {totaal} assets bekeken.        \n")
    print(f"In prullenbak : {trashed}")
    print(f"Offline       : {offline}")
    print(f"Bestand er nog: {aanwezig}  (te herstellen met --herstel)")
    print(f"Bestand WEG   : {ontbreekt}  (verweesde records, op te ruimen met --opruimen)")

    if paden_aanwezig:
        from collections import Counter
        mappen = Counter()
        for h in paden_aanwezig:
            rest = h[len(args.host_pad):].lstrip("/")
            mappen[rest.split("/")[0] if "/" in rest else "(hoofdmap)"] += 1
        print("\nWaar staan die 'bestand er nog'-assets? (topmappen)")
        for m, n in mappen.most_common(10):
            print(f"  {n:7d}  {m}/")
        Path("aanwezig_maar_getrasht.txt").write_text(
            "\n".join(sorted(paden_aanwezig)) + "\n", encoding="utf-8")
        print("  -> volledige lijst: aanwezig_maar_getrasht.txt")

    if not (args.herstel or args.opruimen or args.opruimen_aanwezig):
        if relatief:
            Path(args.uit).write_text("\n".join(sorted(relatief)) + "\n", encoding="utf-8")
            Path(args.uit_volledig).write_text("\n".join(sorted(volledig)) + "\n",
                                               encoding="utf-8")
            print(f"\nWeggeschreven: {args.uit} en {args.uit_volledig}")
            print("\nVoorbeeld van ontbrekende bestanden:")
            for r in sorted(volledig)[:5]:
                print(f"  {r}")
        print("\nNiets gewijzigd. Gebruik --herstel en/of --opruimen "
              "(met --uitvoeren) om actie te ondernemen.")
        return 0

    droog = not args.uitvoeren
    if droog:
        print("\n== DRY-RUN - er wordt niets gewijzigd ==")
        if args.herstel:
            print(f"Zou {len(ids_aanwezig)} assets uit de prullenbak halen.")
        if args.opruimen:
            print(f"Zou {len(ids_weg)} verweesde records definitief verwijderen.")
            print("(Deze bestanden staan niet op schijf; er gaat geen foto verloren.)")
        if args.opruimen_aanwezig:
            print(f"Zou {len(ids_aanwezig)} records verwijderen van bestanden die "
                  "wel bestaan maar buiten de library vallen (oud/, klein/).")
            print("(De bestanden zelf blijven staan: de koppeling is read-only.)")
        print("\nVoeg --uitvoeren toe om het echt te doen.")
        return 0

    if args.herstel and ids_aanwezig:
        print(f"\nHerstellen van {len(ids_aanwezig)} assets...")
        n = batch_actie(sessie, args.url, "POST", "/api/trash/restore/assets",
                        ids_aanwezig, "ids", {}, args.batch, "hersteld")
        print(f"{n} assets hersteld.")

    if args.opruimen and ids_weg:
        print(f"\nOpruimen van {len(ids_weg)} verweesde records...")
        print("Typ 'JA' om te bevestigen: ", end="")
        if input().strip() != "JA":
            print("Afgebroken.")
            return 1
        n = batch_actie(sessie, args.url, "DELETE", "/api/assets",
                        ids_weg, "ids", {"force": True}, args.batch, "opgeruimd")
        print(f"{n} records opgeruimd.")

    if args.opruimen_aanwezig and ids_aanwezig:
        print(f"\nOpruimen van {len(ids_aanwezig)} records van uitgesloten bestanden...")
        print("De bestanden blijven op schijf staan (read-only koppeling).")
        print("Typ 'JA' om te bevestigen: ", end="")
        if input().strip() != "JA":
            print("Afgebroken.")
            return 1
        n = batch_actie(sessie, args.url, "DELETE", "/api/assets",
                        ids_aanwezig, "ids", {"force": True}, args.batch, "opgeruimd")
        print(f"{n} records opgeruimd.")

    print("\nKlaar. Controleer je bibliotheek in Immich.")
    return 0


if __name__ == "__main__":
    sys.exit(main())