"""Расчёт одной явно размеченной калькуляции с адресами исходных ячеек."""

import re
from dataclasses import dataclass, field
from decimal import Decimal

from auditor.documents import NUMBER, Fragment, parse_number
from auditor.grid_total import (
    COUNT_TOTAL,
    can_compare_amount,
    covers_items,
    is_table_total,
)
from auditor.rules_core import (
    RUBLES,
    Field,
    money,
    normalize,
    numeric_money,
    refs_for,
    round_money,
)
from auditor.rules_fields import RUBLE_CURRENCIES, TOTAL_SCOPE, fallback
from auditor.rules_tasks_extract import WORK_CODE

HEADERS = {
    "name": r"(?:наименование|название)(?: (?:работ[аы]?|услуг|товара|позиции|расходов))?"
    r"|статья (?:затрат|расходов)|работ[аы]|вид работ[ы]?|услуга|задача",
    "quantity": r"(?:количество|кол\.|кол[-. ]?во)(?: часов)?|объем(?: работ)?|часы|трудозатраты|трудоемкость|время|затраты времени",
    "price": r"(?:цена|стоимость) (?:единицы|часа)|цена|расценка|(?:(?:по)?часов(?:ой|ая) )?(?:тариф|ставка)",
    "amount": r"(?:(?:заявленная|итоговая|общая|полная) )?(?:сумма|стоимость)(?: (?:по )?(?:позиции|работ[аы]?|работе|строке|услуг))?|итого|всего|итог|к оплате",
}
RUBLES_UNIT = r"(?:в )?(?:(?:тыс\.? )?руб(?:\.|лей|ля|ль|лях|ли)?|₽|р\.|rub)"
HOURS_UNIT = r"(?:чел(?:овеко)?[. -]*|нормо[ -]*)?ч(?:ас(?:а|ов|ы)?)?\.?|h"
GENERIC_UNIT = r"ед(?:иниц(?:[аыуе]|ей|ах|ам(?:и)?)?)?\.?"
PIECE_UNIT = rf"шт(?:ук[аиу]?)?\.?|{GENERIC_UNIT}"
UNIT = rf"(?:{HOURS_UNIT}|{PIECE_UNIT})"
# После заголовка единицы может идти пояснение. Одиночное обозначение
# по-прежнему проверяем по значениям колонки как возможный объём.
UNIT_COLUMN = re.compile(rf"{GENERIC_UNIT}(?: *(?:изм\.?|измерения)(?!\w)|(?=[\s(,:]))")
REFERENCE_COLUMN = re.compile(r"№|\b(?:номер|код|id|идентификатор|п */ *п)\b")
# Размерность может быть единственным содержимым заголовка.
SUFFIX = re.compile(
    rf"(?:^|[, (]+)(?:(?P<money>{RUBLES_UNIT}) *)?"
    rf"(?P<per>/|за |в )? *(?:1 )?(?P<unit>{UNIT})\)?$"
)
CURRENCY = re.compile(rf"(?:^|[, (]+){RUBLES_UNIT}\)?$")
BUDGET_UNIT_LABEL = re.compile(
    r"(?:валюта(?: сметы| калькуляции| расчета| договора)?"
    r"|единиц[аы] измерения(?: денежных сумм| сумм| стоимости| цен)?)"
    r"(?: *[:=] *(.*))?"
)
BUDGET_UNIT_NOTE = re.compile(r"(?:все )?суммы (?:указаны|приведены|выражены) в (.+)")
SCALED_RUBLES = re.compile(r"(?:тыс\.?|млн\.?|млрд\.?) *(?:руб(?:\.|лей)?|₽|р\.|rub)")
DOCUMENT_SCOPE = (
    rf"(?:{TOTAL_SCOPE}|по (?:всей )?(?:смете|калькуляции|заявке|спецификации|ведомости)"
    r"|по (?:всему )?(?:расчету|контракту|счету|акту|бюджету))"
)
TOTAL_PREFIX = r"(?:всего|итог(?:о)?|(?:общая|итоговая|суммарная) (?:сумма|стоимость))"
TOTAL = re.compile(
    rf"(?:{TOTAL_PREFIX}(?: {DOCUMENT_SCOPE})?(?: к оплате)?"
    rf"|(?:сумма |{TOTAL_PREFIX} )?к оплате(?: {DOCUMENT_SCOPE})?)"
    rf"(?: (?:с|без) ндс)?(?:,? \(?{RUBLES}\)?)?"
)
SUBTOTAL = re.compile(rf"(?:{TOTAL_PREFIX}|подытог|промежуточный итог)\b")
ADJUSTMENT = re.compile(
    r"(?:ндс|скидка|наценка|надбавка|налог|доплата|аванс|предоплата|остаток|удержание)\b"
)
SERVICE_LABEL = r"(?:примечание|справочно|составил|проверил|утвердил|подпись)"
SCAN_NOTE = re.compile(rf"^[^\w]*{SERVICE_LABEL}\b")
SERVICE = re.compile(
    rf"(?:{SERVICE_LABEL}(?: *:|$)"
    r"|(?:страница|лист|раздел) [0-9]+\b|(?P<page>страница)$"
    r"|(?P<included>(?:в том числе|в т\.?\s*ч\.?) ндс\b))"
)
# У ссылок в формулах тот же предел длины номера строки, что и у workbook_cells.
ROW_NUMBER = r"[1-9][0-9]{0,6}"
ADDRESS = re.compile(rf"([A-Z]{{1,3}})({ROW_NUMBER})$")
CELL_REF = rf"\$?[A-Z]{{1,3}}\$?{ROW_NUMBER}"
PRODUCT_FORMULA = re.compile(rf"=({CELL_REF})\*({CELL_REF})")
ROUNDED_PRODUCT = re.compile(rf"=(?:ROUND|ОКРУГЛ)\(({CELL_REF})\*({CELL_REF})[,;]2\)")
SUM_FORMULA = re.compile(rf"=(?:SUM|СУММ)\(({CELL_REF}):({CELL_REF})\)")


