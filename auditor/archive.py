"""Частичная локальная сверка договора, двух отчётов и приложенной первички."""

import re
from calendar import monthrange
from collections import Counter
from dataclasses import dataclass
from datetime import date
from decimal import localcontext

from auditor.documents import (
    ARCHIVE_ROLES,
    PRIMARY_ROLES,
    ROLES,
    Document,
    parse_number,
)
from auditor.expense_evidence import check_expense_evidence
from auditor.rules import Result, check_payment_reference
from auditor.rules_budget import read_budget
from auditor.rules_core import Field, money, normalize, refs_for, show_money
from auditor.rules_fields import (
    CONTRACT_ID,
    DATE,
    FULL,
    MONTHS,
    NUM_SIGN,
    PARTIAL,
    amount,
    fallback,
    matching_lines,
    parse_date,
    parse_period,
    payment_basis,
    primary_reference,
)

# В платежных формах и актах рубли и копейки разделяет также дефис.
CASH = r"(?:\d{1,3}(?: \d{3}){1,7}|\d{1,24})[,.-]\d{2}"
MONEY = re.compile(rf"(?<![\w.,/-]){CASH}(?![\w.,/-])")
UNIT = r"(?:услуга|шт\.?|мес(?:яц|\.)?|кв\. ?м\.?|ед\.?|час|компл\.?)"
ITEM = re.compile(
    rf"^(?:(\d+(?:\.\d+)*)\.? )?(.*?)\b({UNIT}) (\d{{1,24}}(?:,\d{{1,12}})?) ({CASH})(?: |$)"
)
MONTH_NAMES: list[str] = [
    "январь",
    "февраль",
    "март",
    "апрель",
    "май",
    "июнь",
    "июль",
    "август",
    "сентябрь",
    "октябрь",
    "ноябрь",
    "декабрь",
]
MONTH = "|".join(MONTH_NAMES)
IN_MONTH = {name[:-1] + "е": n for n, name in enumerate(MONTHS, 1)}
BILL_MONTH = re.compile(rf"\bв ({'|'.join(IN_MONTH)}) (\d{{4}})\b")
SCHEDULE = re.compile(rf"({MONTH}) месяц (\d{{1,2}}) ({CASH})")
SIGN = rf"(?:{NUM_SIGN}|номер|n)"
REFERENCE = re.compile(
    r"\bдоговор(?:а|у|ом|е)?(?: (?:об оказании услуг|(?:возмездного )?оказания услуг"
    r"|на (?:оказание услуг|выполнение работ)|подряда|поставки))? *:? *"
    rf"(?:от ({DATE}) *{SIGN} *({CONTRACT_ID})|{SIGN} *({CONTRACT_ID})(?: от ({DATE}))?)"
)
WINDOW = re.compile(
    rf"(?:\b(?:отчетный )?период(?: оказания услуг| выполнения работ)?"
    rf"|\bфактический срок оказания услуг) *:? *((?:с )?{DATE} *(?:по|до|-) *{DATE})"
)
CONTRACT_PRICE = re.compile(r"\b(?:цена|сумма|стоимость) (?:настоящего )?договора\b")
PAYABLE = re.compile(r"\bсумма,? подлежащая (?:уплате исполнителю|оплате)\b")
SCOPE = rf"(?:за (?:(?:отчетный )?период|(?:{MONTH}) \d{{4}})|по (?:настоящему )?(?:акту|отчету))"
PERIOD_TOTAL = re.compile(
    rf"(?:^|[.;] )(?:итого(?: к оплате| {SCOPE})?|(?:всего |сумма )?к оплате"
    rf"|(?:общая |итоговая )?(?:стоимость(?: комплекса)?(?: оказанных)? (?:услуг|работ)|сумма)"
    rf" {SCOPE}(?: {SCOPE})?)\b"
)
WORDS = r"(?: *\([^()]{1,260}\))?"
RUBLES = re.compile(
    rf" *[:=]? *(?:состав(?:ляет|ила|ил) |равна )?(\d[\d ]{{0,35}}(?:[,.-]\d{{1,2}})?)"
    rf"{WORDS} *(?:руб(?:лей|ля|ль)?\.?|₽)(?: *(?:и )?(\d{{1,2}}) *коп(?:еек|ейки|ейка)?\.?)?{WORDS}(.*)"
)
TAX = re.compile(r"[., ]*(?:без ндс|(?:в том числе |в т\. ?ч\.? )?ндс\b.*)?[. ]*")


