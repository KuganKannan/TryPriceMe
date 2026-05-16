import re
import os
import json
import base64
import requests as http
from concurrent.futures import ThreadPoolExecutor, as_completed

REGIONS = {
    "us":     {"label": "United States", "currency": "USD", "symbol": "$"},
    "uk":     {"label": "United Kingdom", "currency": "GBP", "symbol": "£"},
    "in":     {"label": "India",          "currency": "INR", "symbol": "₹"},
    "au":     {"label": "Australia",      "currency": "AUD", "symbol": "A$"},
    "global": {"label": "Global",         "currency": "USD", "symbol": "$"},
}

MAX_WORKERS = 4

# Patches that defeat the most common JS-level headless browser detections
_STEALTH_JS = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
Object.defineProperty(navigator, 'languages', {get: () => ['en-US', 'en']});

// Fake plugin list (headless normally has 0)
Object.defineProperty(navigator, 'plugins', {
  get: () => {
    const fakes = [
      {name:'Chrome PDF Plugin',   filename:'internal-pdf-viewer', description:'Portable Document Format'},
      {name:'Chrome PDF Viewer',   filename:'mhjfbmdgcfjbbpaeojofohoefgiehjai', description:''},
      {name:'Native Client',       filename:'internal-nacl-plugin', description:''},
    ];
    const arr = Object.assign([], fakes, {
      item: i => fakes[i],
      namedItem: n => fakes.find(p => p.name === n),
      refresh: () => {},
    });
    arr.__proto__ = PluginArray.prototype;
    return arr;
  }
});

// chrome object (missing in headless)
window.chrome = {
  app: {isInstalled: false},
  runtime: {onConnect:{addListener(){}}, onMessage:{addListener(){}}},
  loadTimes: () => ({}),
  csi: () => ({}),
};

// Permissions shim (avoids detection via notifications query)
try {
  const _orig = navigator.permissions.query.bind(navigator.permissions);
  navigator.permissions.query = p =>
    p.name === 'notifications'
      ? Promise.resolve({state: Notification.permission})
      : _orig(p);
} catch(e) {}
"""

# Shared browser-like headers for requests-based fetches
_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Cache-Control": "max-age=0",
}


def parse_price(text: str) -> float | None:
    for sep in [" - ", "–", " to ", "~"]:
        if sep in text:
            text = text.split(sep)[0]
            break
    text = text.replace(",", "")
    match = re.search(r"\d+\.?\d*", text)
    return float(match.group()) if match else None


def _fetch_html(url: str, extra_headers: dict | None = None) -> str:
    """Lightweight HTTP-only fetch with browser headers. Returns '' on failure."""
    headers = {**_BROWSER_HEADERS, **(extra_headers or {})}
    try:
        resp = http.get(url, headers=headers, timeout=20, allow_redirects=True)
        if resp.status_code == 200:
            return resp.text
    except Exception:
        pass
    return ""


def _next_data(html: str) -> dict:
    """Extract the __NEXT_DATA__ JSON blob embedded by Next.js SSR pages."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    tag = soup.find("script", {"id": "__NEXT_DATA__"})
    if tag and tag.string:
        try:
            return json.loads(tag.string)
        except Exception:
            pass
    return {}


def _scrape_page(url: str, wait_selector: str, locale: str = "en-US",
                 timeout: int = 30000, selector_timeout: int = 20000):
    from bs4 import BeautifulSoup
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-blink-features=AutomationControlled",
                "--disable-dev-shm-usage",
                "--disable-infobars",
                "--window-size=1280,800",
            ],
        )
        try:
            context = browser.new_context(
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0.0.0 Safari/537.36"
                ),
                locale=locale,
                viewport={"width": 1280, "height": 800},
                extra_http_headers={
                    "Accept-Language": "en-US,en;q=0.9",
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                },
            )
            context.add_init_script(_STEALTH_JS)

            try:
                from playwright_stealth import stealth_sync  # type: ignore
                page = context.new_page()
                stealth_sync(page)
            except ImportError:
                page = context.new_page()

            page.goto(url, wait_until="load", timeout=timeout)
            page.evaluate("window.scrollBy(0, 600)")
            page.wait_for_timeout(1500)
            page.wait_for_selector(wait_selector, timeout=selector_timeout)
            return BeautifulSoup(page.content(), "html.parser")
        finally:
            browser.close()


