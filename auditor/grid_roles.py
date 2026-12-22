"""Роли четырёх столбцов рублёвой калькуляции по подписям и геометрии."""

import re


def _normalize(text: str) -> str:
    text = text.casefold().replace("ё", "е").replace("²", "2").replace("³", "3")
    text = re.sub(r"[‐‑–]", "-", text)
    text = re.sub(r"\bкол\.?\s*(?:-\s*)?во\b", "количество", text)
    text = re.sub(r"\b(чел(?:овеко)?|нормо)\.?[- ]*ч", r"\1-ч", text)
    text = re.sub(r"[.,()]", " ", text).replace("/", " / ").replace("₽", " ₽ ")
    return " ".join(text.split()).rstrip(":").rstrip()


_SUBJECT = (
    r"(?:работ[ыа]?(?: (?:/ |и )?услуг[аи]?)?|услуг[аи]?|товар(?:а|ов)?|"
    r"(?:выполняемых|выполненных) работ|(?:оказываемых|оказанных) услуг|"
    r"операци[ий]|позици[ий]|задач[и]?|ресурс(?:а|ов)|материал(?:а|ов)|"
    r"продукции|расходов|затрат|статьи (?:расходов|затрат))"
)
_NAME = re.compile(
    rf"(?:наименование|название|описание|вид|содержание|тип|перечень)(?: {_SUBJECT})?"
    r"|работ[аы](?: (?:/ |и )?услуг[аи])?|услуг[аи]|товар|задача|операция|позиция|"
    r"ресурс|материал|статья (?:расходов|затрат)|предмет закупки|номенклатура|этап работ"
)
_RUBLES = r"(?:в )?(?:руб(?:ль|ля|ли|лей|лях)?|р|₽|rub)"
_RATE = r"(?:(?:единичная )?(?:цена|расценка)|тариф|ставка)"
_HOURLY = r"(?:(?:по)?часовая (?:ставка|оплата|расценка|цена)|(?:по)?часовой тариф)"
_PER = r"(?:/ |за |в (?=час\b|ч\b|минуту\b|день\b))"
_ONE = r"(?:1 |одну |один |одной |одного )?"
_COUNT = r"(?:количество|кол|число|объем(?: работ| услуг)?)"
_TIME = r"(?:время(?: работы)?|затраты времени|продолжительность|длительность)"
_LABOR = r"(?:трудоемкость|трудозатраты)(?: работ| работы)?"

# Совместимость проверяется без пересчёта единиц. «Час» может уточняться
# как человеко-час или нормо-час, но эти уточнения не взаимозаменяемы.
_HOUR = r"ч(?:ас(?:а|ов|ы|у|ах)?)?"
_UNITS = {
    "hour": _HOUR,
    "person": rf"чел(?:овеко)?-{_HOUR}",
    "standard": rf"нормо-{_HOUR}",
    "minute": r"мин(?:ут(?:а|у|ы|ах)?)?",
    "day": r"день|дня|дней|дни|днях",
    "piece": r"шт(?:ук(?:а|и|у|ах)?)?",
    "kg": r"кг|килограмм(?:а|ов|ах)?",
    "g": r"г|грамм(?:а|ов|ах)?",
    "m": r"м|метр(?:а|ов|ах)?",
    "m2": r"м2|кв м",
    "m3": r"м3|куб м",
    "litre": r"л|литр(?:а|ов|ах)?",
}
_ANY = frozenset(_UNITS)
_HOURS = frozenset({"hour", "person", "standard"})
_DURATION = _HOURS | {"minute", "day"}
_GENERIC = r"ед(?:иниц(?:а|ы|у|ах)?)?"
_UNIT = "(?:" + "|".join([_GENERIC, *_UNITS.values()]) + ")"


def _units(unit: str | None) -> frozenset[str]:
    if not unit or re.fullmatch(_GENERIC, unit):
        return _ANY
    for key, pattern in _UNITS.items():
        if re.fullmatch(pattern, unit):
            return _HOURS if key == "hour" else frozenset({key})
    return frozenset()


def _quantity(text: str) -> frozenset[str]:
    if re.fullmatch(r"(?:отработано|затрачено|потрачено) часов", text):
        return _HOURS
    measure = re.fullmatch(rf"(?:всего )?({_UNIT})(?: ({_UNIT}))?", text)
    if measure and measure[1] != "единица":
        return _units(measure[1]) & _units(measure[2])
    match = re.fullmatch(
        rf"(?P<head>{_COUNT}|{_TIME}|{_LABOR})(?: (?:в )?(?P<unit>{_UNIT}))?"
        rf"(?: (?P<repeat>{_UNIT}))?",
        text,
    )
    if not match:
        return frozenset()
    units = _units(match["unit"]) & _units(match["repeat"])
    if re.fullmatch(_TIME, match["head"]):
        return units & _DURATION
    if re.fullmatch(_LABOR, match["head"]):
        return units & _HOURS
    return units


