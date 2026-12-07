import json
import os
import time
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
MODEL = os.getenv("MODEL", "llama-3.3-70b-versatile")

ITEMS_FILE = Path("items.json")
ANALYZED_FILE = Path("analyzed_items.json")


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
    defects_summary: str = Field(
        description="Кратко перечисли дефекты или напиши 'Нет'"
    )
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
        print(f"Ошибка при оценке {item['id']}: {e}")
        return None


if __name__ == "__main__":
    items = json.loads(ITEMS_FILE.read_text(encoding="utf-8"))
    sample = items[:10]  # Для теста берем первые 10 объявлений

    results = []
    for idx, item in enumerate(sample, start=1):
        print(f"[{idx}/{len(sample)}] Проверяю: {item['title']} ({item['price']} ₽)...")
        evaluation = evaluate_item(item)
        if evaluation:
            merged = {**item, "ai": evaluation}
            results.append(merged)
        time.sleep(1.5)  # Небольшая пауза, чтобы не упереться в лимиты бесплатного API

    ANALYZED_FILE.write_text(
        json.dumps(results, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print("\n=== ИТОГИ ПРОВЕРКИ ===\n")
    good = [r for r in results if r["ai"]["worth_checking"]]
    bad = [r for r in results if not r["ai"]["worth_checking"]]

    print(f"Подходят ({len(good)} шт.):")
    for r in good:
        ai = r["ai"]
        print(f"  + [{r['price']} ₽] {ai['model']} {ai['storage_gb'] or '?'}ГБ | АКБ: {ai['battery_health'] or '?'}%")
        print(f"    Вердикт: {ai['short_verdict']}")
        print(f"    Ссылка: {r['url']}\n")

    print(f"Отсеяны ({len(bad)} шт.):")
    for r in bad:
        ai = r["ai"]
        print(f"  - [{r['price']} ₽] {r['title']} -> {ai['short_verdict']}")