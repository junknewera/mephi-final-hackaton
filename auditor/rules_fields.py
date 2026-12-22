"""Извлечение явно подписанных полей из уже прочитанных фрагментов."""

import re
from dataclasses import dataclass
from datetime import date

from auditor.rules_core import CENT, DASHES, Field, money, normalize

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
# Табуляция перед новой меткой разделяет поля, перед значением связывает ячейки.
TAB_FIELD = re.compile(
    rf"\t+(?= *(?:[а-яa-z][^\t\r\n:=]*[:=]|(?:{AMOUNT_LABEL['application']}|"
    rf"{AMOUNT_LABEL['other']}|общая стоимость|{CURRENCY_LABEL}|{PHOTO_LABEL}|"
    rf"{PERIOD_LABEL}|номер договора|{CONTRACT_LABEL})\b))",
    re.IGNORECASE,
)


def field_text(part, *, original=False):
    # В тексте строки XLSX границы ячеек заменены обычными пробелами.
    text = "\t".join(cell.text for cell in part.cells) if part.cells else part.text
    if not original:
        text = text.replace("ё", "е").replace("Ё", "Е")
    return TAB_FIELD.sub("\n", text)


def lines(document):
    if document:
        for part in document.fragments:
            for line in field_text(part).splitlines():
                if value := normalize(line):
                    yield value, part.id


def unwrap_fields(text, report):
    # Снимаем переносы только внутри распознанного реквизита. Остальные
    # границы строк сохраняем, чтобы не приклеить к нему соседнее поле.
    if "\n" not in text:
        return text
    text = "\n".join(" ".join(line.split()) for line in text.splitlines())
    flat = text.translate(DASHES).replace("\n", " ").lower()
    chars = list(text)
    for pattern in (WRAPPED_REFERENCE, WRAPPED_TOTAL if report else WRAPPED_KOPECKS):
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


def join_issue_date(text):
    if "\n" not in text:
        return text
    # Склеиваем только части даты после «от». Новое предложение
    # может начинаться датой сразу после точки в конце номера.
    return re.sub(
        r"(\bот\s+\d{1,4}[./-])[ \t]*(?:\r?\n[ \t]*)?"
        r"(\d{1,2}[./-])[ \t]*(?:\r?\n[ \t]*)?(\d{1,4})\b",
        r"\1\2\3",
        text,
        flags=re.IGNORECASE,
    )


