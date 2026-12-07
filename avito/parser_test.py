import re
from bs4 import BeautifulSoup
from curl_cffi import requests

# Вставь сюда свою ссылку с настроенными фильтрами (город, до 50к, по дате)
URL = "https://www.avito.ru/izhevsk/telefony/mobilnye_telefony/apple/do-50tr-ASgBAgECAkS0wA3OqzmwwQ2I_DcBRcaaDBV7ImZyb20iOjAsInRvIjo1MDAwMH0?context=H4sIAAAAAAAA_wEmANn_YToxOntzOjE6InkiO3M6MTY6Ik5QVFJGT3VFS2ZGcFVXNDEiO32h-Sz1JgAAAA&f=ASgBAgECA0S0wA3OqzmwwQ2I_DeMpxiYotsVAUXGmgwVeyJmcm9tIjowLCJ0byI6NTAwMDB9&localPriority=0&s=104&user=1"

# Модели, которые нас интересуют (от 12 и выше)
TARGET_MODELS = ("12", "13", "14", "15", "16")


def fetch_page(url: str) -> str | None:
    headers = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
    }
    response = requests.get(
        url,
        impersonate="chrome",
        headers=headers,
        timeout=20,
    )
    print(f"HTTP статус: {response.status_code}")

    if response.status_code != 200:
        print("Авито не пустил (блок/капча). Первые 300 символов ответа:")
        print(response.text[:300])
        return None

    return response.text


def parse_items(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select('[data-marker="item"]')
    print(f"Найдено карточек на странице: {len(cards)}\n")

    results = []
    for card in cards:
        title_el = card.select_one('[itemprop="name"]')
        price_el = card.select_one('[itemprop="price"]')
        link_el = card.select_one('a[data-marker="item-title"]')
        desc_el = card.select_one('[class*="item-description"]')

        if not (title_el and price_el and link_el):
            continue

        title = title_el.get_text(strip=True)
        price = int(price_el.get("content", 0))
        link = "https://www.avito.ru" + link_el["href"].split("?")[0]
        description = desc_el.get_text(" ", strip=True) if desc_el else ""

        # Базовый фильтр: только iPhone 12+ и цена до 50к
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
            "description": description,
        })

    return results


if __name__ == "__main__":
    html = fetch_page(URL)
    if html:
        items = parse_items(html)
        print(f"После фильтра (iPhone 12+, 5 000–50 000 ₽): {len(items)} шт.\n")
        for item in items[:10]:
            print(f"[{item['price']} ₽] {item['title']}")
            print(f"Ссылка: {item['url']}")
            if item["description"]:
                print(f"Описание: {item['description'][:120]}...")
            print("-" * 50)