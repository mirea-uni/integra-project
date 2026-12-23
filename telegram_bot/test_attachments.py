import os
import json
from decimal import Decimal
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.fsm.storage.base import StorageKey
from io import BytesIO
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch
from zipfile import ZipFile

import httpx
from matplotlib.figure import Figure
from openpyxl import Workbook

with patch.dict(os.environ, BOT_TOKEN="123456:mock"):
    import bot

from integrations.attachments import DocumentError, extract_text, MAX_BYTES
from integrations.polza import parse_document


def samples():
    pdf = BytesIO()
    figure = Figure()
    figure.text(.1, .5, "Total 150 RUB")
    figure.savefig(pdf, format="pdf")
    yield "offer.PDF", pdf.getvalue()
    word = BytesIO()
    with ZipFile(word, "w") as archive:
        archive.writestr("word/document.xml", (
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body><w:tbl><w:tr><w:tc><w:p><w:r><w:t>Итого 150 RUB</w:t></w:r></w:p>'
            '</w:tc></w:tr></w:tbl></w:body></w:document>'
        ))
    yield "offer.docx", word.getvalue()
    excel = BytesIO()
    book = Workbook()
    book.active.append(["Итого", 150, "RUB"])
    book.save(excel)
    yield "offer.xlsx", excel.getvalue()


class AttachmentTests(IsolatedAsyncioTestCase):
    @patch("bot.save_offer")
    async def test_cancel_draft(self, save):
        state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=1, user_id=1))
        await state.set_state(bot.UploadForm.review)
        await state.update_data(price=Decimal("100"))
        await bot.cancel_offer(Mock(answer=AsyncMock()), state)
        self.assertEqual(await state.get_data(), {})
        self.assertIsNone(await state.get_state())
        save.assert_not_awaited()

    def test_unverified_fields_require_input(self):
        raw = json.dumps(dict(is_offer=True, price="15000", delivery="10 дней",
                              payment="аванс 50%", inn="7707083893"))
        self.assertEqual(parse_document(raw, "Итого 1 500,00 руб. Аванс 50%"),
                         {"is_offer": True, "payment": "аванс 50%"})
        self.assertFalse(parse_document('{"is_offer":false}', "Письмо")["is_offer"])

    @patch("bot.active_purchase", return_value="Офис")
    @patch.dict(os.environ, POLZA_API_KEY="test")
    @patch("integrations.polza.log_integration")
    @patch("httpx.AsyncClient.post")
    async def test_upload_to_api(self, post, log, purchase):
        post.return_value = httpx.Response(
            200, request=httpx.Request("POST", "https://example.org"),
            json={"choices": [{"message": {"content": json.dumps(
                dict(is_offer=True, price="150", currency="RUB", inn="7707083893")
            )}}]},
        )
        for name, data in samples():
            with self.subTest(name=name):
                message = Mock(answer=AsyncMock())
                message.document.file_name = name
                message.document.file_size = len(data)
                message.bot.download = AsyncMock(side_effect=lambda doc, destination, timeout: destination.write(data))
                state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=1, user_id=1))
                post.reset_mock()
                await bot.receive_document(message, state)
                post.assert_awaited_once()
                messages = post.await_args.kwargs["json"]["messages"]
                self.assertIn("supplier_name", messages[0]["content"])
                self.assertIn("150", messages[1]["content"])
                self.assertIn("ИНН", message.answer.await_args.args[0])
                self.assertEqual((await state.get_data())["price"], Decimal("150"))
                self.assertTrue(log.await_args.args[1].startswith("document:"))
                self.assertEqual(await state.get_state(), bot.UploadForm.value.state)

    @patch("bot.save_offer", return_value={"number": 7})
    @patch("bot.ensure_user", return_value=42)
    @patch("bot.get_rub_rate_info", return_value={"rate": Decimal("90"), "rate_id": 8})
    @patch("bot.find_company", return_value={"id": 13, "name": "Поставщик"})
    async def test_review_edit_and_save(self, company, rate, user, save):
        state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=1, user_id=1))
        msg = Mock(answer=AsyncMock())
        await state.update_data(inn="7707083893", price=Decimal("100"), currency="USD",
                                payment="аванс", delivery=None, purchase_name="Офис")
        await bot.review_upload(msg, state)
        self.assertEqual((await state.get_data())["field"], "delivery")
        msg.text = "5 дней"
        await bot.update_upload(msg, state)
        self.assertEqual(await state.get_state(), bot.UploadForm.review.state)
        await bot.edit_upload(msg, state)
        msg.text = "💰 Цена"
        await bot.select_upload_field(msg, state)
        msg.text = "120,50"
        await bot.update_upload(msg, state)
        save.assert_not_awaited()
        await bot.confirm_upload(msg, state)
        save.assert_awaited_once_with(user_id=42, supplier_id=13, rate_id=8,
            price=Decimal("120.50"), currency="USD", price_rub=Decimal("10845.00"),
            delivery="5 дней", payment="аванс", purchase_name="Офис")
        self.assertIsNone(await state.get_state())

    @patch("bot.ask")
    async def test_reject_large_before_download(self, ask):
        msg = Mock(answer=AsyncMock())
        msg.document.file_name = "offer.pdf"
        msg.document.file_size = MAX_BYTES + 1
        state = AsyncMock()
        await bot.receive_document(msg, state)
        msg.bot.download.assert_not_called()
        ask.assert_not_awaited()
        state.clear.assert_not_awaited()

    def test_invalid_files(self):
        for name in ("bad.docx", "bad.xlsx", "bad.exe"):
            with self.assertRaises(DocumentError):
                extract_text(name, b"bad")
        pdf = BytesIO()
        Figure().savefig(pdf, format="pdf")
        with self.assertRaisesRegex(DocumentError, "Текст не найден"):
            extract_text("scan.pdf", pdf.getvalue())
