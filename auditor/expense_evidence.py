"""Сверка фактических затрат с первичными документами внутри одного отчёта."""

import re
from collections import Counter, defaultdict

from auditor.rules_core import RUBLES, Field, money, normalize
from auditor.rules_fields import (
    DATE,
    IDENTIFIER,
    NUM_SIGN,
    PARTIAL,
    PRIMARY_TYPES,
    parse_date,
)

_CASH = r"(?:\d{1,3}(?: \d{3})+|\d+)[,.-]\d{2}"
_VALUE = re.compile(rf"(?<!\S){_CASH}(?!\S)")
_ROW = re.compile(
    rf"^\d+(?:\.\d+)*\.? .*?\b(?:услуга|шт\.?|мес(?:яц|\.)?|ед\.?|час|компл\.?)"
    rf" \d+(?:[,.]\d+)? {_CASH} (.+)$"
)
_SHORT = r"\d{2}\.\d{2}\.\d{2}"
_DOCUMENT = (
    rf"\b({PRIMARY_TYPES['act']}|счет(?: на оплату)?|платежное поручение|п/п)"
    rf" *{NUM_SIGN} *({IDENTIFIER}) *от\b"
)
_REFERENCE = re.compile(rf"{_DOCUMENT} ({DATE}|{_SHORT})\.?")
_MENTION = re.compile(rf"{_DOCUMENT}(?: ({DATE}|{_SHORT})(?!\d))?")
_WRAPPED = re.compile(rf"\bакт *{NUM_SIGN} *{IDENTIFIER} *от$")
_PAYABLE = re.compile(r"^(?:(?:всего|итого) )?к оплате *:? *(.+)$")
_PAID = re.compile(r"^сумма(?: платежа)? *:? *(.+)$")
_EXCLUDED = re.compile(r"\b(?:табел\w*|зарплат\w*|заработн\w* плат\w*|з/п|к зачету|без ндс)\b")


def _key(match):
    title, number, when = match.groups()
    kind = "акт" if title.startswith("акт") else "счёт" if title.startswith("счет") else "платёж"
    try:
        day = when if not when or re.fullmatch(_SHORT, when) else parse_date(when)
    except ValueError:
        day = None
    return kind, number.replace(" ", ""), day


def _reference(text):
    match = _REFERENCE.fullmatch(text)
    if match and any(ch.isdigit() for ch in match[2]):
        kind, number, day = _key(match)
        if day is not None:
            return kind, number, day


def _amount(raw):
    return money(re.sub(r"-(?=\d{2}$)", ",", raw))


def _total(lines, kind):
    pattern = _PAID if kind == "платёж" else _PAYABLE
    totals = [(m[1], ref) for text, ref in lines if (m := pattern.match(text))]
    if len(totals) != 1 or any(PARTIAL.search(t) or _EXCLUDED.search(t) for t, _ in lines):
        return None
    raw, ref = totals[0]
    raw = re.sub(rf" *{RUBLES}$", "", raw)
    try:
        if re.fullmatch(_CASH, raw):
            return Field(_amount(raw), (ref,))
        # В акте три столбца допустимы только при проверяемой сумме базы и налога.
        if kind == "акт" and re.fullmatch(rf"{_CASH} {_CASH} {_CASH}", raw):
            base, vat, gross = map(_amount, _VALUE.findall(raw))
            if base + vat == gross:
                return Field(gross, (ref,))
    except ValueError:
        return None


def _row_reference(lines, index, middle):
    if key := _reference(middle):
        return key
    # В многострочной ячейке номер акта бывает над строкой сумм, дата -
    # между суммами или в следующей строке той же ячейки.
    if not index or sum(bool(_ROW.match(line)) for line in lines) != 1:
        return None
    prefix = _WRAPPED.search(lines[index - 1])
    if not prefix or len(re.findall(r"\bакт\b", " ".join(lines))) != 1:
        return None
    if not middle and index + 1 < len(lines):
        middle = lines[index + 1]
    if day := re.search(rf"(?:^| )({DATE}|{_SHORT})(?=,|$)", middle):
        return _reference(prefix[0] + " " + day[1])


def _expenses(parts):
    for part in parts:
        lines = [normalize(line) for line in part.text.splitlines()]
        for i, line in enumerate(lines):
            if line.startswith("итого"):
                return
            row = _ROW.match(line)
            if not row:
                continue
            values = list(_VALUE.finditer(row[1]))
            if len(values) != 1:
                continue
            value = values[0]
            key = _row_reference(lines, i, row[1][:value.start()].strip())
            if not key:
                continue
            text = " ".join(lines) if len(lines) > 1 and not _reference(row[1][:value.start()].strip()) else line
            try:
                amount = None if PARTIAL.search(text) or _EXCLUDED.search(text) else _amount(value[0])
            except ValueError:
                amount = None
            yield key, Field(amount, (part.id,))


def check_expense_evidence(result, document):
    """Сравниваем только пары один к одному. Пропуски не порождают замечаний."""
    pages = defaultdict(list)
    for part in document.fragments:
        if part.page is not None:
            pages[part.page].append(part)
    tables = []
    evidence = defaultdict(list)
    for page, parts in pages.items():
        lines = [(normalize(s), p.id) for p in parts for s in p.text.splitlines()]
        text = " ".join(s for s, _ in lines)
        if any(p.ocr or p.cells for p in parts):
            continue
        if "калькуляция" in text and re.search(r"\bфактически(?:е)? затраты\b", text):
            if "документ" in text and "к зачету" not in text and "без ндс" not in text:
                tables.append(page)
            continue
        titles = [(key, ref) for s, ref in lines if (key := _reference(s))]
        for key, ref in titles:
            kind, number, day = key
            if isinstance(day, str):
                continue
            total = _total(lines, kind) if len(titles) == 1 else None
            source = Field(total.value, (total.refs[0], ref)) if total else None
            # Сокращённая дата допустима лишь при единственной полной дате в приложениях.
            for date in (day, day.strftime("%d.%m.%y")):
                evidence[kind, number, date].append((key, source))

    if len(tables) != 1:
        return
    table = pages[tables[0]]
    # Считаем ссылки до разбора строк и сумм. Неразобранная дата может
    # относиться к любому документу того же вида с тем же номером.
    text = normalize(" ".join(part.text for part in table))
    mentions = Counter(_key(match) for match in _MENTION.finditer(text))
    pairs = defaultdict(list)
    for key, expense in _expenses(table):
        if len(evidence[key]) == 1:
            full_key, source = evidence[key][0]
            pairs[full_key].append((expense, source))
    for (kind, number, day), candidates in pairs.items():
        uses = sum(mentions[kind, number, date] for date in (day, day.strftime("%d.%m.%y"), None))
        if uses != 1 or len(candidates) != 1:
            continue
        expense, source = candidates[0]
        if expense and source:
            result.calculate("expense_evidence", f"Фактические затраты и подтверждающий документ ({kind})",
                             "equal", [source], expense)
