"""Подключение к PostgreSQL и базовые операции с данными.

Строка подключения берётся из переменной окружения DB_DSN (файл .env).
Таблицы лежат в схемах raw, app, tech — см. документ «Структура хранения данных».
"""
import os

import asyncpg

_pool: asyncpg.Pool | None = None


async def get_pool() -> asyncpg.Pool:
    """Создаёт пул соединений при первом вызове и переиспользует его дальше.

    Пул — это набор заранее открытых соединений, чтобы не тратить время
    на подключение при каждом запросе.
    """
    global _pool
    if _pool is None:
        _pool = await asyncpg.create_pool(dsn=os.environ["DB_DSN"], min_size=1, max_size=5)
    return _pool


# ---------------------------------------------------------------------------
# Журнал интеграций (схема tech)
# ---------------------------------------------------------------------------

async def log_integration(
    service: str,
    request_summary: str,
    status: str,
    error_message: str | None = None,
) -> None:
    """Пишет одну запись в tech.integration_log о каждом обращении к внешнему сервису."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO tech.integration_log (service, request_summary, status, error_message)
            VALUES ($1, $2, $3, $4)
            """,
            service, request_summary, status, error_message,
        )


# ---------------------------------------------------------------------------
# Поставщики (схема raw) — кэш DaData
# ---------------------------------------------------------------------------

async def get_supplier_by_inn(inn: str) -> asyncpg.Record | None:
    """Возвращает поставщика из кэша или None, если такого ИНН ещё не было."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchrow(
            "SELECT * FROM raw.suppliers WHERE inn = $1", inn,
        )


async def save_supplier(s: dict) -> int:
    """Сохраняет поставщика в кэш. Если ИНН уже есть — не дублирует.

    Возвращает id строки (существующей или новой).
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO raw.suppliers
                (inn, name, ogrn, kpp, opf, okved, status, reg_date, region, director, address)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
            ON CONFLICT (inn) DO NOTHING
            """,
            s["inn"], s["name"], s["ogrn"], s["kpp"], s["opf"], s["okved"],
            s["status"], s["reg_date"], s["region"], s["director"], s["address"],
        )
        row = await conn.fetchrow(
            "SELECT id FROM raw.suppliers WHERE inn = $1", s["inn"],
        )
        return row["id"]


# ---------------------------------------------------------------------------
# Курсы валют (схема raw) — кэш курсов ЦБ РФ
# ---------------------------------------------------------------------------

async def get_latest_rate(currency: str) -> asyncpg.Record | None:
    """Возвращает самый свежий известный курс для валюты (любой даты)."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchrow(
            """
            SELECT * FROM raw.currency_rates
            WHERE currency = $1
            ORDER BY rate_date DESC
            LIMIT 1
            """,
            currency,
        )


async def save_rate(currency: str, rate, rate_date) -> int:
    """Сохраняет курс за дату. Если такая пара (валюта, дата) уже есть — не дублирует.

    Возвращает id строки (существующей или новой).
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO raw.currency_rates (currency, rate, rate_date)
            VALUES ($1, $2, $3)
            ON CONFLICT (currency, rate_date) DO NOTHING
            """,
            currency, rate, rate_date,
        )
        row = await conn.fetchrow(
            """
            SELECT id FROM raw.currency_rates
            WHERE currency = $1 AND rate_date = $2
            """,
            currency, rate_date,
        )
        return row["id"]
