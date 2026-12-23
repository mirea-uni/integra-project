"""Подключение к PostgreSQL и базовые операции с данными.

Строка подключения берётся из переменной окружения DB_DSN (файл .env).
Таблицы лежат в схемах raw, app, tech — см. документ «Структура хранения данных».

Для timestamp без часового пояса используем московское время.
Значения timestamptz asyncpg возвращает в UTC.
"""
import os
from datetime import date

import asyncpg
from asyncpg.exceptions import CheckViolationError, UniqueViolationError

_pool: asyncpg.Pool | None = None


async def get_pool() -> asyncpg.Pool:
    """Создаёт пул соединений при первом вызове и переиспользует его дальше.

    Пул — это набор заранее открытых соединений, чтобы не тратить время
    на подключение при каждом запросе.
    """
    global _pool
    if _pool is None:
        _pool = await asyncpg.create_pool(
            dsn=os.environ["DB_DSN"],
            min_size=1,
            max_size=5,
            server_settings={"timezone": "Europe/Moscow"},
        )
    return _pool


# ---------------------------------------------------------------------------
# Журнал интеграций (схема tech)
# ---------------------------------------------------------------------------

async def log_integration(
    service: str,
    request_summary: str,
    status: str,
    error_message: str | None = None,
    duration_ms: int | None = None,
) -> None:
    """Пишет одну запись в tech.integration_log о каждом обращении к внешнему сервису.

    Подходит для DaData, ЦБ РФ и ИИ (service: 'dadata', 'cbr', 'polza').
    duration_ms — необязательный замер времени ответа сервиса.
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO tech.integration_log (service, request_summary, status, error_message, duration_ms)
            VALUES ($1, $2, $3, $4, $5)
            """,
            service, request_summary, status, error_message, duration_ms,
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


async def active_purchase(telegram_id: int) -> str | None:
    pool = await get_pool()
    return await pool.fetchval(
        "SELECT active_purchase FROM app.users WHERE telegram_id = $1", telegram_id,
    )


async def list_purchases(telegram_id: int) -> list[asyncpg.Record]:
    """Раздел без закупки и все закупки пользователя, включая пустые."""
    pool = await get_pool()
    return await pool.fetch(
        """
        SELECT p.name, p.name IS NOT DISTINCT FROM u.active_purchase AS selected,
               count(o.id) AS offer_count
        FROM app.users u
        CROSS JOIN LATERAL (
            SELECT NULL::text AS name
            UNION ALL
            SELECT name FROM app.purchases WHERE user_id = u.id
        ) p
        LEFT JOIN app.offers o ON o.user_id = u.id AND NOT o.is_deleted
            AND o.purchase_name IS NOT DISTINCT FROM p.name
        WHERE u.telegram_id = $1
        GROUP BY p.name, u.active_purchase
        ORDER BY p.name NULLS FIRST
        """,
        telegram_id,
    )


async def create_purchase(telegram_id: int, name: str) -> bool:
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        owner = await conn.fetchval(
            """INSERT INTO app.purchases (user_id, name)
               SELECT id, $2 FROM app.users WHERE telegram_id = $1
               ON CONFLICT DO NOTHING RETURNING user_id""",
            telegram_id, name,
        )
        if owner is None:
            return False
        await conn.execute("UPDATE app.users SET active_purchase = $2 WHERE id = $1", owner, name)
        return True


async def select_purchase(telegram_id: int, name: str | None) -> bool:
    pool = await get_pool()
    return await pool.fetchval(
        """
        UPDATE app.users u SET active_purchase = $2
        WHERE u.telegram_id = $1 AND ($2::text IS NULL OR EXISTS (
            SELECT FROM app.purchases WHERE user_id = u.id AND name = $2
        ))
        RETURNING TRUE
        """,
        telegram_id, name,
    ) is True


# Предложения

async def save_offer(
    user_id: int,
    supplier_id: int,
    rate_id: int | None,
    price,
    currency: str,
    price_rub,
    delivery: str,
    payment: str,
    purchase_name: str | None = None,
) -> dict | None:
    """Сохраняет коммерческое предложение. Возвращает {"id", "number"} или None.

    number — номер предложения в списке пользователя (1, 2, 3...), у каждого
    пользователя нумерация своя. Возвращается None, только если база отклонила
    запись (защита CHECK: цена должна быть больше нуля) — это баг в коде выше,
    пользователю показывается нейтральное сообщение.
    rate_id = None, только если валюта RUB (пересчёт не нужен).
    """
    pool = await get_pool()
    for attempt in range(2):
        async with pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    "SELECT COALESCE(MAX(number), 0) + 1 AS next_number "
                    "FROM app.offers WHERE user_id = $1",
                    user_id,
                )
                try:
                    saved = await conn.fetchrow(
                        """
                        INSERT INTO app.offers
                            (user_id, supplier_id, rate_id, price, currency,
                             price_rub, delivery, payment, number, purchase_name)
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                        RETURNING id, number
                        """,
                        user_id, supplier_id, rate_id, price, currency,
                        price_rub, delivery, payment, row["next_number"], purchase_name,
                    )
                except UniqueViolationError:
                    # Два одновременных сохранения от одного пользователя —
                    # крайне редко; повторяем один раз, пересчитав номер.
                    if attempt == 0:
                        continue
                    raise
                except CheckViolationError:
                    return None
                return dict(saved)


