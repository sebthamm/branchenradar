#!/usr/bin/env python3
"""
feed_healer.py — Repariert tote Feed-Endpunkte von Fletcher.

Für jeden toten Feed (data/fletcher_dead_feeds.json):
1. Quellseite und Domain-Startseite laden, <link rel="alternate"> auf RSS/Atom suchen
2. Zusätzlich gängige Feed-Pfade probieren
3. Nur Kandidaten übernehmen, die mit feedparser mindestens einen Eintrag liefern
4. Endpunkt in sources.json ersetzen, alten Zustand aus fetcher_feed_state.json entfernen

Aufruf: python3 feed_healer.py [--dry-run] [--kuerzel BSI,BMG]
"""

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import feedparser
import requests
from bs4 import BeautifulSoup

DATA_DIR = Path("/opt/branchenradar/data")
SOURCES_FILE = DATA_DIR / "sources.json"
DEAD_FILE = DATA_DIR / "fletcher_dead_feeds.json"
STATE_FILE = DATA_DIR / "fetcher_feed_state.json"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml,application/rss+xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "de-DE,de;q=0.9",
}
COMMON_PATHS = ["/feed", "/feed/", "/rss", "/rss/", "/rss.xml", "/feed.xml", "/atom.xml",
                "/index.xml", "/?feed=rss2", "/news/feed", "/aktuelles/feed", "/presse/rss"]
FEED_TYPES = ("application/rss+xml", "application/atom+xml", "application/xml", "text/xml", "application/rdf+xml")


def get(url):
    try:
        r = requests.get(url, headers=HEADERS, timeout=15, allow_redirects=True)
        return r if r.status_code == 200 else None
    except Exception:
        return None


def working_feed(url):
    r = get(url)
    if not r:
        return None
    f = feedparser.parse(r.content)
    return r.url if f.entries else None


def candidates(source_url, dead_url):
    origin = "{0.scheme}://{0.netloc}".format(urlparse(source_url or dead_url))
    seen, out = set(), []
    for page in dict.fromkeys([source_url, origin + "/"]):
        if not page:
            continue
        r = get(page)
        if not r:
            continue
        soup = BeautifulSoup(r.text, "html.parser")
        for link in soup.find_all("link", rel=lambda v: v and "alternate" in v):
            if (link.get("type") or "").lower() in FEED_TYPES and link.get("href"):
                u = urljoin(r.url, link["href"])
                if u not in seen:
                    seen.add(u)
                    out.append(u)
    for p in COMMON_PATHS:
        u = origin + p
        if u not in seen:
            seen.add(u)
            out.append(u)
    return [u for u in out if u != dead_url]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--kuerzel", default="")
    args = ap.parse_args()
    only = {k.strip().upper() for k in args.kuerzel.split(",") if k.strip()}

    dead = json.load(open(DEAD_FILE, encoding="utf-8")).get("dead_feeds", [])
    sources = json.load(open(SOURCES_FILE, encoding="utf-8"))
    by_kuerzel = {s.get("kuerzel"): s for s in sources}
    state = json.load(open(STATE_FILE, encoding="utf-8")) if STATE_FILE.exists() else {}
    st = state.get("sources", state)

    healed, failed = [], []
    for d in dead:
        k = d["kuerzel"]
        if only and k.upper() not in only:
            continue
        src = by_kuerzel.get(k)
        ep = next((e for e in (src or {}).get("endpoints", []) if e.get("url") == d["url"]), None)
        if not ep:
            continue
        new = None
        for cand in candidates(src.get("url") or d.get("source_url"), d["url"]):
            new = working_feed(cand)
            if new:
                break
            time.sleep(0.3)
        if new:
            healed.append((k, d["url"], new))
            print("GEHEILT %-10s %s -> %s" % (k, d["url"], new))
            if not args.dry_run:
                ep["url"] = new
                st.pop(d["url"], None)
        else:
            failed.append((k, d["url"]))
            print("OFFEN   %-10s %s" % (k, d["url"]))

    if healed and not args.dry_run:
        shutil.copy(SOURCES_FILE, str(SOURCES_FILE) + ".bak_feed_healer")
        tmp = str(SOURCES_FILE) + ".tmp"
        json.dump(sources, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        os.replace(tmp, SOURCES_FILE)
        json.dump(state, open(STATE_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print("\n%d geheilt, %d offen%s" % (len(healed), len(failed), " (Trockenlauf)" if args.dry_run else ""))


if __name__ == "__main__":
    sys.exit(main())
