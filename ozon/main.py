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
from patchright.sync_api import sync_playwright
from pydantic import BaseModel, Field

from notifier import send_ozon_alert

load_dotenv()

client = OpenAI(
    api_key=os.getenv("API_KEY"),
    base_url=os.getenv("BASE_URL"),
)
MODEL = os.getenv("MODEL", "openai/gpt-oss-120b")

DB_FILE = Path("ozon_hunter.db")
PROFILE_DIR = Path("ozon_browser_profile")

# Если позже купишь прокси: {"server": "http://ip:port", "username": "user", "password": "pw"}
PROXY = None

CYCLE_PAUSE_SECONDS = 180
MEDIAN_DISCOUNT_THRESHOLD = 0.65  # Новый товар: дешевле медианы категории на 65%+
DROP_DISCOUNT_THRESHOLD = 0.45    # Известный товар: обвал от своей обычной цены на 45%+

# Формат: (запрос, мин_цена, макс_цена, ЦЕНА_МЕЧТЫ)
TARGETS = [
    ("Яндекс Станция Мини с часами", 1500, 15000, 4500),
    ("Яндекс Станция Макс", 5000, 45000, 17000),
    ("тюбинг с камерой 65 см", 500, 5000, 900),
    ("тюбинг с камерой 85 см", 600, 6000, 1100),
    ("тюбинг с камерой 100 см", 700, 8000, 1300),
    ("комбинезон зимний Bungly Boo", 1500, 15000, 2800),
    ("комбинезон зимний Lassie", 1500, 15000, 2500),
    ("комбинезон зимний Crockid", 1500, 15000, 2500),
    ("автокресло Cybex", 3000, 70000, 7500),
    ("автолюлька Cybex", 3000, 50000, 7500),
    ("iPhone 16", 10000, 120000, 35000),
    ("iPhone 16 Pro", 10000, 150000, 40000),
    ("iPhone 17", 10000, 150000, 45000),
    ("iPhone 17 Pro", 10000, 180000, 55000),
    ("iPhone 17 Air", 10000, 160000, 42000),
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
    "переходник",
    "дождевик",
    "москитн",
)


class DealEvaluation(BaseModel):
    is_target_product: bool = Field(
        description="true, если это основной целевой товар (новый), а не аксессуар/реплика/поддева/б-у"
    )
    is_worth_buying: bool = Field(
        description="true, если цена реально аномально низкая (ошибка цены/супервыгода), а не обычный розничный прайс"
    )
    short_verdict: str = Field(
        description="Короткое пояснение на русском (1 предложение)"
    )