def _price(text: str) -> frozenset[str]:
    # Размерность может быть указана и словами, и после знака валюты.
    suffix = re.search(rf"(?:^| ){_RUBLES}(?: {_PER}{_ONE}(?P<unit>{_UNIT}))?$", text)
    units = _ANY
    if suffix:
        units = _units(suffix["unit"])
        text = text[: suffix.start()]
        if suffix["unit"] and text in {"", "стоимость", "оплата", "сумма"}:
            return units
        short = re.fullmatch(rf"{_PER}{_ONE}({_UNIT})", text)
        if short:
            return units & _units(short[1])
    if re.fullmatch(_HOURLY, text):
        return units & _HOURS
    if re.fullmatch(_RATE, text):
        return units
    match = re.fullmatch(
        rf"(?:(?:{_RATE}|стоимость|оплата) {_PER}?|сумма {_PER})"
        rf"{_ONE}(?P<unit>{_UNIT})(?: работы)?",
        text,
    )
    return units & _units(match["unit"]) if match else frozenset()


_TOTAL_WORD = r"(?:итого?|всего)"
_TOTAL_ADJ = r"(?:общая|итоговая|суммарная|полная)"
_TOTAL_MONEY = rf"{_TOTAL_ADJ} (?:сумма|стоимость)"
_MONEY_SUBJECT = (
    r"(?:работы?|услуги?|выполненных работ|оказанных услуг|товар(?:а|ов)|"
    r"операции|позиции|строки|затрат|расходов)"
)
_ROW = r"по (?:строке|позиции|операции|работе|услуге)"
# У начисления допускаем только уточнение строки и рубли. Обороты
# «за ...» и «на ...» могут обозначать ставку или базу начисления.
_ACCRUAL = (
    rf"(?:{_TOTAL_WORD} )?начислено|начислено всего|начислени[ея]"
    rf"|начисленная сумма|(?:{_TOTAL_ADJ} )?сумма начислени[яй]"
    rf"|(?:(?:сумма|{_TOTAL_WORD}) )?к начислению"
)
_AMOUNT = re.compile(
    rf"(?:(?:{_TOTAL_WORD}|(?:{_TOTAL_MONEY}|сумма|стоимость)(?: {_MONEY_SUBJECT}| всего)?)"
    rf"(?: {_ROW}| к оплате)?|к оплате|(?:{_ACCRUAL})(?: {_ROW})?)(?: {_RUBLES})?"
)
_SCOPE = (
    r"(?:по (?:всей )?(?:смете|калькуляции|ведомости|спецификации|заявке|таблице)"
    r"|по (?:всему )?(?:договору|документу|расчету|контракту|счету|акту|бюджету|отчету)"
    r"|по всем (?:позициям|строкам|работам|услугам))"
)
_GRAND_TOTAL = re.compile(
    rf"(?:(?:{_TOTAL_WORD}|общий итог|{_TOTAL_MONEY}(?: (?:всех )?(?:работ|услуг))?)"
    rf"(?: {_SCOPE})?(?: к оплате)?"
    rf"|(?:сумма |{_TOTAL_WORD} )?к оплате(?: {_SCOPE})?)(?: {_RUBLES})?"
)


def is_grand_total(label: str) -> bool:
    """Распознаёт полную подпись общего итога без поправок и подытогов."""
    return bool(_GRAND_TOTAL.fullmatch(_normalize(label)))


def infer_roles(headings: list[str], *, name_col: int, amount_col: int) -> tuple[str, ...] | None:
    """Индексы с нуля задают текст и единственное число последней строки."""
    if len(headings) != 4 or name_col == amount_col:
        return None
    if name_col not in range(4) or amount_col not in range(4):
        return None
    labels = [_normalize(text) for text in headings]
    if not _NAME.fullmatch(labels[name_col]) or not _AMOUNT.fullmatch(labels[amount_col]):
        return None

    i, j = (k for k in range(4) if k not in (name_col, amount_col))
    matches = []
    for quantity, price in ((i, j), (j, i)):
        if _quantity(labels[quantity]) & _price(labels[price]):
            roles = ["name"] * 4
            roles[amount_col] = "amount"
            roles[quantity] = "quantity"
            roles[price] = "price"
            matches.append(tuple(roles))
    return matches[0] if len(matches) == 1 else None
