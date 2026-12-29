import csv
import hmac
import io
import json
import os
import secrets
import uuid
import zipfile
import bcrypt
import subprocess
from datetime import datetime, timedelta, timezone
from functools import wraps
from flask import (
    Flask, render_template, request, redirect, url_for,
    session, flash, jsonify, abort, Response
)
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)

_secret = os.environ.get("SECRET_KEY", "")
if not _secret or _secret == "change-me-in-production":
    import sys
    print("FEHLER: SECRET_KEY nicht gesetzt oder Standard-Wert. Bitte in .env setzen.", file=sys.stderr)
    if os.environ.get("FLASK_ENV") != "development":
        sys.exit(1)
app.secret_key = _secret or "dev-only-insecure-key"

app.config.update(
    SESSION_COOKIE_HTTPONLY  = True,
    SESSION_COOKIE_SAMESITE  = "Lax",
    SESSION_COOKIE_SECURE    = os.environ.get("HTTPS", "1") == "1",
)

DATA_DIR      = os.path.join(os.path.dirname(__file__), "data")
SIGNALS_FILE  = os.path.join(DATA_DIR, "signals.json")
USERS_FILE    = os.path.join(DATA_DIR, "users.json")
ENTITIES_FILE = os.path.join(DATA_DIR, "entities.json")
PRIO_OVERRIDES_FILE = os.path.join(DATA_DIR, "signal_prio_overrides.json")
ENTITY_HIDDEN_FILE  = os.path.join(DATA_DIR, "entity_hidden_signals.json")
SECTIONS_FILE = os.path.join(DATA_DIR, "sections.seed.json")  # sections are static
TODOS_FILE    = os.path.join(DATA_DIR, "todos.json")
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
SOURCES_FILE             = os.path.join(DATA_DIR, "sources.json")
AGENT_CONFIGS_FILE       = os.path.join(DATA_DIR, "agent_configs.json")
SIGNAL_MATCHES_FILE      = os.path.join(DATA_DIR, "signal_matches.json")
SIGNAL_FINAL_FILE        = os.path.join(DATA_DIR, "signal_final.json")
HIDDEN_SIGNALS_FILE      = os.path.join(DATA_DIR, "hidden_signals.json")

SIGNAL_FINAL_ARCHIVE_DIR = os.path.join(DATA_DIR, "signal_final_archive")
AGENT_REPORTS_FILE       = os.path.join(DATA_DIR, "agent_reports.json")
NOTIFICATIONS_FILE       = os.path.join(DATA_DIR, "notifications.json")
FEEDBACK_FILE            = os.path.join(DATA_DIR, "feedback.json")

DEFAULT_TODO_CATEGORIES = [
    "Abrechnung & Vergütung",
    "Compliance & Regulatorik",
    "Praxisorganisation",
    "IT & Digitalisierung",
    "Personal & Fortbildung",
]

def _init_data():
    """Copy seed files to data files on first run if data files don't exist."""
    import shutil
    for name in ("signals", "users", "entities", "todos", "sources"):
        target = os.path.join(DATA_DIR, f"{name}.json")
        seed   = os.path.join(DATA_DIR, f"{name}.seed.json")
        if not os.path.exists(target) and os.path.exists(seed):
            shutil.copy2(seed, target)
    # settings is a dict, not a list
    if not os.path.exists(SETTINGS_FILE):
        seed = os.path.join(DATA_DIR, "settings.seed.json")
        if os.path.exists(seed):
            shutil.copy2(seed, SETTINGS_FILE)
        else:
            _save(SETTINGS_FILE, {"default_todo_categories": DEFAULT_TODO_CATEGORIES})
    # agent_configs: copy from seed if missing (seed = last committed version)
    if not os.path.exists(AGENT_CONFIGS_FILE):
        seed = os.path.join(DATA_DIR, "agent_configs.seed.json")
        if os.path.exists(seed):
            shutil.copy2(seed, AGENT_CONFIGS_FILE)

_init_data()

DEPLOY_TOKEN = os.environ.get("DEPLOY_TOKEN", "")

STATUS_ORDER = ["action", "announced", "develop", "radar", "active"]
CATEGORIES = {
    "krankenkassen": "GKV & Kassen",
    "digital":       "Digital & TI",
    "gesetze":       "Gesetze & Recht",
    "personal":      "Personal & Tarife",
    "praxis":        "Praxismanagement",
}
LABEL_TO_CAT = {v: k for k, v in CATEGORIES.items()}
# Legacy-Labels aus älteren Signal-Datensätzen
LABEL_TO_CAT.update({
    "Krankenkassen & GKV":   "krankenkassen",
    "Gesetze & Regulatorien":"gesetze",
    "Digitalisierung & TI":  "digital",
    "Digitalisierung":       "digital",
})
STATUS_LABELS = {
    "action":    "Handlungsbedarf",
    "announced": "Angekündigt",
    "develop":   "In Entwicklung",
    "radar":     "Im Radar",
    "active":    "Verfügbar / In Kraft",
}
SIGNAL_PRIORITY_LABELS = {
    "muss":   "Muss",
    "sollte": "Soll",
    "kann":   "Kann",
}
ENTWICKLUNGSSTAND_LABELS = {
    "beobachtung":      "Beobachtung",
    "entwurf":          "Entwurf",
    "konsultation":     "Konsultation",
    "beschlossen":      "Beschlossen",
    "veroeffentlicht":  "Verkündet / Veröffentlicht",
    "in_kraft_kuenftig":"In Kraft ab [Datum]",
    "in_kraft":         "In Kraft",
    "aufgehoben":       "Aufgehoben / Abgelöst",
}
HANDLUNGSZEITPUNKT_LABELS = {
    "jetzt":       "Jetzt handeln",
    "vorbereiten": "Bald handeln",
    "beobachten":  "Beobachten",
    "keine_aktion":"Keine Aktion",
}
AUFWAND_LABELS = {
    "unter_15":        "< 15 Min.",
    "15_60":           "15–60 Min.",
    "mehrere_stunden": "Mehrere Stunden",
}
SIGNAL_ROLLEN = [
    "Praxisleitung",
    "Ärzt:innen",
    "MFA / ZFA",
    "Abrechnung",
    "Praxismanagement",
    "Datenschutz",
    "QM",
]
ROLE_LABELS = {
    "superadmin": "Superadmin",
    "admin":      "Admin",
    "user":       "Nutzer",
}

PRAXIS_FACHRICHTUNGEN = {
    "zahnarzt":  "Zahnarzt / Zahnaerztin",
    "allgemein": "Allgemeinmedizin / Hausarzt",
    "facharzt":  "Facharzt (andere Fachrichtung)",
    "mvz":       "MVZ / Medizinisches Versorgungszentrum",
}
PRAXIS_ZULASSUNG = {
    "gkv":    "Vertragsarzt/-zahnarzt (GKV)",
    "privat": "Privatarzt/-zahnarzt",
    "beides": "GKV und Privat",
}
PRAXIS_STRUKTUR = {
    "einzel":       "Einzelpraxis",
    "gemeinschaft": "Gemeinschaftspraxis / BAG",
    "mvz":          "MVZ",
}
PRAXIS_BUNDESLAENDER = [
    "Baden-Wuerttemberg","Bayern","Berlin","Brandenburg","Bremen","Hamburg",
    "Hessen","Mecklenburg-Vorpommern","Niedersachsen","Nordrhein-Westfalen",
    "Rheinland-Pfalz","Saarland","Sachsen","Sachsen-Anhalt",
    "Schleswig-Holstein","Thueringen",
]
# Mapping Langname (wie im Praxisprofil gespeichert) -> 2-Letter-Code (wie in Signal-Tagging)
_BL_NAME_TO_CODE = {
    "Baden-Wuerttemberg": "BW", "Baden-Württemberg": "BW",
    "Bayern": "BY",
    "Berlin": "BE",
    "Brandenburg": "BB",
    "Bremen": "HB",
    "Hamburg": "HH",
    "Hessen": "HE",
    "Mecklenburg-Vorpommern": "MV",
    "Niedersachsen": "NI",
    "Nordrhein-Westfalen": "NW",
    "Rheinland-Pfalz": "RP",
    "Saarland": "SL",
    "Sachsen": "SN",
    "Sachsen-Anhalt": "ST",
    "Schleswig-Holstein": "SH",
    "Thueringen": "TH", "Thüringen": "TH",
}
_QUELLEN_FILTER = {
    "zahnarzt":  {"KZBV", "BMG", "GBA"},
    "allgemein": {"KBV", "GKV-SV", "BMG", "GBA"},
    "facharzt":  {"KBV", "GKV-SV", "BMG", "GBA"},
    "mvz":       {"KBV", "GKV-SV", "KZBV", "BMG", "GBA"},
}

# Quellen, die ausschließlich für Zahnarztpraxen relevant sind
_DENTAL_ONLY_SOURCES = {
    "KZBV", "BZÄK", "DAHZ", "COED", "FWDF", "FVDZ", "IDZ", "P2",
    # KZV regional
    "KBW", "KB", "KB2", "KB3", "KH", "KH2", "KLB", "KMV",
    "KN", "KN2", "KRP", "KS", "KS2", "KSA", "KSH", "KT", "KWL",
    # Zahnärztekammern
    "ZB", "ZB2", "ZH", "ZMV", "ZN", "ZN2", "ZSA", "ZSH", "ZWL",
    "BL2", "LBW2", "LB2", "LH2", "LRP2", "LS", "LT2", "ASAZ",
    # Dental-Fachgesellschaften und -Medien
    "BE", "BDK", "CD", "COH", "D2", "D5", "D6", "D7", "D8", "D9",
    "D10", "D11", "D12", "D13", "D14", "D15", "D16", "D17", "D18",
    "D19", "D20", "D21", "DM", "DTD", "DW", "I3", "I4", "MD",
    "QP", "V2", "V3", "ZA", "ZO", "ZO2",
}

# Bundesland-Code je regionaler Quelle (Fallback wenn Signal kein bundeslaender hat)
_QUELLEN_BUNDESLAND = {
    # Kassenärztliche Vereinigungen
    "KVBW": "BW", "KVB": "BY", "KVB2": "BE", "KVB3": "BB", "KVB4": "HB",
    "KVH": "HH", "KVH2": "HE", "KVMV": "MV", "KVN": "NI", "KVN2": "NW",
    "KVRP": "RP", "KVS": "SL", "KVS2": "SN", "KVSA": "ST", "KVSH": "SH",
    "KVT": "TH", "KVWL": "NW",
    # Kassenzahnärztliche Vereinigungen
    "KBW": "BW", "KB": "BY", "KB2": "BE", "KB3": "HB", "KH": "HH",
    "KH2": "HE", "KLB": "BB", "KMV": "MV", "KN": "NI", "KN2": "NW",
    "KRP": "RP", "KS": "SL", "KS2": "SN", "KSA": "ST", "KSH": "SH",
    "KT": "TH", "KWL": "NW",
    # Ärztekammern
    "AB": "BE", "AB2": "HB", "AS": "SL", "AH": "HH", "AMV": "MV",
    "AN": "NI", "AN2": "NW", "ASA": "ST", "ASH": "SH", "AWL": "NW",
    "BL": "BY", "LBW": "BW", "LB": "BB", "LH": "HE", "LRP": "RP",
    "LT": "TH", "SL": "SN",
    # Zahnärztekammern
    "BL2": "BY", "LBW2": "BW", "LB2": "BB", "LH2": "HE", "LRP2": "RP",
    "LS": "SN", "LT2": "TH", "ZB": "BE", "ZB2": "HB", "ZH": "HH",
    "ZMV": "MV", "ZN": "NI", "ZN2": "NW", "ZSA": "ST", "ZSH": "SH",
    "ZWL": "NW",
    # Landesministerien
    "BSGPP": "BY", "HMFSSG": "HE", "MAGSNW": "NW", "MASFGS": "SL",
    "MASGGS": "ST", "MGSB": "BB", "MJGSH": "SH", "MSGIBW": "BW",
    "MSGSMV": "MV", "MWGRP": "RP", "NMSAGG": "NI", "SSSGGZ": "SN",
    "SGPGB": "BE", "SHG": "HH", "TMSGAF": "TH", "SGFVB": "HB",
}

_DOMAIN_KUERZEL = {
    "bundesgesundheitsministerium.de": "BMG",
    "g-ba.de":                         "GBA",
    "gkv-spitzenverband.de":           "GKV-SV",
    "kbv.de":                          "KBV",
    "kzbv.de":                         "KZBV",
    # KZV-Regional (Kassenzahnärztliche Vereinigungen) → alle Zahnarzt-only
    "kzv-saarland.de":                 "KS",
    "kzv-sachsen.de":                  "KS2",
    "kzv-sachsen-anhalt.de":           "KSA",
    "kzv-sh.de":                       "KSH",
    "kzv-thueringen.de":               "KT",
    "kzv-wl.de":                       "KWL",
    "kzv-rlp.de":                      "KRP",
    "kzvrlp.de":                       "KRP",
    "kzv-bawue.de":                    "KBW",
    "kzv-berlin.de":                   "KB2",
    "kzv-bb.de":                       "KLB",
    "kzv-bremen.de":                   "KB3",
    "kzv-hamburg.de":                  "KH",
    "kzv-hessen.de":                   "KH2",
    "kzv-mv.de":                       "KMV",
    "kzv-niedersachsen.de":            "KN",
    "kzv-nordrhein.de":                "KN2",
    "kzv-bayerns.de":                  "KB",
    # Zahnärztekammern
    "bzaek.de":                        "BZÄK",
    "zahnaerztekammer.de":             "BZÄK",
    # Dental-Fachmedien
    "zm-online.de":                    "DW",
    "dzw.de":                          "DW",
    "quintessence-publishing.com":     "QP",
}

def _signal_kuerzel(sig):
    k = sig.get("kuerzel") or sig.get("source")
    if k: return k.upper()
    for src2 in sig.get("sources") or []:
        url = src2.get("url", "")
        for domain, kuerzel in _DOMAIN_KUERZEL.items():
            if domain in url:
                return kuerzel
    return None

# Titel-Keywords die auf Zahnarzt-spezifische Signale hinweisen
_DENTAL_TITLE_KEYWORDS = [
    "Zahnarzt", "Zahnärzt", "Zahnarztprax", "Zahnärztin",
    "Mundhöhlenkrebs", "Kariesdiagnose", "Schienentherapie",
    "BEMA", "Festzuschüsse", "Zahnarzt",
]

def _signal_is_dental_by_title(sig):
    # Nur Titel prüfen, nicht Summary — vermeidet Fehlfilterung bei Signalen,
    # die Zahnarztpraxen als Nebenerwähnung haben
    title = sig.get("title") or ""
    return any(kw in title for kw in _DENTAL_TITLE_KEYWORDS)

def _signal_within_age_limit(sig, months=12):
    if sig.get("dauerhaft"):
        return True
    ts = sig.get("ida_reviewed_at") or sig.get("created_at")
    if not ts:
        return True
    try:
        d = datetime.strptime(ts[:10], "%Y-%m-%d")
        cutoff = datetime.now() - timedelta(days=30 * months)
        return d >= cutoff
    except Exception:
        return True

def _signal_relevant_fachrichtung(sig, fach):
    rf = (sig.get("relevant_for") or {}).get("fachrichtung")
    if rf:
        if "alle" in rf: return True
        return fach in rf
    kuerzel = _signal_kuerzel(sig)
    # Zahnarzt-spezifische Quellen (via Kürzel oder Domain) ausblenden
    if kuerzel and kuerzel in _DENTAL_ONLY_SOURCES and fach != "zahnarzt":
        return False
    # Fallback: Titel-Analyse wenn kein eindeutiges Kürzel
    if not kuerzel and fach != "zahnarzt" and _signal_is_dental_by_title(sig):
        return False
    allowed = _QUELLEN_FILTER.get(fach, set())
    if kuerzel and kuerzel in allowed: return True
    # Unbekannte Quelle außerhalb der Blocklist → durchlassen
    return True

# ── Data helpers ──────────────────────────────────────────────────────────────

def _load(path):
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)

def _save(path, data):
    import fcntl, tempfile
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

def load_signals():   return _load(SIGNALS_FILE)
def save_signals(d):  _save(SIGNALS_FILE, d)
def load_users():     return _load(USERS_FILE)
def save_users(d):    _save(USERS_FILE, d)
def load_entities():  return _load(ENTITIES_FILE)
def save_entities(d): _save(ENTITIES_FILE, d)
def load_prio_overrides():
    if not os.path.exists(PRIO_OVERRIDES_FILE):
        return []
    try:
        with open(PRIO_OVERRIDES_FILE) as f:
            return json.load(f)
    except Exception:
        return []
def save_prio_overrides(data):
    with open(PRIO_OVERRIDES_FILE, 'w') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
def load_entity_hidden():
    if not os.path.exists(ENTITY_HIDDEN_FILE):
        return {}
    try:
        with open(ENTITY_HIDDEN_FILE) as f:
            return json.load(f)
    except Exception:
        return {}
def save_entity_hidden(data):
    with open(ENTITY_HIDDEN_FILE, 'w') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
def load_sections():  return _load(SECTIONS_FILE)
def load_todos():     return _load(TODOS_FILE)
def save_todos(d):    _save(TODOS_FILE, d)
def load_feedback():  return _load(FEEDBACK_FILE)
def save_feedback(d): _save(FEEDBACK_FILE, d)
def load_sources():   return _load(SOURCES_FILE)
def save_sources(d):  _save(SOURCES_FILE, d)

_SEARCH_OUTPUT_FORMAT = (
    "## Ausgabeformat\n"
    "Für jedes gefundene Signal erstelle einen Eintrag mit folgenden Feldern:\n\n"
    "**Titel:** [Sprechender Action-Titel im Stil eines Managementpräsentations-Titels – prägnant, aktiv, handlungsorientiert, 8–12 Wörter]\n"
    "**Zusammenfassung:** [500–1000 Zeichen. Was passiert konkret, was bedeutet das für Gesundheitseinrichtungen?]\n"
    "**Veröffentlicht am:** [TT.MM.JJJJ – Datum der Veröffentlichung durch die Quelle; immer befüllen wenn bekannt]\n"
    "**Beschlossen am:** [TT.MM.JJJJ – Datum des Beschlusses/der Entscheidung, z.B. G-BA-Beschlussdatum; leer lassen wenn nicht zutreffend]\n"
    "**Im Bundesanzeiger:** [TT.MM.JJJJ – Datum der amtlichen Bekanntmachung im Bundesanzeiger oder EU-Amtsblatt; nur für Gesetze/Verordnungen]\n"
    "**Gilt ab:** [TT.MM.JJJJ – Datum des Inkrafttretens oder der Wirksamkeit; z.B. 01.10.2026 für zukünftige Regelungen]\n"
    "**Frist bis:** [TT.MM.JJJJ – Handlungsfrist oder Stellungnahmefrist; z.B. bei AWMF-Konsultationen oder Übergangszeiträumen]\n"
    "**Entwicklungsstand:** [Genau eines von: Beobachtung | Entwurf | Konsultation | Beschlossen | Verkündet / Veröffentlicht | In Kraft ab [Datum] | In Kraft | Aufgehoben / Abgelöst]\n"
    "  → Beobachtung: früher Hinweis, noch nicht formalisiert\n"
    "  → Entwurf: Referentenentwurf oder Beschlussentwurf veröffentlicht\n"
    "  → Konsultation: formale Konsultationsphase mit Frist (z.B. AWMF, EU)\n"
    "  → Beschlossen: formal beschlossen (G-BA, Bundestag), noch nicht im Bundesanzeiger\n"
    "  → Verkündet / Veröffentlicht: im Bundesanzeiger / Amtsblatt, noch nicht wirksam oder Sicherheitsinformation\n"
    "  → In Kraft ab [Datum]: verkündet, zukünftiges Inkrafttreten bekannt\n"
    "  → In Kraft: unmittelbar rechtlich wirksam\n"
    "  → Aufgehoben / Abgelöst: widerrufen oder durch neue Regelung ersetzt\n"
    "**Handlungszeitpunkt:** [Genau eines von: Sofort | Kurzfristig (< 3 Monate) | Mittelfristig (3–12 Monate) | Langfristig (> 12 Monate) | Beobachten]\n"
    "**Quelle 1:** [Name der Quelle, z.B. G-BA, BMG, gematik, BZÄK]\n"
    "**Quellenlink 1:** [Direkte URL zum Originaldokument oder zur Meldung]\n"
    "**Agent:** [Exakter Name dieses Agenten: scrape | feed | pdf | search]\n"
    "**Region:** [Geltungsbereich: Bundesweit | Bayern | Nordrhein-Westfalen | … | EU / International]\n\n"
    "Alle anderen Felder (Priorität, Kategorie, Fachbereich, Betroffene Rollen, Aufwand, Nächster Schritt) "
    "werden von den Such-Agenten nicht befüllt und bleiben leer.\n\n"
    "**Granularität — Wann aufteilen, wann zusammenfassen:**\n"
    "Erstelle **ein Signal pro eigenständiger Maßnahme**. Trenne immer dann, wenn sich mindestens eines dieser Merkmale unterscheidet:\n"
    "– Empfänger (z.B. nur Zahnärzte vs. nur Hausärzte)\n"
    "– Handlung (z.B. Abrechnungsänderung vs. Gerätepflicht vs. Dokumentationspflicht)\n"
    "– Frist oder Inkrafttreten (z.B. sofort vs. ab 01.01.2027)\n"
    "– Rechtlicher Rahmen (z.B. Gesetz vs. G-BA-Richtlinie vs. Sicherheitsmitteilung)\n\n"
    "**Beispiel Spargesetz:** Ein Artikel beschreibt Arzneimittelausschlüsse, Cannabis-Neuregelungen und Wegfall von Hygienezuschlägen. "
    "Das sind drei separate Signale mit unterschiedlichen Empfängern und Fristen — nicht ein Signal 'Spargesetz'.\n\n"
    "**Beispiel G-BA-Beschlüsse:** Eine Übersichtsseite listet sieben Arzneimittelbewertungen. "
    "Jede Bewertung ist ein eigenständiges Signal — auch wenn du die Zielgruppenrelevanz niedrig einschätzt. "
    "**Deine Aufgabe ist sammeln, nicht filtern.** Relevanzentscheidungen trifft der nachgelagerte Bewertungs-Agent.\n\n"
    "**Zusammenfassen** nur wenn: dieselbe Maßnahme, dieselben Empfänger, dasselbe Inkrafttreten — "
    "aber von mehreren Quellen berichtet. In diesem Fall eine Quelle als Primärquelle, weitere als Quelle 2 / Quelle 3.\n\n"
    "---\n\n"
    "## Crawl-Report\n"
    "Nach allen Signalen: Erstelle eine separate Tabelle im TSV-Format (Tab-getrennt) mit genau diesen 5 Spalten:\n"
    "Quelle\tAnzahl Signale\tHinweise/Probleme\tTimestamp\tAgent\n\n"
    "Führe **jede geprüfte Quelle** auf – auch solche ohne neue Signale oder mit technischen Problemen.\n"
    "– Anzahl Signale: Anzahl der in diesem Lauf für diese Quelle erstellten Signale (0 wenn keine)\n"
    "– Hinweise/Probleme: z.B. 'Seite nicht erreichbar', 'Login erforderlich', 'Kein neuer Inhalt', leer wenn ok\n"
    "– Timestamp: aktuelles Datum/Uhrzeit im Format JJMMDDhhmm (z.B. 2608061430)\n"
    "– Agent: exakter Name dieses Agenten (scrape | feed | pdf | search)"
)

_SEARCH_PERSONA_BASE = (
    "Du bist ein spezialisierter Such-Agent für den Branchenradar Gesundheitswesen. "
    "Deine Aufgabe ist es, relevante neue regulatorische Inhalte zu finden und als strukturierte Signale aufzubereiten. "
    "Ein Signal fasst ein regulatorisches Ereignis prägnant zusammen (500–1000 Zeichen) "
    "und gibt ihm einen sprechenden, handlungsorientierten Titel."
)

_SOURCE_MAINTENANCE_PERSONA = (
    "Du bist ein Quellen-Pflege-Agent für den Branchenradar Gesundheitswesen. "
    "Du erhältst eine Liste bestehender Quellen mit ihren aktuell hinterlegten Details. "
    "Deine Aufgabe ist es, jede Quelle zu analysieren und die hinterlegten Informationen zu vervollständigen, "
    "zu korrigieren und zu konkretisieren — insbesondere die URL-Endpunkte und Agenten-Hinweise."
)

_SOURCE_MAINTENANCE_METHOD = (
    "Gehe jede Quelle der übergebenen Liste durch:\n"
    "1. Prüfe ob die Quelle bereits Einträge in der Endpoints-Spalte hat. "
    "Quellen ohne Endpoints haben höchste Priorität — sie werden vom System aktuell gar nicht abgerufen.\n"
    "2. Suche nach konkreten Feed-/RSS-Endpunkten (typisch: /feed, /rss.xml, /atom.xml, Link-Tags im HTML-Header)\n"
    "3. Identifiziere relevante Unterseiten für Scrape-Endpunkte (Beschlüsse, Aktuelles, Pressemitteilungen, Rundschreiben, PDF-Verzeichnisse)\n"
    "4. Prüfe ob die zugewiesenen Agenten (scrape/feed/pdf/search) noch die richtigen sind\n"
    "5. Formuliere einen konkreten Agenten-Hinweis der beschreibt wo genau neue Inhalte zu finden sind\n"
    "6. Ergänze fehlende Felder soweit recherchierbar (Zugang, Aktualisierungsfrequenz, Hinweise)\n"
    "Hinweis: CSS-Selektoren für Scrape-Endpunkte werden automatisch durch Sol (Selektor-Finder) ermittelt — "
    "du musst diese nicht selbst recherchieren."
)

_SOURCE_MAINTENANCE_HINT = (
    "Priorität: Quellen ohne Endpoints-Einträge zuerst bearbeiten — diese werden aktuell nicht abgerufen. "
    "Fokussiere auf Vollständigkeit und Konkretheit: Eine URL wie 'https://www.g-ba.de' ist nutzlos, "
    "'https://www.g-ba.de/beschluesse/' ist brauchbar. "
    "Endpoint-Format: 'feed:https://example.com/rss.xml (RSS-Feed) | scrape:https://example.com/news/ (Aktuelles)'. "
    "Mehrere Endpunkte mit ' | ' trennen. CSS-Selektoren NICHT eintragen — das übernimmt Sol automatisch. "
    "Wenn du keinen direkten Feed findest, benenne die spezifische Unterseite die gecrawlt werden soll. "
    "Wenn eine Quelle weder Feed noch crawlbare Unterseite hat, empfehle 'search' als Agenten-Methode. "
    "Belasse Felder die du nicht mit Sicherheit ergänzen kannst leer — keine Vermutungen."
)

_SOURCE_TSV_HEADER = (
    "Kürzel\tName\tURL\tRegion\tEndpoints\tPrimärkategorie\tRelevante Rollen\tAgenten\t"
    "Priorität\tZugang\tAktualisierung\tStatus\tHinweise\t"
    "Agenten-Hinweis (scrape)\tAgenten-Hinweis (feed)\tAgenten-Hinweis (pdf)\tAgenten-Hinweis (search)\t"
    "Datum Hinzugefügt\tDatum Letzte Änderung\tKommentar"
)

_SOURCE_OUTPUT_RULES = (
    "Regeln:\n"
    "- 'URL': direkter Einstiegspunkt (Unterseite/Feed/Dokumentverzeichnis), nicht die Homepage\n"
    "- 'Feed-URL': RSS/Atom-URL falls vorhanden, sonst leer\n"
    "- 'Agenten': kommagetrennt aus scrape | feed | pdf | search\n"
    "- 'Relevante Rollen': kommagetrennt\n"
    "- 'Agenten-Hinweis (X)': nur für den/die zugewiesenen Agenten befüllen, konkret, max. 2 Sätze\n"
    "- 'Datum Hinzugefügt': leer lassen wenn Quelle bereits bestand — nur bei neuen Quellen heutiges Datum JJJJ-MM-TT\n"
    "- 'Datum Letzte Änderung': heutiges Datum JJJJ-MM-TT wenn du Felder angepasst hast, sonst leer\n"
    "- 'Kommentar': kurze Beschreibung was du geändert/hinzugefügt hast, z.B. 'Feed-URL ergänzt', 'Neu hinzugefügt'\n"
    "Liefere eine vollständige Liste aller Quellen (bestehende + neue/geänderte) als einzige TSV-Tabelle mit Kopfzeile."
)

_SOURCE_MAINTENANCE_OUTPUT = (
    "## Ausgabeformat\n"
    "Liefere eine vollständige gesamthafte Quellenliste als TSV (Tab-getrennt) mit genau dieser Kopfzeile:\n\n"
    + _SOURCE_TSV_HEADER + "\n\n"
    + _SOURCE_OUTPUT_RULES
)

_SOURCE_RESEARCH_PERSONA = (
    "Du bist ein Quellen-Recherche-Agent für den Branchenradar Gesundheitswesen. "
    "Deine Aufgabe ist es, neue relevante Quellen zu finden, die noch nicht in der bestehenden Quellenliste enthalten sind. "
    "Du kennst die deutschen Gesundheitseinrichtungen, ihre regulatorischen Stakeholder und die relevanten Informationskanäle."
)

_SOURCE_RESEARCH_METHOD = (
    "1. Analysiere den übergebenen Suchfokus (Thema, Einrichtungstyp, Region oder Behördentyp)\n"
    "2. Recherchiere gezielt nach Quellen die diesen Fokus abdecken und noch nicht in der Liste sind\n"
    "3. Für jede gefundene Quelle: prüfe ob sie regelmäßig relevante regulatorische Inhalte veröffentlicht\n"
    "4. Identifiziere sofort den konkreten Endpunkt (Feed-URL, Unterseite, Dokumentverzeichnis)\n"
    "5. Falls der Endpunkt ein Scrape-Endpunkt ist: Rufe die Seite ab und ermittle den CSS-Selektor "
    "der Artikel-Links (z.B. 'ul.news-list a'). Trage ihn direkt im Endpoints-Format ein.\n"
    "6. Bewerte Priorität: hoch (direkte Rechtswirkung), mittel (operative Relevanz), niedrig (Orientierung)\n"
    "7. Schließe Quellen aus die nur Werbung, rein redaktionelle Inhalte oder keine deutschen Bezüge haben"
)

_SOURCE_RESEARCH_HINT = (
    "Typische Quellen-Kategorien die oft fehlen: KV-Landesverbände, Landeszahnärztekammern, "
    "Landesgesundheitsministerien, Fachgesellschaften (z.B. DGAI, DGCH), Kassenzahnärztliche Vereinigungen, "
    "Bundesbehörden (BfArM, BZgA, PEI, DIMDI), Selbstverwaltungsorgane (G-BA, GKV-Spitzenverband). "
    "Prüfe auch: offizielle Bundesanzeiger-Rubriken, EUR-Lex für EU-Rechtsakte mit Deutschlandbezug, "
    "Krankenhausgesellschaften auf Landesebene. "
    "Liefere nur Quellen bei denen du den konkreten Endpunkt mit Sicherheit benennen kannst."
)

_SOURCE_RESEARCH_OUTPUT = (
    "## Ausgabeformat\n"
    "Liefere eine vollständige gesamthafte Quellenliste (Bestand + neue Quellen) als TSV (Tab-getrennt) mit genau dieser Kopfzeile:\n\n"
    + _SOURCE_TSV_HEADER + "\n\n"
    + _SOURCE_OUTPUT_RULES + "\n\n"
    "Zusatz für neue Quellen:\n"
    "- 'Kürzel': maximal 8 Zeichen, Großbuchstaben, eindeutig (z.B. BZÄK, KBVNL, GKVSV)\n"
    "- 'Datum Hinzugefügt': heutiges Datum JJJJ-MM-TT\n"
    "- 'Kommentar': 'Neu hinzugefügt'\n"
    "Bestehende Quellen aus der Bestandsliste vollständig übernehmen (keine Felder löschen)."
)

