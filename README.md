# Hotel Lead Firecrawl 🔥

**SearXNG** + **Firecrawl** pipeline for finding small hotel leads (<30 rooms) with website, phone (E.164), and email. Outputs CRM-ready CSV.

## Installation

### Claude Code

```bash
npx skills add https://github.com/felipe-riveroll/hotel-lead-firecrawl --skill hotel-lead-firecrawl
```

### Hermes Agent

Copia los archivos a `~/.hermes/skills/software-development/hotel-lead-firecrawl/` o instala desde este repo:

```bash
git clone https://github.com/felipe-riveroll/hotel-lead-firecrawl.git
cp -r hotel-lead-firecrawl/skills/hotel-lead-firecrawl ~/.hermes/skills/software-development/
```

## Prerrequisitos

| Herramienta | Instalación |
|-------------|-------------|
| **Firecrawl CLI** | `npm install -g firecrawl-cli` |
| **Firecrawl API Key** | `firecrawl login --api-key fc-...` o `export FIRECRAWL_API_KEY=fc-...` |
| **SearXNG** (opcional) | `docker run -d --name searxng -p 8888:8080 searxng/searxng` |
| **phonenumbers** | `pip install phonenumbers` o `uv add phonenumbers` |

## Quick Start

```bash
# Descubrimiento via SearXNG
python scripts/hotel_lead_firecrawl.py \
  --location "Pátzcuaro, Michoacán" \
  --output leads.csv

# URLs directas (sin SearXNG)
python scripts/hotel_lead_firecrawl.py \
  --seeds "https://hotel-ejemplo.com/contacto" \
  --output leads.csv
```

## Output

| Archivo | Formato |
|---------|---------|
| `leads.csv` | UTF-8 BOM, teléfonos en E.164 |
| `leads.json` | Datos estructurados |

### Columnas del CSV

`hotel_name | website | telefono_e164 | telefono_raw | email | habitaciones | categoria | notas`

## Pipeline

1. **SearXNG** — Busca hoteles por ubicación en español
2. **Firecrawl** — Scrapea cada sitio web
3. **phonenumbers** — Normaliza teléfonos a E.164
4. **Filtro** — Clasifica <30 / >30 habitaciones
5. **CSV+JSON** — Output listo para CRM

## License

MIT
