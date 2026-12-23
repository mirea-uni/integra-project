import asyncio
import os
import re
import logging
import traceback

from datetime import datetime, timezone
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError
from aiohttp import ClientError
from integrations.attachments import check_file, extract_text, DocumentError
from aiogram import BaseMiddleware
from aiogram.types import ErrorEvent
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import Message, ReplyKeyboardMarkup, KeyboardButton
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import SimpleEventIsolation
from dotenv import load_dotenv
from integrations.dadata_client import find_company, validate_inn
from integrations.cbr_client import get_rub_rate_info
from integrations.dates import moscow_time
from integrations.db import (
    active_purchase,
    create_purchase,
    delete_offer,
    ensure_user,
    get_offer_by_number,
    get_user_offers,
    list_purchases,
    restore_offer,
    save_offer,
    select_purchase,
    update_offer,
)
from integrations.polza import ask, AIError
from decimal import Decimal
from io import BytesIO
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from aiogram.types import BufferedInputFile
from matplotlib.figure import Figure
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.patches import FancyBboxPatch
from matplotlib.ticker import FuncFormatter

load_dotenv()
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s"
)
bot = Bot(token=os.environ["BOT_TOKEN"])
dp = Dispatcher(events_isolation=SimpleEventIsolation())
connection_lost_at = None
connection_restored_at = None
notified_chats = set()

AI_ACTIONS = {
    "✍️ Стиль": "style",
    "📝 Выжимка": "summary",
    "📖 Термины": "term",
    "📊 Сравнить КП": "compare",
}
UNGROUPED = "Без закупки"
EMPTY_SECTION = "В этом разделе пока нет КП. Выберите другой в «📁 Закупки» или добавьте предложение."
EDIT_FIELDS = {
    "💰 Цена": "price",
    "💱 Валюта": "currency",
    "🚚 Поставка": "delivery",
    "💳 Оплата": "payment",
    "📁 Закупка": "purchase_name",
}


def action_keyboard(*rows):
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=text) for text in row] for row in rows]
        + [[KeyboardButton(text="❌ Отмена")]],
        resize_keyboard=True,
    )

# Главное меню
main_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [
            KeyboardButton(text="➕ Добавить КП"),
            KeyboardButton(text="📎 Загрузить КП")
        ],
        [
            KeyboardButton(text="📋 Мои КП"),
            KeyboardButton(text="📊 Сравнить КП")
        ],
        [
            KeyboardButton(text="📁 Закупки"),
            KeyboardButton(text="✏️ Редактировать КП")
        ],
        [
            KeyboardButton(text="🔍 Поиск КП"),
            KeyboardButton(text="🏢 Карточка поставщика")
        ],
        [
            KeyboardButton(text="✍️ Стиль"),
            KeyboardButton(text="📝 Выжимка")
        ],
        [
            KeyboardButton(text="📖 Термины"),
            KeyboardButton(text="📈 Статистика")
        ],
        [
            KeyboardButton(text="📥 Excel"),
            KeyboardButton(text="📊 График")
        ],
        [
            KeyboardButton(text="🗑 Удалить КП"),
            KeyboardButton(text="♻️ Корзина")
        ]
    ],
    resize_keyboard=True
)
# Согласие на обработку файла
consent_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="✅ Согласен")],
        [KeyboardButton(text="❌ Отказаться")]
    ],
    resize_keyboard=True
)
# Кнопка отмены ввода
cancel_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="❌ Отмена")]
    ],
    resize_keyboard=True
)
# Подтверждение удаления предложения
delete_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="✅ Удалить")],
        [KeyboardButton(text="❌ Отмена")]
    ],
    resize_keyboard=True
)
# Выбор валюты
currency_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [
            KeyboardButton(text="RUB"),
            KeyboardButton(text="USD"),
            KeyboardButton(text="EUR")
        ],
        [KeyboardButton(text="❌ Отмена")]
    ],
    resize_keyboard=True
)


# Этапы добавления предложения
class OfferForm(StatesGroup):
    inn = State()
    price = State()
    currency = State()
    delivery = State()
    payment = State()

# Этапы загрузки коммерческого предложения
class UploadForm(StatesGroup):
    consent = State()
    document = State()
    value = State()
    edit = State()
    review = State()


# Этапы удаления предложения
class DeleteForm(StatesGroup):
    number = State()
    confirm = State()


class BrowseForm(StatesGroup):
    search = State()
    supplier = State()
    restore = State()


class PurchaseForm(StatesGroup):
    select = State()
    name = State()


class EditForm(StatesGroup):
    number = State()
    field = State()
    value = State()
    confirm = State()


class AIForm(StatesGroup):
    source = State()


@dp.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()

    # Регистрируем пользователя в базе (если ещё нет — создаст, если есть — обновит ник/имя)
    await ensure_user(
        telegram_id=message.from_user.id,
        username=message.from_user.username,
        first_name=message.from_user.first_name,
    )

    purchase = await active_purchase(message.from_user.id)
    await message.answer(
        "Здравствуйте!\n"
        "Добро пожаловать в бот сравнения "
        "коммерческих предложений.\n\n"
        f"Текущий раздел: {purchase or UNGROUPED}\n"
        "Выберите действие:",
        reply_markup=main_keyboard
    )

# Отмена ввода предложения
@dp.message(F.text == "❌ Отмена")
async def cancel_offer(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "Действие отменено.",
        reply_markup=main_keyboard
    )