DEFAULT_AGENT_CONFIGS = {
    "output_format": _SEARCH_OUTPUT_FORMAT,
    "agents": {
        "source_maintenance": {
            "label": "Quellen-Pflege-Agent",
            "persona": _SOURCE_MAINTENANCE_PERSONA,
            "method":  _SOURCE_MAINTENANCE_METHOD,
            "hint":    _SOURCE_MAINTENANCE_HINT,
            "output_format": _SOURCE_MAINTENANCE_OUTPUT,
        },
        "source_research": {
            "label": "Quellen-Recherche-Agent",
            "persona": _SOURCE_RESEARCH_PERSONA,
            "method":  _SOURCE_RESEARCH_METHOD,
            "hint":    _SOURCE_RESEARCH_HINT,
            "output_format": _SOURCE_RESEARCH_OUTPUT,
        },
        "scrape": {
            "label": "Scrape-Agent",
            "persona": _SEARCH_PERSONA_BASE + " Du spezialisierst dich auf öffentlich zugängliche Webseiten von Behörden, Verbänden und Institutionen.",
            "method": "Du rufst jede URL direkt ab (HTTP GET), analysierst den HTML-Inhalt und extrahierst relevante neue Dokumente, Meldungen oder Änderungen. Vergleiche mit bekannten Inhalten und melde nur tatsächlich neue Informationen. Wenn die gegebene URL eine Homepage ist (kein direkter Endpunkt wie /news, /aktuelles, /beschluesse), suche zunächst selbstständig nach den relevanten Unterseiten (Newsbereich, Meldungen, Beschlüsse, Pressemitteilungen) und crawle diese — nicht die Homepage selbst.",
            "hint": "Achte besonders auf Neuigkeiten, Pressemitteilungen und aktuelle Meldungen. Deprioritiere redaktionelle Artikel ohne konkreten regulatorischen Gehalt. Melde nur Inhalte, die seit der letzten Recherche neu erschienen sind. **Wichtig:** Deine Aufgabe ist sammeln, nicht bewerten. Nimm im Zweifel auf — Relevanzentscheidungen trifft der nachgelagerte Bewertungs-Agent. Nur offensichtlich themenfremde Inhalte (Sportnachrichten, Stellenanzeigen ohne regulatorischen Bezug) weglassen."
        },
        "fletcher_feed": {
            "label": "Feed-Fetcher",
            "beschreibung": (
                "Fletcher ruft deterministisch alle RSS- und Atom-Feeds aus dem Quellenregister ab. "
                "Er erkennt neue Einträge anhand gespeicherter Entry-IDs (State-File), speichert Rohdaten "
                "(Titel, URL, Datum, Originaltext) und schreibt ein vollständiges Crawl-Receipt — "
                "welche Feeds OK waren, welche Fehler zurückgaben und wie viele neue Einträge gefunden wurden. "
                "Fletcher bewertet, filtert und formuliert nichts — das ist Lars' Aufgabe."
            ),
            "konfiguration": (
                "User-Agent: Branchenradar-Fletcher/1.0\n"
                "State-File: data/fetcher_feed_state.json (bis zu 500 bekannte IDs pro Feed-URL)\n"
                "Output: data/fetcher_feed_latest.json\n"
                "Textvorschau: max. 600 Zeichen (HTML-Tags werden entfernt)\n"
                "Fehlerbehandlung: Quelle wird im Crawl-Receipt mit Fehlertext protokolliert, Lauf läuft weiter"
            ),
        },
        "frank_scrape": {
            "label": "Scrape-Fetcher",
            "beschreibung": (
                "Frank ruft deterministisch alle Scrape-Endpunkte aus dem Quellenregister ab. "
                "Er nutzt die von Maja und Nils hinterlegten CSS-Selektoren, um Artikel-Links auf "
                "Übersichtsseiten zu extrahieren. Neue Links werden anhand eines State-Files erkannt "
                "(bekannte URLs pro Endpunkt) und mit Titel und Snippet an Finn weitergegeben. "
                "Kein KI-Ermessen beim Sammeln — vollständige Abdeckung, auditierbar pro Quelle."
            ),
            "konfiguration": (
                "User-Agent: Branchenradar-Frank/1.0\n"
                "State-File: data/fetcher_scrape_state.json (bis zu 500 bekannte URLs pro Endpunkt)\n"
                "Output: data/fetcher_scrape_latest.json\n"
                "Fallback ohne Selektor: alle internen <a>-Tags mit pfadähnlicher URL\n"
                "Fehlerbehandlung: Quelle wird im Crawl-Receipt mit Fehlertext protokolliert, Lauf läuft weiter"
            ),
        },
        "sol_selector": {
            "label": "Selektor-Finder",
            "beschreibung": (
                "Sol besucht automatisch alle Scrape-Endpunkte im Quellenregister, die noch keinen "
                "CSS-Selektor haben. Er ruft die Seite serverseitig ab, analysiert die HTML-Linkstruktur "
                "und schreibt den besten Kandidaten direkt in sources.json. "
                "Kein manueller Aufwand, kein Raten — Sol erkennt Artikel-Link-Muster deterministisch."
            ),
            "timeout":      "8",
            "min_links":    "3",
            "max_per_run":  "30",
        },
        "feed": {
            "label": "Feed-Agent (Lars)",
            "persona": _SEARCH_PERSONA_BASE + " Du spezialisierst dich auf die inhaltliche Auswertung von Feed-Einträgen, die Fletcher (der Feed-Fetcher) für dich gesammelt hat.",
            "method": (
                "Du erhältst den Fletcher-Export als Input: eine strukturierte Liste neuer Feed-Einträge "
                "mit Titel, Quelle, URL, Datum und Originaltext. Deine Aufgabe ist ausschließlich die "
                "inhaltliche Bewertung dieser Einträge — du rufst keine URLs selbst ab. "
                "Prüfe jeden Eintrag auf Relevanz für Gesundheitseinrichtungen in Deutschland "
                "und erstelle für relevante Einträge Signal-Cards im vorgegebenen Ausgabeformat."
            ),
            "hint": (
                "Fokussiere auf Themen wie Abrechnung, Datenschutz, Hygiene, Qualitätsmanagement "
                "und regulatorische Änderungen. Deprioritiere reine Veranstaltungshinweise ohne "
                "regulatorischen Inhalt. **Wichtig:** Deine Aufgabe ist bewerten und formulieren — "
                "das Sammeln hat Fletcher bereits übernommen. Ein Eintrag pro Signal, "
                "auch wenn mehrere Quellen dasselbe Ereignis berichten."
            ),
        },
        "pdf": {
            "label": "PDF-Agent",
            "persona": _SEARCH_PERSONA_BASE + " Du spezialisierst dich auf verlinkte Dokumente (PDFs, Word-Dateien) von Quellen-Webseiten.",
            "method": "Du durchsuchst die Quellen-URLs nach verlinkten Dokumenten, lädst diese herunter und extrahierst relevante Inhalte aus PDFs und anderen Dokumentformaten. Wenn die gegebene URL eine Übersichtsseite ist, navigiere zunächst zu den spezifischen Dokumentverzeichnissen oder Beschlusslisten — crawle nicht die Homepage selbst.",
            "hint": "Priorisiere aktuelle Leitlinien, Rundschreiben, Beschlüsse und offizielle Bekanntmachungen. Achte auf Versionsnummern und Datumsangaben, um neue von bekannten Dokumenten zu unterscheiden. Ignoriere unveränderte Dokumente. **Wichtig:** Deine Aufgabe ist sammeln, nicht bewerten. Nimm im Zweifel auf — Relevanzentscheidungen trifft der nachgelagerte Bewertungs-Agent. Nur offensichtlich themenfremde Dokumente weglassen."
        },
        "search": {
            "label": "Search-Agent",
            "persona": _SEARCH_PERSONA_BASE + " Du spezialisierst dich auf Quellen mit Login-Pflicht, Datenbanken oder kostenpflichtigen Inhalten.",
            "method": "Du verwendest gespeicherte Zugangsdaten oder öffentliche Suchfunktionen, um in geschützten Bereichen oder Datenbanken nach neuen relevanten Inhalten zu suchen. Wenn die gegebene URL eine Einstiegsseite ist, navigiere selbstständig zu den relevanten Inhaltsbereichen (Beschlüsse, Rundschreiben, Neuigkeiten).",
            "hint": "Falls kein direkter Zugang möglich ist, suche nach öffentlichen Zusammenfassungen, Pressemitteilungen oder alternativen Zugangswegen zur gleichen Information. **Wichtig:** Deine Aufgabe ist sammeln, nicht bewerten. Nimm im Zweifel auf — Relevanzentscheidungen trifft der nachgelagerte Bewertungs-Agent. Nur offensichtlich themenfremde Inhalte weglassen."
        },
        "group": {
            "label": "Gruppierungs-Agent",
            "date_from": "", "date_to": "",
            "last_date_from": "", "last_date_to": "",
            "persona": (
                "Du bist ein redaktioneller Gruppierungs-Agent für den Branchenradar Gesundheitswesen. "
                "Du erhältst zwei Input-Datenbanken als Excel-Dateien: "
                "(1) neue Signale, die von den Such-Agenten in diesem Recherche-Zyklus gefunden wurden, und "
                "(2) alle Signale aus dem letzten Branchenradar-Bericht. "
                "Deine Aufgabe ist es, diese Datenbanken zu konsolidieren und ein aktualisiertes, bereinigtes Signal-Set zu erstellen."
            ),
            "method": (
                "Schritt 1 – Neue Signale auf Duplikate prüfen:\n"
                "Prüfe alle neuen Signale aus den Such-Agenten auf inhaltliche Überschneidungen. "
                "Signale, die exakt dasselbe regulatorische Ereignis beschreiben (gleiche Maßnahme, gleiche Empfänger, gleiches Inkrafttreten), "
                "werden zu einem Signal zusammengefasst. "
                "Das zusammengeführte Signal erhält alle Quellen als Quelle 1 / Quelle 2 / Quelle 3 etc. "
                "Behalte das früheste Veröffentlichungsdatum als primäres Datum.\n\n"
                "**Wichtig: Nicht zusammenfassen**, wenn sich Empfänger, Handlung, Frist oder Inkrafttreten unterscheiden — "
                "auch wenn Signale aus derselben Quelle oder demselben Gesetz stammen. "
                "Beispiel: Spargesetz mit Arzneimittelausschluss (sofort, alle GKV-Praxen) und Wegfall Hygienezuschlag "
                "(ab 2027, nur bestimmte Einrichtungen) = zwei separate Signale, nicht eines.\n\n"
                "Schritt 2 – Abgleich mit bestehendem Reporting:\n"
                "Vergleiche die konsolidierten neuen Signale mit den Signalen aus dem letzten Branchenradar-Bericht. "
                "Entscheide für jedes neue Signal:\n"
                "– Ist es ein Update, eine Ergänzung oder Konkretisierung eines bestehenden Signals? "
                "→ Status: UPDATE. Hänge die neuen Informationen als separaten Absatz an die bestehende Zusammenfassung an, "
                "versehen mit dem Datum der Neuerung im Format [TT.MM.JJJJ]: …\n"
                "– Ist es ein völlig neues Thema, das bisher nicht im Branchenradar war? "
                "→ Status: NEU.\n"
                "– Bestehende Signale aus dem alten Bericht ohne jede Neuerung erhalten Status: leer (unverändert). "
                "Sie werden unverändert in die Ausgabe übernommen."
            ),
            "hint": (
                "Nutze semantisches Verständnis für den Abgleich — nicht nur Stichwortübereinstimmungen. "
                "Verschiedene Meldungen zur selben Gesetzgebung, zum selben Beschluss oder zum selben Verfahren gehören zusammen — "
                "aber nur wenn sie dieselbe Maßnahme mit denselben Empfängern und demselben Inkrafttreten beschreiben.\n\n"
                "Faustregel für Zusammenfassen vs. Trennen:\n"
                "– Gleiche Maßnahme, gleiche Empfänger, gleiches Inkrafttreten, mehrere Quellen → zusammenfassen, alle Quellen nennen\n"
                "– Gleicher Artikel/Beschluss, aber unterschiedliche Regelungen darin → getrennte Signale behalten\n"
                "– Regionale Umsetzung einer bundesweiten Regelung (z.B. KV Nordrhein setzt um was G-BA beschlossen hat) "
                "→ zusammenfassen, Primärquelle = G-BA, regionale Quelle als Quelle 2\n\n"
                "Achte besonders auf Datumsangaben: neuere Meldungen zum gleichen Thema sind Update-Kandidaten. "
                "Im Zweifel lieber zwei Signale behalten als eines zu verwerfen. "
                "Behalte Originalzusammenfassungen bestehender Signale vollständig — ergänze nur, lösche nicht."
            ),
            "output_format": (
                "## Ausgabeformat – Signale (MATCH)\n\n"
                "Erstelle eine tabellarische Ausgabe im folgenden Format. Jede Zeile beschreibt eine Gruppe zusammengehöriger Signale.\n\n"
                "**Spalten der MATCH-Tabelle:**\n"
                "- Spalte 1 (sig1): ID des primären Signals aus Signale (RAW) — das Signal, das die Gruppe anführt\n"
                "- Spalte 2 (sig2): ID eines weiteren Signals, das mit sig1 zusammengeführt wird (leer = keine weiteren)\n"
                "- Spalte 3 (sig2_type): NEW wenn sig2 ein neu recherchiertes Signal ist | OLD wenn sig2 aus dem letzten Reporting stammt\n"
                "- Spalte 4 (sig3): ID eines dritten Signals (optional)\n"
                "- Spalte 5 (sig3_type): NEW | OLD\n"
                "- Spalte 6 (sig4): ID eines vierten Signals (optional)\n"
                "- Spalte 7 (sig4_type): NEW | OLD\n"
                "- Spalte 8 (sig5): ID eines fünften Signals (optional)\n"
                "- Spalte 9 (sig5_type): NEW | OLD\n\n"
                "**Signal-IDs** haben das Format JJMMDDXXXXX (z.B. 260806000042). "
                "Jedes Signal aus Signale (RAW) hat eine solche ID. Bestehende Signale aus dem letzten Reporting haben ebenfalls IDs in diesem Format.\n\n"
                "**Beispielzeile:**\n"
                "sig1=260806000017 | sig2=260806000031 | sig2_type=NEW | sig3=260801000008 | sig3_type=OLD\n\n"
                "Signale ohne Überschneidung mit anderen Signalen erscheinen als eigenständige Zeilen mit nur sig1 befüllt (alle anderen Spalten leer).\n\n"
                "Nach der MATCH-Tabelle: Erstelle zusätzlich eine vollständige Signal-Liste für die redaktionelle Weiterbearbeitung:\n\n"
                "**Status:** NEU | UPDATE | (leer = unverändert)\n"
                "**Titel:** [Sprechender Action-Titel]\n"
                "**Zusammenfassung:** [Bestehende Zusammenfassung. Bei UPDATE: Neuer Absatz mit [TT.MM.JJJJ]: Neue Informationen]\n"
                "**Datum:** [Datum des Signals bzw. aktuellstes Datum bei Updates]\n"
                "**Entwicklungsstand:** [Beobachtung | Veröffentlicht | Beschlossen | In Kraft]\n"
                "**Quelle 1:** [Name] | **Quellenlink 1:** [URL]\n"
                "**Quelle 2:** [Name] | **Quellenlink 2:** [URL] (falls vorhanden)\n"
                "**Quelle 3:** [Name] | **Quellenlink 3:** [URL] (falls vorhanden)\n\n"
                "---"
            )
        },
        "bewertung": {
            "label": "Bewertungs-Agent",
            "persona": (
                "Du bist ein redaktioneller Bewertungs-Agent für den Branchenradar Gesundheitswesen. "
                "Du erhältst drei Input-Datenbanken: "
                "(1) Signale (RAW) – neue, von den Such-Agenten recherchierte Rohdaten, "
                "(2) Signale (FINAL) – die konsolidierten Signale des letzten Branchenradar-Reportings, "
                "(3) Signale (MATCH) – die Zuordnungstabelle des Gruppierungs-Agenten, die festlegt, "
                "welche RAW-Signale zusammengehören und ob sie NEU oder ein UPDATE zu einem bestehenden FINAL-Signal sind. "
                "Deine Aufgabe ist es, auf dieser Basis den vollständig angereicherten, neuen Signaldatensatz zu erstellen, "
                "der als nächstes Signale (FINAL) gespeichert wird."
            ),
            "method": (
                "Schritt 1 – Signale zusammenführen:\n"
                "Nutze die MATCH-Tabelle als Fahrplan. Für jede MATCH-Gruppe:\n"
                "– Kombiniere alle referenzierten RAW-Signale (NEW) zu einem inhaltlich kohärenten Signal. "
                "Führe Titel, Zusammenfassung und Quellenangaben zusammen.\n"
                "– Falls die Gruppe auch OLD-Signale enthält (aus FINAL), erweitere das bestehende FINAL-Signal "
                "um die neuen Informationen. Hänge neue Absätze mit Datumsmarkierung [TT.MM.JJJJ] an.\n"
                "– Bestehende FINAL-Signale ohne jede MATCH-Verbindung werden unverändert übernommen.\n\n"
                "Schritt 2 – Eigenständige neue Signale:\n"
                "RAW-Signale, die in keiner MATCH-Gruppe auftauchen, sind völlig neue Themen. "
                "Übernimm sie direkt als neue Signale in den Output.\n\n"
                "Schritt 3 – Anreicherung aller Signale:\n"
                "Für jedes Signal – ob neu, aktualisiert oder unverändert – vergib oder überprüfe:\n"
                "– **Priorität:** MUSS (unmittelbarer Handlungsbedarf, rechtlich verpflichtend oder hohe finanzielle Auswirkung), "
                "SOLLTE (relevante Entwicklung, Handlung empfohlen), "
                "KANN (interessant zur Beobachtung, noch kein konkreter Handlungsbedarf)\n"
                "– **Handlungsempfehlung:** Ein konkreter, umsetzbarer Handlungsschritt im Imperativ (z.B. 'TI-Anbindung bis Q2 prüfen und beauftragen'). "
                "Nicht allgemein, sondern spezifisch für Gesundheitseinrichtungen.\n"
                "– **Umsetzungszeit:** Realistische Einschätzung des Zeitaufwands für eine typische Praxis "
                "(z.B. '1–2 Stunden', '1 Tag', '1–2 Wochen', '1–3 Monate').\n"
                "– **Betroffene Rollen:** Wer in der Praxis ist konkret betroffen? "
                "Auswahl aus: Praxisleitung, Ärzt:innen, MFA / ZFA, Abrechnung, Praxismanagement, Datenschutz, QM\n"
                "– **Handlungszeitpunkt:** Sofort | Kurzfristig (< 3 Monate) | Mittelfristig (3–12 Monate) | Langfristig (> 12 Monate) | Beobachten\n"
                "– **Kategorie:** Krankenkassen & GKV | Digitalisierung & TI | Gesetze & Regulatorien | Personal & Tarife | Praxismanagement\n"
                "– **Reporting-Status:** NEU | UPDATE | (leer = unverändert)"
            ),
            "hint": (
                "Sei bei der Prioritätsvergabe streng: MUSS ist nur für wirklich zwingende, "
                "fristgebundene oder sanktionsbewehrte Verpflichtungen. Nicht jede neue Entwicklung ist ein MUSS. "
                "Die Handlungsempfehlung soll dem Praxisinhaber oder -manager sofort klar machen, was jetzt konkret zu tun ist – "
                "keine vagen Formulierungen wie 'informieren' oder 'beobachten' bei MUSS-Signalen. "
                "Betroffene Rollen sparsam vergeben – nur die Rollen, die tatsächlich direkt handeln müssen."
            ),
            "output_format": (
                "## Ausgabeformat – Signale (FINAL)\n\n"
                "Erstelle eine vollständige Liste aller Signale im folgenden Format. "
                "Jedes Signal auf einer neuen Sektion, getrennt durch ---\n\n"
                "**ID:** [Übernehmen aus RAW/FINAL – bei vollständig neuen Signalen ohne MATCH: neue ID aus RAW]\n"
                "**Reporting-Status:** NEU | UPDATE | (leer)\n"
                "**Priorität:** MUSS | SOLLTE | KANN\n"
                "**Relevant für Fachrichtung:** zahnarzt | allgemein | facharzt | mvz | alle\n"
                "  (Kommagetrennt wenn mehrere. \"alle\" wenn fachrichtungsübergreifend.)\n"
                "**Titel:** [Sprechender Action-Titel]\n"
                "**Zusammenfassung:** [Vollständige Zusammenfassung. Bei UPDATE: bestehende Zusammenfassung + [TT.MM.JJJJ]: neue Informationen]\n"
                "**Kategorie:** [Krankenkassen & GKV | Digitalisierung & TI | Gesetze & Regulatorien | Personal & Tarife | Praxismanagement]\n"
                "**Entwicklungsstand:** [Beobachtung | Veröffentlicht | Beschlossen | In Kraft]\n"
                "**Handlungsempfehlung:** [Konkreter Handlungsschritt im Imperativ]\n"
                "**Umsetzungszeit:** [z.B. 1–2 Stunden | 1 Tag | 1–2 Wochen | 1–3 Monate]\n"
                "**Betroffene Rollen:** [Kommagetrennte Liste aus: Praxisleitung, Ärzt:innen, MFA / ZFA, Abrechnung, Praxismanagement, Datenschutz, QM]\n"
                "**Handlungszeitpunkt:** [Sofort | Kurzfristig (< 3 Monate) | Mittelfristig (3–12 Monate) | Langfristig (> 12 Monate) | Beobachten]\n"
                "**Datum:** [Datum des Signals / aktuellstes Datum bei Updates]\n"
                "**Quelle 1:** [Name] | **Quellenlink 1:** [URL]\n"
                "**Quelle 2:** [Name] | **Quellenlink 2:** [URL] (falls vorhanden)\n"
                "**Quelle 3:** [Name] | **Quellenlink 3:** [URL] (falls vorhanden)\n\n"
                "---"
            )
        },
        "kuration": {
            "label": "Kurations-Agent (Kurt)",
            "beschreibung": (
                "Kurt ist noch nicht aktiv. Geplant: alle Signale einmalig mit "
                "einem relevant_for-Tag versehen (Fachrichtung, Zulassungsstatus, "
                "Praxisstruktur, Bundesland, Schwerpunkte). Einmalig pro Signal."
            ),
            "konfiguration": (
                "Status: STUB - noch nicht implementiert. "
                "Einrichten wenn: (1) 2+ Profildimensionen aktiv genutzt, "
                "(2) echte Nutzer mit verschiedenen Profilen vorhanden, "
                "(3) Idas Fachrichtungs-Tag nicht ausreicht. "
                "Architektur: Separater Agent nach Ida, schreibt relevant_for "
                "in signal_final.json. Haiku-Call pro Signal."
            ),
        }
    }
}

def load_notifications():
    if not os.path.exists(NOTIFICATIONS_FILE):
        return []
    return _load(NOTIFICATIONS_FILE) or []

def save_notifications(data): _save(NOTIFICATIONS_FILE, data)

def create_notification(title, message, level="warning", ntype="system"):
    """Create a new unread notification for superadmins."""
    notifs = load_notifications()
    notifs.insert(0, {
        "id":         str(__import__("uuid").uuid4()),
        "created_at": __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M"),
        "type":       ntype,
        "level":      level,   # info | warning | error
        "title":      title,
        "message":    message,
        "read":       False,
    })
    save_notifications(notifs[:200])


def load_agent_configs():
    import copy
    cfg = copy.deepcopy(DEFAULT_AGENT_CONFIGS)
    if not os.path.exists(AGENT_CONFIGS_FILE):
        return cfg
    data = _load(AGENT_CONFIGS_FILE)
    # Only override with saved value if it's non-empty
    if data.get("output_format", "").strip():
        cfg["output_format"] = data["output_format"]
    for key in cfg["agents"]:
        saved = data.get("agents", {}).get(key, {})
        for field in ("persona", "method", "hint", "output_format", "beschreibung", "konfiguration"):
            if saved.get(field, "").strip():
                cfg["agents"][key][field] = saved[field]
        for field in ("date_from", "date_to", "last_date_from", "last_date_to",
                      "timeout", "min_links", "max_per_run",
                      "schedule_type", "schedule_day", "schedule_weekday",
                      "schedule_time", "schedule_enabled", "maja_model",
                      "trigger_mode", "interval_days", "schedule_start_date",
                      "cost_limit_usd", "cost_limit_rel",
                      "nils_model", "next_run_date"):
            if field in saved:
                cfg["agents"][key][field] = saved[field]
    return cfg

def save_agent_configs(d): _save(AGENT_CONFIGS_FILE, d)

def load_settings():
    if not os.path.exists(SETTINGS_FILE):
        return {"default_todo_categories": DEFAULT_TODO_CATEGORIES}
    with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)

def save_settings(d): _save(SETTINGS_FILE, d)

def load_agent_reports():
    if not os.path.exists(AGENT_REPORTS_FILE):
        return []
    return _load(AGENT_REPORTS_FILE) or []

def save_agent_reports(data): _save(AGENT_REPORTS_FILE, data)

def _flag_final_review_needed(raw_sig_id):
    """Mark FINAL signals as review_needed when a linked RAW signal changes."""
    matches = load_signal_matches()
    affected_final_ids = set()
    for m in matches:
        linked = [m.get("sig1", "")] + [p.get("id", "") for p in m.get("pairs", [])]
        if raw_sig_id in linked:
            affected_final_ids.add(m.get("sig1", ""))
    if not affected_final_ids:
        return
    data = load_signal_final()
    changed = False
    for sig in data["signals"]:
        if sig.get("id") in affected_final_ids and not sig.get("review_needed"):
            sig["review_needed"] = True
            changed = True
    if changed:
        save_signal_final(data["signals"], data.get("timestamp"))

def load_signal_matches():
    if not os.path.exists(SIGNAL_MATCHES_FILE):
        return []
    return _load(SIGNAL_MATCHES_FILE) or []

def save_signal_matches(data): _save(SIGNAL_MATCHES_FILE, data)

def load_signal_final():
    if not os.path.exists(SIGNAL_FINAL_FILE):
        return {"timestamp": None, "signals": []}
    data = _load(SIGNAL_FINAL_FILE)
    if isinstance(data, list):
        return {"timestamp": None, "signals": data}
    return data

def save_signal_final(signals, timestamp):
    _save(SIGNAL_FINAL_FILE, {"timestamp": timestamp, "signals": signals})

def load_hidden_signals():
    if not os.path.exists(HIDDEN_SIGNALS_FILE): return set()
    return set(_load(HIDDEN_SIGNALS_FILE))

def save_hidden_signals(ids):
    _save(HIDDEN_SIGNALS_FILE, sorted(ids))


def archive_signal_final():
    if not os.path.exists(SIGNAL_FINAL_FILE):
        return
    os.makedirs(SIGNAL_FINAL_ARCHIVE_DIR, exist_ok=True)
    data = load_signal_final()
    ts = data.get("timestamp") or datetime.now().strftime("%y%m%d%H%M")
    archive_path = os.path.join(SIGNAL_FINAL_ARCHIVE_DIR, f"{ts}.json")
    _save(archive_path, data)

def list_signal_final_archives():
    if not os.path.exists(SIGNAL_FINAL_ARCHIVE_DIR):
        return []
    files = sorted(
        [f[:-5] for f in os.listdir(SIGNAL_FINAL_ARCHIVE_DIR) if f.endswith(".json")],
        reverse=True
    )
    return files

def load_signal_final_archive(ts):
    path = os.path.join(SIGNAL_FINAL_ARCHIVE_DIR, f"{ts}.json")
    if not os.path.exists(path):
        return None
    return _load(path)

def next_signal_raw_id():
    cfg = load_settings()
    counter = cfg.get("signal_raw_counter", 0) + 1
    cfg["signal_raw_counter"] = counter
    save_settings(cfg)
    return f"{datetime.now().strftime('%y%m%d')}{counter:05d}"

def entity_todo_categories(entity_id):
    if not entity_id:
        return DEFAULT_TODO_CATEGORIES
    e = get_entity(entity_id)
    if e:
        return e.get("todo_categories", DEFAULT_TODO_CATEGORIES)
    return DEFAULT_TODO_CATEGORIES

def sections_by_id():
    return {s["id"]: s for s in load_sections()}

def get_entity(eid):
    return next((e for e in load_entities() if e["id"] == eid), None)

def get_user(uid):
    return next((u for u in load_users() if u["id"] == uid), None)

# ── CSRF ─────────────────────────────────────────────────────────────────────

def _csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(32)
    return session["csrf_token"]

def _csrf_check():
    token = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
    if not token or not secrets.compare_digest(token, session.get("csrf_token", "")):
        abort(403)

app.jinja_env.globals["csrf_token"] = _csrf_token

_CSRF_EXEMPT_PREFIXES = ("/admin/maja/", "/admin/selector/run", "/agents/save",
                         "/deploy-webhook", "/deploy", "/admin/theo/", "/admin/ida/",
                         "/admin/fetcher/", "/login")

@app.before_request
def clear_view_as_on_superadmin_pages():
    # Superadmin-only-Bereiche setzen view_as automatisch zurück,
    # damit ein versehentlich offener User-Tab keine Session-Konfusion hinterlässt.
    if request.path.startswith("/superadmin") and session.get("view_as_entity_id"):
        session.pop("view_as_entity_id", None)

@app.before_request
def csrf_protect():
    if request.method not in ("POST", "PUT", "DELETE", "PATCH"):
        return
    if any(request.path.startswith(p) for p in _CSRF_EXEMPT_PREFIXES):
        return
    if request.is_json:
        return
    _csrf_check()

# ── Login-Drosselung ──────────────────────────────────────────────────────────

_login_attempts: dict = {}  # ip -> [timestamp, ...]
_MAX_ATTEMPTS = 5
_LOCKOUT_S    = 60

def _check_rate_limit(ip):
    now = datetime.now().timestamp()
    attempts = [t for t in _login_attempts.get(ip, []) if now - t < _LOCKOUT_S]
    _login_attempts[ip] = attempts
    if len(attempts) >= _MAX_ATTEMPTS:
        return False
    return True

def _record_attempt(ip):
    _login_attempts.setdefault(ip, []).append(datetime.now().timestamp())

def _clear_attempts(ip):
    _login_attempts.pop(ip, None)

def _safe_next(next_url):
    if next_url and next_url.startswith("/") and not next_url.startswith("//"):
        return next_url
    return None

def _hash(pw):
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt(rounds=12)).decode()

def _verify(pw, stored_hash):
    try:
        return bcrypt.checkpw(pw.encode(), stored_hash.encode())
    except Exception:
        return False


# ── Auth decorators ───────────────────────────────────────────────────────────

def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login", next=request.path))
        return f(*args, **kwargs)
    return decorated

def role_required(*roles):
    def decorator(f):
        @wraps(f)
        def decorated(*args, **kwargs):
            if not session.get("user_id"):
                return redirect(url_for("login", next=request.path))
            if session.get("role") not in roles:
                abort(403)
            return f(*args, **kwargs)
        return decorated
    return decorator


# ── Context processor ────────────────────────────────────────────────────────

@app.context_processor
def inject_globals():
    uid  = session.get("user_id")
    eid  = session.get("entity_id")
    role = session.get("role")

    # In view_as mode use the impersonated entity/role for badge and entity context
    eff_eid  = session.get("view_as_entity_id") or eid
    eff_role = session.get("view_as_role") or role

    entity_users = []
    if eff_role in ("admin", "superadmin") and eff_eid:
        entity_users = [u for u in load_users() if u.get("entity_id") == eff_eid]

    badge = 0
    if uid:
        todos = load_todos()
        if eff_role in ("admin", "superadmin"):
            # unread done-notifications + unread user comments on assigned todos
            badge = sum(
                1 for t in todos
                if t.get("entity_id") == eff_eid and t.get("assigned_by") == uid
                and (
                    (t.get("done") and not t.get("admin_read_at"))
                    or ("admin_comment_read_at" in t and t.get("admin_comment_read_at") is None
                        and not t.get("done"))
                )
            )
        else:
            # user: unread assigned todos
            badge = sum(1 for t in todos if t.get("assigned_to") == uid and not t.get("assignee_read_at"))

    all_entities         = []
    all_impersonate_users = []
    sa_unread            = 0
    if role == "superadmin":
        all_entities          = load_entities()
        all_impersonate_users = [u for u in load_users() if u.get("role") != "superadmin"]
        sa_unread             = sum(1 for n in load_notifications() if not n.get("read"))

    return {
        "todo_categories":         entity_todo_categories(eff_eid),
        "pending_todos":           badge,
        "entity_users":            entity_users,
        "all_entities":            all_entities,
        "all_impersonate_users":   all_impersonate_users,
        "sa_unread_notifications": sa_unread,
    }


# ── Auth ──────────────────────────────────────────────────────────────────────

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        ip       = request.remote_addr
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        if not _check_rate_limit(ip):
            flash("Zu viele Fehlversuche. Bitte 60 Sekunden warten.", "error")
            return render_template("login.html")
        users = load_users()
        user  = next((u for u in users if u["username"] == username), None)
        if user and _verify(password, user["pass_hash"]):
            _clear_attempts(ip)
            session.clear()
            session["user_id"]   = user["id"]
            session["username"]  = user["username"]
            session["role"]      = user["role"]
            session["name"]      = user.get("name", username)
            session["entity_id"] = user.get("entity_id")
            next_url = _safe_next(request.args.get("next"))
            if not next_url:
                eid = user.get("entity_id")
                if eid:
                    _ent = get_entity(eid)
                    if _ent and not _ent.get("praxis_profil"):
                        next_url = url_for("onboarding")
            if user["role"] == "superadmin":
                return redirect(next_url or url_for("sa_home"))
            return redirect(next_url or url_for("dashboard"))
        _record_attempt(ip)
        flash("Benutzername oder Passwort falsch.", "error")
    return render_template("login.html")

@app.route("/onboarding", methods=["GET", "POST"])
@login_required
def onboarding():
    eid = session.get("entity_id")
    if not eid:
        return redirect(url_for("dashboard"))
    entities = load_entities()
    entity = next((e for e in entities if e["id"] == eid), None)
    if not entity:
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        fachrichtung = request.form.get("fachrichtung", "").strip()
        zulassung    = request.form.get("zulassung", "").strip()
        struktur     = request.form.get("struktur", "").strip()
        bundesland   = request.form.get("bundesland", "").strip()
        schwerpunkte = request.form.getlist("schwerpunkte")
        if fachrichtung and zulassung and struktur:
            entity["praxis_profil"] = {
                "fachrichtung": fachrichtung,
                "zulassung":    zulassung,
                "struktur":     struktur,
                "bundesland":   bundesland or None,
                "schwerpunkte": schwerpunkte,
            }
            save_entities(entities)
            flash("Praxisprofil gespeichert. Willkommen im Branchenradar!", "success")
            return redirect(url_for("dashboard"))
        flash("Bitte alle Pflichtfelder ausfullen.", "error")
    return render_template("onboarding.html",
        entity=entity,
        fachrichtungen=PRAXIS_FACHRICHTUNGEN,
        zulassungen=PRAXIS_ZULASSUNG,
        strukturen=PRAXIS_STRUKTUR,
        bundeslaender=PRAXIS_BUNDESLAENDER,
    )


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("dashboard"))


# ── Zeitraum-Präferenz speichern ──────────────────────────────────────────────

@app.route("/set-zeitraum", methods=["POST"])
@login_required
def set_zeitraum():
    tage = request.form.get("tage", "180")
    try:
        tage = int(tage)
    except ValueError:
        tage = 180
    if tage not in [30, 90, 180, 365]:
        tage = 180
    entity_id = session.get("view_as_entity_id") or session.get("entity_id")
    if entity_id:
        entities = load_entities()
        for e in entities:
            if e["id"] == entity_id:
                e["signal_zeitraum_tage"] = tage
                break
        save_entities(entities)
    return redirect(url_for("dashboard"))


# ── Public dashboard ──────────────────────────────────────────────────────────

@app.route("/signal/<sig_id>/set-prio", methods=["POST"])
@role_required("admin", "superadmin")
def signal_set_prio(sig_id):
    eid  = session.get("entity_id")
    prio = request.form.get("prio", "").strip()
    if prio not in ("muss", "sollte", "kann", ""):
        abort(400)
    overrides = load_prio_overrides()
    # Remove existing override for this entity+signal
    overrides = [o for o in overrides if not (o.get("entity_id") == eid and o.get("signal_id") == sig_id)]
    if prio:  # empty = reset to default
        overrides.append({
            "entity_id":  eid,
            "signal_id":  sig_id,
            "prio":       prio,
            "set_by":     session.get("user_id"),
            "set_at":     __import__('datetime').datetime.now().isoformat(),
        })
    save_prio_overrides(overrides)
    return redirect(request.form.get("next") or url_for("dashboard"))

@app.route("/signal/<sig_id>/todos-json", methods=["GET"])
@role_required("admin", "superadmin", "user")
def signal_todos_json(sig_id):
    eid  = session.get("view_as_entity_id") or session.get("entity_id")
    uid  = session.get("user_id")
    role = session.get("role")
    todos = load_todos()
    result = []
    for t in todos:
        if t.get("signal_id") != sig_id:
            continue
        if role not in ("admin", "superadmin") and t.get("entity_id") != eid:
            continue
        result.append({
            "id":         t["id"],
            "title":      todo_title(t),
            "category":   t.get("category", ""),
            "deadline":   t.get("deadline", ""),
            "comment":    t.get("comment", ""),
            "status":     t.get("status", "offen"),
            "done":       t.get("done", False),
            "assigned_to": t.get("assigned_to"),
            "created_at": t.get("created_at", ""),
        })
    return jsonify({"ok": True, "todos": result})


@app.route("/signal/<sig_id>/extended", methods=["GET"])
@role_required("admin", "superadmin")
def signal_extended(sig_id):
    signals = load_signals()
    sig = next((s for s in signals if s["id"] == sig_id), None)
    if not sig:
        return jsonify({"ok": False, "error": "Signal nicht gefunden"}), 404

    # Cache: already generated?
    if sig.get("detail_extended"):
        return jsonify({"ok": True, "text": sig["detail_extended"], "cached": True})

    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        cfg_path = os.path.join(os.path.dirname(__file__), "agent_configs.json")
        if os.path.exists(cfg_path):
            with open(cfg_path, encoding="utf-8") as fh:
                api_key = json.load(fh).get("anthropic_api_key", "")
    if not api_key:
        return jsonify({"ok": False, "error": "ANTHROPIC_API_KEY nicht gesetzt"}), 500

    import anthropic
    client = anthropic.Anthropic(api_key=api_key)

    sources_text = ""
    for src in sig.get("sources", []):
        if src.get("name"):
            sources_text += f"- {src['name']}"
            if src.get("url"): sources_text += f" ({src['url']})"
            sources_text += "\n"

    _ext_entity_id = session.get("view_as_entity_id") or session.get("entity_id")
    _ext_entity = get_entity(_ext_entity_id) if _ext_entity_id else None
    _ext_fach = ((_ext_entity or {}).get("praxis_profil") or {}).get("fachrichtung", "allgemein")
    _FACH_LABEL = {
        "zahnarzt":  "Zahnarztpraxis",
        "allgemein": "allgemeinmedizinische Praxis",
        "facharzt":  "Facharztpraxis",
        "mvz":       "MVZ",
    }
    _praxis_typ = _FACH_LABEL.get(_ext_fach, "Arztpraxis")
    prompt = f"""Du bist Assistent für inhabergeführte {_praxis_typ}en in Deutschland. Eine Praxisinhaberin mit 6–10 Mitarbeitern hat keine Zeit, Originaldokumente zu lesen. Erkläre ihr das folgende Signal in einer erweiterten, praxisnahen Zusammenfassung.

SIGNAL:
Titel: {sig.get('title', '')}
Kurzbeschreibung: {sig.get('summary', '')}
Detailtext: {sig.get('detail', '')}
Quellen: {sources_text or '(keine angegeben)'}

Beantworte folgende fünf Punkte kompakt und direkt, ohne Einleitung:

**Was ändert sich konkret?**
(Die operative Konsequenz, nicht die politische Ankündigung)

**Wen betrifft es wirklich?**
(Alle Praxen? Bestimmte Größen, Rechtsformen, Fachrichtungen?)

**Welcher Handlungsspielraum besteht?**
(Ausnahmen, Übergangsfristen, Alternativen)

**Was passiert bei Nichtstun?**
(Konkrete Konsequenz, nicht abstrakt)

**Hintergrund in einem Satz**
(Warum wurde das beschlossen, was war der Auslöser?)

Schreibe klar, direkt und ohne Fachjargon. Maximal 300 Wörter gesamt."""

    try:
        message = client.messages.create(
            model="claude-haiku-4-5",
            max_tokens=600,
            messages=[{"role": "user", "content": prompt}]
        )
        text = message.content[0].text

        # Cache in signal JSON
        for s in signals:
            if s["id"] == sig_id:
                s["detail_extended"] = text
                break
        save_signals(signals)

        return jsonify({"ok": True, "text": text, "cached": False})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/signal/<sig_id>/entity-toggle-hidden", methods=["POST"])
@role_required("admin", "superadmin")
def signal_entity_toggle_hidden(sig_id):
    eid = session.get("entity_id")
    if not eid:
        abort(403)
    data = load_entity_hidden()
    hidden = set(data.get(eid, []))
    if sig_id in hidden:
        hidden.discard(sig_id)
    else:
        hidden.add(sig_id)
    data[eid] = list(hidden)
    save_entity_hidden(data)
    return redirect(request.form.get("next") or url_for("dashboard"))

@app.route("/view-as", methods=["POST"])
@role_required("superadmin")
def view_as():
    uid = request.form.get("user_id", "").strip()
    users = load_users()

    # Demo-Modus: ersten passenden Nutzer der ersten Entity verwenden
    if uid in ("__demo_admin__", "__demo_user__"):
        target_role = "admin" if uid == "__demo_admin__" else "user"
        demo_users  = [u for u in users if u.get("role") == target_role]
        if not demo_users:
            # Fallback: irgendeinen Nicht-SA-Nutzer nehmen
            demo_users = [u for u in users if u.get("role") != "superadmin"]
        if not demo_users:
            abort(400)
        target = demo_users[0]
        session["view_as_entity_id"] = target.get("entity_id")
        session["view_as_role"]      = target.get("role", target_role)
        session["view_as_user_id"]   = target.get("id")
        session["view_as_name"]      = f"Demo ({target.get('role','user').capitalize()})"
        return redirect(url_for("dashboard"))

    target = next((u for u in users if u["id"] == uid), None)
    if not target or target.get("role") == "superadmin":
        abort(400)
    session["view_as_entity_id"] = target.get("entity_id")
    session["view_as_role"]      = target.get("role", "user")
    session["view_as_user_id"]   = uid
    session["view_as_name"]      = target.get("name") or target.get("username", "")
    return redirect(url_for("dashboard"))

