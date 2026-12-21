"""Извлечение явно подписанных полей из уже прочитанных фрагментов."""

import re
from dataclasses import dataclass
from datetime import date

from auditor.rules_core import Field, money, normalize

PRIMARY_NAMES = {
    "act": "Акт",
    "invoice": "Счёт",
    "upd": "УПД",
    "payment": "Платёжное поручение",
}
PRIMARY_TYPES = {
    "act": r"акт(?:ы|ов|а)?(?: (?:сдачи[- ]приемки|приемки|выполненных работ|оказанных услуг)(?: (?:работ|услуг))?)?",
    "invoice": r"счет(?:а|ов|у)?(?: на оплату)?",
    "upd": r"(?:упд|универсальн(?:ый|ые|ого|ых) передаточн(?:ый|ые|ого|ых) документ(?:ы|ов|а)?)",
    "payment": r"платежн(?:ое|ые|ого|ых) поручени(?:е|я|й)",
}

MONTHS = [
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
]
DATE = (
    rf"(?:[0-9]{{4}}-[0-9]{{1,2}}-[0-9]{{1,2}}"
    rf"|[0-9]{{1,2}}[./-][0-9]{{1,2}}[./-][0-9]{{4}}"
    rf"|[0-9]{{1,2}} (?:{'|'.join(MONTHS)}) [0-9]{{4}})(?: г\.?)?"
)
NUM_SIGN = r"(?:№|n(?:o\.?|[°º]))"
IDENTIFIER = r"[\w]+(?: *[-./] *[\w]+)*"
CONTRACT_PREFIX = (
    r"(?:(?:по|к) )?договор(?:а|у)?"
    r"(?: (?:оказания услуг|подряда|поставки))?"
)
CONTRACT_LABEL = rf"(?:(?:основание|реквизиты договора) *: *)?{CONTRACT_PREFIX}"
AMOUNT_LABEL = {
    "application": r"(?:общая )?(?:сумма|стоимость|цена) договора|итого по договору",
    "other": (
        r"итого(?: к оплате| по документу| по договору| по отчету| с ндс| без ндс)?"
        r"|всего(?: к оплате| с ндс| без ндс)?|к оплате"
        r"|итоговая (?:сумма|стоимость)|сумма(?: к оплате| оплаты| платежа| по документу)?"
    ),
}
PERIOD_LABEL = r"период (?:выполнения работ|оказания услуг|работ)|сроки? (?:выполнения работ|оказания услуг)"
PHOTO_LABEL = r"дата (?:фото(?:графии)?|съемки|фотосъемки)"
INVOICE_BASIS = r"основание(?: платежа)?"
PAYMENT_PURPOSE = r"назначение платежа|оплата по"
PARTIAL = re.compile(
    r"\b(?:частичн\w* оплат\w*|оплат\w* частично|аванс\w*|предоплат\w*"
    r"|рассроч\w*|промежуточн\w*|за этап|за часть|не (?:в полном объеме|полностью)"
    r"|остаток (?:к оплате|оплачивается)|доплата)\b"
)
FULL = re.compile(
    r"^(?:назначение платежа *: *|основание платежа *: *)?"
    r"(?:в полном объеме|полная оплата|полный расчет|оплата 100 ?%|100 ?% оплата|"
    r"оплачено полностью)(?: по договору)?\.?$"
)
CURRENCY_LABEL = r"валюта(?: платежа| договора)?|единица измерения сумм"
RUBLE_CURRENCIES = re.compile(
    r"(?:рубль|рубли|рублей|рублях|руб\.?|российск(?:ий рубль|ие рубли|их рублях)|₽|rub|643)"
)


def lines(document):
    if document:
        for part in document.fragments:
            for line in part.text.splitlines():
                if value := normalize(line):
                    yield value, part.id


def fallback(document):
    return tuple(part.id for part in document.fragments[:1]) if document else ()


def candidates(document, label, value_starts=r"\S"):
    pattern = re.compile(rf"^(?:{label})(?: *[:=] *(.*)| +((?:{value_starts}).*)|$)")
    return [
        (match[1] or match[2] or "", ref)
        for line, ref in lines(document)
        if (match := pattern.fullmatch(line))
    ]


