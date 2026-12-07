import os
import random
import re
import sqlite3
import statistics
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

from dotenv import load_dotenv
from openai import OpenAI
from playwright.sync_api import sync_playwright
from pydantic import BaseModel, Field

from notifier import send_wb_alert

load_dotenv()

client = OpenAI(
    api_key=os.getenv("API_KEY"),
    base_url=os.getenv("BASE_URL"),
)
MODEL = os.getenv("MODEL", "openai/gpt-oss-120b")

DB_FILE = Path("wb_hunter.db")
PROFILE_DIR = Path("wb_browser_profile")

# Если позже купишь прокси: {"server": "http://ip:port", "username": "user", "password": "pw"}
PROXY = None

CYCLE_PAUSE_SECONDS = 150
MEDIAN_DISCOUNT_THRESHOLD = 0.65  # Новая карточка: дешевле медианы категории на 65%+
DROP_DISCOUNT_THRESHOLD = 0.45    # Известная карточка: обвал от своей обычной цены на 45%+

# Формат: (запрос, мин_цена, макс_цена, бренды, ЦЕНА_МЕЧТЫ_ДЛЯ_АЛЕРТА)
TARGETS = [
    ("Яндекс Станция Мини с часами", 1000, 15000, ("яндекс", "yandex"), 4500),
    ("Яндекс Станция Макс", 2000, 40000, ("яндекс", "yandex"), 17000),
    ("тюбинг с камерой 65 см", 300, 5000, None, 900),
    ("тюбинг с камерой 85 см", 400, 6000, None, 1100),
    ("тюбинг с камерой 100 см", 500, 8000, None, 1300),
    ("комбинезон зимний Bungly Boo", 1000, 15000, ("bungly", "bungly boo"), 2800),
    ("комбинезон зимний Lassie", 1000, 15000, ("lassie",), 2500),
    ("комбинезон зимний Crockid", 1000, 15000, ("crockid",), 2500),
    ("автокресло Cybex", 2000, 70000, ("cybex",), 7500),
    ("автолюлька Cybex", 2000, 50000, ("cybex",), 7500),
    ("iPhone 16", 3000, 120000, ("apple",), 35000),
    ("iPhone 16 Pro", 3000, 150000, ("apple",), 40000),
    ("iPhone 17", 3000, 150000, ("apple",), 45000),
    ("iPhone 17 Pro", 3000, 180000, ("apple",), 55000),
    ("iPhone 17 Air", 3000, 160000, ("apple",), 42000),
]

GLOBAL_STOP_WORDS = (
    "подержан",
    "бывший в употреблении",
    "восстановлен",
    "витринн",
    "активирован",
    "уценк",
    "чехол",
    "стекло",
    "кабель",
    "адаптер",
    "держатель",
    "подставка",
    "кронштейн",
    "наклейк",
    "ремешок",
)


class DealEvaluation(BaseModel):
    is_target_product: bool = Field(
        description="true, если это именно основной целевой товар (новый), а не аксессуар/реплика/поддева/б-у"
    )
    is_worth_buying: bool = Field(
        description="true, если цена реально аномально низкая (ошибка цены/супервыгода), а не обычный бюджетный товар"
    )
    short_verdict: str = Field(
        description="Короткое пояснение на русском (1 предложение)"
    )


SYSTEM_PROMPT = """Ты — эксперт по поиску ошибок цен (багов прайса) на Wildberries.
Тебе передают целевой запрос, название товара с WB, бренд, текущую цену, ориентировочную цену и причину срабатывания.

Правила жесткой фильтрации:
1. Если искали "тюбинг с камерой", а это только камера без тюбинга или тюбинг без камеры -> is_target_product = false.
2. Если искали "комбинезон зимний", а это флисовая поддева, нательный слип с начесом, меховой/термокомбинезон, демисезон, софтшелл, конверт, шапка или шлем -> is_target_product = false.
3. Если искали "автокресло/автолюлька Cybex": модели Solution B-Fix / B2-Fix / Pallas B-Fix в норме стоят 12 000–17 000 ₽. Ошибкой цены для них считается цена ниже 7 500 ₽.
4. Если искали "iPhone", а товар б/у, активированный, восстановленный, реф, копия, муляж или аксессуар -> is_target_product = false.
5. Если искали "Яндекс Станция", а это колонка без часов (когда искали с часами), Лайт, крепление или кабель -> is_target_product = false.
6. Верни СТРОГО валидный JSON ровно с 3 ключами (без лишнего текста):
{
  "is_target_product": true,
  "is_worth_buying": true,
  "short_verdict": "краткий вывод на русском"
}"""