SYSTEM_PROMPT = """Ты — эксперт по поиску ошибок цен (багов прайса) на Ozon.
Тебе передают целевой запрос, название товара с Ozon, текущую цену, ориентировочную цену и причину срабатывания.

Правила жесткой фильтрации:
1. Если искали "тюбинг с камерой", а это только камера без тюбинга или тюбинг без камеры -> is_target_product = false.
2. Если искали "комбинезон зимний", а в названии нет явного указания на зиму/мембрану (например, написано просто "комбинезон утепленный" или "комбинезон" — это хлопковый футер/поддева) -> is_target_product = false.
3. Если искали "автокресло/автолюлька Cybex": модели Solution B-Fix / B2-Fix / Pallas B-Fix в норме стоят 12 000–17 000 ₽. Ошибкой цены для них считается цена ниже 7 500 ₽.
4. Если искали "iPhone", а товар б/у, активированный, восстановленный, реф, копия, муляж или аксессуар -> is_target_product = false.
5. Если искали "Яндекс Станция Макс", а это Мини, Миди, Лайт или Стрит -> is_target_product = false.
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
            name TEXT,
            last_price INTEGER,
            normal_price INTEGER,
            notified_price INTEGER,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()


def matches_category_rules(category: str, name: str) -> bool:
    """Строгая проверка до ИИ, чтобы мусор из широкой выдачи Ozon не портил медиану и не тратил токены."""
    low = name.lower()
    cat = category.lower()

    if any(w in low for w in GLOBAL_STOP_WORDS):
        return False

    if "яндекс станция мини с часами" in cat:
        has_brand = "яндекс" in low or "yandex" in low
        has_mini = "мини" in low or "mini" in low
        has_clock = "час" in low or "диспле" in low or "анимац" in low
        bad_models = ("без часов", "лайт", "lite", "стрит", "street", "миди", "midi", "макс", "max", "дуо", "duo")
        return has_brand and has_mini and has_clock and not any(b in low for b in bad_models)

    if "яндекс станция макс" in cat:
        has_brand = "яндекс" in low or "yandex" in low
        has_max = "макс" in low or "max" in low
        bad_models = ("мини", "mini", "лайт", "lite", "стрит", "street", "миди", "midi", "дуо", "duo")
        return has_brand and has_max and not any(b in low for b in bad_models)

    if "тюбинг" in cat:
        if re.match(r"^\s*камера\b", low) or "камера для" in low or "без камеры" in low:
            return False
        has_tube = "тюбинг" in low or "ватрушк" in low
        has_cam = "камер" in low or "комплект" in low
        return has_tube and has_cam

    if "комбинезон зимний" in cat:
        if "bungly" in cat and not ("bungly" in low or "бангли" in low):
            return False
        if "lassie" in cat and not ("lassie" in low or "лэсси" in low):
            return False
        if "crockid" in cat and not ("crockid" in low or "крокид" in low):
            return False

        bad_clothes = ("флис", "поддев", "демисезон", "софтшелл", "softshell", "начес", "слип", "нательн", "шлем", "шапка", "конверт")
        if any(b in low for b in bad_clothes):
            return False

        is_winter = any(w in low for w in ("зимн", "мембран", "-20", "-25", "-30"))
        return "комбинезон" in low and is_winter

    if "cybex" in cat:
        has_brand = "cybex" in low or "сайбекс" in low
        has_seat = any(w in low for w in ("автокресл", "автолюльк", "кресл", "cloud", "aton", "sirona", "solution", "pallas", "anoris"))
        return has_brand and has_seat

    if "iphone" in cat:
        if not ("iphone" in low or "айфон" in low):
            return False
        if cat == "iphone 16":
            return "16" in low and not any(m in low for m in ("16 pro", "16e", "16 plus"))
        if cat == "iphone 16 pro":
            return "16 pro" in low
        if cat == "iphone 17":
            return "17" in low and not any(m in low for m in ("17 pro", "17 air", "17e", "17 plus"))
        if cat == "iphone 17 pro":
            return "17 pro" in low
        if cat == "iphone 17 air":
            return "17 air" in low

    return True


def verify_with_ai(
    category: str,
    name: str,
    price: int,
    ref_price: int,
    trigger: str,
) -> dict | None:
    user_msg = (
        f"Целевой запрос: {category}\n"
        f"Товар на Ozon: {name}\n"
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


def fetch_ozon_category(page, query: str, min_p: int, max_p: int) -> list[dict] | None:
    qs = urlencode({
        "text": query,
        "sorting": "price",
        "currency_price": f"{min_p}.000;{max_p}.000",
        "from_global": "true",
    })
    url = f"https://www.ozon.ru/search/?{qs}"

    try:
        page.goto(url, wait_until="domcontentloaded", timeout=35000)
        time.sleep(3.5)

        title = page.title()
        if "Antibot" in title or "Доступ ограничен" in title:
            print(f"  [!] Антибот Ozon на '{query}'. Жду 15 сек...")
            time.sleep(15)
            if "Antibot" in page.title() or "Доступ ограничен" in page.title():
                return None

        items = page.evaluate(
            """() => {
                const map = new Map();
                const badLineRe = /(ед\\s*осталось|осталось\\s*\\d|Бренд проверен|Вау-цены|Хит распродажи|баллов|отзыв|Послезавтра|Завтра|Сегодня|₽)/i;
                const links = document.querySelectorAll('a[href*="/product/"]');

                for (const a of links) {
                    const href = a.getAttribute('href') || '';
                    const m = href.match(/-(\\d+)\\/?(?:\\?|$)/);
                    if (!m) continue;
                    const sku = m[1];
                    const linkText = (a.innerText || '').replace(/\\s+/g, ' ').trim();

                    if (!map.has(sku)) {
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

                        const lines = text
                            .split('\\n')
                            .map(l => l.trim())
                            .filter(l => l.length > 15 && !badLineRe.test(l));

                        map.set(sku, {
                            id: parseInt(sku, 10),
                            name: lines[0] || '',
                            price: Math.min(...prices),
                            base_price: Math.max(...prices),
                            url: `https://www.ozon.ru/product/${sku}/`
                        });
                    }

                    if (linkText.length > 12 && !badLineRe.test(linkText)) {
                        const existing = map.get(sku);
                        if (existing) existing.name = linkText;
                    }
                }

                return Array.from(map.values()).filter(it => it.name.length > 8);
            }"""
        )
        return items
    except Exception as e:
        print(f"  [!] Сбой загрузки '{query}': {e}")
        return None


def process_products(
    conn: sqlite3.Connection,
    category: str,
    products: list[dict],
    alert_price: int,
) -> int:
    clean_items = []
    for p in products:
        price = int(p.get("price", 0))
        name = (p.get("name") or "").strip()

        if price <= 0 or not matches_category_rules(category, name):
            continue

        clean_items.append({
            "id": int(p["id"]),
            "name": name,
            "price": price,
            "base_price": int(p.get("base_price", price)),
            "url": p["url"],
        })

    if not clean_items:
        return 0

    sample_prices = [item["price"] for item in clean_items[:36]]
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
                INSERT INTO products (id, category, name, last_price, normal_price, notified_price)
                VALUES (?, ?, ?, ?, ?, NULL)
                """,
                (item_id, category, item["name"], price, normal_price),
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
        print(f"  [?] Кандидат ({category}) [{trigger}]: {price} ₽ vs ~{ref_price} ₽ | {item['name']}")
        ai_res = verify_with_ai(category, item["name"], price, ref_price, trigger)

        if ai_res and ai_res["is_target_product"] and ai_res["is_worth_buying"]:
            deal = {
                "trigger": trigger,
                "category": category,
                "name": item["name"],
                "price": price,
                "base_price": item["base_price"],
                "ref_price": ref_price,
                "discount_pct": discount_pct,
                "verdict": ai_res["short_verdict"],
                "url": item["url"],
            }
            if send_ozon_alert(deal):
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


