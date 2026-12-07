import json
import os
import sqlite3
import statistics
import time
from collections import defaultdict
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from openai import OpenAI
from pydantic import BaseModel, Field

load_dotenv()

client = OpenAI(
    api_key=os.getenv("API_KEY"),
    base_url=os.getenv("BASE_URL"),
)
MODEL = os.getenv("MODEL", "openai/gpt-oss-120b")

ITEMS_FILE = Path("items.json")
DB_FILE = Path("avito_iphones.db")
DISCOUNT_THRESHOLD = 0.15  # Ищем варианты дешевле медианы минимум на 15%


class PhoneEvaluation(BaseModel):
    model: str = Field(description="Точная модель, например: iPhone 14 Pro Max")
    storage_gb: int | None = Field(description="Объем памяти в ГБ, например 128, или null")
    battery_health: int | None = Field(description="Процент АКБ, если указан, иначе null")
    seller_type: Literal["private", "shop", "unknown"] = Field(
        description="private — частник, shop — магазин/перекуп/скупка, unknown — неясно"
    )
    has_critical_defects: bool = Field(
        description="true, если на запчасти, не работает Face ID/True Tone/модем/зарядка, битый экран, заблокирован iCloud/MDM или сложный ремонт"
    )
    defects_summary: str = Field(description="Кратко перечисли дефекты или напиши 'Нет'")
    worth_checking: bool = Field(
        description="true, если телефон рабочий, без критических дефектов и похож на живой вариант от частника"
    )
    short_verdict: str = Field(
        description="Одно короткое предложение: почему стоит смотреть или почему отсеян"
    )


SYSTEM_PROMPT = """Ты — эксперт по проверке и перепродаже б/у iPhone на Авито.
Твоя задача — проанализировать заголовок, цену и описание объявления и вернуть строгий JSON.

Правила оценки:
1. Критические дефекты (has_critical_defects = true): на запчасти, не работает плата/модем/зарядка/Face ID/камера, разбитый экран/задняя крышка, заблокирован (iCloud, MDM, оператор), копия/реплика, восстановленный (реф/витринный образец).
2. Мелкие царапины, потертости на гранях от чехла или АКБ 80%+ — это НЕ критические дефекты.
3. Если в тексте есть признаки магазина («гарантия», «трейд-ин», «рассрочка», «в наличии много моделей», «наш магазин») — ставь seller_type = "shop".
4. Верни СТРОГО валидный JSON ровно с этими 8 ключами (без лишнего текста и оберток):
{
  "model": "строка, например: iPhone 14 Pro Max",
  "storage_gb": 128,
  "battery_health": 85,
  "seller_type": "private",
  "has_critical_defects": false,
  "defects_summary": "кратко дефекты или 'Нет'",
  "worth_checking": true,
  "short_verdict": "одно короткое предложение: почему стоит смотреть или почему отсеян"
}
Примечание: для storage_gb и battery_health ставь число (int) или null, если не указано. Для seller_type только одно из значений: "private", "shop", "unknown"."""


