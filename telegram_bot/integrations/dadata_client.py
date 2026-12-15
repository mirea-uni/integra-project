"""Клиент DaData: поиск организации по ИНН.

Использование (для бэкендера — только это):

    from integrations.dadata_client import find_company

    company = await find_company("7707083893")
    if company is None:
        # организация не найдена или сервис недоступен
        ...
    company["name"]    # 'ПАО Сбербанк'
    company["status"]  # 'ACTIVE'
    company["id"]      # id строки в raw.suppliers (нужен для app.offers)

Внутри функция сама:
  1. смотрит кэш raw.suppliers (повторный ИНН не тратит запрос к API);
  2. при необходимости вызывает DaData findById/party;
  3. сохраняет результат в raw.suppliers;
  4. пишет о вызове в tech.integration_log.

Документация API: https://dadata.ru/api/find-party/
Бесплатный тариф: до 10 000 запросов в день.
"""
import os
from datetime import datetime, timezone

import httpx

from .db import get_supplier_by_inn, log_integration, save_supplier

API_URL = "https://suggestions.dadata.ru/suggestions/api/4_1/rs/findById/party"
TIMEOUT = 10.0  # секунд на ответ DaData


def _ms_to_date(ms: int | None):
    """DaData отдаёт даты в миллисекундах с 01.01.1970 — переводим в обычную дату."""
    if not ms:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date()


async def find_company(inn: str) -> dict | None:
    """Находит организацию по ИНН. Возвращает dict или None.

    None означает: организация не найдена, токен не задан или сервис недоступен.
    Во всех случаях в tech.integration_log пишется причина.
    """
    inn = inn.strip()

    # 1. Кэш: если такой ИНН уже смотрели — берём из базы, API не трогаем
    cached = await get_supplier_by_inn(inn)
    if cached is not None:
        return dict(cached)

    # 2. Запрос к DaData
    token = os.environ.get("DADATA_TOKEN")
    if not token:
        await log_integration("dadata", f"ИНН {inn}", "error", "DADATA_TOKEN не задан в .env")
        return None

    headers = {
        "Authorization": f"Token {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            response = await client.post(API_URL, headers=headers, json={"query": inn})
        response.raise_for_status()
        suggestions = response.json().get("suggestions", [])
    except Exception as exc:
        await log_integration("dadata", f"ИНН {inn}", "error", str(exc)[:300])
        return None

    # 3. Такой ИНН неизвестен DaData
    if not suggestions:
        await log_integration("dadata", f"ИНН {inn}", "error", "Компания не найдена")
        return None

    # 4. Из списка выбираем головную организацию (если есть филиалы)
    main = next(
        (s for s in suggestions if s.get("data", {}).get("branch_type") == "MAIN"),
        suggestions[0],
    )
    d = main["data"]
    state = d.get("state") or {}
    address = d.get("address") or {}
    address_data = address.get("data") or {}

    company = {
        "inn": d.get("inn"),
        "name": (d.get("name") or {}).get("short_with_opf"),
        "ogrn": d.get("ogrn"),
        "kpp": d.get("kpp"),
        "opf": (d.get("opf") or {}).get("short"),
        "okved": d.get("okved"),
        "status": state.get("status"),
        "reg_date": _ms_to_date(state.get("registration_date")),
        "region": address_data.get("region"),
        "director": (d.get("management") or {}).get("name"),
        "address": address.get("value"),
    }

    # 5. Сохраняем в кэш и журналируем успех
    company["id"] = await save_supplier(company)
    await log_integration("dadata", f"ИНН {inn}", "success", None)
    return company
