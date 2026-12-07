import random
import time
from curl_cffi import requests

# Если позже подключишь прокси: "http://user:pass@ip:port"
PROXY = None

ENDPOINTS = [
    "https://search.wb.ru/exactmatch/ru/common/v18/search",
    "https://u-search.wb.ru/exactmatch/ru/common/v18/search",
]

# Список целевых категорий: (запрос, мин_цена_руб, макс_цена_руб)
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


def fetch_wb_search(query: str, min_price: int, max_price: int, page: int = 1) -> list[dict]:
    params = {
        "appType": 1,
        "curr": "rub",
        "dest": -1257786,
        "page": page,
        "priceU": f"{min_price * 100};{max_price * 100}",
        "query": query,
        "resultset": "catalog",
        "sort": "priceup",
        "spp": 30,
    }
    headers = {
        "Accept": "*/*",
        "Accept-Language": "ru-RU,ru;q=0.9",
        "Origin": "https://www.wildberries.ru",
        "Referer": "https://www.wildberries.ru/",
    }
    proxies = {"http": PROXY, "https": PROXY} if PROXY else None

    for url in ENDPOINTS:
        try:
            resp = requests.get(
                url,
                params=params,
                headers=headers,
                proxies=proxies,
                impersonate="chrome",
                timeout=15,
            )
            if resp.status_code == 200:
                data = resp.json()
                products = data.get("products") or data.get("data", {}).get("products", [])
                if products:
                    return products
            else:
                print(f"  [!] {url} -> HTTP {resp.status_code}")
        except Exception as e:
            print(f"  [!] Ошибка запроса ({url}): {e}")
    return []


def extract_price(product: dict) -> tuple[int, int]:
    """Возвращает (текущая_цена_руб, базовая_цена_руб)."""
    sizes = product.get("sizes") or []
    if sizes and isinstance(sizes[0].get("price"), dict):
        price_info = sizes[0]["price"]
        sale = price_info.get("product", 0) // 100
        basic = price_info.get("basic", 0) // 100
        return sale, basic

    sale = product.get("salePriceU", 0) // 100
    basic = product.get("priceU", 0) // 100
    return sale, basic


if __name__ == "__main__":
    for query, min_p, max_p in TARGETS:
        print(f"\n=== {query} ({min_p}–{max_p} ₽) ===")
        products = fetch_wb_search(query, min_p, max_p)
        print(f"Найдено на 1-й странице: {len(products)}")

        for p in products[:3]:
            sale_price, basic_price = extract_price(p)
            item_id = p.get("id")
            brand = p.get("brand", "Без бренда")
            name = p.get("name", "")
            feedbacks = p.get("feedbacks", 0)
            print(f"  [{sale_price} ₽ | баз. {basic_price} ₽ | отз: {feedbacks}] {brand} — {name}")
            print(f"    https://www.wildberries.ru/catalog/{item_id}/detail.aspx")

        time.sleep(random.uniform(1.0, 2.0))