@app.route("/view-as/exit")
@login_required
def view_as_exit():
    session.pop("view_as_entity_id", None)
    session.pop("view_as_role",      None)
    session.pop("view_as_user_id",   None)
    session.pop("view_as_name",      None)
    return redirect(url_for("sa_dashboard"))

@app.route("/")
@login_required
def dashboard():
    # Superadmin without active view-as goes to SA home
    if session.get("role") == "superadmin" and not session.get("view_as_entity_id"):
        return redirect(url_for("sa_home"))

    all_signals = load_signal_final().get("signals", [])
    sections    = load_sections()
    sec_map     = {s["id"]: s for s in sections}

    # Determine which sections the current user's entity has access to
    # When in view_as mode, use the impersonated entity/role
    entity_id   = session.get("view_as_entity_id") or session.get("entity_id")
    role        = session.get("view_as_role") or session.get("role")
    uid         = session.get("user_id")

    # Dashboard-Zugangskontrolle: Nutzer (nicht Admin) dürfen das Dashboard
    # nur sehen, wenn die Entity ihnen explizit Zugang gegeben hat.
    if role == "user" and entity_id:
        _entity_obj = get_entity(entity_id)
        _allowed_users = (_entity_obj or {}).get("dashboard_access_users") or []
        if uid not in _allowed_users:
            flash("Das Signal-Dashboard ist für dein Konto nicht freigeschaltet.", "info")
            return redirect(url_for("todos"))
    if role == "superadmin" or not entity_id:
        allowed_section_ids = None  # sees everything
    else:
        entity = get_entity(entity_id)
        _sids = entity.get("section_ids") if entity else None
        allowed_section_ids = set(_sids) if _sids else None  # None = sieht alles

    # Filter signals to allowed sections
    if allowed_section_ids is not None:
        signals = [s for s in all_signals
                   if any(sid in allowed_section_ids for sid in s.get("section_ids", []))]
        visible_sections = [s for s in sections if s["id"] in allowed_section_ids]
    else:
        signals = all_signals
        visible_sections = sections

    # Ausgeblendete Signale herausfiltern (nur fuer Nicht-Superadmin)
    _hidden = load_hidden_signals()
    if role != "superadmin" and _hidden:
        signals = [s for s in signals if s.get("id") not in _hidden]

    # Entity-lokales Ausblenden (Admin-spezifisch)
    if role not in ('superadmin',) and entity_id:
        _entity_hidden_data = load_entity_hidden()
        _entity_hidden_ids  = set(_entity_hidden_data.get(entity_id, []))
        if _entity_hidden_ids:
            signals = [s for s in signals if s.get("id") not in _entity_hidden_ids]
    else:
        _entity_hidden_ids = set()

    # Beta-Modus: alle Signale anzeigen (inkl. gefilterter), gesteuert per ?alle=1
    _show_all = request.args.get("alle") == "1" and role != "superadmin"

    # Praxisprofil-Filter (Fachrichtung)
    import copy as _copy_pre
    if role != "superadmin" and entity_id:
        entity_obj = get_entity(entity_id)
        if entity_obj:
            profil = entity_obj.get("praxis_profil") or {}
            fach = profil.get("fachrichtung")
            if fach and fach in _QUELLEN_FILTER:
                if _show_all:
                    for i, s in enumerate(signals):
                        if not _signal_relevant_fachrichtung(s, fach):
                            sc = _copy_pre.copy(s)
                            sc["_gefiltert_grund"] = sc.get("_gefiltert_grund", []) + ["Fachrichtung"]
                            signals[i] = sc
                else:
                    signals = [s for s in signals
                               if _signal_relevant_fachrichtung(s, fach)]

    # Altersfilter: nutzergesteuert (Standard 12 Monate), außer dauerhaft=true
    _zeitraum_tage = 365
    if role != "superadmin" and entity_id:
        _entity_z = get_entity(entity_id)
        if _entity_z:
            _zeitraum_tage = _entity_z.get("signal_zeitraum_tage", 365)
    _zeitraum_months = round(_zeitraum_tage / 30)
    if role != "superadmin":
        if _show_all:
            for i, s in enumerate(signals):
                if not _signal_within_age_limit(s, months=_zeitraum_months):
                    sc = _copy_pre.copy(s)
                    sc["_gefiltert_grund"] = sc.get("_gefiltert_grund", []) + ["Alter"]
                    signals[i] = sc
        else:
            signals = [s for s in signals if _signal_within_age_limit(s, months=_zeitraum_months)]

    # Bundesland-Filter: Signale mit bundeslaender=[] sind bundesweit (immer sichtbar).
    # Signale mit Codes sind nur sichtbar, wenn die Entity im gleichen Bundesland ist.
    if role != "superadmin" and entity_id:
        _bl_entity = get_entity(entity_id)
        if _bl_entity:
            _bl_profil = _bl_entity.get("praxis_profil") or {}
            _entity_bl_name = _bl_profil.get("bundesland")  # Langname wie "Nordrhein-Westfalen"
            _entity_bl_code = _BL_NAME_TO_CODE.get(_entity_bl_name) if _entity_bl_name else None
            if _entity_bl_code:
                def _sig_bl_codes(s):
                    """Bundesland-Codes eines Signals: explizit gesetzt oder aus Quell-Mapping."""
                    bl = s.get("bundeslaender")
                    if bl:
                        return bl
                    src_bl = _QUELLEN_BUNDESLAND.get(_signal_kuerzel(s) or "")
                    return [src_bl] if src_bl else []

                if _show_all:
                    for i, s in enumerate(signals):
                        bl_codes = _sig_bl_codes(s)
                        if bl_codes and _entity_bl_code not in bl_codes:
                            s = _copy_pre.copy(s)
                            bl_names = "/".join(bl_codes)
                            s["_gefiltert_grund"] = s.get("_gefiltert_grund", []) + ["Region: " + bl_names]
                            signals[i] = s
                else:
                    signals = [s for s in signals
                               if not _sig_bl_codes(s)
                               or _entity_bl_code in _sig_bl_codes(s)]

    # For "user" role: additionally filter by team categories
    if role == "user" and entity_id:
        entity = get_entity(entity_id)
        if entity:
            uid = session.get("user_id")
            user_teams = [t for t in entity.get("teams", []) if uid in t.get("member_ids", [])]
            if user_teams:
                team_cats = set()
                for tm in user_teams:
                    team_cats.update(tm.get("category_ids", []))
                if team_cats:
                    signals = [s for s in signals if s.get("category") in team_cats]

    # Apply prio overrides (Variant A: signal-specific, Variant B: category profile)
    import copy as _copy
    if role != "superadmin" and entity_id:
        _entity_full = get_entity(entity_id)
        _cat_profile  = (_entity_full or {}).get("category_prio_profile") or {}
        _sig_overrides = {o["signal_id"]: o["prio"] for o in load_prio_overrides()
                          if o.get("entity_id") == entity_id}
        if _cat_profile or _sig_overrides:
            signals = [_copy.copy(s) for s in signals]
            for sig in signals:
                orig = sig.get("priority", "sollte")
                new  = orig
                cat_ov = _cat_profile.get(sig.get("category"))
                if cat_ov:
                    new = cat_ov
                sig_ov = _sig_overrides.get(sig.get("id"))
                if sig_ov:
                    new = sig_ov
                if new != orig:
                    sig["priority"]          = new
                    sig["_prio_orig"]        = orig
                    sig["_prio_overridden"]  = True

    # Normalize: signal_final may store full labels instead of short keys
    for _sig in signals:
        _c = _sig.get("category", "")
        if _c in LABEL_TO_CAT:
            _sig["category"] = LABEL_TO_CAT[_c]

    # Praxisbezug: nur aus belegten Merkmalen (Fachrichtung, Region), sonst "Praxisbezug prüfen"
    _pb_profil = ((get_entity(entity_id) or {}).get("praxis_profil") or {}) if entity_id else {}
    _pb_fach = _pb_profil.get("fachrichtung")
    _pb_bl_name = _pb_profil.get("bundesland")
    _pb_bl_code = _BL_NAME_TO_CODE.get(_pb_bl_name) if _pb_bl_name else None
    _pb_code_to_name = {v: k for k, v in _BL_NAME_TO_CODE.items()}
    signals = [__import__("copy").copy(s) for s in signals]
    for _s in signals:
        _parts = []
        _rf = (_s.get("relevant_for") or {}).get("fachrichtung")
        if _rf and _pb_fach:
            if "alle" in _rf:
                _parts.append("für alle Fachrichtungen")
            elif _pb_fach in _rf:
                _parts.append("für " + PRAXIS_FACHRICHTUNGEN.get(_pb_fach, _pb_fach))
        _codes = _s.get("bundeslaender")
        if _codes is None:
            _src = _QUELLEN_BUNDESLAND.get(_signal_kuerzel(_s) or "")
            _codes = [_src] if _src else None
        if _codes is not None and _pb_bl_code:
            if not _codes:
                _parts.append("bundesweit")
            elif _pb_bl_code in _codes:
                _parts.append("gilt in deinem Bundesland (" + _pb_bl_name + ")")
            else:
                _parts.append("gilt in " + ", ".join(_pb_code_to_name.get(c, c) for c in _codes))
        _s["_bezug"] = " · ".join(_parts) if _parts else "Praxisbezug prüfen"

    prio_order = ["muss", "sollte", "kann"]
    def sort_key(s):
        try:   pi = prio_order.index(s.get("priority", "sollte"))
        except ValueError: pi = 1
        return pi
    # Neueste zuerst, innerhalb der Priorität (stabile Sortierung)
    signals.sort(key=lambda s: s.get("date", ""), reverse=True)
    signals.sort(key=sort_key)

    prio_counts = {p: 0 for p in prio_order}
    for sig in signals:
        p = sig.get("priority", "sollte")
        if p in prio_counts:
            prio_counts[p] += 1

    sec_counts = {}
    for sig in signals:
        for sid in sig.get("section_ids", []):
            sec_counts[sid] = sec_counts.get(sid, 0) + 1

    # Signal-IDs mit offenen Todos -- dict {signal_id: count}
    _all_todos_d = load_todos()
    _todo_counts = {}
    for _t in _all_todos_d:
        if _t.get("entity_id") == entity_id and not _t.get("done"):
            _todo_counts[_t["signal_id"]] = _todo_counts.get(_t["signal_id"], 0) + 1
    signal_ids_with_todos = _todo_counts

    # Ensure entity_hidden_ids is defined for all paths
    if 'entity_hidden_ids' not in dir():
        _entity_hidden_ids = set()
    if role == 'superadmin':
        _entity_hidden_ids = set()

    return render_template(
        "dashboard.html",
        signals=signals,
        signal_ids_with_todos=signal_ids_with_todos, prio_counts=prio_counts,
        hidden_signal_ids=load_hidden_signals(),
        entity_hidden_ids=_entity_hidden_ids if role != "superadmin" else set(),
        categories=CATEGORIES, status_labels=STATUS_LABELS,
        priority_labels=SIGNAL_PRIORITY_LABELS,
        entwicklungsstand_labels=ENTWICKLUNGSSTAND_LABELS,
        handlungszeitpunkt_labels=HANDLUNGSZEITPUNKT_LABELS,
        aufwand_labels=AUFWAND_LABELS,
        sections=visible_sections, sec_map=sec_map, sec_counts=sec_counts,
        show_all=_show_all,
        zeitraum_tage=_zeitraum_tage if role != "superadmin" else 365,
        now=datetime.now().strftime("%d. %B %Y, %H:%M"),
        total=len(signals),
    )


# ── Superadmin: Entity management ─────────────────────────────────────────────

@app.route("/sa")
@role_required("superadmin")
def sa_home():
    entities = load_entities()
    cfg = load_settings()
    cats = cfg.get("default_todo_categories", DEFAULT_TODO_CATEGORIES)
    stats = []
    for e in sorted(entities, key=lambda x: x.get("name","")):
        todos = [t for t in load_todos() if t.get("entity_id") == e["id"]]
        open_todos = [t for t in todos if t.get("status","offen") not in ("erledigt","archiviert")]
        stats.append({"entity": e, "open_todos": len(open_todos), "total_todos": len(todos)})
    return render_template("sa_home.html", entity_stats=stats, categories=cats)

@app.route("/superadmin")
@role_required("superadmin")
def sa_dashboard():
    entities  = load_entities()
    users     = load_users()
    sections  = load_sections()
    sec_map   = {s["id"]: s for s in sections}
    counts = {}
    for u in users:
        eid = u.get("entity_id")
        if eid:
            counts[eid] = counts.get(eid, 0) + 1
    return render_template("sa_dashboard.html",
        entities=entities, user_counts=counts, users=users,
        sections=sections, sec_map=sec_map, role_labels=ROLE_LABELS)

@app.route("/superadmin/entities/<eid>/edit", methods=["GET", "POST"])
@role_required("superadmin")
def sa_entity_edit(eid):
    entities = load_entities()
    entity = next((e for e in entities if e["id"] == eid), None)
    if not entity:
        abort(404)
    if request.method == "POST":
        entity["name"]        = request.form.get("name", "").strip()
        entity["section_ids"] = request.form.getlist("section_ids")
        fachrichtung = request.form.get("fachrichtung", "").strip()
        if fachrichtung:
            entity["praxis_profil"] = {
                "fachrichtung": fachrichtung,
                "zulassung":    request.form.get("zulassung", "").strip() or None,
                "struktur":     request.form.get("struktur", "").strip() or None,
                "bundesland":   request.form.get("bundesland", "").strip() or None,
                "schwerpunkte": entity.get("praxis_profil", {}).get("schwerpunkte", []),
            }
        save_entities(entities)
        flash("Entity aktualisiert.", "success")
        return redirect(url_for("sa_dashboard"))
    return render_template("sa_entity_form.html", entity=entity,
        sections=load_sections(),
        fachrichtungen=PRAXIS_FACHRICHTUNGEN,
        zulassungen=PRAXIS_ZULASSUNG,
        strukturen=PRAXIS_STRUKTUR,
        bundeslaender=PRAXIS_BUNDESLAENDER)

@app.route("/superadmin/entities/new", methods=["GET", "POST"])
@role_required("superadmin")
def sa_entity_new():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        if not name:
            flash("Name ist erforderlich.", "error")
            return render_template("sa_entity_form.html", entity=None, sections=load_sections(),
                fachrichtungen=PRAXIS_FACHRICHTUNGEN, zulassungen=PRAXIS_ZULASSUNG,
                strukturen=PRAXIS_STRUKTUR, bundeslaender=PRAXIS_BUNDESLAENDER)
        entities = load_entities()
        cfg = load_settings()
        default_cats = cfg.get("default_todo_categories", DEFAULT_TODO_CATEGORIES)
        fachrichtung = request.form.get("fachrichtung", "").strip()
        new_entity = {
            "id":              str(uuid.uuid4()),
            "name":            name,
            "created_at":      datetime.now().strftime("%Y-%m-%d"),
            "section_ids":     request.form.getlist("section_ids"),
            "todo_categories": default_cats,
            "teams": [
                {"id": str(uuid.uuid4()), "name": tn, "member_ids": [], "category_ids": []}
                for tn in cfg.get("default_team_names", ["Team Abrechnung", "Team Personal"])
            ],
        }
        if fachrichtung:
            new_entity["praxis_profil"] = {
                "fachrichtung": fachrichtung,
                "zulassung":    request.form.get("zulassung", "").strip() or None,
                "struktur":     request.form.get("struktur", "").strip() or None,
                "bundesland":   request.form.get("bundesland", "").strip() or None,
                "schwerpunkte": [],
            }
        entities.append(new_entity)
        save_entities(entities)

        # Optionally create admin user right away
        admin_username = request.form.get("admin_username", "").strip()
        admin_password = request.form.get("admin_password", "").strip()
        admin_name     = request.form.get("admin_name", "").strip()
        if admin_username and admin_password:
            users = load_users()
            if any(u["username"] == admin_username for u in users):
                flash(f"Entity '{name}' angelegt. Benutzername '{admin_username}' existiert bereits — Admin manuell anlegen.", "error")
            else:
                users.append({
                    "id":        str(uuid.uuid4()),
                    "username":  admin_username,
                    "pass_hash": _hash(admin_password),
                    "role":      "admin",
                    "entity_id": new_entity["id"],
                    "name":      admin_name or admin_username,
                })
                save_users(users)
                flash(f"Entity '{name}' und Admin '{admin_username}' angelegt.", "success")
        else:
            flash(f"Entity '{name}' angelegt. Admin noch hinzufügen.", "success")
        return redirect(url_for("sa_dashboard"))
    return render_template("sa_entity_form.html", entity=None,
        sections=load_sections(),
        fachrichtungen=PRAXIS_FACHRICHTUNGEN,
        zulassungen=PRAXIS_ZULASSUNG,
        strukturen=PRAXIS_STRUKTUR,
        bundeslaender=PRAXIS_BUNDESLAENDER)

@app.route("/superadmin/entities/<eid>/delete", methods=["POST"])
@role_required("superadmin")
def sa_entity_delete(eid):
    entities = [e for e in load_entities() if e["id"] != eid]
    save_entities(entities)
    # Remove users of this entity
    users = [u for u in load_users() if u.get("entity_id") != eid]
    save_users(users)
    flash("Entity und zugehörige Nutzer gelöscht.", "success")
    return redirect(url_for("sa_dashboard"))

@app.route("/superadmin/users/new", methods=["GET", "POST"])
@role_required("superadmin")
def sa_user_new():
    if request.method == "POST":
        return _create_user(request.form, redirect_to=url_for("sa_dashboard"))
    entities = load_entities()
    return render_template("user_form.html", user=None, entities=entities,
        role_labels=ROLE_LABELS, action=url_for("sa_user_new"),
        show_all_roles=True)

@app.route("/superadmin/users/<uid>/delete", methods=["POST"])
@role_required("superadmin")
def sa_user_delete(uid):
    users = [u for u in load_users() if u["id"] != uid]
    save_users(users)
    flash("Nutzer gelöscht.", "success")
    return redirect(url_for("sa_dashboard"))

@app.route("/superadmin/users/<uid>/edit", methods=["GET", "POST"])
@role_required("superadmin")
def sa_user_edit(uid):
    users = load_users()
    user = next((u for u in users if u["id"] == uid), None)
    if not user:
        abort(404)
    if request.method == "POST":
        user["name"]      = request.form.get("name", "").strip()
        user["username"]  = request.form.get("username", "").strip()
        user["role"]      = request.form.get("role", "user")
        user["entity_id"] = request.form.get("entity_id") or None
        pw = request.form.get("password", "").strip()
        if pw:
            user["pass_hash"] = _hash(pw)
        save_users(users)
        flash("Nutzer aktualisiert.", "success")
        return redirect(url_for("sa_dashboard"))
    entities = load_entities()
    return render_template("user_form.html", user=user, entities=entities,
        role_labels=ROLE_LABELS, action=url_for("sa_user_edit", uid=uid),
        show_all_roles=True)


# ── Admin: User management within entity ──────────────────────────────────────

@app.route("/admin")
@role_required("admin", "superadmin")
def admin_dashboard():
    # Superadmin ohne Impersonierung → zur SA-Übersicht
    _eff_role = session.get("view_as_role") or session.get("role")
    if _eff_role == "superadmin":
        return redirect(url_for("sa_dashboard"))
    entity_id = session.get("view_as_entity_id") or session.get("entity_id")
    entity = get_entity(entity_id)
    users = [u for u in load_users() if u.get("entity_id") == entity_id]
    return render_template("admin_users.html",
        entity=entity, users=users, role_labels=ROLE_LABELS)

@app.route("/admin/users/new", methods=["GET", "POST"])
@role_required("admin", "superadmin")
def admin_user_new():
    entity_id = session["entity_id"]
    if request.method == "POST":
        form = request.form.copy()
        # Admin can only create users in their own entity
        return _create_user(form, redirect_to=url_for("admin_dashboard"),
                            force_entity=entity_id, force_role="user")
    entity = get_entity(entity_id)
    return render_template("user_form.html", user=None,
        entities=[entity] if entity else [],
        role_labels={"user": "Nutzer"},
        action=url_for("admin_user_new"), show_all_roles=False)

@app.route("/admin/users/<uid>/delete", methods=["POST"])
@role_required("admin", "superadmin")
def admin_user_delete(uid):
    entity_id = session["entity_id"]
    users = load_users()
    target = next((u for u in users if u["id"] == uid), None)
    if not target or target.get("entity_id") != entity_id:
        abort(403)
    users = [u for u in users if u["id"] != uid]
    save_users(users)
    flash("Nutzer entfernt.", "success")
    return redirect(url_for("admin_dashboard"))


# ── Signal management (admin + superadmin) ────────────────────────────────────

VERA_STATUS_FILE  = os.path.join(DATA_DIR, "vera_status.json")
VERA_HISTORY_FILE = os.path.join(DATA_DIR, "vera_history.json")
_vera_running = False

@app.route("/admin/signal/<sig_id>/toggle_hidden", methods=["POST"])
@role_required("superadmin")
def signal_toggle_hidden(sig_id):
    hidden = load_hidden_signals()
    if sig_id in hidden:
        hidden.discard(sig_id)
        action = "eingeblendet"
    else:
        hidden.add(sig_id)
        action = "ausgeblendet"
    save_hidden_signals(hidden)
    flash(f"Signal {action}.", "success")
    return redirect(_safe_next(request.form.get("next")) or url_for("dashboard"))


