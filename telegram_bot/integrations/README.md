# Интеграции и работа с БД (integra-project)

Модули для бэкендера Telegram-бота. Две готовые функции — вся логика кэша,
записи в БД и журналирования спрятана внутри.

## Установка

1. Папку `integrations/` положить рядом с `bot.py` (внутри `telegram_bot/`).
2. Добавить в `requirements.txt`:
   ```
   asyncpg>=0.30
   httpx>=0.27
   ```
3. Заполнить `.env` по образцу из `.env.example` (реальный `.env` не коммитить!):
   - `DB_DSN` — строка подключения к PostgreSQL
   - `DADATA_TOKEN` — ключ с dadata.ru (нужен только для подтягивания названия организации)

## Использование в bot.py

```python
from integrations.dadata_client import find_company
from integrations.cbr_client import get_rub_rate
```

### 1. На шаге ввода ИНН (хендлер OfferForm.inn)

```python
company = await find_company(inn)
if company is None:
    await message.answer("Организация не найдена. Проверьте ИНН или введите название вручную.")
    return
await state.update_data(supplier_id=company["id"])          # id из raw.suppliers
await message.answer(f"Организация: {company['name']}")       # показать пользователю
# дальше как раньше: цена, валюта, срок, оплата
```

### 2. На шаге сохранения (хендлер OfferForm.payment)

```python
from decimal import Decimal

rate = await get_rub_rate(data["currency"])       # Decimal('1') для RUB
if rate is None:
    await message.answer("Не удалось получить курс валюты. Попробуйте позже.")
    return
price_rub = (Decimal(str(data["price"])) * rate).quantize(Decimal("0.01"))
# далее: найти user_id по telegram_id, вставить строку в app.offers
# (SQL-примеры — в документе «Структура хранения данных»)
```

## Что делают функции под капотом

| Функция | Кэш в БД | Внешний вызов | Журнал (tech.integration_log) |
| --- | --- | --- | --- |
| `find_company(inn)` | сначала ищет в `raw.suppliers`; если нашла — API не трогает | `findById/party` DaData | пишет всегда (success/error + причина) |
| `get_rub_rate(ccy)` | курс младше 14 дней берёт из `raw.currency_rates` без вызова ЦБ | `XML_daily.asp` ЦБ РФ | пишет всегда |

Ограничения: если DaData/ЦБ недоступны — функции возвращают кэш или None,
бот не падает, причина видна в журнале.

## Проверка журнала (SQL)

```sql
SELECT * FROM tech.integration_log ORDER BY created_at DESC LIMIT 20;
```
