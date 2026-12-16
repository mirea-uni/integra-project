"""Подключение к PostgreSQL и базовые операции с данными.

Строка подключения берётся из переменной окружения DB_DSN (файл .env).
Таблицы лежат в схемах raw, app, tech — см. документ «Структура хранения данных».
"""
import os
from datetime import date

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
    """Пишет одну запись в tech.integration_log о каждом обращении к внешнему сервису.

    Подходит для DaData, ЦБ РФ и ИИ (service: 'dadata', 'cbr', 'ollama').
    """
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
# Пользователи (схема app)
# ---------------------------------------------------------------------------

async def ensure_user(
    telegram_id: int,
    username: str | None,
    first_name: str | None,
) -> int:
    """Создаёт пользователя, если его ещё нет, и возвращает его id.

    Если пользователь уже есть — обновляет ник и имя (люди их меняют),
    дата первого запуска (created_at) сохраняется.
    Вызывать на команде /start.
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO app.users (telegram_id, username, first_name)
            VALUES ($1, $2, $3)
            ON CONFLICT (telegram_id) DO UPDATE
                SET username = EXCLUDED.username,
                    first_name = EXCLUDED.first_name
            """,
            telegram_id, username, first_name,
        )
        row = await conn.fetchrow(
            "SELECT id FROM app.users WHERE telegram_id = $1", telegram_id,
        )
        return row["id"]


# ---------------------------------------------------------------------------
# Предложения (схема app) — ядро проекта
# ---------------------------------------------------------------------------

async def save_offer(
    user_id: int,
    supplier_id: int,
    rate_id: int | None,
    price,
    currency: str,
    price_rub,
    delivery: str,
    payment: str,
) -> int:
    """Сохраняет коммерческое предложение в app.offers. Возвращает id записи.

    rate_id = None, только если валюта RUB (пересчёт не нужен).
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO app.offers
                (user_id, supplier_id, rate_id, price, currency, price_rub, delivery, payment)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
            RETURNING id
            """,
            user_id, supplier_id, rate_id, price, currency, price_rub,
            delivery, payment,
        )
        return row["id"]


async def get_user_offers(telegram_id: int) -> list[asyncpg.Record]:
    """Возвращает все предложения пользователя (свежие первыми) для «📋 Мои предложения».

    В каждой записи, помимо полей предложения, есть профиль поставщика из DaData:
    supplier_status (ACTIVE/LIQUIDATED/...), supplier_opf, supplier_okved,
    supplier_reg_date, supplier_region, supplier_director.
    Их можно передавать в ИИ для оценки надёжности поставщика.
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(
            """
            SELECT o.id, o.price, o.currency, o.price_rub,
                   o.delivery, o.payment, o.created_at,
                   s.name  AS supplier_name,
                   s.status      AS supplier_status,
                   s.opf         AS supplier_opf,
                   s.okved       AS supplier_okved,
                   s.reg_date    AS supplier_reg_date,
                   s.region      AS supplier_region,
                   s.director    AS supplier_director
            FROM app.offers o
            JOIN app.users u     ON u.id = o.user_id
            JOIN raw.suppliers s ON s.id = o.supplier_id
            WHERE u.telegram_id = $1
            ORDER BY o.created_at DESC
            """,
            telegram_id,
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

async def get_latest_rate(currency: str, on_date: date | None = None) -> asyncpg.Record | None:
    """Возвращает последний известный курс не позднее указанной даты."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchrow(
            """
            SELECT * FROM raw.currency_rates
            WHERE currency = $1 AND ($2::date IS NULL OR rate_date <= $2)
            ORDER BY rate_date DESC
            LIMIT 1
            """,
            currency, on_date,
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