# ── eBay — Official Browse API (free) ─────────────────────────────────────────
# Set env vars EBAY_APP_ID and EBAY_CERT_ID to use the API.
# Without keys the function falls back to browser scraping.

_ebay_token_cache: dict = {}

def _get_ebay_token(app_id: str, cert_id: str) -> str:
    import time
    cached = _ebay_token_cache.get("token")
    expires = _ebay_token_cache.get("expires", 0)
    if cached and time.time() < expires - 60:
        return cached
    creds = base64.b64encode(f"{app_id}:{cert_id}".encode()).decode()
    resp = http.post(
        "https://api.ebay.com/identity/v1/oauth2/token",
        headers={"Authorization": f"Basic {creds}",
                 "Content-Type": "application/x-www-form-urlencoded"},
        data="grant_type=client_credentials&scope=https://api.ebay.com/oauth/api_scope",
        timeout=10,
    )
    data = resp.json()
    token = data.get("access_token", "")
    _ebay_token_cache["token"] = token
    _ebay_token_cache["expires"] = time.time() + data.get("expires_in", 7200)
    return token


def scrape_ebay(product: str, domain: str = "com", currency: str = "USD") -> list[dict]:
    label = {"com": "eBay", "co.uk": "eBay UK"}.get(domain, f"eBay {domain}")
    app_id  = os.getenv("EBAY_APP_ID", "")
    cert_id = os.getenv("EBAY_CERT_ID", "")

    # ── Path A: official API ──
    if app_id and cert_id:
        try:
            token = _get_ebay_token(app_id, cert_id)
            marketplace = {"com": "EBAY_US", "co.uk": "EBAY_GB"}.get(domain, "EBAY_US")
            resp = http.get(
                "https://api.ebay.com/buy/browse/v1/item_summary/search",
                headers={"Authorization": f"Bearer {token}",
                         "X-EBAY-C-MARKETPLACE-ID": marketplace},
                params={"q": product, "limit": 10, "sort": "price"},
                timeout=15,
            )
            items = resp.json().get("itemSummaries", [])
            results = []
            for item in items:
                price_val = item.get("price", {}).get("value")
                if not price_val:
                    continue
                seller_feedback = item.get("seller", {})
                rating = None
                review_count = None
                feedback_pct = seller_feedback.get("feedbackPercentage")
                feedback_score = seller_feedback.get("feedbackScore")
                if feedback_pct:
                    try: rating = round(float(feedback_pct) / 20, 1)
                    except: pass
                if feedback_score:
                    try: review_count = int(feedback_score)
                    except: pass
                results.append({
                    "title":        item.get("title", ""),
                    "price":        float(price_val),
                    "source":       label,
                    "url":          item.get("itemWebUrl", ""),
                    "currency":     currency,
                    "rating":       rating,
                    "review_count": review_count,
                })
            if results:
                return results
        except Exception as e:
            print(f"[{label} API] error: {e} — falling back to scraper")

    # ── Path B: requests-based scrape (eBay is server-rendered) ──
    url = f"https://www.ebay.{domain}/sch/i.html?_nkw={product.replace(' ', '+')}&_sop=12"
    results = []
    try:
        html = _fetch_html(url, {"Accept-Language": "en-US,en;q=0.9"})
        if html:
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(html, "html.parser")
            items = soup.select(".s-item")
            if not items:
                raise ValueError("no .s-item in requests response — falling back to Playwright")
            for item in items[:8]:
                title_el = item.select_one(".s-item__title")
                price_el = item.select_one(".s-item__price")
                link_el  = item.select_one("a.s-item__link")
                if not title_el or not price_el:
                    continue
                title = title_el.get_text(strip=True)
                if title.lower() in ("shop on ebay", "results matching fewer words"):
                    continue
                results.append({
                    "title":        title,
                    "price":        parse_price(price_el.get_text(strip=True)),
                    "source":       label,
                    "url":          link_el["href"] if link_el else None,
                    "currency":     currency,
                    "rating":       None,
                    "review_count": None,
                })
            if results:
                return results
    except Exception as e:
        print(f"[{label}] requests attempt: {e}")

    # ── Path C: Playwright fallback ──
    try:
        soup = _scrape_page(url, ".s-item", selector_timeout=20000)
        for item in soup.select(".s-item")[:8]:
            title_el = item.select_one(".s-item__title")
            price_el = item.select_one(".s-item__price")
            link_el  = item.select_one("a.s-item__link")
            if not title_el or not price_el:
                continue
            title = title_el.get_text(strip=True)
            if title.lower() == "shop on ebay":
                continue
            results.append({
                "title":        title,
                "price":        parse_price(price_el.get_text(strip=True)),
                "source":       label,
                "url":          link_el["href"] if link_el else None,
                "currency":     currency,
                "rating":       None,
                "review_count": None,
            })
    except Exception as e:
        print(f"[{label}] Playwright fallback: {e}")
    return results