@dataclass(frozen=True)
class Line:
    text: str
    ref: str
    page: int | None
    formula: bool = False

    def field(self, value):
        return Field(value, (self.ref,))


def lines(document):
    for part in document.fragments:
        # Ошибка в одной букве OCR может менять номер договора или сумму.
        if part.ocr:
            continue
        if any(cell.formula for cell in part.cells):
            # Сохраняем место строки. Кэш Excel не доказывает значение формулы.
            yield Line("", part.id, part.page, formula=True)
            continue
        for raw in part.text.splitlines():
            text = normalize(raw.replace("\u200b", "").replace("\xad", ""))
            text = re.sub(r"« *(\d{1,2}) *»", r"\1", text)
            # Номер может даже выглядеть как дата. Сохраняем его целиком,
            # прежде чем убрать обозначение года у дат и отчётных месяцев.
            text = re.sub(
                rf"{SIGN} *{CONTRACT_ID}|"
                rf"({DATE}|(?:{MONTH}|{'|'.join(MONTHS)}|{'|'.join(IN_MONTH)}) \d{{4}}|^\d{{4}})"
                r" *г(?:ода|\.)?(?=\W|$)",
                lambda m: m[1] or m[0],
                text,
            )
            if text:
                yield Line(text, part.id, part.page)


def single(fields):
    values = list(fields)
    if not values:
        return Field(absent=True)
    refs = tuple(refs_for(*values))
    if not all(values) or len({f.value for f in values}) != 1:
        return Field(refs=refs, issue="значение неоднозначно или не читается")
    return Field(values[0].value, refs)


def rubles(value):
    return money(re.sub(r"(?<=\d)-(?=\d{2}$)", ",", value))


def amounts(line):
    return [line.field(rubles(m[0])) for m in MONEY.finditer(line.text)]


def labeled_money(rows, label, *, numeric=False):
    """Числовая запись с копейками. Пропись не служит вторым слагаемым."""
    fields = []
    for i, row in enumerate(rows):
        for match in label.finditer(row.text):
            raw = row.text[match.end() :].strip()
            if numeric and re.fullmatch(r":? *\d[\d ]*(?:[,.-]\d{1,2})?", raw):
                try:
                    fields.append(row.field(rubles(raw.lstrip(": "))))
                except ValueError:
                    fields.append(row.field(None))
                continue
            # Перенос в сумме прописью или перед словом «рублей».
            sources = [row.ref]
            for nxt in rows[i + 1 : i + 4]:
                if re.search(r"руб(?:лей|ля|ль)?\.?(?: и)?$", raw) and re.match(
                    r"(?:и )?\d+ коп", nxt.text
                ):
                    if row.page == nxt.page:
                        raw += " " + nxt.text
                        sources.append(nxt.ref)
                    break
                if nxt.ref != row.ref or RUBLES.fullmatch(raw):
                    break
                raw += " " + nxt.text
            if not (parsed := RUBLES.fullmatch(raw)):
                if numeric or re.match(r"[:= ]*(?:составляет )?\d", raw):
                    fields.append(row.field(None))
                continue
            whole, cents, tail = parsed.groups()
            try:
                if PARTIAL.search(raw) or re.search(r"\b(?:или|либо|вместо)\b", raw):
                    raise ValueError
                if re.match(r"\s*(?:и )?\d+ коп", tail):
                    raise ValueError
                if label is not CONTRACT_PRICE and not TAX.fullmatch(tail):
                    raise ValueError
                value = rubles(whole.strip())
                if cents:
                    fraction = money(cents) / 100
                    if re.search(r"[,.-]", whole):
                        if value % 1 != fraction:
                            raise ValueError
                    else:
                        value += fraction
                fields.append(Field(value, tuple(dict.fromkeys(sources))))
            except ValueError:
                fields.append(row.field(None))
    return single(fields)