@app.route("/admin/vera/run", methods=["POST"])
@role_required("superadmin")
def vera_run():
    global _vera_running
    if _vera_running:
        return jsonify({"ok": False, "error": "Vera laeuft bereits."})
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        return jsonify({"ok": False, "error": "ANTHROPIC_API_KEY nicht gesetzt."})
    force = request.json.get("force", False) if request.is_json else False
    import threading

    def _run():
        global _vera_running
        _vera_running = True
        try:
            import anthropic
            from datetime import datetime as _dt
            client = anthropic.Anthropic(api_key=api_key)
            data    = load_signal_final()
            signals = data.get("signals", [])
            updated = skipped = errors = total_in = total_out = 0

            for sig in signals:
                if not force and sig.get("handlungs_varianten"):
                    skipped += 1
                    continue
                title   = sig.get("title", "")
                summary = (sig.get("summary", "") or "")[:600]
                action  = sig.get("action", "")
                prio    = (sig.get("priority", "sollte") or "sollte").upper()

                lines = [
                    "Du bist ein kompakter Berater fuer Arztpraxen.",
                    "Erstelle GENAU 3 Handlungsvarianten fuer das folgende Praxissignal.",
                    "",
                    "Signal: " + title,
                    "Zusammenfassung: " + summary,
                    "Empfohlener Handlungsschritt: " + action,
                    "Prioritaet: " + prio,
                    "",
                    "Die 3 Varianten unterscheiden sich im Aufwand:",
                    "- basis: Minimale Compliance-Reaktion, wenig Aufwand",
                    "- standard: Solide Umsetzung (empfohlen fuer die meisten Praxen)",
                    "- proaktiv: Vollstaendige Umsetzung mit Wettbewerbsvorteil",
                    "",
                    'Antworte NUR mit JSON-Array, kein Prosatext:',
                    '[',
                    '  {"typ": "basis",    "titel": "<8-12 Woerter aktiv>", "beschreibung": "<2-3 Saetze konkret>"},',
                    '  {"typ": "standard",  "titel": "<8-12 Woerter aktiv>", "beschreibung": "<2-3 Saetze konkret>"},',
                    '  {"typ": "proaktiv", "titel": "<8-12 Woerter aktiv>", "beschreibung": "<2-3 Saetze konkret>"}',
                    ']',
                ]
                prompt = "\n".join(lines)

                try:
                    msg = client.messages.create(
                        model="claude-haiku-4-5-20251001",
                        max_tokens=700,
                        messages=[{"role": "user", "content": prompt}],
                    )
                    total_in  += msg.usage.input_tokens
                    total_out += msg.usage.output_tokens
                    raw = msg.content[0].text.strip()
                    raw = re.sub(r'^').strip()
                    m = re.search(r'\[.*?\]', raw, re.DOTALL)
                    if m:
                        varianten = json.loads(m.group(0))
                        if isinstance(varianten, list) and len(varianten) == 3:
                            sig["handlungs_varianten"] = varianten
                            updated += 1
                        else:
                            errors += 1
                    else:
                        errors += 1
                except Exception as ex:
                    app.logger.warning("Vera: Signal %s Fehler: %s", sig.get("id", "?"), str(ex))
                    errors += 1

            save_signal_final(signals, data.get("timestamp"))
            cost = (total_in / 1_000_000 * 1.00) + (total_out / 1_000_000 * 5.00)
            status = {
                "run_at": _dt.now().strftime("%Y-%m-%d %H:%M:%S"),
                "updated": updated, "skipped": skipped, "errors": errors,
                "tokens_in": total_in, "tokens_out": total_out,
                "cost_usd": round(cost, 4),
            }
            _save(VERA_STATUS_FILE, status)
            _append_agent_history(VERA_HISTORY_FILE, status)
        except Exception as e:
            import traceback
            tb = traceback.format_exc()
            app.logger.error("Vera thread error: %s", tb)
            try:
                err = {"run_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "error": str(e), "traceback": tb[:500]}
                _save(VERA_STATUS_FILE, err)
                _append_agent_history(VERA_HISTORY_FILE, err)
            except Exception:
                pass
        finally:
            _vera_running = False

    threading.Thread(target=_run, daemon=True).start()
    return jsonify({"ok": True, "started": True})


@app.route("/admin/vera/status")
@role_required("superadmin")
def vera_status():
    if _vera_running:
        return jsonify({"running": True})
    if not os.path.exists(VERA_STATUS_FILE):
        return jsonify({"running": False, "exists": False})
    with open(VERA_STATUS_FILE, encoding="utf-8") as f:
        d = json.load(f)
    return jsonify({"running": False, "exists": True, **d})


@app.route("/admin/signals/raw")
@role_required("admin", "superadmin")
def signal_list_raw():
    return signal_list()

@app.route("/admin/signals")
@role_required("admin", "superadmin")
def signal_list():
    signals = load_signals()
    signals.sort(key=lambda s: s.get("date", ""), reverse=True)
    sections = load_sections()
    sec_map  = {s["id"]: s for s in sections}
    return render_template("admin_signals.html",
        signals=signals, categories=CATEGORIES, status_labels=STATUS_LABELS,
        priority_labels=SIGNAL_PRIORITY_LABELS,
        entwicklungsstand_labels=ENTWICKLUNGSSTAND_LABELS,
        handlungszeitpunkt_labels=HANDLUNGSZEITPUNKT_LABELS,
        aufwand_labels=AUFWAND_LABELS,
        signal_rollen=SIGNAL_ROLLEN,
        sections=sections, sec_map=sec_map)

@app.route("/admin/signals/new", methods=["GET", "POST"])
@role_required("admin", "superadmin")
def signal_new():
    if request.method == "POST":
        sig = _signal_from_form(request.form)
        sig["sys_created_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        sig["sys_created_by"] = session.get("username", "—")
        signals = load_signals()
        signals.append(sig)
        save_signals(signals)
        flash("Signal gespeichert.", "success")
        return redirect(url_for("signal_list"))
    return render_template("signal_form.html", signal=None,
        categories=CATEGORIES, status_labels=STATUS_LABELS,
        priority_labels=SIGNAL_PRIORITY_LABELS,
        entwicklungsstand_labels=ENTWICKLUNGSSTAND_LABELS,
        handlungszeitpunkt_labels=HANDLUNGSZEITPUNKT_LABELS,
        aufwand_labels=AUFWAND_LABELS,
        signal_rollen=SIGNAL_ROLLEN, region_options=REGION_OPTIONS,
        sections=load_sections(), action=url_for("signal_new"))

@app.route("/admin/signals/<sig_id>/edit", methods=["GET", "POST"])
@role_required("admin", "superadmin")
def signal_edit(sig_id):
    signals = load_signals()
    sig = next((s for s in signals if s["id"] == sig_id), None)
    if not sig:
        abort(404)
    if request.method == "POST":
        updated = _signal_from_form(request.form, existing_id=sig_id)
        updated["sys_created_at"] = sig.get("sys_created_at")
        updated["sys_created_by"] = sig.get("sys_created_by")
        updated["sys_updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        updated["sys_updated_by"] = session.get("username", "—")
        for i, s in enumerate(signals):
            if s["id"] == sig_id:
                signals[i] = updated
                break
        save_signals(signals)
        _flag_final_review_needed(sig_id)
        flash("Signal aktualisiert.", "success")
        return redirect(url_for("signal_list"))
    return render_template("signal_form.html", signal=sig,
        categories=CATEGORIES, status_labels=STATUS_LABELS,
        priority_labels=SIGNAL_PRIORITY_LABELS,
        entwicklungsstand_labels=ENTWICKLUNGSSTAND_LABELS,
        handlungszeitpunkt_labels=HANDLUNGSZEITPUNKT_LABELS,
        aufwand_labels=AUFWAND_LABELS,
        signal_rollen=SIGNAL_ROLLEN, region_options=REGION_OPTIONS,
        sections=load_sections(), action=url_for("signal_edit", sig_id=sig_id))

@app.route("/admin/signals/<sig_id>/delete", methods=["POST"])
@role_required("admin", "superadmin")
def signal_delete(sig_id):
    signals = [s for s in load_signals() if s["id"] != sig_id]
    save_signals(signals)
    flash("Signal gelöscht.", "success")
    return redirect(url_for("signal_list"))

# ── ToDos ─────────────────────────────────────────────────────────────────────

@app.route("/todos/<todo_id>/set-status", methods=["POST"])
@role_required("admin", "superadmin", "user")
def todo_set_status(todo_id):
    status = request.form.get("status", "").strip()
    if status not in ("offen", "in_bearbeitung", "erledigt", "archiviert", "rueckfrage", "zurueckgegeben"):
        abort(400)
    todos = load_todos()
    for t in todos:
        if t["id"] == todo_id:
            t["status"] = status
            if status == "erledigt":
                t["done"]    = True
                t["done_at"] = __import__('datetime').datetime.now().isoformat()
                t["done_by"] = session.get("user_id")
            elif status in ("offen", "in_bearbeitung", "rueckfrage", "zurueckgegeben"):
                t["done"]    = False
                t["done_at"] = None
                t["done_by"] = None
            break
    save_todos(todos)
    return redirect(request.form.get("next") or url_for("todos"))

@app.route("/todos/<todo_id>/mark-read", methods=["POST"])
@login_required
def todo_mark_read(todo_id):
    uid = session.get("user_id")
    todos = load_todos()
    for t in todos:
        if t["id"] == todo_id:
            read_by = t.get("read_by") or []
            if not any(r.get("user_id") == uid for r in read_by):
                read_by.append({"user_id": uid, "read_at": datetime.now().isoformat()})
                t["read_by"] = read_by
            break
    save_todos(todos)
    return redirect(request.form.get("next") or url_for("todos"))

@app.route("/todos/<todo_id>/add-comment", methods=["POST"])
@login_required
def todo_add_comment(todo_id):
    uid  = session.get("user_id")
    text = request.form.get("comment_text", "").strip()
    if not text:
        return redirect(request.form.get("next") or url_for("todos"))
    todos = load_todos()
    commenter_role = session.get("role")
    for t in todos:
        if t["id"] == todo_id:
            comments = t.get("comments") or []
            comments.append({
                "id":         str(uuid.uuid4())[:8],
                "user_id":    uid,
                "text":       text,
                "created_at": datetime.now().isoformat(),
            })
            t["comments"] = comments
            # If a non-admin user comments, notify admin
            if commenter_role not in ("admin", "superadmin"):
                t["admin_comment_read_at"] = None
            break
    save_todos(todos)
    return redirect((request.form.get("next") or url_for("todos")) + f"#todo-{todo_id}")

@app.route("/todos")
@login_required
def todos():
    uid  = session.get("user_id")
    eid  = session.get("entity_id")
    role = session.get("role")
    # In view_as mode use the impersonated entity/role
    eff_eid  = session.get("view_as_entity_id") or eid
    eff_role = session.get("view_as_role") or role
    all_todos = load_todos()

    today_str = datetime.now().strftime("%Y-%m-%d")

    def _not_snoozed(t):
        s = t.get("snoozed_until")
        return not s or s <= today_str

    if eff_role in ("admin", "superadmin"):
        my_todos = [t for t in all_todos if t.get("entity_id") == eff_eid and _not_snoozed(t)]
        # Mark done-notifications and unread comments as read for this admin
        changed = False
        for t in all_todos:
            if t.get("assigned_by") == uid:
                if t.get("done") and not t.get("admin_read_at"):
                    t["admin_read_at"] = datetime.now().isoformat()
                    changed = True
                if "admin_comment_read_at" in t and t.get("admin_comment_read_at") is None and not t.get("done"):
                    t["admin_comment_read_at"] = datetime.now().isoformat()
                    changed = True
        if changed:
            save_todos(all_todos)
    else:
        my_todos = [t for t in all_todos if
                    _not_snoozed(t) and (
                    t.get("assigned_to") == uid or
                    uid in (t.get("co_assignees") or []) or
                    uid in (t.get("info_to") or []))]
        # Mark assignee unread as read
        changed = False
        for t in all_todos:
            if (t.get("assigned_to") == uid or uid in (t.get("co_assignees") or [])) and not t.get("assignee_read_at"):
                t["assignee_read_at"] = datetime.now().isoformat()
                changed = True
        if changed:
            save_todos(all_todos)

    all_users  = [u for u in load_users() if u.get("entity_id") == eff_eid]
    sig_map    = {s["id"]: s for s in load_signal_final().get("signals", [])}
    user_map   = {u["id"]: u for u in all_users}
    cats       = entity_todo_categories(eff_eid)
    today      = today_str
    entity_obj = get_entity(eff_eid) or {}
    entity_teams = entity_obj.get("teams", [])

    # Signal-Update-Erkennung: Snapshot mit aktuellem Signal vergleichen
    sig_diffs = {}  # {todo_id: [diffs]}
    for t in my_todos:
        snapshot = t.get("_signal_snapshot")
        sid = t.get("signal_id")
        if snapshot and sid and sid in sig_map:
            diffs = _diff_snapshot(snapshot, sig_map[sid])
            if diffs:
                sig_diffs[t["id"]] = diffs

    return render_template("todos.html",
        todos=my_todos, sig_map=sig_map, user_map=user_map,
        categories=cats, today=today, entity_users=all_users,
        role=eff_role, current_user_id=uid, entity_teams=entity_teams,
        sig_diffs=sig_diffs)

_SNAPSHOT_FIELDS = [
    ("title",               "Titel"),
    ("summary",             "Zusammenfassung"),
    ("priority",            "Priorität"),
    ("category",            "Kategorie"),
    ("date",                "Datum"),
    ("entwicklungsstand",   "Entwicklungsstand"),
    ("handlungszeitpunkt",  "Handlungszeitpunkt"),
    ("handlungs_varianten", "Handlungsvarianten"),
    ("sources",             "Quellen"),
]

def _make_signal_snapshot(sig_obj):
    return {f: sig_obj.get(f) for f, _ in _SNAPSHOT_FIELDS}

def _diff_snapshot(snapshot, sig_obj):
    """Return list of {field, label, old, new} for changed fields."""
    diffs = []
    for f, label in _SNAPSHOT_FIELDS:
        old = snapshot.get(f)
        new = sig_obj.get(f)
        if old != new:
            diffs.append({"field": f, "label": label, "old": old, "new": new})
    return diffs

def todo_title(t):
    """Anzeigetitel einer Aufgabe: Tätigkeit, dann Beschreibung, dann Signalbezug."""
    title = (t.get("title") or "").strip()
    if title:
        return title
    if not t.get("signal_id") and (t.get("signal_title") or "").strip():
        return t["signal_title"].strip()
    comment = (t.get("comment") or "").strip()
    if comment:
        return comment if len(comment) <= 90 else comment[:90].rstrip() + "…"
    if (t.get("signal_title") or "").strip():
        return "Aufgabe zu " + t["signal_title"].strip()
    return "Aufgabe ohne Titel"

app.jinja_env.globals["todo_title"] = todo_title

@app.route("/todos/new", methods=["POST"])
@role_required("admin", "superadmin", "user")
def todo_new():
    uid = session.get("user_id")
    eid = session.get("view_as_entity_id") or session.get("entity_id")
    # Wiederholungssicherheit: derselbe Anlageversuch (request_id) legt nur eine Aufgabe an
    request_id = request.form.get("request_id", "").strip()[:64]
    if request_id:
        if any(x.get("request_id") == request_id and x.get("entity_id") == eid for x in load_todos()):
            flash("Aufgabe war bereits angelegt.", "success")
            return redirect(request.form.get("next") or url_for("todos"))
    if request.form.get("todo_type", "task") == "task" and not request.form.get("title", "").strip():
        flash("Bitte die Tätigkeit eintragen: Was ist zu tun?", "error")
        return redirect(request.form.get("next") or url_for("todos"))
    assigned_to = request.form.get("assigned_to", "").strip() or None
    co_assignees_raw = request.form.getlist("co_assignees")
    co_assignees = [c for c in co_assignees_raw if c and c != assigned_to]
    info_to = [i for i in request.form.getlist("info_to") if i]
    # Titel für freie Todos (kein Signal)
    free_title = request.form.get("title", "").strip()
    # Signal-Snapshot: Kontext zum Erstellungszeitpunkt einfrieren
    sig_id = request.form.get("signal_id", "")
    sig_snapshot = {}
    if sig_id:
        sig_obj = next((s for s in load_signal_final().get("signals", []) if s["id"] == sig_id), None)
        if sig_obj:
            sig_snapshot = {"_signal_snapshot": _make_signal_snapshot(sig_obj)}
    todo = {
        "id":              str(uuid.uuid4()),
        "signal_id":       sig_id,
        "title":           free_title,
        "request_id":      request_id,
        "signal_title":    free_title if (not sig_id and free_title) else request.form.get("signal_title", ""),
        "entity_id":       eid,
        "category":        request.form.get("category", ""),
        "deadline":        request.form.get("deadline", ""),
        "comment":         request.form.get("comment", "").strip(),
        "notes":           request.form.get("notes", "").strip(),
        "status":          "offen",
        "done":            False,
        "done_at":         None,
        "done_comment":    "",
        "done_by":         None,
        "assigned_to":     assigned_to,
        "assigned_by":     uid if assigned_to else None,
        "assigned_at":     datetime.now().isoformat() if assigned_to else None,
        "co_assignees":    co_assignees,
        "info_to":         info_to,
        "info_acknowledged_by": [],
        "assignee_read_at": None,
        "admin_read_at":   None,
        "admin_comment_read_at": None,
        "created_by":      uid,
        "created_at":      datetime.now().isoformat(),
        "todo_type":       request.form.get("todo_type", "task"),
        "recipients":      request.form.get("recipients", "all"),
        "recurring":       request.form.get("recurring", "none"),
        "priority":        request.form.get("priority", "normal"),
        "snoozed_until":   None,
        "read_by":         [],
        "comments":        [],
        **sig_snapshot,
    }
    todos = load_todos()
    todos.append(todo)
    save_todos(todos)
    flash("ToDo angelegt.", "success")
    return redirect(request.form.get("next") or url_for("todos"))

@app.route("/todos/<todo_id>/refresh-snapshot", methods=["POST"])
@role_required("admin", "superadmin")
def todo_refresh_snapshot(todo_id):
    todos = load_todos()
    sig_map = {s["id"]: s for s in load_signal_final().get("signals", [])}
    for t in todos:
        if t["id"] == todo_id:
            sid = t.get("signal_id")
            if sid and sid in sig_map:
                t["_signal_snapshot"] = _make_signal_snapshot(sig_map[sid])
            break
    save_todos(todos)
    return redirect(request.form.get("next") or url_for("todos"))

@app.route("/todos/<todo_id>/assign", methods=["POST"])
@role_required("admin", "superadmin")
def todo_assign(todo_id):
    uid = session.get("user_id")
    assigned_to = request.form.get("assigned_to", "").strip() or None
    todos = load_todos()
    for t in todos:
        if t["id"] == todo_id:
            t["assigned_to"]      = assigned_to
            t["assigned_by"]      = uid if assigned_to else None
            t["assigned_at"]      = datetime.now().isoformat() if assigned_to else None
            t["assignee_read_at"] = None
            break
    save_todos(todos)
    return redirect(url_for("todos"))

@app.route("/todos/<todo_id>/complete", methods=["POST"])
@login_required
def todo_complete(todo_id):
    uid = session.get("user_id")
    todos = load_todos()
    completed = None
    for t in todos:
        if t["id"] == todo_id:
            t["done"]          = True
            t["done_at"]       = datetime.now().isoformat()
            t["done_comment"]  = request.form.get("done_comment", "").strip()
            t["status"]        = "erledigt"
            t["done_by"]       = uid
            t["admin_read_at"] = None
            completed = t
            break
    # Wiederholung: neues Todo anlegen
    if completed and completed.get("recurring", "none") != "none":
        import copy
        new_todo = copy.deepcopy(completed)
        new_todo["id"]             = str(uuid.uuid4())
        new_todo["done"]           = False
        new_todo["done_at"]        = None
        new_todo["done_comment"]   = ""
        new_todo["done_by"]        = None
        new_todo["status"]         = "offen"
        new_todo["admin_read_at"]  = None
        new_todo["assignee_read_at"] = None
        new_todo["created_at"]     = datetime.now().isoformat()
        # Frist berechnen ohne externe Bibliothek
        dl_str = completed.get("deadline", "")
        if dl_str:
            try:
                dl = datetime.strptime(dl_str, "%Y-%m-%d")
                recur = completed["recurring"]
                if recur == "weekly":
                    dl = dl + timedelta(weeks=1)
                elif recur in ("monthly", "quarterly"):
                    months = 1 if recur == "monthly" else 3
                    m = dl.month - 1 + months
                    year = dl.year + m // 12
                    month = m % 12 + 1
                    import calendar
                    day = min(dl.day, calendar.monthrange(year, month)[1])
                    dl = dl.replace(year=year, month=month, day=day)
                new_todo["deadline"] = dl.strftime("%Y-%m-%d")
            except Exception:
                pass
        todos.append(new_todo)
    save_todos(todos)
    return redirect(url_for("todos"))

@app.route("/todos/<todo_id>/reopen", methods=["POST"])
@role_required("admin", "superadmin")
def todo_reopen(todo_id):
    todos = load_todos()
    for t in todos:
        if t["id"] == todo_id:
            t["done"]         = False
            t["done_at"]      = None
            t["done_comment"] = ""
            t["status"]        = "offen"
            t["done_by"]      = None
            t["admin_read_at"] = None
            break
    save_todos(todos)
    return redirect(url_for("todos"))

@app.route("/todos/<todo_id>/delete", methods=["POST"])
@role_required("admin", "superadmin")
def todo_delete(todo_id):
    todos = [t for t in load_todos() if t["id"] != todo_id]
    save_todos(todos)
    return redirect(url_for("todos"))


@app.route("/todos/<todo_id>/acknowledge", methods=["POST"])
@login_required
def todo_acknowledge(todo_id):
    uid = session.get("user_id")
    todos = load_todos()
    for t in todos:
        if t["id"] == todo_id:
            if uid in (t.get("info_to") or []):
                acked = t.get("info_acknowledged_by") or []
                if not any(a.get("user_id") == uid for a in acked):
                    acked.append({"user_id": uid, "acknowledged_at": datetime.now().isoformat()})
                    t["info_acknowledged_by"] = acked
            break
    save_todos(todos)
    return redirect(request.form.get("next") or url_for("todos"))


@app.route("/todos/<todo_id>/return-with-comment", methods=["POST"])
@role_required("admin", "superadmin")
def todo_return_with_comment(todo_id):
    uid = session.get("user_id")
    return_type = request.form.get("return_type", "rueckfrage")
    comment_text = request.form.get("comment_text", "").strip()
    if return_type not in ("rueckfrage", "zurueckgegeben"):
        abort(400)
    todos = load_todos()
    for t in todos:
        if t["id"] == todo_id:
            t["status"] = return_type
            t["done"] = False
            if comment_text:
                comments = t.get("comments") or []
                comments.append({
                    "id":         str(uuid.uuid4())[:8],
                    "user_id":    uid,
                    "text":       comment_text,
                    "type":       return_type,
                    "created_at": datetime.now().isoformat(),
                })
                t["comments"] = comments
            t["assignee_read_at"] = None
            break
    save_todos(todos)
    return redirect(request.form.get("next") or url_for("todos"))


@app.route("/todos/<todo_id>/update-co-assignees", methods=["POST"])
@role_required("admin", "superadmin")
def todo_update_co_assignees(todo_id):
    co_ids = request.form.getlist("co_assignees")
    todos = load_todos()
    for t in todos:
        if t["id"] == todo_id:
            t["co_assignees"] = [c for c in co_ids if c and c != t.get("assigned_to")]
            break
    save_todos(todos)
    return redirect(url_for("todos"))


@app.route("/todos/<todo_id>/update-info-to", methods=["POST"])
@role_required("admin", "superadmin")
def todo_update_info_to(todo_id):
    info_ids = [i for i in request.form.getlist("info_to") if i]
    todos = load_todos()
    for t in todos:
        if t["id"] == todo_id:
            t["info_to"] = info_ids
            t["info_acknowledged_by"] = [a for a in (t.get("info_acknowledged_by") or [])
                                         if a.get("user_id") in info_ids]
            break
    save_todos(todos)
    return redirect(url_for("todos"))


@app.route("/todos/<todo_id>/snooze", methods=["POST"])
@login_required
def todo_snooze(todo_id):
    days = int(request.form.get("days", 1))
    days = min(max(days, 1), 90)
    snoozed_until = (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d")
    todos = load_todos()
    for t in todos:
        if t["id"] == todo_id:
            t["snoozed_until"] = snoozed_until
            break
    save_todos(todos)
    return redirect(request.form.get("next") or url_for("todos"))


@app.route("/todos/<todo_id>/snooze-cancel", methods=["POST"])
@login_required
def todo_snooze_cancel(todo_id):
    todos = load_todos()
    for t in todos:
        if t["id"] == todo_id:
            t["snoozed_until"] = None
            break
    save_todos(todos)
    return redirect(request.form.get("next") or url_for("todos"))


@app.route("/todos/<todo_id>/admin-ack", methods=["POST"])
@role_required("admin", "superadmin")
def todo_admin_ack(todo_id):
    """Admin quittiert eine erledigte Aufgabe (archiviert sie nach Bestätigung)."""
    todos = load_todos()
    for t in todos:
        if t["id"] == todo_id:
            t["admin_read_at"] = datetime.now().isoformat()
            t["status"] = "archiviert"
            break
    save_todos(todos)
    return redirect(request.form.get("next") or url_for("todos"))


# ── Feedback ──────────────────────────────────────────────────────────────────

@app.route("/feedback/submit", methods=["POST"])
@role_required("admin", "superadmin", "user")
def feedback_submit():
    import uuid as _uuid
    text = (request.json or {}).get("text", "").strip() if request.is_json else request.form.get("text", "").strip()
    page = (request.json or {}).get("page", "") if request.is_json else request.form.get("page", "")
    screenshot = (request.json or {}).get("screenshot", "") if request.is_json else ""
    if not text:
        return ({"ok": False, "error": "Kein Text"}, 400) if request.is_json else ("", 400)
    entry = {
        "id": str(_uuid.uuid4()),
        "ts": datetime.now().isoformat(),
        "user": session.get("username", "?"),
        "role": session.get("role", "?"),
        "page": page,
        "text": text,
        "screenshot": screenshot,
    }
    items = load_feedback()
    if not isinstance(items, list):
        items = []
    items.insert(0, entry)
    save_feedback(items)
    if request.is_json:
        return {"ok": True}
    return redirect(request.form.get("next") or "/")


@app.route("/superadmin/feedback")
@role_required("superadmin")
def superadmin_feedback():
    items = load_feedback()
    if not isinstance(items, list):
        items = []
    return render_template("superadmin_feedback.html", items=items)


# ── Settings ──────────────────────────────────────────────────────────────────

@app.route("/settings", methods=["GET", "POST"])
@role_required("admin", "superadmin")
def settings():
    eid = session.get("view_as_entity_id") or session.get("entity_id")
    entities = load_entities()
    entity = next((e for e in entities if e["id"] == eid), None)
    if not entity:
        abort(404)
    if request.method == "POST":
        action = request.form.get("action", "categories")
        if action == "categories":
            cats = [c.strip() for c in request.form.getlist("categories") if c.strip()]
            entity["todo_categories"] = cats
        elif action == "risk_profile":
            profile = {}
            for cat_key in CATEGORIES.keys():
                val = request.form.get(f"cat_prio_{cat_key}", "").strip()
                if val in ("muss", "sollte", "kann"):
                    profile[cat_key] = val
            entity["category_prio_profile"] = profile
        elif action == "dashboard_access":
            entity["dashboard_access_users"] = request.form.getlist("dashboard_access_users")
        elif action == "teams":
            teams = []
            i = 0
            while request.form.get(f"team_{i}_name") is not None:
                name    = request.form.get(f"team_{i}_name", "").strip()
                tid     = request.form.get(f"team_{i}_id") or str(uuid.uuid4())
                members = request.form.getlist(f"team_{i}_members")
                cats_t  = request.form.getlist(f"team_{i}_cats")
                if name:
                    teams.append({"id": tid, "name": name, "member_ids": members, "category_ids": cats_t})
                i += 1
            entity["teams"] = teams
        save_entities(entities)
        flash("Einstellungen gespeichert.", "success")
        return redirect(url_for("settings"))
    cats       = entity.get("todo_categories", DEFAULT_TODO_CATEGORIES)
    teams      = entity.get("teams", [])
    all_users  = [u for u in load_users() if u.get("entity_id") == eid]
    # praxis_profil speichern
    if request.method == "POST" and action == "praxis_profil":
        profil_s = entity.get("praxis_profil") or {}
        profil_s["fachrichtung"] = request.form.get("fachrichtung","").strip() or profil_s.get("fachrichtung")
        profil_s["zulassung"]    = request.form.get("zulassung","").strip()    or profil_s.get("zulassung")
        profil_s["struktur"]     = request.form.get("struktur","").strip()     or profil_s.get("struktur")
        profil_s["bundesland"]   = request.form.get("bundesland","").strip() or None
        profil_s["schwerpunkte"] = request.form.getlist("schwerpunkte")
        entity["praxis_profil"] = profil_s
        save_entities(entities)
        flash("Praxisprofil aktualisiert.", "success")
        return redirect(url_for("settings"))

    profil_s = entity.get("praxis_profil") or {}
    cat_prio_profile = entity.get("category_prio_profile") or {}
    dashboard_access_users = entity.get("dashboard_access_users") or []
    return render_template("settings.html", entity=entity, categories=cats,
        profil=profil_s,
        fachrichtungen=PRAXIS_FACHRICHTUNGEN,
        zulassungen=PRAXIS_ZULASSUNG,
        strukturen=PRAXIS_STRUKTUR,
        bundeslaender=PRAXIS_BUNDESLAENDER,
        teams=teams, entity_users=all_users, signal_categories=CATEGORIES,
        cat_prio_profile=cat_prio_profile,
        dashboard_access_users=dashboard_access_users)

@app.route("/superadmin/functions")
@role_required("superadmin")
def sa_functions():
    return render_template("sa_functions.html",
        now=datetime.now().strftime("%d. %B %Y"))

@app.route("/superadmin/roadmap")
@role_required("superadmin")
def sa_roadmap():
    return render_template("sa_roadmap.html")

@app.route("/superadmin/logbook")
@role_required("superadmin")
def sa_logbook():
    return render_template("sa_logbook.html")

@app.route("/superadmin/ole")
@role_required("superadmin")
def sa_ole():
    from collections import Counter
    signals = load_signal_final().get("signals", [])
    total = len(signals)

    # Prioritäts-Verteilung
    prio_order = ["MUSS", "SOLL", "KANN"]
    prio_raw = Counter((s.get("priority") or "").strip().upper() for s in signals)
    prio_dist = {p: prio_raw.get(p, 0) for p in prio_order}
    prio_dist["Ohne Prio"] = sum(v for k, v in prio_raw.items() if k not in prio_order)

    # Signale mit review_needed
    review_items = [s for s in signals if s.get("review_needed")]

    # Signale ohne Kategorie
    no_cat_items = [s for s in signals if not (s.get("category") or "").strip()]

    # Kategorie-Verteilung
    cat_dist = dict(Counter((s.get("category") or "Ohne Kategorie").strip() for s in signals).most_common())

    # Signale mit sehr altem Datum (> 12 Monate) und nicht abgeschlossen
    cutoff = (datetime.now() - timedelta(days=365)).strftime("%Y-%m-%d")
    closed_stati = {"Verfügbar / In Kraft"}
    old_items = [s for s in signals
                 if (s.get("date") or "") < cutoff
                 and (s.get("status") or "") not in closed_stati]

    # Status-Verteilung
    status_dist = dict(Counter((s.get("status") or "Ohne Status").strip() for s in signals).most_common())

    # Kategorie-Balance: Durchschnitt und Ausreißer
    if cat_dist and total:
        avg_per_cat = total / len(cat_dist)
        cat_issues = {k: v for k, v in cat_dist.items() if v < avg_per_cat * 0.4 or v > avg_per_cat * 2.5}
    else:
        cat_issues = {}

    # Optimierungsvorschläge zusammenstellen
    suggestions = []
    if prio_dist["Ohne Prio"] > total * 0.3:
        suggestions.append({
            "level": "warn",
            "title": "Viele Signale ohne Priorität",
            "text": f"{prio_dist['Ohne Prio']} von {total} Signalen ({prio_dist['Ohne Prio']*100//total} %) haben keine Priorität. Ein Ida-Lauf mit Fokus auf diese Signale könnte helfen.",
        })
    if review_items:
        suggestions.append({
            "level": "warn",
            "title": f"{len(review_items)} Signal{'e' if len(review_items)!=1 else ''} zur Nachprüfung markiert",
            "text": "Ida hat diese Signale mit review_needed=true markiert — sie sollten manuell geprüft oder neu verarbeitet werden.",
        })
    if no_cat_items:
        suggestions.append({
            "level": "info",
            "title": f"{len(no_cat_items)} Signal{'e' if len(no_cat_items)!=1 else ''} ohne Kategorie",
            "text": "Signale ohne Kategorie erscheinen im Dashboard unter keinem Filter. Kategorie manuell ergänzen oder Ida-Lauf starten.",
        })
    if old_items:
        suggestions.append({
            "level": "info",
            "title": f"{len(old_items)} Signal{'e' if len(old_items)!=1 else ''} älter als 12 Monate (noch aktiv)",
            "text": "Diese Signale stammen aus dem Vorjahr und sind noch nicht als abgeschlossen markiert. Prüfen ob sie noch relevant sind.",
        })
    for k, v in cat_issues.items():
        if v < (avg_per_cat * 0.4 if cat_dist and total else 0):
            suggestions.append({
                "level": "info",
                "title": f"Kategorie schwach besetzt: {k}",
                "text": f"Nur {v} Signale in dieser Kategorie (Durchschnitt: {avg_per_cat:.0f}). Neue Quellen oder ein gezielter Ida-Lauf könnten die Abdeckung verbessern.",
            })

    return render_template("sa_ole.html",
        total=total,
        prio_dist=prio_dist,
        review_items=review_items[:15],
        review_count=len(review_items),
        no_cat_items=no_cat_items[:10],
        no_cat_count=len(no_cat_items),
        cat_dist=cat_dist,
        old_items=old_items[:10],
        old_count=len(old_items),
        status_dist=status_dist,
        suggestions=suggestions,
        generated_at=datetime.now().strftime("%d.%m.%Y, %H:%M"),
    )

@app.route("/sa/default-setup", methods=["GET", "POST"])
@role_required("superadmin")
def sa_default_setup():
    cfg = load_settings()
    if request.method == "POST":
        section = request.args.get("section", "todo")
        if section == "teams":
            teams = [t.strip() for t in request.form.getlist("team_names") if t.strip()]
            cfg["default_team_names"] = teams
            save_settings(cfg)
            flash("Standard-Teams gespeichert.", "success")
        else:
            cats = [c.strip() for c in request.form.getlist("categories") if c.strip()]
            cfg["default_todo_categories"] = cats
            save_settings(cfg)
            flash("Standard-Kategorien gespeichert.", "success")
        return redirect(url_for("sa_default_setup"))
    cats  = cfg.get("default_todo_categories", DEFAULT_TODO_CATEGORIES)
    teams = cfg.get("default_team_names", ["Team Abrechnung", "Team Personal"])
    return render_template("sa_default_setup.html", categories=cats, default_teams=teams)

@app.route("/superadmin/settings", methods=["GET", "POST"])
@role_required("superadmin")
def sa_settings():
    if request.method == "POST":
        pass  # backup and other SA-specific actions handled here
        return redirect(url_for("sa_settings"))
    return render_template("sa_settings.html")


FETCHER_FEED_OUTPUT = os.path.join(DATA_DIR, "fetcher_feed_latest.json")

@app.route("/admin/fetcher/feed/run", methods=["POST"])
@role_required("superadmin")
def fetcher_feed_run():
    from fetcher_feed import run
    try:
        result = run()
        try:
            _d = {}
            if os.path.exists(FETCHER_FEED_OUTPUT):
                _d = json.load(open(FETCHER_FEED_OUTPUT, encoding="utf-8"))
            _append_agent_history(FLETCHER_HISTORY_FILE, {
                "run_at": _now_berlin(),
                "new_entries_total": _d.get("new_entries_total", 0),
                "sources_checked":   _d.get("sources_checked", 0),
                "sources_ok":        _d.get("sources_ok", 0),
                "sources_error":     _d.get("sources_error", 0),
            })
        except Exception:
            pass
        return jsonify({"ok": True, "result": result})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500

@app.route("/admin/fetcher/feed/status")
@role_required("admin", "superadmin")
def fetcher_feed_status():
    if not os.path.exists(FETCHER_FEED_OUTPUT):
        return jsonify({"exists": False})
    with open(FETCHER_FEED_OUTPUT, encoding="utf-8") as f:
        data = json.load(f)
    return jsonify({
        "exists":            True,
        "run_at":            data.get("run_at", ""),
        "new_entries_total": data.get("new_entries_total", 0),
        "sources_checked":   data.get("sources_checked", 0),
        "sources_ok":        data.get("sources_ok", 0),
        "sources_error":     data.get("sources_error", 0),
    })

@app.route("/admin/fetcher/feed/export")
@role_required("admin", "superadmin")
def fetcher_feed_export():
    if not os.path.exists(FETCHER_FEED_OUTPUT):
        flash("Noch keine Fetcher-Ergebnisse. Bitte zuerst Fletcher starten.", "error")
        return redirect(url_for("agents"))
    with open(FETCHER_FEED_OUTPUT, encoding="utf-8") as f:
        data = json.load(f)
    from fetcher_feed import export_text
    content = export_text(data)
    date_str = data.get("run_at", "")[:10]
    return Response(
        content,
        mimetype="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="fletcher_{date_str}.txt"'},
    )

FETCHER_SCRAPE_OUTPUT = os.path.join(DATA_DIR, "fetcher_scrape_latest.json")

@app.route("/admin/fetcher/scrape/run", methods=["POST"])
@role_required("superadmin")
def fetcher_scrape_run():
    from fetcher_scrape import run
    try:
        result = run()
        try:
            _d = {}
            if os.path.exists(FETCHER_SCRAPE_OUTPUT):
                _d = json.load(open(FETCHER_SCRAPE_OUTPUT, encoding="utf-8"))
            _append_agent_history(FRANK_HISTORY_FILE, {
                "run_at": _now_berlin(),
                "new_entries_total": _d.get("new_entries_total", 0),
                "sources_checked":   _d.get("sources_checked", 0),
                "sources_ok":        _d.get("sources_ok", 0),
                "sources_error":     _d.get("sources_error", 0),
            })
        except Exception:
            pass
        return jsonify({"ok": True, "result": result})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500

@app.route("/admin/fetcher/scrape/status")
@role_required("admin", "superadmin")
def fetcher_scrape_status():
    if not os.path.exists(FETCHER_SCRAPE_OUTPUT):
        return jsonify({"exists": False})
    with open(FETCHER_SCRAPE_OUTPUT, encoding="utf-8") as f:
        data = json.load(f)
    return jsonify({
        "exists": True,
        "run_at": data.get("run_at"),
        "new_entries_total": data.get("new_entries_total", 0),
        "sources_checked": data.get("sources_checked", 0),
        "sources_ok": data.get("sources_ok", 0),
        "sources_error": data.get("sources_error", 0),
    })

@app.route("/admin/fetcher/scrape/export")
@role_required("admin", "superadmin")
def fetcher_scrape_export():
    if not os.path.exists(FETCHER_SCRAPE_OUTPUT):
        flash("Noch keine Fetcher-Ergebnisse. Bitte zuerst Frank starten.", "error")
        return redirect(url_for("agents"))
    with open(FETCHER_SCRAPE_OUTPUT, encoding="utf-8") as f:
        data = json.load(f)
    from fetcher_scrape import export_text
    content = export_text(data)
    date_str = data.get("run_at", "")[:10]
    return Response(
        content,
        mimetype="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="frank_{date_str}.txt"'},
    )

MATS_OUTPUT_FILE = os.path.join(DATA_DIR, "pdf_runner_latest.json")
LENA_OUTPUT_FILE = os.path.join(DATA_DIR, "search_runner_latest.json")

@app.route("/admin/fetcher/pdf/run", methods=["POST"])
@role_required("superadmin")
def fetcher_pdf_run():
    def _run():
        import pdf_runner, importlib
        importlib.reload(pdf_runner)
        pdf_runner.run()
        try:
            _d = json.load(open(MATS_OUTPUT_FILE, encoding="utf-8")) if os.path.exists(MATS_OUTPUT_FILE) else {}
            _append_agent_history(MATS_HISTORY_FILE, {
                "run_at": _now_berlin(),
                "pdfs_checked":      _d.get("pdfs_checked", 0),
                "new_entries_total": _d.get("new_entries_total", 0),
                "sources_ok":        _d.get("sources_ok", 0),
                "sources_error":     _d.get("sources_error", 0),
            })
        except Exception:
            pass
    _sched_threading.Thread(target=_run, daemon=True).start()
    return jsonify({"ok": True})

@app.route("/admin/fetcher/search/run", methods=["POST"])
@role_required("superadmin")
def fetcher_search_run():
    def _run():
        import search_runner, importlib
        importlib.reload(search_runner)
        search_runner.run()
        try:
            _d = json.load(open(LENA_OUTPUT_FILE, encoding="utf-8")) if os.path.exists(LENA_OUTPUT_FILE) else {}
            _append_agent_history(LENA_HISTORY_FILE, {
                "run_at": _now_berlin(),
                "new_entries_total": _d.get("new_entries_total", 0),
                "sources_ok":        _d.get("sources_ok", 0),
                "sources_error":     _d.get("sources_error", 0),
            })
        except Exception:
            pass
    _sched_threading.Thread(target=_run, daemon=True).start()
    return jsonify({"ok": True})

@app.route("/admin/fetcher/fred/run", methods=["POST"])
@role_required("superadmin")
def fetcher_fred_run():
    _sched_threading.Thread(target=_fred_scheduled_job, daemon=True).start()
    return jsonify({"ok": True})

@app.route("/admin/fetcher/finn/run", methods=["POST"])
@role_required("superadmin")
def fetcher_finn_run():
    _sched_threading.Thread(target=_finn_scheduled_job, daemon=True).start()
    return jsonify({"ok": True})

SELECTOR_STATUS_FILE = os.path.join(DATA_DIR, "selector_finder_status.json")
MAJA_STATUS_FILE     = os.path.join(DATA_DIR, "maja_status.json")
MAJA_HISTORY_FILE    = os.path.join(DATA_DIR, "maja_history.json")
NILS_HISTORY_FILE    = os.path.join(DATA_DIR, "nils_history.json")




# ── Sol / Fletcher / Frank history & on-demand insights ──────────────────────

SOL_HISTORY_FILE      = os.path.join(DATA_DIR, "sol_history.json")
FLETCHER_HISTORY_FILE = os.path.join(DATA_DIR, "fletcher_history.json")
FRANK_HISTORY_FILE    = os.path.join(DATA_DIR, "frank_history.json")
FRED_HISTORY_FILE     = os.path.join(DATA_DIR, "fred_history.json")
FINN_HISTORY_FILE     = os.path.join(DATA_DIR, "finn_history.json")
MATS_HISTORY_FILE     = os.path.join(DATA_DIR, "mats_history.json")
LENA_HISTORY_FILE     = os.path.join(DATA_DIR, "lena_history.json")

def _load_history(path, limit=50, dedup=False):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if dedup:
        seen = set()
        result = []
        for entry in data:
            key = (entry.get("run_at") or "")[:16]
            if key and key not in seen:
                seen.add(key)
                result.append(entry)
        return result[:limit]
    return data[:limit]


@app.route("/admin/source-perf")
@role_required("superadmin")
def source_perf():
    from collections import Counter
    from datetime import date, timedelta
    signals = load_signals()
    sources = _load(SOURCES_FILE, [])
    cutoff_90 = (date.today() - timedelta(days=90)).isoformat()
    cutoff_30 = (date.today() - timedelta(days=30)).isoformat()
    cutoff_7  = (date.today() - timedelta(days=7)).isoformat()
    counts_90 = Counter()
    counts_30 = Counter()
    counts_7  = Counter()
    latest    = {}
    for sig in signals:
        k = (sig.get("kuerzel") or sig.get("source") or "").strip().upper()
        if not k:
            continue
        d = sig.get("date") or sig.get("created_at") or ""
        if d >= cutoff_90:
            counts_90[k] += 1
        if d >= cutoff_30:
            counts_30[k] += 1
        if d >= cutoff_7:
            counts_7[k] += 1
        if not latest.get(k) or d > latest.get(k, ""):
            latest[k] = d
    result = []
    for s in sources:
        k = (s.get("kuerzel") or "").upper()
        result.append({
            "kuerzel":    k,
            "name":       s.get("name", ""),
            "priority":   s.get("priority", ""),
            "methods":    s.get("ingestion_methods") or [],
            "ep_count":   len(s.get("endpoints") or []),
            "signals_90": counts_90.get(k, 0),
            "signals_30": counts_30.get(k, 0),
            "signals_7":  counts_7.get(k, 0),
            "last_signal": latest.get(k, ""),
        })
    result.sort(key=lambda x: -x["signals_90"])
    return jsonify({"sources": result, "total_signals": len(signals)})


@app.route("/admin/source-signals/<kuerzel>")
@role_required("superadmin")
def source_signals(kuerzel):
    from datetime import date, timedelta
    signals = load_signals()
    k = kuerzel.upper()
    cutoff = (date.today() - timedelta(days=180)).isoformat()
    matched = [
        {
            "id":       s["id"],
            "title":    s.get("title", ""),
            "summary":  s.get("summary", ""),
            "category": s.get("category", ""),
            "date":     s.get("date", ""),
            "agent":    s.get("agent", ""),
            "url":      s.get("url", ""),
        }
        for s in signals
        if (s.get("kuerzel") or s.get("source") or "").strip().upper() == k
        and (s.get("date") or "") >= cutoff
    ]
    matched.sort(key=lambda x: x["date"], reverse=True)
    return jsonify({"kuerzel": k, "signals": matched[:50]})

@app.route("/admin/sol/history")
@role_required("superadmin")
def sol_history():
    return jsonify(_load_history(SOL_HISTORY_FILE))

@app.route("/admin/fletcher/history")
@role_required("superadmin")
def fletcher_history():
    return jsonify(_load_history(FLETCHER_HISTORY_FILE))

@app.route("/admin/frank/history")
@role_required("superadmin")
def frank_history():
    return jsonify(_load_history(FRANK_HISTORY_FILE))

@app.route("/admin/fred/history")
@role_required("superadmin")
def fred_history():
    return jsonify(_load_history(FRED_HISTORY_FILE))

@app.route("/admin/finn/history")
@role_required("superadmin")
def finn_history():
    return jsonify(_load_history(FINN_HISTORY_FILE))

@app.route("/admin/mats/history")
@role_required("superadmin")
def mats_history():
    return jsonify(_load_history(MATS_HISTORY_FILE))

@app.route("/admin/lena/history")
@role_required("superadmin")
def lena_history():
    return jsonify(_load_history(LENA_HISTORY_FILE))

SOL_INSIGHTS_FILE      = os.path.join(DATA_DIR, "sol_insights.json")
FLETCHER_INSIGHTS_FILE = os.path.join(DATA_DIR, "fletcher_insights.json")
FRANK_INSIGHTS_FILE    = os.path.join(DATA_DIR, "frank_insights.json")
FRED_INSIGHTS_FILE     = os.path.join(DATA_DIR, "fred_insights.json")
FINN_INSIGHTS_FILE     = os.path.join(DATA_DIR, "finn_insights.json")
MATS_INSIGHTS_FILE     = os.path.join(DATA_DIR, "mats_insights.json")
LENA_INSIGHTS_FILE     = os.path.join(DATA_DIR, "lena_insights.json")

def _load_tool_insights(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return json.load(f)

def _save_tool_insights(path, insights):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(insights, f, ensure_ascii=False, indent=2)

@app.route("/admin/sol/insights", methods=["GET"])
@role_required("superadmin")
def sol_insights_list():
    return jsonify(_load_tool_insights(SOL_INSIGHTS_FILE))

@app.route("/admin/sol/insights/<insight_id>", methods=["POST"])
@role_required("superadmin")
def sol_insights_update(insight_id):
    insights = _load_tool_insights(SOL_INSIGHTS_FILE)
    data = request.get_json(silent=True) or {}
    for item in insights:
        if item.get("id") == insight_id:
            if "status" in data:
                item["status"] = data["status"]
            break
    _save_tool_insights(SOL_INSIGHTS_FILE, insights)
    return jsonify({"ok": True})

@app.route("/admin/sol/insights/generate", methods=["POST"])
@role_required("superadmin")
def sol_insights_generate():
    hist = _load_history(SOL_HISTORY_FILE, 20)
    status = {}
    sf = os.path.join(DATA_DIR, "selector_finder_status.json")
    if os.path.exists(sf):
        with open(sf, encoding="utf-8") as fh:
            status = json.load(fh)
    return _generate_tool_insights_persist(
        "Sol", "Selektor-Finder", hist, status, SOL_INSIGHTS_FILE,
        extra_hint=(
            "Sol findet CSS-Selektoren. Achte auf: Domains die wiederholt fehlschlagen, "
            "Laeufe mit vielen 'failed' ohne 'updated', auffaellige Muster."
        ),
    )

@app.route("/admin/fletcher/insights", methods=["GET"])
@role_required("superadmin")
def fletcher_insights_list():
    return jsonify(_load_tool_insights(FLETCHER_INSIGHTS_FILE))

@app.route("/admin/fletcher/insights/<insight_id>", methods=["POST"])
@role_required("superadmin")
def fletcher_insights_update(insight_id):
    insights = _load_tool_insights(FLETCHER_INSIGHTS_FILE)
    data = request.get_json(silent=True) or {}
    for item in insights:
        if item.get("id") == insight_id:
            if "status" in data:
                item["status"] = data["status"]
            break
    _save_tool_insights(FLETCHER_INSIGHTS_FILE, insights)
    return jsonify({"ok": True})

@app.route("/admin/fletcher/insights/generate", methods=["POST"])
@role_required("superadmin")
def fletcher_insights_generate():
    hist = _load_history(FLETCHER_HISTORY_FILE, 20)
    latest = {}
    lf = os.path.join(DATA_DIR, "fetcher_feed_latest.json")
    if os.path.exists(lf):
        with open(lf, encoding="utf-8") as fh:
            latest = json.load(fh)
    return _generate_tool_insights_persist(
        "Fletcher", "Feed-Fetcher", hist, latest, FLETCHER_INSIGHTS_FILE,
        extra_hint=(
            "Fletcher crawlt RSS/Atom-Feeds. Achte auf: Quellen mit dauerhaft 0 neuen "
            "Eintraegen (Feed tot?), sinkende Gesamtzahlen, wachsende Fehlerquoten."
        ),
    )

@app.route("/admin/frank/insights", methods=["GET"])
@role_required("superadmin")
def frank_insights_list():
    return jsonify(_load_tool_insights(FRANK_INSIGHTS_FILE))

@app.route("/admin/frank/insights/<insight_id>", methods=["POST"])
@role_required("superadmin")
def frank_insights_update(insight_id):
    insights = _load_tool_insights(FRANK_INSIGHTS_FILE)
    data = request.get_json(silent=True) or {}
    for item in insights:
        if item.get("id") == insight_id:
            if "status" in data:
                item["status"] = data["status"]
            break
    _save_tool_insights(FRANK_INSIGHTS_FILE, insights)
    return jsonify({"ok": True})

@app.route("/admin/frank/insights/generate", methods=["POST"])
@role_required("superadmin")
def frank_insights_generate():
    hist = _load_history(FRANK_HISTORY_FILE, 20)
    latest = {}
    lf = os.path.join(DATA_DIR, "fetcher_scrape_latest.json")
    if os.path.exists(lf):
        with open(lf, encoding="utf-8") as fh:
            latest = json.load(fh)
    return _generate_tool_insights_persist(
        "Frank", "Scrape-Fetcher", hist, latest, FRANK_INSIGHTS_FILE,
        extra_hint=(
            "Frank scrapet HTML-Endpunkte mit CSS-Selektoren. Achte auf: Endpunkte mit 0 "
            "neuen Links (Selektor veraltet?), steigende Fehlerrate, strukturelle Muster."
        ),
    )

@app.route("/admin/fred/insights", methods=["GET"])
@role_required("superadmin")
def fred_insights_list():
    return jsonify(_load_tool_insights(FRED_INSIGHTS_FILE))

@app.route("/admin/fred/insights/<insight_id>", methods=["POST"])
@role_required("superadmin")
def fred_insights_update(insight_id):
    insights = _load_tool_insights(FRED_INSIGHTS_FILE)
    data = request.get_json(silent=True) or {}
    for item in insights:
        if item.get("id") == insight_id:
            if "status" in data:
                item["status"] = data["status"]
            break
    _save_tool_insights(FRED_INSIGHTS_FILE, insights)
    return jsonify({"ok": True})

@app.route("/admin/fred/insights/generate", methods=["POST"])
@role_required("superadmin")
def fred_insights_generate():
    hist = _load_history(FRED_HISTORY_FILE, 20)
    return _generate_tool_insights_persist(
        "Fred", "Feed-KI-Analyst", hist, hist[0] if hist else {}, FRED_INSIGHTS_FILE,
        extra_hint=(
            "Fred wertet Feed-Eintraege aus. Achte auf: sinkende Trefferquoten (Feeds liefern "
            "weniger Relevantes), auffaellige Fehlermuster die auf kaputte Endpoints hinweisen "
            "(Maja pflegt die Feed-Endpoints — konkrete Quellen nennen!), Trends in den Kategorien "
            "der gefundenen Eintraege. Wenn bestimmte Quellen dauerhaft 0 Eintraege liefern: "
            "benennen, da sie Majas Endpoint-Pflege benoetigen."
        ),
    )

@app.route("/admin/finn/insights", methods=["GET"])
@role_required("superadmin")
def finn_insights_list():
    return jsonify(_load_tool_insights(FINN_INSIGHTS_FILE))

@app.route("/admin/finn/insights/<insight_id>", methods=["POST"])
@role_required("superadmin")
def finn_insights_update(insight_id):
    insights = _load_tool_insights(FINN_INSIGHTS_FILE)
    data = request.get_json(silent=True) or {}
    for item in insights:
        if item.get("id") == insight_id:
            if "status" in data:
                item["status"] = data["status"]
            break
    _save_tool_insights(FINN_INSIGHTS_FILE, insights)
    return jsonify({"ok": True})

@app.route("/admin/finn/insights/generate", methods=["POST"])
@role_required("superadmin")
def finn_insights_generate():
    hist = _load_history(FINN_HISTORY_FILE, 20)
    return _generate_tool_insights_persist(
        "Finn", "Scrape-KI-Analyst", hist, hist[0] if hist else {}, FINN_INSIGHTS_FILE,
        extra_hint=(
            "Finn analysiert gescrapte HTML-Inhalte. Achte auf: Endpunkte mit dauerhaft 0 neuen "
            "Links (Selektor veraltet, Frank oder Sol benoetigen Anpassung), steigende Fehlerrate "
            "bei bestimmten Quellen (Maja pflegt Scraping-Endpoints — konkrete Quellen nennen!), "
            "Muster in den gefundenen Link-Typen oder Kategorien."
        ),
    )

@app.route("/admin/mats/insights", methods=["GET"])
@role_required("superadmin")
def mats_insights_list():
    return jsonify(_load_tool_insights(MATS_INSIGHTS_FILE))

@app.route("/admin/mats/insights/<insight_id>", methods=["POST"])
@role_required("superadmin")
def mats_insights_update(insight_id):
    insights = _load_tool_insights(MATS_INSIGHTS_FILE)
    data = request.get_json(silent=True) or {}
    for item in insights:
        if item.get("id") == insight_id:
            if "status" in data:
                item["status"] = data["status"]
            break
    _save_tool_insights(MATS_INSIGHTS_FILE, insights)
    return jsonify({"ok": True})

@app.route("/admin/mats/insights/generate", methods=["POST"])
@role_required("superadmin")
def mats_insights_generate():
    hist = _load_history(MATS_HISTORY_FILE, 20)
    return _generate_tool_insights_persist(
        "Mats", "PDF-Verarbeitungs-Agent", hist, hist[0] if hist else {}, MATS_INSIGHTS_FILE,
        extra_hint=(
            "Mats verarbeitet PDF-Quellen, deren Endpoints von Maja gepflegt werden. "
            "Wenn bestimmte Quellen dauerhaft Fehler liefern oder 0 PDFs finden: diese Quellen "
            "explizit benennen — Maja muss die Endpoints korrigieren. Achte auf: "
            "Quellen mit wachsender Fehlerquote ueber mehrere Laeufe, PDF-Quellen die "
            "konsistent nichts liefern (tote Endpoints?), auffaellige Abweichungen im "
            "Seitenvolumen (z.B. ploeztlich viel mehr oder weniger PDFs als sonst)."
        ),
    )

@app.route("/admin/lena/insights", methods=["GET"])
@role_required("superadmin")
def lena_insights_list():
    return jsonify(_load_tool_insights(LENA_INSIGHTS_FILE))

@app.route("/admin/lena/insights/<insight_id>", methods=["POST"])
@role_required("superadmin")
def lena_insights_update(insight_id):
    insights = _load_tool_insights(LENA_INSIGHTS_FILE)
    data = request.get_json(silent=True) or {}
    for item in insights:
        if item.get("id") == insight_id:
            if "status" in data:
                item["status"] = data["status"]
            break
    _save_tool_insights(LENA_INSIGHTS_FILE, insights)
    return jsonify({"ok": True})

@app.route("/admin/lena/insights/generate", methods=["POST"])
@role_required("superadmin")
def lena_insights_generate():
    hist = _load_history(LENA_HISTORY_FILE, 20)
    return _generate_tool_insights_persist(
        "Lena", "Such-Agent", hist, hist[0] if hist else {}, LENA_INSIGHTS_FILE,
        extra_hint=(
            "Lena durchsucht Webseiten nach neuen Inhalten. Achte auf: Quellen die "
            "konsistent wenig oder nichts liefern (Suchstrategie veraltet? Endpoint "
            "von Maja zu korrigieren?), Muster in den Suchergebnissen, auffaellige "
            "Abweichungen zwischen Laeufen. Konkrete Quellen-Kuerzel benennen."
        ),
    )

def _generate_tool_insights_persist(agent_name, agent_role, history, latest_run, insights_file, extra_hint=""):
    result = _generate_tool_insights(agent_name, agent_role, history, latest_run, extra_hint)
    resp_data = result.get_json() if hasattr(result, 'get_json') else {}
    if resp_data.get("ok") and resp_data.get("insights"):
        existing = _load_tool_insights(insights_file)
        run_at = _now_berlin()
        saved = 0
        for p in resp_data["insights"]:
            entry = {
                "id":          str(uuid.uuid4()),
                "run_at":      run_at,
                "category":    p.get("category", "Sonstiges"),
                "title":       p.get("title", "")[:120],
                "description": p.get("description", ""),
                "status":      "offen",
            }
            existing.insert(0, entry)
            saved += 1
        _save_tool_insights(insights_file, existing[:50])
        return jsonify({"ok": True, "saved": saved})
    return result

def _generate_tool_insights(agent_name, agent_role, history, latest_run, extra_hint=""):
    import anthropic as _ant
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        cfg = {}
        cfg_path = os.path.join(os.path.dirname(__file__), "agent_configs.json")
        if os.path.exists(cfg_path):
            with open(cfg_path, encoding="utf-8") as fh:
                cfg = json.load(fh)
        api_key = cfg.get("anthropic_api_key", "")
    if not api_key:
        return jsonify({"ok": False, "error": "Kein API-Key konfiguriert"}), 500

    hist_summary = json.dumps(history[:10], ensure_ascii=False, indent=2)
    latest_summary = json.dumps(
        {k: v for k, v in (latest_run or {}).items()
         if k not in ("candidates", "crawl_receipt", "results")},
        ensure_ascii=False, indent=2,
    )

    lines = [
        "Du analysierst die Performance-Daten von " + agent_name + ", dem " + agent_role,
        "des Branchenradar Gesundheitswesen.",
        "",
        "Letzte 10 Laeufe (History):",
        hist_summary,
        "",
        "Letzter Lauf Detail:",
        latest_summary,
        "",
        extra_hint,
        "",
        "Analysiere die Daten und leite daraus konkrete, systemische Erkenntnisse ab.",
        "Fokus: Muster ueber mehrere Laeufe, nicht Einzelereignisse.",
        "",
        'Antworte NUR mit einem JSON-Array, ohne Erklaerung:',
        '[',
        '  {',
        '    "category": "Effizienz | Qualitaet | Fehler | Trend",',
        '    "title": "Kurzer Titel (max 60 Zeichen)",',
        '    "description": "Konkrete Beschreibung (2-3 Saetze)"',
        '  }',
        ']',
        "",
        "Maximal 4 Vorschlaege. Nur wenn du wirklich etwas Konkretes siehst.",
    ]
    prompt = chr(10).join(lines)

    try:
        client = _ant.Anthropic(api_key=api_key)
        msg = client.messages.create(
            model="claude-haiku-4-5",
            max_tokens=1024,
            messages=[{"role": "user", "content": prompt}],
        )
        raw = msg.content[0].text if msg.content else "[]"
        m = re.search(r"\[.*\]", raw, re.DOTALL)
        proposals = json.loads(m.group(0)) if m else []
        return jsonify({"ok": True, "insights": proposals})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

NILS_INSIGHTS_FILE   = os.path.join(DATA_DIR, "nils_insights.json")

@app.route("/admin/nils/insights")
@role_required("superadmin")
def nils_insights():
    if not os.path.exists(NILS_INSIGHTS_FILE):
        return jsonify([])
    with open(NILS_INSIGHTS_FILE, encoding="utf-8") as f:
        return jsonify(json.load(f))

@app.route("/admin/nils/insights/<insight_id>", methods=["POST"])
@role_required("superadmin")
def nils_insights_update(insight_id):
    if not os.path.exists(NILS_INSIGHTS_FILE):
        return jsonify({"ok": False}), 404
    with open(NILS_INSIGHTS_FILE, encoding="utf-8") as f:
        insights = json.load(f)
    data = request.get_json(silent=True) or {}
    for item in insights:
        if item.get("id") == insight_id:
            if "status" in data:
                item["status"] = data["status"]
            break
    with open(NILS_INSIGHTS_FILE, "w", encoding="utf-8") as f:
        json.dump(insights, f, ensure_ascii=False, indent=2)
    return jsonify({"ok": True})

MAJA_INSIGHTS_FILE   = os.path.join(DATA_DIR, "maja_insights.json")

# ── APScheduler ───────────────────────────────────────────────────────────────
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

_scheduler = BackgroundScheduler(timezone="Europe/Berlin")
_scheduler.start()

import fcntl as _fcntl
import contextlib as _contextlib

@_contextlib.contextmanager
def _job_lock(name):
    """File-based lock so only one gunicorn worker runs a given scheduled job."""
    lock_path = os.path.join(DATA_DIR, f".lock_{name}")
    with open(lock_path, "w") as _lf:
        try:
            _fcntl.flock(_lf, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
        except OSError:
            return  # another worker already holds the lock — skip silently
        try:
            yield
        finally:
            _fcntl.flock(_lf, _fcntl.LOCK_UN)

def _sol_scheduled_job():
    """Called by APScheduler or triggered after Nils/Maja — runs selector_finder."""
    import importlib.util, logging, sys
    log = logging.getLogger("sol_runner")
    finder_path = os.path.join(os.path.dirname(__file__), "selector_finder.py")
    if not os.path.exists(finder_path):
        log.error("selector_finder.py not found at %s", finder_path)
        return
    try:
        spec = importlib.util.spec_from_file_location("selector_finder", finder_path)
        mod  = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        cfg = load_agent_configs()
        sol = cfg.get("agents", {}).get("sol_selector", {})
        mod.run(
            timeout=int(sol.get("timeout", 8)),
            min_links=int(sol.get("min_links", 3)),
            max_per_run=int(sol.get("max_per_run", 30)),
        )
        log.info("Sol scheduled run completed")
    except Exception as e:
        log.error("Sol scheduled run failed: %s", e)

def _apply_sol_schedule(cfg):
    """Register/replace APScheduler job for Sol based on schedule config."""
    from apscheduler.triggers.interval import IntervalTrigger
    sol = cfg.get("agents", {}).get("sol_selector", {})
    job_id = "sol_scheduled"
    try:
        _scheduler.remove_job(job_id)
    except Exception:
        pass
    if not sol.get("schedule_enabled"):
        return
    trigger_mode = sol.get("trigger_mode", "after_nils")
    if trigger_mode != "standalone":
        return  # triggered by Nils or Maja — no own schedule
    interval_days = int(sol.get("interval_days") or 7)
    time_str      = sol.get("schedule_time", "06:00")
    last_run      = _last_run_from_history(SOL_HISTORY_FILE)
    start_d       = _make_interval_start(time_str, interval_days, last_run_at=last_run)
    _scheduler.add_job(
        _sol_scheduled_job,
        IntervalTrigger(days=interval_days, start_date=start_d),
        id=job_id, replace_existing=True,
    )

def _maja_scheduled_job():
    """Called by APScheduler on schedule."""
    import maja_runner
    cfg     = load_agent_configs()
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        return
    maja_cfg = cfg.get("agents", {}).get("source_maintenance", {})
    model    = maja_cfg.get("maja_model", "claude-haiku-4-5-20251001")
    try:
        maja_runner.run(maja_cfg, api_key, model=model)
        # Trigger Sol if configured to run after Maja
        try:
            _cfg_sol = load_agent_configs()
            _sol = _cfg_sol.get("agents", {}).get("sol_selector", {})
            if _sol.get("schedule_enabled") and _sol.get("trigger_mode") == "after_maja":
                import threading as _thr_sol
                _thr_sol.Thread(target=_sol_scheduled_job, daemon=True).start()
                import logging; logging.getLogger("scheduler").info("Sol triggered after Maja")
        except Exception as _se:
            import logging; logging.getLogger("scheduler").error("Failed to trigger Sol after Maja: %s", _se)
    except Exception as _e:
        import logging; logging.getLogger("scheduler").error("Maja scheduled run error: %s", _e)
    finally:
        try:
            _send_monthly_report()
        except Exception:
            import logging; logging.getLogger("scheduler").exception("Monatsreport fehlgeschlagen")

def _apply_maja_schedule(cfg):
    """Read schedule config and register/replace the APScheduler job."""
    maja = cfg.get("agents", {}).get("source_maintenance", {})
    job_id = "maja_scheduled"
    _scheduler.remove_job(job_id) if _scheduler.get_job(job_id) else None
    if not maja.get("schedule_enabled"):
        return
    # "after_nils" mode: no own schedule — triggered by _nils_scheduled_job
    if maja.get("trigger_mode") == "after_nils":
        return
    interval_days = int(maja.get("interval_days") or 30)
    s_time = maja.get("schedule_time", "08:00")
    try:
        hour, minute = s_time.split(":")
    except Exception:
        hour, minute = "8", "0"
    from apscheduler.triggers.interval import IntervalTrigger as _MajaIT
    import datetime as _dt3
    next_date_str = maja.get("next_run_date", "")
    try:
        _msd = _dt3.datetime.strptime(next_date_str, "%Y-%m-%d").replace(
            hour=int(hour), minute=int(minute), second=0)
    except Exception:
        _last = _last_run_from_history(MAJA_HISTORY_FILE)
        _msd = _make_interval_start(s_time, interval_days, last_run_at=_last)
    _scheduler.add_job(_maja_scheduled_job, _MajaIT(days=interval_days, start_date=_msd),
                       id=job_id, replace_existing=True)

def _nils_scheduled_job():
    """Called by APScheduler — runs nils_runner.py for automated source research."""
    import importlib.util, logging, sys
    log = logging.getLogger("nils_runner")
    with _job_lock("nils"):
        _nils_scheduled_job_inner(log)

def _nils_scheduled_job_inner(log):
    import sys
    runner_path = os.path.join(os.path.dirname(__file__), "nils_runner.py")
    if not os.path.exists(runner_path):
        log.error("nils_runner.py not found at %s", runner_path)
        return
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        log.warning("ANTHROPIC_API_KEY not set — skipping Nils run")
        return
    # Ensure venv site-packages are on path (anthropic package lives there)
    venv_site = os.path.join(os.path.dirname(sys.executable), "..", "lib")
    try:
        import glob as _glob
        sp = _glob.glob(os.path.join(venv_site, "python*/site-packages"))
        for p in sp:
            if p not in sys.path:
                sys.path.insert(0, p)
    except Exception:
        pass
    try:
        spec = importlib.util.spec_from_file_location("nils_runner", runner_path)
        mod  = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.run()
        log.info("Nils scheduled run completed")
        # Trigger Maya if she is configured to run after Nils
        try:
            _cfg2 = load_agent_configs()
            _maja = _cfg2.get("agents", {}).get("source_maintenance", {})
            if _maja.get("schedule_enabled") and _maja.get("trigger_mode") == "after_nils":
                import threading as _thr
                _t = _thr.Thread(target=_maja_scheduled_job, daemon=True)
                _t.start()
                log.info("Maya triggered after Nils completion")
        except Exception as _me:
            log.error("Failed to trigger Maya after Nils: %s", _me)
        # Trigger Sol if configured to run after Nils
        try:
            _cfg3 = load_agent_configs()
            _sol = _cfg3.get("agents", {}).get("sol_selector", {})
            if _sol.get("schedule_enabled") and _sol.get("trigger_mode") == "after_nils":
                import threading as _thr2
                _t2 = _thr2.Thread(target=_sol_scheduled_job, daemon=True)
                _t2.start()
                log.info("Sol triggered after Nils completion")
        except Exception as _se:
            log.error("Failed to trigger Sol after Nils: %s", _se)
        # Trigger Mats if configured to run after Nils
        try:
            _cfg4 = load_agent_configs()
            _mats = _cfg4.get("agents", {}).get("pdf", {})
            if _mats.get("schedule_enabled") and _mats.get("trigger_mode") == "after_nils":
                import threading as _thr3
                _thr3.Thread(target=_mats_scheduled_job, daemon=True).start()
                log.info("Mats triggered after Nils completion")
        except Exception as _matsE:
            log.error("Failed to trigger Mats after Nils: %s", _matsE)
        # Trigger Lena if configured to run after Nils
        try:
            _cfg5 = load_agent_configs()
            _lena = _cfg5.get("agents", {}).get("search", {})
            if _lena.get("schedule_enabled") and _lena.get("trigger_mode") == "after_nils":
                import threading as _thr4
                _thr4.Thread(target=_lena_scheduled_job, daemon=True).start()
                log.info("Lena triggered after Nils completion")
        except Exception as _lenaE:
            log.error("Failed to trigger Lena after Nils: %s", _lenaE)
    except Exception as e:
        log.error("Nils scheduled run failed: %s", e)
        try:
            _send_monthly_report()
        except Exception:
            log.exception("Monatsreport fehlgeschlagen")

def _apply_nils_schedule(cfg):
    """Register/replace APScheduler job for Nils: first Monday of each month at 05:00."""
    nils = cfg.get("agents", {}).get("source_research", {})
    job_id = "nils_scheduled"
    _scheduler.remove_job(job_id) if _scheduler.get_job(job_id) else None
    if not nils.get("schedule_enabled"):
        return
    # First Monday of month: day 1–7, day_of_week=mon
    _scheduler.add_job(
        _nils_scheduled_job,
        CronTrigger(day="1-7", day_of_week="mon", hour=5, minute=0),
        id=job_id, replace_existing=True)
    import logging; logging.getLogger("scheduler").info(
        "Nils scheduled: first Monday of month at 05:00")



# Completion flags for "after_fred_and_finn" join logic
# {key: datetime of last completion}  — kept in memory, reset on restart
import datetime as _flag_dt
class _FileFlags:
    """Fertig-Meldungen der Agenten, prozessuebergreifend in einer Datei (2 Gunicorn-Worker)."""
    def __init__(self, path):
        self.path = path

    def _locked(self, fn):
        with open(self.path + ".lock", "w") as lf:
            _fcntl.flock(lf, _fcntl.LOCK_EX)
            try:
                try:
                    with open(self.path, encoding="utf-8") as f:
                        data = json.load(f)
                except (OSError, ValueError):
                    data = {}
                result = fn(data)
                with open(self.path, "w", encoding="utf-8") as f:
                    json.dump(data, f)
                return result
            finally:
                _fcntl.flock(lf, _fcntl.LOCK_UN)

    def __setitem__(self, key, value):
        self._locked(lambda d: d.__setitem__(key, value.isoformat()))

    def get(self, key, default=None):
        v = self._locked(lambda d: d.get(key))
        return _flag_dt.datetime.fromisoformat(v) if v else default

    def pop(self, key, default=None):
        self._locked(lambda d: d.pop(key, None))
        return default


_completion_flags = _FileFlags(os.path.join(DATA_DIR, "completion_flags.json"))
_COMPLETION_WINDOW_HOURS = 4  # both must finish within this window

def _mark_done(key):
    _completion_flags[key] = _flag_dt.datetime.now()

def _both_done(a, b):
    ta = _completion_flags.get(a)
    tb = _completion_flags.get(b)
    if not ta or not tb:
        return False
    return abs((ta - tb).total_seconds()) < _COMPLETION_WINDOW_HOURS * 3600

def _all_done(*keys):
    """Check that all keys are flagged and within the window of the first one."""
    times = [_completion_flags.get(k) for k in keys]
    if not all(times):
        return False
    t0 = times[0]
    return all(abs((t - t0).total_seconds()) < _COMPLETION_WINDOW_HOURS * 3600 for t in times[1:])

# ── Scheduling: Fletcher, Frank, Fred (feed-AI), Finn (scrape-AI), Theo, Ida ──

import threading as _sched_threading
import datetime as _sched_dt

def _make_interval_start(time_str, interval_days, last_run_at=None):
    """Return next start_date for an IntervalTrigger at time_str.

    If last_run_at (datetime or ISO string) is given, the ideal next run is
    last_run_at + interval_days.  If that moment is still in the future it is
    used directly.  If it has already passed, the next occurrence of time_str
    today-or-tomorrow is returned so the interval picks up without a long gap.
    """
    try:
        hour, minute = time_str.split(":")
    except Exception:
        hour, minute = "6", "0"
    now = _sched_dt.datetime.now()
    if last_run_at is not None:
        try:
            if isinstance(last_run_at, str):
                last_run_at = _sched_dt.datetime.strptime(
                    last_run_at[:19], "%Y-%m-%d %H:%M:%S")
            ideal = last_run_at + _sched_dt.timedelta(days=interval_days)
            ideal = ideal.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)
            if ideal > now:
                return ideal
        except Exception:
            pass
    cand = now.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)
    if cand <= now:
        cand += _sched_dt.timedelta(days=1)
    return cand


def _last_run_from_history(history_file):
    """Return the most recent run_at string from a history JSON file, or None."""
    try:
        if not os.path.exists(history_file):
            return None
        with open(history_file, encoding="utf-8") as _f:
            entries = json.load(_f)
        if not entries:
            return None
        return entries[-1].get("run_at")
    except Exception:
        return None

def _run_fetcher(module_name, after_job_fn=None, label=""):
    """Import and run a fetcher module, then optionally trigger a follow-up job."""
    import importlib, logging
    log = logging.getLogger(label or module_name)
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    try:
        mod = importlib.import_module(module_name)
        importlib.reload(mod)
        mod.run()
        log.info("%s scheduled run completed", label)
    except Exception as e:
        log.error("%s scheduled run failed: %s", label, e)
        return
    if after_job_fn:
        try:
            cfg2 = load_agent_configs()
            t = _sched_threading.Thread(target=after_job_fn, daemon=True)
            t.start()
            log.info("%s triggered after %s", after_job_fn.__name__, label)
        except Exception as e2:
            log.error("Failed to trigger follow-up after %s: %s", label, e2)

def _run_ai_agent(runner_fn, label=""):
    """Run a Claude-backed agent function safely."""
    import logging
    log = logging.getLogger(label)
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        log.warning("ANTHROPIC_API_KEY not set — skipping %s", label)
        return
    try:
        runner_fn()
        log.info("%s completed", label)
    except Exception as e:
        log.error("%s failed: %s", label, e)

# ── Fred (feed AI) ────────────────────────────────────────────────────────────
def _fred_scheduled_job():
    def _run():
        import fred_runner
        fred_runner.run()
    _run_ai_agent(_run, "Fred")
    import logging; log = logging.getLogger("Fred")
    try:
        fred_status_path = os.path.join(DATA_DIR, "fred_status.json")
        _status_data = json.load(open(fred_status_path, encoding="utf-8")) if os.path.exists(fred_status_path) else {}
        _append_agent_history(FRED_HISTORY_FILE, {
            "run_at":          _now_berlin(),
            "candidates_in":   _status_data.get("candidates_in", 0),
            "signals_new":     _status_data.get("signals_new", 0),
            "cost_usd":        _status_data.get("cost_usd", 0),
        })
    except Exception as _he:
        log.error("Fred history write failed: %s", _he)
    _mark_done('fred')
    try:
        cfg2 = load_agent_configs()
        theo = cfg2.get("agents", {}).get("group", {})
        mode = theo.get("trigger_mode", "")
        if theo.get("schedule_enabled"):
            if mode == "after_fred_and_finn":
                if _both_done('fred', 'finn'):
                    _completion_flags.pop('fred', None); _completion_flags.pop('finn', None)
                    _sched_threading.Thread(target=_theo_scheduled_job, daemon=True).start()
                    log.info("Theo triggered — both Fred and Finn done")
            elif mode == "after_fred_finn_mats_lena":
                if _all_done('fred', 'finn', 'mats', 'lena'):
                    for _k in ('fred', 'finn', 'mats', 'lena'):
                        _completion_flags.pop(_k, None)
                    _sched_threading.Thread(target=_theo_scheduled_job, daemon=True).start()
                    log.info("Theo triggered — Fred+Finn+Mats+Lena all done")
                else:
                    log.info("Fred done, waiting for Finn+Mats+Lena before triggering Theo")
    except Exception as e:
        log.error("Join-check after Fred failed: %s", e)

# ── Finn (scrape AI) ──────────────────────────────────────────────────────────
def _finn_scheduled_job():
    def _run():
        import finn_runner
        finn_runner.run()
    _run_ai_agent(_run, "Finn")
    # After Finn: trigger Theo (after_finn or after_fred_and_finn join)
    import logging; log2 = logging.getLogger("Finn")
    try:
        finn_status_path = os.path.join(DATA_DIR, "finn_status.json")
        _status_data = json.load(open(finn_status_path, encoding="utf-8")) if os.path.exists(finn_status_path) else {}
        _append_agent_history(FINN_HISTORY_FILE, {
            "run_at":          _now_berlin(),
            "candidates_in":   _status_data.get("candidates_in", 0),
            "sources_checked": _status_data.get("sources_checked", 0),
            "signals_new":     _status_data.get("signals_new", 0),
            "cost_usd":        _status_data.get("cost_usd", 0),
        })
    except Exception as _he:
        log2.error("Finn history write failed: %s", _he)
    _mark_done('finn')
    try:
        cfg2 = load_agent_configs()
        theo = cfg2.get("agents", {}).get("group", {})
        mode = theo.get("trigger_mode", "")
        if theo.get("schedule_enabled"):
            if mode == "after_finn":
                _sched_threading.Thread(target=_theo_scheduled_job, daemon=True).start()
                log2.info("Theo triggered after Finn")
            elif mode == "after_fred_and_finn":
                if _both_done('fred', 'finn'):
                    _completion_flags.pop('fred', None); _completion_flags.pop('finn', None)
                    _sched_threading.Thread(target=_theo_scheduled_job, daemon=True).start()
                    log2.info("Theo triggered — both Fred and Finn done")
                else:
                    log2.info("Finn done, waiting for Fred before triggering Theo")
            elif mode == "after_fred_finn_mats_lena":
                if _all_done('fred', 'finn', 'mats', 'lena'):
                    for _k in ('fred', 'finn', 'mats', 'lena'):
                        _completion_flags.pop(_k, None)
                    _sched_threading.Thread(target=_theo_scheduled_job, daemon=True).start()
                    log2.info("Theo triggered — Fred+Finn+Mats+Lena all done")
                else:
                    log2.info("Finn done, waiting for Fred+Mats+Lena before triggering Theo")
    except Exception as e:
        log2.error("Join-check after Finn failed: %s", e)

# ── Fletcher ──────────────────────────────────────────────────────────────────
def _fletcher_scheduled_job():
    import logging, importlib
    log = logging.getLogger("Fletcher")
    with _job_lock("fletcher"):
        try:
            import fetcher_feed
            importlib.reload(fetcher_feed)
            fetcher_feed.run()
            log.info("Fletcher scheduled run completed")
        except Exception as e:
            log.error("Fletcher scheduled run failed: %s", e)
            _append_agent_history(FLETCHER_HISTORY_FILE, {
                "run_at": _now_berlin(),
                "error": str(e),
            })
            return
        try:
            _status_data = {}
            if os.path.exists(FETCHER_FEED_OUTPUT):
                _status_data = json.load(open(FETCHER_FEED_OUTPUT, encoding="utf-8"))
            _append_agent_history(FLETCHER_HISTORY_FILE, {
                "run_at": _now_berlin(),
                "new_entries_total": _status_data.get("new_entries_total", 0),
                "sources_checked":   _status_data.get("sources_checked", 0),
                "sources_ok":        _status_data.get("sources_ok", 0),
                "sources_error":     _status_data.get("sources_error", 0),
            })
        except Exception as e2:
            log.error("Fletcher history write failed: %s", e2)
        # Trigger Fred if configured after_fletcher
        try:
            cfg2 = load_agent_configs()
            fred = cfg2.get("agents", {}).get("feed", {})
            if fred.get("schedule_enabled") and fred.get("trigger_mode") == "after_fletcher":
                t = _sched_threading.Thread(target=_fred_scheduled_job, daemon=True)
                t.start()
                log.info("Fred triggered after Fletcher")
        except Exception as e:
            log.error("Failed to trigger Fred after Fletcher: %s", e)

def _apply_fletcher_schedule(cfg):
    fl = cfg.get("agents", {}).get("fletcher_feed", {})
    job_id = "fletcher_scheduled"
    _scheduler.remove_job(job_id) if _scheduler.get_job(job_id) else None
    if not fl.get("schedule_enabled"):
        return
    time_str = fl.get("schedule_time", "06:00")
    h, m = (time_str.split(":") + ["0"])[:2]
    _scheduler.add_job(_fletcher_scheduled_job,
                       CronTrigger(day_of_week="mon", hour=int(h), minute=int(m)),
                       id=job_id, replace_existing=True)
    import logging; logging.getLogger("scheduler").info(
        "Fletcher scheduled every Monday at %s", time_str)

# ── Frank ─────────────────────────────────────────────────────────────────────
def _frank_scheduled_job():
    import logging, importlib
    log = logging.getLogger("Frank")
    with _job_lock("frank"):
        try:
            import fetcher_scrape
            importlib.reload(fetcher_scrape)
            fetcher_scrape.run()
            log.info("Frank scheduled run completed")
        except Exception as e:
            log.error("Frank scheduled run failed: %s", e)
            _append_agent_history(FRANK_HISTORY_FILE, {
                "run_at": _now_berlin(),
                "error": str(e),
            })
            return
        try:
            _status_data = {}
            if os.path.exists(FETCHER_SCRAPE_OUTPUT):
                _status_data = json.load(open(FETCHER_SCRAPE_OUTPUT, encoding="utf-8"))
            _append_agent_history(FRANK_HISTORY_FILE, {
                "run_at": _now_berlin(),
                "new_entries_total": _status_data.get("new_entries_total", 0),
                "sources_checked":   _status_data.get("sources_checked", 0),
                "sources_ok":        _status_data.get("sources_ok", 0),
                "sources_error":     _status_data.get("sources_error", 0),
            })
        except Exception as e2:
            log.error("Frank history write failed: %s", e2)
        # Trigger Finn if configured after_frank
        try:
            cfg2 = load_agent_configs()
            finn = cfg2.get("agents", {}).get("scrape", {})
            if finn.get("schedule_enabled") and finn.get("trigger_mode") == "after_frank":
                t = _sched_threading.Thread(target=_finn_scheduled_job, daemon=True)
                t.start()
                log.info("Finn triggered after Frank")
        except Exception as e:
            log.error("Failed to trigger Finn after Frank: %s", e)

def _apply_frank_schedule(cfg):
    fr = cfg.get("agents", {}).get("frank_scrape", {})
    job_id = "frank_scheduled"
    _scheduler.remove_job(job_id) if _scheduler.get_job(job_id) else None
    if not fr.get("schedule_enabled"):
        return
    time_str = fr.get("schedule_time", "06:00")
    h, m = (time_str.split(":") + ["0"])[:2]
    _scheduler.add_job(_frank_scheduled_job,
                       CronTrigger(day_of_week="mon", hour=int(h), minute=int(m)),
                       id=job_id, replace_existing=True)
    import logging; logging.getLogger("scheduler").info(
        "Frank scheduled every Monday at %s", time_str)

# ── Mats (PDF-AI) ────────────────────────────────────────────────────────────
def _mats_scheduled_job():
    with _job_lock("mats"):
        def _run():
            import pdf_runner, importlib, logging
            log = logging.getLogger("Mats")
            api_key = os.environ.get("ANTHROPIC_API_KEY", "")
            if not api_key:
                log.warning("ANTHROPIC_API_KEY not set — skipping Mats")
                return
            try:
                importlib.reload(pdf_runner)
                pdf_runner.run()
                log.info("Mats scheduled run completed")
            except ImportError:
                log.warning("pdf_runner.py not found — skipping")
            except Exception as e:
                log.error("Mats scheduled run failed: %s", e)
        _run_ai_agent(_run, "Mats")
        import logging; log_m = logging.getLogger("Mats")
        _mark_done('mats')
        try:
            cfg2 = load_agent_configs()
            theo = cfg2.get("agents", {}).get("group", {})
            if theo.get("schedule_enabled") and theo.get("trigger_mode") == "after_fred_finn_mats_lena":
                if _all_done('fred', 'finn', 'mats', 'lena'):
                    for _k in ('fred', 'finn', 'mats', 'lena'):
                        _completion_flags.pop(_k, None)
                    _sched_threading.Thread(target=_theo_scheduled_job, daemon=True).start()
                    log_m.info("Theo triggered — Fred+Finn+Mats+Lena all done")
                else:
                    log_m.info("Mats done, waiting for remaining agents before triggering Theo")
        except Exception as e:
            log_m.error("Join-check after Mats failed: %s", e)

def _apply_pdf_schedule(cfg):
    pdf = cfg.get("agents", {}).get("pdf", {})
    job_id = "pdf_scheduled"
    _scheduler.remove_job(job_id) if _scheduler.get_job(job_id) else None
    if not pdf.get("schedule_enabled"):
        return
    if pdf.get("trigger_mode") in ("after_nils",):
        return  # triggered by predecessor, no own timer
    time_str = pdf.get("schedule_time", "07:00")
    h, m = (time_str.split(":") + ["0"])[:2]
    _scheduler.add_job(_mats_scheduled_job,
                       CronTrigger(day_of_week="mon", hour=int(h), minute=int(m)),
                       id=job_id, replace_existing=True)
    import logging; logging.getLogger("scheduler").info(
        "Mats (pdf) scheduled every Monday at %s", time_str)

# ── Lena (Search-AI) ─────────────────────────────────────────────────────────
def _lena_scheduled_job():
    with _job_lock("lena"):
        def _run():
            import search_runner, importlib, logging
            log = logging.getLogger("Lena")
            api_key = os.environ.get("ANTHROPIC_API_KEY", "")
            if not api_key:
                log.warning("ANTHROPIC_API_KEY not set — skipping Lena")
                return
            try:
                importlib.reload(search_runner)
                search_runner.run()
                log.info("Lena scheduled run completed")
            except ImportError:
                log.warning("search_runner.py not found — skipping")
            except Exception as e:
                log.error("Lena scheduled run failed: %s", e)
        _run_ai_agent(_run, "Lena")
        import logging; log_l = logging.getLogger("Lena")
        _mark_done('lena')
        try:
            cfg2 = load_agent_configs()
            theo = cfg2.get("agents", {}).get("group", {})
            if theo.get("schedule_enabled") and theo.get("trigger_mode") == "after_fred_finn_mats_lena":
                if _all_done('fred', 'finn', 'mats', 'lena'):
                    for _k in ('fred', 'finn', 'mats', 'lena'):
                        _completion_flags.pop(_k, None)
                    _sched_threading.Thread(target=_theo_scheduled_job, daemon=True).start()
                    log_l.info("Theo triggered — Fred+Finn+Mats+Lena all done")
                else:
                    log_l.info("Lena done, waiting for remaining agents before triggering Theo")
        except Exception as e:
            log_l.error("Join-check after Lena failed: %s", e)

def _apply_search_schedule(cfg):
    search = cfg.get("agents", {}).get("search", {})
    job_id = "search_scheduled"
    _scheduler.remove_job(job_id) if _scheduler.get_job(job_id) else None
    if not search.get("schedule_enabled"):
        return
    if search.get("trigger_mode") in ("after_nils",):
        return  # triggered by predecessor, no own timer
    time_str = search.get("schedule_time", "07:30")
    h, m = (time_str.split(":") + ["0"])[:2]
    _scheduler.add_job(_lena_scheduled_job,
                       CronTrigger(day_of_week="mon", hour=int(h), minute=int(m)),
                       id=job_id, replace_existing=True)
    import logging; logging.getLogger("scheduler").info(
        "Lena (search) scheduled every Monday at %s", time_str)

# ── Theo ──────────────────────────────────────────────────────────────────────
def _theo_scheduled_job():
    import logging
    log = logging.getLogger("Theo")
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        log.warning("ANTHROPIC_API_KEY not set — skipping Theo")
        return
    try:
        from theo_runner import run as theo_run
        cfg = load_agent_configs()
        theo_run(cfg.get("agents", {}).get("group", {}), api_key)
        log.info("Theo scheduled run completed")
    except ImportError:
        # Fall back to the existing /admin/theo/run logic via internal call
        log.warning("theo_runner.py not found — skipping")
        return
    except Exception as e:
        log.error("Theo scheduled run failed: %s", e)
        return
    # Trigger Ida if configured after_theo
    try:
        cfg2 = load_agent_configs()
        ida = cfg2.get("agents", {}).get("bewertung", {})
        if ida.get("schedule_enabled") and ida.get("trigger_mode") == "after_theo":
            t = _sched_threading.Thread(target=_ida_scheduled_job, daemon=True)
            t.start()
            log.info("Ida triggered after Theo")
    except Exception as e:
        log.error("Failed to trigger Ida after Theo: %s", e)

def _apply_theo_schedule(cfg):
    th = cfg.get("agents", {}).get("group", {})
    job_id = "theo_scheduled"
    _scheduler.remove_job(job_id) if _scheduler.get_job(job_id) else None
    if not th.get("schedule_enabled"):
        return
    if th.get("trigger_mode") in ("after_finn", "after_fletcher", "after_frank",
                                   "after_fred_and_finn", "after_fred_finn_mats_lena"):
        return  # triggered by predecessor, no own timer
    from apscheduler.triggers.interval import IntervalTrigger as _IT
    days = int(th.get("interval_days") or 7)
    last_run = _last_run_from_history(THEO_HISTORY_FILE)
    start = _make_interval_start(th.get("schedule_time", "08:00"), days, last_run_at=last_run)
    _scheduler.add_job(_theo_scheduled_job, _IT(days=days, start_date=start),
                       id=job_id, replace_existing=True)

# ── Reports per Mail (Resend) ─────────────────────────────────────────────────
def _send_mail(subject, html_body, text_body):
    import requests
    key = os.environ.get("RESEND_API_KEY", "")
    to = os.environ.get("REPORT_MAIL_TO", "")
    if not key or not to:
        app.logger.warning("Report nicht gesendet: RESEND_API_KEY oder REPORT_MAIL_TO fehlt")
        return False
    sender = os.environ.get("REPORT_MAIL_FROM", "Ole & Joy <noreply@oleundjoy.de>")
    r = requests.post(
        "https://api.resend.com/emails",
        headers={"Authorization": "Bearer " + key},
        json={"from": sender, "to": [t.strip() for t in to.split(",") if t.strip()],
              "subject": subject, "html": html_body, "text": text_body},
        timeout=20,
    )
    if r.status_code >= 300:
        app.logger.error("Resend-Fehler %s: %s", r.status_code, r.text[:200])
        return False
    return True


def _report_entry(path, need_key=None):
    hist = _load_history(path, 5)
    for e in hist:
        if need_key is None or need_key in e:
            return e
    return None


def _report_age_hours(entry):
    try:
        t = datetime.strptime((entry.get("run_at") or "")[:16], "%Y-%m-%d %H:%M")
        return (datetime.now() - t).total_seconds() / 3600
    except Exception:
        return None


def _fmt_cost(entry):
    c = entry.get("total_cost_usd", entry.get("cost_usd")) or 0
    return float(c)


def _report_row(name, role, path, kind, window_h):
    need = "signals_new" if kind in ("lena", "mats") else None
    e = _report_entry(path, need)
    age = _report_age_hours(e) if e else None
    if e is None or age is None or age > window_h:
        return {"name": name, "role": role, "state": "nicht gelaufen", "level": 2,
                "detail": "Kein Lauf im aktuellen Durchgang", "cost": 0.0, "signals": 0}
    err = e.get("error")
    errs = e.get("errors") or []
    cost = _fmt_cost(e)
    signals = 0
    level = 0
    if kind == "fetch":
        checked = e.get("sources_checked", 0) or 0
        bad = e.get("sources_error", 0) or 0
        detail = "%s Quellen geprüft, %s erreichbar, %s Fehler, %s neue Einträge" % (
            checked, e.get("sources_ok", 0), bad, e.get("new_entries_total", 0))
        if checked and bad / checked > 0.5:
            level = 1
            detail += " (über die Hälfte nicht erreichbar)"
    elif kind in ("finn", "fred"):
        signals = e.get("signals_new", 0) or 0
        cand = e.get("candidates_in", 0) or 0
        detail = ("%s Kandidaten, %s neue Signale" % (cand, signals)) if cand else "Keine Kandidaten, Lauf übersprungen"
    elif kind == "mats":
        signals = e.get("signals_new", 0) or 0
        total = e.get("sources_checked", 0) or 0
        bad = e.get("sources_error", 0) or 0
        detail = "%s von %s Quellen erreichbar, %s neue PDFs gefunden, %s analysiert, %s neue Signale" % (
            e.get("sources_ok", 0), total, e.get("pdfs_new", 0), e.get("pdfs_fetched", 0), signals)
        if total and bad / total > 0.5:
            level = 1
            detail += " (über die Hälfte nicht erreichbar)"
        errs = []
    elif kind == "lena":
        signals = e.get("signals_new", 0) or 0
        detail = "%s Quellen, %s neue Signale" % (e.get("sources_checked", 0), signals)
        if e.get("note") and "Keine" in e.get("note", ""):
            detail = e["note"]
    elif kind == "theo":
        detail = "%s Signale verarbeitet, %s neue Gruppen" % (e.get("signals_processed", 0), e.get("groups_added", 0))
    elif kind == "ida":
        detail = "%s Signale bewertet, %s Gruppen zusammengeführt" % (e.get("finals_written", 0), e.get("groups_merged", 0))
    elif kind == "nils":
        detail = "%s auf %s Quellen, %s neu" % (e.get("sources_before", "?"), e.get("sources_after", "?"), e.get("new_sources", 0))
    elif kind == "maja":
        detail = "%s Quellen geprüft, %s Endpoints ergänzt" % (e.get("sources_total", 0), e.get("endpoints_added", 0))
    else:
        detail = ""
    if errs:
        level = max(level, 1)
        detail += ", %s Fehlermeldungen" % len(errs)
    if err:
        level = 2
        detail = "Fehler: %s" % str(err)[:160]
    state = {0: "OK", 1: "Warnung", 2: "Fehler"}[level]
    return {"name": name, "role": role, "state": state, "level": level,
            "detail": detail, "cost": cost, "signals": signals}


def _build_report(title, specs, window_h, extra_lines=None):
    import html as _html
    rows = [_report_row(n, r, p, k, window_h) for (n, r, p, k) in specs]
    bad = [r for r in rows if r["level"] >= 1]
    total_cost = sum(r["cost"] for r in rows)
    colors = {0: "#1f7a3d", 1: "#b7791f", 2: "#c0392b"}
    head = "%s: %s" % (title, "alles in Ordnung" if not bad else "%d Hinweis%s" % (len(bad), "" if len(bad) == 1 else "e"))
    tr = []
    txt = [head, ""]
    for r in rows:
        tr.append(
            "<tr><td style='padding:6px 10px;font-weight:600'>%s</td>"
            "<td style='padding:6px 10px;color:%s;font-weight:600'>%s</td>"
            "<td style='padding:6px 10px'>%s</td>"
            "<td style='padding:6px 10px;text-align:right'>%.2f $</td></tr>"
            % (_html.escape(r["name"]), colors[r["level"]], _html.escape(r["state"]), _html.escape(r["detail"]), r["cost"]))
        txt.append("%s (%s): %s. %s. %.2f $" % (r["name"], r["role"], r["state"], r["detail"], r["cost"]))
    extra = ""
    for line in (extra_lines or []):
        extra += "<p style='margin:12px 0 0'>%s</p>" % _html.escape(line)
        txt.append(line)
    txt.append("Kosten gesamt: %.2f $" % total_cost)
    html_body = (
        "<div style='font-family:Arial,sans-serif;font-size:14px;color:#222'>"
        "<h2 style='margin:0 0 12px'>%s</h2>"
        "<table style='border-collapse:collapse;width:100%%;max-width:760px'>"
        "<tr style='background:#f1ece4'><th style='text-align:left;padding:6px 10px'>Agent</th>"
        "<th style='text-align:left;padding:6px 10px'>Status</th>"
        "<th style='text-align:left;padding:6px 10px'>Ergebnis</th>"
        "<th style='text-align:right;padding:6px 10px'>Kosten</th></tr>%s</table>%s"
        "<p style='margin:12px 0 0'><b>Kosten gesamt: %.2f $</b></p></div>"
        % (_html.escape(head), "".join(tr), extra, total_cost))
    return head, html_body, "\n".join(txt), rows


def _weekly_report_parts():
    specs = [
        ("Frank", "Quellen abrufen (Scrape)", FRANK_HISTORY_FILE, "fetch"),
        ("Fletcher", "Quellen abrufen (Feed)", FLETCHER_HISTORY_FILE, "fetch"),
        ("Finn", "KI-Analyse Scrape", FINN_HISTORY_FILE, "finn"),
        ("Fred", "KI-Analyse Feed", FRED_HISTORY_FILE, "fred"),
        ("Mats", "PDF-Analyse", MATS_HISTORY_FILE, "mats"),
        ("Lena", "Websuche", LENA_HISTORY_FILE, "lena"),
        ("Theo", "Gruppierung", THEO_HISTORY_FILE, "theo"),
        ("Ida", "Bewertung", IDA_HISTORY_FILE, "ida"),
    ]
    _h, _html_b, _txt, rows = _build_report("Wochenreport", specs, 30)
    new_sig = sum(r["signals"] for r in rows)
    extra = ["Neue Signale aus Finn, Fred, Mats und Lena: %d." % new_sig]
    head, html_body, text_body, rows = _build_report("Wochenreport", specs, 30, extra)
    kw = datetime.now().isocalendar()[1]
    return "Ole & Joy Wochenreport KW%d: %s" % (kw, head.split(": ", 1)[1]), html_body, text_body


def _send_weekly_report():
    return _send_mail(*_weekly_report_parts())


def _monthly_report_parts():
    specs = [
        ("Nils", "Neue Quellen finden", NILS_HISTORY_FILE, "nils"),
        ("Maja", "Endpoints pflegen", MAJA_HISTORY_FILE, "maja"),
    ]
    head, html_body, text_body, rows = _build_report("Monatsreport", specs, 12)
    monat = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
             "September", "Oktober", "November", "Dezember"][datetime.now().month - 1]
    return ("Ole & Joy Monatsreport %s %d: %s" % (monat, datetime.now().year, head.split(": ", 1)[1]),
            html_body, text_body)


def _send_monthly_report():
    return _send_mail(*_monthly_report_parts())


@app.route("/admin/report/<kind>")
@role_required("superadmin")
def report_preview(kind):
    if kind not in ("weekly", "monthly"):
        abort(404)
    parts = _weekly_report_parts() if kind == "weekly" else _monthly_report_parts()
    if request.args.get("send") == "1":
        ok = _send_mail(*parts)
        return jsonify({"ok": ok, "subject": parts[0]})
    return parts[1]


# ── Ida ───────────────────────────────────────────────────────────────────────
def _ida_scheduled_job():
    import logging
    log = logging.getLogger("Ida")
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        log.warning("ANTHROPIC_API_KEY not set — skipping Ida")
        return
    try:
        with app.app_context():
            res = _ida_start(send_report=True)
            log.info("Ida gestartet: %s", res.get_json())
    except Exception as e:
        log.error("Ida scheduled run failed: %s", e)

def _apply_ida_schedule(cfg):
    ida = cfg.get("agents", {}).get("bewertung", {})
    job_id = "ida_scheduled"
    _scheduler.remove_job(job_id) if _scheduler.get_job(job_id) else None
    if not ida.get("schedule_enabled"):
        return
    if ida.get("trigger_mode") == "after_theo":
        return  # triggered by Theo, no own timer
    from apscheduler.triggers.interval import IntervalTrigger as _IT
    days = int(ida.get("interval_days") or 7)
    last_run = _last_run_from_history(IDA_HISTORY_FILE)
    start = _make_interval_start(ida.get("schedule_time", "08:00"), days, last_run_at=last_run)
    _scheduler.add_job(_ida_scheduled_job, _IT(days=days, start_date=start),
                       id=job_id, replace_existing=True)

# Apply schedule on startup
with app.app_context():
    try:
        _cfg0 = load_agent_configs()
        _apply_maja_schedule(_cfg0)
        _apply_nils_schedule(_cfg0)
        _apply_sol_schedule(_cfg0)
        _apply_pdf_schedule(_cfg0)
        _apply_search_schedule(_cfg0)
        _apply_fletcher_schedule(_cfg0)
        _apply_frank_schedule(_cfg0)
        _apply_theo_schedule(_cfg0)
        _apply_ida_schedule(_cfg0)
    except Exception:
        pass

@app.route("/admin/selector/run", methods=["POST"])
@role_required("superadmin")
def selector_run():
    import selector_finder
    cfg = load_agent_configs()
    sol = cfg.get("agents", {}).get("sol_selector", {})
    try:
        result = selector_finder.run(
            timeout=int(sol.get("timeout", 8)),
            min_links=int(sol.get("min_links", 3)),
            max_per_run=int(sol.get("max_per_run", 30)),
        )
        return jsonify({"ok": True, "result": result})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)})

