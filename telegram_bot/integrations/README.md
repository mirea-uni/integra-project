# Интеграции и работа с БД (integra-project)

Готовые модули для Telegram-бота. Кэш, запись в БД и журналирование
спрятаны внутри — напрямую к DaData и ЦБ обращаться не нужно.

## Установка

1. Папка `integrations/` лежит рядом с `bot.py` (уже в репозитории).
2. Зависимости в `requirements.txt`: `asyncpg`, `httpx` (уже добавлены).
3. Заполнить `.env` по образцу из `.env.example` (реальный `.env` не коммитить!):
   - `DB_DSN` — строка подключения к PostgreSQL (реальные реквизиты — у админа проекта, лично)
   - `DADATA_TOKEN` — ключ с dadata.ru (у каждого разработчика может быть свой)

## Что уже подключено в bot.py

| Сценарий | Что происходит |
| --- | --- |
| `/start` | `ensure_user()` — создаёт пользователя в `app.users` (не дублирует) |
| Ввод ИНН | `find_company(inn)` — показывает название организации из кэша/DaData |
| Ввод предложения | `get_rub_rate_info()` — курс ЦБ + сохранение предложения в `app.offers` с пересчётом в рубли |
| «📋 Мои предложения» | `get_user_offers()` — список из БД с названиями организаций |
| Каждый вызов DaData/ЦБ | запись в `tech.integration_log` |

## Функции модулей (если понадобятся ещё где-то)

```python
from integrations.dadata_client import find_company          # dict | None
from integrations.cbr_client import get_rub_rate             # Decimal | None (только курс)
from integrations.cbr_client import get_rub_rate_info        # {"rate": Decimal, "rate_id": int|None}
from integrations.db import ensure_user                      # -> user_id (int)
from integrations.db import save_offer                       # -> offer_id (int)
from integrations.db import get_user_offers                  # -> список предложений пользователя
```

## Логика кэша

| Функция | Кэш в БД | Внешний вызов | Журнал |
| --- | --- | --- | --- |
| `find_company(inn)` | сначала `raw.suppliers`; если нашла — API не трогает | `findById/party` DaData | пишет всегда (success/error + причина) |
| `get_rub_rate(_info)(ccy)` | курс младше 14 дней из `raw.currency_rates` без вызова ЦБ | `XML_daily.asp` ЦБ РФ | пишет всегда |

Если DaData/ЦБ недоступны — функции возвращают кэш или None, бот не падает,
причина видна в журнале.

## Проверка журнала (SQL)

```sql
SELECT * FROM tech.integration_log ORDER BY created_at DESC LIMIT 20;
```
