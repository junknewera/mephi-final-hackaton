"""Расчёт одной явно размеченной калькуляции с адресами ячеек XLSX."""

import re
from dataclasses import dataclass, field

from auditor.documents import Fragment, parse_number
from auditor.rules_core import Field, money, normalize, numeric_money, round_money
from auditor.rules_fields import RUBLE_CURRENCIES, fallback

HEADERS = {
    "name": r"наименование(?: (?:работ[аы]?|услуг|товара|позиции|расходов))?"
    r"|статья (?:затрат|расходов)|работ[аы]|вид работ|услуга|задача",
    "quantity": r"(?:количество|кол\.|кол[-. ]?во)(?: часов)?|объем(?: работ)?|часы|трудозатраты|трудоемкость|время|затраты времени",
    "price": r"(?:цена|стоимость) (?:единицы|часа)|цена|расценка|(?:(?:по)?часов(?:ой|ая) )?(?:тариф|ставка)",
    "amount": r"(?:(?:заявленная|итоговая|общая|полная) )?(?:сумма|стоимость)(?: (?:по )?(?:позиции|работ[аы]?|работе|строке|услуг))?|итого|всего|итог|к оплате",
}
RUBLES_UNIT = r"(?:(?:тыс\.? )?руб(?:\.|лей|ля|ль)?|₽|р\.|rub)"
HOURS_UNIT = r"(?:чел(?:овеко)?[. -]*|нормо[ -]*)?ч(?:ас(?:а|ов|ы)?)?\.?|h"
PIECE_UNIT = r"шт(?:ук[аиу]?)?\.?|ед(?:иниц[аыу]?)?\.?"
UNIT = rf"(?:{HOURS_UNIT}|{PIECE_UNIT})"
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
TOTAL = re.compile(
    r"(?:всего|итого|итоговая сумма)(?: по смете| по калькуляции| с ндс| без ндс)?"
    r"(?:,? +(?:руб\.?|₽))?"
)
ADJUSTMENT = re.compile(
    r"(?:ндс|скидка|наценка|надбавка|налог|доплата|аванс|предоплата|остаток|удержание)\b"
)
SERVICE = re.compile(
    r"(?:(?:примечание|справочно|составил|проверил|утвердил|подпись)(?: *:|$)"
    r"|(?:страница|лист|раздел) [0-9]+\b|страница$|(?:в том числе|в т\.?\s*ч\.?) ндс\b)"
)
ADDRESS = re.compile(r"([A-Z]{1,3})([1-9][0-9]*)$")
CELL_REF = r"\$?[A-Z]{1,3}\$?[1-9][0-9]*"
PRODUCT_FORMULA = re.compile(rf"=({CELL_REF})\*({CELL_REF})")
ROUNDED_PRODUCT = re.compile(rf"=(?:ROUND|ОКРУГЛ)\(({CELL_REF})\*({CELL_REF})[,;]2\)")
SUM_FORMULA = re.compile(rf"=(?:SUM|СУММ)\(({CELL_REF}):({CELL_REF})\)")


def address(cell):
    match = ADDRESS.fullmatch(cell.id.rsplit(":", 1)[-1])
    return match[0] if match else ""


def row_cells(row):
    return {
        match[1]: cell
        for cell in row.cells
        if (match := ADDRESS.fullmatch(address(cell)))
    }


def column_role(label):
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
    dimensions = set()
    for column, cell in row_cells(row).items():
        if cell.formula or cell.number is not None:
            continue
        role, dimension = column_role(normalize(cell.text))
        if role == "invalid":
            return {}
        if role:
            columns.setdefault(role, []).append(column)
        if dimension:
            dimensions.add(dimension)
    if len(dimensions) > 1:
        return {}
    if "money" in columns:
        # Сумма в рублях без уточнения роли допустима только при явной цене.
        if "price" not in columns:
            return {}
        columns.setdefault("amount", []).extend(columns.pop("money"))
    return columns


