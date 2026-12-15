"""Клиент ЦБ РФ: официальные курсы валют для пересчёта цен в рубли.

Использование (для бэкендера — только это):

    from integrations.cbr_client import get_rub_rate

    rate = await get_rub_rate("USD")   # Decimal, например Decimal('82.7937')
    price_rub = price * rate

    rate = await get_rub_rate("RUB")   # всегда Decimal('1')

Возвращает None, только если курса нет ни в базе, ни у ЦБ (крайне маловероятно).

Логика работы:
  1. если курс за последние 14 дней уже есть в raw.currency_rates — берём его,
     ЦБ не дёргаем (в выходные и праздники новых курсов не выходит,
     действует последний официальный);
  2. иначе запрашиваем XML_daily.asp, сохраняем курсы за дату из XML;
  3. любой исход пишем в tech.integration_log.
"""
from datetime import date, datetime
from decimal import Decimal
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
    currency = currency.upper().strip()
    if currency == "RUB":
        return Decimal("1")

    today = on_date or date.today()

    # 1. Смотрим, что уже есть в базе
    cached = await get_latest_rate(currency)
    if cached is not None and (today - cached["rate_date"]).days <= MAX_RATE_AGE_DAYS:
        return cached["rate"]

    # 2. Запрашиваем свежий XML у ЦБ РФ
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, headers=HEADERS) as client:
            response = await client.get(API_URL)
        response.raise_for_status()
        root = ET.fromstring(response.content)
    except Exception as exc:
        # Сервис недоступен — отдаём последний известный курс, но логируем ошибку
        await log_integration("cbr", f"курс {currency}", "error", str(exc)[:300])
        return cached["rate"] if cached is not None else None

    # 3. Разбираем XML. В файле: дата + список валют с номиналом и значением
    try:
        xml_date = datetime.strptime(root.get("Date"), "%d.%m.%Y").date()
    except Exception:
        xml_date = today

    rates: dict[str, Decimal] = {}
    for valute in root.findall("Valute"):
        code = valute.findtext("CharCode")
        nominal = Decimal(valute.findtext("Nominal") or "1")
        value = Decimal((valute.findtext("Value") or "0").replace(",", "."))
        # Номинал: например, 10 йен — приводим к курсу за 1 единицу
        rates[code] = (value / nominal).quantize(Decimal("0.0001"))

    # 4. Сохраняем все полученные курсы (USD, EUR и прочие пригодятся)
    for code, rate in rates.items():
        await save_rate(code, rate, xml_date)
    await log_integration("cbr", f"курсы за {xml_date}", "success", None)

    # 5. Отдаём запрошенную валюту; если ЦБ её не торгует — последний известный
    if currency in rates:
        return rates[currency]
    await log_integration("cbr", f"курс {currency}", "error", "Валюта не найдена в справочнике ЦБ")
    return cached["rate"] if cached is not None else None
