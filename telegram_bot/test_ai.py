import os
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

import httpx

with patch.dict(os.environ, BOT_TOKEN="123456:mock"):
    import bot

from integrations.ollama import ask, AIError


class AITests(IsolatedAsyncioTestCase):
    @patch.dict(os.environ, OLLAMA_TOKEN="test")
    @patch("httpx.AsyncClient.post")
    async def test_request(self, post):
        post.return_value = httpx.Response(
            200, request=httpx.Request("POST", "https://example.org"),
            json={"choices": [{"message": {"content": "1. Поставка за 5 дней"}}]},
        )
        self.assertEqual(await ask("summary", "5 дней"), "• Поставка за 5 дней")
        payload = post.await_args.kwargs["json"]
        self.assertEqual(payload["reasoning_effort"], "none")
        self.assertIs(payload["stream"], False)
        with self.assertRaises(AIError):
            await ask("style", "7 дней")

    @patch("bot.ask", return_value="Ответ")
    @patch("bot.get_user_offers")
    async def test_actions(self, offers, model):
        offers.return_value = [
            dict(id=i, supplier_name="Фирма", price_rub=i * 100,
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
        model.reset_mock()
        message.text = "1 99"
        await bot.process_ai(message, state)
        model.assert_not_awaited()