@dataclass
class TableCell(Fragment):
    """Ячейка Word или PDF. Объединение допустимо для подписи, но не для числа."""

    span: int = 1
    ocr_lines: tuple[int, ...] = ()
    disputed: bool = False
    grid_role: str | None = None
    grid_method: str | None = None


def address_match(cell: Fragment | None):
    return ADDRESS.fullmatch(cell.id.rsplit(":", 1)[-1]) if cell is not None else None


def address(cell):
    match = address_match(cell)
    return match[0] if match else ""


def row_cells(row):
    return {
        match[1]: cell
        for cell in row.cells
        if (match := address_match(cell))
    }


def column_role(label):
    if UNIT_COLUMN.match(label):
        return "unit", None
    currency = CURRENCY.search(label)
    if currency:
        label = label[: currency.start()].strip()
    suffix = SUFFIX.search(label)
    base = label[: suffix.start()].strip() if suffix else label
    role = next(
        (key for key, pattern in HEADERS.items() if re.fullmatch(pattern, base)), None
    )
    dimension = None
    if suffix:
        dimension = "hours" if re.fullmatch(HOURS_UNIT, suffix["unit"]) else "pieces"
        per_unit = suffix["per"] or base in {
            "цена",
            "стоимость",
            "расценка",
            "ставка",
            "тариф",
        }
        if role == "quantity" and suffix["per"] == "в ":
            per_unit = False
        implied = "price" if per_unit else "quantity"
        if ADJUSTMENT.match(base) or (suffix["money"] or currency) and not per_unit:
            return "invalid", None
        if role and role != implied and not (base == "стоимость" and per_unit):
            return "invalid", None
        role = implied
    elif currency:
        if role in {"quantity", "name"} or ADJUSTMENT.match(base):
            return "invalid", None
        role = role or "money"
    if role in {"price", "quantity"} and re.search(
        r"\b(?:часа|часов|часы|(?:по)?часовая|(?:по)?часовой|трудозатраты|трудоемкость)\b",
        base,
    ):
        if dimension == "pieces":
            return "invalid", None
        dimension = "hours"
    return role, dimension


