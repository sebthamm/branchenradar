#!/usr/bin/env python3
"""
pdf_runner.py — Mats: PDF-Analyse-Agent für den Branchenradar.

Läuft als Standalone-Script (wird von APScheduler per _mats_scheduled_job aufgerufen)
oder direkt: python3 pdf_runner.py [--dry-run]

Ablauf:
1. Quellen mit Ingestion-Methode "pdf" laden
2. PDF-Endpoints laden und Dateien per HTTP abrufen
3. Prompt aufbauen (Persona + Methode + Hint + Quellen-Context)
4. Anthropic API mit PDF-Anhängen aufrufen (claude-opus-4-8)
5. Signale aus der Antwort parsen
6. Neue Signale in signals.json schreiben (mit Lock)
7. Lauf-Eintrag in mats_history.json schreiben
"""

import fcntl
import json
import logging
import os
import sys
import time
import uuid
from datetime import datetime, date
from pathlib import Path

BASE_DIR     = Path("/opt/branchenradar")
DATA_DIR     = BASE_DIR / "data"
SOURCES_FILE = DATA_DIR / "sources.json"
SIGNALS_FILE = DATA_DIR / "signals.json"
SIGNALS_LOCK = DATA_DIR / "signals.json.lock"
HISTORY_FILE   = DATA_DIR / "mats_history.json"
STATUS_FILE    = DATA_DIR / "mats_status.json"
DEAD_PDFS_FILE = DATA_DIR / "mats_dead_pdfs.json"
AGENT_CONFIGS  = DATA_DIR / "agent_configs.json"

HISTORY_MAX = 50
DEAD_PDF_THRESHOLD = 3
PDF_STATE_FILE = DATA_DIR / "mats_pdf_state.json"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [mats] %(levelname)s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("mats_runner")


def _load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save_json_locked(path, lock_path, data):
    with open(lock_path, "w") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            tmp = str(path) + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)


def _get_pdf_sources(sources):
    """Quellen mit PDF-Endpoints zurückgeben."""
    result = []
    for s in sources:
        methods = s.get("ingestion_methods", [])
        if "pdf" not in methods:
            continue
        eps = [e for e in s.get("endpoints", []) if e.get("agent") == "pdf" and e.get("url")]
        if eps:
            result.append((s, eps))
    return result


BROWSER_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/124.0 Safari/537.36")
MAX_PDF_BYTES          = 6 * 1024 * 1024   # größere Dateien überspringen (Kosten, API-Limit)
MAX_PER_ENDPOINT       = 2                 # neue PDFs je Endpunkt und Lauf
FIRST_RUN_PER_ENDPOINT = 1                 # beim ersten Besuch nur das oberste (neueste) PDF
MAX_PDFS_PER_RUN       = 15
SKIP_WORDS = ("impressum", "datenschutz", "agb", "anmeldung", "flyer", "plakat",
              "bestellformular", "barrierefrei", "cookie")


def _fetch(url, timeout=20):
    """Seite oder Datei laden. Gibt (bytes, content_type, final_url) oder None zurück."""
    import requests
    try:
        r = requests.get(url, headers={"User-Agent": BROWSER_UA, "Accept-Language": "de-DE,de;q=0.9"},
                         timeout=timeout, allow_redirects=True, stream=True)
        if r.status_code != 200:
            log.warning("Abruf fehlgeschlagen %s: HTTP %s", url, r.status_code)
            return None
        data = r.raw.read(MAX_PDF_BYTES + 1, decode_content=True)
        return data, r.headers.get("Content-Type", ""), r.url
    except Exception as e:
        log.warning("Abruf fehlgeschlagen %s: %s", url, e)
        return None


def _is_pdf(data, content_type, url):
    return data[:4] == b"%PDF" or "pdf" in content_type.lower() or url.lower().split("?")[0].endswith(".pdf")


def _pdf_links(html_bytes, base_url):
    """PDF-Links einer Übersichtsseite in Seitenreihenfolge (meist neueste zuerst)."""
    from urllib.parse import urljoin
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html_bytes, "html.parser")
    out, seen = [], set()
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        absu = urljoin(base_url, href)
        path = absu.split("#")[0].split("?")[0].lower()
        if not path.endswith(".pdf"):
            continue
        if any(w in path for w in SKIP_WORDS):
            continue
        absu = absu.split("#")[0]
        if absu not in seen:
            seen.add(absu)
            out.append(absu)
    return out


