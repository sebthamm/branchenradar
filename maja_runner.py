"""
Maja Runner — vollautomatische Quellen-Pflege via Claude API.
Verarbeitet sources.json in Batches, schreibt Endpoints direkt zurück.
"""
import fcntl
import json
import os
import re
import tempfile
from datetime import datetime

import anthropic

import uuid


def _atomic_save(path, data):
    lock_path = path + ".lock"
    with open(lock_path, "w") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            tmp_fd, tmp_path = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
            try:
                with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
                os.replace(tmp_path, path)
            except Exception:
                os.unlink(tmp_path)
                raise
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)

DATA_DIR         = os.path.join(os.path.dirname(__file__), "data")
SOURCES_FILE     = os.path.join(DATA_DIR, "sources.json")
STATUS_FILE      = os.path.join(DATA_DIR, "maja_status.json")
INSIGHTS_FILE    = os.path.join(DATA_DIR, "maja_insights.json")
DEAD_FEEDS_FILE  = os.path.join(DATA_DIR, "fletcher_dead_feeds.json")
DEAD_SCRAPE_FILE = os.path.join(DATA_DIR, "frank_dead_scrapes.json")
DEAD_PDFS_FILE   = os.path.join(DATA_DIR, "mats_dead_pdfs.json")

BATCH_SIZE = 15