def header(row):
    columns = {}
    cells = row_cells(row)
    if len(cells) != len(row.cells):
        return {}
    for column, cell in cells.items():
        if cell.formula or cell.number is not None:
            continue
        label = normalize(cell.text)
        role, _ = column_role(label)
        if isinstance(cell, TableCell) and cell.ocr and cell.grid_role in HEADERS:
            role = cell.grid_role
        if role == "quantity" and REFERENCE_COLUMN.search(label):
            continue
        if role == "invalid" or (
            role and role != "name" and isinstance(cell, TableCell) and cell.span != 1
        ):
            return {}
        if role:
            columns.setdefault(role, []).append(column)
    if "money" in columns:
        # Сумма в рублях без уточнения роли допустима только при явной цене.
        if "price" not in columns:
            return {}
        columns.setdefault("amount", []).extend(columns.pop("money"))
    return columns


def numeric_candidate(cell):
    # Формула не подтверждает число, но и текстовой единицей быть не может.
    return (
        cell.number is not None
        or cell.formula is not None
        or NUMBER.fullmatch(normalize(cell.text)) is not None
    )


def unit_columns(titles, rows, columns):
    """Сравниваем только кандидатов по шапке. Номер позиции не участвует."""
    candidates = set(columns.get("quantity", ()))
    named = set()
    for col in candidates:
        label = normalize(titles[col].text)
        if any(
            re.fullmatch(HEADERS["quantity"], s) for s in (label, SUFFIX.sub("", label))
        ):
            named.add(col)
    if candidates == named:
        return set()
    numbers = dict.fromkeys(candidates, 0)
    texts = dict.fromkeys(candidates, 0)
    for row in rows:
        cells = row_cells(row)
        names = [normalize(cells[c].text) for c in columns["name"] if c in cells]
        if not names or columns["amount"][0] not in cells:
            continue
        if any(special_label(name) for name in names):
            continue
        for col in candidates & cells.keys():
            cell = cells[col]
            if numeric_candidate(cell):
                numbers[col] += 1
            elif re.search(r"[^\d\s.,+\-]", normalize(cell.text)):
                texts[col] += 1
    # При смешанном заполнении нужны противоположные преобладающие типы
    # и единственная явно названная графа объёма. Равенство не разрешает спор.
    explicit = len(named) == 1 and all(numbers[c] > texts[c] for c in named)
    return {
        c for c in candidates - named
        if texts[c] > numbers[c] and (not numbers[c] or explicit)
    }


def resolve_columns(title, rows, columns):
    """Адреса множителей определяем без подбора по произведению или итогу."""
    titles = row_cells(title)
    units = unit_columns(titles, rows, columns)
    quantities = set(columns.get("quantity", ())) - units
    columns["quantity"] = sorted(quantities)
    columns.setdefault("unit", []).extend(sorted(units))
    bound = {role: cols[0] for role, cols in columns.items() if len(cols) == 1}
    dimensions = {
        column_role(normalize(titles[bound[key]].text))[1]
        for key in ("quantity", "price")
        if key in bound
    }
    if len(dimensions - {None}) > 1:
        del bound["quantity"], bound["price"]
    return bound, quantities, units


def infer_names(title, rows, columns):
    numeric = {col for cols in columns.values() for col in cols}
    possible = set()
    descriptive = set()
    rejected = {
        col
        for col, cell in row_cells(title).items()
        if REFERENCE_COLUMN.search(normalize(cell.text))
        or normalize(cell.text) in {"категория", "примечание", "комментарий"}
    }
    for row in rows:
        if sheet(row) != sheet(title):
            continue
        cells = row_cells(row)
        if (
            sum(
                cell.number is not None
                or bool(cell.formula)
                or bool(re.match(r"^[+\-]?\d", normalize(cell.text)))
                for col, cell in cells.items()
                if col in numeric
            )
            < 2
        ):
            continue
        for col in cells.keys() - numeric:
            cell = cells[col]
            if (
                cell.number is not None
                or cell.formula
                or not re.search(r"[а-яёa-z]", normalize(cell.text))
            ):
                rejected.add(col)
            else:
                possible.add(col)
                if not WORK_CODE.fullmatch(normalize(cell.text)):
                    descriptive.add(col)
    possible -= rejected
    # Среди нескольких текстовых полей отделяем только те колонки,
    # где все наблюдаемые значения имеют форму идентификатора.
    return sorted(possible & descriptive if len(possible) > 1 else possible)


def special_label(text):
    return (
        TOTAL.fullmatch(text.rstrip(":."))
        or SUBTOTAL.match(text)
        or ADJUSTMENT.match(text)
    )