def reference(rows, role):
    fields = []
    for row in rows:
        text = re.sub(rf", *(?=от {DATE}\b|{SIGN})", " ", row.text)
        if role == "upd" and ("основание" in text or "приемки" in text):
            text = re.sub(r"\bдоговор на [^№]{1,200}№", "договор №", text)
        for match in REFERENCE.finditer(text):
            when, first, second, after = match.groups()
            number = (first or second).replace(" ", "")
            if not any(c.isalnum() for c in number) or number in {"от", "б/н"}:
                continue
            try:
                day = parse_date(when or after) if when or after else None
            except ValueError:
                fields.append(row.field(None))
                continue
            fields.append(row.field((number, day)))
    if fields and all(fields) and len({f.value[0] for f in fields}) == 1:
        dated = [f for f in fields if f.value[1]]
        if dated:
            return single(dated)
    return single(fields)


def month_period(year, month):
    return date(year, month, 1), date(year, month, monthrange(year, month)[1])


def period(rows, role):
    found = []
    for i, row in enumerate(rows):
        if "период" in row.text or "фактический срок" in row.text:
            match = WINDOW.search(row.text)
            refs = (row.ref,)
            if not match and i + 1 < len(rows) and rows[i + 1].page == row.page:
                match = WINDOW.search(row.text + " " + rows[i + 1].text)
                refs = tuple(dict.fromkeys((row.ref, rows[i + 1].ref)))
            if match:
                try:
                    found.append(Field(parse_period(match[1]), refs))
                except ValueError:
                    found.append(row.field(None))
        if role in {"financial", "report", "invoice", "act"}:
            for match in re.finditer(
                rf"\b(?:за|(?:отчетный )?период *:?) ({MONTH}) (\d{{4}})\b", row.text
            ):
                month, year = MONTH_NAMES.index(match[1]) + 1, int(match[2])
                if year:
                    found.append(row.field(month_period(year, month)))
        if role == "invoice":
            for month_name, year_text in BILL_MONTH.findall(row.text):
                if int(year_text):
                    found.append(
                        row.field(month_period(int(year_text), IN_MONTH[month_name]))
                    )
    return single(found)


EVENT_DAY = re.compile(
    rf"(\d{{1,2}})(?: *- *(\d{{1,2}}))?(?: ({'|'.join(MONTHS)})(?: (\d{{4}}))?)?"
)


def parse_event_days(text):
    # Убираем только пояснения о времени. Любой неразобранный день важен.
    text = re.sub(r"\((?:[^()\d]*\d{1,2}:\d{2})+[^()\d]*\)", "", text)
    days = set()
    month = year = None
    # В «3, 5 и 7 июня 2024» месяц и год относятся ко всем дням слева.
    for token in reversed(re.split(r"[,;]|\bи\b", text.rstrip(" ."))):
        match = EVENT_DAY.fullmatch(token.strip())
        if not match:
            raise ValueError("не удалось разобрать весь список дат")
        first, last, name, stamp = match.groups()
        if name:
            month = MONTHS.index(name) + 1
        if stamp:
            year = int(stamp)
        start, end = int(first), int(last or first)
        if month is None or year is None or start > end:
            raise ValueError("неполная дата или обратный диапазон")
        days.update(date(year, month, day) for day in range(start, end + 1))
    return frozenset(days)


def event_dates(rows):
    dates = []
    for i, row in enumerate(rows):
        if not row.text.startswith("выставка:"):
            continue
        parts = [row.text.removeprefix("выставка:").strip()]
        refs = [row.ref]
        balance = 0
        for j in range(i + 1, len(rows)):
            nxt = rows[j]
            if nxt.page != row.page or nxt.formula or nxt.text.startswith("выставка:"):
                break
            last = parts[-1]
            balance += last.count("(") - last.count(")")
            if (
                not balance
                and not last.endswith((",", ";", " и", "-"))
                and not nxt.text.startswith(("и ", ","))
            ):
                break
            refs.append(nxt.ref)
            parts.append(nxt.text)
        try:
            days = parse_event_days(" ".join(parts))
        except ValueError:
            days = None
        dates.append(Field(days, tuple(dict.fromkeys(refs))))
    return single(dates)