def _load_dead_endpoints():
    """Lädt tote Feed- und Scrape-URLs aus den Crawler-Fehlerberichten.
    Gibt ein Dict {kuerzel -> [{"url", "type", "last_error"}]} zurück."""
    dead = {}

    for path, key, ep_type in [
        (DEAD_FEEDS_FILE,  "dead_feeds",   "feed"),
        (DEAD_SCRAPE_FILE, "dead_scrapes", "scrape"),
        (DEAD_PDFS_FILE,   "dead_pdfs",    "pdf"),
    ]:
        if not os.path.exists(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            for entry in data.get(key, []):
                k = entry.get("kuerzel", "").upper()
                if not k:
                    continue
                dead.setdefault(k, []).append({
                    "url":        entry.get("url", ""),
                    "type":       ep_type,
                    "last_error": entry.get("last_error", ""),
                    "consecutive_errors": entry.get("consecutive_errors", 0),
                })
        except Exception:
            pass
    return dead

# ── Helpers ───────────────────────────────────────────────────────────────────

def _load_sources():
    with open(SOURCES_FILE, encoding="utf-8") as f:
        return json.load(f)

def _save_sources(sources):
    _atomic_save(SOURCES_FILE, sources)

def _source_to_tsv_row(s):
    eps = s.get("endpoints", [])
    ep_str = " | ".join(
        f"{e.get('agent','')}:{e.get('url','')} ({e.get('label','')})"
        + (f" [{e['selector']}]" if e.get("selector") else "")
        for e in eps
    )
    hints = s.get("agent_hints", [])
    def hint(agent):
        h = next((h["text"] for h in hints if h.get("agent") == agent), "")
        return h

    return "\t".join([
        s.get("kuerzel", ""),
        s.get("name", ""),
        s.get("url", ""),
        s.get("region", "Bundesweit"),
        ep_str,
        s.get("primary_category", ""),
        ", ".join(s.get("relevant_roles", [])),
        ", ".join(s.get("ingestion_methods", [])),
        s.get("priority", ""),
        s.get("zugang", ""),
        s.get("expected_update", ""),
        s.get("status", ""),
        s.get("notes", ""),
        hint("scrape"),
        hint("feed"),
        hint("pdf"),
        hint("search"),
        s.get("created_at", ""),
        "",  # letzte Änderung — wird von Maja befüllt
        "",  # Kommentar
    ])

TSV_HEADER = (
    "Kürzel\tName\tURL\tRegion\tEndpoints\tPrimärkategorie\tRelevante Rollen\tAgenten\t"
    "Priorität\tZugang\tAktualisierung\tStatus\tHinweise\t"
    "Agenten-Hinweis (scrape)\tAgenten-Hinweis (feed)\tAgenten-Hinweis (pdf)\tAgenten-Hinweis (search)\t"
    "Datum Hinzugefügt\tDatum Letzte Änderung\tKommentar"
)

def _parse_endpoints(eps_raw):
    endpoints = []
    if not eps_raw:
        return endpoints
    for ep_str in eps_raw.split(" | "):
        ep_str = ep_str.strip()
        if not ep_str:
            continue
        label = ""
        selector = ""
        if "[" in ep_str and ep_str.endswith("]"):
            ep_str, selector = ep_str[:-1].rsplit("[", 1)
            selector = selector.strip()
            ep_str = ep_str.strip()
        if "(" in ep_str and ep_str.endswith(")"):
            ep_str, label = ep_str[:-1].rsplit("(", 1)
            label = label.strip()
            ep_str = ep_str.strip()
        if ":" in ep_str:
            agent_key, url = ep_str.split(":", 1)
        else:
            agent_key, url = "", ep_str
        if url.strip():
            ep = {"url": url.strip(), "agent": agent_key.strip(), "label": label}
            if selector:
                ep["selector"] = selector
            endpoints.append(ep)
    return endpoints

def _parse_tsv_response(tsv_text):
    """Parse Maja's TSV output into a list of partial source dicts keyed by kuerzel."""
    lines = [l for l in tsv_text.strip().splitlines() if l.strip()]
    if not lines:
        return {}
    # Skip header
    start = 1 if "\t" in lines[0] and ("kürzel" in lines[0].lower() or "name" in lines[0].lower()) else 0
    result = {}
    for line in lines[start:]:
        parts = line.split("\t")
        def c(i): return parts[i].strip() if i < len(parts) else ""
        kuerzel = c(0).upper()
        name    = c(1)
        if not name:
            continue
        endpoints = _parse_endpoints(c(4))
        methods_raw = c(7)
        methods = [m.strip() for m in methods_raw.replace(",", " ").split() if m.strip() in ("scrape", "feed", "pdf", "search")]
        roles = [r.strip() for r in c(6).split(",") if r.strip()]
        agent_hints = []
        for i, agent in enumerate(["scrape", "feed", "pdf", "search"], start=13):
            text = c(i)
            if text:
                agent_hints.append({"agent": agent, "text": text})
        result[kuerzel] = {
            "url":               c(2) or None,
            "endpoints":         endpoints,
            "ingestion_methods": methods or None,
            "relevant_roles":    roles or None,
            "agent_hints":       agent_hints or None,
            "notes":             c(12) or None,
            "zugang":            c(9) or None,
            "expected_update":   c(10) or None,
        }
    return result

def _build_dead_endpoints_section(sources_batch, dead_endpoints):
    """Erstellt eine Prompt-Sektion mit toten Endpunkten für die Quellen im Batch."""
    if not dead_endpoints:
        return ""
    lines = []
    for src in sources_batch:
        k = src.get("kuerzel", "").upper()
        entries = dead_endpoints.get(k, [])
        for e in entries:
            lines.append(
                f"- [{k}] {src.get('name', '')} | Typ: {e['type']} | "
                f"URL: {e['url']} | Fehler: {e['last_error'][:80]} "
                f"(seit {e['consecutive_errors']} Läufen)"
            )
    if not lines:
        return ""
    block = "\n".join(lines)
    return f"""
## Fehlerbericht: dauerhaft nicht erreichbare Endpunkte

Die folgenden Endpunkte konnten bei den letzten Crawler-Läufen nicht abgerufen werden.
Prüfe für jede betroffene Quelle, ob es eine aktualisierte URL gibt (z.B. geänderter
Feed-Pfad, neue Domain), und trage sie als korrigierten Endpoint ein. Falls kein
Ersatz gefunden wird, markiere den Endpoint mit "disabled: true" im Endpoints-Feld.

{block}
"""


def _build_prompt(persona, method, hint, output_format, sources_batch, dead_endpoints=None):
    tsv_rows = "\n".join([_source_to_tsv_row(s) for s in sources_batch])
    dead_section = _build_dead_endpoints_section(sources_batch, dead_endpoints or {})
    return f"""{persona}

## Methode
{method}

## Globale Hinweise
{hint}
{dead_section}
{output_format}

---

## Zu pflegende Quellen

{TSV_HEADER}
{tsv_rows}"""

# ── Main runner ───────────────────────────────────────────────────────────────

HISTORY_FILE = os.path.join(DATA_DIR, "maja_history.json")
HISTORY_MAX  = 50

def _load_history():
    if not os.path.exists(HISTORY_FILE):
        return []
    with open(HISTORY_FILE, encoding="utf-8") as f:
        return json.load(f)

MODEL_PRICES = {
    "claude-haiku-4-5-20251001": (1.0,  5.0),
    "claude-sonnet-4-6":         (3.0, 15.0),
    "claude-opus-4-8":           (5.0, 25.0),
}

def test_run(agent_cfg, api_key, model="claude-haiku-4-5-20251001", n=3):
    """Dry-run: verarbeitet die ersten n Quellen ohne Endpoints, schreibt nichts zurück."""
    sources  = _load_sources()
    persona  = agent_cfg.get("persona", "")
    method   = agent_cfg.get("method", "")
    hint     = agent_cfg.get("hint", "")
    out_fmt  = agent_cfg.get("output_format", "")

    sample = [s for s in sources if not s.get("endpoints")][:n]
    if not sample:
        sample = sources[:n]

    client = anthropic.Anthropic(api_key=api_key)
    prompt = _build_prompt(persona, method, hint, out_fmt, sample)

    msg = client.messages.create(
        model=model,
        max_tokens=2048,
        messages=[{"role": "user", "content": prompt}],
    )
    raw = msg.content[0].text if msg.content else ""
    tsv_match = re.search(r"```(?:tsv)?\n(.*?)```", raw, re.DOTALL)
    tsv_text  = tsv_match.group(1) if tsv_match else raw
    parsed    = _parse_tsv_response(tsv_text)

    preview = []
    for src in sample:
        key   = src.get("kuerzel", "").upper()
        patch = parsed.get(key, {})
        preview.append({
            "kuerzel":   src.get("kuerzel", ""),
            "name":      src.get("name", ""),
            "endpoints": patch.get("endpoints", []),
            "raw_tsv":   next((l for l in tsv_text.splitlines() if l.startswith(key + "\t")), ""),
        })

    in_tok  = msg.usage.input_tokens  if msg.usage else 0
    out_tok = msg.usage.output_tokens if msg.usage else 0
    in_p, out_p = MODEL_PRICES.get(model, (3.0, 15.0))
    cost = round((in_tok * in_p + out_tok * out_p) / 1_000_000, 4)

    return {
        "model":          model,
        "sources_tested": len(sample),
        "input_tokens":   in_tok,
        "output_tokens":  out_tok,
        "cost_usd":       cost,
        "preview":        preview,
    }

def _load_insights():
    if not os.path.exists(INSIGHTS_FILE):
        return []
    with open(INSIGHTS_FILE, encoding="utf-8") as f:
        return json.load(f)

def _save_insights(insights):
    _atomic_save(INSIGHTS_FILE, insights)

def _generate_insights(client, model, sources_processed, run_at):
    """Zweiter Claude-Call: systemische Verbesserungsvorschläge aus dem Lauf ableiten."""
    no_ep      = [s for s in sources_processed if not s.get("endpoints")]
    multi_ep   = [s for s in sources_processed if len(s.get("endpoints", [])) >= 3]
    no_region  = [s for s in sources_processed if not s.get("region") or s.get("region") == "Bundesweit"]
    no_zugang  = [s for s in sources_processed if not s.get("zugang")]
    ep_types   = {}
    for s in sources_processed:
        for ep in s.get("endpoints", []):
            t = ep.get("agent", "")
            ep_types[t] = ep_types.get(t, 0) + 1

    summary = f"""Du bist Maja, Quellen-Pflege-Agent für den Branchenradar Gesundheitswesen.
Du hast gerade {len(sources_processed)} Quellen verarbeitet. Hier ist eine Zusammenfassung:

- Quellen ohne Endpoints nach dem Lauf: {len(no_ep)} (z.B. {', '.join(s['kuerzel'] for s in no_ep[:5])})
- Quellen mit ≥3 Endpoints: {len(multi_ep)}
- Quellen ohne Region: {len(no_region)}
- Quellen ohne Zugangsinfo: {len(no_zugang)}
- Endpoint-Typen gesamt: {json.dumps(ep_types, ensure_ascii=False)}

Analysiere diese Daten und leite daraus konkrete, systemische Verbesserungsvorschläge ab.
Fokussiere auf Muster und strukturelle Probleme — nicht auf einzelne Quellen.

Antworte NUR mit einem JSON-Array, ohne Erklärung davor oder danach:
[
  {{
    "category": "Datenpflege | Prompt | Prozess | Datenmodell",
    "title": "Kurzer Titel (max 60 Zeichen)",
    "description": "Konkrete Beschreibung des Problems und was verbessert werden sollte (2-4 Sätze)"
  }}
]

Maximal 5 Vorschläge. Nur wenn du wirklich etwas Konkretes siehst."""

    try:
        msg = client.messages.create(
            model=model,
            max_tokens=1024,
            messages=[{"role": "user", "content": summary}],
        )
        raw = msg.content[0].text if msg.content else "[]"
        match = re.search(r"\[.*\]", raw, re.DOTALL)
        proposals = json.loads(match.group(0)) if match else []
    except Exception:
        proposals = []

    if not proposals:
        return

    existing = _load_insights()
    for p in proposals:
        existing.insert(0, {
            "id":          str(uuid.uuid4()),
            "run_at":      run_at,
            "category":    p.get("category", "Sonstiges"),
            "title":       p.get("title", "")[:120],
            "description": p.get("description", ""),
            "status":      "neu",
            "status_updated_at": None,
        })
    _save_insights(existing)

def _append_history(entry):

    history = _load_history()
    history.insert(0, entry)
    history = history[:HISTORY_MAX]
    _atomic_save(HISTORY_FILE, history)

def run(agent_cfg, api_key, model="claude-haiku-4-5-20251001", from_idx=None, to_idx=None):
    all_sources = _load_sources()
    lo = (int(from_idx) - 1) if from_idx is not None else 0
    hi = int(to_idx) if to_idx is not None else len(all_sources)
    lo = max(0, lo)
    hi = min(hi, len(all_sources))
    sources = all_sources[lo:hi]
    range_label = f"{lo+1}–{lo+len(sources)}" if (from_idx is not None or to_idx is not None) else f"1–{len(all_sources)}"
    started_at = datetime.now()
    run_at     = started_at.strftime("%Y-%m-%d %H:%M:%S")
    persona    = agent_cfg.get("persona", "")
    method     = agent_cfg.get("method", "")
    hint       = agent_cfg.get("hint", "")
    out_fmt    = agent_cfg.get("output_format", "")
    cost_limit = float(agent_cfg.get("cost_limit_usd", 0) or 0)

    client = anthropic.Anthropic(api_key=api_key)
    dead_endpoints = _load_dead_endpoints()

    batches        = [sources[i:i+BATCH_SIZE] for i in range(0, len(sources), BATCH_SIZE)]
    updated        = 0
    errors         = []
    input_tokens   = 0
    output_tokens  = 0
    limit_hit      = False

    for batch_idx, batch in enumerate(batches):
        in_price, out_price = MODEL_PRICES.get(model, (3.0, 15.0))
        cost_so_far = (input_tokens * in_price + output_tokens * out_price) / 1_000_000
        if cost_limit > 0 and cost_so_far >= cost_limit:
            errors.append(f"Kostenlimit von {cost_limit:.2f} USD erreicht nach Batch {batch_idx} ({cost_so_far:.4f} USD). Abbruch.")
            limit_hit = True
            break

        prompt = _build_prompt(persona, method, hint, out_fmt, batch, dead_endpoints)
        try:
            msg = client.messages.create(
                model=model,
                max_tokens=4096,
                messages=[{"role": "user", "content": prompt}],
            )
            input_tokens  += msg.usage.input_tokens  if msg.usage else 0
            output_tokens += msg.usage.output_tokens if msg.usage else 0
            raw = msg.content[0].text if msg.content else ""
            tsv_match = re.search(r"```(?:tsv)?\n(.*?)```", raw, re.DOTALL)
            tsv_text  = tsv_match.group(1) if tsv_match else raw
            parsed    = _parse_tsv_response(tsv_text)

            for src in sources:
                key = src.get("kuerzel", "").upper()
                if key not in parsed:
                    continue
                patch = parsed[key]
                if patch.get("endpoints"):
                    src["endpoints"] = patch["endpoints"]
                    updated += 1
                if patch.get("ingestion_methods"):
                    src["ingestion_methods"] = patch["ingestion_methods"]
                if patch.get("relevant_roles"):
                    src["relevant_roles"] = patch["relevant_roles"]
                if patch.get("agent_hints"):
                    existing = {h["agent"]: h for h in src.get("agent_hints", [])}
                    for h in patch["agent_hints"]:
                        existing[h["agent"]] = h
                    src["agent_hints"] = list(existing.values())
                for field in ("notes", "zugang", "expected_update"):
                    if patch.get(field):
                        src[field] = patch[field]
                if patch.get("url"):
                    src["url"] = patch["url"]

        except Exception as e:
            errors.append(f"Batch {batch_idx + 1}: {str(e)[:120]}")

    # Always write back the full source list (patches applied in-place to dicts)
    _save_sources(all_sources)

    duration_s = int((datetime.now() - started_at).total_seconds())

    in_price, out_price = MODEL_PRICES.get(model, (3.0, 15.0))
    cost_usd = (input_tokens * in_price + output_tokens * out_price) / 1_000_000

    status = {
        "running":          False,
        "run_at":           run_at,
        "duration_s":       duration_s,
        "model":            model,
        "range":            range_label,
        "sources_total":    len(sources),
        "batches":          len(batches),
        "endpoints_added":  updated,
        "input_tokens":     input_tokens,
        "output_tokens":    output_tokens,
        "cost_usd":         round(cost_usd, 4),
        "errors":           errors,
    }
    _atomic_save(STATUS_FILE, status)

    _append_history(status)
    _generate_insights(client, model, sources, run_at)
    return status
