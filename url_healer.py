#!/usr/bin/env python3
"""
url_healer.py — Repariert tote Scrape-Endpunkte.

Für jede Quelle mit toten Endpunkten:
1. Homepage laden
2. Links analysieren, die auf Neuigkeiten/Presse/Mitteilungen deuten
3. Neue URL in sources.json schreiben und toten Endpunkt ersetzen
4. Dead-Scrapes-Eintrag bereinigen (wird beim nächsten Frank-Lauf sowieso neu befüllt)

Aufruf: python3 url_healer.py [--dry-run] [--kuerzel BÄK,BSI,...]
"""

import argparse
import json
import logging
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

BASE_DIR     = Path("/opt/branchenradar")
DATA_DIR     = BASE_DIR / "data"
SOURCES_FILE = DATA_DIR / "sources.json"
DEAD_FILE    = DATA_DIR / "frank_dead_scrapes.json"
LOG_FILE     = BASE_DIR / "url_healer.log"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [url_healer] %(levelname)s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[logging.StreamHandler(), logging.FileHandler(LOG_FILE)],
)
log = logging.getLogger("url_healer")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; BranchenradarBot/1.0)",
    "Accept-Language": "de-DE,de;q=0.9",
}
TIMEOUT = 12

NEWS_KEYWORDS = [
    "mitteilungen", "neuigkeiten", "aktuelles", "news", "presse",
    "pressemitteilungen", "meldungen", "nachrichten", "informationen",
    "publikationen", "verlautbarungen", "bekanntmachungen", "rundschreiben",
    "newsletter", "hinweise", "infothek", "mediathek", "veröffentlichungen",
]

SKIP_TERMS = {
    "impressum", "datenschutz", "login", "kontakt", "sitemap", "suche",
    "agb", "nutzungsbedingungen", "barrierefreiheit", "feedback",
}


def _load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default if default is not None else {}


def _save_sources(sources):
    tmp = str(SOURCES_FILE) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(sources, f, ensure_ascii=False, indent=2)
    os.replace(tmp, SOURCES_FILE)


def _fetch(url):
    try:
        r = requests.get(url, headers=HEADERS, timeout=TIMEOUT, allow_redirects=True)
        r.raise_for_status()
        return r.text, r.url
    except Exception as e:
        log.warning("Fetch failed %s: %s", url, e)
        return None, None


def _score_link(href, text, base_domain):
    """Bewertet einen Link als potenzielle Neuigkeiten-Seite (höher = besser)."""
    if not href:
        return 0
    parsed = urlparse(href)
    if parsed.netloc and parsed.netloc != base_domain:
        return 0
    path = parsed.path.lower()
    text_l = text.lower()
    skip = any(t in path or t in text_l for t in SKIP_TERMS)
    if skip:
        return 0
    score = 0
    for kw in NEWS_KEYWORDS:
        if kw in path:
            score += 3
        if kw in text_l:
            score += 2
    # Tiefe bevorzugen
    depth = path.count("/")
    if depth == 2:
        score += 1
    return score


def _find_news_url(homepage_url):
    """Crawlt die Homepage und findet die beste Neuigkeiten-URL."""
    html, final_url = _fetch(homepage_url)
    if not html:
        return None

    base_domain = urlparse(final_url).netloc
    soup = BeautifulSoup(html, "html.parser")

    best_score = 0
    best_url = None

    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "mailto:", "javascript:", "tel:")):
            continue
        abs_url = urljoin(final_url, href)
        # Nur gleiches Domain
        if urlparse(abs_url).netloc != base_domain:
            continue
        text = a.get_text(strip=True)
        score = _score_link(urlparse(abs_url).path, text, base_domain)
        if score > best_score:
            best_score = score
            best_url = abs_url

    if best_url and best_score >= 2:
        log.info("  Kandidat gefunden (Score %d): %s", best_score, best_url)
        return best_url
    return None


def _verify_url(url):
    """Prüft ob die URL erreichbar ist."""
    try:
        r = requests.head(url, headers=HEADERS, timeout=TIMEOUT, allow_redirects=True)
        return r.status_code < 400
    except Exception:
        try:
            r = requests.get(url, headers=HEADERS, timeout=TIMEOUT, allow_redirects=True)
            return r.status_code < 400
        except Exception:
            return False