@dp.message(F.text == "➕ Добавить КП")
async def add_offer(message: Message, state: FSMContext):
    await state.clear()
    purchase = await active_purchase(message.from_user.id)
    await state.update_data(purchase_name=purchase)
    await state.set_state(OfferForm.inn)
    await message.answer(
        f"Раздел: {purchase or UNGROUPED}\nВведите ИНН поставщика:",
        reply_markup=cancel_keyboard
    )

# Загрузка коммерческого предложения
@dp.message(F.text == "📎 Загрузить КП")
async def upload_offer(message: Message, state: FSMContext):
    await state.clear()
    await state.set_state(UploadForm.consent)

    await message.answer(
        "⚠️ Внимание!\n\n"
        "Коммерческое предложение может содержать персональные "
        "или конфиденциальные данные.\n\n"
        "При обработке файла его данные будут переданы "
        "сервису искусственного интеллекта.\n\n"
        "Вы можете отказаться от загрузки файла "
        "и ввести данные вручную.\n\n"
        "Вы согласны?",
        reply_markup=consent_keyboard
    )


# Отказ от загрузки
@dp.message(F.text == "❌ Отказаться")
async def reject_upload(message: Message, state: FSMContext):
    await state.clear()

    await message.answer(
        "Загрузка отменена. Вы можете ввести данные вручную.",
        reply_markup=main_keyboard
    )


# Согласие пользователя
@dp.message(UploadForm.consent, F.text == "✅ Согласен")
async def accept_upload(message: Message, state: FSMContext):
    await state.set_state(UploadForm.document)

    await message.answer(
        "Отправьте КП в PDF с текстом, DOCX или XLSX до 5 МБ. "
        "Бот передаст извлечённый текст в Polza.ai для анализа.",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="❌ Отказаться")]
            ],
            resize_keyboard=True
        )
    )

# Получение файла
@dp.message(UploadForm.document, F.document)
async def receive_document(message: Message, state: FSMContext):
    doc = message.document
    try:
        check_file(doc.file_name, doc.file_size)
        buffer = BytesIO()
        await message.bot.download(doc, destination=buffer, timeout=30)
        source = await asyncio.to_thread(extract_text, doc.file_name, buffer.getvalue())
    except DocumentError as exc:
        await message.answer(f"{exc} Отправьте другой файл или нажмите «❌ Отказаться».")
        return
    except (TelegramAPIError, ClientError, asyncio.TimeoutError):
        await message.answer("Не удалось скачать файл из Telegram. Отправьте его ещё раз.")
        return

    await state.clear()
    await message.answer("Анализирую условия КП…", reply_markup=main_keyboard)
    try:
        result = await ask("document", source)
    except AIError as exc:
        await message.answer(str(exc))
        return
    if not result["is_offer"]:
        await message.answer("ИИ не распознал коммерческое предложение. Проверьте документ.")
        return
    await message.answer(
        f"📄 Анализ исходного КП\nПоставщик: {result.get('supplier_name', 'не указан')}\n"
        f"Риски: {result.get('risks', 'нет оценки')}\nВывод: {result.get('conclusion', 'нет оценки')}"
    )
    draft = {key: result.get(key) for key in DRAFT_FIELDS.values()}
    if draft["price"]:
        draft["price"] = Decimal(draft["price"])
    currency = (draft["currency"] or "").upper()
    draft["currency"] = currency if currency in ("RUB", "USD", "EUR") else None
    draft["purchase_name"] = await active_purchase(message.from_user.id)
    await state.update_data(**draft)
    await review_upload(message, state)


DRAFT_FIELDS = {"🏢 ИНН": "inn", **{k: v for k, v in EDIT_FIELDS.items() if v != "purchase_name"}}
DRAFT_HINTS = {
    "inn": "Введите ИНН поставщика.",
    "price": "Введите итоговую стоимость.",
    "currency": "Выберите валюту.",
    "delivery": "Введите срок поставки.",
    "payment": "Введите условия оплаты.",
}


async def request_value(message, state, field, reason=""):
    await state.update_data(field=field)
    await state.set_state(UploadForm.value)
    await message.answer(
        reason + DRAFT_HINTS[field],
        reply_markup=currency_keyboard if field == "currency" else cancel_keyboard,
    )


async def review_upload(message, state):
    data = await state.get_data()
    inn = data.get("inn") or ""
    if not re.fullmatch(r"[0-9]{10}(?:[0-9]{2})?", inn) or not validate_inn(inn):
        return await request_value(message, state, "inn", "ИНН отсутствует или неверен. ")
    if not data.get("supplier_id"):
        company = await find_company(inn)
        if not company:
            return await request_value(message, state, "inn", "DaData не подтвердила поставщика. ")
        data = await state.update_data(supplier_id=company["id"], supplier_name=company["name"])
    for field in DRAFT_FIELDS.values():
        if not data.get(field):
            return await request_value(message, state, field, "Не удалось определить поле. ")
    conversion = await calculate_price(message, data["price"], data["currency"])
    if conversion is None:
        return await request_value(message, state, "currency")
    price_rub, _, note = conversion
    await state.update_data(conversion=conversion)
    await state.set_state(UploadForm.review)
    await message.answer(
        f"📄 Проверьте КП перед сохранением\nРаздел: {data['purchase_name'] or UNGROUPED}\n"
        f"Поставщик по DaData: {data['supplier_name']}\nИНН: {inn}\n"
        f"Цена: {data['price']:.2f} {data['currency']} ({price_rub:.2f} ₽){note}\n"
        f"Поставка: {data['delivery']}\nОплата: {data['payment']}",
        reply_markup=action_keyboard(["✅ Сохранить", "✏️ Исправить"]),
    )