# ── Amazon (parametric for all regions) ──────────────────────────────────────

def scrape_amazon(product: str, domain: str = "com", currency: str = "USD") -> list[dict]:
    _labels = {"com": "Amazon", "co.uk": "Amazon UK", "in": "Amazon IN", "com.au": "Amazon AU"}
    label = _labels.get(domain, f"Amazon {domain}")
    url = f"https://www.amazon.{domain}/s?k={product.replace(' ', '+')}"
    results = []
    try:
        soup = _scrape_page(url, '[data-component-type="s-search-result"]')
        for item in soup.select('[data-component-type="s-search-result"]')[:8]:
            title_el    = item.select_one("h2 a span")
            price_whole = item.select_one(".a-price-whole")
            price_frac  = item.select_one(".a-price-fraction")
            link_el     = item.select_one("h2 a")
            if not title_el or not price_whole:
                continue
            frac = price_frac.get_text(strip=True) if price_frac else "00"
            price_str = price_whole.get_text(strip=True).replace(",", "") + frac
            href = link_el.get("href", "") if link_el else ""
            if href and not href.startswith("http"):
                href = f"https://www.amazon.{domain}" + href

            rating = None
            review_count = None
            for sel in ["i[class*='a-star'] span.a-icon-alt", "i.a-icon-star-small span.a-icon-alt",
                        "span[aria-label*='out of 5 stars']"]:
                el = item.select_one(sel)
                if el:
                    text = el.get("aria-label") or el.get_text(strip=True)
                    m = re.search(r"([\d.]+)\s+out of", text)
                    if m:
                        try: rating = float(m.group(1))
                        except: pass
                    break
            for sel in [".a-size-base.s-underline-text", ".a-size-small.s-underline-text",
                        "span.a-size-base[aria-label]"]:
                el = item.select_one(sel)
                if el:
                    text = el.get("aria-label") or el.get_text(strip=True)
                    m = re.search(r"[\d,]+", text)
                    if m:
                        try: review_count = int(m.group().replace(",", ""))
                        except: pass
                    if review_count:
                        break

            results.append({
                "title":        title_el.get_text(strip=True),
                "price":        parse_price(price_str),
                "source":       label,
                "url":          href,
                "currency":     currency,
                "rating":       rating,
                "review_count": review_count,
            })
    except Exception as e:
        print(f"[{label}] error: {e}")
    return results


# ── US stores ─────────────────────────────────────────────────────────────────

