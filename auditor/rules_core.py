"""Общие типы и форматы значений для локальных проверок."""

import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from auditor.documents import parse_number

CENT = Decimal("0.01")
RUBLES = r"(?:₽|руб(?:\.|лей|ля)?|р\.|rub)"
DASHES = str.maketrans("−–—‑", "----")


def clean(value):
    return " ".join(value.translate(DASHES).split())


def normalize(value):
    return clean(value).casefold().replace("ё", "е")


def round_money(value):
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def money(value):
    value = normalize(value)
    value = re.sub(rf"\s*{RUBLES}$", "", value).strip()
    # Запятая или точка как разделитель групп допустима, когда видна
    # десятичная часть либо присутствуют хотя бы две группы тысяч.
    for grouping, decimal in ((".", ","), (",", ".")):
        group = re.escape(grouping)
        point = re.escape(decimal)
        if re.fullmatch(
            rf"[+-]?[0-9]{{1,3}}(?:{group}[0-9]{{3}})+{point}[0-9]{{1,2}}"
            rf"|[+-]?[0-9]{{1,3}}(?:{group}[0-9]{{3}}){{2,}}",
            value,
        ):
            value = value.replace(grouping, "")
            break
    if not re.fullmatch(
        r"[+-]?(?:[0-9]{1,3}(?: [0-9]{3})+|[0-9]+)(?:[,.][0-9]{1,2})?",
        value,
    ):
        raise ValueError("Ожидается однозначная сумма в рублях с точностью до копейки")
    result = parse_number(value)
    if result < 0:
        raise ValueError("Отрицательная сумма требует отдельной проверки")
    return round_money(result)


def numeric_money(value):
    number = parse_number(value)
    if number != round_money(number):
        raise ValueError("Сумма в ячейке содержит доли копейки")
    return round_money(number)


def show_money(value):
    return f"{value:,.2f}".replace(",", " ").replace(".", ",") + " руб."


@dataclass(frozen=True)
class Field:
    value: object = None
    refs: tuple[str, ...] = ()
    issue: str = ""
    absent: bool = False

    def __bool__(self):
        return not self.issue and self.value is not None


def refs_for(*fields):
    return list(dict.fromkeys(ref for field in fields for ref in field.refs))
