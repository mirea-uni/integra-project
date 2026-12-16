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
    address text
);

CREATE TABLE raw.currency_rates (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    currency text NOT NULL,
    rate numeric NOT NULL,
    rate_date date NOT NULL,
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
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX offers_user_created_idx ON app.offers (user_id, created_at DESC);

CREATE TABLE tech.integration_log (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    service text NOT NULL,
    request_summary text NOT NULL,
    status text NOT NULL,
    error_message text,
    created_at timestamptz NOT NULL DEFAULT now()
);

COMMIT;
