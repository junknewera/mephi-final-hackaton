"""Дополнительные локальные проверки комплекта «Договор и отчёты»."""

import re
from calendar import monthrange
from datetime import date

from auditor.rules_core import Field, normalize, refs_for
from auditor.rules_fields import MONTHS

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
MONTH_NOM = "|".join(MONTH_NAMES)
MONTH_GEN = "|".join(MONTHS)
IN_MONTH = {name[:-1] + "е": n for n, name in enumerate(MONTHS, 1)}
MONTH_PREP = "|".join(IN_MONTH)
MONTH_ANY_MAP = {
    **{name: i for i, name in enumerate(MONTH_NAMES, 1)},
    **{name: i for i, name in enumerate(MONTHS, 1)},
}
MONTH_ANY = "|".join(MONTH_ANY_MAP)

YEAR_SUFFIX = r"(?:\s*г(?:ода|\.)?)?"
NUM_DATE = r"(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[./-]\d{1,2}[./-]\d{4})"
RUS_DATE = rf"(?:\d{{1,2}}\s+(?:{MONTH_GEN})\s+\d{{4}})"
FLEX_DATE = rf"(?:{NUM_DATE}|{RUS_DATE}){YEAR_SUFFIX}"

# Границы периода: полные даты, общий месяц/год, многомесячный интервал.
RANGE_FULL = re.compile(
    rf"(?P<from_kw>с\s+)?(?P<d1>{FLEX_DATE})\s*(?:по|до|-)\s*(?P<d2>{FLEX_DATE})"
)
RANGE_SHARED_MONTH = re.compile(
    rf"(?P<from_kw>с\s+)?(?P<day1>\d{{1,2}})\s*(?:по|до|-)\s*"
    rf"(?P<day2>\d{{1,2}})\s+(?P<m>{MONTH_GEN})\s+(?P<y>\d{{4}}){YEAR_SUFFIX}"
)
RANGE_SHARED_YEAR_RUS = re.compile(
    rf"(?P<from_kw>с\s+)?(?P<day1>\d{{1,2}})\s+(?P<m1>{MONTH_GEN})\s*(?:по|до|-)\s*"
    rf"(?P<day2>\d{{1,2}})\s+(?P<m2>{MONTH_GEN})\s+(?P<y>\d{{4}}){YEAR_SUFFIX}"
)
RANGE_SHARED_YEAR_NUM = re.compile(
    rf"(?P<from_kw>с\s+)?(?P<day1>\d{{1,2}})(?P<sep>[./])(?P<m1>\d{{1,2}})\s*(?:по|до|-)\s*"
    rf"(?P<day2>\d{{1,2}})(?P=sep)(?P<m2>\d{{1,2}})(?P=sep)(?P<y>\d{{4}}){YEAR_SUFFIX}"
)

PERIOD_PREFIX = re.compile(
    r"(?:"
    r"\b(?:отчетный|расчетный)\s+период(?:\s+(?:оказания\s+услуг|выполнения\s+работ|к\s+оплате))?"
    r"|\bпериод(?:\s+(?:оказания\s+услуг|выполнения\s+работ|к\s+оплате))?"
    r"|\bза\s+период"
    r"|\bфактический\s+срок\s+(?:оказания\s+услуг|выполнения\s+работ)"
    r"|\bсроки?\s+(?:оказания\s+услуг|выполнения\s+работ)"
    r"|\b(?:услуги\s+оказаны|работы\s+выполнены|оказание\s+услуг|выполнение\s+работ)(?:\s+в\s+период)?"
    r"|\b(?:услуг[аи]?|работ[аы]?)\s+(?:за\s+период)?"
    r"|\bза"
    r")\s*:?\s*$"
)
NON_SERVICE_PREFIX = re.compile(
    r"(?:"
    r"\bсрок(?:и)?\s+(?:оплаты(?:\s+(?:услуг|работ|счета))?|действия(?:\s+(?:договора|контракта|счета|доверенности|сертификата|лицензии))?)"
    r"|\b(?:срок|период)(?:и)?\s+(?:оказания\s+услуг|выполнения\s+работ)\s+по\s+договор[ауе]?"
    r"|\bпо\s+договор[ауе]?\s*$"
    r"|\bдоговор(?:а)?\s+действует"
    r"|\bдействует\s*$"
    r"|\b(?:счет\s+)?действителен(?:\s+(?:до|в\s+течение))?"
    r"|\b(?:оплатить|подлежит\s+оплате)\s*(?:до|в\s+срок|не\s+позднее)?"
    r"|\bоплата(?:\s+по\s+счету)?\s+(?:до|в\s+срок|производится|осуществляется)"
    r"|\bдата\s+(?:платежа|оплаты|составления|документа|выставления|отгрузки|передачи|подписания|формирования)"
    r"|\b(?:поступило\s+в\s+банк|списано\s+со\s+сч)"
    r"|\b(?:неустойк\w*|пен[ияей]\w*|штраф\w*|компенсац\w*|возмещен\w*|долг\w*|задолженност\w*|просрочк\w*|убытк\w*)(?:\s+по\s+договор[ауе]?)?"
    r"|\bвыставка\s*:"
    r")\s*:?\s*$"
)

