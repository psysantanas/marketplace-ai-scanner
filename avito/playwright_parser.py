import random
import re
import time
from datetime import datetime
from pathlib import Path

from bs4 import BeautifulSoup
from patchright.sync_api import sync_playwright

URL = "https://www.avito.ru/izhevsk/telefony/mobilnye_telefony/apple/do-50tr-ASgBAgECAkS0wA3OqzmwwQ2I_DcBRcaaDBV7ImZyb20iOjAsInRvIjo1MDAwMH0?context=H4sIAAAAAAAA_wEmANn_YToxOntzOjE6InkiO3M6MTY6IkVaVElBNFZpQXk5STg0YXQiO30H-tFlJgAAAA&f=ASgBAgECA0S0wA3OqzmwwQ2I_DeMpxiYotsVAUXGmgwVeyJmcm9tIjowLCJ0byI6NTAwMDB9&localPriority=0&p=1&s=104&user=1"

PROFILE_DIR = Path("browser_profile")
TARGET_MODELS = ("12", "13", "14", "15", "16", "17")
INTERVAL_SECONDS = 4 * 60


class AvitoBlockedError(Exception):
    """Выбрасывается, если Авито показал капчу или ограничил доступ по IP."""


def parse_items(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select('[data-marker="item"]')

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


class AvitoBrowser:
    def __init__(self, base_url: str = URL):
        self.base_url = base_url
        self._pw = None
        self.context = None
        self.page = None

    def __enter__(self):
        self._pw = sync_playwright().start()
        self.context = self._pw.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            channel="chrome",
            headless=False,
            ignore_default_args=["--enable-automation", "--no-sandbox"],
            no_viewport=True,
            locale="ru-RU",
        )
        self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
        self.page.route(
            "**/*",
            lambda route: route.abort()
            if route.request.resource_type in ("media", "font")
            else route.continue_(),
        )
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self.context:
            self.context.close()
        if self._pw:
            self._pw.stop()

    def _build_page_url(self, page_num: int) -> str:
        if re.search(r"([?&])p=\d+", self.base_url):
            return re.sub(r"([?&])p=\d+", rf"\g<1>p={page_num}", self.base_url)
        sep = "&" if "?" in self.base_url else "?"
        return f"{self.base_url}{sep}p={page_num}"

    def fetch_html(self, page_num: int = 1) -> str:
        target_url = self._build_page_url(page_num)
        print(f"[{datetime.now().strftime('%H:%M:%S')}] Загружаю стр. {page_num}...")
        self.page.goto(target_url, wait_until="domcontentloaded", timeout=60000)

        try:
            self.page.wait_for_selector('[data-marker="item"]', timeout=15000)
        except Exception:
            title = self.page.title()
            print(f"  [!] Карточки не появились (заголовок: {title}). Жду 45 сек на случай ручного прохождения капчи...")
            try:
                self.page.wait_for_selector('[data-marker="item"]', timeout=45000)
            except Exception as e:
                raise AvitoBlockedError(f"Авито заблокировал выдачу или требует капчу ({title})") from e

        self.page.mouse.wheel(0, 1200)
        time.sleep(random.uniform(1.2, 2.0))
        self.page.mouse.wheel(0, 1400)
        time.sleep(random.uniform(1.2, 2.2))

        return self.page.content()
