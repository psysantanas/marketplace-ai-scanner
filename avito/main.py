import os
import random
import sqlite3
import statistics
import time
from collections import defaultdict
from datetime import datetime

import httpx
from dotenv import load_dotenv

from db_analyzer import (
    DB_FILE,
    DISCOUNT_THRESHOLD,
    evaluate_item,
    init_db,
    save_item,
)
from notifier import send_telegram_alert
from playwright_parser import (
    INTERVAL_SECONDS,
    URL,
    AvitoBlockedError,
    AvitoBrowser,
    parse_items,
)

load_dotenv()

MAX_DISCOUNT_NO_DESC = 0.45   # Если нет описания и скидка > 45% — считаем мусором/фейком
PRICE_DROP_RECHECK = 0.15     # Перепроверяем старое объявление, если цена упала на 15%+
BLOCK_COOLDOWN_SECONDS = 900  # Пауза 15 минут при блокировке/капче


def send_system_warning(message: str) -> None:
    token = os.getenv("TG_BOT_TOKEN")
    chat_id = os.getenv("TG_CHAT_ID")
    if not token or not chat_id:
        return
    try:
        httpx.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": message, "parse_mode": "HTML"},
            timeout=10,
        )
    except Exception:
        pass


def ensure_notified_column(conn: sqlite3.Connection) -> None:
    try:
        conn.execute("ALTER TABLE items ADD COLUMN notified INTEGER DEFAULT 0")
        conn.commit()
    except sqlite3.OperationalError:
        pass


def get_existing_prices(conn: sqlite3.Connection) -> dict[str, int]:
    conn.row_factory = None
    rows = conn.execute("SELECT id, price FROM items").fetchall()
    return {str(r[0]): int(r[1]) for r in rows}


def process_and_notify_deals(conn: sqlite3.Connection) -> None:
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT * FROM items
            WHERE worth_checking = 1 AND has_critical_defects = 0
            """
        ).fetchall()

        groups: dict[tuple[str, int | None], list[sqlite3.Row]] = defaultdict(list)
        for row in rows:
            key = (row["model"].lower(), row["storage_gb"])
            groups[key].append(row)

        sent_count = 0
        for (_, _), group_items in groups.items():
            if len(group_items) < 2:
                continue

            prices = [r["price"] for r in group_items]
            median_price = int(statistics.median(prices))

            for r in group_items:
                if r["notified"] == 1:
                    continue

                discount = (median_price - r["price"]) / median_price
                if discount < DISCOUNT_THRESHOLD:
                    continue

                has_desc = bool(r["description"] and len(r["description"].strip()) >= 15)
                if not has_desc and discount > MAX_DISCOUNT_NO_DESC:
                    print(f"  [Пропуск] {r['title']} ({r['price']} ₽) — нет описания при скидке {int(discount * 100)}%")
                    continue

                deal = {
                    "id": r["id"],
                    "model": r["model"],
                    "storage_gb": r["storage_gb"],
                    "price": r["price"],
                    "median_price": median_price,
                    "diff": median_price - r["price"],
                    "discount_pct": int(discount * 100),
                    "battery_health": r["battery_health"],
                    "seller_type": r["seller_type"],
                    "short_verdict": r["short_verdict"],
                    "url": r["url"],
                }

                if send_telegram_alert(deal):
                    conn.execute("UPDATE items SET notified = 1 WHERE id = ?", (r["id"],))
                    conn.commit()
                    sent_count += 1
                    time.sleep(1.0)

        print(f"Отправлено новых уведомлений в Telegram: {sent_count}")
    finally:
        conn.row_factory = None


def run_scanner():
    conn = sqlite3.connect(DB_FILE)
    init_db(conn)
    ensure_notified_column(conn)

    captcha_alert_sent = False

    try:
        with AvitoBrowser(URL) as browser:
            cycle = 0
            while True:
                cycle += 1
                now = datetime.now().strftime("%H:%M:%S")
                print(f"\n[{now}] === Avito Круг #{cycle} ===")

                try:
                    # На 1-м круге берем стр. 1 и 2 для актуальной медианы, дальше только свежую стр. 1
                    pages_to_scan = (1, 2) if cycle == 1 else (1,)
                    items_by_id = {}

                    for p_num in pages_to_scan:
                        html = browser.fetch_html(page_num=p_num)
                        for it in parse_items(html):
                            items_by_id[str(it["id"])] = it
                        if len(pages_to_scan) > 1:
                            time.sleep(random.uniform(2.5, 4.0))

                    items = list(items_by_id.values())
                    existing_prices = get_existing_prices(conn)

                    items_to_check = []
                    for item in items:
                        item_id = str(item["id"])
                        if item_id not in existing_prices:
                            items_to_check.append((item, "новое"))
                        elif item["price"] <= existing_prices[item_id] * (1 - PRICE_DROP_RECHECK):
                            old_p = existing_prices[item_id]
                            items_to_check.append((item, f"снижение цены {old_p} -> {item['price']} ₽"))

                    print(
                        f"Собрано: {len(items)} | В БД: {len(existing_prices)} | На проверку ИИ: {len(items_to_check)}"
                    )

                    for idx, (item, reason) in enumerate(items_to_check, start=1):
                        print(
                            f"  [{idx}/{len(items_to_check)}] ИИ ({reason}): {item['title']} ({item['price']} ₽)..."
                        )
                        ai_result = evaluate_item(item)
                        if ai_result:
                            # Если цена снизилась — сбрасываем старую запись, чтобы заново уведомить
                            conn.execute("DELETE FROM items WHERE id = ?", (item["id"],))
                            conn.commit()
                            save_item(conn, item, ai_result)
                        time.sleep(1.5)

                    process_and_notify_deals(conn)
                    captcha_alert_sent = False

                except AvitoBlockedError as block_err:
                    print(f"[{datetime.now().strftime('%H:%M:%S')}] {block_err}")
                    if not captcha_alert_sent:
                        send_system_warning(
                            "⚠️ <b>Avito Scanner:</b> появилась капча или ограничение IP.\n"
                            "Сканер встал на паузу 15 мин. Если видишь окно Chrome на Маке — можешь пройти проверку вручную."
                        )
                        captcha_alert_sent = True
                    time.sleep(BLOCK_COOLDOWN_SECONDS)
                    continue

                except Exception as e:
                    print(f"[{datetime.now().strftime('%H:%M:%S')}] Ошибка цикла: {e}")

                sleep_time = INTERVAL_SECONDS + random.randint(-30, 60)
                print(
                    f"Следующая проверка через {sleep_time // 60} мин. {sleep_time % 60} сек."
                )
                time.sleep(sleep_time)
    finally:
        conn.close()


if __name__ == "__main__":
    run_scanner()