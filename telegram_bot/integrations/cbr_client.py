"""Клиент ЦБ РФ: официальные курсы валют для пересчёта цен в рубли.

Использование (для бэкендера):

    rate = await get_rub_rate("USD")        # Decimal, например Decimal('82.7937')
    price_rub = price * rate

    info = await get_rub_rate_info("USD")   # {"rate": Decimal, "rate_id": int}
    # rate_id нужен, чтобы сохранить ссылку на курс в app.offers.rate_id
    # (для RUB rate_id = None — пересчёт не требуется)

Возвращается None, только если курса нет ни в базе, ни у ЦБ (крайне маловероятно).

Логика работы:
  1. если курс за последние 14 дней уже есть в raw.currency_rates — берём его,
     ЦБ не дёргаем (в выходные и праздники новых курсов не выходит,
     действует последний официальный);
  2. иначе запрашиваем XML_daily.asp, сохраняем курсы за дату из XML;
  3. любой исход пишем в tech.integration_log (с замером времени).
"""
from datetime import date, datetime
from decimal import Decimal
import time
import xml.etree.ElementTree as ET

import httpx

from .db import get_latest_rate, log_integration, save_rate

API_URL = "https://www.cbr.ru/scripts/XML_daily.asp"
TIMEOUT = 10.0

# Если свежий курс младше этого срока — считаем его действующим, ЦБ не трогаем.
MAX_RATE_AGE_DAYS = 14

# ЦБ отдаёт XML-документ в кодировке windows-1251, с явным User-Agent надёжнее.
HEADERS = {"User-Agent": "Mozilla/5.0 (integra-project bot)"}


async def get_rub_rate(currency: str, on_date: date | None = None) -> Decimal | None:
    """Возвращает курс ЦБ РФ: сколько рублей за 1 единицу валюты."""
    info = await _resolve_rate(currency, on_date)
    return info["rate"] if info is not None else None


async def get_rub_rate_info(currency: str, on_date: date | None = None) -> dict | None:
    """Возвращает {"rate": Decimal, "rate_id": int|None} для сохранения предложения.

    rate_id — id строки в raw.currency_rates (для RUB всегда None).
    """
    return await _resolve_rate(currency, on_date)


async def _resolve_rate(currency: str, on_date: date | None) -> dict | None:
    """Общая логика: кэш 14 дней → ЦБ → последний известный курс."""
    currency = currency.upper().strip()
    if currency == "RUB":
        return {"rate": Decimal("1"), "rate_id": None}

    today = on_date or date.today()

    # 1. Смотрим, что уже есть в базе
    cached = await get_latest_rate(currency, today)
    max_age = MAX_RATE_AGE_DAYS if on_date is None else 0
    if cached is not None and (today - cached["rate_date"]).days <= max_age:
        return {"rate": cached["rate"], "rate_id": cached["id"]}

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
    except Exception as exc:
        # Сервис недоступен — отдаём последний известный курс, но логируем ошибку
        duration_ms = int((time.monotonic() - start) * 1000)
        await log_integration("cbr", f"курс {currency}", "error", str(exc)[:300], duration_ms)
        if cached is not None:
            return {"rate": cached["rate"], "rate_id": cached["id"]}
        return None

    duration_ms = int((time.monotonic() - start) * 1000)

    # 3. Разбираем XML. В файле: дата + список валют с номиналом и значением
    rates: dict[str, Decimal] = {}
    for valute in root.findall("Valute"):
        code = valute.findtext("CharCode")
        nominal = Decimal(valute.findtext("Nominal") or "1")
        value = Decimal((valute.findtext("Value") or "0").replace(",", "."))
        # Номинал: например, 10 йен — приводим к курсу за 1 единицу
        rates[code] = (value / nominal).quantize(Decimal("0.0001"))

    # 4. Сохраняем все полученные курсы (USD, EUR и прочие пригодятся)
    rate_ids: dict[str, int] = {}
    for code, rate in rates.items():
        rate_ids[code] = await save_rate(code, rate, xml_date)
    await log_integration("cbr", f"курсы за {xml_date}", "success", None, duration_ms)

    # 5. Отдаём запрошенную валюту; если ЦБ её не торгует — последний известный
    if currency in rates:
        return {"rate": rates[currency], "rate_id": rate_ids[currency]}
    await log_integration("cbr", f"курс {currency}", "error", "Валюта не найдена в справочнике ЦБ")
    if cached is not None:
        return {"rate": cached["rate"], "rate_id": cached["id"]}
    return None