def consistent_names(rows, names, columns, quantities):
    """Индекс должен быть числовым во всех позициях, а название - текстовым."""
    indices = set(names)
    descriptions = set(names)
    observed = False
    complete = False
    for row in rows:
        cells = row_cells(row)
        if TOTAL.fullmatch(summary_caption(cells, columns, quantities)):
            complete = True
            break
        if columns["amount"] not in cells:
            return set()
        observed = True
        for col in names:
            cell = cells.get(col)
            if cell and cell.formula is not None:
                return set()
            if not cell or not cell.text.strip():
                indices.discard(col)
                descriptions.discard(col)
                continue
            text = normalize(cell.text)
            if re.fullmatch(r"[0-9]+(?:[.,]0+)?", cell.number or text):
                descriptions.discard(col)
            elif (
                cell.number is None
                and any(c.isalpha() for c in text)
                and not WORK_CODE.fullmatch(text)
                and not special_label(text)
            ):
                indices.discard(col)
            else:
                return set()
    if not observed or not descriptions:
        return set()
    if len(indices) == len(names) - 1:
        return descriptions
    # При нескольких названиях или смене типа одной из колонок оставляем
    # только проверку явного итога по полному набору позиций.
    return set(names) if complete else set()


def sheet(row):
    # Область строки - лист книги, таблица Word или страница PDF.
    return row.location.rpartition(", строка ")[0]


def unit_declarations(row):
    cells = row.cells or [row]
    for index, cell in enumerate(cells):
        if cell.formula is not None:
            continue
        text = normalize(cell.text)
        if match := BUDGET_UNIT_LABEL.fullmatch(text):
            if match[1]:
                yield match[1], (cell.id,)
            elif index + 1 < len(cells):
                value = cells[index + 1]
                yield normalize(value.text), (cell.id, value.id)
        elif match := BUDGET_UNIT_NOTE.fullmatch(text):
            yield match[1], (cell.id,)
        elif len(cells) == 1 and SCALED_RUBLES.fullmatch(text):
            yield text, (cell.id,)


def cell_value(cell, label, parent, parse):
    if cell is None:
        return Field(refs=(parent.id,), issue=f"пропущена ячейка «{label}»")
    refs = (cell.id,)
    if isinstance(cell, TableCell) and cell.disputed:
        return Field(
            refs=(parent.id, cell.id),
            issue="на скане не подтверждены числа или знаки в строке",
        )
    if isinstance(cell, TableCell) and (cell.span != 1 or "\n" in cell.text):
        return Field(refs=refs, issue=f"неоднозначные границы ячейки «{label}»")
    if cell.formula is not None:
        return Field(refs=refs, issue=f"формула в ячейке «{label}» не поддержана")
    try:
        if cell.number is not None:
            parser = numeric_money if parse is money else parse_number
            value = parser(cell.number)
        else:
            value = parse(cell.text)
    except ValueError:
        return Field(refs=refs, issue=f"в ячейке «{label}» нет однозначного числа")
    if value < 0:
        return Field(refs=refs, issue=f"отрицательное значение в ячейке «{label}»")
    return Field(value, refs)


def formula_text(cell):
    return re.sub(r"\s+", "", cell.formula.upper())


def formula_product(cell, qty, price, product):
    if qty is None or price is None:
        return None
    formula = formula_text(cell)
    rounded = round_money(product)
    match = ROUNDED_PRODUCT.fullmatch(formula)
    if match is None and product == rounded:
        match = PRODUCT_FORMULA.fullmatch(formula)
    if match and {ref.replace("$", "") for ref in match.groups()} == {
        address(qty),
        address(price),
    }:
        return rounded
    return None


def supports_sum(cell, entries):
    match = SUM_FORMULA.fullmatch(formula_text(cell))
    target = address_match(cell)
    if not match or not entries or not target:
        return False
    start, stop = (ADDRESS.fullmatch(ref.replace("$", "")) for ref in match.groups())
    if not start or not stop or start[1] != target[1] or stop[1] != target[1]:
        return False
    rows = set()
    for item in entries:
        source = address_match(item)
        if not source:
            return False
        rows.add(int(source[2]))
    first, last = int(start[2]), int(stop[2])
    return min(rows) == first and max(rows) == last and len(rows) == last - first + 1


@dataclass
class Entry:
    name: str
    quantity: Field
    price: Field
    amount: Field
    amount_cell: Fragment | None
    row: Fragment


