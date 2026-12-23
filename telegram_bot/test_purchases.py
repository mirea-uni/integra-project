import os
from datetime import datetime, timezone
from decimal import Decimal
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from aiogram.types import Message, Update

with patch.dict(os.environ, BOT_TOKEN="123456:mock"):
    import bot


class PurchaseTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.state = bot.dp.fsm.get_context(bot=bot.bot, chat_id=7, user_id=7)
        await self.state.clear()
        self.addAsyncCleanup(self.state.clear)
        self.offer = dict(
            number=12, version="123", supplier_name="Полюс", purchase_name=None,
            price=Decimal("100"), currency="USD", price_rub=Decimal("9000"),
            rate_id=1, delivery="2 дня", payment="аванс",
        )
        self.enterContext(patch("bot.get_offer_by_number", return_value=self.offer))
        self.save = self.enterContext(patch("bot.update_offer", return_value=True))
        self.enterContext(patch("bot.list_purchases", return_value=[
            dict(name=None, selected=True, offer_count=1),
            dict(name="Ноутбуки", selected=False, offer_count=0),
        ]))

    async def send(self, text):
        message = Message.model_validate({
            "message_id": 1, "date": datetime.now(timezone.utc), "text": text,
            "chat": {"id": 7, "type": "private"},
            "from": {"id": 7, "is_bot": False, "first_name": "Иван"},
        })
        with patch.object(Message, "answer", new_callable=AsyncMock) as answer:
            await bot.dp.feed_update(bot.bot, Update(update_id=1, message=message))
        answer.assert_awaited()
        result = "\n".join(call.args[0] for call in answer.await_args_list)
        self.assertNotIn("Временная ошибка", result)
        return result

    async def start_edit(self, field):
        await self.send("✏️ Редактировать КП")
        self.assertIn("Полюс", await self.send("№12"))
        await self.send(field)

    @patch("bot.select_purchase", return_value=True)
    async def test_select_section(self, select):
        self.assertIn("Без закупки", await self.send("📁 Закупки"))
        await self.send("3")
        select.assert_not_awaited()
        await self.send("2")
        select.assert_awaited_once_with(7, "Ноутбуки")
        self.assertIsNone(await self.state.get_state())

    @patch("bot.create_purchase", side_effect=[False, True])
    async def test_create_and_retry(self, create):
        await self.send("📁 Закупки")
        await self.send("➕ Создать закупку")
        await self.send("без закупки")
        create.assert_not_awaited()
        self.assertIn("уже есть", await self.send("Ноутбуки"))
        await self.send("  Офисная   мебель ")
        create.assert_awaited_with(7, "Офисная мебель")
        self.assertIsNone(await self.state.get_state())

    async def test_move_requires_confirmation(self):
        await self.start_edit("📁 Закупка")
        self.assertIn("Ноутбуки", await self.send("2"))
        self.save.assert_not_awaited()
        await self.send("✅ Сохранить")
        self.save.assert_awaited_once_with(7, dict(self.offer, purchase_name="Ноутбуки"))

    async def test_cancel_payment_edit(self):
        await self.start_edit("💳 Оплата")
        await self.send("50% аванс")
        await self.send("❌ Отмена")
        self.save.assert_not_awaited()
        self.assertIsNone(await self.state.get_state())

    @patch("bot.get_rub_rate_info")
    async def test_stale_delivery_edit(self, rate):
        self.save.return_value = False
        await self.start_edit("🚚 Поставка")
        await self.send("5 рабочих дней")
        self.assertIn("заново", await self.send("✅ Сохранить"))
        self.save.assert_awaited_once_with(7, dict(self.offer, delivery="5 рабочих дней"))
        rate.assert_not_awaited()

    @patch("bot.get_rub_rate_info", side_effect=[None, dict(rate=Decimal("88"), rate_id=5)])
    async def test_price_retry_and_conversion(self, rate):
        await self.start_edit("💰 Цена")
        await self.send("-10")
        rate.assert_not_awaited()
        self.assertIn("Не удалось", await self.send("12,01"))
        self.save.assert_not_awaited()
        self.assertIn("1056.88", await self.send("12,01"))
        await self.send("✅ Сохранить")
        self.save.assert_awaited_once_with(7, dict(
            self.offer, price=Decimal("12.01"), price_rub=Decimal("1056.88"), rate_id=5,
        ))

    async def test_change_currency_to_rub(self):
        await self.start_edit("💱 Валюта")
        await self.send("RUB")
        await self.send("✅ Сохранить")
        self.save.assert_awaited_once_with(7, dict(
            self.offer, currency="RUB", price_rub=Decimal("100.00"), rate_id=None,
        ))
