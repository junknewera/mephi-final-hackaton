"""Дополнительная проверка назначения множителей по заголовкам. Без сумм."""

import logging
import os
import re
from functools import lru_cache
from threading import Lock

from . import grid_roles as roles
from .retrieval import Encoder

_LOCK = Lock()
_BARE_TIME = r"в (?:час|ч|минуту|день)"
_PRICE = re.compile(
    r"\b(?:цен[аы]|за|р|rub|(?:тариф|ставк|ставок|расценк|стоимост|оплат|сумм|руб)\w*)\b|[/₽]"
    rf"|^{_BARE_TIME}$"
)
_OTHER = re.compile(
    r"[%$€+*=№]|(?<!\w)\d+(?:[.,]\d+)?(?!\w)|\b(?:ндс|тыс|млн|млрд|валют|евро|доллар|скидок|скидк|"
    r"удерж|остат|сбор|коррект|коэффиц|план|факт|лимит|аванс|нацен|номер|код|артикул|шифр|"
    r"дата|индекс|usd|eur|cny|итого за этап|id|идентификатор|процент|миллион|миллиард|копеек|копейк)\w*"
)
_MEASURE = re.compile(rf"(?<!\w)({roles._UNIT})(?!\w)")
_QUANTITY = re.compile(
    rf"\b(?:{roles._COUNT}|{roles._TIME}|{roles._LABOR}|сколько|вес|масса)\b"
)
_COUNTED = re.compile(r"(?:(количество|кол|число|объем|сколько|всего) )?([а-я]{4,})")
_QUALIFIED = re.compile(
    r"^((?:(?:количество|кол|число|всего) )?)[а-я]{3,}(?:ые|ие|ых|их) (?=[а-я]+$)"
)
_PER_ITEM = re.compile(
    rf"(?P<rate>(?:{roles._RATE}|стоимость|оплата) )?"
    rf"(?P<money>{roles._RUBLES} )?(?:за |/ |(?=одного |одной ))"
    rf"(?P<one>{roles._ONE}|одно )(?P<item>[а-я]{{4,}})(?P<suffix> {roles._RUBLES})?"
)
_PROTOTYPES = (
    "Количество или объём в единицах измерения, трудоёмкость, часы работы",
    "Сколько единиц услуги выполнено или поставлено",
    "Цена за единицу, тариф или ставка за один час",
    "Сколько рублей стоит одна единица работы",
)


@lru_cache(maxsize=1)
def _load(path):
    return Encoder(path)


def _prefers(path: str, qty: str, price: str) -> bool | None:
    # Парный ранжирующий тест. Обе формулировки должны выбрать одну
    # расстановку. Вектор одной колонки никогда не назначает роль сам.
    encoder = None
    try:
        with _LOCK:
            encoder = _load(path)
            vectors, cut = encoder.embed([qty, price], list(_PROTOTYPES))
        if any(cut):
            return False
        delta = vectors[0] - vectors[1]
        return all(float(delta @ (vectors[j] - vectors[j + 2])) > 0 for j in (2, 3))
    except Exception:  # noqa: BLE001 - необязательный ONNX может быть недоступен
        logging.getLogger(__name__).warning("Недоступна проверка ролей колонок.")
        # Отсутствие весов отличается от отказа уже загруженной модели.
        return None if encoder is None else False


def _dimensions(text):
    # Сравниваем только явно заданные единицы. В частности, часовую цену
    # нельзя умножить на длительность в минутах без пересчёта.
    units = roles._ANY
    for m in _MEASURE.finditer(text):
        units = units & roles._units(m[0])
    return units


def _plural(word: str, item: str, one: str) -> bool:
    # Восстанавливаем форму единственного числа после «одной» и «одного».
    # Без этого указания одинаковые подписи сами по себе ничего не доказывают.
    if one == "одной " and item.endswith(("и", "ы")):
        item = item[:-1] + ("ю" if item.endswith("ии") else "у")
    elif one == "одного " and item.endswith("ия"):
        item = item[:-1] + "е"
    elif one == "одного " and item.endswith("а"):
        item = item[:-1]
    if word == item or len(item) < 4:
        return False
    if item.endswith(("ия", "ию", "ие")):
        return word in (
            item[:-1] + "й",
            item[:-1] + ("я" if item.endswith("е") else "и"),
        )
    if item.endswith(("ка", "ку")) and word.endswith(("ок", "ек")):
        return item[:-2] == word[:-2] and len(item) >= 6
    base = item[:-1]
    if item.endswith(("а", "у")):
        return len(base) >= 4 and (
            word in (base + "ы", base + "и") or (item.endswith("у") and word == base)
        )
    if item.endswith(("я", "ю")):
        return len(base) >= 4 and word in (base + "и", base + "ь")
    if item.endswith(("ь", "й")):
        return word in (base + "и", base + "ей", base + "ев")
    if item.endswith("ц"):
        return word in (item + "ы", item + "ев", item + "ов")
    ending = "ей" if item.endswith(("ж", "ш", "ч", "щ")) else "ов"
    return word in (item + "ы", item + "и", item + ending)