def infer_names(title, rows, columns):
    numeric = {col for cols in columns.values() for col in cols}
    possible = set()
    rejected = {
        col
        for col, cell in row_cells(title).items()
        if re.fullmatch(
            r"(?:№|номер|код|категория|примечание|комментарий|ед\.? изм\.?)",
            normalize(cell.text),
        )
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
    return sorted(possible - rejected)


def sheet(row):
    # Извлекатель помещает имя листа в location, а ID строки нумерует по книге.
    return row.location.rpartition(", строка ")[0]


def unit_declarations(row):
    cells = row.cells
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
    if not match or not entries or any(not item for item in entries):
        return False
    start, stop = (ADDRESS.fullmatch(ref.replace("$", "")) for ref in match.groups())
    column = ADDRESS.fullmatch(address(cell))[1]
    if start[1] != column or stop[1] != column:
        return False
    rows = {int(ADDRESS.fullmatch(address(item))[2]) for item in entries}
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


@dataclass
class Budget:
    entries: list[Entry]
    total: Field
    issues: list[Field]
    title: Fragment | None = None
    columns: dict[str, str] = field(default_factory=dict)


def check_entry(row, cells, label, columns):
    quantity_cell = cells.get(columns["quantity"])
    price_cell = cells.get(columns["price"])
    amount_cell = cells.get(columns["amount"])
    qty = cell_value(
        quantity_cell, "Количество", row, lambda raw: parse_number(normalize(raw))
    )
    price = cell_value(price_cell, "Цена", row, money)
    amount = cell_value(amount_cell, "Сумма", row, money)
    if not label:
        amount = Field(refs=(*amount.refs, row.id), issue="нет наименования позиции")
    elif amount_cell and amount_cell.formula and qty and price:
        computed = formula_product(
            amount_cell, quantity_cell, price_cell, qty.value * price.value
        )
        if computed is not None:
            amount = Field(computed, amount.refs)
    return Entry(label or row.location, qty, price, amount, amount_cell, row)


def read_budget(document):
    rows = document.fragments if document else []
    candidates = []
    for index, row in enumerate(rows):
        columns = header(row)
        if {"quantity", "price", "amount"} <= columns.keys():
            if "name" not in columns:
                columns["name"] = infer_names(row, rows[index + 1 :], columns)
            candidates.append((row, columns))
    if len(candidates) != 1 or any(
        len(cols) != 1 for cols in candidates[0][1].values()
    ):
        issue = Field(
            refs=tuple(row.id for row, _ in candidates) or fallback(document),
            issue="нужна одна таблица с однозначными колонками «Наименование», "
            "«Количество», «Цена» и «Сумма»",
        )
        return Budget([], issue, [])

    title, columns = candidates[0]
    columns = {key: values[0] for key, values in columns.items()}
    sheet_rows = [row for row in rows if sheet(row) == sheet(title)]
    declarations = {
        row.id: tuple(unit_declarations(row))
        for row in sheet_rows
        if row.id != title.id
    }
    incompatible = [
        (value, refs)
        for fields in declarations.values()
        for value, refs in fields
        if not RUBLE_CURRENCIES.fullmatch(value)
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
        units = ", ".join(dict.fromkeys(f"«{value}»" for value, _ in incompatible))
        issue = Field(
            refs=refs,
            issue=f"единица измерения сумм на листе отличается от рублей "
            f"или не распознана ({units})",
        )
        return Budget([], issue, [])

    entries = []
    issues = []
    totals = []
    for row in sheet_rows[sheet_rows.index(title) + 1 :]:
        if declarations.get(row.id):
            continue
        cells = row_cells(row)
        name = cells.get(columns["name"])
        label = name.text.strip() if name else ""
        normalized = normalize(label).rstrip(":.")
        # Итоговая подпись может стоять в другой колонке, например при объединении ячеек.
        total_label = next(
            (
                cell
                for cell in row.cells
                if TOTAL.fullmatch(normalize(cell.text).rstrip(":."))
                and cell.formula is None
            ),
            None,
        )
        if total_label:
            totals.append((row, cells.get(columns["amount"])))
            continue
        if SERVICE.match(normalized):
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
        active = any(cells.get(columns[key]) for key in ("quantity", "price", "amount"))
        if totals:
            if active:
                issues.append(
                    Field(refs=(row.id,), issue="числовая строка после итога")
                )
        elif active or label:
            entries.append(check_entry(row, cells, label, columns))

    if not totals and entries and not issues:
        total = Field(absent=True)
    elif len(totals) != 1:
        total = Field(
            refs=tuple(row.id for row, _ in totals) or (title.id,),
            issue="в калькуляции не найден единственный общий итог",
        )
    else:
        row, cell = totals[0]
        total = cell_value(cell, "Итого", row, money)
        if (
            cell
            and cell.formula
            and not issues
            and all(entry.amount for entry in entries)
            and supports_sum(cell, [entry.amount_cell for entry in entries])
        ):
            total = Field(sum(entry.amount.value for entry in entries), total.refs)

    return Budget(entries, total, issues, title, columns)
