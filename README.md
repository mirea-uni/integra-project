# integra-project

Telegram-бот для сравнения коммерческих предложений. Он сохраняет предложения
в PostgreSQL, пересчитывает цены в рубли и экспортирует данные в Excel.

## Локальный запуск

В активированном виртуальном окружении выполните команды из корня проекта.
Для первоначальной установки нужна пустая база PostgreSQL, в которой ваш
пользователь может создавать схемы. Замените `integra` именем этой базы.

```powershell
python -m pip install -r telegram_bot/requirements.txt
psql -d integra -v ON_ERROR_STOP=1 -f telegram_bot/sql/001_initial.sql
Copy-Item telegram_bot/.env.example telegram_bot/.env
```

В `telegram_bot/.env` укажите `DB_DSN` для этой же базы, `BOT_TOKEN`
для Telegram и `DADATA_TOKEN` для поиска поставщиков. Для функций ИИ
также потребуется `OLLAMA_TOKEN`.

```powershell
python telegram_bot/bot.py
```

Тесты запускаются командой `python -m unittest discover -s telegram_bot`.
