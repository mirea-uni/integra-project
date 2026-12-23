-- Обновление старой базы. На актуальной схеме 001 повторный запуск безопасен.
BEGIN;

DO $$
DECLARE
    legacy_column record;
BEGIN
    -- До первоначальной 002 значения timestamp без зоны записывались в UTC.
    -- Уже перенесённые в МСК записи и timestamptz повторно не сдвигаем.
    IF NOT EXISTS (
        SELECT FROM information_schema.columns
        WHERE table_schema = 'app' AND table_name = 'offers' AND column_name = 'number'
    ) THEN
        FOR legacy_column IN
            SELECT table_schema, table_name FROM information_schema.columns
            WHERE column_name = 'created_at' AND data_type = 'timestamp without time zone'
              AND (table_schema, table_name) IN (
                  ('app', 'users'), ('app', 'offers'), ('raw', 'suppliers'),
                  ('raw', 'currency_rates'), ('tech', 'integration_log')
              )
        LOOP
            EXECUTE format(
                'ALTER TABLE %I.%I ALTER COLUMN created_at TYPE timestamptz
                 USING created_at AT TIME ZONE ''UTC''',
                legacy_column.table_schema, legacy_column.table_name
            );
        END LOOP;

        ALTER TABLE app.offers ADD COLUMN number integer;
        WITH numbered AS (
            SELECT id, row_number() OVER (PARTITION BY user_id ORDER BY id) AS n
            FROM app.offers
        )
        UPDATE app.offers o SET number = n FROM numbered WHERE o.id = numbered.id;
        ALTER TABLE app.offers ALTER COLUMN number SET NOT NULL;
        ALTER TABLE app.offers ADD CONSTRAINT offers_user_number_unique UNIQUE (user_id, number);
        ALTER TABLE app.offers ADD CONSTRAINT offers_price_positive CHECK (price > 0);
    END IF;
END $$;

ALTER TABLE app.offers ADD COLUMN IF NOT EXISTS is_deleted boolean NOT NULL DEFAULT false;
ALTER TABLE app.offers ADD COLUMN IF NOT EXISTS updated_at timestamptz NOT NULL DEFAULT now();
ALTER TABLE raw.suppliers ADD COLUMN IF NOT EXISTS updated_at timestamptz NOT NULL DEFAULT now();
ALTER TABLE tech.integration_log ADD COLUMN IF NOT EXISTS duration_ms integer;

CREATE INDEX IF NOT EXISTS idx_offers_user ON app.offers (user_id);
CREATE INDEX IF NOT EXISTS idx_integration_log_created ON tech.integration_log (created_at);
CREATE INDEX IF NOT EXISTS idx_currency_rates_date ON raw.currency_rates (rate_date);

COMMIT;