def read_field(document, label, pairs, parse, *, multiple=False):
    if not pairs:
        return Field(refs=fallback(document), issue=f"поле «{label}» не найдено")
    refs = tuple(dict.fromkeys(ref for _, ref in pairs))
    values = {}
    malformed = False
    for raw, ref in pairs:
        try:
            values.setdefault(parse(raw), []).append(ref)
        except ValueError:
            malformed = True
    if multiple:
        fields = tuple(
            Field(value, tuple(dict.fromkeys(value_refs)))
            for value, value_refs in values.items()
        )
        issue = (
            f"часть значений поля «{label}» не удалось распознать" if malformed else ""
        )
        return Field(fields, refs, issue)
    if malformed:
        return Field(refs=refs, issue=f"не удалось однозначно прочитать поле «{label}»")
    if len(values) != 1:
        return Field(refs=refs, issue=f"поле «{label}» содержит разные значения")
    return Field(next(iter(values)), refs)


def amount(document, application=False):
    label = AMOUNT_LABEL["application" if application else "other"]
    currencies = candidates(document, CURRENCY_LABEL)
    if any(not RUBLE_CURRENCIES.fullmatch(value) for value, _ in currencies):
        return Field(
            refs=tuple(dict.fromkeys(ref for _, ref in currencies)),
            issue="валюта или единица измерения отличается от рублей либо не распознана",
        )
    return read_field(
        document,
        "Сумма договора" if application else "Итого",
        candidates(document, rf"(?:{label})(?: *, *руб\.?| *\(руб\.?\))?", r"[0-9+\-]"),
        money,
    )


def parse_date(value):
    value = re.sub(r" г\.?$", "", value).strip()
    if re.fullmatch(r"[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}", value):
        year, month, day = map(int, value.split("-"))
    elif match := re.fullmatch(r"([0-9]{1,2})([./-])([0-9]{1,2})\2([0-9]{4})", value):
        day, month, year = map(int, (match[1], match[3], match[4]))
    else:
        match = re.fullmatch(
            rf"([0-9]{{1,2}}) ({'|'.join(MONTHS)}) ([0-9]{{4}})", value
        )
        if not match:
            raise ValueError("Дата должна содержать день, месяц и год")
        day, month, year = int(match[1]), MONTHS.index(match[2]) + 1, int(match[3])
    return date(year, month, day)


def parse_period(value):
    match = re.fullmatch(rf"(?:с )?({DATE}) *(?:-|по|до) *({DATE})", value.rstrip("."))
    if not match:
        raise ValueError("Не удалось прочитать границы периода")
    start, end = map(parse_date, match.groups())
    if start > end:
        raise ValueError("Границы периода указаны в обратном порядке")
    return start, end


def period(document):
    return read_field(
        document,
        "Период выполнения работ",
        candidates(document, PERIOD_LABEL),
        parse_period,
    )


def photo_dates(document):
    unverified = document.unverified_raster_pages if document else set()
    raster_pages = (document.raster_pages | unverified) if document else set()
    fragments = {part.id: part for part in document.fragments} if document else {}
    native_pairs = []
    raster_pairs = {}
    for raw, ref in candidates(document, PHOTO_LABEL):
        part = fragments[ref]
        pair = (raw.rstrip("."), ref)
        if part.page not in raster_pages:
            native_pairs.append(pair)
        # Текстовый слой растровой страницы может содержать только колонтитул.
        elif part.ocr and part.page not in unverified:
            raster_pairs.setdefault(part.page, []).append(pair)

    text_dates = (
        read_field(document, "Дата фото", native_pairs, parse_date, multiple=True)
        if native_pairs or not raster_pages
        else Field(())
    )
    dates = {item.value: list(item.refs) for item in text_dates.value or ()}
    pending = {}
    for page in sorted(raster_pages):
        page_dates = read_field(
            document, "Дата фото", raster_pairs.get(page, ()), parse_date, multiple=True
        )
        for item in page_dates.value or ():
            dates.setdefault(item.value, []).extend(item.refs)
        if page_dates.issue:
            pending[page] = Field(
                refs=tuple(part.id for part in fragments.values() if part.page == page),
                issue=(
                    "OCR не распознал часть дат фото на растровой странице"
                    if page_dates.value
                    else "на растровой странице нет даты фото, подтверждённой OCR"
                ),
            )
    photos = tuple(Field(value, tuple(refs)) for value, refs in dates.items())
    return Field(photos, text_dates.refs, text_dates.issue), pending