@dp.message(UploadForm.review, F.text == "✅ Сохранить")
async def confirm_upload(message: Message, state: FSMContext):
    data = await state.get_data()
    await persist_offer(message, state, data, data["conversion"])


@dp.message(UploadForm.review, F.text == "✏️ Исправить")
async def edit_upload(message: Message, state: FSMContext):
    await state.set_state(UploadForm.edit)
    labels = list(DRAFT_FIELDS)
    await message.answer("Что исправить?", reply_markup=action_keyboard(labels[:1], labels[1:3], labels[3:]))


@dp.message(UploadForm.edit, F.text.in_(set(DRAFT_FIELDS)))
async def select_upload_field(message: Message, state: FSMContext):
    await request_value(message, state, DRAFT_FIELDS[message.text])


@dp.message(UploadForm.value, F.text)
async def update_upload(message: Message, state: FSMContext):
    field = (await state.get_data())["field"]
    value = message.text.strip()
    if field == "price":
        value = await read_price(message)
        if value is None:
            return
    elif field == "currency":
        value = value.upper()
        if value not in ("RUB", "USD", "EUR"):
            return await message.answer("Выберите RUB, USD или EUR.")
    elif field == "inn":
        await state.update_data(supplier_id=None, supplier_name=None)
    elif not value or len(value) > 600:
        return await message.answer("Введите от 1 до 600 символов.")
    await state.update_data(**{field: value})
    await review_upload(message, state)


@dp.message(UploadForm.review)
@dp.message(UploadForm.edit)
@dp.message(UploadForm.value)
async def check_upload_action(message: Message):
    await message.answer("Используйте кнопки для текущего шага или отмените действие.")


# Проверка согласия
@dp.message(UploadForm.consent)
async def check_consent(message: Message):
    await message.answer(
        "Пожалуйста, подтвердите согласие или откажитесь.",
        reply_markup=consent_keyboard
    )


# Проверка отправленного файла
@dp.message(UploadForm.document)
async def check_document(message: Message):
    await message.answer(
        "Пожалуйста, отправьте документ или отмените загрузку."
    )


# Файл без согласия
@dp.message(F.document)
async def document_without_consent(message: Message):
    await message.answer(
        "Для загрузки файла выберите «📎 Загрузить КП» "
        "и подтвердите согласие."
    )


@dp.message(OfferForm.inn, F.text)
async def get_inn(message: Message, state: FSMContext):
    inn = message.text.strip()

    if not inn.isascii() or not inn.isdigit() or len(inn) not in (10, 12):
        await message.answer("ИНН должен содержать 10 или 12 цифр.")
        return

    if not validate_inn(inn):
        await message.answer("ИНН недействителен — проверьте цифры.")
        return

    company = await find_company(inn)

    if company is None:
        await message.answer(
            "Организация не найдена или сервис недоступен. Попробуйте ещё раз."
        )
        return

    await state.update_data(
        inn=inn,
        supplier_id=company["id"],
        supplier_name=company["name"]
    )

    await message.answer(f"Организация: {company['name']}")
    await state.set_state(OfferForm.price)
    await message.answer("Введите стоимость предложения:")


PRICE_PATTERN = re.compile(
    r"(?:[0-9]{1,18}|[0-9]{1,3}(?:[ \u00a0\u202f][0-9]{3}){1,5})"
    r"(?:\.[0-9]{1,2})?"
)


async def read_price(message: Message) -> Decimal | None:
    text = message.text.strip().replace(",", ".")
    if text.startswith("."):
        text = "0" + text
    if not PRICE_PATTERN.fullmatch(text):
        await message.answer("Введите сумму, например 12 500,50. Допустимо до 18 цифр до запятой и двух после.")
        return None
    price = Decimal("".join(text.split()))
    if price <= 0:
        await message.answer("Стоимость должна быть больше нуля.")
        return None
    return price


@dp.message(OfferForm.price, F.text)
async def get_price(message: Message, state: FSMContext):
    price = await read_price(message)
    if price is None:
        return
    await state.update_data(price=price)
    await state.set_state(OfferForm.currency)
    await message.answer(
        "Выберите валюту:",
        reply_markup=currency_keyboard
    )


@dp.message(OfferForm.currency, F.text)
async def get_currency(message: Message, state: FSMContext):
    if message.text not in ["RUB", "USD", "EUR"]:
        await message.answer("Выберите RUB, USD или EUR.")
        return

    await state.update_data(currency=message.text)
    await state.set_state(OfferForm.delivery)
    await message.answer(
        "Введите срок поставки:",
        reply_markup=cancel_keyboard
    )


@dp.message(OfferForm.delivery, F.text)
async def get_delivery(message: Message, state: FSMContext):
    await state.update_data(delivery=message.text)
    await state.set_state(OfferForm.payment)
    await message.answer("Укажите условия оплаты:")


async def calculate_price(message: Message, price: Decimal, currency: str):
    rate_info = await get_rub_rate_info(currency)
    if rate_info is None:
        await message.answer("Не удалось получить курс валюты. Повторите ввод позже или отмените действие.")
        return None
    price_rub = (price * rate_info["rate"]).quantize(Decimal("0.01"))
    rate_note = ""
    if rate_info.get("rate_date"):
        rate_note = f"\nКурс ЦБ на {rate_info['rate_date']:%d.%m.%Y}: {rate_info['rate']} ₽."
        if rate_info.get("fallback"):
            rate_note += " Обновить курс не удалось. Использован курс из базы."
    return price_rub, rate_info["rate_id"], rate_note


@dp.message(OfferForm.payment, F.text)
async def get_payment(message: Message, state: FSMContext):
    await state.update_data(payment=message.text)
    data = await state.get_data()
    conversion = await calculate_price(message, data["price"], data["currency"])
    if conversion is None:
        return
    await persist_offer(message, state, data, conversion)