def compare_fields(result, code, label, fields):
    present = {role: field for role, field in fields.items() if field}
    if len(present) < 2:
        return
    refs = refs_for(*present.values())
    names = ", ".join(ROLES[role][0] for role in present)
    values = [field.value for field in present.values()]
    if code == "contract_ref":
        different = (
            len({v[0] for v in values}) > 1 or len({v[1] for v in values if v[1]}) > 1
        )
        if not all(v[1] for v in values):
            label = "Номер договора и доступные даты"
    else:
        different = len(set(values)) > 1
    if different:
        result.conflict(
            code,
            f"{label}. Обнаружены разные значения в документах «{names}».",
            refs,
            "Сопоставить указанные реквизиты и проверить принадлежность документов одному комплекту.",
        )
    else:
        result.compare(
            code,
            "covered",
            f"{label}. Значения совпадают в документах «{names}».",
            refs,
        )


@dataclass
class Position:
    number: str
    unit: str
    quantity: Field
    cost: Field
    rate: Field | None = None
    name: str = ""

    @property
    def key(self):
        return self.name, self.unit


def position(row, match, *, with_rate=False):
    number, name, unit, quantity, value = match.groups()
    if unit.startswith("мес"):
        unit = "месяц"
    cost = row.field(rubles(value))
    rate = None
    if with_rate:
        rate = cost
        cost = row.field(rubles(row.text[match.end() :]))
    return Position(
        number or "",
        unit.rstrip(".").replace(" ", ""),
        row.field(parse_number(quantity)),
        cost,
        rate,
        name.strip(" ,;"),
    )


def sum_rows(result, code, label, items, total, issues):
    if issues or not items or not total:
        result.manual(
            code,
            label,
            total,
            *issues[:3],
            reason="не все строки и общий итог удалось однозначно связать",
        )
    else:
        result.calculate(code, label, "sum", items, total)


def structured_table(result, doc):
    """Однозначная офисная таблица. Ячейки и формулы проверяет общий разбор."""
    if not any(p.cells for p in doc.fragments):
        return False
    budget = read_budget(doc)
    if not budget.entries:
        return False
    values, issues = [], list(budget.issues)
    for entry in budget.entries:
        if entry.quantity and entry.price and entry.amount:
            result.calculate(
                "archive_product",
                f"Стоимость позиции «{entry.name}»",
                "product",
                [entry.quantity, entry.price],
                entry.amount,
            )
            values.append(entry.amount)
        else:
            issues.append(Field(refs=(entry.row.id,)))
    sum_rows(
        result, "archive_table", "Сумма строк таблицы", values, budget.total, issues
    )
    return True


def estimate(result, rows):
    """В договоре учитываем только выделенное приложение с калькуляцией."""
    starts = [i for i, row in enumerate(rows) if row.text == "калькуляция"]
    if len(starts) != 1:
        return [], {}
    start = starts[0]
    items, issues, schedule = [], [], {}
    total = Field(refs=(rows[start].ref,))
    year = None
    for i in range(start + 1, len(rows)):
        row = rows[i]
        if row.text.startswith("приложение №"):
            break
        if row.text.startswith("итого"):
            values = amounts(row)
            if not values and i + 1 < len(rows):
                values = amounts(rows[i + 1])
            total = single(values)
            break
        if re.fullmatch(r"(?:19|20)\d{2}(?: год)?", row.text):
            year = int(row.text[:4])
        elif match := SCHEDULE.fullmatch(row.text):
            key = year, MONTH_NAMES.index(match[1]) + 1
            cost = row.field(rubles(match[3]))
            schedule[key] = single([schedule[key], cost]) if key in schedule else cost
            items.append(Position("", "месяц", row.field(int(match[2])), cost))
        elif match := ITEM.match(row.text):
            if not re.fullmatch(CASH, row.text[match.end() :]):
                issues.append(row.field(None))
                continue
            item = position(row, match, with_rate=True)
            result.calculate(
                "estimate_product",
                f"Стоимость по договору, позиция {item.number}",
                "product",
                [item.quantity, item.rate],
                item.cost,
            )
            items.append(item)
        elif (
            row.formula
            or MONEY.search(row.text)
            or re.search(rf"\b{UNIT} \d+ ", row.text)
        ):
            issues.append(row.field(None))
    sum_rows(
        result,
        "estimate_total",
        "Сумма строк приложения к договору",
        [p.cost for p in items],
        total,
        issues,
    )
    declared = labeled_money(rows[:start], CONTRACT_PRICE)
    if declared and total:
        result.calculate(
            "estimate_price",
            "Цена договора и итог его калькуляции",
            "equal",
            [declared],
            total,
            related=("estimate_total",),
        )
    return items, schedule