def init_db(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY,
            category TEXT,
            brand TEXT,
            name TEXT,
            last_price INTEGER,
            normal_price INTEGER,
            feedbacks INTEGER,
            rating REAL,
            notified_price INTEGER,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()


def is_junk_title(category: str, name: str) -> bool:
    low_name = name.lower()
    low_cat = category.lower()

    if any(w in low_name for w in GLOBAL_STOP_WORDS):
        return True

    if "тюбинг" in low_cat:
        if re.match(r"^\s*камера\b", low_name) or "камера для" in low_name:
            return True

    if "комбинезон зимний" in low_cat:
        if any(
            w in low_name
            for w in (
                "флис", "поддев", "демисезон", "софтшелл", "softshell",
                "начес", "слип", "нательн", "шлем", "шапка",
                "мехов", "термо", "клапан", "новорожден", "конверт",
            )
        ):
            return True

    if "с часами" in low_cat and "без часов" in low_name:
        return True

    return False


def extract_price(product: dict) -> int:
    sizes = product.get("sizes") or []
    if sizes and isinstance(sizes[0].get("price"), dict):
        return sizes[0]["price"].get("product", 0) // 100
    return product.get("salePriceU", 0) // 100


def verify_with_ai(
    category: str,
    brand: str,
    name: str,
    price: int,
    ref_price: int,
    trigger: str,
) -> dict | None:
    user_msg = (
        f"Целевой запрос: {category}\n"
        f"Товар на WB: {brand} — {name}\n"
        f"Текущая цена: {price} ₽\n"
        f"Ориентировочная цена: {ref_price} ₽\n"
        f"Причина срабатывания: {trigger}"
    )
    try:
        resp = client.chat.completions.create(
            model=MODEL,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_msg},
            ],
            response_format={"type": "json_object"},
            temperature=0.1,
        )
        parsed = DealEvaluation.model_validate_json(resp.choices[0].message.content)
        return parsed.model_dump()
    except Exception as e:
        print(f"  [AI] Ошибка оценки: {e}")
        return None


def fetch_category_native(page, query: str, min_p: int, max_p: int) -> list[dict] | None:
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
        print(f"  [!] Сбой загрузки '{query}': {e}")
        return None