async def persist_offer(message, state, data, conversion):
    price_rub, rate_id, rate_note = conversion

    # Пользователь (на случай, если он не нажимал /start в этот раз)
    user_id = await ensure_user(
        telegram_id=message.from_user.id,
        username=message.from_user.username,
        first_name=message.from_user.first_name,
    )

    # Сохраняем предложение в app.offers
    result = await save_offer(
        user_id=user_id,
        supplier_id=data["supplier_id"],
        rate_id=rate_id,
        price=data["price"],
        currency=data["currency"],
        price_rub=price_rub,
        delivery=data["delivery"],
        payment=data["payment"],
        purchase_name=data.get("purchase_name"),
    )

    if result is None:
        await message.answer(
            "Не удалось сохранить предложение. Попробуйте позже."
        )
        return

    await state.clear()
    await message.answer(
        f"✅ Предложение №{result['number']} сохранено. Стоимость: {price_rub:.2f} RUB.{rate_note}",
        reply_markup=main_keyboard
    )


def offer_pages(blocks, limit=4096, *, title="📋 Ваши предложения:"):
    page = title
    for block in blocks:
        if len(page) + 2 + len(block) <= limit:
            page += "\n\n" + block
            continue
        yield page
        for start in range(0, len(block), limit):
            page = block[start:start + limit]
            if start + limit < len(block):
                yield page
    yield page

# Просмотр предложений
@dp.message(F.text == "📋 Мои КП")
async def show_offers(message: Message):
    offers = await get_user_offers(message.from_user.id)

    if not offers:
        await message.answer(
            EMPTY_SECTION,
            reply_markup=main_keyboard
        )
        return

    await send_offers(message, offers, f"📋 Мои КП · {offers[0]['purchase_name'] or UNGROUPED}")


async def send_offers(message: Message, offers, title: str):
    blocks = (
        f"№{o['number']} · {moscow_time(o['created_at']):%d.%m.%Y}\n"
        f"{o['supplier_name']}\n"
        f"Цена: {o['price']} {o['currency']} "
        f"({o['price_rub']} RUB)\n"
        f"Срок: {o['delivery']} · Оплата: {o['payment']}"
        for o in offers
    )
    for page in offer_pages(blocks, title=title):
        await message.answer(page, reply_markup=main_keyboard)


def offer_number(text: str) -> int | None:
    match = re.fullmatch(r"№?\s*([0-9]{1,10})", text.strip())
    if match:
        number = int(match[1])
        if 1 <= number <= 2_147_483_647:
            return number
    return None


async def purchase_choices(message: Message, state: FSMContext, *, moving: bool):
    purchases = await list_purchases(message.from_user.id)
    if not purchases:
        await ensure_user(message.from_user.id, message.from_user.username, message.from_user.first_name)
        purchases = await list_purchases(message.from_user.id)
    # Сохраняем именно тот порядок, который пользователь видит в этом сообщении.
    await state.update_data(choices=[p["name"] for p in purchases])
    lines = [
        f"{i}. {p['name'] or UNGROUPED} · КП: {p['offer_count']}"
        + (" ✅" if p["selected"] else "")
        for i, p in enumerate(purchases, 1)
    ]
    for page in offer_pages(lines, title="📁 Закупки · ✅ текущий раздел"):
        await message.answer(page)
    if moving:
        await message.answer("Введите номер раздела для переноса КП.", reply_markup=cancel_keyboard)
    else:
        await message.answer(
            "Введите номер раздела или создайте закупку.\n"
            "Выбор действует для новых КП, поиска, сравнения, отчётов и корзины.",
            reply_markup=action_keyboard(["➕ Создать закупку"]),
        )


@dp.message(F.text == "📁 Закупки")
async def show_purchases(message: Message, state: FSMContext):
    await state.clear()
    await state.set_state(PurchaseForm.select)
    await purchase_choices(message, state, moving=False)


@dp.message(PurchaseForm.select, F.text == "➕ Создать закупку")
async def start_purchase(message: Message, state: FSMContext):
    await state.set_state(PurchaseForm.name)
    await message.answer("Как назвать закупку? Например, «Ноутбуки».", reply_markup=cancel_keyboard)


@dp.message(PurchaseForm.name, F.text)
async def new_purchase(message: Message, state: FSMContext):
    name = " ".join(message.text.split())
    if not name or len(name) > 60 or name.casefold() == UNGROUPED.casefold():
        await message.answer("Введите название до 60 символов. «Без закупки» уже занято.")
        return
    if not await create_purchase(message.from_user.id, name):
        await message.answer("Такая закупка уже есть. Введите другое название.")
        return
    await state.clear()
    await message.answer(f"Создана и выбрана закупка «{name}».", reply_markup=main_keyboard)


@dp.message(PurchaseForm.select, F.text)
async def choose_purchase(message: Message, state: FSMContext):
    choices = (await state.get_data())["choices"]
    number = offer_number(message.text)
    if number is None or number > len(choices):
        await message.answer("Введите номер раздела из списка.")
        return
    name = choices[number - 1]
    if not await select_purchase(message.from_user.id, name):
        await message.answer("Раздел недоступен. Выберите другой номер.")
        return
    await state.clear()
    await message.answer(f"Выбран раздел «{name or UNGROUPED}».", reply_markup=main_keyboard)


@dp.message(F.text == "✏️ Редактировать КП")
async def start_edit(message: Message, state: FSMContext):
    await state.clear()
    await state.set_state(EditForm.number)
    await message.answer("Введите номер КП из «📋 Мои КП».", reply_markup=cancel_keyboard)


