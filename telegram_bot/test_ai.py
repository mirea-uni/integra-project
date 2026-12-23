import os
from unittest import IsolatedAsyncioTestCase
from unittest.mock import ANY, AsyncMock, Mock, patch

import httpx

with patch.dict(os.environ, BOT_TOKEN="123456:mock"):
    import bot

from integrations.polza import ask, AIError


class AITests(IsolatedAsyncioTestCase):
    @patch.dict(os.environ, POLZA_API_KEY="test", POLZA_MODEL="")
    @patch("integrations.polza.log_integration")
    @patch("httpx.AsyncClient.post")
    async def test_request(self, post, log):
        post.return_value = httpx.Response(
            200, request=httpx.Request("POST", "https://example.org"),
            json={"choices": [{"message": {"content": "1. Поставка за 5 дней"}}]},
        )
        self.assertEqual(await ask("summary", "5 дней"), "• Поставка за 5 дней")
        log.assert_awaited_once_with("polza", "summary: 6 симв.", "success", None, ANY)
        self.assertGreaterEqual(log.await_args.args[4], 0)
        payload = post.await_args.kwargs["json"]
        self.assertEqual(post.await_args.args[0], "https://polza.ai/api/v1/chat/completions")
        self.assertEqual(post.await_args.kwargs["headers"]["Authorization"], "Bearer test")
        self.assertEqual(payload["model"], "openai/gpt-4.1-mini")
        self.assertNotIn("reasoning_effort", payload)
        self.assertIs(payload["stream"], False)
        with self.assertRaises(AIError):
            await ask("style", "7 дней")
        self.assertEqual(log.await_args.args[:3], ("polza", "style: 6 симв.", "error"))
        post.side_effect = httpx.ReadTimeout("x" * 400)
        os.environ["POLZA_MODEL"] = "provider/custom"
        with self.assertRaises(AIError):
            await ask("term", "аванс")
        self.assertEqual(post.await_args.kwargs["json"]["model"], "provider/custom")
        log.assert_awaited_with("polza", "term: 5 симв.", "error", "x" * 300, ANY)
        self.assertGreaterEqual(log.await_args.args[4], 0)
        self.assertEqual(log.await_count, 3)

    @patch("bot.ask", return_value="Ответ")
    @patch("bot.get_user_offers")
    async def test_actions(self, offers, model):
        offers.return_value = [
            dict(id=i, number=i, supplier_name="Фирма", price_rub=i * 100,
                 supplier_status="LIQUIDATING" if i == 1 else "ACTIVE",
                 supplier_opf="ООО", supplier_okved="62.01",
                 supplier_region="Москва" if i == 1 else None,
                 supplier_reg_date="2020-05-01",
                 delivery="завтра", payment="аванс") for i in (1, 2)
        ]
        for mode, text in [("style", "№1"), ("summary", "текст"),
                           ("term", "аванс"), ("compare", "1 2")]:
            message = Mock(text=text, answer=AsyncMock())
            state = AsyncMock()
            state.get_data.return_value = {"mode": mode}
            await bot.process_ai(message, state)
            self.assertEqual(model.await_args.args[0], mode)
            state.clear.assert_awaited_once()
        self.assertIn("100.00 ₽", message.answer.await_args_list[0].args[0])
        self.assertNotIn("Фирма", model.await_args.args[1])
        source = model.await_args.args[1]
        self.assertEqual(source.count("Сведения об организации"), 2)
        for value in ("КП А дешевле", "в процессе ликвидации", "действует",
                      "ООО", "62.01", "2020-05-01", "Москва", "Регион: нет данных"):
            self.assertIn(value, source)
        model.reset_mock()
        message.text = "1 99"
        await bot.process_ai(message, state)
        model.assert_not_awaited()

    @patch.dict(os.environ, POLZA_API_KEY="test")
    @patch("integrations.polza.log_integration")
    @patch("httpx.AsyncClient.post")
    async def test_number_normalization(self, post, log):
        post.return_value = httpx.Response(
            200, request=httpx.Request("POST", "https://example.org"),
            json={"choices": [{"message": {"content": "30 000 ₽"}}]},
        )
        self.assertEqual(await ask("compare", "30000.00 ₽"), "30 000 ₽")

        post.return_value = httpx.Response(
            200, request=httpx.Request("POST", "https://example.org"),
            json={"choices": [{"message": {"content": "30001 ₽"}}]},
        )
        with self.assertRaises(AIError):
            await ask("compare", "30000.00 ₽")