def run(dry_run=False, only_kuerzels=None):
    dead_data = _load_json(DEAD_FILE, {})
    dead_list = dead_data.get("dead_scrapes", [])
    sources   = _load_json(SOURCES_FILE, [])

    # Tote EPs gruppieren nach Kürzel
    dead_by_kuerzel = {}
    for ep in dead_list:
        k = (ep.get("kuerzel") or "").strip().upper()
        if k:
            dead_by_kuerzel.setdefault(k, []).append(ep)

    if only_kuerzels:
        dead_by_kuerzel = {k: v for k, v in dead_by_kuerzel.items() if k in only_kuerzels}

    log.info("URL-Healer: %d Quellen mit toten Endpunkten", len(dead_by_kuerzel))

    src_map = {(s.get("kuerzel") or "").strip().upper(): s for s in sources}

    healed = 0
    failed = 0
    results = []

    for kuerzel, dead_eps in sorted(dead_by_kuerzel.items()):
        src = src_map.get(kuerzel)
        if not src:
            log.warning("Kürzel %s nicht in sources.json", kuerzel)
            continue

        homepage = src.get("url", "")
        if not homepage:
            log.info("  %s: keine Homepage-URL — übersprungen", kuerzel)
            continue

        log.info("Heile %s (%s): %d tote EPs", kuerzel, src.get("name", ""), len(dead_eps))

        for dead_ep in dead_eps:
            dead_url = dead_ep.get("url", "")
            agent    = None
            # Finde den Endpunkt in sources.json
            for ep in src.get("endpoints", []):
                if ep.get("url") == dead_url:
                    agent = ep.get("agent", "scrape")
                    break

            # Neue URL suchen
            new_url = _find_news_url(homepage)
            if not new_url:
                log.warning("  %s: Kein Kandidat für %s", kuerzel, dead_url)
                failed += 1
                results.append({"kuerzel": kuerzel, "old_url": dead_url, "new_url": None, "status": "kein_kandidat"})
                continue

            # Neue URL verifizieren
            if not _verify_url(new_url):
                log.warning("  %s: Kandidat nicht erreichbar: %s", kuerzel, new_url)
                failed += 1
                results.append({"kuerzel": kuerzel, "old_url": dead_url, "new_url": new_url, "status": "nicht_erreichbar"})
                continue

            if new_url == dead_url:
                log.info("  %s: Gleiche URL wie tote EP — übersprungen", kuerzel)
                failed += 1
                results.append({"kuerzel": kuerzel, "old_url": dead_url, "new_url": new_url, "status": "unveraendert"})
                continue

            log.info("  %s: Ersetze %s → %s", kuerzel, dead_url, new_url)

            if not dry_run:
                # Endpunkt in sources aktualisieren
                for ep in src.get("endpoints", []):
                    if ep.get("url") == dead_url:
                        ep["url"] = new_url
                        ep.setdefault("agent", "scrape")
                        break
                else:
                    # Endpunkt nicht gefunden, neuen anlegen
                    src.setdefault("endpoints", []).append({
                        "url": new_url,
                        "agent": agent or "scrape",
                        "label": "Neuigkeiten (automatisch repariert)",
                    })

            healed += 1
            results.append({"kuerzel": kuerzel, "old_url": dead_url, "new_url": new_url, "status": "healed"})

        time.sleep(0.5)

    if not dry_run and healed > 0:
        _save_sources(sources)
        log.info("sources.json gespeichert: %d Endpunkte repariert", healed)

    summary = {
        "healed": healed,
        "failed": failed,
        "total":  len(dead_by_kuerzel),
        "results": results,
    }
    log.info("Fertig: %d healed, %d failed", healed, failed)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="URL-Healer: Repariert tote Scrape-Endpunkte")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--kuerzel", help="Komma-getrennte Kürzel (z.B. BÄK,BSI)")
    args = parser.parse_args()

    only = set(k.strip().upper() for k in args.kuerzel.split(",")) if args.kuerzel else None
    result = run(dry_run=args.dry_run, only_kuerzels=only)
    print(json.dumps(result, ensure_ascii=False, indent=2))
