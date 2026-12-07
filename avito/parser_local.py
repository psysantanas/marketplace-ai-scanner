import json
import re
from pathlib import Path
from bs4 import BeautifulSoup

HTML_FILE = Path("avito_page.html1.webarchive")
OUTPUT_FILE = Path("items.json")
TARGET_MODELS = ("12", "13", "14", "15", "16")


def parse_items(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select('[data-marker="item"]')
    print(f"Всего карточек в файле: {len(cards)}")

    results = []
    for card in cards:
        title_el = card.select_one('[itemprop="name"]')
        price_el = card.select_one('[itemprop="price"]')
        link_el = card.select_one('a[data-marker="item-title"]')
        desc_el = card.select_one('[class*="item-description"]') or card.select_one('meta[itemprop="description"]')

        if not (title_el and price_el and link_el):
            continue

        title = title_el.get_text(strip=True)
        price = int(price_el.get("content", 0))

        href = link_el.get("href", "")
        link = href if href.startswith("http") else "https://www.avito.ru" + href.split("?")[0]

        if desc_el:
            description = desc_el.get("content") if desc_el.name == "meta" else desc_el.get_text(" ", strip=True)
        else:
            description = ""

        # Фильтр: iPhone 12+ и цена 5 000–50 000 ₽
        has_target_model = any(
            re.search(rf"\b{model}\b", title, re.IGNORECASE)
            for model in TARGET_MODELS
        )
        if not has_target_model or price > 50000 or price < 5000:
            continue

        results.append({
            "id": card.get("data-item-id"),
            "title": title,
            "price": price,
            "url": link,
            "description": description.strip(),
        })

    return results


if __name__ == "__main__":
    if not HTML_FILE.exists():
        print(f"Файл {HTML_FILE} не найден. Сохрани страницу из браузера в папку проекта.")
        exit(1)

    html = HTML_FILE.read_text(encoding="utf-8", errors="ignore")
    items = parse_items(html)

    OUTPUT_FILE.write_text(
        json.dumps(items, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(f"После фильтра (iPhone 12+, 5 000–50 000 ₽): {len(items)} шт.")
    print(f"Результат сохранен в {OUTPUT_FILE}\n")

    for item in items[:5]:
        print(f"[{item['price']} ₽] {item['title']}")
        print(f"Описание: {item['description'][:120]}...")
        print("-" * 50)