@dataclass(frozen=True)
class UnscopedAmount:
    caption: Fragment
    amount: Field


@dataclass
class Budget:
    entries: list[Entry]
    total: Field
    issues: list[Field]
    title: Fragment | None = None
    columns: dict[str, str] = field(default_factory=dict)
    total_hours: Field | None = None
    unscoped: UnscopedAmount | None = None

    def check_hours(self, result):
        if not self.total_hours or not self.entries or self.issues:
            return
        hours = [entry.quantity for entry in self.entries]
        expected = Decimal(0)
        for item in hours:
            if not item or not isinstance(item.value, Decimal):
                return
            expected += item.value
        refs = refs_for(*hours, self.total_hours)
        if expected == self.total_hours.value:
            result.state("budget_hours", "passed", refs)
        else:
            result.conflict(
                "budget_hours",
                f"В итоге указано {self.total_hours.value} ч, сумма по позициям составляет {expected} ч.",
                refs,
                "Сверить трудозатраты по позициям и итоговое число часов.",
            )


def check_entry(row, cells, label, columns, units):
    quantity_cell = cells.get(columns.get("quantity"))
    price_cell = cells.get(columns.get("price"))
    amount_cell = cells.get(columns["amount"])
    qty = (
        cell_value(
            quantity_cell, "Количество", row, lambda raw: parse_number(normalize(raw))
        )
        if "quantity" in columns
        else Field(refs=(row.id,), issue="не определена единственная колонка количества")
    )
    alternatives = [
        cells[c].id for c in sorted(units & cells.keys()) if numeric_candidate(cells[c])
    ]
    if alternatives:
        qty = Field(
            refs=(*qty.refs, *alternatives), issue="в строке несколько возможных объёмов"
        )
    price = (
        cell_value(price_cell, "Цена", row, money)
        if "price" in columns
        else Field(refs=(row.id,), issue="не определена единственная колонка цены")
    )
    amount = cell_value(amount_cell, "Сумма", row, money)
    if not label and "name" in columns:
        amount = Field(refs=(*amount.refs, row.id), issue="нет наименования позиции")
    elif (
        amount_cell
        and amount_cell.formula
        and qty
        and price
        and isinstance(qty.value, Decimal)
        and isinstance(price.value, Decimal)
    ):
        computed = formula_product(
            amount_cell, quantity_cell, price_cell, qty.value * price.value
        )
        if computed is not None:
            amount = Field(computed, amount.refs)
    if "name" not in columns and qty:
        qty = Field(
            qty.value,
            (*qty.refs, row.id),
            issue="неясно, к какому наименованию относится объём",
        )
    return Entry(label or row.location, qty, price, amount, amount_cell, row)


def has_data(cell):
    return (
        cell.number is not None
        or cell.formula is not None
        or bool(re.search(r"\d", cell.text))
    )


def service_rows(rows, schema, *, scanned=False):
    """До выбора имени и единиц отделяем служебные строки от строк затрат."""
    excluded = {}
    for row in rows:
        cells = row_cells(row)
        # Отдельный колонтитул после переноса страницы может стоять в любой
        # графе. При наличии других ячеек проверяем только само наименование.
        filled = [
            c
            for c, cell in cells.items()
            if cell.formula is not None or cell.number is not None or cell.text.strip()
        ]
        # OCR может потерять двоеточие или прочесть его как другой знак.
        # Маркер проверяем только в начале самостоятельного поля названия.
        if scanned and any(
            col in cells and SCAN_NOTE.match(normalize(cells[col].text))
            for col in schema["name"]
        ) and any(has_data(cell) for cell in cells.values()):
            excluded[row.id] = Field(
                refs=(row.id, *(c.id for c in cells.values())),
                issue="числа в примечании на скане требуют сверки",
            )
            continue
        markers = {
            col: match
            for col in (filled if len(filled) == 1 else schema["name"])
            if col in cells
            and cells[col].formula is None
            and (match := SERVICE.match(normalize(cells[col].text).rstrip(":.")))
        }
        if not markers:
            continue
        # Число внутри названия или в графе номера не является операндом.
        data = {
            role: [
                cells[col]
                for col in schema.get(role, ())
                if col in cells and col not in markers and has_data(cells[col])
            ]
            for role in ("quantity", "price", "amount")
        }
        included = any(m["included"] for m in markers.values())
        if scanned and included and any(data.values()):
            excluded[row.id] = Field(
                refs=(row.id, *(c.id for c in cells.values())),
                issue="числа в примечании на скане требуют сверки",
            )
            continue
        if (
            not any(data.values())
            or included
            and not (data["quantity"] or data["price"])
        ):
            excluded[row.id] = None
            continue
        if any(m["page"] for m in markers.values()):
            counter = normalize(
                " ".join(c.text for k, c in cells.items() if k not in markers)
            )
            if re.fullmatch(r"[0-9]+(?: *(?:из|/) *[0-9]+)?", counter) and all(
                c.formula is None for c in row.cells
            ):
                excluded[row.id] = None
                continue
        # Стоимость может быть ошибочной. Равенство произведению не участвует
        # в выборе позиции, а формулу стоимости проверит check_entry.
        if (
            not included
            and data["amount"]
            and any(
                numeric_candidate(c) and c.formula is None for c in data["quantity"]
            )
            and any(cell_value(c, "Цена", row, money) for c in data["price"])
        ):
            continue
        excluded[row.id] = Field(
            refs=(row.id, *(c.id for group in data.values() for c in group)),
            issue="неясно, относится ли строка с числовыми данными к расходам",
        )
    return excluded


