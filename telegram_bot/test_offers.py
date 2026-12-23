import os
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

import httpx

with patch.dict(os.environ, BOT_TOKEN="123456:mock"):
    import bot

from integrations import cbr_client, dadata_client
from integrations.dates import MOSCOW


class OfferTests(IsolatedAsyncioTestCase):
    async def test_exact_price_input(self):
        state = AsyncMock()
        message = Mock(answer=AsyncMock())
        for invalid in ("0", "-1", "NaN", "1e90", "0,001", "1 00"):
            message.text = invalid
            await bot.get_price(message, state)
        state.update_data.assert_not_awaited()
        message.text = "90 071 992 547 409 931,01"
        await bot.get_price(message, state)
        state.update_data.assert_awaited_once_with(price=Decimal("90071992547409931.01"))

    @patch("integrations.dadata_client.get_supplier_by_inn")
    async def test_fresh_supplier_cache_both_timestamp_types(self, lookup):
        for updated in (datetime.now(timezone.utc), datetime.now(MOSCOW).replace(tzinfo=None)):
            lookup.return_value = {"id": 1, "updated_at": updated}
            with patch("httpx.AsyncClient.post") as post:
                company = await dadata_client.find_company("7707083893")
                self.assertEqual(company["id"], 1)
                post.assert_not_awaited()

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

    @patch("bot.ensure_user", return_value=7)
    @patch("bot.save_offer", return_value={"number": 2})
    @patch("bot.get_rub_rate_info")
    async def test_foreign_price_and_cached_rate_notice(self, rate, save, ensure):
        state = AsyncMock()
        state.get_data.return_value = dict(price=Decimal("10.01"), currency="USD", supplier_id=1,
                                           delivery="today", payment="cash")
        rate.return_value = dict(rate=Decimal("90.1234"), rate_id=5,
                                 rate_date=date(2026, 12, 20), fallback=True)
        message = Mock(text="cash", answer=AsyncMock())
        await bot.get_payment(message, state)
        self.assertEqual(save.await_args.kwargs["price_rub"], Decimal("902.14"))
        self.assertEqual(save.await_args.kwargs["rate_id"], 5)
        text = message.answer.await_args.args[0]
        self.assertIn("20.12.2026", text)
        self.assertIn("курс из базы", text)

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
        self.assertEqual(result, dict(rate=Decimal("90.12"), rate_id=2, rate_date=target))

    @patch("integrations.cbr_client.log_integration")
    @patch("httpx.AsyncClient.get", side_effect=httpx.ReadTimeout("timeout"))
    @patch("integrations.cbr_client.get_latest_rate")
    async def test_current_rate_refresh_and_fallback(self, lookup, get, log):
        today = datetime.now(MOSCOW).date()
        cached = dict(id=1, rate=Decimal("70"), rate_date=today)
        lookup.return_value = cached
        self.assertEqual(await cbr_client.get_rub_rate("USD"), Decimal("70"))
        get.assert_not_awaited()
        cached["rate_date"] = today - timedelta(days=1)
        info = await cbr_client.get_rub_rate_info("USD")
        get.assert_awaited_once()
        self.assertTrue(info["fallback"])
        self.assertEqual(info["rate_date"], cached["rate_date"])
        cached["rate_date"] = today - timedelta(days=15)
        self.assertIsNone(await cbr_client.get_rub_rate_info("USD"))

    @patch("bot.get_user_offers")
    async def test_search_name_inn_and_moscow_date(self, offers):
        offer = dict(number=2, supplier_name="ООО Полюс", supplier_inn="0123456789",
                     price=100, currency="RUB", price_rub=100, delivery="день", payment="аванс",
                     created_at=datetime(2026, 1, 1, 22, tzinfo=timezone.utc))
        offers.return_value = [offer, dict(offer, number=3, supplier_name="Юг", supplier_inn="123")]
        message = Mock(from_user=Mock(id=7), answer=AsyncMock())
        state = AsyncMock()
        for query in ("полЮ", " 0123456789 "):
            message.text = query
            await bot.search_offers(message, state)
            offers.assert_awaited_with(7)
            text = message.answer.await_args.args[0]
            self.assertIn("№2 · 02.01.2026", text)
            self.assertNotIn("Юг", text)
        self.assertEqual(state.clear.await_count, 2)

    @patch("bot.get_offer_by_number")
    async def test_supplier_card(self, lookup):
        lookup.return_value = dict(supplier_name="Полюс", supplier_inn="0123456789",
                                   supplier_status="ACTIVE", supplier_okved=None,
                                   supplier_reg_date=None, supplier_director=None,
                                   supplier_region="Москва", supplier_updated_at=datetime(2026, 1, 1))
        message = Mock(text="№2", from_user=Mock(id=7), answer=AsyncMock())
        state = AsyncMock()
        await bot.show_supplier(message, state)
        lookup.assert_awaited_once_with(7, 2)
        text = message.answer.await_args.args[0]
        for field in ("Полюс", "0123456789", "действует", "Москва", "нет данных", "01.01.2026"):
            self.assertIn(field, text)
        state.clear.assert_awaited_once()

    @patch("bot.restore_offer", side_effect=[False, True])
    @patch("bot.get_user_offers")
    async def test_trash_retry_and_restore(self, offers, restore):
        offers.return_value = [dict(number=5, supplier_name="Полюс", price_rub=100)]
        message = Mock(from_user=Mock(id=7), answer=AsyncMock())
        state = AsyncMock()
        await bot.show_trash(message, state)
        offers.assert_awaited_once_with(7, deleted=True)
        state.set_state.assert_awaited_once_with(bot.BrowseForm.restore)
        state.clear.reset_mock()
        message.text = "9999999999"
        await bot.restore_from_trash(message, state)
        restore.assert_not_awaited()
        message.text = "6"
        await bot.restore_from_trash(message, state)
        state.clear.assert_not_awaited()
        message.text = "№5"
        await bot.restore_from_trash(message, state)
        restore.assert_awaited_with(7, 5)
        state.clear.assert_awaited_once()
        self.assertIn("№5 восстановлено", message.answer.await_args.args[0])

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
    async def test_connection_restored(self):
        from datetime import datetime, timezone, timedelta

        now = datetime.now(timezone.utc)
        message = Mock(
            date=now - timedelta(seconds=30),
            chat=Mock(id=7),
            answer=AsyncMock()
        )
        handler = AsyncMock()

        with (
            patch.object(bot, "connection_lost_at",
                         now - timedelta(minutes=1)),
            patch.object(bot, "connection_restored_at", now),
            patch.object(bot, "notified_chats", set()),
        ):
            middleware = bot.ConnectionMiddleware()

            await middleware(handler, message, {})
            await middleware(handler, message, {})

            message.answer.assert_awaited_once()
            self.assertIn(
                "Связь восстановлена!",
                message.answer.await_args.args[0]
            )
            self.assertEqual(handler.await_count, 2)
