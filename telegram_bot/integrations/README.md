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
| Ввод ИНН | `validate_inn()` — контрольная цифра ИНН до платного запроса, затем `find_company(inn)` — название организации из кэша/DaData |
| Ввод предложения | `get_rub_rate_info()` — курс ЦБ + сохранение предложения в `app.offers` с пересчётом в рубли и номером пользователя |
| «📋 Мои предложения» | `get_user_offers()` — список из БД (не удалённые, до 50) с названиями организаций |
| «🗑 Удалить КП» | `delete_offer()` — мягкое удаление: флаг `is_deleted`, запись в базе остаётся |
| Каждый вызов DaData/ЦБ | запись в `tech.integration_log` (со временем ответа `duration_ms`) |

## Нумерация предложений

У каждого пользователя своя нумерация: 1, 2, 3... Поле `number` в `app.offers`
(глобальный `id` — внутренний ключ, пользователю не показывается).
`save_offer()` возвращает `{"id", "number"}`.

## Функции модулей (если понадобятся ещё где-то)

```python
from integrations.dadata_client import find_company          # dict | None
from integrations.dadata_client import validate_inn          # bool — контрольная цифра
from integrations.cbr_client import get_rub_rate             # Decimal | None (только курс)
from integrations.cbr_client import get_rub_rate_info        # {"rate": Decimal, "rate_id": int|None}
from integrations.db import ensure_user                      # -> user_id (int)
from integrations.db import save_offer                       # -> {"id", "number"} | None
from integrations.db import get_user_offers                  # -> список предложений пользователя
from integrations.db import get_offer_by_number              # -> одно КП по номеру | None
from integrations.db import delete_offer                     # -> True/False (мягкое удаление)
```

## Логика кэша

| Функция | Кэш в БД | Внешний вызов | Журнал |
| --- | --- | --- | --- |
| `find_company(inn)` | сначала `raw.suppliers`; запись младше 7 дней — API не трогает | `findById/party` DaData | пишет всегда (success/error + причина + время) |
| `get_rub_rate(_info)(ccy)` | курс младше 14 дней из `raw.currency_rates` без вызова ЦБ | `XML_daily.asp` ЦБ РФ | пишет всегда |

Запись поставщика в кэше старше 7 дней освежается при следующем запросе
этого ИНН; если DaData недоступна — возвращается старая запись, бот не падает,
причина видна в журнале.

## Проверка журнала (SQL)

```sql
SELECT * FROM tech.integration_log ORDER BY created_at DESC LIMIT 20;
```