def check_positions(result, items, plan):
    # Нумерация отчёта за период может отличаться от нумерации калькуляции.
    rates = {}
    for entry in plan:
        if entry.rate:
            rates.setdefault(entry.key, []).append(entry.rate)
    if not rates:
        return
    counts = Counter(item.key for item in items)
    unresolved = {}
    for item in items:
        candidates = rates.get(item.key, [])
        if (
            not any(c.isalpha() for c in item.name)
            or len(candidates) != 1
            or counts[item.key] != 1
        ):
            if item.key not in unresolved:
                unresolved[item.key] = list(candidates)
            unresolved[item.key].append(item.cost)
            continue
        result.calculate(
            "position_price",
            f"Количество за период по цене договора, позиция «{item.name}»",
            "product",
            [item.quantity, candidates[0]],
            item.cost,
        )
    if unresolved:
        result.manual(
            "position_price",
            "Позиции калькуляции и финансового отчёта",
            *(field for fields in unresolved.values() for field in fields),
            reason="по наименованию и единице измерения нельзя однозначно выбрать ставку договора",
        )


def ledger(result, rows, plan):
    """Два различных столбца. Затраты исполнителя не равны сумме к оплате по смыслу."""
    titles = [r for r in rows if re.search(r"\bфактически(?:е)? затраты\b", r.text)]
    if len(titles) != 1:
        return Field(), Field()
    table = [r for r in rows if r.page == titles[0].page]
    if not any("калькуляция" in r.text for r in table):
        return Field(), Field()
    credit = any("к зачету" in r.text for r in table)
    return_credit = Field()
    items, expenses, issues, totals = [], [], [], []
    for i, row in enumerate(table):
        if row.text.startswith("итого"):
            totals = amounts(row)
            # У многострочной ячейки подпись бывает на строку ниже чисел.
            if not totals and i and re.fullmatch(rf"{CASH} {CASH}", table[i - 1].text):
                totals = amounts(table[i - 1])
            if (
                credit
                and len(totals) == 2
                and "без ндс" in row.text
                and i + 2 < len(table)
            ):
                vat, gross = table[i + 1 : i + 3]
                if vat.text.startswith("ндс") and gross.text.startswith("итого"):
                    tax, final = amounts(vat), amounts(gross)
                    if len(tax) == 1 and len(final) == 2:
                        result.calculate(
                            "expenses_vat",
                            "Затраты с учётом НДС",
                            "sum",
                            [totals[1], tax[0]],
                            final[0],
                        )
                        return_credit = final[1]
                        break
            break
        if match := ITEM.match(row.text):
            item = position(row, match)
            items.append(item)
            if not credit:
                tail = row.text[match.end() :]
                values = MONEY.findall(tail)
                if len(values) == 1:
                    expenses.append(row.field(rubles(values[0])))
        elif (
            row.formula
            or re.search(rf"\b{UNIT} \d+ ", row.text)
            or (
                re.match(r"^\d+(?:\.\d+)*\.? ", row.text)
                and MONEY.search(row.text)
                and not re.fullmatch(rf"{CASH} {CASH}", row.text)
                and not credit
            )
        ):
            issues.append(row.field(None))
    if not items or len(totals) != 2:
        result.manual(
            "financial_total",
            "Сводная таблица финансового отчёта",
            titles[0].field(None),
            *issues[:3],
            reason="нет однозначного итога по каждому столбцу",
        )
        return Field(), Field()
    sum_rows(
        result,
        "financial_total",
        "Калькуляция за период",
        [p.cost for p in items],
        totals[0],
        issues,
    )
    if issues:
        return Field(), Field()
    check_positions(result, items, plan)
    if credit:
        return totals[0], return_credit
    if len(items) == len(expenses):
        result.calculate(
            "expenses_total",
            "Фактические затраты за период",
            "sum",
            expenses,
            totals[1],
        )
    else:
        result.manual(
            "expenses_total",
            "Фактические затраты",
            totals[1],
            reason="не удалось отделить стоимость от реквизитов первичных документов",
        )
    return totals[0], Field()