MONTH_RANGE_EXPR = re.compile(
    rf"\b(?:за|(?:(?:отчетный|расчетный)\s+)?период(?:\s+к\s+оплате)?\s*:?)\s*"
    rf"(?:с\s+)?(?P<m1>{MONTH_ANY})\s*(?:по|до|-)\s*(?P<m2>{MONTH_ANY})\s+(?P<y>\d{{4}}){YEAR_SUFFIX}\b"
)
SINGLE_MONTH_EXPR = re.compile(
    rf"\b(?:за|(?:(?:отчетный|расчетный)\s+)?период(?:\s+(?:оказания\s+услуг|выполнения\s+работ|к\s+оплате))?\s*:?)\s*"
    rf"(?P<m>{MONTH_NOM})\s+(?P<y>\d{{4}}){YEAR_SUFFIX}\b"
)
IN_MONTH_EXPR = re.compile(
    rf"\bв\s+(?P<m>{MONTH_PREP})\s+(?P<y>\d{{4}}){YEAR_SUFFIX}\b"
)
IN_MONTH_SERVICE = re.compile(
    r"\b(?:услуг\w*|работ\w*|оказан\w*|выполн\w*|отчет\w*|мероприяти\w*)\b"
)
IN_MONTH_PAYMENT = re.compile(
    r"\b(?:оплатить|подлежит\s+оплате|срок\s+оплаты|дата\s+(?:платежа|оплаты)|действителен)\b"
)

# Некорректное время формата ЧЧ:МММ.
BAD_TIME = re.compile(
    r"(?<![\w:/])(?<!\d\.)(?P<h>[01]?\d|2[0-4]):(?P<m>\d{3})(?![\w:/])(?!\.\d)"
)
GOOD_TIME = re.compile(
    r"(?<![\w:/])(?<!\d\.)(?:[01]?\d|2[0-4]):[0-5]\d(?![\w:/])(?!\.\d)"
)
TIME_CONTEXT = re.compile(
    r"\b(?:"
    r"врем[яе]\w*|час(?:ы|ов|а)?|график\w*|расписани\w*|тайминг\w*"
    r"|начал[оае]|окончани\w*|завершени\w*|открыти\w*|закрыти\w*"
    r"|продолжительност\w*|длительност\w*|мск|московск\w*|местн\w*"
    r"|утр[ао]|дня|вечер[а]?|ночи|сеанс\w*|эфир\w*|трансляц\w*"
    r"|вебинар\w*|выступлен\w*|встреч\w*|мероприяти\w*|выставк\w*"
    r"|регистрац\w*|старт\w*|финиш\w*"
    r")\b|\b(?:ч|час|мин)\."
)
TIME_PREPOSITION = re.compile(r"(?:^|[\s(,;])(?:в|с|до|по|-)\s*$")
NON_TIME_CONTEXT = re.compile(
    r"\b(?:"
    r"масштаб\w*|соотношен\w*|пропорц\w*|порт\w*|http|https|localhost|url|tcp|udp"
    r"|код\w*|артикул\w*|индекс\w*|кабинет\w*|стр|рис|табл|раздел\w*|пункт\w*|глав\w*"
    r")\b|№|://"
)
DATE_HINT = re.compile(
    rf"\b(?:\d{{1,2}}[./]\d{{1,2}}[./]\d{{4}}|\d{{1,2}}\s+(?:{MONTH_GEN})\s+\d{{4}})\b"
)
OCR_DATE_BAD_TIME = re.compile(
    r"^(?P<d>\d{2})\.(?P<mo>\d{2})\.(?P<y>\d{4})\s+(?P<t>(?:[01]?\d|2[0-4]):\d{3})$"
)
INVOICE_YEARLESS_MONTH = re.compile(
    rf"(?:\(\s*за\s+(?P<m1>{MONTH_NOM})\s*\)|\bза\s+(?P<m2>{MONTH_NOM})(?!\s+\d{{4}}\b)(?=\s*(?:\)|[.,;]|$)))"
)
INVOICE_CONTINUATION_EXCLUDE = re.compile(
    r"\b(?:"
    r"оплат\w*|аванс\w*|предоплат\w*|остат\w*|доплат\w*|выставл\w*"
    r"|срок\w*\s+оплат\w*|оплатить|действителен|итого|всего|к\s+оплате"
    r"|дата\s+(?:платежа|оплаты|выставления|счета)"
    r"|неустойк\w*|пен[ияей]\w*|штраф\w*|компенсац\w*|возмещен\w*"
    r"|долг\w*|задолженност\w*|просрочк\w*|процент\w*|убытк\w*|перерасчет\w*|корректировк\w*|возврат\w*"
    r")\b"
)
INVOICE_MONTH_EXCLUDE = re.compile(
    rf"{INVOICE_CONTINUATION_EXCLUDE.pattern}|\bсчет(?:а|у)?(?:\s+на\s+оплату)?\s*(?:№|от\b)"
)
INVOICE_SERVICE_HINT = re.compile(
    r"\b(?:услуг\w*|работ\w*|сопровожд\w*|обслужив\w*|аренд\w*|поддерж\w*|разработ\w*|мероприяти\w*)\b"
)
ACT_STAGE_KEYWORDS = re.compile(
    r"\b(?:этап\w*|позици\w*|пункт\w*|п\.?\s*\d|мероприяти\w*|монтаж\w*|демонтаж\w*"
    r"|подготовк\w*|проведени\w*|задач\w*|раздел\w*|работ[аы]\s*№|услуг[аи]\s*№)\b"
)
ACT_NUMBERED_LINE = re.compile(r"^\d+(?:\.\d+)*\.?\s+")
ACT_PREAMBLE_CLAUSE = re.compile(
    r"\b(?:в\s+соответствии\s+с\s+условиями\s+договора|по\s+настоящему\s+акту"
    r"|настоящим\s+актом|фактический\s+срок\s+(?:оказания\s+услуг|выполнения\s+работ)"
    r"|исполнител\w*\s+(?:оказан\w*|выполнен\w*|оказал\w*|выполнил\w*))\b"
)
OCR_WORK_NOUN = (
    r"рассыл(?:к[аиуе]|ок)|пис(?:ем|ьм[ао])|сообщени[яей]|публикаци[яий]|пост(?:а|ов)?"
    r"|материал(?:а|ов)?|мероприяти[яей]|работ[аыу]?|услуг[аиу]?|задач[аиу]?"
    r"|стат(?:ья|ьи|ей)|новост(?:ь|и|ей)|пресс-релиз(?:а|ов)?|вебинар(?:а|ов)?"
    r"|презентаци[яий]|видеоролик(?:а|ов)?|ролик(?:а|ов)?|баннер(?:а|ов)?"
    r"|макет(?:а|ов)?|встреч[аи]?|выступлени[яей]|интервью"
)
OCR_DECL_PATTERNS = (
    re.compile(
        rf"\b(?:выполнено|проведено|осуществлено|сделано|подготовлено|опубликовано"
        rf"|размещено|отправлено|направлено|организовано|создано|разработано"
        rf"|реализовано|состоялось)\s+(?P<count>\d{{1,3}})\s+(?P<noun>{OCR_WORK_NOUN})\b"
    ),
    re.compile(
        rf"\b(?:количество|число|всего|итого)(?:\s+(?:выполненных|проведенных|осуществленных|отправленных|подготовленных|опубликованных))?"
        rf"\s+(?P<noun>{OCR_WORK_NOUN})\s*[:=-]?\s*(?P<count>\d{{1,3}})\b"
    ),
    re.compile(
        rf"\b(?:перечень|список)(?:\s+(?:выполненных|проведенных|осуществленных|отправленных|подготовленных|опубликованных))?"
        rf"\s+(?P<noun>{OCR_WORK_NOUN})\s*\(\s*(?:всего\s+)?(?P<count>\d{{1,3}})(?:\s*(?:шт\.?|{OCR_WORK_NOUN}))?\s*\)"
    ),
)
OCR_HEADING_START = re.compile(r"^(?P<num>\d{1,3})[.)]\s*(?P<title>[а-яa-z«\"(\[].+)$")
INVOICE_SERVICE_ROW = re.compile(
    r"^(?:\d{1,3}\.?\s+).*(?:услуг\w*|работ\w*|сопровожд\w*|обслужив\w*|аренд\w*|поддерж\w*|разработ\w*|мероприяти\w*)"
)

