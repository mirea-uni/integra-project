-- Начальная схема integra-project (актуализирована под миграцию 002).
-- Для существующей базы применять по порядку: 001_initial.sql, затем 002_per_user_number.sql.
--
-- Время хранится в UTC (timestamptz), но пул соединений бота (integrations/db.py)
-- открывается с зоной Europe/Moscow — бот пишет и читает время сразу по Москве.

BEGIN;

CREATE SCHEMA raw;
CREATE SCHEMA app;
CREATE SCHEMA tech;

CREATE TABLE app.users (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    telegram_id bigint NOT NULL UNIQUE,
    username text,
    first_name text,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE raw.suppliers (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    inn text NOT NULL UNIQUE,
    name text NOT NULL,
    ogrn text,
    kpp text,
    opf text,
    okved text,
    status text,
    reg_date date,
    region text,
    director text,
    address text,
    -- дата последнего обновления из DaData (кэш освежается старше 7 дней)
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE raw.currency_rates (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    currency text NOT NULL,
    rate numeric NOT NULL,
    rate_date date NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (currency, rate_date)
);

CREATE TABLE app.offers (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES app.users,
    supplier_id bigint NOT NULL REFERENCES raw.suppliers,
    rate_id bigint REFERENCES raw.currency_rates,
    price numeric NOT NULL,
    currency text NOT NULL,
    price_rub numeric NOT NULL,
    delivery text NOT NULL,
    payment text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    -- номер предложения в списке пользователя (у каждого своя нумерация 1, 2, 3...)
    number integer NOT NULL,
    -- мягкое удаление: true = скрыто из списков, запись в базе остаётся
    is_deleted boolean NOT NULL DEFAULT FALSE,
    updated_at timestamptz NOT NULL DEFAULT now(),
    -- у одного пользователя не бывает двух КП с одинаковым номером
    UNIQUE (user_id, number),
    -- страховка на уровне базы: цена должна быть больше нуля
    CHECK (price > 0)
);

CREATE INDEX offers_user_created_idx ON app.offers (user_id, created_at DESC);
CREATE INDEX idx_offers_user ON app.offers (user_id);
CREATE INDEX idx_currency_rates_date ON raw.currency_rates (rate_date);

CREATE TABLE tech.integration_log (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    service text NOT NULL,
    request_summary text NOT NULL,
    status text NOT NULL,
    error_message text,
    -- замер времени ответа внешнего сервиса, миллисекунды
    duration_ms integer,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX idx_integration_log_created ON tech.integration_log (created_at);

COMMIT;
