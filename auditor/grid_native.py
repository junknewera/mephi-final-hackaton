"""Дополнительные подтверждения из исходного растра без пересчёта значений."""

import logging
import re

from .grid_consensus import lexeme
from .grid_decimal import _decimal_ink


def native_decimal(pair, crops, small, large, native, native_reads, model):
    if not model or len(crops) != 2 or len(pair) != 2 or len(native_reads) != 2:
        return None
    value = lexeme(pair[0].text)
    if not value or not re.fullmatch(r"[0-9]+\.[0-9]{1,2}", value):
        return None
    if not all(
        80 <= r.confidence <= 100 and "," in r.text and lexeme(r.text) == value
        for r in (*pair, *native_reads)
    ):
        return None
    # Для всей страницы допускается только удаление разделителя. Никаких
    # дополнительных цифр, единиц, букв или знаков математических операций.
    compact = value.replace(".", "")
    if small.removesuffix(" ,") != compact or not (
        lexeme(large) == value or large.removesuffix(" ,") == compact
    ):
        return None
    images = (*crops, native)
    if not all(_decimal_ink(image, value) for image in images):
        return None
    try:
        from .ocr_reader import read_symbols

        for image in images:
            symbols = read_symbols(model, image)
            if "".join(c for c, _ in symbols) != value.replace(".", ","):
                return None
            if any(not (0 < p <= 1) or (ch != "," and p < 0.95) for ch, p in symbols):
                return None
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).warning("Нет подтверждения на исходном растре.")
        return None
    return pair[0].text


def separator_token(words, box, image, value):
    """Токен OCR лежит внутри числа и совпадает с контуром разделителя."""
    if len(words) != 2 or not value or "." not in value:
        return None
    number, mark = words
    if number[0] != value.replace(".", "") or not (
        len(mark[0]) == 1 and mark[0].isalpha() and 0 <= mark[5] < 50
    ):
        return None
    if not (
        number[1] < mark[1] < mark[2] < number[2]
        and number[3] < mark[3] < number[4] <= mark[4]
    ):
        return None
    if not _decimal_ink(image, value):
        return None
    x, y, u, v = box
    width = u - x
    _, dims, _, body = image.split(b"\n", 3)
    if list(map(int, dims.split())) != [width, v - y]:
        return None
    ink = body.translate(bytes(2 * c < body[0] for c in range(256)))
    projection = bytes(1 in ink[col::width] for col in range(width))
    core = list(re.finditer(rb"\x01+", projection))
    if len(core) != len(value):
        return None
    i, j = core[value.index(".")].span()
    columns = [ink[c::width] for c in range(i, j)]
    top = min(c.find(1) for c in columns)
    bottom = max(c.rfind(1) for c in columns) + 1
    if any(
        abs(a - b) > 1
        for a, b in zip((x + i, x + j, y + top, y + bottom), mark[1:5], strict=True)
    ):
        return None
    return number[0]