def stated_total(rows):
    due = [
        row
        for row in rows
        if re.match(r"^(?:всего |итого |сумма )?к оплате\b", row.text)
    ]
    return labeled_money(due or rows, PERIOD_TOTAL, numeric=True)


def act_amounts(result, rows):
    """В двойной таблице акта последняя тройка относится к факту."""
    fact = False
    costs, issues = [], []
    subtotal = total = Field()
    for row in rows:
        if "фактически оказано" in row.text and "договором" in row.text:
            fact = True
        if not fact:
            continue
        if row.text.startswith(("всего", "итого")):
            values = amounts(row)
            if len(values) not in (2, 4):
                issues.append(row.field(None))
            elif row.text.startswith("всего"):
                subtotal = values[-1]
            else:
                total = values[-1]
                break
        elif not subtotal and (match := ITEM.match(row.text)):
            tail = row.text[match.end() :]
            actual = re.fullmatch(
                rf"{CASH} (\d{{1,24}}(?:,\d{{1,12}})?) ({CASH}) ({CASH})", tail
            )
            if actual:
                qty, rate, cost = actual.groups()
                costs.append(row.field(rubles(cost)))
                result.calculate(
                    "act_product",
                    "Стоимость фактически оказанных услуг",
                    "product",
                    [row.field(parse_number(qty)), row.field(rubles(rate))],
                    costs[-1],
                )
            elif not tail.endswith("- - -"):
                issues.append(row.field(None))
        elif (
            not subtotal
            and (row.formula or MONEY.search(row.text))
            and not row.text.endswith("- - -")
        ):
            issues.append(row.field(None))
    if fact and (costs or issues):
        sum_rows(
            result,
            "act_subtotal",
            "Услуги по акту до корректировок",
            costs,
            subtotal,
            issues,
        )
    payable = labeled_money(rows, PAYABLE)
    if total and payable:
        result.calculate(
            "act_total",
            "Фактический итог акта и сумма к уплате",
            "equal",
            [total],
            payable,
        )
    return subtotal, payable or total or stated_total(rows)


def upd_amount(result, rows):
    for row in rows:
        if not row.text.startswith("всего к оплате"):
            continue
        values = amounts(row)
        if len(values) == 3:
            result.calculate(
                "upd_vat",
                "УПД. Стоимость без налога и НДС",
                "sum",
                values[:2],
                values[2],
            )
            return values[2]
    return stated_total(rows)


def same_contract(a, b):
    return (
        a
        and b
        and a.value[0] == b.value[0]
        and (not a.value[1] or not b.value[1] or a.value[1] == b.value[1])
    )


