"""Подтверждение пропущенной на странице запятой по двум масштабам ячейки."""

import logging
import re

from .grid_consensus import _confirm, lexeme
from .ocr_grid import _digits, _single_line


def _decimal_ink(image, value):
    head = re.match(rb"P5\n(\d{1,5}) (\d{1,5})\n255\n", image)
    if not head:
        return False
    width, height = map(int, head.groups())
    data = image[head.end() :]
    if not width or not height or len(data) != width * height:
        return False
    paper = data[0]
    # _components внутри _digits рассчитывает на пустую рамку кропа.
    border = data[:width] + data[-width:] + data[::width] + data[width - 1 :: width]
    if paper < 128 or border.strip(bytes([paper])):
        return False
    if not _single_line(image) or not _digits(image, value):
        return False

    # Те же тёмные ядра, что в _digits. Порядок знаков уже задан чтением.
    ink = data.translate(bytes(2 * v < paper for v in range(256)))
    columns = [ink[x::width] for x in range(width)]
    projection = bytes(1 in column for column in columns)
    boxes = []
    for span in re.finditer(rb"\x01+", projection):
        group = columns[span.start() : span.end()]
        top = min(c.find(1) for c in group)
        bottom = max(c.rfind(1) for c in group) + 1
        boxes.append((top, bottom, len(group)))

    start, end, size = boxes.pop(value.index("."))
    top = min(a for a, _, _ in boxes)
    base = max(b for _, b, _ in boxes)
    height = base - top
    # Цифры занимают основную высоту строки. Разделитель узкий, внизу,
    # касается базовой линии с учётом округления при растеризации.
    return (
        all(3 * (b - a) >= 2 * height for a, b, _ in boxes)
        and 2 <= end - start <= height // 2
        and size <= end - start
        and top + height // 2 <= start < base
        and end >= base - 1
    )


def confirm_decimal(pair, crops, observed, model) -> str | None:
    """Вызывать после сверки с отдельным крупным рендером всей страницы."""
    if not model or not observed or len(pair) != 2 or len(crops) != 2:
        return None
    value = lexeme(pair[0].text)
    if not value or not all(
        80 <= r.confidence <= 100 and "," in r.text and lexeme(r.text) == value
        for r in pair
    ):
        return None

    # Сохраняем группировку исходной записи или слитное чтение всех цифр.
    # Отдельная запятая допустима только последним токеном страницы.
    spellings = {r.text.replace(",", "") for r in pair}
    spellings.add(value.replace(".", ""))
    if observed.removesuffix(" ,") not in spellings:
        return None
    if not all(_decimal_ink(image, value) for image in crops):
        return None
    try:
        votes = _confirm(model, crops)
    except Exception:  # noqa: BLE001 - необязательный движок может быть недоступен
        logging.getLogger(__name__).warning("Второй OCR не подтвердил запятую.")
        return None
    if len(votes) != 2 or not all(
        lexeme(text) == value and 0.95 <= score <= 1 for text, score in votes
    ):
        return None
    return max(pair, key=lambda r: r.confidence).text