def scrape_walmart(product: str) -> list[dict]:
    url = f"https://www.walmart.com/search?q={product.replace(' ', '+')}"
    results = []

    # ── Method A: requests + __NEXT_DATA__ JSON (most reliable) ──
    try:
        html = _fetch_html(url, {
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": "https://www.google.com/",
            "sec-ch-ua": '"Chromium";v="124", "Google Chrome";v="124"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"Windows"',
        })
        if html:
            data = _next_data(html)
            search_result = (data.get("props", {})
                             .get("pageProps", {})
                             .get("initialData", {})
                             .get("searchResult", {}))
            for stack in search_result.get("itemStacks", []):
                for it in stack.get("items", []):
                    if len(results) >= 8:
                        break
                    name = it.get("name") or it.get("title") or ""
                    p_info = it.get("priceInfo", {})
                    price_val = (p_info.get("currentPrice", {}).get("price")
                                 or p_info.get("wasPrice", {}).get("price"))
                    if not name or not price_val:
                        continue
                    canon = it.get("canonicalUrl", "")
                    if canon and not canon.startswith("http"):
                        canon = "https://www.walmart.com" + canon
                    results.append({
                        "title":        name,
                        "price":        float(price_val),
                        "source":       "Walmart",
                        "url":          canon,
                        "currency":     "USD",
                        "rating":       it.get("averageRating"),
                        "review_count": it.get("numberOfReviews"),
                    })
            if results:
                return results
    except Exception as e:
        print(f"[Walmart] requests path: {e}")

    # ── Method B: Playwright fallback ──
    try:
        soup = _scrape_page(url, '[data-item-id]', selector_timeout=25000)
        for item in soup.select('[data-item-id]')[:8]:
            title_el = (item.select_one('[data-automation-id="product-title"]')
                        or item.select_one('span[class*="lh-title"]')
                        or item.select_one('[class*="product-title"]'))
            price_el = (item.select_one('[data-automation-id="product-price"]')
                        or item.select_one('div.price-main')
                        or item.select_one('[class*="price-current"]'))
            link_el  = item.select_one("a")
            if not title_el or not price_el:
                continue
            href = link_el["href"] if link_el else None
            if href and not href.startswith("http"):
                href = "https://www.walmart.com" + href
            rating = None
            review_count = None
            rating_el = (item.select_one('[data-automation-id="product-stars"]')
                         or item.select_one('[aria-label*="out of 5 stars"]'))
            if rating_el:
                text = rating_el.get("aria-label") or rating_el.get_text(strip=True)
                m = re.search(r"([\d.]+)\s+out of", text)
                if m:
                    try: rating = float(m.group(1))
                    except: pass
            review_el = item.select_one('[data-automation-id="product-reviews"]')
            if review_el:
                m = re.search(r"[\d,]+", review_el.get_text(strip=True))
                if m:
                    try: review_count = int(m.group().replace(",", ""))
                    except: pass
            results.append({
                "title":        title_el.get_text(strip=True),
                "price":        parse_price(price_el.get_text(strip=True)),
                "source":       "Walmart",
                "url":          href,
                "currency":     "USD",
                "rating":       rating,
                "review_count": review_count,
            })
    except Exception as e:
        print(f"[Walmart] Playwright path: {e}")
    return results


def scrape_bestbuy(product: str) -> list[dict]:
    url = f"https://www.bestbuy.com/site/searchpage.jsp?st={product.replace(' ', '+')}"
    results = []
    try:
        soup = _scrape_page(url, ".sku-item, [data-sku-id]", selector_timeout=25000)
        for item in (soup.select(".sku-item") or soup.select("[data-sku-id]"))[:8]:
            title_el = (item.select_one(".sku-title a")
                        or item.select_one("h4.sku-header a")
                        or item.select_one("[class*='product-title'] a"))
            price_el = (item.select_one(".priceView-customer-price span[aria-hidden='false']")
                        or item.select_one(".priceView-customer-price span")
                        or item.select_one("[data-testid='customer-price'] span")
                        or item.select_one("[class*='priceView'] span"))
            if not title_el or not price_el:
                continue
            href = title_el.get("href", "")
            if href and not href.startswith("http"):
                href = "https://www.bestbuy.com" + href
            rating = None
            review_count = None
            rating_el = item.select_one(".c-ratings-reviews") or item.select_one("[aria-label*='out of 5']")
            if rating_el:
                text = rating_el.get("aria-label") or rating_el.get_text(strip=True)
                m = re.search(r"([\d.]+)\s+out of", text)
                if m:
                    try: rating = float(m.group(1))
                    except: pass
                m2 = re.search(r"([\d,]+)\s+review", text)
                if m2:
                    try: review_count = int(m2.group(1).replace(",", ""))
                    except: pass
            results.append({
                "title":        title_el.get_text(strip=True),
                "price":        parse_price(price_el.get_text(strip=True)),
                "source":       "Best Buy",
                "url":          href,
                "currency":     "USD",
                "rating":       rating,
                "review_count": review_count,
            })
    except Exception as e:
        print(f"[Best Buy] error: {e}")
    return results


