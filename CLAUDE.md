# TryPriceMe

A Flask + Playwright price-comparison web app. Searches multiple retailers in real time across US, UK, India, Australia, and Global regions.

## Stack

- **Backend**: `app.py` (Flask), `scraper.py` (Playwright + BeautifulSoup + requests)
- **Frontend**: `templates/index.html`, `static/app.js`, `static/style.css`
- **No database** — all results fetched live on every search

## Running the app

```powershell
py app.py
# Visit http://localhost:5000
```

For eBay API (more reliable than scraping):
```powershell
$env:EBAY_APP_ID = "youraaaaas-app-id"
$env:EBAY_CERT_ID = "your-cert-id"
py app.py
```

Get free eBay keys at https://developer.ebay.com (takes ~5 min, free developer account).

## Dependencies

```powershell
pip install -r requirements.txt
playwright install chromium
```

`playwright-stealth` is optional but recommended — install it to improve bot detection evasion:
```powershell
pip install playwright-stealth
```

## Architecture

### `scraper.py`

- `REGIONS` dict — maps region codes (`us`, `uk`, `in`, `au`, `global`) to label/currency/symbol metadata
- `STORE_REGIONS` dict — maps region codes to lists of scraper functions
- `_scrape_page(url, wait_selector, ...)` — single shared Playwright helper; uses `with sync_playwright()` context manager, applies `_STEALTH_JS` init script, waits `"load"`, scrolls 600px + waits 1500ms before checking selector
- `scrape_all_sites(product, region)` — runs all region scrapers concurrently via `ThreadPoolExecutor(max_workers=min(len(scrapers), 4))`
- Results are sorted by price ascending; items with `price=None` are filtered out

### eBay dual-path in `scrape_ebay()`

1. **API path** — if `EBAY_APP_ID` + `EBAY_CERT_ID` env vars are set, uses eBay Browse API with cached OAuth token (`_ebay_token_cache`). Reliable, no bot detection.
2. **Scraper fallback** — Playwright browser scraping if no API keys are present.

### `app.py`

- `GET /api/search?q=...&region=...` — returns JSON with `results`, `count`, `best_price`, `avg_price`, `highest_price`, `currency`, `symbol`, `region`, `region_label`
- Imports `REGIONS` and `scrape_all_sites` from `scraper.py`

### Frontend (`static/app.js`)

- `currentRegion` tracks selected region
- `REGION_STORES` maps regions to store name arrays (used for source badges)
- `SOURCE_CLASSES` maps source names → CSS class names (all Amazon variants → `tag-Amazon`)
- `updateSourceBadges(region)` — repopulates `.sources` div on region change
- Each result card uses `r.currency` for per-result symbol via `CURRENCY_SYMBOLS`

## Region → Store mapping

| Region | Stores |
|--------|--------|
| `us` | Amazon, eBay, Walmart, Best Buy, Target, Newegg |
| `uk` | Amazon UK, eBay UK, Argos, Currys |
| `in` | Amazon IN, Flipkart |
| `au` | Amazon AU, JB Hi-Fi |
| `global` | Amazon, eBay, AliExpress, Newegg |

## Bot detection notes

- Amazon, Walmart, and eBay (without API keys) use aggressive bot detection
- `_STEALTH_JS` patches `navigator.webdriver`, `navigator.plugins`, `window.chrome`, `navigator.permissions` — applied via `context.add_init_script()` before any page script runs
- `playwright-stealth` package applied on top if installed (optional)
- eBay API keys bypass scraping entirely — recommended for reliable eBay results

## Fragile selectors

- **Flipkart**: Generated class names (e.g. `._1AtVbE`) rotate on each deploy. Uses stable `div[data-id]` as container selector with multiple class-pattern fallbacks for title/price.
- **JB Hi-Fi**: Uses `[class*="ProductCard"]` pattern matching since class names contain hashes.
- **AliExpress**: Class selectors may need updating if AliExpress redeploys their frontend.

## Diagnostic tool

`test_scraper.py` — runs eBay, Amazon, Walmart with a visible browser (`headless=False`) and saves `debug_*.png` screenshots. Run it standalone (stop `app.py` first) to diagnose selector failures.