def summary_caption(cells, columns, quantities):
    # Подпись бывает в объединённой ячейке или в любой свободной колонке.
    # При явном наименовании текст без чисел в графах объёма и ставки
    # не образует ещё одну подпись. Числовая ставка отличает позицию от итога.
    labels = []
    name = cells.get(columns.get("name"))
    has_name = name is not None and normalize(name.text) not in {"", "-"}
    for col, cell in cells.items():
        text = normalize(cell.text)
        if col == columns["amount"] or text in {"", "-"}:
            continue
        if (
            has_name
            and col in {columns.get("quantity"), columns.get("price"), columns.get("unit")}
            and not has_data(cell)
        ):
            continue
        # В итоговой строке суммируют и объём. Ставка при этом остаётся пустой.
        if col in quantities and numeric_candidate(cell):
            continue
        labels.append(text.rstrip(":."))
    return labels[0] if len(labels) == 1 else ""


def _incomplete_scan(document, refs):
    pages = document.unverified_raster_pages
    sources = {}
    for row in document.fragments:
        if row.page in pages:
            key = row.page, row.ocr
            # На смешанной странице сохраняем ссылки на обе версии чисел.
            if key not in sources or (not row.cells and has_data(row)):
                sources[key] = row.id
    return Field(
        refs=tuple(dict.fromkeys((*refs, *sources.values()))),
        issue="не подтверждена полнота строк калькуляции на стр. "
        + ", ".join(map(str, sorted(pages))),
    )


def _consecutive_rows(rows):
    previous = None
    for row in rows:
        numbers = set()
        for cell in row.cells:
            match = address_match(cell)
            if not match or cell.id.rpartition(":")[0] != row.id:
                return False
            numbers.add(int(match[2]))
        if len(numbers) != 1:
            return False
        current = numbers.pop()
        if previous is not None and current != previous + 1:
            return False
        previous = current
    return True


