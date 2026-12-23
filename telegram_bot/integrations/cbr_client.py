"""Клиент ЦБ РФ: официальные курсы валют для пересчёта цен в рубли.

Использование (для бэкендера):

    rate = await get_rub_rate("USD")        # Decimal, например Decimal('82.7937')
    price_rub = price * rate

    info = await get_rub_rate_info("USD")   # {"rate": Decimal, "rate_id": int}
    # rate_id нужен, чтобы сохранить ссылку на курс в app.offers.rate_id
    # (для RUB rate_id = None — пересчёт не требуется)

При отсутствии курса за нужную дату запрашиваем ЦБ. При сбое используем
резервный курс не старше 14 дней или возвращаем None.
"""
from datetime import date, datetime
from decimal import Decimal
import time
import xml.etree.ElementTree as ET

import httpx

from .dates import MOSCOW
from .db import get_latest_rate, log_integration, save_rate

API_URL = "https://www.cbr.ru/scripts/XML_daily.asp"
TIMEOUT = 10.0

MAX_FALLBACK_AGE_DAYS = 14

# ЦБ отдаёт XML-документ в кодировке windows-1251, с явным User-Agent надёжнее.
HEADERS = {"User-Agent": "Mozilla/5.0 (integra-project bot)"}


async def get_rub_rate(currency: str, on_date: date | None = None) -> Decimal | None:
    """Возвращает курс ЦБ РФ: сколько рублей за 1 единицу валюты."""
    info = await _resolve_rate(currency, on_date)
    return info["rate"] if info is not None else None


async def get_rub_rate_info(currency: str, on_date: date | None = None) -> dict | None:
    """Возвращает курс, его id и для иностранной валюты дату публикации.

    rate_id — id строки в raw.currency_rates (для RUB всегда None).
    """
    return await _resolve_rate(currency, on_date)


async def _resolve_rate(currency: str, on_date: date | None) -> dict | None:
    currency = currency.upper().strip()
    if currency == "RUB":
        return {"rate": Decimal("1"), "rate_id": None}

    today = on_date or datetime.now(MOSCOW).date()

    # 1. Смотрим, что уже есть в базе
    cached = await get_latest_rate(currency, today)
    fallback = None
    if cached is not None and cached["rate"] > 0:
        age = (today - cached["rate_date"]).days
        if 0 <= age <= MAX_FALLBACK_AGE_DAYS:
            fallback = {"rate": cached["rate"], "rate_id": cached["id"],
                        "rate_date": cached["rate_date"]}
            if age == 0:
                return fallback
            fallback["fallback"] = True

    # 2. Запрашиваем свежий XML у ЦБ РФ
    start = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, headers=HEADERS) as client:
            response = await client.get(API_URL, params={"date_req": today.strftime("%d/%m/%Y")})
        response.raise_for_status()
        root = ET.fromstring(response.content)
        xml_date = datetime.strptime(root.attrib["Date"], "%d.%m.%Y").date()
        if xml_date > today:
            raise ValueError("ЦБ вернул курс позднее запрошенной даты")
        rates = {}
        for valute in root.findall("Valute"):
            code = valute.findtext("CharCode")
            nominal = Decimal(valute.findtext("Nominal") or "1")
            value = Decimal((valute.findtext("Value") or "0").replace(",", "."))
            if code and nominal > 0 and value > 0:
                rates[code] = (value / nominal).quantize(Decimal("0.0001"))
        if rates.get(currency, 0) <= 0:
            raise ValueError("Валюта не найдена в справочнике ЦБ")
    except Exception as exc:
        # Сервис недоступен — отдаём последний известный курс, но логируем ошибку
        duration_ms = int((time.monotonic() - start) * 1000)
        error = str(exc) or type(exc).__name__
        await log_integration("cbr", f"курс {currency}", "error", error[:300], duration_ms)
        return fallback

    duration_ms = int((time.monotonic() - start) * 1000)

    # 3. Сохраняем курсы из одной публикации ЦБ.
    rate_ids: dict[str, int] = {}
    for code, rate in rates.items():
        rate_ids[code] = await save_rate(code, rate, xml_date)
    await log_integration("cbr", f"курсы за {xml_date}", "success", None, duration_ms)

    return {"rate": rates[currency], "rate_id": rate_ids[currency], "rate_date": xml_date}
