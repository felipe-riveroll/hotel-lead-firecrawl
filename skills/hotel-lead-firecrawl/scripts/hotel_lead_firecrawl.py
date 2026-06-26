#!/usr/bin/env python3
"""Hotel Lead Firecrawl — SearXNG + Firecrawl lead discovery for small hotels (<30 rooms).

Finds hotel websites via SearXNG metasearch, scrapes contact data via Firecrawl,
normalizes phones to E.164 using Google libphonenumber, and outputs CSV + JSON.

Usage examples:

    # Discover via SearXNG and scrape
    python scripts/hotel_lead_firecrawl.py \\
        --location "Pátzcuaro, Michoacán" \\
        --output leads_patzcuaro.csv

    # Direct URLs (skip SearXNG)
    python scripts/hotel_lead_firecrawl.py \\
        --seeds "https://ejemplo.com/hotel" \\
        --output leads.csv

    # Custom SearXNG + more concurrency
    python scripts/hotel_lead_firecrawl.py \\
        --searxng-url "http://192.168.1.100:8888" \\
        --location "Morelia" \\
        --concurrency 5 \\
        --max-hotels 30

Requirements:
    - firecrawl-cli: npm install -g firecrawl-cli
    - Python: requests, phonenumbers (already in lead-scraper/ pyproject.toml)
    - SearXNG instance (optional with --seeds)
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import requests

try:
    import phonenumbers

    HAS_PHONENUMBERS = True
except ImportError:
    HAS_PHONENUMBERS = False

# ── Config from environment ──────────────────────────────────────────────

SEARXNG_URL = os.environ.get("SEARXNG_URL", "http://localhost:8888")
FIRECRAWL_API_KEY = os.environ.get("FIRECRAWL_API_KEY", "")
FIRECRAWL_API_URL = os.environ.get("FIRECRAWL_API_URL", "https://api.firecrawl.dev")

# ── Regex patterns ───────────────────────────────────────────────────────

EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,24}")
PHONE_RAW_RE = re.compile(r"\+?\d[\d\s()./\-]{6,}\d")
ROOM_RE = re.compile(r"(?:(\d+)\s*(?:habitacion(?:es)?|cuartos|rooms?|suites?|"
                      r"alojamientos?|departamentos?|unidades?|recamaras?))",
                      re.IGNORECASE)

# Domain/URL patterns to skip (OTAs, aggregators, social media)
SKIP_DOMAINS_RE = re.compile(
    r"(booking\.com|expedia\.|hotels\.com|kayak\.|priceline|trivago|"
    r"tripadvisor|despegar|almundo|hoteles\.com|"
    r"facebook\.|twitter\.|instagram\.|youtube\.|linkedin\.)",
    re.IGNORECASE,
)

HOTEL_KEYWORDS_RE = re.compile(
    r"(hotel|hostal|posada|boutique|inn|motel|cabaña|cabana|villa|suites|"
    r"resort|lodge|hacienda|casona|estancia|hospedaje|alojamiento)",
    re.IGNORECASE,
)

# ── Helpers ───────────────────────────────────────────────────────────────


def normalize_phone(raw: str, default_region: str = "MX") -> str:
    """Return E.164 string, or empty string if not parseable.

    Uses Google libphonenumber when available; falls back to digit-only
    concatenation with a leading + for strings 7-15 digits long.
    """
    if HAS_PHONENUMBERS:
        try:
            num = phonenumbers.parse(raw, default_region or None)
            if phonenumbers.is_valid_number(num):
                return phonenumbers.format_number(
                    num, phonenumbers.PhoneNumberFormat.E164
                )
            if phonenumbers.is_possible_number(num):
                return phonenumbers.format_number(
                    num, phonenumbers.PhoneNumberFormat.E164
                )
        except phonenumbers.NumberParseException:
            pass

    # Fallback: just digits with leading +
    digits = re.sub(r"\D", "", raw)
    if 7 <= len(digits) <= 15:
        return "+" + digits
    return ""


def extract_emails(text: str) -> list[str]:
    """Return unique email addresses found in text, filtering out image/js files."""
    candidates = set(EMAIL_RE.findall(text))
    return sorted(
        e
        for e in candidates
        if not any(
            e.endswith(ext)
            for ext in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg",
                        ".bmp", ".tiff", ".ico", ".css", ".js")
        )
        and not e.startswith("data:")
    )


def extract_phones(text: str, region: str = "MX") -> list[dict]:
    """Return [{raw, e164}] from text."""
    seen: dict[str, str] = {}
    for m in PHONE_RAW_RE.findall(text):
        cleaned = m.strip()
        if not cleaned:
            continue
        e164 = normalize_phone(cleaned, region)
        if e164:
            # Keep the shortest raw representation for the same E.164
            if e164 not in seen or len(cleaned) < len(seen[e164]):
                seen[e164] = cleaned
    return [{"raw": r, "e164": e} for e, r in seen.items()]


def extract_room_count(text: str) -> int | None:
    """Return the highest room number found in text, or None."""
    matches = ROOM_RE.findall(text)
    if matches:
        numbers = [int(m) for m in matches if m.isdigit()]
        return max(numbers) if numbers else None
    return None


def is_small_hotel(text: str, max_rooms: int = 30) -> bool:
    """Return True if hotel has ≤max_rooms or count could not be determined."""
    count = extract_room_count(text)
    if count is not None:
        return count <= max_rooms
    return True  # unknown → assume small (will be flagged in notes)


def classify_url(url: str) -> str:
    """Classify a URL: 'hotel', 'ota', 'social', or 'unknown'."""
    lower = url.lower()
    if SKIP_DOMAINS_RE.search(lower):
        return "ota"
    if any(d in lower for d in ("facebook.com", "twitter.com", "instagram.com",
                                 "youtube.com", "linkedin.com", "tiktok.com")):
        return "social"
    if HOTEL_KEYWORDS_RE.search(lower):
        return "hotel"
    return "unknown"


# ── SearXNG Discovery ────────────────────────────────────────────────────


def searxng_search(query: str, searxng_url: str, pages: int = 2) -> list[dict]:
    """Query SearXNG JSON API. Returns list of {url, title, snippet}."""
    results: list[dict] = []
    for page in range(1, pages + 1):
        params: dict[str, Any] = {
            "q": query,
            "format": "json",
            "pageno": page,
            "language": "es",
            "categories": "web",
        }
        try:
            resp = requests.get(
                f"{searxng_url.rstrip('/')}/search",
                params=params,
                timeout=15,
                headers={"User-Agent": "HotelLeadFirecrawl/1.0"},
            )
            resp.raise_for_status()
            data = resp.json()
            for r in data.get("results", []):
                url = r.get("url", "")
                if not url or not url.startswith("http"):
                    continue
                results.append({
                    "url": url,
                    "title": r.get("title", ""),
                    "snippet": r.get("content", ""),
                })
            if not data.get("results"):
                break  # no more pages
            time.sleep(0.5)
        except requests.RequestException as e:
            print(f"[searxng]  Page {page} error: {e}", file=sys.stderr)
            break

    # Deduplicate by URL
    seen: set[str] = set()
    deduped: list[dict] = []
    for r in results:
        if r["url"] not in seen:
            seen.add(r["url"])
            deduped.append(r)
    return deduped


# ── Firecrawl Scrape ──────────────────────────────────────────────────────


def _find_firecrawl() -> str:
    """Locate the firecrawl CLI binary, handling Windows .cmd wrappers."""
    exe = shutil.which("firecrawl")
    if exe:
        return exe
    # Fallback: check common npm global locations
    candidates = [
        os.path.expanduser("~\\AppData\\Roaming\\npm\\firecrawl.cmd"),
        os.path.expanduser("~\\scoop\\apps\\nvm\\current\\nodejs\\nodejs\\firecrawl.cmd"),
        "/usr/local/bin/firecrawl",
        "/usr/bin/firecrawl",
    ]
    for c in candidates:
        if os.path.isfile(c):
            return c
    return "firecrawl"  # let it fail naturally


def firecrawl_scrape(url: str) -> dict[str, Any] | None:
    """Scrape URL via Firecrawl CLI. Returns {markdown, metadata} or None."""
    fc_cmd = _find_firecrawl()
    cmd = [fc_cmd, "scrape", url, "--json", "--format", "markdown"]
    if FIRECRAWL_API_KEY:
        cmd.extend(["--api-key", FIRECRAWL_API_KEY])
    env = os.environ.copy()
    if not FIRECRAWL_API_KEY and "FIRECRAWL_API_KEY" in env:
        # Let env var flow through if set
        pass

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
        )
        if result.returncode != 0:
            stderr = result.stderr.strip()
            if stderr:
                print(f"[firecrawl]  Stderr for {url}: {stderr}", file=sys.stderr)
            # Some versions output JSON to stdout even with non-zero exit
            if not result.stdout:
                return None

        data = json.loads(result.stdout)
        content = (data.get("data", {}).get("content", "")
                   or data.get("data", {}).get("markdown", ""))
        metadata = data.get("data", {}).get("metadata", {})
        if not content:
            return None
        return {"markdown": content, "metadata": metadata}

    except (subprocess.TimeoutExpired, json.JSONDecodeError) as e:
        print(f"[firecrawl]  Parse error for {url}: {e}", file=sys.stderr)
        return None
    except FileNotFoundError:
        print("[firecrawl]  'firecrawl' command not found. Install: npm install -g firecrawl-cli",
              file=sys.stderr)
        return None


# ── Lead extraction pipeline ──────────────────────────────────────────────


def process_hotel(url: str, region: str = "MX") -> dict[str, Any]:
    """Scrape one hotel URL and extract all contact data."""
    lead: dict[str, Any] = {
        "url": url,
        "hotel_name": "",
        "phones_raw": [],
        "phones_e164": [],
        "emails": [],
        "room_count": None,
        "is_small": True,
        "notes": "",
    }

    scraped = firecrawl_scrape(url)
    if not scraped:
        lead["notes"] = "Firecrawl no pudo scrapear la URL"
        return lead

    text = scraped.get("markdown", "")
    meta = scraped.get("metadata", {})

    # Hotel name: try OG title, page title, or domain
    lead["hotel_name"] = (
        meta.get("og:title", "")
        or meta.get("title", "")
        or urllib.parse.urlparse(url).netloc.replace("www.", "")
    ).strip()

    # Emails
    emails = extract_emails(text)
    lead["emails"] = emails

    # Phones
    phones = extract_phones(text, region)
    lead["phones_raw"] = [p["raw"] for p in phones]
    lead["phones_e164"] = [p["e164"] for p in phones]

    # Room count
    room_count = extract_room_count(text)
    lead["room_count"] = room_count
    if room_count is not None:
        lead["is_small"] = room_count <= 30
        if room_count > 30:
            lead["notes"] = f"Tiene {room_count} habitaciones (excede el límite de 30)"
    else:
        lead["is_small"] = True
        # Only flag no-room-count if we have other data — otherwise it's expected
        if not emails and not phones:
            pass  # already have a "no data" situation
        else:
            lead["notes"] = "No se encontró número de habitaciones — verificar manualmente"

    return lead


# ── Output ────────────────────────────────────────────────────────────────


def write_csv(leads: list[dict], path: str) -> None:
    """Write CSV with E.164 phones. UTF-8 BOM for Excel compatibility."""
    fieldnames = [
        "hotel_name", "website", "telefono_e164", "telefono_raw",
        "email", "habitaciones", "categoria", "notas",
    ]
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for lead in leads:
            row = {
                "hotel_name": lead.get("hotel_name", ""),
                "website": lead.get("url", ""),
                "telefono_e164": "; ".join(lead.get("phones_e164", [])),
                "telefono_raw": "; ".join(lead.get("phones_raw", [])),
                "email": "; ".join(lead.get("emails", [])),
                "habitaciones": str(lead.get("room_count") or ""),
                "categoria": "pequeno" if lead.get("is_small", True) else "grande",
                "notas": lead.get("notes", ""),
            }
            writer.writerow(row)

    print(f"\n  CSV escrito: {path} ({len(leads)} hoteles)")


def write_json(leads: list[dict], path: str) -> None:
    """Write structured JSON output."""
    with open(path, "w", encoding="utf-8") as f:
        json.dump(leads, f, ensure_ascii=False, indent=2)
    print(f"  JSON escrito: {path}")


def print_summary(leads: list[dict]) -> None:
    """Print a terminal summary with counts and per-lead details."""
    small = [l for l in leads if l.get("is_small", False)]
    with_phone = [l for l in leads if l.get("phones_e164")]
    with_email = [l for l in leads if l.get("emails")]
    with_both = [l for l in leads if l.get("phones_e164") and l.get("emails")]

    print(f"\n{'=' * 65}")
    print(f"  RESUMEN: {len(leads)} hoteles procesados")
    print(f"  {'Pequeños (≤30 hab / sin dato):':40s} {len(small)}")
    print(f"  {'Con teléfono:':40s} {len(with_phone)}")
    print(f"  {'Con email:':40s} {len(with_email)}")
    print(f"  {'Con teléfono + email:':40s} {len(with_both)}")
    print(f"{'=' * 65}\n")

    for i, l in enumerate(small, 1):
        tag = "+" if l.get("phones_e164") and l.get("emails") else \
              "t" if l.get("phones_e164") else \
              "@" if l.get("emails") else "?"
        name = (l.get("hotel_name", "") or l.get("url", ""))[:40]
        e164_str = ", ".join(l.get("phones_e164", [])) if l.get("phones_e164") else "—"
        email_str = l["emails"][0] if l.get("emails") else "—"
        rooms = str(l.get("room_count") or "?")
        print(f"  [{tag}] {name:40s}  tel={e164_str:20s}  email={email_str:30s}  rooms={rooms}")

    # List large hotels separately
    big = [l for l in leads if not l.get("is_small", False)]
    if big:
        print(f"\n  --- Hoteles GRANDES (>30 hab) excluidos del resumen ---")
        for l in big:
            name = (l.get("hotel_name", "") or l.get("url", ""))[:40]
            rooms = l.get("room_count", "?")
            print(f"     ✗ {name:40s}  rooms={rooms}")


# ── Main ──────────────────────────────────────────────────────────────────


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Hotel Lead Firecrawl — SearXNG + Firecrawl lead discovery",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
Ejemplos:
  # Descubrimiento via SearXNG
  python scripts/hotel_lead_firecrawl.py --location "Pátzcuaro, Michoacán"

  # URLs directas (sin SearXNG)
  python scripts/hotel_lead_firecrawl.py --seeds "https://hotel.com/contacto"

  # Personalizar SearXNG
  python scripts/hotel_lead_firecrawl.py --searxng-url "http://192.168.1.50:8888" \
      --location "Morelia" --concurrency 5

  # Output a ruta específica
  python scripts/hotel_lead_firecrawl.py --location "Puerto Vallarta" \
      -o leads_vallarta.csv --region MX --max-hotels 30

Requiere: firecrawl-cli (npm), SearXNG corriendo (o --seeds), requests, phonenumbers.
""",
    )
    parser.add_argument(
        "--location",
        help="Ciudad o región para buscar hoteles (ej: 'Pátzcuaro, Michoacán')",
    )
    parser.add_argument(
        "--seeds",
        nargs="*",
        help="URLs directas de hoteles (salta la búsqueda SearXNG)",
    )
    parser.add_argument(
        "--output", "-o",
        default="hotel_leads.csv",
        help="Archivo CSV de salida (default: hotel_leads.csv)",
    )
    parser.add_argument(
        "--region",
        default=os.environ.get("PHONE_REGION", "MX"),
        help="Código ISO 3166-1 alfa-2 para normalizar teléfonos (default: MX)",
    )
    parser.add_argument(
        "--max-hotels",
        type=int,
        default=15,
        help="Máximo de hoteles a scrapear (default: 15)",
    )
    parser.add_argument(
        "--searxng-url",
        help=f"URL base del API SearXNG (default: {SEARXNG_URL})",
    )
    parser.add_argument(
        "--firecrawl-key",
        help="API key de Firecrawl (o setear FIRECRAWL_API_KEY env var)",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=3,
        help="Número de scrapes simultáneos (default: 3, max recomendado: 5)",
    )
    parser.add_argument(
        "--skip-searxng",
        action="store_true",
        help="No usar SearXNG aunque no se pasen --seeds",
    )
    return parser.parse_args(argv)


