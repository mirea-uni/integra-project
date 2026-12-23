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
| «📋 Мои предложения» | Все активные КП пользователя, начиная с последнего |
| «🔍 Поиск КП» | Поиск среди активных КП по полному ИНН или части названия без учёта регистра |
| «🏢 Карточка поставщика» | Сохранённые данные DaData по номеру активного КП с датой обновления по Москве |
| «♻️ Корзина» | Просмотр удалённых КП и восстановление по исходному номеру |
| «🗑 Удалить КП» | `delete_offer()` — мягкое удаление: флаг `is_deleted`, запись в базе остаётся |
| Вызовы DaData, ЦБ и Polza.ai | Запись результата и времени выполнения в миллисекундах в `tech.integration_log` |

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
| `get_rub_rate(_info)(ccy)` | Для иностранной валюты подходит курс на запрошенную дату (по умолчанию сегодня по Москве) | `XML_daily.asp` ЦБ РФ | Пишет при запросе к ЦБ |

Если запрос к ЦБ завершился ошибкой, бот использует последний доступный курс
за предыдущие 14 дней и сообщает его дату. Если такого курса нет, пользователь
может повторить ввод условий оплаты позже.

Запись поставщика в кэше старше 7 дней освежается при следующем запросе
этого ИНН; если DaData недоступна — возвращается старая запись, бот не падает,
причина видна в журнале.

## Проверка журнала (SQL)

```sql
SELECT * FROM tech.integration_log ORDER BY created_at DESC LIMIT 20;
```
