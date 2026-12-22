-- 002: нумерация КП по пользователю, мягкое удаление, индексы,
--      московский часовой пояс, замер времени интеграций, освежение кэша DaData
-- Применять после 001_initial.sql. Код бота из этого же коммита требует эту миграцию.

BEGIN;

-- 1. Часовой пояс. Сервер хранил время в UTC (Etc/UTC), колонки без часового пояса.
--    Переводим накопленные записи на московское время (+3 часа).
--    Дальше время пишется сразу по МСК: пул соединений в db.py открывается
--    с параметром timezone=Europe/Moscow.
UPDATE app.users            SET created_at = created_at + interval '3 hours';
UPDATE app.offers           SET created_at = created_at + interval '3 hours';
UPDATE raw.suppliers        SET created_at = created_at + interval '3 hours';
UPDATE raw.currency_rates   SET created_at = created_at + interval '3 hours';
UPDATE tech.integration_log SET created_at = created_at + interval '3 hours';

-- 2. Номер предложения в списке пользователя (раньше показывался глобальный id)
ALTER TABLE app.offers ADD COLUMN number integer;

WITH numbered AS (
    SELECT id, row_number() OVER (PARTITION BY user_id ORDER BY id) AS n
    FROM app.offers
)
UPDATE app.offers o SET number = n FROM numbered WHERE o.id = numbered.id;

ALTER TABLE app.offers ALTER COLUMN number SET NOT NULL;
ALTER TABLE app.offers ADD CONSTRAINT offers_user_number_unique UNIQUE (user_id, number);
COMMENT ON COLUMN app.offers.number IS 'Номер предложения в списке пользователя (уникален в рамках одного пользователя)';

-- 3. Мягкое удаление: из базы не удаляем, скрываем из списков флагом
ALTER TABLE app.offers ADD COLUMN is_deleted boolean NOT NULL DEFAULT false;
COMMENT ON COLUMN app.offers.is_deleted IS 'Флаг мягкого удаления: true = скрыто из списков и статистики, запись в БД остаётся';

-- 4. Дата последнего изменения предложения
ALTER TABLE app.offers ADD COLUMN updated_at timestamp NOT NULL DEFAULT now();
COMMENT ON COLUMN app.offers.updated_at IS 'Дата последнего изменения записи';

-- 5. Страховка на уровне базы: цена должна быть больше нуля
ALTER TABLE app.offers ADD CONSTRAINT offers_price_positive CHECK (price > 0);

-- 6. Индексы для быстрых запросов
CREATE INDEX idx_offers_user            ON app.offers (user_id);
CREATE INDEX idx_integration_log_created ON tech.integration_log (created_at);
CREATE INDEX idx_currency_rates_date    ON raw.currency_rates (rate_date);

-- 7. Дата обновления поставщика: кэш DaData освежается, если записи старше недели
ALTER TABLE raw.suppliers ADD COLUMN updated_at timestamp NOT NULL DEFAULT now();
COMMENT ON COLUMN raw.suppliers.updated_at IS 'Дата последнего обновления данных из DaData (кэш освежается старше 7 дней)';

-- 8. Замер времени ответа внешних сервисов
ALTER TABLE tech.integration_log ADD COLUMN duration_ms integer;
COMMENT ON COLUMN tech.integration_log.duration_ms IS 'Время ответа внешнего сервиса, миллисекунды';

COMMIT;
