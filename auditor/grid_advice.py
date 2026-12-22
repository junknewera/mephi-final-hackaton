"""Проверка двух независимых представлений колонок одной таблицы."""

import re
from dataclasses import dataclass

from . import grid_roles
from .grid_semantics import _dimensions
from .grid_total import is_table_total
from .ocr_structure import _MODIFIER
from .rules_core import normalize

_FORBIDDEN = re.compile(
    r"[+*=№]|\b(?:код|артикул|лимит|дата|процент\w*|индекс|номер|курс)\b"
)


@dataclass(frozen=True)
class Advice:
    roles: tuple
    scope: bool

    @classmethod
    def accept(cls, votes, headers, name, amount, footer, names):
        if len(votes) != 2 or any(not v or v.get("error") for v in votes):
            return None
        roles = tuple(votes[0].get("roles") or ())
        if len(roles) != 4 or set(roles) != {"name", "quantity", "price", "amount"}:
            return None
        if roles != tuple(votes[1].get("roles") or ()):
            return None
        if roles[name - 1] != "name" or roles[amount - 1] != "amount":
            return None
        clean = [grid_roles._normalize(h) for h in headers]
        if len(clean) != 4 or any(
            not h or _FORBIDDEN.search(h) or _MODIFIER.search(h) for h in clean
        ):
            return None
        if not grid_roles._AMOUNT.fullmatch(clean[amount - 1]):
            return None
        qty, price = (clean[roles.index(t)] for t in ("quantity", "price"))
        if grid_roles._price(qty) or grid_roles._quantity(price):
            return None
        if not (_dimensions(qty) & _dimensions(price)):
            return None
        if any(grid_roles._AMOUNT.fullmatch(h) for h in (qty, price)):
            return None
        scope = (
            all(v.get("footer") == "total" for v in votes)
            and is_table_total(footer)
            and not subset(normalize(footer), names)
        )
        return cls(roles, scope)


def subset(caption, names):
    # Если подпись буквально выделяет одну позицию среди разных, не суммируем.
    subject = re.split(r"\b(?:по|за|на)\b", caption)[-1]
    stems = {t[:-1] for t in re.findall("[а-я]{5,}", subject)}
    matches = [any(s in normalize(name) for s in stems) for name in names]
    return any(matches) and not all(matches)