async def get_user_offers(
    telegram_id: int, *, deleted: bool = False, number: int | None = None,
) -> list[asyncpg.Record]:
    """КП выбранной закупки пользователя, отдельно для списка и корзины."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(
            """
            SELECT o.id, o.number, o.price, o.currency, o.price_rub,
                   o.delivery, o.payment, o.created_at, o.rate_id, o.purchase_name,
                   o.xmin::text AS version,
                   s.name        AS supplier_name,
                   s.inn         AS supplier_inn,
                   s.updated_at  AS supplier_updated_at,
                   s.status      AS supplier_status,
                   s.opf         AS supplier_opf,
                   s.okved       AS supplier_okved,
                   s.reg_date    AS supplier_reg_date,
                   s.region      AS supplier_region,
                   s.director    AS supplier_director
            FROM app.offers o
            JOIN app.users u     ON u.id = o.user_id
            JOIN raw.suppliers s ON s.id = o.supplier_id
            WHERE u.telegram_id = $1 AND o.is_deleted = $2
              AND o.purchase_name IS NOT DISTINCT FROM u.active_purchase
              AND ($3::integer IS NULL OR o.number = $3)
            ORDER BY o.number DESC
            """,
            telegram_id, deleted, number,
        )


async def get_offer_by_number(telegram_id: int, number: int) -> asyncpg.Record | None:
    """Возвращает одно предложение пользователя по его номеру или None.

    Учитываются только не удалённые предложения.
    """
    offers = await get_user_offers(telegram_id, number=number)
    return offers[0] if offers else None


async def update_offer(telegram_id: int, offer: dict) -> bool:
    """Сохраняет подтверждённый снимок, если КП с момента открытия не менялось."""
    pool = await get_pool()
    changed = await pool.fetchval(
        """
        UPDATE app.offers o
        SET price = $4, currency = $5, price_rub = $6, rate_id = $7,
            delivery = $8, payment = $9, purchase_name = $10, updated_at = now()
        FROM app.users u
        WHERE u.id = o.user_id AND u.telegram_id = $1 AND o.number = $2
          AND o.xmin::text = $3 AND NOT o.is_deleted
          AND o.purchase_name IS NOT DISTINCT FROM u.active_purchase
          AND ($10::text IS NULL OR EXISTS (
              SELECT FROM app.purchases WHERE user_id = u.id AND name = $10
          ))
        RETURNING o.id
        """,
        telegram_id, offer["number"], offer["version"], offer["price"], offer["currency"],
        offer["price_rub"], offer["rate_id"], offer["delivery"], offer["payment"],
        offer["purchase_name"],
    )
    return changed is not None


async def delete_offer(telegram_id: int, number: int) -> bool:
    """Мягкое удаление: ставит флаг is_deleted, из базы не удаляет.

    Возвращает True, если предложение с таким номером нашлось.
    """
    return await _set_deleted(telegram_id, number, True)


async def restore_offer(telegram_id: int, number: int) -> bool:
    """Восстанавливает КП из корзины владельца с прежним номером."""
    return await _set_deleted(telegram_id, number, False)


async def _set_deleted(telegram_id: int, number: int, deleted: bool) -> bool:
    pool = await get_pool()
    async with pool.acquire() as conn:
        changed_id = await conn.fetchval(
            """
            UPDATE app.offers o
            SET is_deleted = $3, updated_at = now()
            FROM app.users u
            WHERE o.user_id = u.id
              AND u.telegram_id = $1
              AND o.number = $2
              AND o.purchase_name IS NOT DISTINCT FROM u.active_purchase
              AND o.is_deleted <> $3
            RETURNING o.id
            """,
            telegram_id, number, deleted,
        )
        return changed_id is not None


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
    """Сохраняет поставщика в кэш. Если ИНН уже есть — обновляет данные.

    Возвращает id строки (существующей или новой).
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO raw.suppliers
                (inn, name, ogrn, kpp, opf, okved, status, reg_date, region, director, address)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
            ON CONFLICT (inn) DO UPDATE
                SET name = EXCLUDED.name,
                    ogrn = EXCLUDED.ogrn,
                    kpp = EXCLUDED.kpp,
                    opf = EXCLUDED.opf,
                    okved = EXCLUDED.okved,
                    status = EXCLUDED.status,
                    reg_date = EXCLUDED.reg_date,
                    region = EXCLUDED.region,
                    director = EXCLUDED.director,
                    address = EXCLUDED.address,
                    updated_at = now()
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