# Противоречия заявленного и перечисленного количества работ.
WORK_NOUN = (
    r"работ[аыу]?|услуг[аиу]?|мероприяти[яей]|задач[аиу]?|публикаци[яий]"
    r"|пост(?:а|ов)?|материал(?:а|ов)?|стат(?:ья|ьи|ей)|встреч[аи]?"
    r"|презентаци[яий]|выступлени[яей]|позици[яий]|пункт(?:а|ов)?|этап(?:а|ов)?"
    r"|вебинар(?:а|ов)?|интервью|новост(?:ь|и|ей)|пресс-релиз(?:а|ов)?"
    r"|видеоролик(?:а|ов)?|ролик(?:а|ов)?|баннер(?:а|ов)?|макет(?:а|ов)?"
)
ROW_ONLY_NOUN = r"позици[яий]|строк[аи]?|пункт(?:а|ов)?"
PARTIAL_LIST_GUARD = re.compile(
    r"\b(?:"
    r"в\s+том\s+числе|в\s+т\.?\s*ч\.?|включая|из\s+них|среди\s+них"
    r"|основн\w*|ключев\w*|например|пример\w*|часть|выборочн\w*|некотор\w*"
    r"|наиболее|более|не\s+менее|свыше|около|не\s+более|примерно|ориентировочно"
    r"|от\s+\d+\s+до\s+\d+"
    r")\b|\d+\s*-\s*\d+\s*(?:" + WORK_NOUN + r")\b"
)
INCOMPLETE_LIST = re.compile(
    r"(?:\bи\s+т\.?\s*д\.?|\bи\s+др\.?|\bи\s+пр\.?|\.\.\.|см\.\s*приложени|продолжение\s+в\s+приложени)"
)
QTY_COLUMN_HEADER = re.compile(
    r"\b(?:кол-во|количество|тираж|объем|часов|час\.?|экз\.?)\b"
)
MONEY_OR_MEASURE = re.compile(
    r"(?:\b(?:руб\w*|коп\w*|час\w*|мин\w*|дн(?:я|ей)|день|мес\w*|кв\.?\s*м)\b|₽|%|\d[,.]\d{2}\b)"
)
INTRO_COUNT_PATTERNS = (
    re.compile(
        rf"\b(?:выполнено|проведено|оказано|подготовлено|опубликовано|размещено"
        rf"|организовано|создано|разработано|реализовано|сделано|состоялось)"
        rf"\s+(?P<count>\d{{1,3}})\s+(?P<noun>{WORK_NOUN})\b"
    ),
    re.compile(
        rf"\b(?:количество|число|всего|итого)(?:\s+(?:выполненных|проведенных|оказанных|подготовленных|опубликованных))?"
        rf"\s+(?P<noun>{WORK_NOUN})\s*[:=-]?\s*(?P<count>\d{{1,3}})\b"
    ),
    re.compile(
        rf"\b(?:перечень|список)(?:\s+(?:выполненных|проведенных|оказанных|подготовленных|опубликованных))?"
        rf"\s+(?P<noun>{WORK_NOUN})\s*\(\s*(?:всего\s+)?(?P<count>\d{{1,3}})(?:\s*(?:шт\.?|{WORK_NOUN}))?\s*\)"
    ),
    re.compile(rf"\b(?P<count>\d{{1,3}})\s+(?P<noun>{WORK_NOUN})\s*:$"),
)
SUMMARY_COUNT_PATTERN = re.compile(
    rf"^(?:итого|всего)(?:\s+(?:выполнено|проведено|оказано|подготовлено|опубликовано|указано|перечислено))?"
    rf"(?:\s+(?P<noun1>{WORK_NOUN}))?\s*[:=-]?\s*(?P<count>\d{{1,3}})"
    rf"(?:\s*(?P<noun2>{WORK_NOUN}))?\.?$"
)
ITEM_START = re.compile(r"^(?P<num>\d{1,3})(?P<sep>[.)]\s+|\s+)(?P<rest>.+)$")
SUB_NUMBER = re.compile(r"^\d{1,3}\.\d+")
TABLE_HEADER = re.compile(
    r"^(?:№|n(?:o\.?)?|п/п|номер)\b.*\b(?:наименование|работа|услуга|мероприятие|описание|задача|содержание|дата)\b"
)
SECTION_BREAK = re.compile(r"^(?:раздел|глава|приложение|итого|всего)\b")