def scrape_target(product: str) -> list[dict]:
    url = f"https://www.target.com/s?searchTerm={product.replace(' ', '+')}"
    results = []
    try:
        wait_sel = (
            '[data-test="product-list-container"], '
            '[data-test*="GridItem"], '
            'li[data-test*="ProductCard"]'
        )
        soup = _scrape_page(url, wait_sel, selector_timeout=30000)
        items = (soup.select('[data-test="product-grid-item"]')
                 or soup.select('li[data-test*="ProductCard"]')
                 or soup.select('[data-test*="GridItem"]'))
        for item in items[:8]:
            title_el = (item.select_one('[data-test="product-title"]')
                        or item.select_one('a[data-test="product-title"]')
                        or item.select_one('[class*="ProductCardTitle"]'))
            price_el = (item.select_one('[data-test="current-price"]')
                        or item.select_one('span[data-test="product-price"]')
                        or item.select_one('[class*="Price"]'))
            link_el  = item.select_one("a")
            if not title_el or not price_el:
                continue
            href = link_el.get("href", "") if link_el else ""
            if href and not href.startswith("http"):
                href = "https://www.target.com" + href
            rating = None
            rating_el = item.select_one('[data-test="ratings"]') or item.select_one('[aria-label*="out of 5"]')
            if rating_el:
                text = rating_el.get("aria-label") or rating_el.get_text(strip=True)
                m = re.search(r"([\d.]+)\s+out of", text)
                if m:
                    try: rating = float(m.group(1))
                    except: pass
            results.append({
                "title":        title_el.get_text(strip=True),
                "price":        parse_price(price_el.get_text(strip=True)),
                "source":       "Target",
                "url":          href,
                "currency":     "USD",
                "rating":       rating,
                "review_count": None,
            })
    except Exception as e:
        print(f"[Target] error: {e}")
    return results


def scrape_newegg(product: str) -> list[dict]:
    url = f"https://www.newegg.com/p/pl?d={product.replace(' ', '+')}"
    results = []
    try:
        soup = _scrape_page(url, ".item-container", selector_timeout=20000)
        for item in soup.select(".item-container")[:8]:
            title_el = item.select_one(".item-title")
            price_el = item.select_one(".price-current")
            link_el  = item.select_one("a.item-title") or item.select_one("a.item-img")
            if not title_el or not price_el:
                continue
            rating = None
            review_count = None
            rating_el = item.select_one(".item-rating") or item.select_one("[aria-label*='eggs']")
            if rating_el:
                text = rating_el.get("aria-label") or rating_el.get("title") or ""
                m = re.search(r"([\d.]+)", text)
                if m:
                    try:
                        val = float(m.group(1))
                        rating = val if val <= 5 else val / 20
                    except: pass
            review_el = item.select_one(".item-rating-num")
            if review_el:
                m = re.search(r"[\d,]+", review_el.get_text(strip=True))
                if m:
                    try: review_count = int(m.group().replace(",", ""))
                    except: pass
            results.append({
                "title":        title_el.get_text(strip=True),
                "price":        parse_price(price_el.get_text(strip=True)),
                "source":       "Newegg",
                "url":          link_el.get("href", "") if link_el else None,
                "currency":     "USD",
                "rating":       rating,
                "review_count": review_count,
            })
    except Exception as e:
        print(f"[Newegg] error: {e}")
    return results


# ── UK stores ─────────────────────────────────────────────────────────────────

