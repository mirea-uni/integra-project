import os
from datetime import date
from decimal import Decimal
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

import httpx

with patch.dict(os.environ, BOT_TOKEN="123456:mock"):
    import bot

from integrations import cbr_client


class OfferTests(IsolatedAsyncioTestCase):
    async def test_confirmation_failure_after_save(self):
        state = AsyncMock()
        state.get_data.return_value = dict(price=12, currency="RUB", supplier_id=1,
                                           delivery="today", payment="cash")
        message = Mock(answer=AsyncMock(side_effect=RuntimeError("send failed")))
        with (
            patch.object(bot, "ensure_user", return_value=2),
            patch.object(bot, "save_offer", return_value={"id": 3, "number": 1}) as save,
            self.assertRaisesRegex(RuntimeError, "send failed"),
        ):
            await bot.get_payment(message, state)
        save.assert_awaited_once()
        state.clear.assert_awaited_once()

    async def test_save_failure_message(self):
        state = AsyncMock()
        state.get_data.return_value = dict(price=12, currency="RUB", supplier_id=1,
                                           delivery="today", payment="cash")
        message = Mock(answer=AsyncMock())
        with (
            patch.object(bot, "ensure_user", return_value=2),
            patch.object(bot, "save_offer", return_value=None),
        ):
            await bot.get_payment(message, state)
        self.assertIn("Не удалось сохранить", message.answer.await_args.args[0])
        state.clear.assert_not_awaited()

    def test_long_offer_pages_preserve_text(self):
        oversized = "🚚" * 8192
        pages = list(bot.offer_pages(["first", oversized, "last"]))
        self.assertTrue(all(0 < len(page) <= 4096 for page in pages))
        self.assertEqual(pages, ["📋 Ваши предложения:\n\nfirst", oversized[:4096],
                                 oversized[4096:], "last"])

    async def test_historical_request_refreshes_older_cache(self):
        target = date(2024, 2, 1)
        cached = dict(id=1, rate=Decimal("70"), rate_date=date(2024, 1, 31))
        response = httpx.Response(200, request=httpx.Request("GET", cbr_client.API_URL),
                                  text='<ValCurs Date="01.02.2024"><Valute><CharCode>USD</CharCode>'
                                       '<Value>90,12</Value></Valute></ValCurs>')
        with (
            patch.object(cbr_client, "get_latest_rate", return_value=cached) as lookup,
            patch.object(httpx.AsyncClient, "get", return_value=response) as get,
            patch.object(cbr_client, "save_rate", return_value=2) as save,
            patch.object(cbr_client, "log_integration"),
        ):
            result = await cbr_client.get_rub_rate_info("USD", target)
        lookup.assert_awaited_once_with("USD", target)
        get.assert_awaited_once_with(cbr_client.API_URL, params={"date_req": "01/02/2024"})
        save.assert_awaited_once_with("USD", Decimal("90.12"), target)
        self.assertEqual(result, dict(rate=Decimal("90.12"), rate_id=2))

    @patch("bot.get_offer_by_number")
    @patch("bot.delete_offer")
    async def test_delete_flow(self, delete, get_offer):
        get_offer.return_value = dict(number=2, supplier_name="Фирма")

        message = Mock(text="2", from_user=Mock(id=7), answer=AsyncMock())
        state = AsyncMock()
        await bot.delete_offer_choose(message, state)
        state.update_data.assert_awaited_with(number=2)
        state.set_state.assert_awaited_with(bot.DeleteForm.confirm)
        self.assertIn("Удалить КП №2", message.answer.await_args.args[0])

        confirm_message = Mock(from_user=Mock(id=7), answer=AsyncMock())
        confirm_state = AsyncMock()
        confirm_state.get_data.return_value = {"number": 2}
        await bot.delete_offer_confirm(confirm_message, confirm_state)
        delete.assert_awaited_once_with(7, 2)
        self.assertIn("удалено", confirm_message.answer.await_args.args[0])

    @patch("bot.get_offer_by_number")
    async def test_delete_unknown_number(self, get_offer):
        get_offer.return_value = None
        message = Mock(text="99", from_user=Mock(id=7), answer=AsyncMock())
        state = AsyncMock()
        await bot.delete_offer_choose(message, state)
        state.set_state.assert_not_awaited()
        self.assertIn("нет в вашем списке", message.answer.await_args.args[0])
    async def test_global_error_handler(self):
        message = Mock(answer=AsyncMock())
        event = Mock(
            exception=ConnectionError("Database unavailable"),
            update=Mock(message=message)
        )

        with self.assertLogs(level="ERROR"):
            result = await bot.handle_error(event)

        message.answer.assert_awaited_once_with(
            "⚠️ Временная ошибка. Попробуйте позже."
        )
        self.assertTrue(result)

    async def test_error_notification_failure(self):
        message = Mock(
            answer=AsyncMock(
                side_effect=ConnectionError("Network unavailable")
            )
        )
        event = Mock(
            exception=ConnectionError("Database unavailable"),
            update=Mock(message=message)
        )

        with self.assertLogs(level="ERROR"):
            result = await bot.handle_error(event)

        message.answer.assert_awaited_once()
        self.assertTrue(result)