def month_period(year: int, month: int) -> tuple[date, date]:
    return date(year, month, 1), date(year, month, monthrange(year, month)[1])


def _clean_for_period(text: str) -> str:
    text = re.sub(r'["«»]\s*(\d{1,2})\s*["«»]', r"\1", text)
    return text


def _parse_flex_date(raw: str) -> date:
    cleaned = re.sub(r"\s+", " ", raw.strip())
    cleaned = re.sub(r"\s*г(?:ода|\.)?$", "", cleaned).strip()
    if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", cleaned):
        year, month, day = map(int, cleaned.split("-"))
        return date(year, month, day)
    if match := re.fullmatch(r"(\d{1,2})([./-])(\d{1,2})\2(\d{4})", cleaned):
        day, month, year = int(match[1]), int(match[3]), int(match[4])
        return date(year, month, day)
    if match := re.fullmatch(rf"(\d{{1,2}}) ({MONTH_GEN}) (\d{{4}})", cleaned):
        day, month, year = int(match[1]), MONTHS.index(match[2]) + 1, int(match[3])
        return date(year, month, day)
    raise ValueError("некорректная дата")


def _single_field(fields: list[Field]) -> Field:
    if not fields:
        return Field(absent=True)
    refs = tuple(refs_for(*fields))
    if not all(fields) or len({f.value for f in fields}) != 1:
        return Field(refs=refs, issue="значение неоднозначно или не читается")
    return Field(fields[0].value, refs)


def _page_blocks(rows):
    """Группирует непрерывные не-формульные строки в пределах одной страницы."""
    block = []
    current_page = object()
    for row in rows:
        if row.formula or not row.text:
            if block:
                yield block
                block = []
                current_page = object()
            continue
        if block and row.page != current_page:
            yield block
            block = []
        block.append(row)
        current_page = row.page
    if block:
        yield block


def _span_refs(spans, start: int, end: int, *, max_lines: int = 5):
    matched = [ref for s, e, ref in spans if s < end and e > start]
    if not matched or len(matched) > max_lines:
        return None
    return tuple(dict.fromkeys(matched))


def _overlaps(used: list[tuple[int, int]], start: int, end: int) -> bool:
    return any(s < end and e > start for s, e in used)


def _prefix_before(text: str, pos: int) -> str:
    chunk = text[max(0, pos - 90) : pos]
    # Оставляем текущее предложение и не более одного переноса строки назад.
    parts = re.split(r"[.!;]\s+|\n\n", chunk)
    tail = parts[-1]
    lines_tail = tail.splitlines()
    if len(lines_tail) > 2:
        tail = "\n".join(lines_tail[-2:])
    return re.sub(r"\s+", " ", tail).strip()


def _is_act_stage_local(role: str, prefix: str, text: str, start: int, end: int) -> bool:
    if role != "act":
        return False
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    if line_end == -1:
        line_end = len(text)
    segment = text[line_start:line_end]
    lines_here = segment.splitlines()
    if ACT_STAGE_KEYWORDS.search(prefix) or any(
        ACT_STAGE_KEYWORDS.search(line) for line in lines_here
    ):
        return True
    if ACT_NUMBERED_LINE.match(prefix) or any(
        ACT_NUMBERED_LINE.match(line) for line in lines_here
    ):
        context = f"{prefix} {segment}"
        return not bool(ACT_PREAMBLE_CLAUSE.search(context))
    return False