def period_totals(result, totals, refs, periods):
    """Сравниваем группы одинаковых сумм без выбора «правильного» документа."""
    codes = {
        "act": "act_financial",
        "invoice": "invoice_total",
        "report": "report_total",
    }
    groups, pending = {}, []
    for role, value in totals.items():
        ref = refs[role]
        if not value or not ref:
            continue
        if not periods[role]:
            pending.append(value)
            continue
        groups.setdefault((ref.value[0], periods[role].value), {})[role] = value
    if (
        pending
        and sum(bool(f) for f in totals.values()) > 1
        and not any(p.issue for p in periods.values())
    ):
        result.manual(
            "period_total",
            "Итоги за период",
            *pending,
            reason="период расчёта не подтверждён для всех сумм",
        )
    for group in groups.values():
        if (
            len(group) < 2
            or len({refs[r].value[1] for r in group if refs[r].value[1]}) > 1
        ):
            continue
        distinct = {}
        for role, field in group.items():
            previous = distinct.setdefault(field.value, field)
            if previous is not field:
                result.calculate(
                    codes[role],
                    "Совпадающие итоги за период",
                    "equal",
                    [previous],
                    field,
                )
        if len(distinct) == 1:
            continue
        description = ", ".join(
            f"{ROLES[r][0]} - {show_money(f.value)}" for r, f in group.items()
        )
        message = f"В документах за один период указаны разные суммы. {description}"
        sources = refs_for(*group.values())
        if len(distinct) == 2:
            first, second = distinct.values()
            other = next(r for r, f in group.items() if f is second)
            result.calculate(
                codes[other], "Итоги документов за период", "equal", [first], second
            )
            result.findings[-1].update(sources=sources, explanation=message)
        else:
            result.conflict(
                "period_total",
                message,
                sources,
                "Сверить состав услуг и расчёты за этот период.",
            )


def check_primary(result, rows, refs, periods, ledger_total, credit, totals):
    docs = result.documents
    invoice = Field()
    if "act" in docs:
        subtotal, payable = act_amounts(result, rows["act"])
        if not payable:
            result.manual(
                "act_total", "Сумма к уплате по акту", Field(refs=fallback(docs["act"]))
            )
        elif not subtotal and matching_lines(docs["act"], PARTIAL).refs:
            result.manual(
                "act_total",
                "Итог акта",
                payable,
                reason="возможен расчёт за часть работ",
            )
        else:
            totals["act"] = payable
            if (
                ledger_total
                and subtotal
                and same_contract(refs["act"], refs["financial"])
                and periods["act"]
                and periods["act"].value == periods["financial"].value
            ):
                result.calculate(
                    "act_subtotal_financial",
                    "Калькуляция за период и услуги до корректировок",
                    "equal",
                    [ledger_total],
                    subtotal,
                )
    if "invoice" in docs:
        invoice = stated_total(rows["invoice"])
        if not invoice:
            result.manual(
                "invoice_total",
                "Итог счёта к оплате",
                Field(refs=fallback(docs["invoice"])),
            )
        elif partial := matching_lines(docs["invoice"], PARTIAL).refs:
            result.manual(
                "invoice_total",
                "Сумма счёта",
                invoice,
                Field(refs=partial),
                reason="возможен расчёт за часть работ",
            )
        else:
            totals["invoice"] = invoice
    period_totals(result, totals, refs, periods)
    if "upd" in docs:
        total = upd_amount(result, rows["upd"])
        if not total:
            result.manual(
                "upd_total",
                "Итог УПД",
                Field(refs=fallback(docs["upd"])),
                reason="не удалось отделить итог к оплате от налога и основы расчёта",
            )
        elif credit and same_contract(refs["financial"], refs["upd"]):
            if credit.value == total.value:
                result.calculate(
                    "upd_total", "Сумма к зачёту и итог УПД", "equal", [credit], total
                )
            else:
                result.manual(
                    "upd_total",
                    "Сумма к зачёту и итог УПД",
                    credit,
                    total,
                    reason="суммы различаются, объём поставки требует подтверждения",
                )
    if "payment" in docs:
        payment = docs["payment"]
        bill = docs.get("invoice")
        if any(p.ocr for d in (payment, bill) if d for p in d.fragments):
            result.manual(
                "payment_ref",
                "Основание платежа",
                Field(refs=fallback(payment)),
                reason="реквизиты требуют проверки по скану",
            )
            return
        check_payment_reference(result, payment, bill)
        basis = payment_basis(payment)
        if (
            basis
            and basis.value == primary_reference(bill, "invoice").value
            and invoice
        ):
            paid = amount(payment)
            if (
                paid
                and (paid.value == invoice.value or matching_lines(payment, FULL).refs)
                and not matching_lines(payment, PARTIAL).refs
            ):
                result.calculate(
                    "payment_total",
                    "Платёж по указанному счёту",
                    "equal",
                    [invoice],
                    paid,
                )
            else:
                result.manual(
                    "payment_total",
                    "Сумма платежа",
                    paid,
                    invoice,
                    reason="не подтверждена полная оплата одним платежом",
                )