def _common_unit(qty: str, rate: re.Match[str]) -> bool:
    # Сопоставляем счётное слово целиком с единственным знаменателем ставки.
    count = _COUNTED.fullmatch(qty)
    if not count or _QUANTITY.fullmatch(count[2]):
        return False
    known = _MEASURE.search(qty) or _MEASURE.fullmatch(rate["item"])
    if known and not (roles._quantity(qty) & roles._units(rate["item"])):
        return False
    return _plural(count[2], rate["item"], rate["one"])


def _quantity(text: str) -> frozenset[str]:
    # Уточнение предмета между названием величины и единицей не меняет
    # размерность. Ограничиваем уточнения грамматикой строгого разбора.
    match = re.fullmatch(
        rf"({roles._COUNT}) {roles._SUBJECT} (?:в )?({roles._UNIT})", text
    )
    if match:
        return roles._quantity(f"{match[1]} {match[2]}")
    hours = re.fullmatch(rf"({roles._HOUR}) работы", text)
    return roles._quantity(hours[1] if hours else text)


def _measure_hint(text: str) -> frozenset[str]:
    # Уточнение после названия величины допустимо только при подтверждении
    # модели. Размерность всего заголовка проверяется отдельно.
    mass = rf"(?:{roles._UNITS['kg']}|{roles._UNITS['g']})"
    if re.fullmatch(rf"(?:масса|вес)(?: [а-я]+)? (?:в )?{mass}", text):
        return frozenset({"kg", "g"})
    if re.fullmatch(rf"[а-я]+(?:ано|ено) времени(?: (?:в )?{roles._UNIT})?", text):
        return roles._DURATION
    time = re.fullmatch(
        rf"(?:[а-я]+(?:ое|ее|ая|яя) )?({roles._TIME}|{roles._LABOR}|{roles._HOUR})"
        rf"(?: [а-я]{{3,}})?(?: (?:в )?{roles._UNIT})?",
        text,
    )
    return roles._quantity(time[1]) if time else frozenset()


def _description(text: str) -> bool:
    if roles._NAME.fullmatch(text):
        return True
    return bool(
        re.fullmatch(r"[а-я]{3,}(?:[ -][а-я]+)*", text)
        and not _PRICE.search(text)
        and not _QUANTITY.search(text)
        and not _MEASURE.search(text)
        and not re.search(r"\b(?:итого?|всего|к оплате|измерени\w*)\b", text)
    )


def corroborate(headings: list[str], name: int, amount: int) -> tuple[str, ...] | None:
    if (
        len(headings) != 4
        or name == amount
        or name not in range(4)
        or amount not in range(4)
    ):
        return None
    labels = [roles._normalize(t) for t in headings]
    if any(not t or _OTHER.search(t) for t in labels):
        return None
    if not roles._AMOUNT.fullmatch(labels[amount]) or not _description(labels[name]):
        return None
    q, p = (i for i in range(4) if i not in (name, amount))
    if _PRICE.search(labels[q]):
        q, p = p, q
    qty, price = labels[q], labels[p]
    if _PRICE.search(qty) or not _PRICE.search(price):
        return None
    if roles._AMOUNT.fullmatch(qty) or roles._AMOUNT.fullmatch(price):
        return None
    path = os.getenv("AUDIT_GRID_ENCODER")
    noun = _QUALIFIED.sub(r"\1", qty)
    needs_vote = noun != qty
    rate = roles._price(price)
    if re.fullmatch(r"за (?:одну )?ед(?:иницу)?", price):
        if roles._quantity(noun) != roles._ANY:
            return None
        needs_vote = True
    elif rate or re.fullmatch(_BARE_TIME, price):
        quantity = _quantity(noun)
        if not rate:
            if _dimensions(qty) == roles._ANY:
                return None
            rate = _dimensions(price)
            needs_vote = True
        # «За единицу» подтверждает явное число предметов только без
        # дополнительной конкретной размерности в ставке.
        if (
            rate == roles._ANY
            and re.search(rf"(?:за |/ ){roles._ONE}{roles._GENERIC}\b", price)
            and re.fullmatch(
                r"(?:количество|кол|число) [а-я]{4,}(?:ов|ев|ей|ий|ок|ек)", noun
            )
        ):
            quantity = roles._ANY
        if not quantity:
            quantity = _measure_hint(qty)
            needs_vote = True
        if not (quantity & rate & _dimensions(qty) & _dimensions(price)):
            return None
        # Без модели оставляем уже разобранные таблицы строгому infer_roles.
        if not path and roles._NAME.fullmatch(labels[name]) and roles._quantity(qty):
            return None
    else:
        per = _PER_ITEM.fullmatch(price)
        description = _QUALIFIED.sub(r"\1", labels[name])
        if not per or not _common_unit(noun, per) or _common_unit(description, per):
            return None
        # «За предмет» без цены и валюты требует подтверждения E5 даже
        # при согласованном множественном числе в соседнем заголовке.
        if not (per["rate"] or per["money"] or per["suffix"]):
            if not price.startswith("за "):
                return None
            needs_vote = True
    vote = _prefers(path, headings[q], headings[p]) if path else None
    if vote is False or (needs_vote and vote is not True):
        return None
    result = ["name"] * 4
    result[amount], result[q], result[p] = "amount", "quantity", "price"
    return tuple(result)