def run_hunter():
    conn = sqlite3.connect(DB_FILE)
    init_db(conn)

    with sync_playwright() as p:
        launch_kwargs = dict(
            user_data_dir=str(PROFILE_DIR),
            channel="chrome",
            headless=False,
            ignore_default_args=["--enable-automation", "--no-sandbox"],
            no_viewport=True,
            permissions=[],
            locale="ru-RU",
        )
        if PROXY:
            launch_kwargs["proxy"] = PROXY

        context = p.chromium.launch_persistent_context(**launch_kwargs)
        page = context.pages[0] if context.pages else context.new_page()

        print("[Ozon Hunter] Открываю главную Ozon...")
        page.goto("https://www.ozon.ru/", wait_until="domcontentloaded", timeout=45000)
        for _ in range(15):
            time.sleep(1)
            t = page.title()
            if t and "Antibot" not in t and not t.startswith("Loading"):
                break

        try:
            cycle = 0
            while True:
                cycle += 1
                start_ts = time.time()
                now = datetime.now().strftime("%H:%M:%S")
                print(f"\n[{now}] === Ozon Круг #{cycle} ===")

                total_alerts = 0
                consecutive_blocks = 0

                for query, min_p, max_p, alert_price in TARGETS:
                    products = fetch_ozon_category(page, query, min_p, max_p)
                    if products is None:
                        consecutive_blocks += 1
                        if consecutive_blocks >= 3:
                            print("  [!] Серия блокировок Ozon — беру паузу 5 минут...")
                            time.sleep(300)
                            consecutive_blocks = 0
                        continue

                    consecutive_blocks = 0
                    sent = process_products(conn, query, products, alert_price)
                    total_alerts += sent
                    time.sleep(random.uniform(1.2, 2.2))

                elapsed = time.time() - start_ts
                print(f"[{datetime.now().strftime('%H:%M:%S')}] Ozon Круг #{cycle} завершен за {elapsed:.1f} сек. Уведомлений: {total_alerts}")

                pause = CYCLE_PAUSE_SECONDS + random.randint(-20, 30)
                print(f"Пауза {pause} сек. до следующего обхода...")
                time.sleep(pause)
        finally:
            context.close()
            conn.close()


if __name__ == "__main__":
    run_hunter()