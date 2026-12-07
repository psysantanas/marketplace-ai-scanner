import random
import time
from pathlib import Path
from urllib.parse import urlencode

from playwright.sync_api import sync_playwright

PROFILE_DIR = Path("wb_browser_profile")

# Если позже купишь прокси: {"server": "http://ip:port", "username": "user", "password": "pw"}
PROXY = None

TARGETS = [
    ("Яндекс Станция Мини с часами", 1000, 15000),
    ("Яндекс Станция Макс", 2000, 40000),
    ("тюбинг с камерой 65 см", 300, 5000),
    ("тюбинг с камерой 85 см", 400, 6000),
    ("тюбинг с камерой 100 см", 500, 8000),
    ("комбинезон зимний Bungly Boo", 700, 15000),
    ("комбинезон зимний Lassie", 700, 15000),
    ("комбинезон зимний Crockid", 700, 15000),
    ("автокресло Cybex", 2000, 70000),
    ("автолюлька Cybex", 2000, 50000),
    ("iPhone 16", 3000, 120000),
    ("iPhone 16 Pro", 3000, 150000),
    ("iPhone 17", 3000, 150000),
    ("iPhone 17 Pro", 3000, 180000),
    ("iPhone 17 Air", 3000, 160000),
]


def extract_price(product: dict) -> tuple[int, int]:
    sizes = product.get("sizes") or []
    if sizes and isinstance(sizes[0].get("price"), dict):
        price_info = sizes[0]["price"]
        sale = price_info.get("product", 0) // 100
        basic = price_info.get("basic", 0) // 100
        return sale, basic

    sale = product.get("salePriceU", 0) // 100
    basic = product.get("priceU", 0) // 100
    return sale, basic


def fetch_category_native(page, query: str, min_p: int, max_p: int) -> list[dict]:
    qs = urlencode({
        "page": 1,
        "sort": "priceup",
        "search": query,
        "priceU": f"{min_p * 100};{max_p * 100}",
    })
    search_url = f"https://www.wildberries.ru/catalog/0/search.aspx?{qs}"

    try:
        with page.expect_response(
            lambda r: "exactmatch" in r.url and r.status == 200,
            timeout=20000,
        ) as resp_info:
            page.goto(search_url, wait_until="domcontentloaded", timeout=20000)

        data = resp_info.value.json()
        return data.get("products") or data.get("data", {}).get("products", [])
    except Exception as e:
        print(f"  [!] Не удалось получить выдачу: {e}")
        return []


def run_test():
    with sync_playwright() as p:
        launch_kwargs = dict(
            user_data_dir=str(PROFILE_DIR),
            channel="chrome",
            headless=False,
            ignore_default_args=["--enable-automation", "--no-sandbox"],
            args=["--disable-blink-features=AutomationControlled"],
            viewport={"width": 1280, "height": 800},
            locale="ru-RU",
        )
        if PROXY:
            launch_kwargs["proxy"] = PROXY

        context = p.chromium.launch_persistent_context(**launch_kwargs)
        page = context.pages[0] if context.pages else context.new_page()
        page.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
        )

        # Отключаем картинки, шрифты и медиа для максимальной скорости
        page.route(
            "**/*",
            lambda route: route.abort()
            if route.request.resource_type in ("image", "media", "font")
            else route.continue_(),
        )

        print("[Playwright] Прогреваю главную WB...")
        page.goto("https://www.wildberries.ru/", wait_until="domcontentloaded", timeout=45000)
        time.sleep(2.5)

        start = time.time()
        for query, min_p, max_p in TARGETS:
            print(f"\n=== {query} ({min_p}–{max_p} ₽) ===")
            products = fetch_category_native(page, query, min_p, max_p)
            print(f"Найдено на 1-й странице: {len(products)}")

            for prod in products[:3]:
                sale, basic = extract_price(prod)
                item_id = prod.get("id")
                brand = prod.get("brand", "Без бренда")
                name = prod.get("name", "")
                fb = prod.get("feedbacks", 0)
                print(f"  [{sale} ₽ | баз. {basic} ₽ | отз: {fb}] {brand} — {name}")
                print(f"    https://www.wildberries.ru/catalog/{item_id}/detail.aspx")

            time.sleep(random.uniform(0.8, 1.5))

        print(f"\nГотово! Все {len(TARGETS)} категорий проверены за {time.time() - start:.1f} сек.")
        context.close()


if __name__ == "__main__":
    run_test()