def scrape_argos(product: str) -> list[dict]:
    url = f"https://www.argos.co.uk/search/{product.replace(' ', '%20')}/"
    results = []

    # ── Method A: requests + __NEXT_DATA__ ──
    try:
        html = _fetch_html(url, {"Accept-Language": "en-GB,en;q=0.9"})
        if html:
            data = _next_data(html)
            # Argos embeds product data under props.pageProps.products or similar
            products = (data.get("props", {})
                        .get("pageProps", {})
                        .get("products", []))
            if not products:
                # Fallback path in the JSON tree
                products = (data.get("props", {})
                            .get("pageProps", {})
                            .get("results", {})
                            .get("products", []))
            for prod in products[:8]:
                name = prod.get("name") or prod.get("title") or ""
                price_val = prod.get("price") or prod.get("salePrice")
                slug = prod.get("id") or prod.get("productId") or ""
                prod_url = f"https://www.argos.co.uk/product/{slug}/" if slug else ""
                if not name or not price_val:
                    continue
                results.append({
                    "title":        name,
                    "price":        float(str(price_val).replace("£", "").replace(",", "")),
                    "source":       "Argos",
                    "url":          prod_url,
                    "currency":     "GBP",
                    "rating":       prod.get("rating") or prod.get("averageRating"),
                    "review_count": prod.get("reviewCount") or prod.get("numberOfReviews"),
                })
            if results:
                return results
    except Exception as e:
        print(f"[Argos] requests path: {e}")

    # ── Method B: Playwright fallback ──
    try:
        soup = _scrape_page(url, '[data-test="component-product-card"]',
                            locale="en-GB", selector_timeout=25000)
        for item in soup.select('[data-test="component-product-card"]')[:8]:
            title_el = item.select_one('[data-test="product-title"]')
            price_el = (item.select_one('[data-test="product-price"]')
                        or item.select_one('[class*="Price"]')
                        or item.select_one('.price'))
            link_el  = item.select_one("a")
            if not title_el or not price_el:
                continue
            href = link_el.get("href", "") if link_el else ""
            if href and not href.startswith("http"):
                href = "https://www.argos.co.uk" + href
            results.append({
                "title":        title_el.get_text(strip=True),
                "price":        parse_price(price_el.get_text(strip=True)),
                "source":       "Argos",
                "url":          href,
                "currency":     "GBP",
                "rating":       None,
                "review_count": None,
            })
    except Exception as e:
        print(f"[Argos] Playwright path: {e}")
    return results


def scrape_currys(product: str) -> list[dict]:
    url = f"https://www.currys.co.uk/search?q={product.replace(' ', '+')}"
    results = []
    try:
        # Currys redesigned in 2024 — try multiple container patterns
        wait_sel = (
            '[class*="ProductCard"], '
            '[data-testid*="product"], '
            '.sr-product-holder, '
            'article[class*="product"]'
        )
        soup = _scrape_page(url, wait_sel, locale="en-GB", selector_timeout=25000)

        items = (soup.select('[class*="ProductCard_card"]')
                 or soup.select('[class*="ProductCard_container"]')
                 or soup.select('.sr-product-holder')
                 or soup.select('[data-testid="product-card"]')
                 or soup.select('article[class*="product"]')
                 or soup.select('[class*="product-card"]'))

        for item in items[:8]:
            title_el = (item.select_one('[class*="ProductCard_productName"]')
                        or item.select_one('[class*="productName"]')
                        or item.select_one('[class*="product-name"]')
                        or item.select_one('.sr-product__info h3')
                        or item.select_one('h2, h3, h4'))
            price_el = (item.select_one('[class*="ProductCard_price"]')
                        or item.select_one('[class*="productPrice"]')
                        or item.select_one('[class*="PriceBlock"]')
                        or item.select_one('.price-message')
                        or item.select_one('[class*="price"]')
                        or item.select_one('.price'))
            link_el = item.select_one("a")
            if not title_el or not price_el:
                continue
            price_text = price_el.get_text(strip=True)
            if not re.search(r"\d", price_text):
                continue
            href = link_el.get("href", "") if link_el else ""
            if href and not href.startswith("http"):
                href = "https://www.currys.co.uk" + href
            results.append({
                "title":        title_el.get_text(strip=True),
                "price":        parse_price(price_text),
                "source":       "Currys",
                "url":          href,
                "currency":     "GBP",
                "rating":       None,
                "review_count": None,
            })
    except Exception as e:
        print(f"[Currys] error: {e}")
    return results


# ── India stores ──────────────────────────────────────────────────────────────