def parse_reference(raw, *, require_date=False):
    match = re.fullmatch(rf"(?:{NUM_SIGN} *)?({IDENTIFIER})(?: от ({DATE}))?\.?", raw)
    if not match or require_date and not match[2]:
        raise ValueError("Не удалось прочитать номер и дату")
    number = re.sub(r" *([-./]) *", r"\1", match[1])
    if not any(char.isalnum() for char in number) or number == "_":
        raise ValueError("Не удалось прочитать номер")
    when = parse_date(match[2]) if match[2] else None
    return number, when


def contract_reference(document):
    # Номер документа в его заголовке не является номером договора.
    pattern = re.compile(
        rf"^{CONTRACT_LABEL} *(?:: *|(?:{NUM_SIGN}|номер) *|(?=$))(.*)$"
    )
    pairs = [
        (match[1], ref)
        for line, ref in lines(document)
        if (match := pattern.fullmatch(line))
    ]
    return read_field(
        document, "Номер договора", pairs, lambda raw: parse_reference(raw)[0]
    )


def primary_reference(document, role):
    # Заголовок с номером отделён от назначения платежа и обычных упоминаний.
    name = PRIMARY_TYPES[role]
    pattern = re.compile(rf"^{name} *(?:: *|(?={NUM_SIGN}))[ ]*(.*)$")
    pairs = [
        (match[1], ref)
        for line, ref in lines(document)
        if (match := pattern.fullmatch(line))
    ]
    return read_field(
        document,
        f"{PRIMARY_NAMES[role]}, номер и дата",
        pairs,
        lambda raw: parse_reference(raw, require_date=True),
    )


def payment_basis(document):
    pattern = re.compile(
        rf"^(?:оплата по |по )?{PRIMARY_TYPES['invoice']} *(?:: *|(?={NUM_SIGN})) *(.*)$"
    )
    raw_pairs = candidates(document, INVOICE_BASIS)
    raw_pairs.extend(
        (raw, ref)
        for raw, ref in candidates(document, PAYMENT_PURPOSE)
        if re.search(r"\bсчет(?:а|у)?\b", raw)
        and not re.search(r"\bсчет[- ]фактур", raw)
    )
    pairs = [
        (match[1] if (match := pattern.fullmatch(raw)) else "", ref)
        for raw, ref in raw_pairs
    ]
    return read_field(
        document,
        "Основание платежа, номер и дата счёта",
        pairs,
        lambda raw: parse_reference(raw, require_date=True),
    )


def matching_lines(document, pattern):
    return Field(
        refs=tuple(
            dict.fromkeys(ref for line, ref in lines(document) if pattern.search(line))
        )
    )


@dataclass
class Requirements:
    required: dict[str, Field]
    refs: tuple[str, ...]
    complete: bool


def requirements(document):
    header = re.compile(
        r"^(?:требуется(?: предоставить| представить| приложить)?"
        r"|(?:необходимо|следует) (?:приложить|представить|предоставить)"
        r"|(?:подтверждающие|первичные|обязательные) документы"
        r"|перечень (?:подтверждающих|первичных|обязательных) документов)"
        r"(?: *: *(.*)| +(.+)|$)"
    )
    no_primary = re.compile(
        r"^(?:(?:первичные|подтверждающие) документы не (?:требуются|нужны)"
        r"|достаточно (?:итогового )?отчета)\.?$"
    )
    required = {}
    refs = []
    active = unknown = explicit_none = False
    for line, ref in lines(document):
        match = header.fullmatch(line)
        if no_primary.fullmatch(line):
            explicit_none = True
            active = False
            refs.append(ref)
            continue
        if match:
            active = True
            refs.append(ref)
            value = match[1] or match[2] or ""
            if not value:
                continue
        elif active:
            value = line
        else:
            continue
        value = re.sub(r"^(?:[-•] *|[0-9]+[.)] *)", "", value)
        for token in re.split(r" *[,;] *| и ", value.rstrip(".:;")):
            role = next(
                (
                    role
                    for role, name in PRIMARY_TYPES.items()
                    if re.fullmatch(name, token)
                ),
                None,
            )
            if role:
                required.setdefault(role, set()).add(ref)
                refs.append(ref)
            else:
                if match or not re.match(r"^[^:]+:", token):
                    unknown = True
                if not match:
                    active = False
    contradictory = bool(required) and explicit_none
    return Requirements(
        {}
        if contradictory
        else {
            role: Field(True, tuple(sorted(source_refs)))
            for role, source_refs in required.items()
        },
        tuple(dict.fromkeys(refs or fallback(document))),
        (bool(required) or explicit_none) and not unknown and not contradictory,
    )