@dp.message(EditForm.number, F.text)
async def edit_number(message: Message, state: FSMContext):
    number = offer_number(message.text)
    if number is None:
        await message.answer("Введите номер КП, например №2.")
        return
    offer = await get_offer_by_number(message.from_user.id, number)
    if offer is None:
        await message.answer("КП с таким номером нет в текущем разделе. Проверьте номер.")
        return
    await state.update_data(offer=dict(offer))
    await state.set_state(EditForm.field)
    fields = list(EDIT_FIELDS)
    await message.answer(
        f"КП №{number} · {offer['supplier_name']}\n"
        f"Раздел: {offer['purchase_name'] or UNGROUPED}\n"
        f"Цена: {offer['price']} {offer['currency']} ({offer['price_rub']:.2f} ₽)\n"
        f"Поставка: {offer['delivery'][:500]}\nОплата: {offer['payment'][:500]}\n\n"
        "Что изменить?",
        reply_markup=action_keyboard(fields[:2], fields[2:4], fields[4:]),
    )


@dp.message(EditForm.field, F.text)
async def edit_field(message: Message, state: FSMContext):
    field = EDIT_FIELDS.get(message.text)
    if not field:
        await message.answer("Выберите поле на клавиатуре.")
        return
    await state.update_data(field=field)
    await state.set_state(EditForm.value)
    if field == "purchase_name":
        await purchase_choices(message, state, moving=True)
        return
    prompts = {
        "price": "Введите новую цену.",
        "currency": "Выберите новую валюту. Число в поле цены сохранится.",
        "delivery": "Введите новый срок поставки.",
        "payment": "Введите новые условия оплаты.",
    }
    keyboard = currency_keyboard if field == "currency" else cancel_keyboard
    await message.answer(prompts[field], reply_markup=keyboard)


@dp.message(EditForm.value, F.text)
async def edit_value(message: Message, state: FSMContext):
    data = await state.get_data()
    offer = data["offer"].copy()
    field = data["field"]
    value = message.text.strip()
    if field == "price":
        value = await read_price(message)
        if value is None:
            return
    elif field == "currency":
        if value not in ("RUB", "USD", "EUR"):
            await message.answer("Выберите RUB, USD или EUR.")
            return
    elif field == "purchase_name":
        number = offer_number(value)
        if number is None or number > len(data["choices"]):
            await message.answer("Введите номер раздела из списка.")
            return
        value = data["choices"][number - 1]
    elif not value:
        await message.answer("Введите непустой текст.")
        return

    offer[field] = value
    if field in ("price", "currency"):
        conversion = await calculate_price(message, offer["price"], offer["currency"])
        if conversion is None:
            return
        offer["price_rub"], offer["rate_id"], note = conversion
        preview = f"Цена: {offer['price']} {offer['currency']} ({offer['price_rub']:.2f} ₽){note}"
    elif field == "purchase_name":
        preview = f"Раздел: {value or UNGROUPED}"
    else:
        label = "Поставка" if field == "delivery" else "Оплата"
        preview = f"{label}: {value}"

    await state.update_data(offer=offer)
    await state.set_state(EditForm.confirm)
    for page in offer_pages([preview], title=f"КП №{offer['number']} · Проверьте изменения"):
        await message.answer(page)
    await message.answer("Сохранить изменения?", reply_markup=action_keyboard(["✅ Сохранить"]))


@dp.message(EditForm.confirm, F.text == "✅ Сохранить")
async def confirm_edit(message: Message, state: FSMContext):
    offer = (await state.get_data())["offer"]
    saved = await update_offer(message.from_user.id, offer)
    await state.clear()
    if saved:
        text = f"КП №{offer['number']} обновлено. Раздел: {offer['purchase_name'] or UNGROUPED}."
    else:
        text = "КП или выбранный раздел изменились. Откройте КП заново."
    await message.answer(text, reply_markup=main_keyboard)


@dp.message(EditForm.confirm)
async def check_edit(message: Message):
    await message.answer("Нажмите «✅ Сохранить» или «❌ Отмена».")


@dp.message(F.text == "🔍 Поиск КП")
async def start_search(message: Message, state: FSMContext):
    await state.clear()
    await state.set_state(BrowseForm.search)
    await message.answer("Введите ИНН или часть названия поставщика.", reply_markup=cancel_keyboard)


@dp.message(F.text == "🏢 Карточка поставщика")
async def start_supplier(message: Message, state: FSMContext):
    await state.clear()
    await state.set_state(BrowseForm.supplier)
    await message.answer("Введите номер КП из «📋 Мои КП».", reply_markup=cancel_keyboard)


@dp.message(F.text == "♻️ Корзина")
async def show_trash(message: Message, state: FSMContext):
    await state.clear()
    offers = await get_user_offers(message.from_user.id, deleted=True)
    if not offers:
        await message.answer("Корзина пуста.", reply_markup=main_keyboard)
        return

    blocks = (
        f"№{o['number']} · {o['supplier_name']} · {o['price_rub']:.2f} ₽"
        for o in offers
    )
    for page in offer_pages(blocks, title="♻️ Удалённые КП"):
        await message.answer(page)
    await state.set_state(BrowseForm.restore)
    await message.answer("Введите номер КП для восстановления.", reply_markup=cancel_keyboard)