def _parse_signals(text, source_kuerzel, pdf_url=""):
    """JSON-Array aus der Modell-Antwort extrahieren und als Signale parsen."""
    import re
    match = re.search(r"\[.*\]", text, re.DOTALL)
    if not match:
        return []
    try:
        raw = json.loads(match.group(0))
    except Exception:
        return []

    signals = []
    today = date.today().isoformat()
    for item in raw:
        if not isinstance(item, dict):
            continue
        title = (item.get("title") or item.get("titel") or "").strip()
        if not title:
            continue
        signals.append({
            "id":          str(uuid.uuid4()),
            "title":       title,
            "summary":     (item.get("summary") or item.get("zusammenfassung") or "").strip(),
            "category":    (item.get("category") or item.get("kategorie") or "Sonstiges").strip(),
            "tags":        item.get("tags", []),
            "date":        item.get("date") or today,
            "kuerzel":     source_kuerzel,
            "agent":       "pdf",
            "url":         pdf_url,
            "status":      "neu",
            "created_at":  today,
        })
    return signals


def run(dry_run=False, max_pdfs=0):
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY nicht gesetzt")

    try:
        import anthropic
    except ImportError:
        raise RuntimeError("anthropic-Paket nicht installiert")

    raw_cfg  = _load_json(AGENT_CONFIGS, {})
    mats_cfg = raw_cfg.get("agents", {}).get("pdf", {})

    persona  = mats_cfg.get("persona", "Du bist Mats, PDF-Analyse-Agent des Branchenradars für das Gesundheitswesen.")
    method   = mats_cfg.get("method", "")
    hint     = mats_cfg.get("hint", "")
    model    = mats_cfg.get("model", "claude-opus-4-8")

    sources  = _load_json(SOURCES_FILE, [])
    pdf_srcs = _get_pdf_sources(sources)

    log.info("Starte Mats-Lauf: %d PDF-Quellen gefunden", len(pdf_srcs))

    if not pdf_srcs:
        log.info("Keine PDF-Quellen mit Endpoints — Lauf wird übersprungen")
        entry = {
            "run_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "model": model, "sources_checked": 0, "pdfs_fetched": 0,
            "signals_new": 0, "input_tokens": 0, "output_tokens": 0,
            "duration_s": 0, "cost_usd": 0, "note": "Keine PDF-Quellen verfügbar",
        }
        if not dry_run:
            history = _load_json(HISTORY_FILE, [])
            history.insert(0, entry)
            with open(HISTORY_FILE, "w", encoding="utf-8") as f:
                json.dump(history[:HISTORY_MAX], f, ensure_ascii=False, indent=2)
            with open(STATUS_FILE, "w", encoding="utf-8") as f:
                json.dump(entry, f, ensure_ascii=False, indent=2)
        return entry

    client = anthropic.Anthropic(api_key=api_key)
    t_start = time.time()

    all_new_signals = []
    in_tokens_total  = 0
    out_tokens_total = 0
    pdfs_fetched     = 0
    errors           = []
    run_at_str       = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    pdf_state = _load_json(PDF_STATE_FILE, {})
    max_cost  = float(mats_cfg.get("cost_limit_usd", mats_cfg.get("max_cost_usd", 1.0)) or 1.0)
    pdf_cap   = max_pdfs if max_pdfs else MAX_PDFS_PER_RUN
    pages_ok = pages_error = pdfs_found = pdfs_new = 0
    stop = False

    system_prompt = "\n\n".join(filter(None, [
        persona,
        f"## Methode\n{method}" if method else "",
        f"## Hinweise\n{hint}" if hint else "",
    ]))

    import base64
    import hashlib

    for src, eps in pdf_srcs:
        if stop:
            break
        kuerzel = src.get("kuerzel", "")
        name    = src.get("name", "")
        hint_text = next(
            (h.get("text", "") for h in src.get("agent_hints", []) if h.get("agent") == "pdf"),
            src.get("notes", "")
        )

        for ep in eps[:3]:  # Maximal 3 Endpoints pro Quelle
            if stop:
                break
            url = ep.get("url", "")
            label = ep.get("label", "")
            url_state = pdf_state.get(url, {
                "consecutive_errors": 0, "first_error_at": None, "last_error": None,
            })

            page = _fetch(url)
            via_fallback = False
            if not page and src.get("url") and src.get("url") != url:
                page = _fetch(src["url"])
                via_fallback = bool(page)
            if not page:
                err_msg = "Seite nicht abrufbar"
                errors.append(f"{kuerzel}: {err_msg} ({url[:60]})")
                url_state["consecutive_errors"] = url_state.get("consecutive_errors", 0) + 1
                url_state["last_error"]         = err_msg
                url_state["last_error_at"]      = run_at_str
                if not url_state.get("first_error_at"):
                    url_state["first_error_at"] = run_at_str
                pdf_state[url] = url_state
                pages_error += 1
                continue
            pages_ok += 1
            data, ctype, final_url = page
            if via_fallback:
                # Endpunkt selbst ist tot, Startseite diente als Ersatz: weiter als tot dokumentieren
                url_state["consecutive_errors"] = url_state.get("consecutive_errors", 0) + 1
                url_state["last_error"]         = "Endpunkt tot, Startseite als Ersatz genutzt"
                url_state["last_error_at"]      = run_at_str
                if not url_state.get("first_error_at"):
                    url_state["first_error_at"] = run_at_str
            else:
                url_state["consecutive_errors"] = 0
                url_state["last_error"]         = None

            seen = set(url_state.get("seen", []))
            baselined = bool(url_state.get("baselined"))
            direct = {}   # Schlüssel -> bereits geladene Bytes
            if _is_pdf(data, ctype, final_url):
                if len(data) > MAX_PDF_BYTES:
                    links = []
                else:
                    key = "hash:" + hashlib.sha1(data).hexdigest()
                    links = [key]
                    direct[key] = data
            else:
                links = _pdf_links(data, final_url)
            pdfs_found += len(links)
            new = [l for l in links if l not in seen]
            limit = MAX_PER_ENDPOINT if baselined else FIRST_RUN_PER_ENDPOINT
            todo = new[:limit]
            if not baselined:
                seen.update(links)          # Altbestand nur merken, nicht analysieren
            seen.update(todo)
            url_state["seen"] = list(seen)[-600:]
            url_state["baselined"] = True
            pdf_state[url] = url_state
            pdfs_new += len(new)

            for pdf_url in todo:
                if pdfs_fetched >= pdf_cap:
                    log.info("PDF-Limit pro Lauf erreicht (%d)", pdf_cap)
                    stop = True
                    break
                cost_now = in_tokens_total / 1_000_000 * 5.0 + out_tokens_total / 1_000_000 * 25.0
                if cost_now >= max_cost:
                    log.warning("Kostenlimit erreicht (%.3f$ >= %.2f$), Lauf wird abgebrochen", cost_now, max_cost)
                    errors.append("Kostenlimit erreicht, Lauf vorzeitig beendet")
                    stop = True
                    break
                pdf_bytes = direct.get(pdf_url)
                if pdf_bytes is None:
                    got = _fetch(pdf_url, timeout=40)
                    if not got or not _is_pdf(*got):
                        errors.append(f"{kuerzel}: PDF nicht ladbar ({pdf_url[-60:]})")
                        continue
                    pdf_bytes = got[0]
                    if len(pdf_bytes) > MAX_PDF_BYTES:
                        errors.append(f"{kuerzel}: PDF zu groß ({pdf_url[-60:]})")
                        continue
                pdfs_fetched += 1
                shown_url = final_url if pdf_url.startswith("hash:") else pdf_url

                user_message = (
                    f"## Quelle\nKürzel: {kuerzel} | Name: {name}"
                    + (f" | Label: {label}" if label else "")
                    + (f"\nHinweis: {hint_text}" if hint_text else "")
                    + f"\nDokument-URL: {shown_url}"
                    + f"\n\nAnalysiere das beigefügte PDF und extrahiere relevante Signale für den Branchenradar Gesundheitswesen.\n\n"
                    f"Antworte NUR mit einem JSON-Array:\n"
                    f"[\n"
                    f'  {{"title": "Kurzer Titel (max 80 Zeichen)", '
                    f'"summary": "Zusammenfassung (2-3 Sätze)", '
                    f'"category": "Regulierung | Markt | Technologie | Personal | Sonstiges", '
                    f'"tags": ["tag1", "tag2"], '
                    f'"date": "YYYY-MM-DD"}}\n'
                    f"]\n\n"
                    f"Maximal 5 Signale. Nur wenn wirklich relevante Inhalte vorhanden. "
                    f"Wenn keine signifikanten Signale: leeres Array []."
                )
                pdf_b64 = base64.standard_b64encode(pdf_bytes).decode("utf-8")
                try:
                    msg = client.messages.create(
                        model=model,
                        max_tokens=2048,
                        system=system_prompt,
                        messages=[{
                            "role": "user",
                            "content": [
                                {"type": "document",
                                 "source": {"type": "base64", "media_type": "application/pdf", "data": pdf_b64}},
                                {"type": "text", "text": user_message},
                            ],
                        }],
                    )
                    in_tokens_total  += msg.usage.input_tokens  if msg.usage else 0
                    out_tokens_total += msg.usage.output_tokens if msg.usage else 0
                    response_text = "".join(b.text for b in msg.content if b.type == "text")
                    new_sigs = _parse_signals(response_text, kuerzel, shown_url)
                    all_new_signals.extend(new_sigs)
                    log.info("%s: %d Signale aus PDF extrahiert (%s)", kuerzel, len(new_sigs), shown_url[-60:])
                except Exception as e:
                    errors.append(f"{kuerzel}: API-Fehler: {str(e)[:80]}")
                    log.error("API-Fehler für %s: %s", kuerzel, e)

    duration_s = round(time.time() - t_start, 1)
    cost_usd   = round(in_tokens_total / 1_000_000 * 5.0 + out_tokens_total / 1_000_000 * 25.0, 4)

    # State speichern und tote PDF-URLs dokumentieren
    if not dry_run:
        with open(PDF_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(pdf_state, f, ensure_ascii=False, indent=2)

    src_map = {s.get("kuerzel", "").upper(): s for s, _ in pdf_srcs}
    dead_pdfs = []
    for url, s in pdf_state.items():
        if s.get("consecutive_errors", 0) >= DEAD_PDF_THRESHOLD:
            k = next((k for k, src in src_map.items()
                      if any(e.get("url") == url for e in src.get("endpoints", []))), "")
            src = src_map.get(k, {})
            dead_pdfs.append({
                "url":               url,
                "kuerzel":           src.get("kuerzel", k),
                "source_name":       src.get("name", ""),
                "source_url":        src.get("url", ""),
                "consecutive_errors": s["consecutive_errors"],
                "first_error_at":    s.get("first_error_at"),
                "last_error_at":     s.get("last_error_at"),
                "last_error":        s.get("last_error", ""),
            })
    dead_pdfs.sort(key=lambda x: x["consecutive_errors"], reverse=True)
    if not dry_run:
        with open(DEAD_PDFS_FILE, "w", encoding="utf-8") as f:
            json.dump({
                "generated_at": run_at_str,
                "threshold":    DEAD_PDF_THRESHOLD,
                "count":        len(dead_pdfs),
                "dead_pdfs":    dead_pdfs,
            }, f, ensure_ascii=False, indent=2)

    # Signale in signals.json schreiben
    if all_new_signals and not dry_run:
        existing = _load_json(SIGNALS_FILE, [])
        existing.extend(all_new_signals)
        _save_json_locked(SIGNALS_FILE, SIGNALS_LOCK, existing)
        log.info("signals.json aktualisiert: +%d Signale", len(all_new_signals))
    elif dry_run:
        log.info("DRY RUN: %d Signale würden geschrieben", len(all_new_signals))

    entry = {
        "run_at":          datetime.now().strftime("%Y-%m-%d %H:%M"),
        "model":           model,
        "sources_checked": len(pdf_srcs),
        "sources_ok":      pages_ok,
        "sources_error":   pages_error,
        "pdfs_found":      pdfs_found,
        "pdfs_new":        pdfs_new,
        "pdfs_fetched":    pdfs_fetched,
        "signals_new":     len(all_new_signals),
        "input_tokens":    in_tokens_total,
        "output_tokens":   out_tokens_total,
        "duration_s":      duration_s,
        "cost_usd":        cost_usd,
        "errors":          errors,
        "note":            f"{'DRY RUN — ' if dry_run else ''}{pdfs_fetched} PDFs analysiert, {len(all_new_signals)} neue Signale",
    }

    if not dry_run:
        history = _load_json(HISTORY_FILE, [])
        history.insert(0, entry)
        with open(HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(history[:HISTORY_MAX], f, ensure_ascii=False, indent=2)
        with open(STATUS_FILE, "w", encoding="utf-8") as f:
            json.dump(entry, f, ensure_ascii=False, indent=2)

    return entry


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Mats PDF-Analyse-Agent")
    parser.add_argument("--dry-run", action="store_true", help="Keine Änderungen speichern")
    parser.add_argument("--max-pdfs", type=int, default=0, help="Obergrenze analysierter PDFs für diesen Lauf")
    args = parser.parse_args()
    try:
        result = run(dry_run=args.dry_run, max_pdfs=args.max_pdfs)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except Exception as e:
        log.error("Lauf fehlgeschlagen: %s", e)
        sys.exit(1)