def main() -> int:
    args = parse_args()

    # ── Apply overrides ────────────────────────────────────────────────
    global SEARXNG_URL, FIRECRAWL_API_KEY, FIRECRAWL_API_URL
    if args.searxng_url:
        SEARXNG_URL = args.searxng_url
    if args.firecrawl_key:
        FIRECRAWL_API_KEY = args.firecrawl_key
        os.environ["FIRECRAWL_API_KEY"] = args.firecrawl_key

    # Warn if phonenumbers is missing
    if not HAS_PHONENUMBERS:
        print("[!] phonenumbers no instalado. La normalización E.164 será básica (solo dígitos).",
              file=sys.stderr)
        print("    Instala: pip install phonenumbers  (o uv add phonenumbers)",
              file=sys.stderr)

    # ── Phase 1: Discover hotel URLs ────────────────────────────────────
    urls: list[str] = []

    if args.seeds:
        urls = list(dict.fromkeys(args.seeds))  # dedup preserving order
        print(f"\n=== Usando {len(urls)} URLs semilla ===")

    elif args.location and not args.skip_searxng:
        queries = [
            f'hoteles {args.location} contacto telefono email sitio web',
            f'hotel {args.location} reservas telefono email',
            f'hoteles boutique {args.location} contacto',
            f'posadas hospedaje {args.location} telefono',
            f'alojamiento {args.location} email contacto',
        ]

        print(f"\n=== Buscando hoteles en: {args.location} ===")
        print(f"    SearXNG: {SEARXNG_URL}")
        print()

        seen_urls: dict[str, str] = {}  # url -> source query
        for q in queries:
            print(f"  [searxng] Query: {q}")
            results = searxng_search(q, SEARXNG_URL)
            for r in results:
                url = r["url"]
                if url not in seen_urls:
                    seen_urls[url] = q
            print(f"    → {len(results)} resultados (total únicos: {len(seen_urls)})")
            if len(seen_urls) >= args.max_hotels * 2:
                print(f"    (suficientes URLs encontradas, deteniendo búsqueda)")
                break

        # Classify and filter URLs
        hotel_urls: list[str] = []
        for url in seen_urls:
            c = classify_url(url)
            if c == "hotel":
                hotel_urls.append(url)
            elif c == "unknown":
                # Include unknown but flag them
                hotel_urls.append(url)

        urls = hotel_urls
        print(f"\n  → {len(urls)} URLs de hoteles después de filtrar")

    elif args.location and args.skip_searxng:
        print("ERROR: --skip-searxng usado sin --seeds. No hay URLs para procesar.",
              file=sys.stderr)
        return 1

    else:
        print("ERROR: Necesitas --location (para búsqueda SearXNG) o --seeds (URLs directas).",
              file=sys.stderr)
        return 1

    if not urls:
        print("\nNo se encontraron URLs de hoteles.", file=sys.stderr)
        if args.location:
            print("Posibles causas:", file=sys.stderr)
            print("  1. SearXNG no está corriendo en", SEARXNG_URL, file=sys.stderr)
            print("  2. El JSON API está deshabilitado en la instancia", file=sys.stderr)
            print("  3. No hay resultados para esa ubicación", file=sys.stderr)
            print("\nPrueba: curl -s '" + SEARXNG_URL.rstrip("/") +
                  "/search?q=hotel&format=json' | head -c 200", file=sys.stderr)
        return 1

    urls = urls[:args.max_hotels]

    # ── Phase 2: Scrape and extract ─────────────────────────────────────
    print(f"\n=== Scrapeando {len(urls)} hoteles con Firecrawl ===")
    print(f"    Concurrencia: {args.concurrency}")
    print()

    leads: list[dict] = []
    completed = 0

    with ThreadPoolExecutor(max_workers=min(args.concurrency, 10)) as pool:
        fut_map = {
            pool.submit(process_hotel, url, args.region): url
            for url in urls
        }
        for fut in as_completed(fut_map):
            url = fut_map[fut]
            completed += 1
            try:
                lead = fut.result()
                leads.append(lead)
                name = (lead.get("hotel_name", "") or url)[:50]
                phones = lead.get("phones_e164", [])
                emails = lead.get("emails", [])
                p_str = f"tel={len(phones)}" if phones else ""
                e_str = f" email={len(emails)}" if emails else ""
                sep = " " if p_str and e_str else ""
                status = "+" if phones and emails else \
                         "t" if phones else \
                         "@" if emails else " "
                print(f"  [{completed:2d}/{len(urls)}] {status} {name:50s}  {p_str}{sep}{e_str}")
            except Exception as e:
                print(f"  [{completed:2d}/{len(urls)}] ✗ Error en {url}: {e}", file=sys.stderr)
                leads.append({
                    "url": url,
                    "hotel_name": url,
                    "phones_raw": [],
                    "phones_e164": [],
                    "emails": [],
                    "room_count": None,
                    "is_small": True,
                    "notes": f"Error durante scraping: {e}",
                })

    # ── Phase 3: Output ─────────────────────────────────────────────────
    print(f"\n{'=' * 65}")
    print("  GENERANDO ARCHIVOS DE SALIDA")
    print(f"{'=' * 65}")

    write_csv(leads, args.output)

    json_path = args.output.rsplit(".", 1)[0] + ".json"
    if json_path == args.output:
        json_path = args.output + ".json"
    write_json(leads, json_path)

    print_summary(leads)

    return 0


if __name__ == "__main__":
    sys.exit(main())