def run_archive(docs: dict[str, Document]) -> dict:
    """Сверяет только факты из загруженных документов без внешних вызовов."""
    result = Result(docs)
    result.expected = {p.id for doc in docs.values() for p in doc.fragments}
    rows = {role: list(lines(doc)) for role, doc in docs.items()}
    # Приложения к финансовому отчёту часто содержат другие договоры и счета.
    covers = {
        role: [r for r in data if r.page in (None, 1)] for role, data in rows.items()
    }
    refs = {
        role: reference(rows[role] if role == "upd" else covers[role], role)
        for role in (*ARCHIVE_ROLES, *PRIMARY_ROLES)
        if role in docs and role != "payment"
    }
    compare_fields(result, "contract_ref", "Номер и дата договора", refs)
    missing = [role for role, ref in refs.items() if not ref]
    if missing:
        result.manual(
            "archive_reference",
            "Реквизиты договора",
            *(Field(refs=refs[role].refs or fallback(docs[role])) for role in missing),
            reason="нет однозначного номера на титуле или в основании документа",
            recommendation="Уточнить реквизиты по оригиналам. Совпадение ссылок в отчётах само по себе не подтверждает номер договора.",
        )
    periods = {
        role: period(rows[role] if role == "act" else covers[role], role)
        for role in refs
        if role != "contract"
    }
    compare_fields(result, "archive_period", "Отчётный период", periods)
    events = {role: event_dates(rows[role]) for role in ("contract", "report")}
    if any(field.issue for field in events.values()):
        result.manual(
            "event_dates",
            "Даты проведения выставки",
            *events.values(),
            reason="в расписании есть неоднозначные или некорректные даты",
        )
    else:
        compare_fields(result, "event_dates", "Даты проведения выставки", events)
    unclear = [
        r
        for r, field in periods.items()
        if field.issue or (not field and r in {"financial", "report"})
    ]
    if unclear:
        result.manual(
            "archive_period",
            "Отчётный период",
            *(Field(refs=periods[r].refs or fallback(docs[r])) for r in unclear),
            reason="границы периода указаны по-разному или не читаются однозначно",
        )
    with localcontext() as context:
        context.prec = 100
        plan, schedule = estimate(result, rows["contract"])
        structured_table(result, docs["contract"])
        if not same_contract(refs["contract"], refs["financial"]):
            plan, schedule = [], {}
        ledger_total, credit = ledger(result, rows["financial"], plan)
        financial = stated_total(covers["financial"])
        report = stated_total(covers["report"])
        if (
            "financial_total" not in result.checks
            and not structured_table(result, docs["financial"])
            and not financial
        ):
            result.manual(
                "financial_total",
                "Суммы финансового отчёта",
                Field(refs=financial.refs or fallback(docs["financial"])),
                reason="не выделены сводная таблица или сумма за отчётный период",
            )
        if isinstance(periods["financial"].value, tuple) and ledger_total and schedule:
            start, end = periods["financial"].value
            agreed = schedule.get((start.year, start.month))
            if agreed and (start, end) == month_period(start.year, start.month):
                result.calculate(
                    "month_price",
                    "Стоимость месяца по договору и калькуляции отчёта",
                    "equal",
                    [agreed],
                    ledger_total,
                )
        check_primary(
            result,
            rows,
            refs,
            periods,
            ledger_total,
            credit,
            {"financial": financial, "report": report},
        )
        check_expense_evidence(result, docs["financial"])
    output = result.finish()
    output["execution"]["reason"] = (
        "Сверка частичная. В покрытии учтены фрагменты, участвовавшие хотя бы в одной сверке. "
        "Содержание работ, изображения, распознанный текст сканов и комплектность приложений проверьте вручную."
    )
    return output