def scrape_flipkart(product: str) -> list[dict]:
    url = f"https://www.flipkart.com/search?q={product.replace(' ', '+')}"
    results = []
    try:
        soup = _scrape_page(url, 'div[data-id]', locale="en-IN", selector_timeout=20000)
        for item in soup.select('div[data-id]')[:8]:
            title_el = (item.select_one('div[class*="KzDlHZ"]')
                        or item.select_one('a[class*="IRpwTa"]')
                        or item.select_one('div[class*="WKTcLC"]')
                        or item.select_one('a[class*="s1Q9rs"]')
                        or item.select_one('div[class*="col"] a'))
            price_el = (item.select_one('div[class*="Nx9bqj"]')
                        or item.select_one('div[class*="_30jeq3"]')
                        or item.select_one('div[class*="hl05eU"]'))
            if not price_el:
                for el in item.find_all(string=re.compile(r'₹')):
                    price_el = el.parent
                    break
            link_el = item.select_one('a[href*="/p/"]') or item.select_one('a')
            if not title_el or not price_el:
                continue
            href = link_el.get("href", "") if link_el else ""
            if href and not href.startswith("http"):
                href = "https://www.flipkart.com" + href
            results.append({
                "title":        title_el.get_text(strip=True),
                "price":        parse_price(price_el.get_text(strip=True)),
                "source":       "Flipkart",
                "url":          href,
                "currency":     "INR",
                "rating":       None,
                "review_count": None,
            })
    except Exception as e:
        print(f"[Flipkart] error: {e}")
    return results


# ── Australia stores ──────────────────────────────────────────────────────────

def scrape_jbhifi(product: str) -> list[dict]:
    url = f"https://www.jbhifi.com.au/search?query={product.replace(' ', '+')}"
    results = []

    # ── Method A: requests + __NEXT_DATA__ ──
    try:
        html = _fetch_html(url, {"Accept-Language": "en-AU,en;q=0.9"})
        if html:
            data = _next_data(html)
            # Walk common paths in JB Hi-Fi's Next.js data
            page_props = data.get("props", {}).get("pageProps", {})
            products = (page_props.get("searchResults", {}).get("products", [])
                        or page_props.get("products", [])
                        or page_props.get("results", []))
            for prod in products[:8]:
                name = prod.get("name") or prod.get("title") or ""
                price_val = (prod.get("priceProps", {}).get("price")
                             or prod.get("price")
                             or prod.get("salePrice"))
                slug = prod.get("slug") or prod.get("url") or ""
                prod_url = (f"https://www.jbhifi.com.au{slug}"
                            if slug and not slug.startswith("http") else slug)
                if not name or not price_val:
                    continue
                results.append({
                    "title":        name,
                    "price":        float(str(price_val).replace("$", "").replace(",", "")),
                    "source":       "JB Hi-Fi",
                    "url":          prod_url,
                    "currency":     "AUD",
                    "rating":       prod.get("rating") or prod.get("averageRating"),
                    "review_count": prod.get("reviewCount"),
                })
            if results:
                return results
    except Exception as e:
        print(f"[JB Hi-Fi] requests path: {e}")

    # ── Method B: Playwright fallback ──
    try:
        soup = _scrape_page(url, '[class*="ProductCard"]', locale="en-AU", selector_timeout=25000)
        items = (soup.select('[class*="ProductCard_container"]')
                 or soup.select('[class*="ProductCard_card"]')
                 or soup.select('[class*="ProductCard"]'))
        seen_ids = set()
        for item in items:
            iid = id(item)
            if iid in seen_ids:
                continue
            seen_ids.add(iid)
            if len(results) >= 8:
                break
            title_el = (item.select_one('[class*="ProductCard_title"]')
                        or item.select_one('[class*="title"]')
                        or item.select_one('h3, h2'))
            price_el = (item.select_one('[class*="ProductCard_price"]')
                        or item.select_one('[class*="Price_"]')
                        or item.select_one('[class*="price"]'))
            link_el  = item.select_one("a")
            if not title_el or not price_el:
                continue
            href = link_el.get("href", "") if link_el else ""
            if href and not href.startswith("http"):
                href = "https://www.jbhifi.com.au" + href
            results.append({
                "title":        title_el.get_text(strip=True),
                "price":        parse_price(price_el.get_text(strip=True)),
                "source":       "JB Hi-Fi",
                "url":          href,
                "currency":     "AUD",
                "rating":       None,
                "review_count": None,
            })
    except Exception as e:
        print(f"[JB Hi-Fi] Playwright path: {e}")
    return results