def extract_period_items(rows, role: str) -> list[Field]:
    """Извлекает все явные периоды (с сохранением каждого источника) с учётом переносов."""
    found: list[Field] = []
    is_cover = role in {"financial", "report"}

    for block in _page_blocks(rows):
        pieces = []
        spans = []
        offset = 0
        for row in block:
            cleaned = _clean_for_period(row.text)
            if pieces:
                offset += 1  # '\n'
            start = offset
            pieces.append(cleaned)
            offset += len(cleaned)
            spans.append((start, offset, row.ref))
        text = "\n".join(pieces)
        used: list[tuple[int, int]] = []

        # 1. Полные и сокращённые диапазоны дат.
        range_specs = (
            (RANGE_FULL, "full"),
            (RANGE_SHARED_YEAR_RUS, "shared_year_rus"),
            (RANGE_SHARED_YEAR_NUM, "shared_year_num"),
            (RANGE_SHARED_MONTH, "shared_month"),
        )
        for pattern, kind in range_specs:
            for match in pattern.finditer(text):
                start, end = match.span()
                if _overlaps(used, start, end):
                    continue
                refs = _span_refs(spans, start, end)
                if not refs:
                    continue
                prefix = _prefix_before(text, start)
                if NON_SERVICE_PREFIX.search(prefix) or _is_act_stage_local(
                    role, prefix, text, start, end
                ):
                    continue
                has_label = bool(PERIOD_PREFIX.search(prefix)) or (
                    bool(used) and bool(re.search(r"\b(?:или|либо)\s*$", prefix))
                )
                if not has_label:
                    standalone_cover = (
                        is_cover
                        and kind == "full"
                        and (start == 0 or text[start - 1] == "\n")
                        and (end == len(text) or text[end] == "\n")
                    )
                    # На обложках отчётов допускаем «с ... по ...» или отдельную строку «ДД.ММ.ГГГГ - ДД.ММ.ГГГГ».
                    if not ((is_cover and match.group("from_kw")) or standalone_cover):
                        continue
                used.append((start, end))
                try:
                    if kind == "full":
                        d1 = _parse_flex_date(match.group("d1"))
                        d2 = _parse_flex_date(match.group("d2"))
                    elif kind == "shared_month":
                        y = int(match.group("y"))
                        m = MONTHS.index(match.group("m")) + 1
                        d1 = date(y, m, int(match.group("day1")))
                        d2 = date(y, m, int(match.group("day2")))
                    elif kind == "shared_year_rus":
                        y = int(match.group("y"))
                        m1 = MONTHS.index(match.group("m1")) + 1
                        m2 = MONTHS.index(match.group("m2")) + 1
                        d1 = date(y, m1, int(match.group("day1")))
                        d2 = date(y, m2, int(match.group("day2")))
                    else:
                        y = int(match.group("y"))
                        d1 = date(y, int(match.group("m1")), int(match.group("day1")))
                        d2 = date(y, int(match.group("m2")), int(match.group("day2")))
                    if d1 > d2:
                        raise ValueError("обратный диапазон")
                    found.append(Field((d1, d2), refs))
                except ValueError:
                    found.append(Field(None, refs))

        # 2. Диапазон месяцев: «за май - июнь 2025 г.».
        for match in MONTH_RANGE_EXPR.finditer(text):
            start, end = match.span()
            if _overlaps(used, start, end):
                continue
            refs = _span_refs(spans, start, end, max_lines=3)
            if not refs:
                continue
            prefix = _prefix_before(text, start)
            if NON_SERVICE_PREFIX.search(prefix) or _is_act_stage_local(
                role, prefix, text, start, end
            ):
                continue
            used.append((start, end))
            m1 = MONTH_ANY_MAP[match.group("m1")]
            m2 = MONTH_ANY_MAP[match.group("m2")]
            y = int(match.group("y"))
            if y and m1 <= m2:
                found.append(
                    Field((date(y, m1, 1), date(y, m2, monthrange(y, m2)[1])), refs)
                )
            else:
                found.append(Field(None, refs))

        # 3. Один месяц: «за май 2025 г.», «период: май 2025».
        if role in {"financial", "report", "invoice", "act", "upd", "payment"}:
            for match in SINGLE_MONTH_EXPR.finditer(text):
                start, end = match.span()
                if _overlaps(used, start, end):
                    continue
                refs = _span_refs(spans, start, end, max_lines=3)
                if not refs:
                    continue
                prefix = _prefix_before(text, start)
                if NON_SERVICE_PREFIX.search(prefix) or _is_act_stage_local(
                    role, prefix, text, start, end
                ):
                    continue
                used.append((start, end))
                m = MONTH_NAMES.index(match.group("m")) + 1
                y = int(match.group("y"))
                if y:
                    found.append(Field(month_period(y, m), refs))

        # 4. «в мае 2025 года» (в счёте всегда, в остальных документах — при контексте услуг/работ).
        if role in {"invoice", "act", "upd", "payment", "financial", "report"}:
            for match in IN_MONTH_EXPR.finditer(text):
                start, end = match.span()
                if _overlaps(used, start, end):
                    continue
                refs = _span_refs(spans, start, end, max_lines=3)
                if not refs:
                    continue
                prefix = _prefix_before(text, start)
                if (
                    NON_SERVICE_PREFIX.search(prefix)
                    or IN_MONTH_PAYMENT.search(prefix)
                    or _is_act_stage_local(role, prefix, text, start, end)
                ):
                    continue
                if role != "invoice" and not IN_MONTH_SERVICE.search(prefix):
                    continue
                used.append((start, end))
                m = IN_MONTH[match.group("m")]
                y = int(match.group("y"))
                if y:
                    found.append(Field(month_period(y, m), refs))

    return found


def extract_period(rows, role: str) -> Field:
    """Устойчиво извлекает границы отчётного/оплачиваемого периода с учётом переносов."""
    return _single_field(extract_period_items(rows, role))