@dp.message(BrowseForm.search, F.text)
async def search_offers(message: Message, state: FSMContext):
    query = message.text.strip().casefold()
    if not query:
        await message.answer("Введите ИНН или часть названия поставщика.")
        return
    offers = await get_user_offers(message.from_user.id)
    matches = [
        offer for offer in offers
        if query in offer["supplier_name"].casefold() or query == offer["supplier_inn"]
    ]
    if not matches:
        await message.answer("КП не найдены. Проверьте ИНН или попробуйте другое название.")
        return
    await state.clear()
    await send_offers(message, matches, f"🔍 Найдено КП: {len(matches)}")


@dp.message(BrowseForm.supplier, F.text)
async def show_supplier(message: Message, state: FSMContext):
    number = offer_number(message.text)
    if number is None:
        await message.answer("Введите номер КП, например №2.")
        return
    offer = await get_offer_by_number(message.from_user.id, number)
    if offer is None:
        await message.answer("Такого КП нет в вашем списке. Проверьте номер.")
        return
    registered = offer["supplier_reg_date"]
    updated = moscow_time(offer["supplier_updated_at"])
    await state.clear()
    await message.answer(
        f"🏢 {offer['supplier_name']} · КП №{number}\n"
        f"ИНН: {offer['supplier_inn']}\n"
        f"Статус: {supplier_status(offer)}\n"
        f"Регион: {offer['supplier_region'] or 'нет данных'}\n"
        f"Руководитель: {offer['supplier_director'] or 'нет данных'}\n"
        f"ОКВЭД: {offer['supplier_okved'] or 'нет данных'}\n"
        f"Дата регистрации: {registered.strftime('%d.%m.%Y') if registered else 'нет данных'}\n"
        f"Данные DaData на {updated:%d.%m.%Y, %H:%M} МСК",
        reply_markup=main_keyboard,
    )


@dp.message(BrowseForm.restore, F.text)
async def restore_from_trash(message: Message, state: FSMContext):
    number = offer_number(message.text)
    if number is None or not await restore_offer(message.from_user.id, number):
        await message.answer("Такого КП нет в корзине. Проверьте номер.")
        return
    await state.clear()
    await message.answer(f"КП №{number} восстановлено.", reply_markup=main_keyboard)

# Удаление предложения (мягкое: запись остаётся в базе с флагом is_deleted)
@dp.message(F.text == "🗑 Удалить КП")
async def delete_offer_start(message: Message, state: FSMContext):
    await state.clear()

    offers = await get_user_offers(message.from_user.id)
    if not offers:
        await message.answer(
            EMPTY_SECTION,
            reply_markup=main_keyboard
        )
        return

    await state.set_state(DeleteForm.number)
    await message.answer(
        "Введите номер предложения, которое нужно удалить:",
        reply_markup=cancel_keyboard
    )


@dp.message(DeleteForm.number, F.text)
async def delete_offer_choose(message: Message, state: FSMContext):
    number = offer_number(message.text)
    if number is None:
        await message.answer("Введите номер цифрами, например 2.")
        return

    offer = await get_offer_by_number(message.from_user.id, number)
    if offer is None:
        await message.answer(
            "КП с таким номером нет в вашем списке. "
            "Проверьте номер в «📋 Мои КП»."
        )
        return

    await state.update_data(number=offer["number"])
    await state.set_state(DeleteForm.confirm)
    await message.answer(
        f"Удалить КП №{offer['number']} · {offer['supplier_name']}?\n\n"
        "КП исчезнет из списков и статистики. Его можно восстановить из корзины.",
        reply_markup=delete_keyboard
    )


@dp.message(DeleteForm.confirm, F.text == "✅ Удалить")
async def delete_offer_confirm(message: Message, state: FSMContext):
    data = await state.get_data()
    deleted = await delete_offer(message.from_user.id, data["number"])
    await state.clear()

    if deleted:
        await message.answer(
            f"КП №{data['number']} удалено.",
            reply_markup=main_keyboard
        )
    else:
        await message.answer(
            "Не удалось удалить предложение. Попробуйте позже.",
            reply_markup=main_keyboard
        )


@dp.message(DeleteForm.confirm)
async def delete_offer_check(message: Message):
    await message.answer(
        "Подтвердите удаление или отмените.",
        reply_markup=delete_keyboard
    )

# Статистика предложений
@dp.message(F.text == "📈 Статистика")
async def show_statistics(message: Message):
    offers = await get_user_offers(message.from_user.id)

    if not offers:
        await message.answer(
            EMPTY_SECTION,
            reply_markup=main_keyboard
        )
        return

    prices = [o["price_rub"] for o in offers]

    min_price = min(prices)
    max_price = max(prices)
    avg_price = sum(prices) / len(prices)

    best_offer = min(offers, key=lambda o: o["price_rub"])
    savings = max_price - min_price

    await message.answer(
        f"📈 Статистика · {offers[0]['purchase_name'] or UNGROUPED}\n\n"
        f"📋 Количество: {len(offers)}\n"
        f"📉 Минимальная цена: {min_price:.2f} ₽\n"
        f"📈 Максимальная цена: {max_price:.2f} ₽\n"
        f"💰 Средняя цена: {avg_price:.2f} ₽\n\n"
        f"🏆 Самое дешёвое предложение:\n"
        f"№{best_offer['number']} · {best_offer['supplier_name']}\n\n"
        f"💵 Разница в ценах: {savings:.2f} ₽",
        reply_markup=main_keyboard
    )

