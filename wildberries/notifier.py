import os
import httpx
from dotenv import load_dotenv

load_dotenv()

TG_BOT_TOKEN = os.getenv("TG_BOT_TOKEN")
TG_CHAT_ID = os.getenv("TG_CHAT_ID")


def send_wb_alert(deal: dict) -> bool:
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        print("  [TG] Не заданы TG_BOT_TOKEN или TG_CHAT_ID в .env")
        return False

    text = (
        f"🚨 <b>WB: {deal['trigger']}</b>\n"
        f"🏷 Категория: {deal['category']}\n\n"
        f"📦 <b>{deal['brand']} — {deal['name']}</b>\n"
        f"💰 Цена сейчас: <b>{deal['price']} ₽</b>\n"
        f"📊 Обычная / медиана: ~{deal['ref_price']} ₽ (скидка <b>-{deal['discount_pct']}%</b>)\n"
        f"⭐ Отзывы: {deal['feedbacks']} | Рейтинг: {deal['rating']}\n"
        f"🤖 ИИ: {deal['verdict']}\n\n"
        f"🔗 <a href=\"{deal['url']}\">Открыть карточку WB</a>"
    )

    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TG_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }

    try:
        resp = httpx.post(url, json=payload, timeout=15)
        if resp.status_code == 200:
            return True
        print(f"  [TG] Ошибка ({resp.status_code}): {resp.text}")
        return False
    except Exception as e:
        print(f"  [TG] Ошибка сети: {e}")
        return False