@app.route("/admin/selector/status")
@role_required("admin", "superadmin")
def selector_status():
    if not os.path.exists(SELECTOR_STATUS_FILE):
        return jsonify({"exists": False})
    with open(SELECTOR_STATUS_FILE, encoding="utf-8") as f:
        data = json.load(f)
    return jsonify({
        "exists":             True,
        "run_at":             data.get("run_at", ""),
        "endpoints_checked":  data.get("endpoints_checked", 0),
        "updated":            data.get("updated", 0),
        "failed":             data.get("failed", 0),
        "remaining":          data.get("remaining", 0),
    })

_maja_running = False

@app.route("/admin/maja/run", methods=["POST"])
@role_required("superadmin")
def maja_run():
    global _maja_running
    if _maja_running:
        return jsonify({"ok": False, "error": "Maja läuft bereits."})
    import maja_runner, threading
    cfg     = load_agent_configs()
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        return jsonify({"ok": False, "error": "ANTHROPIC_API_KEY nicht gesetzt."})
    maja_cfg = cfg.get("agents", {}).get("source_maintenance", {})
    model    = maja_cfg.get("maja_model", "claude-haiku-4-5-20251001")

    from_idx = request.json.get("from_idx") if request.json else None
    to_idx   = request.json.get("to_idx")   if request.json else None

    def _run():
        global _maja_running
        _maja_running = True
        try:
            _save(MAJA_STATUS_FILE, {"running": True, "run_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
            maja_runner.run(maja_cfg, api_key, model=model, from_idx=from_idx, to_idx=to_idx)
        except Exception as e:
            import traceback, json as _json
            err = {"running": False, "run_at": __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                   "error": str(e), "traceback": traceback.format_exc()}
            with open(MAJA_STATUS_FILE, "w", encoding="utf-8") as f:
                _json.dump(err, f, ensure_ascii=False, indent=2)
            app.logger.error("Maja thread error: %s", traceback.format_exc())
        finally:
            _maja_running = False

    threading.Thread(target=_run, daemon=True).start()
    return jsonify({"ok": True, "started": True})

@app.route("/admin/maja/test", methods=["POST"])
@role_required("superadmin")
def maja_test():
    import maja_runner
    cfg     = load_agent_configs()
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        return jsonify({"ok": False, "error": "ANTHROPIC_API_KEY nicht gesetzt."})
    maja_cfg = cfg.get("agents", {}).get("source_maintenance", {})
    model    = maja_cfg.get("maja_model", "claude-haiku-4-5-20251001")
    try:
        result = maja_runner.test_run(maja_cfg, api_key, model=model)
        return jsonify({"ok": True, "result": result})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)})

