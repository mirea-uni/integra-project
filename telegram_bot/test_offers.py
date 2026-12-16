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
            patch.object(bot, "save_offer", return_value=3) as save,
            self.assertRaisesRegex(RuntimeError, "send failed"),
        ):
            await bot.get_payment(message, state)
        save.assert_awaited_once()
        state.clear.assert_awaited_once()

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