def field_lines(document, *, contract=False):
    # Перенос PDF может отделять подпись от значения в пределах страницы.
    boundary = r"(?<=[.!?;])\s+(?=[А-ЯЁA-Z])"
    if contract:
        # После сокращения знак номера и значение остаются в одном поле.
        boundary = rf"(?<!\b[Nn]\.)(?<!\b[Nn][Oo]\.){boundary}"
    for part in document.fragments if document else ():
        text = re.sub(
            rf"({PHOTO_LABEL}) *([:=]?) *\r?\n *(?=\d)",
            r"\1\2 ",
            field_text(part, original=contract),
            flags=re.IGNORECASE,
        )
        if contract:
            text = join_issue_date(text)
        for line in unwrap_fields(text, document.role == "report").splitlines():
            local_item = False
            for clause in re.split(boundary, line):
                if value := normalize(clause):
                    if document.role == "report" and re.search(
                        r"\b(?:задач[аеиуы]|позици[яию]|работа|услуга|этап)\s*(?:№|#|\d|:|«|\")",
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
                    yield (" ".join(clause.split()) if contract else value), part.id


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
        issue = f"не удалось однозначно прочитать поле «{label}»" if malformed else ""
        return Field(fields, refs, issue)
    if malformed:
        return Field(refs=refs, issue=f"не удалось однозначно прочитать поле «{label}»")
    if len(values) != 1:
        return Field(refs=refs, issue=f"поле «{label}» содержит разные значения")
    return Field(next(iter(values)), refs)


RUBLE_UNIT = r"(?:руб(?:лей|ля|ль|лю|лях|ли)?\.?|₽|р\.|rub)(?![а-яa-z])"
KOPECK_UNIT = r"коп(?:еек|ейк[аиу])?\.?(?!\w)"
KOPECKS = rf" *(?:и )?([+-]?\d+(?:[.,]\d+)?) *{KOPECK_UNIT}"
WRAPPED_KOPECKS = re.compile(rf"(?<=\d) *{RUBLE_UNIT}{KOPECKS}")
RUBLE_VALUE = re.compile(rf"(\d(?:[\d ,.]*\d)?) *{RUBLE_UNIT}(?:{KOPECKS})?")


def parse_amount(raw):
    match = RUBLE_VALUE.fullmatch(raw)
    if not match:
        return money(raw)
    rubles, kopecks = match.groups()
    value = money(rubles)
    if kopecks is None:
        return value
    if not re.fullmatch(r"[0-9]{1,2}", kopecks) or re.search(r"[.,]\d{1,2}$", rubles):
        raise ValueError("Копейки указаны неоднозначно")
    return value + int(kopecks) * CENT


# Для свободного текста нужны одновременно общий охват и денежная единица.
TOTAL_NOUN = r"(?:сумм(?:а|у|е|ы|ой)|стоимост(?:ь|и|ью)|цен(?:а|у|е|ы|ой))"
TOTAL_SCOPE = r"(?:(?:всех )?(?:выполненных |оказанных )?(?:работ|услуг)|по (?:всему )?(?:документу|отчету|договору)|по смете)"
REPORT_SUM = re.compile(
    rf"\b(?:(?:(?:общ|итогов|суммарн)(?:ая|ую|ой|ей) {TOTAL_NOUN}|итог(?:о)?|всего)"
    rf"(?: {TOTAL_SCOPE})?|{TOTAL_NOUN} {TOTAL_SCOPE}"
    rf"|(?:работы|услуги|отчет) (?:выполнены |оказаны )?на сумму"
    rf"|(?:в отчете|по отчету) (?:\w+ )?{TOTAL_NOUN})"
    r" *(?:[:=-] *)?(?:(?:состав(?:ил[аио]?|ляет)|равн[аоы]|в размере|в сумме|в) )?"
    rf"({RUBLE_VALUE.pattern})"
)
LOCAL_AMOUNT = re.compile(
    r"\b(?:задач[аеиуы]|позици[яиюй]|этап[ауы]?|строк[аеуи]|аванс\w*|"
    r"работ[аеу]|услуг[аеу]|(?:одной|этой|каждой|стоимость|цена) (?:работы|услуги)|"
    r"одн(?:а|ой|у) из (?:работ|услуг)|"
    r"платеж\w*|частичн\w*|предоплат\w*|остаток|доплат\w*)\b"
)
RATE_SUFFIX = re.compile(r" *(?:/|за час|в час|за штуку)")
AMOUNT_BREAK = re.compile(
    rf"(?<=\d) *(?P<unit>{RUBLE_UNIT}|{KOPECK_UNIT})"
    r"(?: *[,;(](?! *(?:или|либо)\b) *| +(?:и )?"
    r"(?=в том числе |включая |из них |с учетом |аванс\b|предоплата\b|итог|общая ))"
)
PAYMENT_AMOUNT = re.compile(
    rf"{PARTIAL.pattern} *(?:[:=-] *)?"
    rf"(?:(?:состав(?:ил[аио]?|ляет)|в размере|на сумму) )?{RUBLE_VALUE.pattern}"
)
ALTERNATIVE = r"[.,]? *(?:или|либо|/|-) *\d"
REPORT_LABEL = AMOUNT_LABEL["other"] + r"|общая стоимость"
WRAPPED_TOTAL = re.compile(
    rf"{REPORT_SUM.pattern}(?:{ALTERNATIVE}+)?"
    rf"|\b(?:{REPORT_LABEL}) *[:=]? *(?:\d(?:[\d ,.]*\d)?|(?:по )?{LOCAL_AMOUNT.pattern})"
)


def amount_lines(document):
    # Уточнение «частичная оплата» относится к сумме. Для отдельного
    # платежа нужно собственное значение или явная расшифровка итога.
    for line, ref in field_lines(document):
        start = 0
        if PARTIAL.search(line):
            for boundary in AMOUNT_BREAK.finditer(line):
                tail = line[boundary.end() :]
                if not (
                    PARTIAL.search(line[start : boundary.start()])
                    or re.match(r"(?:в том числе|включая|из них|с учетом)\b", tail)
                    or PAYMENT_AMOUNT.search(tail)
                ):
                    continue
                yield line[start : boundary.end("unit")], ref
                start = boundary.end()
        yield line[start:], ref


def report_amounts(document, label):
    direct = re.compile(rf"^(?:{label})(?: *[:=] *(.*)| +([0-9+\-].*)|$)")
    for line, ref in amount_lines(document):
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
                tail = line[match.end() :]
                if re.match(ALTERNATIVE, tail):
                    yield "", ref
                elif not RATE_SUFFIX.match(tail):
                    yield match[1], ref
        elif match := direct.fullmatch(line):
            raw = match[1] or match[2] or ""
            if not re.search(
                rf"(?:{RUBLE_UNIT}|{KOPECK_UNIT}){RATE_SUFFIX.pattern}", raw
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
        else candidates(document, label, r"[0-9+\-]", source=amount_lines)
    )
    return read_field(
        document, "Сумма договора" if application else "Итого", pairs, parse_amount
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


def photo_items(field: Field) -> tuple[Field, ...]:
    # При частичном распознавании сохраняются все успешно прочитанные даты.
    return field.value if isinstance(field.value, tuple) else ()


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
    dates = {item.value: list(item.refs) for item in photo_items(text_dates)}
    pending = {}
    for page in sorted(raster_pages):
        page_dates = read_field(
            document, "Дата фото", raster_pairs.get(page, ()), parse_date, multiple=True
        )
        for item in photo_items(page_dates):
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


def parse_reference(raw, *, require_date=False, allow_sign=True):
    sign = rf"(?:{NUM_SIGN} *)?" if allow_sign else ""
    match = re.fullmatch(rf"{sign}({IDENTIFIER})(?: от ({DATE}))?\.?", raw)
    if not match or require_date and not match[2]:
        raise ValueError("Не удалось прочитать номер и дату")
    number = re.sub(r" *([-./]) *", r"\1", match[1])
    if not any(char.isalnum() for char in number) or number == "_":
        raise ValueError("Не удалось прочитать номер")
    when = parse_date(match[2]) if match[2] else None
    return number, when


# Знак номера поглощается только здесь. За явной меткой слитные буквы
# принадлежат идентификатору, после слова «договор» допустимо также No123.
CONTRACT_SIGN = rf"(?:№|#|n[°º]|no?\.|no?(?= +(?!(?:от|и|заявк[аеиу]|{CONTRACT_PREFIX}|номер договора)\b)\w))"
CONTRACT_FIELD = (
    rf"(?:{CONTRACT_LABEL} *:|номер договора\b *[:=]?) *(?:{CONTRACT_SIGN} *)?"
)
CONTRACT_NUMBER_MARK = (
    rf"(?:{CONTRACT_SIGN}|no?(?=\d)|номер\b *[:=]? *(?:{CONTRACT_SIGN})?)"
)
CONTRACT_LINK = rf"{CONTRACT_PREFIX} *{CONTRACT_NUMBER_MARK} *"
CONTRACT_MARKER = re.compile(
    rf"(?:^{CONTRACT_LABEL} *$|(?:^|(?<=[,;]) *|(?<= и )){CONTRACT_FIELD}|\b{CONTRACT_LINK})"
)
# Точка внутри номера пишется слитно. Перед пробелом или переносом
# она завершает предложение, даже если следующее начинается с даты.
CONTRACT_ID = r"\w+(?:(?: *[-/] *|\.)\w+)*"
CONTRACT_VALUE = re.compile(rf"({CONTRACT_ID}(?: от {DATE})?)(\.?)(?:[,;] *| +)(.+)")
REQUEST_FIELD = rf"заявк[аеиу] *{CONTRACT_NUMBER_MARK}"
NEXT_FIELD = re.compile(rf"(?:и )?(?:{REQUEST_FIELD}|{CONTRACT_FIELD}|{CONTRACT_LINK})")
WRAPPED_REFERENCE = re.compile(
    rf"\b(?:{CONTRACT_FIELD}|{CONTRACT_LINK})"
    rf"(?=[\w./-]*\d|[а-яa-z]+ *[-./] *\w|[a-z]+(?:$|[.,;]| (?:от\b|{NEXT_FIELD.pattern})))"
    rf"{CONTRACT_ID}(?: от (?:{DATE}|\S+))?"
    # Следующий договор должен сам захватить переносы своего номера.
    rf"(?:[,;]? (?:и )?{REQUEST_FIELD}|(?:[,;] (?:и )?| и )(?={CONTRACT_FIELD}|{CONTRACT_LINK})"
    r"|[,;]? (?:или|либо|вместо|не)\b|, \w+)?"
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


@dataclass(frozen=True)
class Reference(Field):
    # Исходное написание, дата именно этого номера и фрагмент с номером.
    originals: tuple[tuple[str, date | None, str], ...] = ()

    def occurrences(self):
        for item in self.originals:
            # Отдельный заголовок заявки тоже нужен для атрибуции номера.
            refs = self.refs if len(self.originals) == 1 else (item[2],)
            yield Reference(self.value, refs, originals=(item,)), item[1]


def original_offset(text, offset):
    # После casefold одна буква может занимать несколько позиций.
    if len(text.casefold()) == len(text):
        return offset
    for index, char in enumerate(text):
        if offset <= 0:
            return index
        offset -= len(char.casefold())
    return len(text)


def contract_value(raw):
    # Отделяем явный номер от следующего реквизита или продолжения фразы.
    # Варианты номера и повреждённую дату оставляем для ручной сверки.
    if match := CONTRACT_VALUE.fullmatch(raw):
        value, stop, tail = match.groups()
        prose = (stop or re.match(r"[а-я]{2,}\b", tail)) and not re.match(
            r"(?:от|или|либо|вместо|не|до|по)\b", tail
        )
        if NEXT_FIELD.match(tail) or (
            prose and (stop or any(c.isdigit() for c in value))
        ):
            raw = value
    return raw


def contract_number(raw):
    return parse_reference(contract_value(raw), allow_sign=False)[0]


def contract_reference(document, *, multiple=False):
    pairs = []
    originals = {}

    def extract(entry):
        spelling, ref = entry
        raw = contract_value(normalize(spelling))
        number, issued = parse_reference(raw, allow_sign=False)
        end = len(raw.partition(" от ")[0].rstrip("."))
        originals.setdefault(number, []).append(
            (spelling[: original_offset(spelling, end)], issued, ref)
        )
        return number

    for line, ref in field_lines(document, contract=True):
        for marker in CONTRACT_MARKER.finditer(normalize(line)):
            start = original_offset(line, marker.end())
            pairs.append(((line[start:].strip(), ref), ref))
    field = read_field(document, "Номер договора", pairs, extract, multiple=multiple)
    if not field:
        return field

    def reference(item):
        return Reference(item.value, item.refs, originals=tuple(originals[item.value]))

    if isinstance(field.value, tuple):
        return Field(tuple(reference(item) for item in field.value), field.refs)
    return reference(field)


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


_PRIMARY_NAME = rf"\b(?:{'|'.join(PRIMARY_TYPES.values())})\b"
_DOCUMENT_LIST = (
    r"(?:подтверждающие|первичные|обязательные) документы"
    r"|перечень (?:подтверждающих|первичных|обязательных) документов"
)
_SUBMIT = r"(?:приложить|прикрепить|представить|предоставить|передать)"
_PRIMARY_CONTEXT = re.compile(
    rf"\b(?:комплект(?: по| документов)|перечень документов|{_DOCUMENT_LIST})\b"
    rf"|(?:\b(?:реквизит\w*|номера?|дат[ау]) |{NUM_SIGN} *){_PRIMARY_NAME}"
    rf"|{_PRIMARY_NAME} *(?:: *)?(?:{NUM_SIGN}|номер\b|от {DATE}|{IDENTIFIER} от {DATE})"
    rf"|{_PRIMARY_NAME} (?:(?:является )?обязател\w*|прилага\w* к отчету"
    rf"|(?:необходимо |следует |требуется )?{_SUBMIT}\b"
    r"|долж\w* быть (?:приложен|представлен|предоставлен)\w*)"
    rf"|\b(?:{_SUBMIT}|требуется|в комплект вход(?:ит|ят)|приложен[аоы]?|включить в отчет)\b *:?"
    r" *(?:к (?:итоговому )?отчету )?(?:(?:копи[юи]|оригинал\w*|заверенн\w*|подписанн\w*) )*"
    rf"{_PRIMARY_NAME}(?=$|[,;:.]| (?:и|или|по|с|в|за|к|для)\b)"
)


def _primary_role(token):
    return next(
        (role for role, name in PRIMARY_TYPES.items() if re.fullmatch(name, token)),
        None,
    )


def requirements(document):
    header = re.compile(
        r"^(?:требуется(?: предоставить| представить| приложить)?"
        r"|(?:(?:необходимо|следует) )?(?:приложить|представить|предоставить)"
        rf"|{_DOCUMENT_LIST})"
        r"(?: *: *(.*)| +(.+)|$)"
    )
    no_primary = re.compile(
        r"^(?:(?:первичные|подтверждающие) документы не (?:требуются|нужны)"
        r"|достаточно (?:итогового )?отчета)\.?$"
    )
    required = {}
    refs = []
    active = list_header = unknown = explicit_none = mentioned = False
    for line, ref in lines(document):
        match = header.fullmatch(line)
        if no_primary.fullmatch(line):
            explicit_none = True
            active = False
            refs.append(ref)
            continue
        context = _PRIMARY_CONTEXT.search(line)
        if context:
            mentioned = True
            refs.append(ref)
        if match:
            active = True
            value = match[1] or match[2] or ""
            list_header = not value or bool(re.match(_DOCUMENT_LIST, line))
            if not value:
                refs.append(ref)
                continue
        elif active:
            value = line
        else:
            if re.fullmatch(
                rf"{_PRIMARY_NAME}(?:(?:, | и | или ){_PRIMARY_NAME})*\.?", line
            ):
                mentioned = True
                refs.append(ref)
            continue
        value = re.sub(r"^(?:[-•] *|[0-9]+[.)] *)", "", value)
        tokens = re.split(r" *[,;] *| и ", value.rstrip(".:;"))
        roles = [_primary_role(token) for token in tokens]
        # Упоминание внутри описания работы не открывает перечень, даже
        # если следующий однородный член совпадает с названием документа.
        action = re.match(r"[а-я]+(?:[аяиеу]ть|ти|чь)(?:ся)? ", tokens[0])
        if (
            not context
            and not roles[0]
            and (action or not any(roles) or re.search(_PRIMARY_NAME, tokens[0]))
        ):
            if list_header and not match and value != line:
                if not action:
                    unknown = True
                    refs.append(ref)
            else:
                active = False
            continue
        refs.append(ref)
        for token, role in zip(tokens, roles):
            if role:
                required.setdefault(role, set()).add(ref)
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
