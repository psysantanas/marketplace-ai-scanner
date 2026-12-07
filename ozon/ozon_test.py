import json
import random
import re
import time
from pathlib import Path
from urllib.parse import quote, urlencode

from patchright.sync_api import sync_playwright

PROFILE_DIR = Path("ozon_browser_profile")

# Если понадобятся прокси: {"server": "http://ip:port", "username": "user", "password": "pw"}
PROXY = None

TEST_TARGETS = [
    ("Яндекс Станция Мини с часами", 1000, 15000),
    ("автокресло Cybex", 2000, 70000),
    ("iPhone 16", 3000, 120000),
]


def parse_rub_int(text: str) -> int:
    digits = re.sub(r"[^\d]", "", text or "")
    return int(digits) if digits else 0


def parse_ozon_widget_states(data: dict) -> list[dict]:
    widget_states = data.get("widgetStates") or {}
    results = []
    seen = set()

    for key, raw_val in widget_states.items():
        if not any(tag in key for tag in ("tileGrid", "searchResultsV2")):
            continue
        try:
            widget = json.loads(raw_val) if isinstance(raw_val, str) else raw_val
        except Exception:
            continue

        for item in widget.get("items") or []:
            link = (item.get("action") or {}).get("link", "")
            sku_match = re.search(r"-(\d+)/?(?:\?|$)", link)
            sku = str(item.get("sku") or (sku_match.group(1) if sku_match else ""))
            if not sku or sku in seen:
                continue

            title = ""
            prices = []

            for block in item.get("mainState") or []:
                b_type = block.get("type")
                if b_type == "textAtom" and block.get("id") == "name":
                    title = (block.get("textAtom") or {}).get("text", "")
                elif b_type == "priceV2":
                    for p_obj in (block.get("priceV2") or {}).get("price") or []:
                        val = parse_rub_int(p_obj.get("text", ""))
                        if val > 0:
                            prices.append(val)

            if title and prices:
                seen.add(sku)
                results.append({
                    "id": int(sku),
                    "name": title.strip(),
                    "price": min(prices),
                    "base_price": max(prices),
                    "url": f"https://www.ozon.ru/product/{sku}/",
                })

    return results


def fetch_ozon_via_api(page, query: str, min_p: int, max_p: int) -> tuple[int, list[dict]]:
    qs = urlencode({
        "text": query,
        "sorting": "price",
        "currency_price": f"{min_p}.000;{max_p}.000",
        "from_global": "true",
    })
    target_path = f"/search/?{qs}"
    api_url = f"/api/entrypoint-api.bx/page/json/v2?url={quote(target_path, safe='')}"

    for attempt in range(2):
        try:
            res = page.evaluate(
                """async (url) => {
                    const resp = await fetch(url, {
                        method: "GET",
                        credentials: "include",
                        headers: { "Accept": "application/json" }
                    });
                    return { status: resp.status, text: await resp.text() };
                }""",
                api_url,
            )
            if res["status"] != 200:
                return res["status"], []
            data = json.loads(res["text"])
            return 200, parse_ozon_widget_states(data)
        except Exception as e:
            if "Execution context was destroyed" in str(e) and attempt == 0:
                time.sleep(3)
                continue
            print(f"  [API] Ошибка запроса: {e}")
            return 0, []

    return 0, []


def fetch_ozon_via_dom(page, query: str, min_p: int, max_p: int) -> list[dict]:
    qs = urlencode({
        "text": query,
        "sorting": "price",
        "currency_price": f"{min_p}.000;{max_p}.000",
        "from_global": "true",
    })
    url = f"https://www.ozon.ru/search/?{qs}"
    page.goto(url, wait_until="domcontentloaded", timeout=30000)
    time.sleep(4)

    if "Доступ ограничен" in page.title() or "fab_chlg" in page.content()[:4000]:
        print("  [!] Антибот Ozon: «Доступ ограничен»")
        return []

    return page.evaluate(
        """() => {
            const out = [];
            const seen = new Set();
            const links = document.querySelectorAll('a[href*="/product/"]');
            for (const a of links) {
                const href = a.getAttribute('href') || '';
                const m = href.match(/-(\\d+)\\/?(?:\\?|$)/);
                if (!m) continue;
                const sku = m[1];
                if (seen.has(sku)) continue;

                let card = a;
                for (let i = 0; i < 6 && card.parentElement; i++) {
                    card = card.parentElement;
                    if ((card.innerText || '').includes('₽')) break;
                }
                const text = card.innerText || '';
                const priceMatches = text.match(/\\d[\\d\\s\\u2009\\u00a0]*₽/g) || [];
                const prices = priceMatches
                    .map(s => parseInt(s.replace(/[^\\d]/g, ''), 10))
                    .filter(n => n > 0);
                if (!prices.length) continue;

                const lines = text.split('\\n').map(l => l.trim()).filter(l => l.length > 15 && !l.includes('₽'));
                const name = lines[0] || (a.innerText || '').trim();
                if (!name) continue;

                seen.add(sku);
                out.push({
                    id: parseInt(sku, 10),
                    name: name,
                    price: Math.min(...prices),
                    base_price: Math.max(...prices),
                    url: `https://www.ozon.ru/product/${sku}/`
                });
            }
            return out;
        }"""
    )


def run_test():
    with sync_playwright() as p:
        launch_kwargs = dict(
            user_data_dir=str(PROFILE_DIR),
            channel="chrome",
            headless=False,
            ignore_default_args=["--enable-automation", "--no-sandbox"],
            no_viewport=True,
            locale="ru-RU",
        )
        if PROXY:
            launch_kwargs["proxy"] = PROXY

        context = p.chromium.launch_persistent_context(**launch_kwargs)
        page = context.pages[0] if context.pages else context.new_page()

        print("[Ozon] Открываю главную страницу...")
        page.goto("https://www.ozon.ru/", wait_until="domcontentloaded", timeout=45000)

        # Ждем, пока отработает возможный редирект ?__rr=1
        for _ in range(15):
            time.sleep(1)
            title = page.title()
            if title and "Antibot" not in title and not title.startswith("Loading"):
                break

        print(f"[Ozon] Текущий заголовок: {page.title()}")
        if "Доступ ограничен" in page.title() or "Antibot" in page.title():
            print("[Ozon] Блокировка сохраняется (IP или отпечаток браузера).")
            context.close()
            return

        for query, min_p, max_p in TEST_TARGETS:
            print(f"\n=== {query} ({min_p}–{max_p} ₽) ===")
            status, items = fetch_ozon_via_api(page, query, min_p, max_p)
            print(f"  [API] HTTP {status} | Товаров: {len(items)}")

            if not items:
                print("  [DOM] Пробую забрать прямо со страницы...")
                items = fetch_ozon_via_dom(page, query, min_p, max_p)
                print(f"  [DOM] Товаров: {len(items)}")

            for it in items[:4]:
                print(f"    [{it['price']} ₽ | баз. {it['base_price']} ₽] {it['name']}")
                print(f"      {it['url']}")

            time.sleep(random.uniform(1.5, 2.5))

        context.close()


if __name__ == "__main__":
    run_test()