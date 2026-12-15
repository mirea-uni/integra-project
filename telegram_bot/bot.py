import asyncio
import os

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import Message, ReplyKeyboardMarkup, KeyboardButton
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from dotenv import load_dotenv
from integrations.dadata_client import find_company
from integrations.cbr_client import get_rub_rate_info
from integrations.db import ensure_user, get_user_offers, save_offer
from decimal import Decimal

load_dotenv()

bot = Bot(token=os.environ["BOT_TOKEN"])
dp = Dispatcher()

# Главное меню
main_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="➕ Добавить предложение")],
        [KeyboardButton(text="📎 Загрузить КП")],
        [KeyboardButton(text="📋 Мои предложения")],
        [KeyboardButton(text="📊 Сравнить предложения")]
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
# Выбор валюты
currency_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [
            KeyboardButton(text="RUB"),
            KeyboardButton(text="USD"),
            KeyboardButton(text="EUR")
        ]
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


@dp.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()

    # Регистрируем пользователя в базе (если ещё нет — создаст, если есть — обновит ник/имя)
    await ensure_user(
        telegram_id=message.from_user.id,
        username=message.from_user.username,
        first_name=message.from_user.first_name,
    )

    await message.answer(
        "Здравствуйте!\n"
        "Добро пожаловать в бот сравнения "
        "коммерческих предложений.\n\n"
        "Выберите действие:",
        reply_markup=main_keyboard
    )


@dp.message(F.text == "➕ Добавить предложение")
async def add_offer(message: Message, state: FSMContext):
    await state.clear()
    await state.set_state(OfferForm.inn)
    await message.answer("Введите ИНН поставщика:")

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
        "Отправьте файл коммерческого предложения.",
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
    await state.clear()

    await message.answer(
        "Файл получен.\n"
        "Обработка файла с помощью ИИ пока не подключена.",
        reply_markup=main_keyboard
    )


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


@dp.message(OfferForm.price, F.text)
async def get_price(message: Message, state: FSMContext):
    try:
        price = float(message.text.replace(",", "."))

        if not 0 < price < float("inf"):
            raise ValueError

    except ValueError:
        await message.answer("Введите корректную стоимость.")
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
        reply_markup=main_keyboard
    )


@dp.message(OfferForm.delivery, F.text)
async def get_delivery(message: Message, state: FSMContext):
    await state.update_data(delivery=message.text)
    await state.set_state(OfferForm.payment)
    await message.answer("Укажите условия оплаты:")


@dp.message(OfferForm.payment, F.text)
async def get_payment(message: Message, state: FSMContext):
    await state.update_data(payment=message.text)
    data = await state.get_data()

    # Курс ЦБ: для RUB вернёт rate=1 и rate_id=None
    rate_info = await get_rub_rate_info(data["currency"])

    if rate_info is None:
        await message.answer(
            "Не удалось получить курс валюты. Попробуйте позже."
        )
        return

    price = Decimal(str(data["price"]))
    price_rub = (price * rate_info["rate"]).quantize(Decimal("0.01"))

    # Пользователь (на случай, если он не нажимал /start в этот раз)
    user_id = await ensure_user(
        telegram_id=message.from_user.id,
        username=message.from_user.username,
        first_name=message.from_user.first_name,
    )

    # Сохраняем предложение в app.offers
    offer_id = await save_offer(
        user_id=user_id,
        supplier_id=data["supplier_id"],
        rate_id=rate_info["rate_id"],
        price=price,
        currency=data["currency"],
        price_rub=price_rub,
        delivery=data["delivery"],
        payment=data["payment"],
    )

    await message.answer(
        "✅ Предложение сохранено!\n\n"
        f"№{offer_id}\n"
        f"Организация: {data['supplier_name']}\n"
        f"ИНН: {data['inn']}\n"
        f"Стоимость: {data['price']:.2f} {data['currency']}\n"
        f"Курс ЦБ РФ: {rate_info['rate']}\n"
        f"Стоимость в рублях: {price_rub:.2f} RUB\n"
        f"Срок поставки: {data['delivery']}\n"
        f"Условия оплаты: {data['payment']}",
        reply_markup=main_keyboard
    )

    await state.clear()

# Просмотр предложений
@dp.message(F.text == "📋 Мои предложения")
async def show_offers(message: Message):
    offers = await get_user_offers(message.from_user.id)

    if not offers:
        await message.answer(
            "У вас пока нет сохранённых предложений.",
            reply_markup=main_keyboard
        )
        return

    lines = ["📋 Ваши предложения:"]
    for o in offers:
        lines.append(
            f"\n№{o['id']} · {o['created_at'].strftime('%d.%m.%Y')}\n"
            f"{o['supplier_name']}\n"
            f"Цена: {o['price']} {o['currency']} "
            f"({o['price_rub']} RUB)\n"
            f"Срок: {o['delivery']} · Оплата: {o['payment']}"
        )

    await message.answer("\n".join(lines), reply_markup=main_keyboard)


# Сравнение предложений
@dp.message(F.text == "📊 Сравнить предложения")
async def compare_offers(message: Message):
    await message.answer(
        "Сравнение коммерческих предложений.\n"
        "Модуль сравнения пока не подключен.",
        reply_markup=main_keyboard
    )



async def main():
    print("Bot started")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
