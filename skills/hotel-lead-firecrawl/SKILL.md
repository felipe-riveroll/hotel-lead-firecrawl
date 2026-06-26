---
name: hotel-lead-firecrawl
description: "Use when finding small hotel leads (<30 rooms) with website, phone (E.164), and email via SearXNG discovery + Firecrawl scraping. Outputs CRM-ready CSV."
when_to_use: "hotel lead", "small hotel", "menos de 30 habitaciones", "hoteles pequeños", "SearXNG", "Firecrawl", "scrape hoteles", "lead generation hotels", "cold outreach hotels"
allowed-tools: Bash(firecrawl *) Bash(uv run *) Bash(curl *)
version: 1.0.0
author: felipe-riveroll
license: MIT
metadata:
  hermes:
    tags: [leads, scraping, hotels, firecrawl, searxng, data-extraction]
    related_skills: [lead-scraping]
---

# Hotel Lead Firecrawl 🔥

**SearXNG** metasearch + **Firecrawl** scraping pipeline for finding small hotel leads.

## Overview

Two-phase pipeline:

1. **SearXNG** — metasearch for hotel website discovery by location
2. **Firecrawl** — scrape each hotel for contact data (phone, email)
3. **phonenumbers** — normalize phones to E.164 format
4. **CSV output** — UTF-8 BOM, CRM-ready

## When to Use

- User wants hotel leads in a specific region (<30 rooms)
- User needs phone (E.164) + email + website contact data
- User mentions SearXNG, Firecrawl, or both together
- CSV output needed for CRM import or cold outreach

### Don't use for

- Large hotel chains (>100 rooms) — use general `lead-scraping` skill
- OTAs (Booking, Expedia, Tripadvisor) — the pipeline filters these
- Non-hotel businesses

## Prerequisites & Setup

### 1. Install Firecrawl CLI

```bash
npm install -g firecrawl-cli
# Get API key at https://www.firecrawl.dev/ → Settings → API Keys
export FIRECRAWL_API_KEY=fc-your-key-here
firecrawl --status          # verify
```

### 2. SearXNG (optional, only needed for `--location`)

```bash
docker run -d --name searxng -p 8888:8080 searxng/searxng
# Verify: curl -s "http://localhost:8888/search?q=test&format=json" | head -c 200
```

With `--seeds` (direct URLs) SearXNG is not needed.

### 3. Python deps

```bash
pip install requests phonenumbers
# Or with uv: uv add requests phonenumbers
```

## Usage

### Quick start

```bash
# SearXNG discovery
python scripts/hotel_lead_firecrawl.py \
  --location "Pátzcuaro, Michoacán" \
  --output leads_patzcuaro.csv \
  --region MX \
  --max-hotels 20

# Direct URLs (no SearXNG)
python scripts/hotel_lead_firecrawl.py \
  --seeds "https://ejemplo.com/hotel1" "https://ejemplo.com/hotel2" \
  --output leads.csv

# Custom SearXNG instance
python scripts/hotel_lead_firecrawl.py \
  --searxng-url "https://searx.mi-instancia.com" \
  --location "Morelia" \
  --output leads_morelia.csv

# High concurrency
python scripts/hotel_lead_firecrawl.py \
  --location "Puerto Vallarta" \
  --concurrency 5 \
  --max-hotels 30 \
  --output leads_vallarta.csv
```

### All options

| Option | Default | Description |
|--------|---------|-------------|
| `--location` | — | City/region to search (e.g. `"Pátzcuaro, Michoacán"`) |
| `--seeds` | — | Direct hotel URLs (skips SearXNG) |
| `--output`, `-o` | `hotel_leads.csv` | Output CSV path |
| `--region` | `MX` | ISO country code for phone normalization |
| `--max-hotels` | `15` | Max hotels to scrape |
| `--searxng-url` | `http://localhost:8888` | SearXNG API base URL |
| `--firecrawl-key` | `FIRECRAWL_API_KEY` env | Firecrawl API key |
| `--concurrency` | `3` | Parallel scrapes (max recommended: 5) |
| `--skip-searxng` | `false` | Don't use SearXNG even without --seeds |

## Output

**CSV** (UTF-8 BOM, Excel-compatible):

```csv
hotel_name,website,telefono_e164,telefono_raw,email,habitaciones,categoria,notas
"Hotel Posada de la Salud","https://posadadelasalud.com","+524343423456","434 342 3456","reservas@posadadelasalud.com",12,pequeno,
```

