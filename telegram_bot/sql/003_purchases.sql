BEGIN;

CREATE TABLE IF NOT EXISTS app.purchases (
    user_id bigint NOT NULL REFERENCES app.users(id),
    name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 60),
    PRIMARY KEY (user_id, name)
);

-- NULL обозначает раздел «Без закупки», в том числе для уже сохранённых КП.
ALTER TABLE app.users ADD COLUMN IF NOT EXISTS active_purchase text;
ALTER TABLE app.offers ADD COLUMN IF NOT EXISTS purchase_name text;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid = 'app.users'::regclass
                   AND conname = 'active_purchase_owner') THEN
        ALTER TABLE app.users ADD CONSTRAINT active_purchase_owner
            FOREIGN KEY (id, active_purchase) REFERENCES app.purchases(user_id, name);
    END IF;
    IF NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid = 'app.offers'::regclass
                   AND conname = 'offer_purchase_owner') THEN
        ALTER TABLE app.offers ADD CONSTRAINT offer_purchase_owner
            FOREIGN KEY (user_id, purchase_name) REFERENCES app.purchases(user_id, name);
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS offers_by_purchase ON app.offers (user_id, purchase_name, number);

COMMIT;
