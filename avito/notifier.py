import os
import httpx
from dotenv import load_dotenv

load_dotenv()

TG_BOT_TOKEN = os.getenv("TG_BOT_TOKEN")
TG_CHAT_ID = os.getenv("TG_CHAT_ID")


def send_telegram_alert(deal: dict) -> bool:
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        print("  [TG] Не заданы TG_BOT_TOKEN или TG_CHAT_ID в .env — уведомление пропущено.")
        return False

    text = (
        f"🔥 <b>{deal['model']} {deal['storage_gb'] or '?'} ГБ</b>\n"
        f"💰 Цена: <b>{deal['price']} ₽</b> (рынок ~{deal['median_price']} ₽)\n"
        f"📉 Выгода: <b>~{deal['diff']} ₽ (-{deal['discount_pct']}%)</b>\n"
        f"🔋 АКБ: {deal['battery_health'] or '?'}% | Продавец: {deal['seller_type']}\n"
        f"🤖 ИИ: {deal['short_verdict']}\n\n"
        f"🔗 <a href=\"{deal['url']}\">Открыть на Авито</a>"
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
        print(f"  [TG] Ошибка отправки ({resp.status_code}): {resp.text}")
        return False
    except Exception as e:
        print(f"  [TG] Ошибка сети: {e}")
        return False