# ── Global stores ─────────────────────────────────────────────────────────────

def scrape_aliexpress(product: str) -> list[dict]:
    url = f"https://www.aliexpress.com/wholesale?SearchText={product.replace(' ', '+')}"
    results = []
    try:
        # AliExpress redesigned in 2024; use pattern-based selectors since class names rotate
        wait_sel = (
            '.search-item-card-wrapper-gallery, '
            '[class*="search-card-item"], '
            '[class*="card-out-"], '
            'a[href*="/item/"]'
        )
        soup = _scrape_page(url, wait_sel, selector_timeout=25000)

        # Collect item containers — try known patterns then fall back to product links
        items = (soup.select('.search-item-card-wrapper-gallery')
                 or soup.select('[class*="search-card-item"]')
                 or soup.select('[class*="card-out-"]'))

        if not items:
            # Last resort: every link to an /item/ page is a product link
            items = [a.parent for a in soup.select('a[href*="/item/"]')
                     if a.parent and a.parent.name not in ("body", "html")]

        seen_urls: set[str] = set()
        for item in items[:12]:
            title_el = (item.select_one('[class*="multi--titleText"]')
                        or item.select_one('[class*="titleText"]')
                        or item.select_one('[class*="title--"]')
                        or item.select_one('[class*="product-title"]')
                        or item.select_one('h1, h3, h4'))
            price_el = (item.select_one('[class*="price-sale"]')
                        or item.select_one('[class*="price--"]')
                        or item.select_one('[class*="Price_"]')
                        or item.select_one('[class*="price"]'))
            link_el  = item.select_one("a")
            if not title_el or not price_el:
                continue
            href = link_el.get("href", "") if link_el else ""
            if href in seen_urls:
                continue
            seen_urls.add(href)
            if href and not href.startswith("http"):
                href = "https://www.aliexpress.com" + href
            price = parse_price(price_el.get_text(strip=True))
            if price is None:
                continue
            if len(results) >= 8:
                break
            results.append({
                "title":        title_el.get_text(strip=True),
                "price":        price,
                "source":       "AliExpress",
                "url":          href,
                "currency":     "USD",
                "rating":       None,
                "review_count": None,
            })
    except Exception as e:
        print(f"[AliExpress] error: {e}")
    return results


# ── Regional wrappers ─────────────────────────────────────────────────────────

def _amazon_us(p: str)  -> list[dict]: return scrape_amazon(p, "com",    "USD")
def _amazon_uk(p: str)  -> list[dict]: return scrape_amazon(p, "co.uk",  "GBP")
def _amazon_in(p: str)  -> list[dict]: return scrape_amazon(p, "in",     "INR")
def _amazon_au(p: str)  -> list[dict]: return scrape_amazon(p, "com.au", "AUD")
def _ebay_us(p: str)    -> list[dict]: return scrape_ebay(p,   "com",    "USD")
def _ebay_uk(p: str)    -> list[dict]: return scrape_ebay(p,   "co.uk",  "GBP")


STORE_REGIONS: dict[str, list] = {
    "us":     [_amazon_us, _ebay_us, scrape_walmart, scrape_bestbuy, scrape_target, scrape_newegg],
    "uk":     [_amazon_uk, _ebay_uk, scrape_argos, scrape_currys],
    "in":     [_amazon_in, scrape_flipkart],
    "au":     [_amazon_au, scrape_jbhifi],
    "global": [_amazon_us, _ebay_us, scrape_aliexpress, scrape_newegg],
}


def scrape_all_sites(product: str, region: str = "us") -> list[dict]:
    scrapers = STORE_REGIONS.get(region, STORE_REGIONS["us"])
    all_results: list[dict] = []
    with ThreadPoolExecutor(max_workers=min(len(scrapers), MAX_WORKERS)) as executor:
        futures = {executor.submit(fn, product): fn.__name__ for fn in scrapers}
        for future in as_completed(futures):
            try:
                all_results.extend(future.result())
            except Exception as e:
                print(f"Scraper error ({futures[future]}): {e}")
    return sorted(
        [r for r in all_results if r.get("price") is not None],
        key=lambda x: x["price"],
    )