# Экспорт предложений в Excel
@dp.message(F.text == "📥 Excel")
async def export_excel(message: Message):
    offers = await get_user_offers(message.from_user.id)

    if not offers:
        await message.answer(
            EMPTY_SECTION,
            reply_markup=main_keyboard
        )
        return

    wb = Workbook()
    ws = wb.active
    ws.title = "Коммерческие предложения"

    headers = [
        "№",
        "Поставщик",
        "Цена",
        "Валюта",
        "Цена в рублях",
        "Срок поставки",
        "Условия оплаты",
        "Дата",
        "Закупка",
    ]

    ws.append(headers)

    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill(
            fill_type="solid",
            fgColor="1F4E78"
        )
        cell.alignment = Alignment(horizontal="center")

    sorted_offers = sorted(
        offers,
        key=lambda o: o["price_rub"]
    )

    for o in sorted_offers:
        ws.append([
            o["number"],
            o["supplier_name"],
            o["price"],
            o["currency"],
            o["price_rub"],
            o["delivery"],
            o["payment"],
            moscow_time(o["created_at"]).strftime("%d.%m.%Y"),
            o["purchase_name"] or UNGROUPED,
        ])

        for cell in ws[ws.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"

        ws.cell(ws.max_row, 3).number_format = "#,##0.00"
        ws.cell(ws.max_row, 5).number_format = "#,##0.00"

    widths = [10, 40, 18, 12, 20, 22, 35, 15, 32]

    for column, width in zip("ABCDEFGHI", widths):
        ws.column_dimensions[column].width = width

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions

    buffer = BytesIO()
    wb.save(buffer)

    document = BufferedInputFile(
        buffer.getvalue(),
        filename="commercial_offers.xlsx"
    )

    await message.answer_document(
        document,
        caption=f"📊 Отчёт по КП · {offers[0]['purchase_name'] or UNGROUPED}",
        reply_markup=main_keyboard
    )

# График предложений
@dp.message(F.text == "📊 График")
async def show_price_chart(message: Message):
    offers = await get_user_offers(message.from_user.id)

    if not offers:
        await message.answer(
            EMPTY_SECTION,
            reply_markup=main_keyboard
        )
        return

    sorted_offers = sorted(
        offers, key=lambda o: o["price_rub"]
    )[:10]

    names = [
        f"№{o['number']}  {o['supplier_name'][:35]}"
        for o in sorted_offers
    ]

    prices = [
        float(o["price_rub"])
        for o in sorted_offers
    ]

    max_price = max(prices)

    fig = Figure(
        figsize=(11, max(3.5, len(names) * 0.7 + 2)),
        facecolor="white"
    )

    ax = fig.add_subplot(111)
    ax.set_facecolor("white")

    for i, price in enumerate(prices):
        color = "#059669" if price == min(prices) else "#334E68"

        bar = FancyBboxPatch(
            (0, i - 0.19),
            price,
            0.38,
            boxstyle="round,pad=0,rounding_size=0.15",
            mutation_aspect=1 / max(max_price, 1),
            facecolor=color,
            edgecolor="none"
        )

        ax.add_patch(bar)

        label = f"{price:,.2f}".replace(",", " ").replace(".", ",")

        ax.text(
            price + max_price * 0.025,
            i,
            f"{label} ₽",
            va="center",
            fontsize=11,
            fontweight="bold",
            color="#1E293B"
        )

    ax.set_yticks(range(len(names)))
    ax.set_yticklabels(names, fontsize=11, color="#334155")

    ax.set_ylim(-0.6, len(names) - 0.4)
    ax.invert_yaxis()
    ax.set_xlim(0, max(max_price, 1) * 1.4)

    ax.set_title(
        "Сравнение цен поставщиков",
        loc="left",
        fontsize=18,
        fontweight="bold",
        color="#0F172A",
        pad=24
    )

    ax.xaxis.set_major_formatter(
        FuncFormatter(lambda x, _: f"{x:,.0f}".replace(",", " "))
    )

    ax.grid(axis="x", color="#E2E8F0", linewidth=0.8)
    ax.set_axisbelow(True)

    for spine in ax.spines.values():
        spine.set_visible(False)

    ax.tick_params(axis="both", length=0, colors="#64748B")
    ax.set_xlabel("Стоимость, ₽", color="#64748B", labelpad=12)

    fig.tight_layout(pad=2)

    buffer = BytesIO()
    FigureCanvasAgg(fig).print_png(buffer)

    photo = BufferedInputFile(
        buffer.getvalue(),
        filename="price_chart.png"
    )

    await message.answer_photo(
        photo,
        caption=(
            f"📊 Сравнение цен · {offers[0]['purchase_name'] or UNGROUPED}\n\n"
   	      "🟩 Минимальная цена\n"
   	           "🟦 Остальные предложения\n\n"
   	      "До 10 самых дешёвых предложений."
        ),
        reply_markup=main_keyboard
    )

def conditions(offer):
    return f"Поставка: {offer['delivery']}\nОплата: {offer['payment']}"


SUPPLIER_STATUSES = {
    "ACTIVE": "действует",
    "LIQUIDATING": "в процессе ликвидации",
    "LIQUIDATED": "ликвидирована",
    "BANKRUPT": "банкротство",
    "REORGANIZING": "в процессе реорганизации",
}


def supplier_status(offer):
    code = offer["supplier_status"]
    return SUPPLIER_STATUSES.get(code, code or "нет данных")


def comparison_block(label, offer):
    return (
        f"КП {label}\n{conditions(offer)}\n"
        f"Сведения об организации (DaData) — {label}\n"
        f"Статус: {supplier_status(offer)}\n"
        f"ОПФ: {offer['supplier_opf'] or 'нет данных'}\n"
        f"ОКВЭД: {offer['supplier_okved'] or 'нет данных'}\n"
        f"Дата регистрации: {offer['supplier_reg_date'] or 'нет данных'}\n"
        f"Регион: {offer['supplier_region'] or 'нет данных'}"
    )


@dp.message(F.text.in_(set(AI_ACTIONS)))
async def start_ai(message: Message, state: FSMContext):
    mode = AI_ACTIONS[message.text]
    hint = "Пришлите условия текстом или укажите номер сохранённого КП, например №12."
    if mode == "term":
        hint = "Пришлите термин или фразу, например «отсрочка платежа»."
    elif mode == "compare":
        offers = await get_user_offers(message.from_user.id)
        if len(offers) < 2:
            await message.answer("Для сравнения нужны два КП в одном разделе.", reply_markup=main_keyboard)
            return
        hint = "Введите два номера через пробел, например 12 15. Последние КП:\n"
        hint += "\n".join(
            f"№{o['number']} · {o['supplier_name'][:45]} · {o['price_rub']:.2f} ₽"
            for o in offers[:10]
        )
        if len(offers) > 10:
            hint += "\nМожно указать и другие номера из «Мои КП»."
    await state.set_state(AIForm.source)
    await state.update_data(mode=mode)
    await message.answer(hint, reply_markup=cancel_keyboard)


@dp.message(AIForm.source, F.text)
async def process_ai(message: Message, state: FSMContext):
    mode = (await state.get_data())["mode"]
    source = message.text.strip()
    if mode == "compare":
        match = re.fullmatch(r"№?\s*(\d+)\s+№?\s*(\d+)", source)
        if not match or match[1] == match[2]:
            await message.answer("Введите два разных номера через пробел, например 12 15.")
            return
    elif mode != "term" and source.startswith("№"):
        match = re.fullmatch(r"№\s*(\d+)", source)
        if not match:
            await message.answer("Укажите один номер в формате №12.")
            return
    else:
        match = None

    if match:
        offers = {str(o["number"]): o for o in await get_user_offers(message.from_user.id)}
        if any(key not in offers for key in match.groups()):
            await message.answer("КП с таким номером нет в вашем списке. Проверьте номера.")
            return
        a = offers[match[1]]
        source = conditions(a)
        if mode == "compare":
            b = offers[match[2]]
            delta = a["price_rub"] - b["price_rub"]
            verdict = "Цены равны." if not delta else (
                f"КП {'А' if delta < 0 else 'Б'} дешевле на {abs(delta):.2f} ₽."
            )
            await message.answer(
                f"По сохранённым ценам в рублях\n"
                f"А · №{a['number']} · {a['supplier_name']} · {a['price_rub']:.2f} ₽\n"
                f"Б · №{b['number']} · {b['supplier_name']} · {b['price_rub']:.2f} ₽\n"
                f"{verdict}\nСтатусы по сохранённым данным DaData:\n"
                f"А — {supplier_status(a)} · Б — {supplier_status(b)}"
            )
            source = f"{verdict}\n\n{comparison_block('А', a)}\n\n{comparison_block('Б', b)}"

    limit = 300 if mode == "term" else 1200 if mode == "style" else 2500
    if not source or len(source) > limit:
        await message.answer(f"Нужен текст от 1 до {limit} символов. Выберите более короткий фрагмент.")
        return
    await state.clear()
    await message.answer("Готовлю ответ ИИ…", reply_markup=main_keyboard)
    try:
        result = await ask(mode, source)
    except AIError as exc:
        await message.answer(str(exc))
        return
    await message.answer(f"🤖 Ответ ИИ · проверьте перед использованием\n\n{result}")


@dp.error()
async def handle_error(event: ErrorEvent):
    logging.error(
        "Ошибка при обработке update_id=%s: %s\n%s",
        event.update.update_id,
        type(event.exception).__name__,
        "".join(traceback.format_tb(event.exception.__traceback__)),
    )

    message = event.update.message

    if message is not None:
        try:
            await message.answer(
                "⚠️ Временная ошибка. Попробуйте позже."
            )
        except Exception as exc:
            logging.error(
                "Не удалось отправить сообщение для update_id=%s: %s",
                event.update.update_id, type(exc).__name__,
            )

    return True
class ConnectionMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        global connection_restored_at

        if connection_lost_at is not None and connection_restored_at is None:
            connection_restored_at = datetime.now(timezone.utc)
            logging.info("Связь восстановлена")
        if (
            connection_lost_at is not None
            and connection_restored_at is not None
            and connection_lost_at <= event.date <= connection_restored_at
            and event.chat.id not in notified_chats
        ):
            try:
                await event.answer(
                    "🟢 Связь восстановлена!\n\n"
                    "Бот снова работает. Приносим извинения "
                    "за временные неудобства.\n\n"
                    "Спасибо за понимание!"
                )
                notified_chats.add(event.chat.id)
            except TelegramNetworkError:
                pass

        return await handler(event, data)


dp.message.outer_middleware(ConnectionMiddleware())
async def monitor_connection():
    global connection_lost_at, connection_restored_at

    while True:
        try:
            await bot.get_me(request_timeout=5)

            if connection_lost_at is not None and connection_restored_at is None:
                connection_restored_at = datetime.now(timezone.utc)
                logging.info("Связь восстановлена")

        except (TelegramNetworkError, asyncio.TimeoutError):
            if connection_lost_at is None or connection_restored_at is not None:
                connection_lost_at = datetime.now(timezone.utc)
                connection_restored_at = None
                notified_chats.clear()
                logging.warning("Связь потеряна")

        await asyncio.sleep(10)
async def main():
    print("Bot started")

    monitor_task = asyncio.create_task(monitor_connection())

    try:
        await dp.start_polling(bot)
    finally:
        monitor_task.cancel()
        await asyncio.gather(monitor_task, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