def check_invalid_times(result, docs, rows) -> None:
    """Находит в отчёте некорректное время вида ЧЧ:МММ при наличии контекста времени."""
    report_rows = rows.get("report") or ()
    seen: set[tuple[str, str]] = set()
    for i, row in enumerate(report_rows):
        if row.formula or not row.text:
            continue
        for match in BAD_TIME.finditer(row.text):
            token = match.group(0)
            key = (row.ref, token)
            if key in seen:
                continue
            window_start = max(0, match.start() - 40)
            window_end = min(len(row.text), match.end() + 40)
            local = row.text[window_start:window_end]
            before = row.text[window_start : match.start()]
            if NON_TIME_CONTEXT.search(local):
                continue

            refs = [row.ref]
            has_context = bool(
                GOOD_TIME.search(row.text)
                or TIME_CONTEXT.search(row.text)
                or DATE_HINT.search(row.text)
                or TIME_PREPOSITION.search(before)
            )
            if not has_context and i > 0:
                prev = report_rows[i - 1]
                if (
                    prev.page == row.page
                    and not prev.formula
                    and not NON_TIME_CONTEXT.search(prev.text)
                    and (
                        GOOD_TIME.search(prev.text)
                        or TIME_CONTEXT.search(prev.text)
                        or DATE_HINT.search(prev.text)
                    )
                ):
                    has_context = True
                    refs.insert(0, prev.ref)
            if not has_context and i + 1 < len(report_rows):
                nxt = report_rows[i + 1]
                if (
                    nxt.page == row.page
                    and not nxt.formula
                    and not NON_TIME_CONTEXT.search(nxt.text)
                    and (GOOD_TIME.search(nxt.text) or TIME_CONTEXT.search(nxt.text))
                ):
                    has_context = True
                    refs.append(nxt.ref)
            if not has_context:
                continue

            seen.add(key)
            snippet = row.text if len(row.text) <= 120 else row.text[:117] + "..."
            result.conflict(
                "report_invalid_time",
                f"В отчёте указано некорректное время «{token}» (три цифры в минутах) в контексте «{snippet}».",
                list(dict.fromkeys(refs)),
                "Проверить и исправить формат времени (ЧЧ:ММ) в отчёте.",
            )

    # Потенциально неверное время в OCR-фрагменте (строка вида «ДД.ММ.ГГГГ ЧЧ:МММ») — только ручная проверка.
    report_doc = docs.get("report")
    if not report_doc:
        return
    ocr_seen: set[tuple[str, str]] = set()
    for part in report_doc.fragments:
        if not part.ocr:
            continue
        for raw in part.text.splitlines():
            text = " ".join(raw.split()).strip(" .;,")
            if not text or NON_TIME_CONTEXT.search(text.casefold()):
                continue
            match = OCR_DATE_BAD_TIME.fullmatch(text)
            if not match:
                continue
            try:
                date(int(match.group("y")), int(match.group("mo")), int(match.group("d")))
            except ValueError:
                continue
            token = match.group("t")
            key = (part.id, token)
            if key in ocr_seen:
                continue
            ocr_seen.add(key)
            result.manual(
                "report_ocr_invalid_time",
                "Время в распознанном фрагменте отчёта",
                Field(refs=(part.id,)),
                reason=f"в OCR-строке «{text}» указано потенциально некорректное время «{token}» (три цифры в минутах)",
                recommendation="Сверить время на скане отчёта с оригиналом и при ошибке исправить формат на ЧЧ:ММ.",
            )


def _is_item_line(text: str, expected: int) -> bool:
    if SUB_NUMBER.match(text):
        return False
    match = ITEM_START.match(text)
    if not match or int(match.group("num")) != expected:
        return False
    rest = match.group("rest").strip()
    if not rest or not any(ch.isalpha() for ch in rest):
        return False
    # Исключаем даты («1 мая 2025», «1.05.2025») и денежные/числовые строки («1 000,00»).
    if match.group("sep").startswith(" ") and re.match(
        rf"^(?:{MONTH_GEN})\b|\d{{3}}[,.]\d{{2}}\b", rest
    ):
        return False
    return True


def _extract_intro_count(text: str) -> tuple[int, str] | None:
    if PARTIAL_LIST_GUARD.search(text) or MONEY_OR_MEASURE.search(text):
        return None
    for pattern in INTRO_COUNT_PATTERNS:
        if match := pattern.search(text):
            count = int(match.group("count"))
            if count >= 1:
                return count, match.group("noun")
    return None


def _extract_summary_count(text: str, *, qty_table: bool) -> tuple[int, str] | None:
    if PARTIAL_LIST_GUARD.search(text) or MONEY_OR_MEASURE.search(text):
        return None
    match = SUMMARY_COUNT_PATTERN.match(text)
    if not match:
        return None
    noun = match.group("noun1") or match.group("noun2")
    if not noun:
        return None
    if qty_table and not re.fullmatch(ROW_ONLY_NOUN, noun):
        return None
    count = int(match.group("count"))
    return (count, noun) if count >= 1 else None