Columns:
| Column | Content |
|--------|---------|
| `hotel_name` | Extracted from OG:title / page title |
| `website` | Source URL |
| `telefono_e164` | E.164 format (semicolon-separated if multiple) |
| `telefono_raw` | Original phone strings as found |
| `email` | Email addresses (semicolon-separated) |
| `habitaciones` | Room count (or empty if not found) |
| `categoria` | `pequeno` (≤30) or `grande` (>30) |
| `notas` | Flags: no room count, scrape failure, etc. |

**JSON** (same base path, `.json` extension):
```json
[
  {
    "url": "https://ejemplo.com/hotel",
    "hotel_name": "Hotel Ejemplo",
    "phones_e164": ["+524343423456"],
    "emails": ["reservas@ejemplo.com"],
    "room_count": 12,
    "is_small": true,
    "notes": ""
  }
]
```

## Pipeline Details

### Phase 1: SearXNG Discovery

The script generates 5 intent-based Spanish queries and sends them to SearXNG's JSON API:

```
GET /search?q=hoteles+LOCATION+contacto+telefono+email&format=json&language=es&pageno=1
```

Results are filtered:
- **Removed**: OTAs (Booking, Expedia, Tripadvisor, Despegar, etc.)
- **Removed**: Social media (Facebook, Instagram, Twitter)
- **Kept**: Hotel-related URLs and unknown URLs (flagged)
- **Deduplicated** by URL

### Phase 2: Firecrawl Scrape

```bash
firecrawl scrape "https://hotel.com" --json --format markdown
```

The markdown content is parsed for contact data. The CLI is called via `subprocess`; the API key is passed as `--api-key` or via `FIRECRAWL_API_KEY` env var.

### Phase 3: Extract & Normalize

| Field | Method | Example |
|-------|--------|---------|
| Email | `[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,24}` | `reservas@hotel.com` |
| Phone | `\+?\d[\d\s()./-]{6,}\d` → phonenumbers E.164 | `+52343423456` |
| Room count | `(\d+)\s*(habitacion|cuartos|rooms|suites)` | `12` |
| Hotel name | OG:title → title tag → domain | `"Hotel Posada"` |

Phone normalization uses Google's libphonenumber via the `phonenumbers` Python package. `--region` (default: `MX`) provides country context. Falls back to digit-only with leading `+` when libphonenumber is unavailable.

### Phase 4: Qualify

- **pequeno**: ≤30 rooms, or no room count found (flagged in `notas`)
- **grande**: >30 rooms (included but flagged with actual count)

### Phase 5: Output

CSV (UTF-8 BOM) + JSON files generated simultaneously in the output path.

## Manual Supplementation

When Firecrawl fails (bot detection, JS-heavy, CAPTCHA, Cloudflare):

1. Navigate with browser to the hotel website
2. Extract all text via DevTools console:
   ```js
   document.body.innerText
   ```
3. Find emails manually:
   ```js
   document.body.innerText.match(/[\w\.-]+@[\w\.-]+\.\w+/g)
   ```
4. Search for phone patterns and append findings to the CSV

## Common Pitfalls

1. **SearXNG no devuelve resultados.** El formato JSON puede estar deshabilitado en instancias públicas. Verifica: `curl "http://localhost:8888/search?q=test&format=json"`. Si falla, usa `--seeds` con URLs directas.

2. **Firecrawl no instalado.** `npm install -g firecrawl-cli` primero. Verifica con `firecrawl --status`.

3. **Error de API key en Firecrawl.** La versión gratuita tiene rate limits. Consigue una key en https://www.firecrawl.dev/ y pásala con `--firecrawl-key` o `FIRECRAWL_API_KEY`.

4. **phonenumbers no instalado.** `pip install phonenumbers` o `uv add phonenumbers`. Sin esto la normalización E.164 será básica.

5. **Hoteles sin teléfono ni email público.** Muchos hoteles pequeños solo usan WhatsApp o formulario web. Se marcan con `?` en el resumen.

6. **Falsos positivos de SearXNG.** Directorios locales pueden aparecer como hoteles. Revisa la lista de URLs antes de scrapear.

7. **Concurrencia muy alta.** Más de 5 scrapes simultáneos causan timeouts. Empieza con `--concurrency 3`.

8. **SearXNG Docker no arranca.** Asegúrate de que Docker Desktop esté instalado y el puerto 8888 esté libre.

## Verification Checklist

- [ ] SearXNG reachable: `curl "http://localhost:8888/search?q=test&format=json"`
- [ ] Firecrawl CLI: `firecrawl --status` returns OK
- [ ] Python deps: `pip install requests phonenumbers` completes
- [ ] Script runs: `python scripts/hotel_lead_firecrawl.py --seeds "https://example.com" --output test.csv`
- [ ] CSV has `telefono_e164` column with values starting with `+`
- [ ] JSON output matches CSV count
- [ ] Large hotels (>30 rooms) are flagged in `notas` but still included