def process_products(
    conn: sqlite3.Connection,
    category: str,
    products: list[dict],
    allowed_brands: tuple[str, ...] | None,
    alert_price: int,
) -> int:
    clean_items = []
    for p in products:
        price = extract_price(p)
        name = (p.get("name") or "").strip()
        brand = (p.get("brand") or "").strip()

        if price <= 0 or is_junk_title(category, name):
            continue

        if allowed_brands and brand.lower() not in allowed_brands:
            continue

        clean_items.append({
            "id": int(p["id"]),
            "brand": brand or "Без бренда",
            "name": name,
            "price": price,
            "feedbacks": int(p.get("feedbacks", 0)),
            "rating": float(p.get("reviewRating", 0)),
        })

    if not clean_items:
        return 0

    sample_prices = [item["price"] for item in clean_items[:40]]
    cat_median = int(statistics.median(sample_prices))
    alerts_sent = 0

    for item in clean_items:
        item_id = item["id"]
        price = item["price"]

        row = conn.execute(
            "SELECT normal_price, notified_price FROM products WHERE id = ?",
            (item_id,),
        ).fetchone()

        trigger = None
        ref_price = cat_median

        if row:
            normal_price, notified_price = row
            if price >= normal_price * 0.85:
                new_normal = int((normal_price + price) / 2)
                conn.execute(
                    "UPDATE products SET last_price = ?, normal_price = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (price, new_normal, item_id),
                )
            else:
                conn.execute(
                    "UPDATE products SET last_price = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (price, item_id),
                )
            conn.commit()

            drop_discount = (normal_price - price) / normal_price if normal_price > 0 else 0
            if price <= alert_price:
                trigger = f"ЦЕНА МЕЧТЫ (≤ {alert_price} ₽)"
                ref_price = max(normal_price, cat_median)
            elif drop_discount >= DROP_DISCOUNT_THRESHOLD:
                trigger = f"ОБВАЛ ЦЕНЫ (-{int(drop_discount * 100)}%)"
                ref_price = normal_price
        else:
            normal_price = price
            notified_price = None
            conn.execute(
                """
                INSERT INTO products (id, category, brand, name, last_price, normal_price, feedbacks, rating, notified_price)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (item_id, category, item["brand"], item["name"], price, normal_price, item["feedbacks"], item["rating"]),
            )
            conn.commit()

            median_discount = (cat_median - price) / cat_median if cat_median > 0 else 0
            if price <= alert_price:
                trigger = f"ЦЕНА МЕЧТЫ (≤ {alert_price} ₽)"
                ref_price = cat_median
            elif len(clean_items) >= 5 and median_discount >= MEDIAN_DISCOUNT_THRESHOLD:
                trigger = f"АНОМАЛИЯ РЫНКА (-{int(median_discount * 100)}%)"
                ref_price = cat_median

        if not trigger:
            continue

        if notified_price is not None and price >= notified_price:
            continue

        discount_pct = int(((ref_price - price) / ref_price) * 100) if ref_price > price else 0
        print(f"  [?] Кандидат ({category}) [{trigger}]: {price} ₽ vs ~{ref_price} ₽ | {item['brand']} — {item['name']}")
        ai_res = verify_with_ai(category, item["brand"], item["name"], price, ref_price, trigger)

        if ai_res and ai_res["is_target_product"] and ai_res["is_worth_buying"]:
            deal = {
                "trigger": trigger,
                "category": category,
                "brand": item["brand"],
                "name": item["name"],
                "price": price,
                "ref_price": ref_price,
                "discount_pct": discount_pct,
                "feedbacks": item["feedbacks"],
                "rating": item["rating"],
                "verdict": ai_res["short_verdict"],
                "url": f"https://www.wildberries.ru/catalog/{item_id}/detail.aspx",
            }
            if send_wb_alert(deal):
                conn.execute("UPDATE products SET notified_price = ? WHERE id = ?", (price, item_id))
                conn.commit()
                alerts_sent += 1
                time.sleep(1.0)
        else:
            reason = ai_res["short_verdict"] if ai_res else "ошибка ИИ"
            print(f"      -> Отсеян ИИ: {reason}")
            conn.execute(
                "UPDATE products SET normal_price = ?, notified_price = ? WHERE id = ?",
                (price, price, item_id),
            )
            conn.commit()

    return alerts_sent


def warm_up_session(page) -> None:
    print("[WB Hunter] Прогреваю / обновляю сессию WB...")
    page.goto("https://www.wildberries.ru/", wait_until="domcontentloaded", timeout=45000)
    time.sleep(2.5)


def run_hunter():
    conn = sqlite3.connect(DB_FILE)
    init_db(conn)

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
        page.route(
            "**/*",
            lambda route: route.abort()
            if route.request.resource_type in ("image", "media", "font")
            else route.continue_(),
        )

        warm_up_session(page)

        try:
            cycle = 0
            while True:
                cycle += 1
                start_ts = time.time()
                now = datetime.now().strftime("%H:%M:%S")
                print(f"\n[{now}] === Круг #{cycle} ===")

                total_alerts = 0
                consecutive_errors = 0

                for query, min_p, max_p, allowed_brands, alert_price in TARGETS:
                    products = fetch_category_native(page, query, min_p, max_p)
                    if products is None:
                        consecutive_errors += 1
                        if consecutive_errors >= 3:
                            warm_up_session(page)
                            consecutive_errors = 0
                        continue

                    consecutive_errors = 0
                    sent = process_products(conn, query, products, allowed_brands, alert_price)
                    total_alerts += sent
                    time.sleep(random.uniform(0.8, 1.5))

                elapsed = time.time() - start_ts
                print(f"[{datetime.now().strftime('%H:%M:%S')}] Круг #{cycle} завершен за {elapsed:.1f} сек. Уведомлений: {total_alerts}")

                pause = CYCLE_PAUSE_SECONDS + random.randint(-15, 25)
                print(f"Пауза {pause} сек. до следующего обхода...")
                time.sleep(pause)
        finally:
            context.close()
            conn.close()


if __name__ == "__main__":
    run_hunter()