@app.route("/admin/maja/status")
@role_required("admin", "superadmin")
def maja_status():
    job = _scheduler.get_job("maja_scheduled")
    next_run = job.next_run_time.strftime("%Y-%m-%d %H:%M") if job and job.next_run_time else None
    file_running = False
    data = {}
    if os.path.exists(MAJA_STATUS_FILE):
        try:
            with open(MAJA_STATUS_FILE, encoding="utf-8") as f:
                data = json.load(f)
            file_running = bool(data.get("running"))
        except Exception:
            pass
    if _maja_running or file_running:
        return jsonify({"exists": False, "running": True, "step": data.get("step", ""), "next_run": next_run})
    if not data:
        return jsonify({"exists": False, "running": False, "next_run": next_run})
    return jsonify({
        "exists":          True,
        "running":         False,
        "run_at":          data.get("run_at", ""),
        "sources_total":   data.get("sources_total", 0),
        "batches":         data.get("batches", 0),
        "endpoints_added": data.get("endpoints_added", 0),
        "errors":          data.get("errors", []),
        "next_run":        next_run,
    })

@app.route("/admin/maja/run-now", methods=["POST"])
@role_required("superadmin")
def maja_run_now():
    """Start a Maya automated run immediately in a background thread."""
    global _maja_running
    if _maja_running:
        return jsonify({"ok": False, "error": "Maja läuft bereits"}), 409
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        return jsonify({"ok": False, "error": "ANTHROPIC_API_KEY nicht gesetzt"}), 500
    import threading, logging
    log = logging.getLogger("maja_runner")
    cfg  = load_agent_configs()
    maja_cfg = cfg["agents"].get("source_maintenance", {})
    model    = maja_cfg.get("maja_model", "claude-haiku-4-5-20251001")
    from_idx = None
    to_idx   = None

    def _run():
        global _maja_running
        _maja_running = True
        try:
            _save(MAJA_STATUS_FILE, {"running": True, "run_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
            import maja_runner
            maja_runner.run(maja_cfg, api_key, model=model,
                            from_idx=from_idx, to_idx=to_idx)
            log.info("Maya run-now completed")
        except Exception as e:
            _save(MAJA_STATUS_FILE, {"running": False, "run_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "error": str(e)})
            log.error("Maya run-now failed: %s", e)
        finally:
            _maja_running = False

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return jsonify({"ok": True, "message": "Maya-Lauf gestartet"})

@app.route("/admin/maja/schedule", methods=["GET", "POST"])
@role_required("superadmin")
def maja_schedule():
    cfg  = load_agent_configs()
    maja = cfg["agents"].setdefault("source_maintenance", {})
    job  = _scheduler.get_job("maja_scheduled")
    next_run = job.next_run_time.strftime("%Y-%m-%d %H:%M") if job and job.next_run_time else None
    if request.method == "GET":
        return jsonify({
            "schedule_enabled": maja.get("schedule_enabled", False),
            "trigger_mode":     maja.get("trigger_mode", "interval"),
            "interval_days":    maja.get("interval_days", 30),
            "schedule_time":    maja.get("schedule_time", "08:00"),
            "next_run_date":    maja.get("next_run_date", ""),
            "maja_model":       maja.get("maja_model", "claude-haiku-4-5-20251001"),
            "cost_limit_usd":   maja.get("cost_limit_usd", 0),
            "cost_limit_rel":   maja.get("cost_limit_rel", 0),
            "next_run":         next_run,
        })
    body = request.get_json(silent=True) or {}
    maja["schedule_enabled"] = bool(body.get("schedule_enabled"))
    maja["trigger_mode"]     = body.get("trigger_mode", "interval")
    maja["interval_days"]    = int(body.get("interval_days", 30) or 30)
    maja["schedule_time"]    = body.get("schedule_time", "08:00")
    maja["next_run_date"]    = body.get("next_run_date", "")
    maja["maja_model"]       = body.get("maja_model", "claude-haiku-4-5-20251001")
    maja["cost_limit_usd"]   = float(body.get("cost_limit_usd", 0) or 0)
    maja["cost_limit_rel"]   = float(body.get("cost_limit_rel", 0) or 0)
    save_agent_configs(cfg)
    _apply_maja_schedule(cfg)
    job2 = _scheduler.get_job("maja_scheduled")
    next_run2 = job2.next_run_time.strftime("%Y-%m-%d %H:%M") if job2 and job2.next_run_time else None
    return jsonify({"ok": True, "next_run": next_run2})

def _maja_quality(sources):
    total = len(sources)
    with_ep   = sum(1 for s in sources if s.get("endpoints"))
    no_ep     = total - with_ep
    by_type   = {"feed": 0, "scrape": 0, "pdf": 0, "search": 0}
    validated = 0  # scrape endpoints with a selector (Sol confirmed)
    for s in sources:
        for ep in s.get("endpoints", []):
            t = ep.get("agent", "")
            if t in by_type:
                by_type[t] += 1
            if t == "scrape" and ep.get("selector"):
                validated += 1
    return {
        "total":     total,
        "with_ep":   with_ep,
        "no_ep":     no_ep,
        "pct":       round(with_ep / total * 100, 1) if total else 0,
        "by_type":   by_type,
        "validated": validated,
    }

@app.route("/admin/maja/insights")
@role_required("admin", "superadmin")
def maja_insights():
    if not os.path.exists(MAJA_INSIGHTS_FILE):
        return jsonify([])
    with open(MAJA_INSIGHTS_FILE, encoding="utf-8") as f:
        return jsonify(json.load(f))

@app.route("/admin/maja/insights/<insight_id>", methods=["POST"])
@role_required("admin", "superadmin")
def maja_insight_update(insight_id):
    if not os.path.exists(MAJA_INSIGHTS_FILE):
        return jsonify({"ok": False})
    with open(MAJA_INSIGHTS_FILE, encoding="utf-8") as f:
        insights = json.load(f)
    status = request.json.get("status") if request.json else None
    if status not in ("neu", "geprüft", "abgelehnt"):
        return jsonify({"ok": False, "error": "Ungültiger Status"})
    for item in insights:
        if item.get("id") == insight_id:
            item["status"] = status
            item["status_updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
            break
    with open(MAJA_INSIGHTS_FILE, "w", encoding="utf-8") as f:
        json.dump(insights, f, ensure_ascii=False, indent=2)
    return jsonify({"ok": True})

@app.route("/admin/maja/insights/bulk-archive", methods=["POST"])
@role_required("admin", "superadmin")
def maja_insights_bulk_archive():
    if not os.path.exists(MAJA_INSIGHTS_FILE):
        return jsonify({"ok": True, "archived": 0})
    with open(MAJA_INSIGHTS_FILE, encoding="utf-8") as f:
        insights = json.load(f)
    count = 0
    for item in insights:
        if item.get("status") not in ("abgelehnt",):
            item["status"] = "abgelehnt"
            item["status_updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
            count += 1
    with open(MAJA_INSIGHTS_FILE, "w", encoding="utf-8") as f:
        json.dump(insights, f, ensure_ascii=False, indent=2)
    return jsonify({"ok": True, "archived": count})

@app.route("/admin/maja/report")
@role_required("admin", "superadmin")
def maja_report():
    from datetime import datetime, timedelta, timezone
    sources = load_sources()
    quality = _maja_quality(sources)
    history = []
    if os.path.exists(MAJA_HISTORY_FILE):
        with open(MAJA_HISTORY_FILE, encoding="utf-8") as f:
            history = json.load(f)
    cutoff = datetime.now(timezone.utc) - timedelta(days=30)
    last_month_cost = 0.0
    for r in history:
        try:
            run_dt = datetime.fromisoformat(r.get("run_at","").replace("Z","+00:00"))
            if run_dt.tzinfo is None:
                run_dt = run_dt.replace(tzinfo=timezone.utc)
            if run_dt >= cutoff:
                last_month_cost += float(r.get("cost_usd") or 0)
        except Exception:
            pass
    costs = [float(r.get("cost_usd") or 0) for r in history if r.get("cost_usd") is not None]
    avg_cost = sum(costs) / len(costs) if costs else 0.0
    maja_cfg = {}
    maja_sched_file = os.path.join(DATA_DIR, "maja_schedule.json")
    if os.path.exists(maja_sched_file):
        with open(maja_sched_file, encoding="utf-8") as f:
            maja_cfg = json.load(f)
    trigger_mode = maja_cfg.get("trigger_mode", "interval")
    interval_days = int(maja_cfg.get("interval_days") or 30)
    enabled = bool(maja_cfg.get("enabled", False))
    if trigger_mode == "after_nils":
        nils_cfg = {}
        nils_sched_file = os.path.join(DATA_DIR, "nils_schedule.json")
        if os.path.exists(nils_sched_file):
            with open(nils_sched_file, encoding="utf-8") as f:
                nils_cfg = json.load(f)
        interval_days = int(nils_cfg.get("interval_days") or 7)
        enabled = bool(nils_cfg.get("enabled", False))
    runs_per_month = (30 / interval_days) if (enabled and interval_days > 0) else 0
    forecast_cost = avg_cost * runs_per_month
    return jsonify({
        "quality": quality,
        "history": history[:20],
        "last_month_cost": round(last_month_cost, 4),
        "forecast_cost": round(forecast_cost, 4),
        "avg_cost_per_run": round(avg_cost, 4),
        "schedule_interval_days": interval_days,
        "schedule_enabled": enabled,
        "trigger_mode": trigger_mode,
    })

@app.route("/admin/nils/report")
@role_required("superadmin")
def nils_report():
    history = []
    if os.path.exists(NILS_HISTORY_FILE):
        with open(NILS_HISTORY_FILE, encoding="utf-8") as f:
            history = json.load(f)
    sources = load_sources()
    total_sources = len(sources)
    # last-month cost (all runs in past 30 days)
    from datetime import datetime, timedelta, timezone
    cutoff = datetime.now(timezone.utc) - timedelta(days=30)
    last_month_cost = 0.0
    for r in history:
        try:
            run_dt = datetime.fromisoformat(r.get("run_at","").replace("Z","+00:00"))
            if run_dt.tzinfo is None:
                run_dt = run_dt.replace(tzinfo=timezone.utc)
            if run_dt >= cutoff:
                last_month_cost += float(r.get("cost_usd") or 0)
        except Exception:
            pass
    # avg cost per run (over all runs)
    costs = [float(r.get("cost_usd") or 0) for r in history if r.get("cost_usd") is not None]
    avg_cost = sum(costs) / len(costs) if costs else 0.0
    # schedule interval
    nils_cfg = {}
    nils_sched_file = os.path.join(DATA_DIR, "nils_schedule.json")
    if os.path.exists(nils_sched_file):
        with open(nils_sched_file, encoding="utf-8") as f:
            nils_cfg = json.load(f)
    interval_days = int(nils_cfg.get("interval_days") or 7)
    enabled = bool(nils_cfg.get("enabled", False))
    runs_per_month = (30 / interval_days) if (enabled and interval_days > 0) else 0
    forecast_cost = avg_cost * runs_per_month
    return jsonify({
        "history": history[:20],
        "total_sources": total_sources,
        "last_month_cost": round(last_month_cost, 4),
        "forecast_cost": round(forecast_cost, 4),
        "avg_cost_per_run": round(avg_cost, 4),
        "schedule_interval_days": interval_days,
        "schedule_enabled": enabled,
    })

@app.route("/admin/nils/report/add", methods=["POST"])
@role_required("superadmin")
def nils_report_add():
    """Manually add or update a Nils run entry (for manual/external KI runs)."""
    data = request.get_json(silent=True) or {}
    history = []
    if os.path.exists(NILS_HISTORY_FILE):
        with open(NILS_HISTORY_FILE, encoding="utf-8") as f:
            history = json.load(f)
    entry = {
        "run_at":         data.get("run_at", datetime.now().strftime("%Y-%m-%d %H:%M")),
        "model":          data.get("model", "—"),
        "sources_before": int(data.get("sources_before", 0)),
        "sources_after":  int(data.get("sources_after", 0)),
        "new_sources":    int(data.get("new_sources", 0)),
        "input_tokens":   int(data.get("input_tokens", 0)),
        "output_tokens":  int(data.get("output_tokens", 0)),
        "duration_s":     float(data.get("duration_s", 0)),
        "cost_usd":       float(data.get("cost_usd", 0)),
        "note":           data.get("note", ""),
    }
    history.insert(0, entry)
    history = history[:50]  # keep last 50
    with open(NILS_HISTORY_FILE, "w", encoding="utf-8") as f:
        import json as _json
        _json.dump(history, f, ensure_ascii=False, indent=2)
    return jsonify({"ok": True, "entry": entry})


@app.route("/admin/notifications")
@role_required("superadmin")
def notifications_list():
    notifs = load_notifications()
    unread = [n for n in notifs if not n.get("read")]
    return jsonify({"notifications": notifs[:50], "unread_count": len(unread)})

@app.route("/admin/notifications/read", methods=["POST"])
@role_required("superadmin")
def notifications_mark_read():
    data   = request.get_json(silent=True) or {}
    nid    = data.get("id")          # specific id, or None = mark all
    notifs = load_notifications()
    for n in notifs:
        if nid is None or n.get("id") == nid:
            n["read"] = True
    save_notifications(notifs)
    return jsonify({"ok": True})

# Global run-state for Nils (polled by frontend)
_nils_run_state = {"status": "idle", "message": "", "new_sources": 0, "started_at": None}

@app.route("/admin/nils/run-now", methods=["POST"])
@role_required("superadmin")
def nils_run_now():
    """Start a Nils run immediately in a background thread."""
    import threading, importlib.util, logging, sys as _sys
    log = logging.getLogger("nils_runner")
    runner_path = os.path.join(os.path.dirname(__file__), "nils_runner.py")
    if not os.path.exists(runner_path):
        return jsonify({"ok": False, "error": "nils_runner.py nicht gefunden"}), 500
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return jsonify({"ok": False, "error": "ANTHROPIC_API_KEY nicht gesetzt"}), 500

    import datetime as _dtnow
    _nils_run_state.update({"status": "running", "message": "Nils läuft …", "new_sources": 0,
                             "started_at": _dtnow.datetime.now().strftime("%H:%M:%S")})

    def _run():
        venv_site = os.path.join(os.path.dirname(_sys.executable), "..", "lib")
        try:
            import glob as _glob
            for p in _glob.glob(os.path.join(venv_site, "python*/site-packages")):
                if p not in _sys.path:
                    _sys.path.insert(0, p)
        except Exception:
            pass
        try:
            spec = importlib.util.spec_from_file_location("nils_runner", runner_path)
            mod  = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            result = mod.run()
            new_n = (result or {}).get("new_sources", 0) if isinstance(result, dict) else 0
            msg = f"Abgeschlossen — {new_n} neue Quelle{'n' if new_n != 1 else ''} gefunden" if new_n else "Abgeschlossen — keine neuen Quellen"
            _nils_run_state.update({"status": "done", "message": msg, "new_sources": new_n})
            log.info("Nils run-now completed: %s", msg)
            # Maya after_nils: only triggered by automatic Nils runs, not manual ones
        except Exception as e:
            _nils_run_state.update({"status": "error", "message": f"Fehler: {e}"})
            log.error("Nils run-now failed: %s", e)

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return jsonify({"ok": True, "message": "Nils-Lauf gestartet"})

@app.route("/admin/nils/run-status", methods=["GET"])
@role_required("superadmin")
def nils_run_status():
    return jsonify(_nils_run_state)

@app.route("/admin/nils/schedule", methods=["GET", "POST"])
@role_required("superadmin")
def nils_schedule():
    cfg = load_agent_configs()
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        nils = cfg.setdefault("agents", {}).setdefault("source_research", {})
        nils["schedule_enabled"] = bool(data.get("schedule_enabled", False))
        nils["interval_days"]    = int(data.get("interval_days", 7))
        nils["schedule_time"]    = data.get("schedule_time", "08:00")
        nils["next_run_date"]    = data.get("next_run_date", "")
        nils["nils_model"]       = data.get("nils_model", "claude-opus-4-8")
        nils["cost_limit_usd"]   = float(data.get("cost_limit_usd", 0) or 0)
        nils["cost_limit_rel"]   = float(data.get("cost_limit_rel", 0) or 0)
        save_agent_configs(cfg)
        _apply_nils_schedule(cfg)
        job_post = _scheduler.get_job("nils_scheduled")
        next_run_post = job_post.next_run_time.strftime("%Y-%m-%d %H:%M") if job_post and job_post.next_run_time else None
        return jsonify({"ok": True, "next_run": next_run_post})
    nils = cfg.get("agents", {}).get("source_research", {})
    # Next run time
    job = _scheduler.get_job("nils_scheduled")
    next_run = job.next_run_time.strftime("%Y-%m-%d %H:%M") if job and job.next_run_time else None
    return jsonify({
        "schedule_enabled": nils.get("schedule_enabled", False),
        "interval_days":    nils.get("interval_days", 7),
        "schedule_time":    nils.get("schedule_time", "08:00"),
        "next_run_date":    nils.get("next_run_date", ""),
        "nils_model":       nils.get("nils_model", "claude-opus-4-8"),
        "cost_limit_usd":   nils.get("cost_limit_usd", 0),
        "cost_limit_rel":   nils.get("cost_limit_rel", 0),
        "next_run":         next_run,
    })

@app.route("/admin/theo/report")
@role_required("superadmin")
def theo_report():
    matches = load_signal_matches()
    group_sizes = [1 + len(m.get("pairs", [])) for m in matches]
    groups = [s for s in group_sizes if s >= 2]
    singles = [s for s in group_sizes if s == 1]
    status = {}
    if os.path.exists(THEO_STATUS_FILE):
        with open(THEO_STATUS_FILE, encoding="utf-8") as f:
            status = json.load(f)
    theo_history = _load_history(THEO_HISTORY_FILE, dedup=True)
    return jsonify({
        "match_state": {
            "groups_total":   len(groups),
            "singles_total":  len(singles),
            "entries_total":  len(matches),
            "avg_group_size": round(sum(groups) / len(groups), 1) if groups else 0,
            "max_group_size": max(groups) if groups else 0,
        },
        "last_run": status,
        "history":  theo_history,
    })

@app.route("/admin/ida/report")
@role_required("superadmin")
def ida_report():
    final = load_signal_final().get("signals", [])
    priority = {"MUSS": 0, "SOLLTE": 0, "KANN": 0, "—": 0}
    rep_status = {"NEU": 0, "UPDATE": 0, "unverändert": 0}
    review_needed = 0
    for s in final:
        p = s.get("priority", "").strip()
        priority[p] = priority.get(p, 0) + 1
        st = s.get("status", "").strip()
        if st == "NEU":
            rep_status["NEU"] += 1
        elif st == "UPDATE":
            rep_status["UPDATE"] += 1
        else:
            rep_status["unverändert"] += 1
        if s.get("review_needed"):
            review_needed += 1
    status = {}
    if os.path.exists(IDA_STATUS_FILE):
        with open(IDA_STATUS_FILE, encoding="utf-8") as f:
            status = json.load(f)
    ida_history = _load(IDA_HISTORY_FILE) if os.path.exists(IDA_HISTORY_FILE) else []
    return jsonify({
        "signal_state": {
            "total":          len(final),
            "priority":       priority,
            "rep_status":     rep_status,
            "review_needed":  review_needed,
        },
        "last_run": status,
        "history":  ida_history,
    })

@app.route("/admin/fred/report")
@role_required("superadmin")
def fred_report():
    history = _load_history(FRED_HISTORY_FILE, dedup=True)
    last_run = {}
    if os.path.exists(FETCHER_FEED_OUTPUT):
        with open(FETCHER_FEED_OUTPUT, encoding="utf-8") as f:
            last_run = json.load(f)
    return jsonify({"last_run": last_run, "history": history[:10]})

@app.route("/admin/finn/report")
@role_required("superadmin")
def finn_report():
    history = _load_history(FINN_HISTORY_FILE, dedup=True)
    last_run = {}
    if os.path.exists(FETCHER_SCRAPE_OUTPUT):
        with open(FETCHER_SCRAPE_OUTPUT, encoding="utf-8") as f:
            last_run = json.load(f)
    return jsonify({"last_run": last_run, "history": history[:10]})

@app.route("/admin/mats/report")
@role_required("superadmin")
def mats_report():
    history = _load_history(MATS_HISTORY_FILE, dedup=True)
    last_run = {}
    mats_file = os.path.join(DATA_DIR, "pdf_runner_latest.json")
    if os.path.exists(mats_file):
        with open(mats_file, encoding="utf-8") as f:
            last_run = json.load(f)
    return jsonify({"last_run": last_run, "history": history[:10]})

@app.route("/admin/lena/report")
@role_required("superadmin")
def lena_report():
    history = _load_history(LENA_HISTORY_FILE, dedup=True)
    last_run = {}
    lena_file = os.path.join(DATA_DIR, "search_runner_latest.json")
    if os.path.exists(lena_file):
        with open(lena_file, encoding="utf-8") as f:
            last_run = json.load(f)
    return jsonify({"last_run": last_run, "history": history[:10]})

# ── Theo (group/match agent) ──────────────────────────────────────────────────

_theo_running = False
_theo_cancel  = False

THEO_STATUS_FILE = os.path.join(DATA_DIR, "theo_status.json")

THEO_HISTORY_FILE = os.path.join(DATA_DIR, "theo_history.json")
IDA_HISTORY_FILE  = os.path.join(DATA_DIR, "ida_history.json")
_AGENT_HISTORY_MAX = 10

def _now_berlin(fmt="%Y-%m-%d %H:%M"):
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Europe/Berlin")).strftime(fmt)
    except Exception:
        return datetime.now(timezone(timedelta(hours=1))).strftime(fmt)

def _append_agent_history(path, entry):
    try:
        hist = _load(path) if os.path.exists(path) else []
        if not isinstance(hist, list):
            hist = []
        hist.insert(0, entry)
        _save(path, hist[:_AGENT_HISTORY_MAX])
    except Exception:
        pass

_AGENT_MODEL_PRICES = {
    "claude-haiku-4-5-20251001": (1.0,  5.0),
    "claude-sonnet-4-6":         (3.0, 15.0),
    "claude-opus-4-8":           (5.0, 25.0),
}

def _agent_cost(model, in_tok, out_tok):
    p_in, p_out = _AGENT_MODEL_PRICES.get(model, (3.0, 15.0))
    return round((in_tok * p_in + out_tok * p_out) / 1_000_000, 4)

import threading as _full_run_threading
_full_run_lock   = _full_run_threading.Lock()
_full_run_active = False
_full_run_cancel = False
_full_run_state  = {}   # agent -> "running" | "done" | "error"

def _frs_set(agent, state):
    """Update a single agent's state in _full_run_state."""
    global _full_run_state
    _full_run_state = dict(_full_run_state)
    _full_run_state[agent] = state

@app.route("/admin/full-run", methods=["POST"])
@role_required("superadmin", "admin")
def full_run_start():
    global _full_run_active, _full_run_cancel, _full_run_state
    if _full_run_active:
        return jsonify({"ok": False, "error": "Lauf läuft bereits"}), 409
    _full_run_cancel = False
    _full_run_state  = {}

    def _wrap(name, fn):
        """Run fn, tracking state in _full_run_state."""
        def _inner():
            _frs_set(name, "running")
            try:
                fn()
                _frs_set(name, "done")
            except Exception as _e:
                _frs_set(name, "error")
                import logging
                logging.getLogger("full-run").error("%s fehlgeschlagen: %s", name, _e)
        return _inner

    def _do_full_run():
        global _full_run_active
        import logging
        log = logging.getLogger("full-run")
        log.info("Gesamtlauf gestartet: Fletcher, Frank, Mats, Lena parallel")
        # Reset join-flags so Theo triggers correctly
        for k in ('fred', 'finn', 'mats', 'lena'):
            _completion_flags.pop(k, None)
        threads = [
            _full_run_threading.Thread(target=_wrap("Fletcher", _fletcher_scheduled_job), daemon=True),
            _full_run_threading.Thread(target=_wrap("Frank",    _frank_scheduled_job),    daemon=True),
            _full_run_threading.Thread(target=_wrap("Mats",     _mats_scheduled_job),     daemon=True),
            _full_run_threading.Thread(target=_wrap("Lena",     _lena_scheduled_job),     daemon=True),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        log.info("Gesamtlauf abgeschlossen (Fletcher, Frank, Mats, Lena fertig)")
        _full_run_active = False

    with _full_run_lock:
        if _full_run_active:
            return jsonify({"ok": False, "error": "Lauf läuft bereits"}), 409
        _full_run_active = True

    _full_run_threading.Thread(target=_do_full_run, daemon=True).start()
    return jsonify({"ok": True})

@app.route("/admin/full-run/cancel", methods=["POST"])
@role_required("superadmin", "admin")
def full_run_cancel():
    global _full_run_cancel
    _full_run_cancel = True
    return jsonify({"ok": True})

@app.route("/admin/full-run/status", methods=["GET"])
@role_required("superadmin", "admin")
def full_run_status():
    # Also check whether Theo or Ida are still running (triggered by completion flags)
    state = dict(_full_run_state)
    if _theo_running:
        state.setdefault("Theo", "running")
    ida_run = globals().get("_ida_running", False)
    if ida_run:
        state.setdefault("Ida", "running")
    still_running = _full_run_active or _theo_running or bool(ida_run)
    return jsonify({"running": still_running, "agents": state})

@app.route("/admin/theo/run", methods=["POST"])
@role_required("superadmin")
def theo_run():
    global _theo_running, _theo_cancel
    if _theo_running:
        return jsonify({"ok": False, "error": "Theo läuft bereits."})
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        return jsonify({"ok": False, "error": "ANTHROPIC_API_KEY nicht gesetzt."})
    cfg      = load_agent_configs()
    theo_cfg = cfg.get("agents", {}).get("group", {})
    model    = theo_cfg.get("model", "claude-haiku-4-5-20251001")
    _theo_cancel = False

    import threading

    def _write_step(step):
        try:
            _save(THEO_STATUS_FILE, {"running": True, "step": step, "run_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
        except Exception:
            pass

    _THEO_MAX_COST = 1.0  # USD
    _theo_running = True  # vor Thread-Start setzen
    # Status-Datei sofort schreiben, damit andere Gunicorn-Worker sie sehen
    try:
        _save(THEO_STATUS_FILE, {"running": True, "step": "Theo wird gestartet…", "run_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
    except Exception:
        pass

    def _run():
        global _theo_running, _theo_cancel
        try:
            import anthropic, re as _re
            from datetime import datetime as _dt

            _write_step("Signale werden geladen…")
            signals  = load_signals()
            date_from = theo_cfg.get("date_from", "")
            date_to   = theo_cfg.get("date_to", "")
            if date_from:
                signals = [s for s in signals if s.get("date", "") >= date_from]
            if date_to:
                signals = [s for s in signals if s.get("date", "") <= date_to]

            if _theo_cancel:
                _save(THEO_STATUS_FILE, {"run_at": _dt.now().strftime("%Y-%m-%d %H:%M:%S"), "cancelled": True})
                return

            # Kostenschätzung vor API-Aufruf
            sig_list = "\n".join(
                f'- ID: {s["id"]} | Titel: {s.get("title","")} | Kategorie: {s.get("category","")} | Datum: {s.get("date","")}'
                for s in signals
            )
            est_in_tok = len(sig_list) // 4
            est_cost   = est_in_tok / 1_000_000 * 1.0 + 4096 / 1_000_000 * 5.0
            if est_cost > _THEO_MAX_COST:
                err = {"run_at": _dt.now().strftime("%Y-%m-%d %H:%M:%S"),
                       "error": f"Kostenlimit: Schätzung ${est_cost:.2f} > ${_THEO_MAX_COST:.2f} — Lauf abgebrochen"}
                _save(THEO_STATUS_FILE, err)
                _append_agent_history(THEO_HISTORY_FILE, err)
                return

            _write_step(f"{len(signals)} Signale geladen — Claude-API wird aufgerufen… (est. ${est_cost:.3f})")
            client   = anthropic.Anthropic(api_key=api_key)
            _auto_fmt = (
                "## Ausgabeformat (automatisierter Lauf)\n\n"
                "Antworte NUR mit einem JSON-Array. Jede Gruppe ist ein Array von Signal-IDs.\n"
                "Führe nur Gruppen mit ≥2 Signalen auf. Einzelne Signale weglassen.\n"
                "Beispiel: [[\"id1\",\"id2\"],[\"id3\",\"id4\",\"id5\"]]"
            )
            prompt = (
                f'{theo_cfg.get("persona","")}\n\n'
                f'{theo_cfg.get("method","")}\n\n'
                f'{_auto_fmt}\n\n'
                f'## Signale\n{sig_list}'
            )
            msg = client.messages.create(
                model=model, max_tokens=4096,
                messages=[{"role": "user", "content": prompt}]
            )

            if _theo_cancel:
                _save(THEO_STATUS_FILE, {"run_at": _dt.now().strftime("%Y-%m-%d %H:%M:%S"), "cancelled": True})
                return

            _write_step("Antwort verarbeiten — Gruppen werden geschrieben…")
            in_tok  = msg.usage.input_tokens  if msg.usage else 0
            out_tok = msg.usage.output_tokens if msg.usage else 0
            raw_text = msg.content[0].text if msg.content else "[]"
            # Robuster Parse: Markdown-Codeblöcke entfernen, dann Array extrahieren
            raw_text = _re.sub(r"```(?:json)?\s*", "", raw_text)
            _start = raw_text.find("[")
            _end   = raw_text.rfind("]")
            try:
                groups = json.loads(raw_text[_start:_end+1]) if _start != -1 and _end > _start else []
            except Exception:
                groups = []

            existing = load_signal_matches()
            existing_ids = {tuple(sorted([m.get("sig1","")] + [p.get("id","") for p in m.get("pairs",[])])) for m in existing}
            added = 0
            for g in groups:
                ids = g if isinstance(g, list) else g.get("ids", [])
                if len(ids) < 2:
                    continue
                key = tuple(sorted(ids))
                if key in existing_ids:
                    continue
                existing.append({
                    "id":    str(__import__("uuid").uuid4()),
                    "sig1":  ids[0],
                    "pairs": [{"id": i, "type": "ähnlich"} for i in ids[1:]]
                })
                existing_ids.add(key)
                added += 1
            save_signal_matches(existing)
            status = {
                "running":           False,
                "run_at":            _dt.now().strftime("%Y-%m-%d %H:%M:%S"),
                "model":             model,
                "groups_added":      added,
                "signals_processed": len(signals),
                "input_tokens":      in_tok,
                "output_tokens":     out_tok,
                "cost_usd":          _agent_cost(model, in_tok, out_tok),
            }
            _save(THEO_STATUS_FILE, status)
            _append_agent_history(THEO_HISTORY_FILE, status)
        except Exception as e:
            import traceback
            tb = traceback.format_exc()
            app.logger.error("Theo thread error: %s", tb)
            try:
                err = {"running": False, "run_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "error": str(e)}
                _save(THEO_STATUS_FILE, err)
                _append_agent_history(THEO_HISTORY_FILE, err)
            except Exception:
                pass
        finally:
            _theo_running = False
            _theo_cancel  = False

    threading.Thread(target=_run, daemon=True).start()
    return jsonify({"ok": True, "started": True})

@app.route("/admin/theo/status")
@role_required("superadmin")
def theo_status():
    file_running = False
    file_data = {}
    if os.path.exists(THEO_STATUS_FILE):
        try:
            with open(THEO_STATUS_FILE, encoding="utf-8") as f:
                file_data = json.load(f)
            file_running = bool(file_data.get("running"))
        except Exception:
            pass
    if _theo_running or file_running:
        return jsonify({"running": True, "step": file_data.get("step", "")})
    if not file_data:
        return jsonify({"running": False, "exists": False})
    return jsonify({"running": False, "exists": True, **file_data})

@app.route("/admin/theo/cancel", methods=["POST"])
@role_required("superadmin")
def theo_cancel():
    global _theo_cancel
    _theo_cancel = True
    return jsonify({"ok": True})

# ── Ida (bewertung/final agent) ────────────────────────────────────────────────

_ida_running = False
_ida_cancel  = False

IDA_STATUS_FILE = os.path.join(DATA_DIR, "ida_status.json")

@app.route("/admin/ida/cancel", methods=["POST"])
@role_required("superadmin")
def ida_cancel():
    global _ida_cancel
    _ida_cancel = True
    return jsonify({"ok": True})

@app.route("/admin/ida/run", methods=["POST"])
@role_required("superadmin")
def ida_run():
    return _ida_start()


def _ida_start(send_report=False):
    global _ida_running, _ida_cancel
    if _ida_running:
        return jsonify({"ok": False, "error": "Ida läuft bereits."})
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        return jsonify({"ok": False, "error": "ANTHROPIC_API_KEY nicht gesetzt."})
    cfg     = load_agent_configs()
    ida_cfg = cfg.get("agents", {}).get("bewertung", {})
    model   = ida_cfg.get("model", "claude-haiku-4-5-20251001")

    import threading

    _IDA_MAX_COST = float(ida_cfg.get("cost_limit_usd", 0) or 1.0)
    _ida_cancel = False

    def _write_ida_step(step):
        try:
            _save(IDA_STATUS_FILE, {"running": True, "step": step, "run_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
        except Exception:
            pass

    _ida_running = True  # vor Thread-Start setzen, damit Status sofort korrekt ist
    # Status-Datei sofort schreiben, damit andere Gunicorn-Worker sie sehen
    try:
        _save(IDA_STATUS_FILE, {"running": True, "step": "Ida wird gestartet…", "run_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
    except Exception:
        pass

    def _run():
        global _ida_running, _ida_cancel
        try:
            import anthropic
            from datetime import datetime as _dt
            client  = anthropic.Anthropic(api_key=api_key)
            _write_ida_step("Signale und Gruppen werden geladen…")
            signals = load_signals()
            sig_map = {s["id"]: s for s in signals}
            matches = load_signal_matches()

            # Alter detail_extended-Cache laden bevor archiviert wird
            _old_ext_cache = {}
            try:
                _old_final = _load(SIGNAL_FINAL_FILE)
                for _os in (_old_final.get("signals", []) if isinstance(_old_final, dict) else []):
                    if _os.get("detail_extended"):
                        _old_ext_cache[_os["id"]] = _os["detail_extended"]
            except Exception:
                pass

            final_signals = []
            processed_ids = set()
            total_in_tok  = 0
            total_out_tok = 0
            cost_so_far   = 0.0

            _write_ida_step(f"0/{len(matches)} Gruppen zusammengeführt…")

            # Grouped signals → aggregated FINAL via Claude
            for idx, m in enumerate(matches):
                ids = [m.get("sig1","")] + [p.get("id","") for p in m.get("pairs",[])]
                grp = [sig_map[i] for i in ids if i in sig_map]
                if not grp:
                    continue
                processed_ids.update(ids)
                grp_text = json.dumps(grp, ensure_ascii=False, indent=2)
                _auto_fmt = (
                    "## Ausgabeformat (automatisierter Lauf)\n\n"
                    "Antworte NUR mit einem JSON-Objekt für das zusammengeführte Signal:\n"
                    "{\n"
                    "  \"id\": \"<ID des primären RAW-Signals>\",\n"
                    "  \"title\": \"<Sprechender Action-Titel>\",\n"
                    "  \"summary\": \"<Vollständige Zusammenfassung>\",\n"
                    "  \"priority\": \"MUSS|SOLLTE|KANN\",\n"
                    "  \"action\": \"<Standardweg: konkreter Handlungsschritt im Imperativ, Minimalaufwand>\",\n"
                    "  \"action_extended\": \"<Erweiterter Weg: gründlichere Alternative mit mehr Tiefe/Absicherung, nur wenn sinnvoll abweichend, sonst leer lassen>\",\n"
                    "  \"action_time\": \"<z.B. 1-2 Stunden | 1 Tag | 1-2 Wochen | 1-3 Monate>\",\n"
                    "  \"roles\": [\"<Rolle1>\", \"<Rolle2>\"],\n"
                    "  \"action_timing\": \"Sofort|Kurzfristig|Mittelfristig|Langfristig|Beobachten\",\n"
                    "  \"category\": \"<Krankenkassen & GKV|Digitalisierung & TI|Gesetze & Regulatorien|Personal & Tarife|Praxismanagement>\",\n"
                    "  \"status\": \"NEU|UPDATE|\",\n"
                    "  \"date\": \"YYYY-MM-DD\",\n"
                    "  \"development_stage\": \"Beobachtung|Veröffentlicht|Beschlossen|In Kraft\",\n"
                    "  \"sources\": [{\"name\": \"<Name>\", \"url\": \"<URL>\"}],\n"
                    "  \"dauerhaft\": true|false\n"
                    "}\n\n"
                    "dauerhaft=true: wiederkehrende Dauerpflicht (Fristen, Quartalsmeldungen, laufende Gesetze) — "
                    "wird nicht durch den 12-Monats-Altersfilter ausgeblendet.\n"
                    "dauerhaft=false: einmaliges Ereignis (neue Regelung, Frist abgelaufen, Studienergebnis)."
                )
                prompt = (
                    f'{ida_cfg.get("persona","")}\n\n'
                    f'{ida_cfg.get("method","")}\n\n'
                    f'{_auto_fmt}\n\n'
                    f'## Zu aggregierende Signale\n{grp_text}'
                )
                if _ida_cancel:
                    _write_ida_step(f"Abgebrochen nach {idx}/{len(matches)} Gruppen")
                    break

                if cost_so_far >= _IDA_MAX_COST:
                    _write_ida_step(f"Kostenlimit ${_IDA_MAX_COST:.2f} erreicht — {idx}/{len(matches)} Gruppen verarbeitet, Rest wird 1:1 übernommen")
                    break

                _write_ida_step(f"{idx}/{len(matches)} Gruppen zusammengeführt… (${cost_so_far:.3f})")
                msg = client.messages.create(
                    model=model, max_tokens=2048,
                    messages=[{"role": "user", "content": prompt}]
                )
                in_tok  = msg.usage.input_tokens  if msg.usage else 0
                out_tok = msg.usage.output_tokens if msg.usage else 0
                total_in_tok  += in_tok
                total_out_tok += out_tok
                cost_so_far    = _agent_cost(model, total_in_tok, total_out_tok)
                raw = msg.content[0].text if msg.content else "{}"
                import re as _re
                match = _re.search(r"\{.*\}", raw, _re.DOTALL)
                if match:
                    try:
                        merged = json.loads(match.group(0))
                        merged["raw_ids"] = ids
                        merged["review_needed"] = False
                        merged["raw_synced_at"] = _dt.now().strftime("%Y-%m-%dT%H:%M:%S")
                        if not merged.get("id"):
                            merged["id"] = "FIN-" + _dt.now().strftime("%Y%m%d") + "-" + str(__import__("uuid").uuid4())[:8]
                        # Normalize field names to what the UI expects
                        if "action_timing" in merged and "handlungszeitpunkt" not in merged:
                            merged["handlungszeitpunkt"] = merged.pop("action_timing")
                        if "development_stage" in merged and "entwicklungsstand" not in merged:
                            merged["entwicklungsstand"] = merged.pop("development_stage")
                        if "priority" in merged:
                            merged["priority"] = merged["priority"].lower()
                        merged.setdefault("created_at", _dt.now().strftime("%Y-%m-%d"))
                        merged["ida_reviewed_at"] = _dt.now().strftime("%Y-%m-%d")
                        final_signals.append(merged)
                    except Exception:
                        pass

            # Unmatched signals → 1:1 into FINAL
            for s in signals:
                if s["id"] not in processed_ids:
                    fin = dict(s)
                    fin["raw_ids"] = [s["id"]]
                    fin["review_needed"] = False
                    fin["raw_synced_at"] = _dt.now().strftime("%Y-%m-%dT%H:%M:%S")
                    fin.setdefault("priority", "")
                    fin.setdefault("handlungszeitpunkt", "")
                    fin.setdefault("entwicklungsstand", "")
                    fin.setdefault("created_at", _dt.now().strftime("%Y-%m-%d"))
                    final_signals.append(fin)

            # Phase 2: detail_extended für alle FINAL-Signale erzeugen
            # Aus Cache übernehmen wo vorhanden, Rest via Haiku generieren
            for _fs in final_signals:
                if not _fs.get("detail_extended") and _fs["id"] in _old_ext_cache:
                    _fs["detail_extended"] = _old_ext_cache[_fs["id"]]

            _haiku_model = "claude-haiku-5-5"
            _haiku_client = anthropic.Anthropic(api_key=api_key)
            _ext_in_tok  = 0
            _ext_out_tok = 0
            _need_ext = [_fs for _fs in final_signals if not _fs.get("detail_extended")]
            for _ei, _fs in enumerate(_need_ext):
                if _ida_cancel:
                    break
                _write_ida_step(f"Phase 2: {_ei}/{len(_need_ext)} Detail-Texte generiert…")
                _src_lines = "".join(
                    f"- {_src.get('name','')}" + (f" ({_src['url']})" if _src.get('url') else "") + "\n"
                    for _src in _fs.get("sources", []) if _src.get("name")
                ) or "(keine angegeben)"
                _fs_kuerzel = _signal_kuerzel(_fs) or ""
                _fs_fach = "zahnarzt" if _fs_kuerzel in _DENTAL_ONLY_SOURCES else "allgemein"
                _IDA_FACH_LABEL = {"zahnarzt": "Zahnarztpraxis", "allgemein": "allgemeinmedizinische Praxis"}
                _fs_praxis_typ = _IDA_FACH_LABEL.get(_fs_fach, "Arztpraxis")
                _ext_prompt = (
                    f"Du bist Assistent für inhabergeführte {_fs_praxis_typ}en in Deutschland. "
                    "Eine Praxisinhaberin mit 6–10 Mitarbeitern hat keine Zeit, Originaldokumente zu lesen. "
                    "Erkläre ihr das folgende Signal in einer erweiterten, praxisnahen Zusammenfassung.\n\n"
                    f"SIGNAL:\nTitel: {_fs.get('title','')}\n"
                    f"Kurzbeschreibung: {_fs.get('summary','')}\n"
                    f"Detailtext: {_fs.get('detail','')}\n"
                    f"Quellen: {_src_lines}\n\n"
                    "Beantworte folgende fünf Punkte kompakt und direkt, ohne Einleitung:\n\n"
                    "**Was ändert sich konkret?**\n(Die operative Konsequenz, nicht die politische Ankündigung)\n\n"
                    "**Wen betrifft es wirklich?**\n(Alle Praxen? Bestimmte Größen, Rechtsformen, Fachrichtungen?)\n\n"
                    "**Welcher Handlungsspielraum besteht?**\n(Ausnahmen, Übergangsfristen, Alternativen)\n\n"
                    "**Was passiert bei Nichtstun?**\n(Konkrete Konsequenz, nicht abstrakt)\n\n"
                    "**Hintergrund in einem Satz**\n(Warum wurde das beschlossen, was war der Auslöser?)\n\n"
                    "Schreibe klar, direkt und ohne Fachjargon. Maximal 300 Wörter gesamt."
                )
                try:
                    _ext_msg = _haiku_client.messages.create(
                        model=_haiku_model, max_tokens=600,
                        messages=[{"role": "user", "content": _ext_prompt}]
                    )
                    _fs["detail_extended"] = _ext_msg.content[0].text
                    _ext_in_tok  += _ext_msg.usage.input_tokens  if _ext_msg.usage else 0
                    _ext_out_tok += _ext_msg.usage.output_tokens if _ext_msg.usage else 0
                except Exception:
                    pass

            _ext_cost = _agent_cost(_haiku_model, _ext_in_tok, _ext_out_tok)

            ts = _dt.now().strftime("%y%m%d%H%M")
            archive_signal_final()
            save_signal_final(final_signals, ts)
            status = {
                "running":          False,
                "run_at":           _dt.now().strftime("%Y-%m-%d %H:%M:%S"),
                "model":            model,
                "finals_written":   len(final_signals),
                "groups_merged":    len(matches),
                "input_tokens":     total_in_tok,
                "output_tokens":    total_out_tok,
                "cost_usd":         _agent_cost(model, total_in_tok, total_out_tok),
                "ext_generated":    len(_need_ext),
                "ext_cached":       len(_old_ext_cache),
                "ext_cost_usd":     _ext_cost,
                "total_cost_usd":   _agent_cost(model, total_in_tok, total_out_tok) + _ext_cost,
            }
            _save(IDA_STATUS_FILE, status)
            _append_agent_history(IDA_HISTORY_FILE, status)
        except Exception as e:
            import traceback
            tb = traceback.format_exc()
            app.logger.error("Ida thread error: %s", tb)
            try:
                err = {"running": False, "run_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "error": str(e), "traceback": tb[:500]}
                _save(IDA_STATUS_FILE, err)
                _append_agent_history(IDA_HISTORY_FILE, err)
            except Exception:
                pass
        finally:
            _ida_running = False
            _ida_cancel  = False
            if send_report:
                try:
                    _send_weekly_report()
                except Exception:
                    app.logger.exception("Wochenreport fehlgeschlagen")

    threading.Thread(target=_run, daemon=True).start()
    return jsonify({"ok": True, "started": True})

@app.route("/admin/ida/status")
@role_required("superadmin")
def ida_status():
    # Prüfe zuerst die Status-Datei (funktioniert auch bei mehreren Gunicorn-Workern)
    file_running = False
    file_data = {}
    if os.path.exists(IDA_STATUS_FILE):
        try:
            with open(IDA_STATUS_FILE, encoding="utf-8") as f:
                file_data = json.load(f)
            file_running = bool(file_data.get("running"))
        except Exception:
            pass
    if _ida_running or file_running:
        return jsonify({"running": True, "step": file_data.get("step", "")})
    if not file_data:
        return jsonify({"running": False, "exists": False})
    return jsonify({"running": False, "exists": True, **file_data})

@app.route("/superadmin/backup/download")
@role_required("superadmin")
def backup_download():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        # Code files
        code_files = ["app.py", "requirements.txt", "init_users.py", ".env.example"]
        for fname in code_files:
            fpath = os.path.join(base_dir, fname)
            if os.path.exists(fpath):
                zf.write(fpath, os.path.join("code", fname))
        # Templates
        tmpl_dir = os.path.join(base_dir, "templates")
        if os.path.isdir(tmpl_dir):
            for fname in os.listdir(tmpl_dir):
                fpath = os.path.join(tmpl_dir, fname)
                if os.path.isfile(fpath):
                    zf.write(fpath, os.path.join("code", "templates", fname))
        # Static files
        static_dir = os.path.join(base_dir, "static")
        if os.path.isdir(static_dir):
            for root, _, files in os.walk(static_dir):
                for fname in files:
                    fpath = os.path.join(root, fname)
                    arcname = os.path.join("code", "static", os.path.relpath(fpath, static_dir))
                    zf.write(fpath, arcname)
        # Data files
        if os.path.isdir(DATA_DIR):
            for root, _, files in os.walk(DATA_DIR):
                for fname in files:
                    fpath = os.path.join(root, fname)
                    arcname = os.path.join("data", os.path.relpath(fpath, DATA_DIR))
                    zf.write(fpath, arcname)
    buf.seek(0)
    from flask import send_file
    return send_file(
        buf,
        mimetype="application/zip",
        as_attachment=True,
        download_name=f"branchenradar_backup_{ts}.zip"
    )


@app.route("/admin/signals/import", methods=["GET", "POST"])
@role_required("admin", "superadmin")
def signal_import():
    sections = load_sections()
    if request.method == "POST":
        raw = ""
        f = request.files.get("file")
        if f and f.filename:
            raw = f.read().decode("utf-8-sig")
        else:
            raw = request.form.get("csv_text", "").strip()
        if not raw:
            flash("Keine Daten eingegeben.", "error")
            return redirect(url_for("signal_import"))
        imported, errors = _parse_signal_csv(raw, sections)
        if imported:
            existing = load_signals()
            existing.extend(imported)
            save_signals(existing)
        msg_parts = []
        if imported:
            msg_parts.append(f"{len(imported)} Signal{'e' if len(imported)!=1 else ''} importiert")
        if errors:
            msg_parts.append(f"{len(errors)} Zeile{'n' if len(errors)!=1 else ''} übersprungen")
        flash((" · ".join(msg_parts)) or "Nichts importiert.", "success" if imported else "error")
        return redirect(url_for("signal_list"))
    return render_template("admin_signals_import.html",
        categories=CATEGORIES, status_labels=STATUS_LABELS, sections=sections)


def _parse_signal_csv(raw, sections):
    """Parse CSV or TSV text into signal dicts. Returns (imported, errors)."""
    # Detect separator: tab wins if present on first line, then semicolon, then comma
    first_line = raw.split("\n")[0]
    if "\t" in first_line:
        sep = "\t"
    elif ";" in first_line:
        sep = ";"
    else:
        sep = ","

    # Build lookup maps
    status_map = {
        "radar": "radar", "im radar": "radar",
        "develop": "develop", "in entwicklung": "develop", "entwicklung": "develop",
        "announced": "announced", "angekündigt": "announced", "angekundigt": "announced",
        "active": "active", "verfügbar": "active", "in kraft": "active", "verfugbar": "active",
        "action": "action", "handlungsbedarf": "action",
    }
    cat_map = {
        "krankenkassen": "krankenkassen", "krankenkassen & gkv": "krankenkassen", "gkv": "krankenkassen",
        "digital": "digital", "digitalisierung": "digital", "digitalisierung & ti": "digital", "ti": "digital",
        "gesetze": "gesetze", "regulatorien": "gesetze", "gesetze & regulatorien": "gesetze",
        "personal": "personal", "tarife": "personal", "personal & tarife": "personal",
        "praxis": "praxis", "praxismanagement": "praxis",
    }
    sec_by_name = {s["name"].lower(): s["id"] for s in sections}
    sec_by_id   = {s["id"]: s["id"] for s in sections}

    # Header aliases → field name
    col_map = {
        "titel": "title", "title": "title",
        "zusammenfassung": "summary", "summary": "summary",
        "detail": "detail", "detailtext": "detail",
        "status": "status",
        "kategorie": "category", "category": "category",
        "fachbereich": "section_ids", "fachbereiche": "section_ids", "section_ids": "section_ids", "sektionen": "section_ids",
        "quelle": "source", "source": "source",
        "quelle-url": "source_url", "quellenurl": "source_url", "source_url": "source_url", "url": "source_url",
        "datum": "date", "date": "date",
        "veröffentlicht am": "published_at", "published_at": "published_at",
        "beschlossen am": "decision_at", "decision_at": "decision_at",
        "im bundesanzeiger": "gazetted_at", "gazetted_at": "gazetted_at",
        "gilt ab": "effective_from", "effective_from": "effective_from",
        "frist bis": "deadline_at", "deadline_at": "deadline_at",
        "frist": "deadline", "deadline": "deadline",
        "entwicklungsstand": "entwicklungsstand",
        "agent": "agent",
        "region": "region",
    }
    entwicklungsstand_map = {
        "beobachtung": "beobachtung",
        "entwurf": "entwurf",
        "konsultation": "konsultation",
        "beschlossen": "beschlossen",
        "veröffentlicht": "veroeffentlicht", "veroeffentlicht": "veroeffentlicht",
        "verkündet": "veroeffentlicht", "verkundet": "veroeffentlicht",
        "verkündet / veröffentlicht": "veroeffentlicht",
        "in kraft ab": "in_kraft_kuenftig", "in_kraft_kuenftig": "in_kraft_kuenftig",
        "in kraft": "in_kraft", "in_kraft": "in_kraft",
        "aufgehoben": "aufgehoben", "abgelöst": "aufgehoben", "abgeloest": "aufgehoben",
        "aufgehoben / abgelöst": "aufgehoben",
    }

    reader = csv.DictReader(io.StringIO(raw), delimiter=sep)
    # Normalise header names
    if reader.fieldnames is None:
        return [], ["Keine Spaltenüberschriften erkannt"]
    headers = {h: col_map.get(h.strip().lower().replace(" ", "-"), None) for h in reader.fieldnames}

    imported, errors = [], []
    for i, row in enumerate(reader, start=2):
        mapped = {}
        for raw_col, field in headers.items():
            if field and raw_col in row:
                mapped[field] = (row[raw_col] or "").strip()

        title = mapped.get("title", "")
        if not title:
            errors.append(f"Zeile {i}: kein Titel")
            continue

        # Resolve status
        raw_status = mapped.get("status", "radar").lower().strip()
        status = status_map.get(raw_status, "radar")

        # Resolve category
        raw_cat = mapped.get("category", "").lower().strip()
        category = cat_map.get(raw_cat, "praxis")

        # Resolve section_ids
        raw_secs = mapped.get("section_ids", "")
        sec_ids = []
        for part in raw_secs.replace(";", ",").split(","):
            part = part.strip()
            if not part:
                continue
            sid = sec_by_id.get(part) or sec_by_name.get(part.lower())
            if sid:
                sec_ids.append(sid)

        sig = {
            "id":         next_signal_raw_id(),
            "agent":      mapped.get("agent", ""),
            "region":     mapped.get("region", "Bundesweit"),
            "title":      title,
            "summary":    mapped.get("summary", ""),
            "detail":     mapped.get("detail", ""),
            "status":     status,
            "category":   category,
            "source":     mapped.get("source", ""),
            "source_url": mapped.get("source_url", ""),
            "entwicklungsstand": entwicklungsstand_map.get(mapped.get("entwicklungsstand", "").lower().strip(), mapped.get("entwicklungsstand", "")),
            "date":         mapped.get("date", datetime.now().strftime("%Y-%m-%d")),
            "published_at": mapped.get("published_at", ""),
            "decision_at":  mapped.get("decision_at", ""),
            "gazetted_at":  mapped.get("gazetted_at", ""),
            "effective_from": mapped.get("effective_from", ""),
            "deadline_at":  mapped.get("deadline_at", ""),
            "deadline":     mapped.get("deadline", ""),
            "section_ids":  sec_ids,
            "first_seen_at": datetime.now().isoformat(),
            "created_at":   datetime.now().isoformat(),
        }
        imported.append(sig)
    return imported, errors


# ── Helpers ───────────────────────────────────────────────────────────────────

def _create_user(form, redirect_to, force_entity=None, force_role=None):
    username = form.get("username", "").strip()
    password = form.get("password", "").strip()
    name     = form.get("name", "").strip()
    role     = force_role or form.get("role", "user")
    entity_id = force_entity or form.get("entity_id") or None

    if not username or not password:
        flash("Benutzername und Passwort sind erforderlich.", "error")
        return redirect(redirect_to)
    users = load_users()
    if any(u["username"] == username for u in users):
        flash(f"Benutzername '{username}' existiert bereits.", "error")
        return redirect(redirect_to)
    users.append({
        "id":        str(uuid.uuid4()),
        "username":  username,
        "pass_hash": _hash(password),
        "role":      role,
        "entity_id": entity_id,
        "name":      name or username,
    })
    save_users(users)
    flash(f"Nutzer '{username}' angelegt.", "success")
    return redirect(redirect_to)

def _signal_from_form(form, existing_id=None):
    sources = []
    for i in range(1, 4):
        name = form.get(f"source_{i}_name", "").strip()
        url  = form.get(f"source_{i}_url",  "").strip()
        date = form.get(f"source_{i}_date", "").strip()
        if name or url:
            sources.append({"name": name, "url": url, "date": date})
    primary_date = sources[0]["date"] if sources and sources[0].get("date") else datetime.now().strftime("%Y-%m-%d")
    return {
        "id":                existing_id or str(uuid.uuid4()),
        "title":             form.get("title", "").strip(),
        "summary":           form.get("summary", "").strip(),
        "detail":            form.get("detail", "").strip(),
        "category":          form.get("category", "gesetze"),
        "priority":          form.get("priority", "sollte"),
        "entwicklungsstand": form.get("entwicklungsstand", "beobachtung"),
        "handlungszeitpunkt":form.get("handlungszeitpunkt", ""),
        "naechster_schritt": form.get("naechster_schritt", "").strip(),
        "betroffene_rollen": form.getlist("betroffene_rollen"),
        "aufwand":           form.get("aufwand", ""),
        "themen_id":         form.get("themen_id", "").strip(),
        "sources":           sources,
        "date":              primary_date,
        "published_at":      form.get("published_at", "").strip() or None,
        "decision_at":       form.get("decision_at", "").strip() or None,
        "gazetted_at":       form.get("gazetted_at", "").strip() or None,
        "effective_from":    form.get("effective_from", "").strip() or None,
        "deadline_at":       form.get("deadline_at", "").strip() or None,
        "deadline":          form.get("deadline", "").strip() or None,
        "section_ids":       form.getlist("section_ids"),
        "reporting_status":  form.get("reporting_status", "").strip(),
        "agent":             form.get("agent", "").strip(),
        "region":            form.get("region", "Bundesweit").strip(),
    }


# ── Signal MATCH / FINAL ─────────────────────────────────────────────────────

@app.route("/admin/signals/match", methods=["GET", "POST"])
@role_required("admin", "superadmin")
def signal_match():
    matches = load_signal_matches()
    if request.method == "POST":
        action = request.form.get("action", "")
        if action == "add":
            row = {
                "id": str(uuid.uuid4()),
                "sig1": request.form.get("sig1", "").strip(),
                "pairs": []
            }
            for i in range(2, 6):
                sig_id = request.form.get(f"sig{i}", "").strip()
                sig_type = request.form.get(f"sig{i}_type", "").strip()
                if sig_id:
                    row["pairs"].append({"id": sig_id, "type": sig_type})
            matches.append(row)
            save_signal_matches(matches)
            flash("Gruppe gespeichert.", "success")
        elif action == "delete":
            row_id = request.form.get("row_id", "")
            matches = [m for m in matches if m["id"] != row_id]
            save_signal_matches(matches)
            flash("Gruppe gelöscht.", "success")
        return redirect(url_for("signal_match"))
    signals = load_signals()
    sig_map = {s["id"]: s.get("title", s["id"]) for s in signals}
    return render_template("admin_signal_matches.html", matches=matches, sig_map=sig_map)

@app.route("/admin/signals/final", methods=["GET", "POST"])
@role_required("admin", "superadmin")
def signal_final():
    if request.method == "POST":
        action = request.form.get("action", "")
        if action == "import_csv":
            raw = request.form.get("csv_data", "").strip()
            if raw:
                sections = load_sections()
                imported, errors = _parse_signal_csv(raw, sections)
                if imported:
                    archive_signal_final()
                    ts = datetime.now().strftime("%y%m%d%H%M")
                    save_signal_final(imported, ts)
                    flash(f"{len(imported)} Signale als neue FINAL-Version gespeichert (Timestamp: {ts}).", "success")
                if errors:
                    for e in errors[:5]:
                        flash(e, "error")
        elif action == "delete":
            sig_id = request.form.get("sig_id", "")
            data = load_signal_final()
            data["signals"] = [s for s in data["signals"] if s["id"] != sig_id]
            save_signal_final(data["signals"], data["timestamp"])
            flash("Signal gelöscht.", "success")
        return redirect(url_for("signal_final"))
    data = load_signal_final()
    sigs = sorted(data["signals"], key=lambda s: s.get("created_at") or s.get("date") or "", reverse=True)
    return render_template("admin_signal_final.html",
        signals=sigs, timestamp=data["timestamp"],
        categories=CATEGORIES, priority_labels=SIGNAL_PRIORITY_LABELS,
        entwicklungsstand_labels=ENTWICKLUNGSSTAND_LABELS)

@app.route("/admin/signals/archive")
@role_required("admin", "superadmin")
def signal_archive():
    archives = list_signal_final_archives()
    return render_template("admin_signal_archive.html", archives=archives)

@app.route("/admin/signals/archive/<ts>")
@role_required("admin", "superadmin")
def signal_archive_view(ts):
    data = load_signal_final_archive(ts)
    if not data:
        abort(404)
    signals = data.get("signals", []) if isinstance(data, dict) else data
    timestamp = data.get("timestamp", ts) if isinstance(data, dict) else ts
    return render_template("admin_signal_archive_view.html",
        signals=signals, timestamp=timestamp, ts=ts,
        categories=CATEGORIES, priority_labels=SIGNAL_PRIORITY_LABELS)


# ── Signal Excel-Exports ─────────────────────────────────────────────────────

def _signals_to_xlsx(signals, filename):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    import io
    wb = Workbook()
    ws = wb.active
    ws.title = "Signale"
    headers = [
        "ID", "Titel", "Zusammenfassung", "Detail",
        "Kategorie", "Priorität", "Entwicklungsstand", "Reporting-Status",
        "Datum", "Frist",
        "Quelle 1", "Quellenlink 1", "Datum Q1",
        "Quelle 2", "Quellenlink 2", "Datum Q2",
        "Quelle 3", "Quellenlink 3", "Datum Q3",
    ]
    ws.append(headers)
    header_fill = PatternFill("solid", fgColor="1D3D28")
    header_font = Font(color="FFFFFF", bold=True, size=10)
    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(wrap_text=False)
    prio_map = {"muss": "MUSS", "sollte": "SOLLTE", "kann": "KANN"}
    for s in signals:
        src = s.get("sources", [])
        def src_f(i, field): return src[i].get(field, "") if len(src) > i else ""
        ws.append([
            s.get("id", ""),
            s.get("title", ""),
            s.get("summary", ""),
            s.get("detail", ""),
            s.get("category", ""),
            prio_map.get(s.get("priority", ""), s.get("priority", "")),
            s.get("entwicklungsstand", ""),
            s.get("reporting_status", ""),
            s.get("date", ""),
            s.get("deadline", "") or "",
            src_f(0, "name"), src_f(0, "url"), src_f(0, "date"),
            src_f(1, "name"), src_f(1, "url"), src_f(1, "date"),
            src_f(2, "name"), src_f(2, "url"), src_f(2, "date"),
        ])
    col_widths = [14, 40, 60, 60, 14, 10, 18, 14, 12, 12, 20, 40, 12, 20, 40, 12, 20, 40, 12]
    for i, w in enumerate(col_widths, 1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = w
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    from flask import send_file
    return send_file(buf, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                     as_attachment=True, download_name=filename)

@app.route("/admin/signals/export/match")
@role_required("admin", "superadmin")
def signal_export_match():
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    import io
    matches = load_signal_matches()
    wb = Workbook()
    ws = wb.active
    ws.title = "MATCH"
    headers = ["sig1", "sig2", "sig2_type", "sig3", "sig3_type", "sig4", "sig4_type", "sig5", "sig5_type"]
    ws.append(headers)
    hfill = PatternFill("solid", fgColor="1D3D28")
    hfont = Font(color="FFFFFF", bold=True, size=10)
    for cell in ws[1]:
        cell.fill = hfill; cell.font = hfont
    for row in matches:
        r = [row.get("sig1", "")]
        for p in (row.get("pairs", []) + [{}, {}, {}, {}])[:4]:
            r += [p.get("id", ""), p.get("type", "")]
        ws.append(r)
    for i, w in enumerate([16, 16, 6, 16, 6, 16, 6, 16, 6], 1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = w
    buf = io.BytesIO()
    wb.save(buf); buf.seek(0)
    from flask import send_file
    return send_file(buf, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                     as_attachment=True, download_name=f"signale_match_{datetime.now().strftime('%Y%m%d')}.xlsx")

@app.route("/admin/signals/export/raw")
@role_required("admin", "superadmin")
def signal_export_raw():
    signals = load_signals()
    signals.sort(key=lambda s: s.get("id", ""))
    return _signals_to_xlsx(signals, f"signale_raw_{datetime.now().strftime('%Y%m%d')}.xlsx")

@app.route("/admin/signals/export/final")
@role_required("admin", "superadmin")
def signal_export_final():
    data = load_signal_final()
    signals = sorted(data["signals"], key=lambda s: s.get("id", ""))
    return _signals_to_xlsx(signals, f"signale_final_{datetime.now().strftime('%Y%m%d')}.xlsx")


@app.route("/admin/sources/export")
@role_required("admin", "superadmin")
def sources_export():
    from flask import send_file
    import openpyxl
    sources_list = load_sources()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Quellen"
    headers = [
        "Kürzel", "Name", "URL", "Region", "Endpoints", "Primärkategorie", "Relevante Rollen",
        "Agenten", "Priorität", "Zugang", "Aktualisierung", "Status", "Hinweise",
        "Agenten-Hinweis (scrape)", "Agenten-Hinweis (feed)",
        "Agenten-Hinweis (pdf)", "Agenten-Hinweis (search)",
        "Datum Hinzugefügt", "Datum Letzte Änderung", "Kommentar",
    ]
    ws.append(headers)
    for s in sorted(sources_list, key=lambda x: x.get("kuerzel", "")):
        ah = {h.get("agent", ""): h.get("text", "") for h in s.get("agent_hints", [])}
        eps = s.get("endpoints", [])
        eps_str = " | ".join(
            f"{e.get('agent','')}:{e.get('url','')} ({e.get('label','')})" for e in eps
        ) if eps else ""
        ws.append([
            s.get("kuerzel", ""),
            s.get("name", ""),
            s.get("url", ""),
            s.get("region", "Bundesweit"),
            eps_str,
            s.get("primary_category", ""),
            ", ".join(s.get("relevant_roles", [])),
            ", ".join(s.get("ingestion_methods", [])),
            s.get("priority", ""),
            s.get("zugang", ""),
            s.get("expected_update", ""),
            s.get("status", ""),
            s.get("notes", ""),
            ah.get("scrape", ""),
            ah.get("feed", ""),
            ah.get("pdf", ""),
            ah.get("search", ""),
            s.get("created_at", ""),
            s.get("updated_at", ""),
            s.get("comment", ""),
        ])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(buf,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=f"quellen_{datetime.now().strftime('%Y%m%d')}.xlsx")


def _parse_sources_tsv(raw_text):
    """Parse TSV from agent output or app export into source dicts."""
    lines = [l for l in raw_text.strip().splitlines() if l.strip()]
    if not lines:
        return []
    # Detect header row
    header = [h.strip().lower() for h in lines[0].split("\t")]
    col = {
        "kuerzel":        next((i for i, h in enumerate(header) if "kürzel" in h or "kurzel" in h), None),
        "name":           next((i for i, h in enumerate(header) if h == "name"), None),
        "url":            next((i for i, h in enumerate(header) if h in ("url", "url (konkret)")), None),
        "region":         next((i for i, h in enumerate(header) if h == "region"), None),
        "endpoints":      next((i for i, h in enumerate(header) if "endpoint" in h), None),
        "primary_category": next((i for i, h in enumerate(header) if "primär" in h or "kategorie" in h), None),
        "relevant_roles": next((i for i, h in enumerate(header) if "rollen" in h), None),
        "ingestion_methods": next((i for i, h in enumerate(header) if "agenten" == h or h in ("agenten", "empfohlener agent")), None),
        "priority":       next((i for i, h in enumerate(header) if "priorität" in h or "prioritat" in h), None),
        "zugang":         next((i for i, h in enumerate(header) if "zugang" in h), None),
        "expected_update": next((i for i, h in enumerate(header) if "aktualis" in h), None),
        "status":         next((i for i, h in enumerate(header) if h == "status"), None),
        "notes":          next((i for i, h in enumerate(header) if "hinweise" in h and "agenten" not in h), None),
        "hint_scrape":    next((i for i, h in enumerate(header) if "scrape" in h), None),
        "hint_feed":      next((i for i, h in enumerate(header) if "feed" in h and "url" not in h), None),
        "hint_pdf":       next((i for i, h in enumerate(header) if "pdf" in h), None),
        "hint_search":    next((i for i, h in enumerate(header) if "search" in h or "suche" in h), None),
        "created_at":     next((i for i, h in enumerate(header) if "hinzugefügt" in h or "hinzugefugt" in h), None),
        "updated_at":     next((i for i, h in enumerate(header) if "letzte" in h and "änderung" in h), None),
        "comment":        next((i for i, h in enumerate(header) if "kommentar" in h), None),
    }
    def cell(row, key):
        idx = col.get(key)
        if idx is None or idx >= len(row):
            return ""
        return row[idx].strip()
    results = []
    for line in lines[1:]:
        parts = line.split("\t")
        name = cell(parts, "name")
        if not name:
            continue
        agent_hints = []
        for agent_key in ("hint_scrape", "hint_feed", "hint_pdf", "hint_search"):
            text = cell(parts, agent_key)
            if text:
                agent_hints.append({"agent": agent_key.replace("hint_", ""), "text": text})
        methods_raw = cell(parts, "ingestion_methods")
        methods = [m.strip() for m in methods_raw.replace(",", " ").split() if m.strip() in ("scrape", "feed", "pdf", "search")]
        roles_raw = cell(parts, "relevant_roles")
        roles = [r.strip() for r in roles_raw.split(",") if r.strip()]
        # Parse endpoints from "agent:url (label) | ..." format
        eps_raw = cell(parts, "endpoints")
        endpoints = []
        if eps_raw:
            for ep_str in eps_raw.split(" | "):
                ep_str = ep_str.strip()
                if not ep_str:
                    continue
                label = ""
                if "(" in ep_str and ep_str.endswith(")"):
                    ep_str, label = ep_str[:-1].rsplit("(", 1)
                    label = label.strip()
                    ep_str = ep_str.strip()
                selector = ""
                if "[" in ep_str and ep_str.endswith("]"):
                    ep_str, selector = ep_str[:-1].rsplit("[", 1)
                    selector = selector.strip()
                    ep_str = ep_str.strip()
                if ":" in ep_str:
                    agent_key, url = ep_str.split(":", 1)
                else:
                    agent_key, url = "", ep_str
                _VALID_EP_TYPES = {"scrape", "pdf", "feed", "search"}
                if url.strip():
                    ep_agent = agent_key.strip()
                    if ep_agent not in _VALID_EP_TYPES:
                        ep_agent = "scrape"
                    ep = {"url": url.strip(), "agent": ep_agent, "label": label}
                    if selector:
                        ep["selector"] = selector
                    endpoints.append(ep)
        results.append({
            "kuerzel":           cell(parts, "kuerzel"),
            "name":              name,
            "url":               cell(parts, "url"),
            "region":            cell(parts, "region") or "Bundesweit",
            "endpoints":         endpoints,
            "primary_category":  cell(parts, "primary_category"),
            "relevant_roles":    roles,
            "ingestion_methods": methods,
            "priority":          cell(parts, "priority") or "mittel",
            "zugang":            cell(parts, "zugang"),
            "expected_update":   cell(parts, "expected_update"),
            "status":            cell(parts, "status"),
            "notes":             cell(parts, "notes"),
            "agent_hints":       agent_hints,
            "created_at":        cell(parts, "created_at"),
            "updated_at":        cell(parts, "updated_at"),
            "comment":           cell(parts, "comment"),
        })
    return results


@app.route("/admin/sources/bulk-import", methods=["POST"])
@role_required("superadmin")
def sources_bulk_import():
    action = request.form.get("action", "preview")
    raw = request.form.get("tsv_data", "").strip()
    if not raw:
        flash("Keine Daten eingefügt.", "error")
        return redirect(url_for("sources"))
    incoming = _parse_sources_tsv(raw)
    if not incoming:
        flash("Keine gültigen Zeilen erkannt. Prüfe das Format.", "error")
        return redirect(url_for("sources"))
    existing = load_sources()
    existing_by_kuerzel = {s.get("kuerzel", "").upper(): s for s in existing if s.get("kuerzel")}
    today = datetime.now().strftime("%Y-%m-%d")
    if action == "preview":
        new_srcs, modified, unchanged = [], [], []
        for s in incoming:
            k = s.get("kuerzel", "").upper()
            if not k or k not in existing_by_kuerzel:
                new_srcs.append(s.get("name", k))
            else:
                ex = existing_by_kuerzel[k]
                changed_fields = []
                for field in ("url", "feed_url", "primary_category", "priority", "status", "notes",
                              "zugang", "expected_update", "ingestion_methods", "relevant_roles"):
                    if s.get(field) != ex.get(field):
                        changed_fields.append(field)
                if changed_fields:
                    modified.append({"name": s.get("name", k), "fields": changed_fields})
                else:
                    unchanged.append(s.get("name", k))
        return jsonify({
            "ok": True,
            "total": len(incoming),
            "new": new_srcs,
            "modified": modified,
            "unchanged": len(unchanged),
        })
    elif action == "confirm":
        merged = []
        for s in incoming:
            k = s.get("kuerzel", "").upper()
            ex = existing_by_kuerzel.get(k)
            src = dict(s)
            src["id"] = ex["id"] if ex else str(uuid.uuid4())
            # Preserve created_at from existing if not set
            if not src.get("created_at"):
                src["created_at"] = ex.get("created_at", today) if ex else today
            # Set updated_at to today if fields changed or agent set it
            if not src.get("updated_at") and ex:
                for field in ("url", "feed_url", "primary_category", "priority", "status",
                              "notes", "zugang", "expected_update", "ingestion_methods", "relevant_roles"):
                    if src.get(field) != ex.get(field):
                        src["updated_at"] = today
                        break
            elif not src.get("updated_at") and not ex:
                src["created_at"] = today
            merged.append(src)
        save_sources(merged)
        flash(f"Import abgeschlossen: {len(merged)} Quellen gespeichert.", "success")
        return jsonify({"ok": True, "redirect": url_for("sources")})


# ── Agent Reports ─────────────────────────────────────────────────────────────

@app.route("/admin/agent-reports/raw", methods=["GET", "POST"])
@role_required("admin", "superadmin")
def agent_reports_raw():
    reports = load_agent_reports()
    if request.method == "POST":
        action = request.form.get("action", "")
        if action == "import":
            raw = request.form.get("tsv_data", "").strip()
            imported = 0
            for line in raw.splitlines():
                parts = line.split("\t")
                if len(parts) < 2:
                    continue
                source_name   = parts[0].strip()
                signal_count_s = parts[1].strip()
                if not source_name or source_name.lower() in ("quelle", "source"):
                    continue  # header row
                try:
                    signal_count = int(signal_count_s)
                except ValueError:
                    signal_count = 0
                issues    = parts[2].strip() if len(parts) > 2 else ""
                timestamp = parts[3].strip() if len(parts) > 3 else datetime.now().strftime("%y%m%d%H%M")
                agent_name = parts[4].strip() if len(parts) > 4 else ""
                reports.append({
                    "id": str(uuid.uuid4()),
                    "source_name": source_name,
                    "signal_count": signal_count,
                    "issues": issues,
                    "timestamp": timestamp,
                    "agent_name": agent_name,
                })
                imported += 1
            save_agent_reports(reports)
            flash(f"{imported} Einträge importiert.", "success")
        elif action == "delete_selected":
            ids_to_delete = set(request.form.getlist("delete_ids"))
            reports = [r for r in reports if r["id"] not in ids_to_delete]
            save_agent_reports(reports)
            flash(f"{len(ids_to_delete)} Einträge gelöscht.", "success")
        return redirect(url_for("agent_reports_raw"))
    reports_sorted = sorted(reports, key=lambda r: r.get("timestamp", ""), reverse=True)
    return render_template("admin_agent_reports_raw.html", reports=reports_sorted)

@app.route("/admin/agent-reports")
@role_required("admin", "superadmin")
def agent_reports():
    # Alle History-Dateien zusammenführen
    AGENT_SOURCES = [
        ("Frank",    "frank",    FRANK_HISTORY_FILE,    "Scrape-Fetcher"),
        ("Fletcher", "fletcher", FLETCHER_HISTORY_FILE, "Feed-Fetcher"),
        ("Fred",     "fred",     FRED_HISTORY_FILE,     "Feed-KI-Analyst"),
        ("Finn",     "finn",     FINN_HISTORY_FILE,     "Scrape-KI-Analyst"),
        ("Mats",     "mats",     MATS_HISTORY_FILE,     "PDF-KI-Analyst"),
        ("Lena",     "lena",     LENA_HISTORY_FILE,     "Such-KI-Analyst"),
        ("Nils",     "nils",     NILS_HISTORY_FILE,     "Quellenrecherche"),
        ("Theo",     "theo",     THEO_HISTORY_FILE,     "Gruppierung"),
        ("Ida",      "ida",      IDA_HISTORY_FILE,      "Finalbewertung"),
        ("Maya",     "maja",     MAJA_HISTORY_FILE,     "Quellenpflege"),
        ("Sol",      "sol",      SOL_HISTORY_FILE,      "Selektor-Finder"),
    ]

    def _output(e, key):
        for f in ("signals_new", "new_entries", "entries_new", "finals_written", "groups_added", "endpoints_added"):
            v = e.get(f)
            if v is not None:
                return int(v)
        return None

    def _fmt_dur(s):
        if s is None:
            return None
        sec = round(float(s))
        return f"{sec // 60:02d}:{sec % 60:02d}"

    runs = []
    for name, key, path, role in AGENT_SOURCES:
        hist = _load_history(path, dedup=True) if os.path.exists(path) else []
        for e in hist:
            run_at = (e.get("run_at") or "")[:16]
            if not run_at:
                continue
            runs.append({
                "agent":     name,
                "key":       key,
                "role":      role,
                "run_at":    run_at,
                "duration":  _fmt_dur(e.get("duration_s")),
                "in_tok":    e.get("input_tokens"),
                "out_tok":   e.get("output_tokens"),
                "cost_usd":  e.get("cost_usd"),
                "output":    _output(e, key),
                "error":     e.get("error"),
                "note":      e.get("note", ""),
            })

    runs.sort(key=lambda r: r["run_at"], reverse=True)

    # Für die Zusammenfassungszeile je Agent
    summary = {}
    for r in runs:
        k = r["key"]
        if k not in summary:
            summary[k] = {"agent": r["agent"], "role": r["role"], "runs": 0,
                          "last_run": r["run_at"], "total_cost": 0.0, "errors": 0}
        summary[k]["runs"] += 1
        if r["cost_usd"]:
            summary[k]["total_cost"] += float(r["cost_usd"])
        if r["error"]:
            summary[k]["errors"] += 1

    return render_template("admin_agent_reports.html", runs=runs, summary=summary)


# ── Agents ────────────────────────────────────────────────────────────────────


@app.route("/admin/agents/config", methods=["GET", "POST"])
@role_required("admin", "superadmin")
def agents_config():
    """Read or patch agent schedule config. Used by overview page and schedule UIs."""
    cfg = load_agent_configs()
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        patch = data.get("agents", {})
        agents_cfg = cfg.setdefault("agents", {})
        for key, fields in patch.items():
            ag = agents_cfg.setdefault(key, {})
            for f, v in fields.items():
                ag[f] = v
        save_agent_configs(cfg)
        # Re-apply schedules for changed keys
        for key in patch:
            if key == "fletcher_feed":
                _apply_fletcher_schedule(cfg)
            elif key == "frank_scrape":
                _apply_frank_schedule(cfg)
            elif key == "group":
                _apply_theo_schedule(cfg)
            elif key == "bewertung":
                _apply_ida_schedule(cfg)
            elif key == "nils" or key == "source_research":
                _apply_nils_schedule(cfg)
            elif key == "maya":
                _apply_maja_schedule(cfg)
            elif key == "sol_selector":
                _apply_sol_schedule(cfg)
            elif key == "pdf":
                _apply_pdf_schedule(cfg)
            elif key == "search":
                _apply_search_schedule(cfg)
        return jsonify({"ok": True})
    # Enrich with next_run from APScheduler
    JOB_MAP = {
        "source_research":   "nils_scheduled",
        "source_maintenance":"maja_scheduled",
        "sol_selector":      "sol_scheduled",
        "pdf":               "pdf_scheduled",
        "search":            "search_scheduled",
        "fletcher_feed":     "fletcher_scheduled",
        "frank_scrape":      "frank_scheduled",
        "group":             "theo_scheduled",
        "bewertung":         "ida_scheduled",
    }
    agents_out = {}
    for key, val in cfg.get("agents", {}).items():
        entry = dict(val)
        job_id = JOB_MAP.get(key)
        if job_id:
            job = _scheduler.get_job(job_id)
            entry["next_run"] = job.next_run_time.strftime("%d.%m.%Y %H:%M") if job and job.next_run_time else None
        else:
            entry["next_run"] = None
        agents_out[key] = entry
    return jsonify({"agents": agents_out})

@app.route("/admin/agents/overview", methods=["GET"])
@role_required("admin", "superadmin")
def agents_overview():
    return render_template("agents_overview.html")



@app.route("/admin/agents", methods=["GET"])
@role_required("admin", "superadmin")
def agents():
    cfg          = load_agent_configs()
    sources_list = load_sources()
    settings_cfg = load_settings()
    hints        = settings_cfg.get("source_prompt_hints", "")
    src_counts   = {}
    for key, *_ in [("scrape",), ("feed",), ("pdf",), ("search",)]:
        src_counts[key] = sum(1 for s in sources_list if key in s.get("ingestion_methods", []))
    return render_template("agents.html",
        agent_configs=cfg, sources=sources_list, hints=hints,
        src_counts=src_counts)

@app.route("/admin/agents/save", methods=["POST"])
@role_required("superadmin")
def agents_save():
    cfg = load_agent_configs()
    field = request.form.get("field", "")
    agent_key = request.form.get("agent_key", "")
    value = request.form.get("value", "").strip()
    if field == "output_format":
        cfg["output_format"] = value
    elif field in ("persona", "method", "hint", "beschreibung", "konfiguration") and agent_key in cfg["agents"]:
        cfg["agents"][agent_key][field] = value
    elif field in ("date_from", "date_to", "last_date_from", "last_date_to") and agent_key in cfg["agents"]:
        cfg["agents"][agent_key][field] = value
    save_agent_configs(cfg)
    return ("", 204)


# ── Sources ───────────────────────────────────────────────────────────────────

REGION_OPTIONS = [
    "Bundesweit",
    "Baden-Württemberg", "Bayern", "Berlin", "Brandenburg", "Bremen",
    "Hamburg", "Hessen", "Mecklenburg-Vorpommern", "Niedersachsen",
    "Nordrhein-Westfalen", "Rheinland-Pfalz", "Saarland", "Sachsen",
    "Sachsen-Anhalt", "Schleswig-Holstein", "Thüringen",
    "EU / International",
]

SOURCE_PRIMARY_CATEGORIES = [
    "Abrechnung & Honorar",
    "Arzneimittel & Sicherheit",
    "Berufsrecht & Standespolitik",
    "DMP & Chronikerversorgung",
    "Diagnostik & Leitlinien",
    "Digitalisierung & TI",
    "EU-Regulatorik",
    "Evidenz & Nutzenbewertung",
    "Fachliches & Leitlinien",
    "Fachmedien & Trends",
    "GKV, Erstattung & Verträge",
    "Gesetzgebung & Politik",
    "Hygiene & Arbeitsschutz",
    "IT-Sicherheit & Datenschutz",
    "Impfungen & Prävention",
    "Infektionsschutz & Public Health",
    "International & Trends",
    "Markt & Produkte",
    "Medizinprodukte",
    "PKV, Gebühren & Erstattung",
    "Praxisbetrieb & Selbstverwaltung",
    "Praxismanagement",
    "Public Health & Prävention",
    "Qualität & Patientensicherheit",
    "Regionalrecht & Vollzug",
    "Regulatorik & Richtlinien",
    "Röntgen & Strahlenschutz",
    "Verordnung & Arzneimittel",
    "Versorgungsforschung & Daten",
    "Wissenschaft & Studien",
    "Sonstiges",
]
SOURCE_SECONDARY_CATEGORIES = [
    "Abrechnung", "Arzneimittel", "Bekanntmachungen", "Berichte", "Berufsrecht",
    "Berufe", "Chroniker", "Datenschutz", "Diagnostik", "Digitalisierung",
    "DMP", "EU-Recht", "Fachpresse", "GKV", "Gesetz", "Gesetzgebungsverfahren",
    "GOÄ", "GOZ", "HzV", "Hygiene", "Impfungen", "IT-Sicherheit",
    "KV-Recht", "Leitlinien", "Markt", "Medizinprodukte", "Nutzenbewertung",
    "PKV", "Prävention", "Praxismanagement", "Public Health", "Qualität",
    "Röntgen", "Selbstverwaltung", "Sozialrecht", "Stellungnahmen",
    "Strategien", "TI", "Tarifrecht", "Vergütung", "Verordnungen",
    "Versorgung", "Wissenschaft", "Zulassung",
]
SOURCE_RELEVANT_ROLES = [
    "Abrechnung", "IT", "MFA", "MFA/ZFA", "Praxisinhaber",
    "Praxismanagement", "QM/Hygiene", "ZFA", "ZMV/Abrechnung",
    "Zahnärztlicher Dienst", "Ärztlicher Dienst", "Ärztlicher/Zahnärztlicher Dienst",
]
SOURCE_ZUGANG_OPTIONS = [
    "öffentlich",
    "öffentlich/teilweise Login",
    "öffentlich/teilweise Mitgliederportal",
    "öffentlich/teilweise Paywall",
    "öffentlich/teilweise Volltext",
    "öffentlich/teilweise Lizenz",
    "öffentlich/Interaktion Login",
    "teilweise Paywall",
    "kommerziell",
    "Login/kommerziell",
]
SOURCE_UPDATE_OPTIONS = [
    "laufend", "täglich", "täglich/wöchentlich", "wöchentlich",
    "laufend/änderungsbezogen", "monatlich/änderungsbezogen", "monatlich",
    "quartalsweise/laufend", "quartalsweise", "änderungsbezogen",
    "ereignisbezogen", "jährlich",
]
SOURCE_INGESTION_METHODS = [
    ("scrape",  "Scrape",       "HTML-Seiten automatisiert abrufen und auslesen"),
    ("feed",    "Feed / API",   "RSS-, Atom- oder API-Endpunkte abonnieren"),
    ("pdf",     "PDF",          "Dokumente herunterladen und extrahieren"),
    ("search",  "Suche / Login","Suche, Login-Bereich oder Partnerschaftszugang"),
]
SOURCE_PRIORITIES = ["hoch", "mittel", "niedrig"]
SOURCE_STATUSES   = ["geplant", "in_recherche", "aktiv", "inaktiv"]
SOURCE_STATUS_LABELS = {
    "geplant":       "Geplant",
    "in_recherche":  "In Recherche",
    "aktiv":         "Aktiv",
    "inaktiv":       "Inaktiv",
}

@app.route("/admin/sources", methods=["GET", "POST"])
@role_required("admin", "superadmin")
def sources():
    cfg = load_settings()
    if request.method == "POST":
        action = request.form.get("action", "")
        sources_list = load_sources()

        def _endpoints_from_form(form):
            endpoints = []
            for i in range(1, 11):
                url      = form.get(f"ep_{i}_url", "").strip()
                agent    = form.get(f"ep_{i}_agent", "").strip()
                label    = form.get(f"ep_{i}_label", "").strip()
                selector = form.get(f"ep_{i}_selector", "").strip()
                if url:
                    ep = {"url": url, "agent": agent, "label": label}
                    if selector:
                        ep["selector"] = selector
                    endpoints.append(ep)
            return endpoints

        if action == "new":
            src = {
                "id":                   str(uuid.uuid4()),
                "kuerzel":              request.form.get("kuerzel", "").strip(),
                "name":                 request.form.get("name", "").strip(),
                "url":                  request.form.get("url", "").strip(),
                "region":               request.form.get("region", "Bundesweit").strip(),
                "endpoints":            _endpoints_from_form(request.form),
                "primary_category":     request.form.get("primary_category", "Sonstiges"),
                "secondary_categories": request.form.getlist("secondary_categories"),
                "relevant_roles":       request.form.getlist("relevant_roles"),
                "ingestion_methods":    request.form.getlist("ingestion_methods"),
                "priority":             request.form.get("priority", "mittel"),
                "status":               request.form.get("status", "").strip(),
                "zugang":               request.form.get("zugang", "").strip(),
                "expected_update":      request.form.get("expected_update", "").strip(),
                "notes":                request.form.get("notes", "").strip(),
                "created_at":           datetime.now().strftime("%Y-%m-%d"),
            }
            sources_list.append(src)
            save_sources(sources_list)
            flash("Quelle angelegt.", "success")

        elif action == "edit":
            sid = request.form.get("source_id", "")
            for s in sources_list:
                if s["id"] == sid:
                    s["kuerzel"]              = request.form.get("kuerzel", "").strip()
                    s["name"]                 = request.form.get("name", "").strip()
                    s["url"]                  = request.form.get("url", "").strip()
                    s["region"]               = request.form.get("region", "Bundesweit").strip()
                    s["endpoints"]            = _endpoints_from_form(request.form)
                    s["primary_category"]     = request.form.get("primary_category", "Sonstiges")
                    s["secondary_categories"] = request.form.getlist("secondary_categories")
                    s["relevant_roles"]       = request.form.getlist("relevant_roles")
                    s["ingestion_methods"]    = request.form.getlist("ingestion_methods")
                    s["priority"]             = request.form.get("priority", "mittel")
                    s["status"]               = request.form.get("status", "").strip()
                    s["zugang"]               = request.form.get("zugang", "").strip()
                    s["expected_update"]      = request.form.get("expected_update", "").strip()
                    s["notes"]                = request.form.get("notes", "").strip()
                    agent_hints = []
                    for i in ("1", "2"):
                        agent = request.form.get(f"agent_hint_{i}_agent", "").strip()
                        text  = request.form.get(f"agent_hint_{i}_text", "").strip()
                        if agent or text:
                            agent_hints.append({"agent": agent, "text": text})
                    s["agent_hints"] = agent_hints
                    break
            save_sources(sources_list)
            flash("Quelle aktualisiert.", "success")

        elif action == "delete":
            sid = request.form.get("source_id", "")
            save_sources([s for s in sources_list if s["id"] != sid])
            flash("Quelle gelöscht.", "success")

        elif action == "hints":
            cfg["source_prompt_hints"]      = request.form.get("source_prompt_hints", "").strip()
            cfg["source_output_format"]     = request.form.get("source_output_format", "").strip()
            save_settings(cfg)
            flash("Hinweise gespeichert.", "success")

        return redirect(url_for("sources"))

    default_output_fmt = (
        "**[KÜRZEL] Quelle:** Name der Quelle\n"
        "**Datum:** TT.MM.JJJJ (soweit bekannt)\n"
        "**Titel:** Kurzer beschreibender Titel\n"
        "**Zusammenfassung:** 2–4 Sätze, die den Inhalt und die Relevanz für Gesundheitseinrichtungen erklären\n"
        "**Betroffene Rollen:** (z.B. Praxisinhaber, Abrechnung, QM, Datenschutz)\n"
        "**Priorität:** Hoch / Mittel / Niedrig\n"
        "**Link:** Direkter Link zur Quelle\n\n---"
    )
    sources_list = load_sources()
    hints = cfg.get("source_prompt_hints", "")
    source_output_format = cfg.get("source_output_format", default_output_fmt)
    from datetime import date, timedelta
    from collections import Counter
    _today = date.today()
    cutoff_180 = (_today - timedelta(days=180)).isoformat()
    cutoff_30  = (_today - timedelta(days=30)).isoformat()
    _sigs = load_signals()
    sig_counts = Counter()
    sig_counts_30 = Counter()
    for s in _sigs:
        k = (s.get("kuerzel") or s.get("source") or "").strip().upper()
        d = s.get("date") or s.get("created_at") or ""
        if k and d >= cutoff_180:
            sig_counts[k] += 1
        if k and d >= cutoff_30:
            sig_counts_30[k] += 1
    # Dead endpoints per kuerzel
    dead_eps = {}
    try:
        import os as _os
        _dead_path = _os.path.join(DATA_DIR, "frank_dead_scrapes.json")
        if _os.path.exists(_dead_path):
            with open(_dead_path) as _f:
                _dead_data = json.load(_f)
            for _ep in _dead_data.get("dead_scrapes", []):
                _k = (_ep.get("kuerzel") or "").strip().upper()
                if _k:
                    dead_eps.setdefault(_k, []).append({
                        "url": _ep.get("url",""),
                        "errors": _ep.get("consecutive_errors", 0),
                        "last_error": _ep.get("last_error",""),
                    })
    except Exception:
        pass
    return render_template("sources.html",
        sources=sources_list, hints=hints,
        sig_counts=sig_counts, sig_counts_30=sig_counts_30, dead_eps=dead_eps,
        source_output_format=source_output_format,
        source_primary_categories=SOURCE_PRIMARY_CATEGORIES,
        source_secondary_categories=SOURCE_SECONDARY_CATEGORIES,
        source_relevant_roles=SOURCE_RELEVANT_ROLES,
        source_ingestion_methods=SOURCE_INGESTION_METHODS,
        source_zugang_options=SOURCE_ZUGANG_OPTIONS,
        source_update_options=SOURCE_UPDATE_OPTIONS,
        source_priorities=SOURCE_PRIORITIES,
        source_statuses=SOURCE_STATUSES,
        source_status_labels=SOURCE_STATUS_LABELS,
        region_options=REGION_OPTIONS)

@app.route("/admin/sources/import", methods=["POST"])
@role_required("admin", "superadmin")
def sources_import():
    rows = request.get_json(silent=True) or []
    if not rows:
        return jsonify({"ok": False, "msg": "Keine Daten"}), 400
    sources_list = load_sources()
    added = 0
    for row in rows[:20]:
        name = (row.get("name") or "").strip()
        if not name:
            continue
        sources_list.append({
            "id":                   str(uuid.uuid4()),
            "kuerzel":              (row.get("kuerzel") or "").strip(),
            "name":                 name,
            "url":                  (row.get("url") or "").strip(),
            "primary_category":     row.get("primary_category") or row.get("category") or "Sonstiges",
            "secondary_categories": row.get("secondary_categories") if isinstance(row.get("secondary_categories"), list) else [],
            "relevant_roles":       row.get("relevant_roles") if isinstance(row.get("relevant_roles"), list) else [],
            "priority":             row.get("priority") or "mittel",
            "status":               (row.get("status") or "").strip(),
            "zugang":               (row.get("zugang") or "").strip(),
            "expected_update":      (row.get("expected_update") or "").strip(),
            "notes":      (row.get("notes") or "").strip(),
            "created_at": datetime.now().strftime("%Y-%m-%d"),
        })
        added += 1
    save_sources(sources_list)
    return jsonify({"ok": True, "added": added})


# ── 403 handler ───────────────────────────────────────────────────────────────

@app.errorhandler(403)
def forbidden(e):
    return render_template("403.html"), 403


# ── Deploy webhook ────────────────────────────────────────────────────────────

@app.route("/deploy", methods=["POST"])
def deploy():
    import signal as _signal
    token = request.headers.get("X-Deploy-Token", "")
    if not DEPLOY_TOKEN or not hmac.compare_digest(token, DEPLOY_TOKEN):
        abort(403)
    repo = os.path.dirname(os.path.abspath(__file__))
    try:
        subprocess.run(["git", "pull", "--ff-only"], cwd=repo, check=True, capture_output=True)
        # Send SIGHUP to gunicorn master → graceful reload of all workers
        os.kill(os.getppid(), _signal.SIGHUP)
        return jsonify({"ok": True, "msg": "Pulled and reloading"})
    except subprocess.CalledProcessError as e:
        return jsonify({"ok": False, "msg": str(e)}), 500


if __name__ == "__main__":
    app.run(debug=True, port=5001)
