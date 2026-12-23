from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from defusedxml.ElementTree import fromstring
from openpyxl import load_workbook
from pypdf import PdfReader


MAX_BYTES = 5 * 1024 * 1024
MAX_TEXT = 30000
WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class DocumentError(Exception):
    pass


def check_file(name, size):
    suffix = Path(name or "").suffix.lower()
    if suffix not in {".pdf", ".docx", ".xlsx"}:
        raise DocumentError("Поддерживаются только PDF, DOCX и XLSX.")
    if size and size > MAX_BYTES:
        raise DocumentError("Файл больше 5 МБ.")
    return suffix


def _lines(stream, suffix):
    if suffix == ".pdf":
        pdf = PdfReader(stream)
        if pdf.is_encrypted:
            raise DocumentError("Снимите пароль с PDF перед загрузкой.")
        if len(pdf.pages) > 50:
            raise DocumentError("В PDF больше 50 страниц. Пришлите только страницы с КП.")
        for page in pdf.pages:
            text = page.extract_text().strip()
            if not text and "/Resources" in page and "/XObject" in page["/Resources"] and page["/Resources"]["/XObject"]:
                raise DocumentError("В PDF есть страницы без текста. Распознайте скан и повторите загрузку.")
            yield text
        return

    with ZipFile(stream) as archive:
        if sum(item.file_size for item in archive.infolist()) > 32 * 1024 * 1024:
            raise DocumentError("Документ слишком большой после распаковки.")
        if suffix == ".docx":
            root = fromstring(archive.read("word/document.xml"))
            for paragraph in root.iter(WORD + "p"):
                yield "".join(node.text or "" for node in paragraph.iter(WORD + "t"))
            return

    book = load_workbook(stream, read_only=True, data_only=True, keep_links=False)
    try:
        for sheet in book.worksheets:
            if sheet.sheet_state != "visible":
                continue
            if (sheet.max_row or 0) * (sheet.max_column or 0) > 500000:
                raise DocumentError("Слишком большая таблица. Пришлите только строки с КП.")
            first = True
            for row in sheet.iter_rows(values_only=True):
                line = "\t".join("" if value is None else str(value) for value in row).strip()
                if line:
                    if first:
                        yield f"Лист: {sheet.title}"
                        first = False
                    yield line
    finally:
        book.close()


def extract_text(name, data):
    suffix = check_file(name, len(data))
    lines = []
    length = 0
    try:
        for line in _lines(BytesIO(data), suffix):
            line = line.strip()
            if line:
                length += len(line) + bool(lines)
                if length > MAX_TEXT:
                    raise DocumentError("В документе больше 30 000 символов. Пришлите фрагмент КП.")
                lines.append(line)
    except DocumentError:
        raise
    except Exception as exc:
        raise DocumentError("Не удалось прочитать файл. Проверьте формат и защиту паролем.") from exc
    if not lines:
        raise DocumentError("Текст не найден. Для сканов сначала выполните распознавание текста.")
    return "\n".join(lines)
