#!/usr/bin/env python3
"""Apply manually researched URL fixes to sources.json."""
import json, sys

FIXES = {
    # From summary (previous session)
    "BFARM":  "https://www.bfarm.de/DE/Aktuelles/Presse/Pressemitteilungen/_node.html",
    "BFDI":   "https://www.bfdi.bund.de/DE/BfDI/Presse/Pressemitteilungen/pressemitteilungen_node.html",
    "BGW":    "https://www.bgw-online.de/bgw-online-de/presse",
    "BMG":    "https://www.bundesgesundheitsministerium.de/presse/pressemitteilungen",
    "BS":     "https://www.bfs.de/DE/aktuell/presse/presse_node.html",
    "BSI":    "https://www.bsi.bund.de/DE/Service-Navi/Presse/presse_node.html",
    "BZAEK":  "https://www.bzaek.de/presse/presseinformationen.html",
    "BAEК":   "https://www.bundesaerztekammer.de/presse/aktuelles/pressemitteilungen",
    "DGHMO":  "https://www.dgho.de/aktuelles/presse/pressemeldungen",
    "DGI":    "https://www.dgi-net.de/aktuelles/mitteilungen",
    "DGIM":   "https://www.dgim.de/presse/pressemitteilungen",
    "DGK":    "https://dgk.org/presse/",
    "DS":     "https://www.schmerzgesellschaft.de/topnavi/news-presse/pressemeldungen",
    "I":      "https://www.iqwig.de/presse/pressemitteilungen/",
    "KB3":    "https://www.kzv-bremen.de/kzv-bremen/veroeffentlichungen/pressemitteilungen",
    "KBV":    "https://www.kbv.de/presse/pressemitteilungen",
    "KH":     "https://www.zahnaerzte-hh.de/patientenportal-der-hamburger-zahnaerzte/presse",
    "KS":     "https://www.kzv-saarland.de/neuigkeiten/presse",
    "KS2":    "https://www.zahnaerzte-in-sachsen.de/presse/pressemitteilungen/",
    "KSA":    "https://www.kzv-lsa.de/die-kzv/presse/pressemitteilungen.html",
    "KVB3":   "https://www.kvbb.de/presse",
    "KVB4":   "https://www.kvhb.de/ueber-uns/presse",
    "KVH":    "https://www.kvhh.net/de/presse/pressemeldungen.html",
    "KVH2":   "https://www.kvhessen.de/presse",
    "KVMV":   "https://www.kvmv.de/presse/pressemitteilungen/",
    "KWL":    "https://www.zahnaerzte-wl.de/pages/pressemitteilungen",
    "LH2":    "https://www.lzkh.de/presse/pressemitteilungen",
    "LRP2":   "https://www.lzk.de/medien/meldungen",
    "LS":     "https://www.zahnaerzte-in-sachsen.de/presse/pressemitteilungen/",
    "LT2":    "https://www.lzkth.de/kammer/presse/pressemitteilungen",
    # This session
    "MASFGS": "https://www.saarland.de/masfg/DE/aktuelles",
    "MASGGS": "https://ms.sachsen-anhalt.de/presse/pressemitteilungen/",
    "MGSB":   "https://masgz.brandenburg.de/masgz/de/presse/pressemitteilungen/",
    "MJGSH":  "https://www.schleswig-holstein.de/DE/landesportal/presse/pressemitteilungen",
    "MSGIBW": "https://sozialministerium.baden-wuerttemberg.de/de/service/presse/pressemitteilungen",
    "MTD":    "https://www.medical-tribune.de/medizin",
    "MWGRP":  "https://mwwg.rlp.de/service/pressemitteilungen",
    "PEI":    "https://www.pei.de/DE/newsroom/pm/pressemitteilungen-node.html",
    "RKI":    "https://www.rki.de/DE/Aktuelles/Neuigkeiten-und-Presse/Meldungen-PM/meldungen-pressemitteilungen-node.html",
    "SL":     "https://www.slaek.de/de/ueber-uns/presse/presse-mitteilungen/",
    "T":      "https://www.thieme.com/de-de/wen-wir-unterstuetzen/journalist-in/news",
    "V":      "https://www.vdek.com/presse/pressemitteilungen.html",
    "ZA":     "https://dentalwelt.spitta.de/",
    "ZO2":    "https://www.zwp-online.info/de",
    "D2":     "https://www.dguv.de/de/mediencenter/pm/index.jsp",
    # D21 (dzw.de) has TLS cert issue — URL likely correct, skip for now
    # D19 (dgc-online.de) domain dead — skip
    # H (HAEVG) no press page — skip
}

path = sys.argv[1] if len(sys.argv) > 1 else "data/sources.json"
with open(path) as f:
    sources = json.load(f)

updated = []
skipped = []
for src in sources:
    k = src.get("kuerzel", "")
    # Try exact match and also handle Umlaut variants
    new_url = FIXES.get(k)
    if not new_url:
        # Try normalized key (BZÄK -> BZAEK)
        k_norm = k.replace("Ä","AE").replace("ä","ae").replace("Ö","OE").replace("ö","oe").replace("Ü","UE").replace("ü","ue")
        new_url = FIXES.get(k_norm)
    if new_url:
        old = src.get("url", "")
        if old != new_url:
            src["url"] = new_url
            updated.append(f"  {k}: {old!r} -> {new_url!r}")
        else:
            skipped.append(k)

with open(path, "w", encoding="utf-8") as f:
    json.dump(sources, f, ensure_ascii=False, indent=2)

print(f"Updated {len(updated)} sources:")
for line in updated:
    print(line)
if skipped:
    print(f"Already correct: {', '.join(skipped)}")