def init_db(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS items (
            id TEXT PRIMARY KEY,
            title TEXT,
            price INTEGER,
            url TEXT,
            description TEXT,
            model TEXT,
            storage_gb INTEGER,
            battery_health INTEGER,
            seller_type TEXT,
            has_critical_defects INTEGER,
            defects_summary TEXT,
            worth_checking INTEGER,
            short_verdict TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()


def get_existing_ids(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT id FROM items").fetchall()
    return {row[0] for row in rows}


def save_item(conn: sqlite3.Connection, item: dict, ai: dict) -> None:
    conn.execute(
        """
        INSERT OR REPLACE INTO items (
            id, title, price, url, description,
            model, storage_gb, battery_health, seller_type,
            has_critical_defects, defects_summary, worth_checking, short_verdict
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            str(item["id"]),
            item["title"],
            item["price"],
            item["url"],
            item["description"],
            ai["model"].strip(),
            ai["storage_gb"],
            ai["battery_health"],
            ai["seller_type"],
            int(ai["has_critical_defects"]),
            ai["defects_summary"],
            int(ai["worth_checking"]),
            ai["short_verdict"],
        ),
    )
    conn.commit()


def evaluate_item(item: dict) -> dict | None:
    user_content = (
        f"Заголовок: {item['title']}\n"
        f"Цена: {item['price']} ₽\n"
        f"Описание: {item['description'] or 'Нет описания'}"
    )
    try:
        response = client.chat.completions.create(
            model=MODEL,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_content},
            ],
            response_format={"type": "json_object"},
            temperature=0.1,
        )
        raw_json = response.choices[0].message.content
        parsed = PhoneEvaluation.model_validate_json(raw_json)
        return parsed.model_dump()
    except Exception as e:
        print(f"  Ошибка при оценке {item['id']}: {e}")
        return None


def analyze_market(conn: sqlite3.Connection) -> None:
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT * FROM items
        WHERE worth_checking = 1 AND has_critical_defects = 0
        """
    ).fetchall()

    # Группируем живые телефоны по связке (модель, память)
    groups: dict[tuple[str, int | None], list[sqlite3.Row]] = defaultdict(list)
    for row in rows:
        key = (row["model"].lower(), row["storage_gb"])
        groups[key].append(row)

    print("\n=== РЫНОЧНАЯ МЕДИАНА (живые телефоны) ===")
    deals = []

    for (model_lower, storage), group_items in sorted(groups.items()):
        prices = [r["price"] for r in group_items]
        median_price = int(statistics.median(prices))
        model_display = group_items[0]["model"]
        storage_display = f"{storage} ГБ" if storage else "? ГБ"

        print(
            f"  {model_display} ({storage_display}): "
            f"медиана {median_price} ₽ | шт: {len(prices)} | мин: {min(prices)} ₽"
        )

        # Ищем выгодные лоты, если в группе хотя бы 2 объявления для сравнения
        if len(prices) >= 2:
            for r in group_items:
                discount = (median_price - r["price"]) / median_price
                if discount >= DISCOUNT_THRESHOLD:
                    deals.append((discount, median_price, r))

    print(f"\n=== ВЫГОДНЫЕ ВАРИАНТЫ (дешевле медианы от {int(DISCOUNT_THRESHOLD * 100)}%) ===")
    if not deals:
        print("  Пока ничего не нашлось. Чем больше объявлений накопится в БД, тем точнее медиана.")
        return

    for discount, median_price, r in sorted(deals, key=lambda x: x[0], reverse=True):
        diff = median_price - r["price"]
        print(
            f"\n  🔥 [{r['price']} ₽] {r['model']} {r['storage_gb'] or '?'}ГБ "
            f"(рынок ~{median_price} ₽, выгода ~{diff} ₽ / -{int(discount * 100)}%)"
        )
        print(f"     АКБ: {r['battery_health'] or '?'}% | Продавец: {r['seller_type']}")
        print(f"     Вердикт: {r['short_verdict']}")
        print(f"     Ссылка: {r['url']}")


if __name__ == "__main__":
    conn = sqlite3.connect(DB_FILE)
    init_db(conn)

    items = json.loads(ITEMS_FILE.read_text(encoding="utf-8"))
    existing_ids = get_existing_ids(conn)
    new_items = [item for item in items if str(item["id"]) not in existing_ids]

    print(f"Всего в файле: {len(items)} | Уже в БД: {len(existing_ids)} | Новых к проверке: {len(new_items)}")

    for idx, item in enumerate(new_items, start=1):
        print(f"[{idx}/{len(new_items)}] Проверяю: {item['title']} ({item['price']} ₽)...")
        ai_result = evaluate_item(item)
        if ai_result:
            save_item(conn, item, ai_result)
        time.sleep(2.0)  # Пауза для бесплатного лимита Groq

    analyze_market(conn)
    conn.close()