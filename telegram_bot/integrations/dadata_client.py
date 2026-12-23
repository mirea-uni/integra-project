"""Клиент DaData: поиск организации по ИНН.

Использование (для бэкендера — только это):

    from integrations.dadata_client import find_company, validate_inn

    if not validate_inn(inn):      # отсеять мусорные ИНН до платного запроса
        ...
    company = await find_company("7707083893")
    if company is None:
        # организация не найдена или сервис недоступен
        ...
    company["name"]    # 'ПАО Сбербанк'
    company["status"]  # 'ACTIVE'
    company["id"]      # id строки в raw.suppliers (нужен для app.offers)

Внутри функция сама:
  1. смотрит кэш raw.suppliers (запись младше 7 дней — API не трогает);
  2. устаревшую запись освежает из DaData; если DaData недоступна —
     возвращает старую, бот не падает;
  3. сохраняет результат в raw.suppliers;
  4. пишет о вызове в tech.integration_log (с замером времени).

Документация API: https://dadata.ru/api/find-party/
Бесплатный тариф: до 10 000 запросов в день.
"""
import os
import time
from datetime import datetime, timezone

import httpx

from .dates import MOSCOW, moscow_time
from .db import get_supplier_by_inn, log_integration, save_supplier

API_URL = "https://suggestions.dadata.ru/suggestions/api/4_1/rs/findById/party"
TIMEOUT = 10.0  # секунд на ответ DaData

# Кэш поставщика считается свежим столько дней, потом освежаем из DaData.
SUPPLIER_CACHE_DAYS = 7


def validate_inn(inn: str) -> bool:
    """Проверяет контрольную цифру ИНН (10 цифр — юрлицо, 12 — ИП/физлицо).

    Отсеивает заведомо мусорные ИНН до платного запроса к DaData.
    Длину и состав (только цифры) проверяет бот, здесь — только математика.
    """
    if len(inn) == 10:
        weights = (2, 4, 10, 3, 5, 9, 4, 6, 8)
        check = sum(int(d) * w for d, w in zip(inn[:9], weights)) % 11 % 10
        return check == int(inn[9])
    if len(inn) == 12:
        weights_1 = (7, 2, 4, 10, 3, 5, 9, 4, 6, 8)
        weights_2 = (3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8)
        check_1 = sum(int(d) * w for d, w in zip(inn[:10], weights_1)) % 11 % 10
        check_2 = sum(int(d) * w for d, w in zip(inn[:11], weights_2)) % 11 % 10
        return check_1 == int(inn[10]) and check_2 == int(inn[11])
    return False


def _ms_to_date(ms: int | None):
    """DaData отдаёт даты в миллисекундах с 01.01.1970 — переводим в обычную дату."""
    if not ms:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date()


async def find_company(inn: str) -> dict | None:
    """Находит организацию по ИНН. Возвращает dict или None.

    None означает: организации нет ни в кэше, ни в DaData, токен не задан
    или сервис недоступен без кэша. Во всех случаях в tech.integration_log
    пишется причина.
    """
    inn = inn.strip()

    # 1. Кэш: свежая запись (младше недели) — берём из базы, API не трогаем
    cached = await get_supplier_by_inn(inn)
    if cached is not None:
        age = datetime.now(MOSCOW) - moscow_time(cached["updated_at"])
        if age.days < SUPPLIER_CACHE_DAYS:
            return dict(cached)
    # Если запись в кэше устарела — идём в DaData за свежими данными,
    # но при сбое API вернём старую (лучше устаревшее, чем ничего).

    # 2. Запрос к DaData
    token = os.environ.get("DADATA_TOKEN")
    if not token:
        await log_integration("dadata", f"ИНН {inn}", "error", "DADATA_TOKEN не задан в .env")
        return dict(cached) if cached is not None else None

    headers = {
        "Authorization": f"Token {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    start = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            response = await client.post(API_URL, headers=headers, json={"query": inn})
        response.raise_for_status()
        suggestions = response.json().get("suggestions", [])
    except Exception as exc:
        duration_ms = int((time.monotonic() - start) * 1000)
        await log_integration("dadata", f"ИНН {inn}", "error", str(exc)[:300], duration_ms)
        return dict(cached) if cached is not None else None

    duration_ms = int((time.monotonic() - start) * 1000)

    # 3. Такой ИНН неизвестен DaData
    if not suggestions:
        await log_integration("dadata", f"ИНН {inn}", "error", "Компания не найдена", duration_ms)
        return dict(cached) if cached is not None else None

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

    # 5. Сохраняем в кэш (обновляем, если ИНН уже был) и журналируем успех
    company["id"] = await save_supplier(company)
    await log_integration("dadata", f"ИНН {inn}", "success", None, duration_ms)
    return company