def check_work_counts(result, docs, rows) -> None:
    """Сверяет явно заявленное количество работ с однозначным нумерованным перечнем в отчёте."""
    doc = docs.get("report")
    report_rows = rows.get("report")
    if not doc or not report_rows or doc.unverified_raster_pages:
        return
    ocr_pages = {p.page for p in doc.fragments if p.ocr}

    n = len(report_rows)
    i = 0
    while i < n:
        row = report_rows[i]
        if row.formula or not _is_item_line(row.text, 1):
            i += 1
            continue

        # Собираем последовательный нумерованный блок 1..K (с поддержкой многострочных строк и переноса страниц).
        item_indices = [i]
        expected = 2
        incomplete = bool(INCOMPLETE_LIST.search(row.text))
        gapped = False
        j = i + 1
        summary_idx = None
        last_item_page = row.page

        while j < n:
            cur = report_rows[j]
            if cur.formula or not cur.text:
                break
            if INCOMPLETE_LIST.search(cur.text):
                incomplete = True
            if _is_item_line(cur.text, expected):
                # Допускаем продолжение на той же или следующей странице.
                if (
                    last_item_page is not None
                    and cur.page is not None
                    and cur.page > last_item_page + 1
                ):
                    break
                item_indices.append(j)
                last_item_page = cur.page
                expected += 1
                j += 1
                continue
            if cur.text.startswith(("итого", "всего")):
                summary_idx = j
                break
            if SECTION_BREAK.match(cur.text) or _extract_intro_count(cur.text):
                break
            if _is_item_line(cur.text, 1):
                break
            # Проверяем, не пропущен ли номер (например, 1, 2, 4 -> возможная потеря строки).
            if match := ITEM_START.match(cur.text):
                num = int(match.group("num"))
                if (
                    num > expected
                    and num <= expected + 3
                    and not SUB_NUMBER.match(cur.text)
                    and any(ch.isalpha() for ch in match.group("rest"))
                ):
                    gapped = True
                    break
            # Многострочное продолжение текущего пункта или повтор заголовка таблицы на новой странице.
            if (
                TABLE_HEADER.match(cur.text)
                or re.fullmatch(r"\d{1,3}", cur.text)
                or (
                    last_item_page is None
                    or cur.page is None
                    or cur.page <= last_item_page + 1
                )
            ):
                j += 1
                continue
            break

        listed = len(item_indices)
        block_pages = {report_rows[k].page for k in item_indices}
        has_ocr = bool(block_pages & ocr_pages)

        if not incomplete and not gapped and not has_ocr and listed >= 1:
            # Ищем заголовок таблицы и вводную строку с заявленным количеством (1–3 строки выше п. 1).
            qty_table = False
            intro_match = None
            intro_idx = None
            for back in range(1, min(4, i + 1)):
                prev = report_rows[i - back]
                if prev.formula or (
                    row.page is not None
                    and prev.page is not None
                    and prev.page < row.page - 1
                ):
                    break
                if TABLE_HEADER.match(prev.text) or QTY_COLUMN_HEADER.search(prev.text):
                    if QTY_COLUMN_HEADER.search(prev.text):
                        qty_table = True
                    continue
                if parsed := _extract_intro_count(prev.text):
                    intro_match = parsed
                    intro_idx = i - back
                    break
                # Останавливаемся, если встретили строку предыдущего списка или итог.
                if prev.text.startswith(("итого", "всего")):
                    break

            item_refs = [report_rows[k].ref for k in item_indices]

            if intro_match is not None and intro_idx is not None:
                declared, noun = intro_match
                refs = list(dict.fromkeys([report_rows[intro_idx].ref, *item_refs]))
                if declared != listed:
                    result.conflict(
                        "report_work_count",
                        (
                            f"В отчёте заявлено {declared} ({noun}), "
                            f"но в приведённом перечне указано {listed} (п. 1–{listed})."
                        ),
                        refs,
                        "Сверить заявленное количество работ с фактическим перечнем в отчёте.",
                    )
                else:
                    result.compare(
                        "report_work_count",
                        "covered",
                        f"Заявленное количество работ ({declared}) совпадает с перечнем (п. 1–{listed}).",
                        refs,
                    )

            if summary_idx is not None:
                summary_row = report_rows[summary_idx]
                if (
                    summary_row.page not in ocr_pages
                    and (
                        parsed := _extract_summary_count(
                            summary_row.text, qty_table=qty_table
                        )
                    )
                    is not None
                ):
                    declared, noun = parsed
                    refs = list(dict.fromkeys([*item_refs, summary_row.ref]))
                    if declared != listed:
                        result.conflict(
                            "report_work_count",
                            (
                                f"В итоге перечня отчёта указано {declared} ({noun}), "
                                f"но фактически перечислено {listed} (п. 1–{listed})."
                            ),
                            refs,
                            "Сверить итоговое количество работ с фактическим числом пунктов в перечне.",
                        )
                    else:
                        result.compare(
                            "report_work_count",
                            "covered",
                            f"Итоговое количество работ ({declared}) совпадает с перечнем (п. 1–{listed}).",
                            refs,
                        )

        i = max(j, i + 1)


def check_act_internal_periods(result, docs, rows, periods) -> None:
    """Явная сверка несовместимых фактических периодов внутри акта (без общего срока по договору)."""
    if "act" not in docs:
        return
    items = [item for item in extract_period_items(rows.get("act", ()), "act") if item]
    distinct: dict[tuple[date, date], Field] = {}
    for item in items:
        distinct.setdefault(item.value, item)
    if len(distinct) < 2:
        return
    refs = refs_for(*distinct.values())
    formatted = " и ".join(
        f"с {start:%d.%m.%Y} по {end:%d.%m.%Y}" for start, end in distinct
    )
    result.conflict(
        "act_internal_period",
        f"В акте указаны несовместимые фактические периоды оказания услуг: {formatted}.",
        refs,
        "Сверить фактические периоды в тексте акта и устранить противоречие.",
    )


