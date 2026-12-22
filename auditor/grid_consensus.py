"""Сверка нескольких чтений одной ячейки без доступа к другим числам."""

import logging
import re

from .documents import NUMBER
from .ocr_grid import _digits, _single_line


def lexeme(text):
    # Не принимаем двусмысленную запись дроби и произвольные разрывы цифр.
    if not text[:1].isascii() or not text[:1].isdigit() or not NUMBER.fullmatch(text):
        return None
    if re.search(r"[.,]\d{3,}$", text):
        return None
    return "".join(text.split()).replace(",", ".")


def _votes(texts):
    values = set()
    for raw in texts:
        text = raw.strip()
        if not text or text.isalpha():
            # Буквы сами по себе не считаются цифрами, замен по похожести нет.
            continue
        value = lexeme(text)
        if value is None:
            # В том числе знак, сомнительная пунктуация и смесь букв и цифр.
            return None
        values.add(value)
    return values.pop() if len(values) == 1 else None


def _confirm(model, images):
    from .ocr_reader import read_number

    return [read_number(model, im) for im in images]


def recover_number(primary, alternate, page_text, images, model):
    """Требуем подтверждения печатного значения и отсутствие другого чтения."""
    if not model or len(images) != 2 or len(primary) != 2 or len(alternate) != 2:
        return None
    readings = (*primary, *alternate)
    agreed = _votes([r.text for r in readings] + [page_text])
    if not agreed:
        return None
    # Второй проход по строке остаётся независимым от арифметики и PP-OCR.
    if not all(lexeme(r.text) == agreed for r in alternate):
        return None
    if not all(0 <= r.confidence <= 100 for r in alternate):
        return None
    if not any(r.confidence >= 80 for r in alternate) and lexeme(page_text) != agreed:
        return None
    if (
        not any(lexeme(r.text) == agreed for r in primary)
        and lexeme(page_text) != agreed
    ):
        return None
    if not all(
        _single_line(im) and _digits(im, value.text)
        for im, value in zip(images, alternate, strict=True)
    ):
        return None
    try:
        votes = _confirm(model, images)
    except Exception:  # noqa: BLE001 - необязательный движок не должен прервать проверку
        logging.getLogger(__name__).warning("Второй OCR не подтвердил ячейку.")
        return None
    if any(lexeme(text) != agreed or not 0 <= conf <= 1 for text, conf in votes):
        return None
    if max(conf for _, conf in votes) < 0.95:
        return None
    # Возвращаем реальный фрагмент, сохраняя исходную запись разделителей.
    return max(alternate, key=lambda r: r.confidence).text
