
import asyncio
import os

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import Message, ReplyKeyboardMarkup, KeyboardButton
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from dotenv import load_dotenv

load_dotenv()

bot = Bot(token=os.environ["BOT_TOKEN"])
dp = Dispatcher()

# Главное меню
main_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="➕ Добавить предложение")],
        [KeyboardButton(text="📋 Мои предложения")],
        [KeyboardButton(text="📊 Сравнить предложения")]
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


@dp.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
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


@dp.message(OfferForm.inn, F.text)
async def get_inn(message: Message, state: FSMContext):
    inn = message.text.strip()

    if not inn.isascii() or not inn.isdigit() or len(inn) not in (10, 12):
        await message.answer("ИНН должен содержать 10 или 12 цифр.")
        return

    await state.update_data(inn=inn)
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

    await message.answer(
        "Данные предложения:\n\n"
        f"ИНН: {data['inn']}\n"
        f"Стоимость: {data['price']:.2f} {data['currency']}\n"
        f"Срок поставки: {data['delivery']}\n"
        f"Условия оплаты: {data['payment']}\n\n"
        "Данные введены. Сохранение пока не подключено.",
        reply_markup=main_keyboard
    )

    await state.clear()


# Просмотр предложений
@dp.message(F.text == "📋 Мои предложения")
async def show_offers(message: Message):
    await message.answer(
        "Просмотр коммерческих предложений.\n"
        "Подключение к базе данных пока не выполнено.",
        reply_markup=main_keyboard
    )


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