def check_invoice_service_month(result, docs, rows, periods) -> None:
    """Сверяет однозначный месяц услуги в счёте без года с месяцами согласованного периода."""
    if "invoice" not in docs:
        return
    inv_period = periods.get("invoice")
    if inv_period is not None and (inv_period or inv_period.issue):
        return
    agreed_fields = [
        periods[role] for role in ("financial", "report") if periods.get(role)
    ]
    if not agreed_fields:
        return
    values = {field.value for field in agreed_fields}
    if len(values) != 1:
        return
    start, end = next(iter(values))
    span_months = (end.year - start.year) * 12 + (end.month - start.month)
    if span_months >= 11:
        return
    agreed_months = {
        ((start.month - 1 + offset) % 12) + 1 for offset in range(span_months + 1)
    }

    inv_rows = rows.get("invoice", ())
    # Если в счёте несколько позиций услуг, один месяц без года неоднозначен.
    service_positions = sum(
        1
        for r in inv_rows
        if not r.formula
        and (
            INVOICE_SERVICE_ROW.match(r.text)
            or re.match(r"^\d{1,3}\.?\s+.+\d[,.]\d{2}\b", r.text)
        )
    )
    if service_positions > 1:
        return

    found: list[tuple[int, str]] = []
    for i, row in enumerate(inv_rows):
        if row.formula or not row.text or INVOICE_MONTH_EXCLUDE.search(row.text):
            continue
        if (
            i > 0
            and inv_rows[i - 1].page == row.page
            and not INVOICE_SERVICE_HINT.search(row.text)
            and INVOICE_CONTINUATION_EXCLUDE.search(inv_rows[i - 1].text)
        ):
            continue
        for match in INVOICE_YEARLESS_MONTH.finditer(row.text):
            name = match.group("m1") or match.group("m2")
            found.append((MONTH_NAMES.index(name) + 1, row.ref))

    distinct_months = {m for m, _ in found}
    if len(distinct_months) != 1:
        return
    inv_month = next(iter(distinct_months))
    if inv_month in agreed_months:
        return
    month_refs = [ref for _, ref in found]
    refs = list(dict.fromkeys([*refs_for(*agreed_fields), *month_refs]))
    result.conflict(
        "invoice_period_month",
        (
            f"В счёте указан месяц услуги «{MONTH_NAMES[inv_month - 1]}» (без года), "
            f"который не входит в отчётный период с {start:%d.%m.%Y} по {end:%d.%m.%Y}."
        ),
        refs,
        "Сверить месяц оказания услуг в счёте с отчётным периодом комплекта.",
    )


def _extract_ocr_decl(text: str) -> tuple[int, str] | None:
    if PARTIAL_LIST_GUARD.search(text) or MONEY_OR_MEASURE.search(text):
        return None
    for pattern in OCR_DECL_PATTERNS:
        if match := pattern.search(text):
            count = int(match.group("count"))
            if count >= 2:
                return count, match.group("noun")
    return None


def check_ocr_work_counts(result, docs) -> None:
    """Ручное предупреждение при недостатке последовательных OCR-подтверждений в отчёте."""
    doc = docs.get("report")
    if not doc or not any(part.ocr for part in doc.fragments):
        return
    entries: list[tuple[str, str, int | None, bool]] = []
    for part in doc.fragments:
        if any(cell.formula for cell in part.cells):
            continue
        for raw in part.text.splitlines():
            text = normalize(raw.replace("\u200b", "").replace("\xad", ""))
            if text:
                entries.append((text, part.id, part.page, part.ocr))

    n = len(entries)
    i = 0
    while i < n:
        text, decl_ref, decl_page, decl_ocr = entries[i]
        decl = _extract_ocr_decl(text)
        if not decl:
            i += 1
            continue
        declared, noun = decl
        headings: list[tuple[str, bool]] = []
        expected = 1
        aborted = False
        last_page = decl_page
        last_heading_idx = i
        j = i + 1
        while j < n:
            cur_text, cur_ref, cur_page, cur_ocr = entries[j]
            if last_page is not None and cur_page is not None:
                max_gap = 2 if expected == 1 else 1
                if cur_page > last_page + max_gap:
                    break
            if _extract_ocr_decl(cur_text) or SECTION_BREAK.match(cur_text):
                break
            near_list = (
                (cur_page == last_page or cur_page is None or last_page is None)
                and j - last_heading_idx <= 2
            )
            if near_list and (
                INCOMPLETE_LIST.search(cur_text)
                or PARTIAL_LIST_GUARD.search(cur_text)
            ):
                aborted = True
                break
            if not SUB_NUMBER.match(cur_text) and (
                match := OCR_HEADING_START.match(cur_text)
            ):
                title = match.group("title")
                if re.search(r"[а-яa-z]{3,}", title):
                    num = int(match.group("num"))
                    if num == expected:
                        if INCOMPLETE_LIST.search(cur_text) or PARTIAL_LIST_GUARD.search(
                            cur_text
                        ):
                            aborted = True
                            break
                        headings.append((cur_ref, cur_ocr))
                        last_page = cur_page
                        last_heading_idx = j
                        expected += 1
                        j += 1
                        continue
                    if num == 1 and expected > 1:
                        break
                    aborted = True
                    break
            j += 1

        found = len(headings)
        if (
            not aborted
            and 2 <= found < declared
            and (decl_ocr or any(is_ocr for _, is_ocr in headings))
        ):
            refs = tuple(dict.fromkeys([decl_ref, *(ref for ref, _ in headings)]))
            result.manual(
                "report_ocr_work_count",
                "Количество подтверждённых материалов в OCR-отчёте",
                Field(refs=refs),
                reason=(
                    f"заявлено {declared} ({noun}), но в распознанном тексте найдено "
                    f"{found} последовательных нумерованных заголовков (п. 1–{found})"
                ),
                recommendation="Проверить сканы отчёта вручную и убедиться, что приложены все заявленные подтверждения.",
            )
        i = max(j, i + 1)


def run_archive_checks(result, docs, rows, periods) -> None:
    """Точка входа дополнительных проверок для режима «Договор и отчёты»."""
    check_act_internal_periods(result, docs, rows, periods)
    check_invoice_service_month(result, docs, rows, periods)
    check_invalid_times(result, docs, rows)
    check_work_counts(result, docs, rows)
    check_ocr_work_counts(result, docs)
