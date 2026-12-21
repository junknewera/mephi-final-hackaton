"""Извлечение явно подписанных полей из уже прочитанных фрагментов."""

import re
from dataclasses import dataclass
from datetime import date

from auditor.rules_core import Field, clean, money, normalize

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
    r"(?:(?:по|к) )?договор(?:а|у|ом|е)?"
    r"(?: (?:оказания услуг|подряда|поставки))?"
)
CONTRACT_LABEL = rf"(?:(?:основание|реквизиты договора) *: *)?{CONTRACT_PREFIX}"
AMOUNT_LABEL = {
    "application": r"(?:общая )?(?:сумма|стоимость|цена) договора|итого по договору",
    "other": (
        r"итого(?: к оплате| по документу| по договору| по отчету| с ндс| без ндс)?"
        r"|всего(?: к оплате| с ндс| без ндс)?|к оплате"
        r"|итоговая (?:сумма|стоимость)|итог отчета|общая сумма"
        r"|сумма(?: к оплате| оплаты| платежа| по документу| по отчету)?"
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


def unwrap_fields(text, report):
    # Снимаем переносы только внутри распознанного реквизита. Остальные
    # границы строк сохраняем, чтобы не приклеить к нему соседнее поле.
    if "\n" not in text:
        return text
    text = "\n".join(clean(line) for line in text.splitlines())
    flat = text.replace("\n", " ").lower()
    chars = list(text)
    patterns = (WRAPPED_REFERENCE, WRAPPED_TOTAL) if report else (WRAPPED_REFERENCE,)
    for pattern in patterns:
        previous = 0
        for match in pattern.finditer(flat):
            start, end = match.span()
            if pattern is WRAPPED_TOTAL:
                # Уточнение «по позиции» или «аванс» может остаться выше.
                prior = re.split(r"[.!?;] ", flat[previous:start].rstrip())[-1]
                if local := LOCAL_AMOUNT.search(prior) or PARTIAL.search(prior):
                    start = flat.rfind(prior, previous, start) + local.start()
                previous = end
            if "\n\n" not in text[start:end]:
                chars[start:end] = text[start:end].replace("\n", " ")
    return "".join(chars)


def field_lines(document):
    # Перенос PDF может отделять подпись от значения в пределах страницы.
    for part in document.fragments if document else ():
        text = re.sub(
            rf"({PHOTO_LABEL}) *([:=]?) *\r?\n *(?=\d)",
            r"\1\2 ",
            part.text.replace("ё", "е").replace("Ё", "Е"),
            flags=re.IGNORECASE,
        )
        for line in unwrap_fields(text, document.role == "report").splitlines():
            local_item = False
            for clause in re.split(r"(?<=[.!?;])\s+(?=[А-ЯЁA-Z])", line):
                if value := normalize(clause):
                    if document.role == "report" and re.search(
                        r"\b(?:задач[аеиуы]|позици[яию]|работа|этап)\s*(?:№|#|\d|:)",
                        value,
                    ):
                        local_item = True
                    if (
                        local_item
                        and re.search(
                            rf"\b(?:общ|итогов|суммарн)(?:ая|ую|ой|ей) {TOTAL_NOUN}\b",
                            value,
                        )
                        and not re.search(
                            r"\b(?:по отчету|всех работ|всех услуг)\b", value
                        )
                    ):
                        continue
                    yield value, part.id


def fallback(document):
    return tuple(part.id for part in document.fragments[:1]) if document else ()


def candidates(document, label, value_starts=r"\S", *, source=lines):
    pattern = re.compile(rf"^(?:{label})(?: *[:=] *(.*)| +((?:{value_starts}).*)|$)")
    return [
        (match[1] or match[2] or "", ref)
        for line, ref in source(document)
        if (match := pattern.fullmatch(line))
    ]


def read_field(document, label, pairs, parse, *, multiple=False):
    if not pairs:
        return Field(
            refs=fallback(document), issue=f"поле «{label}» не найдено", absent=True
        )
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


# Для свободного текста нужны одновременно общий охват и денежная единица.
TOTAL_NOUN = r"(?:сумм(?:а|у|е|ы|ой)|стоимост(?:ь|и|ью)|цен(?:а|у|е|ы|ой))"
TOTAL_SCOPE = r"(?:(?:всех )?(?:выполненных |оказанных )?(?:работ|услуг)|по (?:всему )?(?:документу|отчету|договору)|по смете)"
REPORT_SUM = re.compile(
    rf"\b(?:(?:(?:общ|итогов|суммарн)(?:ая|ую|ой|ей) {TOTAL_NOUN}|итог(?:о)?|всего)"
    rf"(?: {TOTAL_SCOPE})?|{TOTAL_NOUN} {TOTAL_SCOPE}"
    rf"|(?:работы|услуги|отчет) (?:выполнены |оказаны )?на сумму"
    rf"|(?:в отчете|по отчету) (?:\w+ )?{TOTAL_NOUN})"
    r" *(?:[:=-] *)?(?:(?:состав(?:ил[аио]?|ляет)|равн[аоы]|в размере|в сумме|в) )?"
    r"(\d(?:[\d ,.]*\d)?) *(?:руб(?:лей|ля|ль|лю|лях|ли)?|₽|р\.|rub)"
    r"(?!\w|\.? *(?:/|за час|в час|за штуку))"
)
LOCAL_AMOUNT = re.compile(
    r"\b(?:задач[аеиуы]|позици[яиюй]|этап[ауы]?|строк[аеуи]|аванс\w*|"
    r"платеж\w*|частичн\w*|предоплат\w*|остаток|доплат\w*)\b"
)
REPORT_LABEL = AMOUNT_LABEL["other"] + r"|общая стоимость"
WRAPPED_TOTAL = re.compile(
    rf"{REPORT_SUM.pattern}(?:\.? *(?:или|либо|/|-) *\d+)?"
    rf"|\b(?:{REPORT_LABEL}) *[:=]? *(?:\d(?:[\d ,.]*\d)?|(?:по )?{LOCAL_AMOUNT.pattern})"
)


def report_amounts(document, label):
    direct = re.compile(rf"^(?:{label})(?: *[:=] *(.*)| +([0-9+\-].*)|$)")
    for line, ref in field_lines(document):
        if LOCAL_AMOUNT.search(line) or PARTIAL.search(line):
            continue
        if re.search(
            r"\bза (?!все работы\b|все услуги\b)\w+ на (?:общую |итоговую )?сумму\b",
            line,
        ):
            continue
        found = list(REPORT_SUM.finditer(line))
        if found:
            for match in found:
                # Альтернативы одного итога не разрешаем выбором первого числа.
                if re.match(r"\.? *(?:или|либо|/|-) *\d", line[match.end() :]):
                    yield "", ref
                else:
                    yield match[1], ref
        elif match := direct.fullmatch(line):
            raw = match[1] or match[2] or ""
            if not re.search(
                r"(?:руб\.?|₽|рублей|р\.) *(?:/|в час|за час|за штуку)", raw
            ) and not re.fullmatch(DATE, raw):
                yield raw, ref


def amount(document, application=False):
    label = AMOUNT_LABEL["application" if application else "other"]
    if not application and document and document.role == "report":
        label = REPORT_LABEL
    currencies = candidates(document, CURRENCY_LABEL)
    if any(not RUBLE_CURRENCIES.fullmatch(value) for value, _ in currencies):
        return Field(
            refs=tuple(dict.fromkeys(ref for _, ref in currencies)),
            issue="валюта или единица измерения отличается от рублей либо не распознана",
        )
    label = rf"(?:{label})(?: *, *руб\.?| *\(руб\.?\))?"
    pairs = (
        list(report_amounts(document, label))
        if document and document.role == "report"
        else candidates(document, label, r"[0-9+\-]", source=field_lines)
    )
    return read_field(
        document, "Сумма договора" if application else "Итого", pairs, money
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
    pairs = candidates(document, PHOTO_LABEL, source=field_lines)
    for raw, ref in pairs:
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
    return Field(photos, text_dates.refs, text_dates.issue, absent=not pairs), pending


def parse_reference(raw, *, require_date=False):
    match = re.fullmatch(rf"(?:{NUM_SIGN} *)?({IDENTIFIER})(?: от ({DATE}))?\.?", raw)
    if not match or require_date and not match[2]:
        raise ValueError("Не удалось прочитать номер и дату")
    number = re.sub(r" *([-./]) *", r"\1", match[1])
    if not any(char.isalnum() for char in number) or number == "_":
        raise ValueError("Не удалось прочитать номер")
    when = parse_date(match[2]) if match[2] else None
    return number, when


# Номер заявки, сумма и предмет договора могут идти в том же предложении.
CONTRACT_MARKER = re.compile(
    rf"(?:^{CONTRACT_LABEL} *(?:: *|(?=$))|\b{CONTRACT_PREFIX} *(?:{NUM_SIGN}|номер\b) *"
    rf"|^номер договора\b *[:=]? *)"
)
# Точка внутри номера пишется слитно. Перед пробелом или переносом
# она завершает предложение, даже если следующее начинается с даты.
CONTRACT_ID = r"\w+(?:(?: *[-/] *|\.)\w+)*"
CONTRACT_VALUE = re.compile(
    rf"((?:{NUM_SIGN} *)?{CONTRACT_ID}(?: от {DATE})?)(\.?)(?:[,;] *| +)(.+)"
)
NEXT_FIELD = re.compile(rf"(?:и )?(?:заявк[аеиу]|договор[ау]?) *(?:{NUM_SIGN}|номер\b)")
WRAPPED_REFERENCE = re.compile(
    rf"\b(?:{CONTRACT_PREFIX} *(?:{NUM_SIGN}|номер\b|:)|номер договора\b *[:=]?) *"
    rf"(?=[\w./-]*\d|[а-яa-z]+ *[-./] *\w){CONTRACT_ID}"
    rf"(?: от (?:{DATE}|\S+))?(?:[,;]? (?:{NEXT_FIELD.pattern}|(?:или|либо|вместо|не)\b)|, \w+)?"
)
CONTRACT_REQUIRED = re.compile(
    r"\b(?:указать|привести|указывается|содержать|включить|обязателен)\b.{0,50}\bномер договора\b"
    r"|\bномер договора\b.{0,50}\b(?:указать|обязателен|должен быть указан)\b"
)
PHOTO_REQUIRED = re.compile(
    r"\b(?:дат[ау] (?:фото|съемки|фотосъемки)|сфотографировать)\b"
    r"|\b(?:приложить|представить|предоставить|включить|добавить|сделать|требу(?:ется|ются))\b"
    r".{0,55}\b(?:фото\w*|сним\w*)\b"
    r"|\b(?:фото\w*|сним\w*)\b.{0,45}\b(?:приложить|обязательны|требуются)\b"
)
PHOTO_EVIDENCE = re.compile(
    r"(?:^|[.!?] )(?:фото|фотография|снимок)\b|\b(?:приложен\w*|прилага\w*) (?:фото\w*|сним\w*)\b"
    r"|\b(?:фото\w*|сним\w*) (?:прилага\w*|приложен\w*)\b"
)


def contract_number(raw):
    # Отделяем явный номер от следующего реквизита или продолжения фразы.
    # Варианты номера и повреждённую дату оставляем для ручной сверки.
    if match := CONTRACT_VALUE.fullmatch(raw):
        value, stop, tail = match.groups()
        prose = (stop or re.match(r"[а-я]{2,}\b", tail)) and not re.match(
            r"(?:от|или|либо|вместо|не|до|по)\b", tail
        )
        if NEXT_FIELD.match(tail) or (prose and any(c.isdigit() for c in value)):
            raw = value
    return parse_reference(raw)[0]


def contract_reference(document):
    pairs = []
    for line, ref in field_lines(document):
        for marker in CONTRACT_MARKER.finditer(line):
            pairs.append((line[marker.end() :].strip(), ref))
    return read_field(document, "Номер договора", pairs, contract_number)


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
    mentioned: bool


def requirements(document):
    header = re.compile(
        r"^(?:требуется(?: предоставить| представить| приложить)?"
        r"|(?:(?:необходимо|следует) )?(?:приложить|представить|предоставить)"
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
    primary_context = re.compile(
        r"\b(?:комплект(?: по| документов)|перечень документов"
        r"|(?:подтверждающие|первичные|обязательные) документы"
        rf"|{'|'.join(PRIMARY_TYPES.values())})\b"
    )
    active = unknown = explicit_none = mentioned = False
    for line, ref in lines(document):
        match = header.fullmatch(line)
        if primary_context.search(line):
            mentioned = True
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
        mentioned or bool(required) or explicit_none,
    )