def read_budget(document):
    rows = document.fragments if document else []
    incomplete = (
        document and document.role == "budget" and document.unverified_raster_pages
    )
    candidates = []
    for index, row in enumerate(rows):
        columns = header(row)
        if "amount" in columns and (
            {"quantity", "price"} <= columns.keys()
            or document.role == "budget" and columns.keys() & {"name", "quantity", "price"}
        ):
            if "name" not in columns:
                columns["name"] = infer_names(row, rows[index + 1 :], columns)
            candidates.append((row, columns))
    if len(candidates) != 1 or len(candidates[0][1]["amount"]) != 1:
        if incomplete:
            return Budget([], _incomplete_scan(document, ()), [])
        issue = Field(
            refs=tuple(row.id for row, _ in candidates) or fallback(document),
            issue="нужна одна таблица с однозначной колонкой суммы",
        )
        return Budget([], issue, [])

    title, schema = candidates[0]
    sheet_rows = [row for row in rows if sheet(row) == sheet(title)]
    position = sheet_rows.index(title)
    following = sheet_rows[position + 1 :]
    scanned = document.role == "budget" and (
        title.ocr or title.page in document.raster_pages
    )
    service = service_rows(following, schema, scanned=scanned)
    body = [row for row in following if row.id not in service]
    columns, quantities, units = resolve_columns(title, body, schema)
    if "name" not in columns:
        names = consistent_names(body, schema["name"], columns, quantities)
        if not names or (document.role != "budget" and len(names) != 1):
            issue = Field(refs=(title.id,), issue="не определены наименования позиций")
            return Budget([], issue, [])
        if len(names) == 1:
            columns["name"] = names.pop()
    # В документе валюту могут указать отдельным абзацем перед таблицей.
    text_table = isinstance(title.cells[0], TableCell)
    declarations = {
        row.id: tuple(unit_declarations(row))
        for row in rows
        if row.id != title.id
        and (sheet(row) == sheet(title) or (text_table and not row.cells))
    }
    incompatible = [
        (value, refs)
        for fields in declarations.values()
        for value, refs in fields
        if not RUBLE_CURRENCIES.fullmatch(value.removesuffix("."))
    ]
    incompatible.extend(
        (normalize(cell.text), (cell.id,))
        for cell in title.cells
        if SCALED_RUBLES.search(normalize(cell.text))
    )
    if incompatible:
        refs = tuple(
            dict.fromkeys(ref for _, sources in incompatible for ref in sources)
        )
        currencies = ", ".join(dict.fromkeys(f"«{value}»" for value, _ in incompatible))
        where = "в калькуляции" if text_table else "на листе"
        issue = Field(
            refs=refs,
            issue=f"единица измерения сумм {where} отличается от рублей "
            f"или не распознана ({currencies})",
        )
        return Budget([], issue, [])

    entries = []
    issues = []
    totals = []
    footer = None
    name_header = row_cells(title).get(columns.get("name"))
    grid = any(isinstance(c, TableCell) and c.grid_method for c in title.cells)
    if grid and any(isinstance(c, TableCell) and c.disputed for c in title.cells):
        issue = Field(refs=(title.id,), issue="не подтверждены заголовки столбцов сетки")
        return Budget([], issue, [])
    seen = set()
    for row in following:
        if declarations.get(row.id):
            continue
        cells = row_cells(row)
        refs = {row.id, *(cell.id for cell in row.cells)}
        if len(cells) != len(row.cells) or not seen.isdisjoint(refs):
            issues.append(
                Field(refs=(row.id,), issue="неоднозначный адрес строки или ячейки")
            )
            continue
        seen.update(refs)
        if scanned and len(cells) == 1 and any(
            isinstance(c, TableCell) and c.span > 1 for c in cells.values()
        ):
            issues.append(Field(refs=(row.id,), issue="неразобранная строка на скане"))
            continue
        if row.id in service:
            if (issue := service[row.id]) is not None:
                issues.append(issue)
            continue
        disputed = [c for c in row.cells if isinstance(c, TableCell) and c.disputed]
        if scanned and disputed:
            disputed_caption = len(disputed) == 1 and disputed[0].grid_role == "footer"
            issues.append(
                Field(
                    refs=(row.id, *(c.id for c in row.cells)),
                    issue="в разных чтениях скана подпись последней строки различается"
                    if disputed_caption else "на скане не подтверждены числа или знаки в строке",
                )
            )
        name = cells.get(columns.get("name"))
        label = name.text.strip() if name else ""
        normalized = normalize(label).rstrip(":.")
        caption = summary_caption(cells, columns, quantities)
        amount = cells.get(columns["amount"])
        last_pair = (
            row is body[-1] and len(cells) == 2 and name is not None
            and name.formula is None and amount is not None and caption == normalized
        )
        # У восстановленной сетки проверяем ещё и второе чтение подписи.
        # Обычный шаблон TOTAL не должен обходить отказ распознавателя.
        if grid:
            last_pair = (
                last_pair and isinstance(name, TableCell) and name.ocr
                and name.grid_role in {"grand_total", "footer"}
            )
            explicit = (
                last_pair and name.grid_role == "grand_total" and not name.disputed
                and is_table_total(label)
            )
        else:
            explicit = (TOTAL.fullmatch(caption) and not COUNT_TOTAL.match(caption)) or (
                last_pair and document.role == "budget" and is_table_total(label)
            )
        if explicit and covers_items(
            caption, name_header.text if name_header else "", (e.name for e in entries)
        ):
            totals.append((row, amount))
            continue
        if totals:
            if any(map(has_data, row.cells)) and not SERVICE.match(caption):
                issues.append(
                    Field(refs=(row.id,), issue="числовая строка после итога")
                )
            continue
        if last_pair and document.role == "budget":
            if can_compare_amount(caption, closed_grid=grid):
                footer = UnscopedAmount(name, cell_value(amount, "Последняя сумма", row, money))
                continue
            if grid:
                footer = UnscopedAmount(name, Field(
                    refs=(amount.id,),
                    issue="по подписи последней строки нельзя определить денежный итог",
                ))
                continue
        if SUBTOTAL.match(caption) or (
            SUBTOTAL.match(normalized)
            and not (TOTAL.fullmatch(normalized) and columns.get("price") in cells)
        ):
            issues.append(
                Field(refs=(row.id,), issue="неоднозначный или промежуточный итог")
            )
            continue
        if ADJUSTMENT.match(normalized):
            if cells.get(columns["amount"]):
                issues.append(
                    Field(
                        refs=(row.id,),
                        issue="отдельная строка налога или корректировки",
                    )
                )
            continue
        active = any(columns.get(key) in cells for key in ("quantity", "price", "amount"))
        if active or label or (text_table and row.cells) or any(map(has_data, row.cells)):
            entries.append(check_entry(row, cells, label, columns, units))

    # Без итога на странице нельзя подменять всю калькуляцию суммой её начала.
    continuation = next(
        (row for row in rows if title.page and row.page and row.page > title.page),
        None,
    )
    total_hours = None
    unscoped = None
    outside = tuple(
        row.id
        for row in sheet_rows[:position]
        if scanned
        and row.ocr
        and any(isinstance(c, TableCell) and c.disputed for c in row.cells)
    )
    complete = (
        (grid or footer is not None) and bool(entries) and len(entries) + 1 == len(body)
        and all(e.quantity and e.price and e.amount for e in entries)
        and _consecutive_rows([title, *body])
    )
    if grid and (not complete or len(body) != len(following) or continuation):
        issues.append(Field(refs=(title.id,), issue="не подтверждены все позиции сетки"))
    if title.page and incomplete:
        total = _incomplete_scan(
            document,
            (
                title.id,
                *outside,
                *(cell.id if cell else row.id for row, cell in totals),
            ),
        )
    elif scanned and (issues or outside):
        total = Field(
            refs=(
                title.id,
                *outside,
                *(row.id for row, _ in totals),
                *refs_for(*issues),
            ),
            issue="не подтверждён состав расходов на скане",
        )
    elif not totals and continuation:
        total = Field(
            refs=(title.id, continuation.id),
            issue="возможное продолжение таблицы на следующей странице",
        )
    elif footer:
        caption = normalize(footer.caption.text)
        total = Field(
            refs=(footer.caption.id, *footer.amount.refs),
            issue=footer.amount.issue or "подпись последней суммы не подтверждает охват всех позиций",
        )
        if (
            footer.amount and complete and not issues and not incomplete
            and all(normalize(e.name) != caption for e in entries)
        ):
            unscoped = footer
    elif not totals and entries and not issues:
        total = Field(absent=True)
    elif len(totals) != 1:
        total = Field(
            refs=tuple(row.id for row, _ in totals) or (title.id,),
            issue="в калькуляции не найден единственный общий итог",
        )
    else:
        row, cell = totals[0]
        total = cell_value(cell, "Итого", row, money)
        qty = row_cells(row).get(columns.get("quantity"))
        titles = row_cells(title)
        if qty and any(
            column_role(normalize(titles[columns[key]].text))[1] == "hours"
            for key in ("quantity", "price") if key in columns
        ):
            total_hours = cell_value(qty, "Итого часов", row, parse_number)
        if (
            cell
            and cell.formula
            and not issues
            and all(entry.amount for entry in entries)
            and supports_sum(cell, [entry.amount_cell for entry in entries])
        ):
            total = Field(sum(entry.amount.value for entry in entries), total.refs)

    return Budget(entries, total, issues, title, columns, total_hours, unscoped)
