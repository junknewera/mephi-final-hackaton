"""Сверка ссылок финансового отчёта с приложенной первичкой и периодом отчёта."""

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from auditor.rules_core import Field, normalize, refs_for
from auditor.rules_fields import DATE, MONTHS, NUM_SIGN, parse_date

MONTH_NOM = (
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
)
MONTH_PREP = tuple(name[:-1] + "е" for name in MONTHS)
MONTH_MAP: dict[str, int] = {
    **{name: idx for idx, name in enumerate(MONTH_NOM, 1)},
    **{name: idx for idx, name in enumerate(MONTHS, 1)},
    **{name: idx for idx, name in enumerate(MONTH_PREP, 1)},
}
MONTH_WORD = "|".join(sorted(MONTH_MAP, key=len, reverse=True))

SHORT_DATE = r"\d{2}\.\d{2}\.\d{2}"
ANY_DATE = rf"(?:{DATE}|{SHORT_DATE}(?!\d))"
DOC_SIGN = rf"(?:{NUM_SIGN}|#|номер\b|n(?=\s*\d))"
DOC_ID = r"[0-9a-zа-я]+(?:(?: *[-/] *|\.)[0-9a-zа-я]+)*"
CASH = r"(?:\d{1,3}(?: \d{3}){1,7}|\d{1,24})[,.-]\d{2}"

# Виды подтверждающих документов: более специфичные формы идут раньше общих.
DOC_KINDS: tuple[tuple[str, str, str, str], ...] = (
    (
        "timesheet",
        "Табель учёта рабочего времени",
        r"табел(?:ь|я|ю|ем|е)(?:\s+учета(?:\s+использования)?\s+рабочего\s+времени)?",
        r"табель(?:\s+учета(?:\s+использования)?\s+рабочего\s+времени)?",
    ),
    (
        "accounting_note",
        "Бухгалтерская справка",
        r"(?:бухгалтерск(?:ая|ой|ую|их)|бух\.?)\s*справк(?:а|и|е|у|ой)(?:[- ]расчет(?:а|у|ом|е)?)?"
        r"|справк(?:а|и|е|у|ой)[- ]расчет(?:а|у|ом|е)?",
        r"(?:бухгалтерская|бух\.?)\s*справка(?:[- ]расчет)?|справка[- ]расчет",
    ),
    (
        "payment",
        "Платёжное поручение",
        r"платежн(?:ое|ого|ому|ым|ом)\s+поручени(?:е|я|ю|ем|и)|п/п|п\.?\s*п\.(?=\s*(?:№|#|n|номер|от|\d))",
        r"платежное\s+поручение",
    ),
    (
        "invoice_vat",
        "Счёт-фактура",
        r"счет(?:а|у|ом|е)?[- ]фактур(?:а|ы|е|у|ой)?",
        r"счет[- ]фактура",
    ),
    (
        "upd",
        "УПД",
        r"упд|универсальн(?:ый|ого|ому|ым|ом)\s+передаточн(?:ый|ого|ому|ым|ом)\s+документ(?:а|у|ом|е)?",
        r"упд|универсальный\s+передаточный\s+документ",
    ),
    (
        "offer_invoice",
        "Счёт-оферта",
        r"счет(?:а|у|ом|е)?[- ]оферт(?:а|ы|е|у|ой)?|с[- ]о(?=\s*(?:№|#|n|номер))",
        r"счет[- ]оферта",
    ),
    (
        "invoice",
        "Счёт",
        r"счет(?:а|у|ом|е)?(?:\s+на\s+оплату)?",
        r"счет(?:\s+на\s+оплату)?",
    ),
    (
        "act",
        "Акт",
        r"акт(?:а|у|ом|е)?(?:\s+(?:выполненных\s+работ|оказанных\s+услуг"
        r"|сдачи[- ]приемки(?:\s+(?:работ|услуг))?|приемки(?:\s+(?:работ|услуг))?"
        r"|сверки(?:\s+взаиморасчетов)?))?",
        r"акт(?:\s+(?:выполненных\s+работ|оказанных\s+услуг"
        r"|сдачи[- ]приемки(?:\s+(?:работ|услуг))?|приемки(?:\s+(?:работ|услуг))?"
        r"|сверки(?:\s+взаиморасчетов)?))?",
    ),
    (
        "waybill",
        "Товарная накладная",
        r"(?:товарн(?:ая|ой|ую)\s+)?накладн(?:ая|ой|ую)(?:\s+торг[- ]?12)?|торг[- ]?12",
        r"(?:товарная\s+)?накладная(?:\s+торг[- ]?12)?|торг[- ]?12",
    ),
    (
        "payroll_sheet",
        "Платёжная ведомость",
        r"(?:расчетно[- ])?(?:платежн(?:ая|ой|ую)|расчетн(?:ая|ой|ую))\s+ведомост(?:ь|и|ью)",
        r"(?:расчетно[- ])?(?:платежная|расчетная)\s+ведомость",
    ),
    (
        "receipt",
        "Платёжный документ",
        r"квитанци(?:я|и|ю|ей)|(?:кассов(?:ый|ого|ым)\s+)?чек(?:а|у|ом|е)?"
        r"|приходн(?:ый|ого)\s+кассов(?:ый|ого)\s+ордер(?:а|у)?"
        r"|расходн(?:ый|ого)\s+кассов(?:ый|ого)\s+ордер(?:а|у)?"
        r"|авансов(?:ый|ого)\s+отчет(?:а|у)?",
        r"квитанция|(?:кассовый\s+)?чек|приходный\s+кассовый\s+ордер"
        r"|расходный\s+кассовый\s+ордер|авансовый\s+отчет",
    ),
)
KIND_LABELS = {code: label for code, label, _, _ in DOC_KINDS}

_REF_BRANCHES = "|".join(f"(?P<{code}>{ref_pat})" for code, _, ref_pat, _ in DOC_KINDS)
_HDR_BRANCHES = "|".join(f"(?P<{code}>{hdr_pat})" for code, _, _, hdr_pat in DOC_KINDS)

REPORT_REF_RE = re.compile(
    rf"(?<![0-9a-zа-я])(?:{_REF_BRANCHES})\s*{DOC_SIGN}\s*(?P<num>{DOC_ID})"
    rf"(?:\s*от\s+(?P<date>{ANY_DATE}))?",
    re.IGNORECASE,
)
ATTACH_HDR_RE = re.compile(
    rf"(?<![0-9a-zа-я])(?:{_HDR_BRANCHES})\s*{DOC_SIGN}\s*(?P<num>{DOC_ID})"
    rf"(?:[ \t]*от\s+(?P<date>{ANY_DATE})|[ \t]+(?P<paydate>{DATE}))?",
    re.IGNORECASE,
)

BANK_ACCOUNT_PREFIX = re.compile(
    r"(?:расчетн\w*|корреспондентск\w*|корр\.?|лицев\w*|банковск\w*|транзитн\w*"
    r"|специальн\w*|единый\s+казначейск\w*)\s+$"
)
CROSS_REF_PREFIX = re.compile(
    r"\b(?:основани\w*|назначени\w*\s+платеж\w*|оплат\w*\s+по|перечислени\w*\s+по"
    r"|на\s+основании|согласно|в\s+соответствии|приложение\s+к|подтвержда\w*"
    r"|по\s+(?:договор\w*|счет\w*|акт\w*|табел\w*|накладн\w*|ведомост\w*)"
    r"|к\s+(?:договор\w*|счет\w*|акт\w*)|см\.)\b"
)
INLINE_PAGE_RE = re.compile(
    r"^\s*(?:[,;(—:-]|на\s)?\s*(?:лист(?:ы|а)?|страниц[аеы]|стр\.|л\.|с\.)\s*"
    r"(\d{1,3}(?:\s*[-,]\s*\d{1,3})*)(?![./]\d)"
)
TABLE_PAGE_TAIL_RE = re.compile(
    rf"{CASH}\s+(\d{{1,3}}(?:\s*[-,]\s*\d{{1,3}})*)\s*$"
)
REPORT_TABLE_CUE = re.compile(
    r"\b(?:фактически(?:е)?\s+затраты|перечень\s+приложений|перечень\s+подтверждающих"
    r"|реестр\s+(?:первичных\s+)?документов)\b|\bприложения\s*:"
)
PAGE_COL_HEADER = re.compile(r"\b(?:лист(?:ы)?|стр\.|страниц[аы]|л\.)\b")
ATTACH_PAGE_START = re.compile(
    rf"^(?:унифицированная\s+форма\b|{_HDR_BRANCHES}\b)"
)

PERIOD_RANGE_RE = re.compile(
    rf"(?:отчетн\w*\s+период|период)\s*:?\s*(?:с\s+)?({DATE})\s*(?:по|до|-)\s*({DATE})"
)
MONTH_YEAR_RE = re.compile(
    rf"\b(?:за\s+(?:(?:1(?:[- ]?[юй])?|2(?:[- ]?[юй])?|i{{1,2}}|перв\w*|втор\w*)\s+половин[уы]\s+)?|(?:отчетн\w*\s+)?период\s*:?\s*)"
    rf"({MONTH_WORD})\s+((?:19|20)\d{{2}})\b"
)
EXTRA_MONTH_YEAR_RE = re.compile(
    rf"(?:\b(?:и|по|-)\s+|,\s*)({MONTH_WORD})\s+((?:19|20)\d{{2}})\b"
)
MONTH_ONLY_RE = re.compile(
    rf"\bза\s+(?:(?:1(?:[- ]?[юй])?|2(?:[- ]?[юй])?|i{{1,2}}|перв\w*|втор\w*)\s+половин[уы]\s+)?({MONTH_WORD})\b(?!\s+(?:19|20)\d{{2}})"
)
DATE_TOKEN_RE = re.compile(rf"(?<!\d){DATE}(?!\d)")
SALARY_CUE_RE = re.compile(
    r"\b(?:заработн\w*\s+плат\w*|зарплат\w*|оплат\w*\s+труда|з/п|зп)\b"
)
ADVANCE_SALARY_RE = re.compile(
    r"\bаванс\w*\b.{0,60}\b(?:сотрудник\w*|работник\w*|ведомост\w*|реестр\w*|табел\w*|зарплат\w*|заработн\w*|з/п|оплат\w*\s+труда)\b"
    r"|\b(?:сотрудник\w*|работник\w*|ведомост\w*|реестр\w*|табел\w*)\b.{0,60}\bаванс\w*\b"
)
SALARY_EXCLUDE_RE = re.compile(
    r"\b(?:возврат\w*|ошибочн\w*|алимент\w*|исполнительн\w*\s+лист\w*|отпускн\w*"
    r"|больничн\w*|пособи\w*|компенсац\w*|задолженност\w*|прошл\w*\s+период\w*)\b"
)
PURPOSE_STOP_RE = re.compile(
    r"^(?:подписи|отметки\s+банка|м\.?\s*п\.?|исполнено|проведено|платежное\s+поручение)\b"
)
TIMESHEET_BODY_STOP = re.compile(
    r"^(?:фамилия|табельный\s+номер|отметки\s+о\s+явках|итого|код\s+вида)\b"
)

# Буквенно-цифровой номер табеля вида «12БВ-12345» (включая перенос в ячейке сводки).
TS_ALNUM_PREFIX = r"(?=[0-9a-zа-я]*\d)(?=[0-9a-zа-я]*[a-zа-я])[0-9a-zа-я]+"
TS_ALNUM_ID = rf"{TS_ALNUM_PREFIX}-\d+"
TS_TITLE_PAT = r"табел(?:ь|я|ю|ем|е)(?:\s+учета(?:\s+использования)?\s+рабочего\s+времени)?"
TS_INLINE_RE = re.compile(
    rf"(?<![0-9a-zа-я]){TS_TITLE_PAT}\s+(?P<num>{TS_ALNUM_ID})"
    rf"(?:\s*от\s+(?P<date>{ANY_DATE}))?",
    re.IGNORECASE,
)
TS_WRAP_START_RE = re.compile(
    rf"(?<![0-9a-zа-я]){TS_TITLE_PAT}\s+(?:{DOC_SIGN}\s*)?(?P<prefix>{TS_ALNUM_PREFIX})-\s*$",
    re.IGNORECASE,
)
TS_WRAP_TAIL_RE = re.compile(
    rf"\b(?:рабочего\s+)?времени\s+(?:{DOC_SIGN}\s*)?(?P<prefix>{TS_ALNUM_PREFIX})-\s*$",
    re.IGNORECASE,
)
TS_INLINE_TAIL_RE = re.compile(
    rf"\b(?:рабочего\s+)?времени\s+(?:{DOC_SIGN}\s*)?(?P<num>{TS_ALNUM_ID})"
    rf"(?:\s*от\s+(?P<date>{ANY_DATE}))?",
    re.IGNORECASE,
)
TS_WRAP_CONT_RE = re.compile(
    rf"^(?P<suffix>\d+)(?:\s+от(?:\s+(?P<date>{ANY_DATE}))?(?:\s|$)|\s*$)",
    re.IGNORECASE,
)
OCR_TS_HDR_RE = re.compile(
    rf"(?<![0-9a-zа-я])табель(?:\s+учета(?:\s+использования)?\s+рабочего\s+времени)?"
    rf"\s+(?:{DOC_SIGN}\s*(?P<num>{DOC_ID})|(?P<alnum>[0-9a-zа-я]{{1,12}}-[0-9a-zа-я]{{2,12}})(?![0-9a-zа-я]))"
    rf"(?:\s*от\s+(?P<date>{ANY_DATE}))?",
    re.IGNORECASE,
)
OCR_HOMOGLYPHS = str.maketrans("abcehkmoptxy", "авсенкмортху")
OCR_CONFUSABLES = str.maketrans({"з": "3", "в": "8", "о": "0", "б": "6", "ч": "4", "l": "1", "i": "1", "s": "5"})

# Заявка к договору в тексте бухгалтерской справки (с символом № у договора или без него).
ACC_NOTE_REQ_RE = re.compile(
    rf"\b(?:по\s+)?заявк(?:а|е|и|у|ой)\s*{DOC_SIGN}\s*(?P<req>{DOC_ID})"
    rf"(?:\s+от\s+{ANY_DATE})?\s+к\s+договор(?:у|а|ом|е)?"
    rf"(?:\s+(?:об\s+оказании\s+услуг|(?:возмездного\s+)?оказания\s+услуг"
    rf"|на\s+(?:оказание\s+услуг|выполнение\s+работ)|подряда|поставки))?"
    rf"\s*(?:{DOC_SIGN}\s*)?(?P<contract>{DOC_ID})",
    re.IGNORECASE,
)
ACC_NOTE_MULTI_CUE = re.compile(
    r"\b(?:по\s+(?:нескольким\s+)?заявкам|ведомост\w*|реестр\w*\s+заявок|сводн\w*"
    r"|итого\s+по\s+заявкам|в\s+разрезе\s+заявок|перечен\w*\s+заявок"
    r"|заявк(?:а|и|е|у|ам)\s*(?:№|#|n(?:o\.?|[°º]))\s*\S+\s*(?:и|,)\s*(?:№|#|n(?:o\.?|[°º])))\b"
)


@dataclass(frozen=True)
class OcrTimesheet:
    number: str
    norm_number: str
    page: int
    ref: str
    day: date | None


def _ocr_skeleton(raw: str) -> str:
    """Скелет идентификатора для фильтрации похожих OCR-символов (З/3, В/8, О/0, Б/6, омографы)."""
    cleaned = re.sub(r"\s*([-./])\s*", r"\1", raw.strip()).casefold().replace("ё", "е")
    # Ведущие нули значимы в буквенно-цифровых идентификаторах с префиксом до дефиса,
    # и отбрасываются только для чисто цифровых номеров без букв и дефиса.
    if cleaned.isdigit():
        cleaned = cleaned.lstrip("0") or "0"
    return cleaned.translate(OCR_HOMOGLYPHS).translate(OCR_CONFUSABLES)


def _ocr_similar(native_val: str, ocr_val: str) -> bool:
    """Игнорирует OCR-путаницу букв/цифр при равных суффиксах и равной длине префикса."""
    sa, sb = _ocr_skeleton(native_val), _ocr_skeleton(ocr_val)
    if sa == sb:
        return True
    # Граница таблицы в OCR-шапке может прилипнуть слева как один вертикальный штрих (1/l/I).
    ocr_lead = ocr_val.lstrip()[:1]
    if (
        "-" in sa
        and len(sa) >= 6
        and any(c.isalpha() for c in native_val)
        and any(c.isdigit() for c in native_val)
        and ocr_lead in {"1", "l", "I", "i", "|"}
        and len(sb) == len(sa) + 1
        and sb[1:] == sa
    ):
        return True
    if "-" in sa and "-" in sb:
        pa, sufa = sa.split("-", 1)
        pb, sufb = sb.split("-", 1)
        if sufa == sufb and len(pa) == len(pb):
            diffs = [(ca, cb) for ca, cb in zip(pa, pb) if ca != cb]
            if len(diffs) == 1:
                ca, cb = diffs[0]
                if (ca.isalpha() and cb.isdigit()) or (ca.isdigit() and cb.isalpha()):
                    return True
    return False


@dataclass(frozen=True)
class DocRef:
    kind: str
    number: str
    norm_number: str
    day: date | None
    short_date: str | None
    pages: tuple[int, ...] | None
    ref: str
    page: int


@dataclass(frozen=True)
class Attachment:
    kind: str
    number: str | None
    norm_number: str | None
    day: date | None
    page: int
    end_page: int
    ref: str


@dataclass(frozen=True)
class SalaryPurpose:
    months: frozenset[tuple[int, int]]
    month_nums: frozenset[int]
    ref: str
    page: int


def _norm_number(raw: str) -> str:
    cleaned = re.sub(r"\s*([-./])\s*", r"\1", raw.strip()).casefold()
    if cleaned.isdigit():
        return cleaned.lstrip("0") or "0"
    return cleaned


def _split_attached_ot(raw_num: str) -> tuple[str, bool]:
    if raw_num.endswith("от") and len(raw_num) > 2:
        prefix = raw_num[:-2]
        if any(ch.isdigit() for ch in prefix) and prefix[-1].isdigit():
            return prefix, True
    return raw_num, False


def _parse_any_date(raw: str | None) -> tuple[date | None, str | None]:
    if not raw:
        return None, None
    raw = raw.strip()
    if re.fullmatch(SHORT_DATE, raw):
        d, m, y = map(int, raw.split("."))
        try:
            date(2000 + y, m, d)
        except ValueError:
            return None, None
        return None, raw
    try:
        return parse_date(raw), None
    except ValueError:
        return None, None


def _dates_match(ref_day: date | None, ref_short: str | None, att_day: date | None) -> bool | None:
    if att_day is None or (ref_day is None and ref_short is None):
        return None
    if ref_day is not None:
        return ref_day == att_day
    return att_day.strftime("%d.%m.%y") == ref_short


def _format_ref_date(day: date | None, short_date: str | None) -> str:
    if day is not None:
        return day.strftime("%d.%m.%Y")
    return short_date or ""


def _period_months(start: date, end: date) -> set[tuple[int, int]]:
    months = set()
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        months.add((year, month))
        if month == 12:
            year += 1
            month = 1
        else:
            month += 1
    return months


def _parse_page_spec(spec: str) -> tuple[int, ...] | None:
    pages: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if "-" in part:
            bounds = [b.strip() for b in part.split("-")]
            if len(bounds) != 2 or not all(b.isdigit() for b in bounds):
                return None
            lo, hi = int(bounds[0]), int(bounds[1])
            if lo < 1 or hi < lo or hi > 500 or hi - lo > 30:
                return None
            pages.extend(range(lo, hi + 1))
        elif part.isdigit():
            val = int(part)
            if val < 1 or val > 500:
                return None
            pages.append(val)
        else:
            return None
    return tuple(dict.fromkeys(pages)) if pages else None


def _build_page_text(page_rows) -> tuple[str, list[tuple[int, int, int, str]]]:
    parts = []
    spans = []
    pos = 0
    for idx, row in enumerate(page_rows):
        if not row.text:
            continue
        if parts:
            parts.append("\n")
            pos += 1
        start = pos
        parts.append(row.text)
        pos += len(row.text)
        spans.append((start, pos, idx, row.ref))
    return "".join(parts), spans


def _ref_for_offset(spans: list[tuple[int, int, int, str]], offset: int) -> tuple[int, str]:
    for start, end, idx, ref in spans:
        if start <= offset <= end:
            return idx, ref
    return spans[-1][2], spans[-1][3]


def _match_kind(match: re.Match) -> str:
    for code, _, _, _ in DOC_KINDS:
        if match.group(code) is not None:
            return code
    return ""


def _is_page_ref_line(text: str, page: int) -> bool:
    """Строка со ссылкой на документ и явным указанием другой страницы — это ссылка отчёта, а не заголовок приложения."""
    for m in REPORT_REF_RE.finditer(text):
        tail = text[m.end() : m.end() + 50]
        if pm := INLINE_PAGE_RE.match(tail):
            pages = _parse_page_spec(pm.group(1))
            if pages and page not in pages:
                return True
    return False


def _split_pages(rows_list) -> tuple[set[int], list[int], dict[int, list]]:
    by_page: dict[int, list] = defaultdict(list)
    for row in rows_list:
        if row.page is not None:
            by_page[row.page].append(row)
    if not by_page:
        return set(), [], by_page
    ordered = sorted(by_page)
    report_pages: set[int] = set()
    for page in ordered:
        page_rows = by_page[page]
        joined = " ".join(r.text for r in page_rows if r.text)
        if page == 1 or REPORT_TABLE_CUE.search(joined):
            report_pages.add(page)
        elif (
            (page - 1) in report_pages
            and page_rows
            and not any(
                ATTACH_PAGE_START.match(r.text) and not _is_page_ref_line(r.text, page)
                for r in page_rows[:4]
                if r.text
            )
            and any(
                r.text.startswith("итого") or REPORT_REF_RE.search(r.text)
                for r in page_rows
            )
        ):
            report_pages.add(page)
    attachment_pages = [p for p in ordered if p not in report_pages]
    return report_pages, attachment_pages, by_page


def _extract_report_refs(page: int, page_rows) -> list[DocRef]:
    text, spans = _build_page_text(page_rows)
    if not text:
        return []
    has_page_col = any(
        ("документ" in r.text or "подтверждающ" in r.text) and PAGE_COL_HEADER.search(r.text)
        for r in page_rows[:12]
        if r.text
    )
    # Также проверяем случай, когда заголовок столбца «Лист» на строке рядом с «Документы».
    if not has_page_col:
        top_text = " ".join(r.text for r in page_rows[:10] if r.text)
        if ("документ" in top_text or "фактические затраты" in top_text) and re.search(
            r"\b(?:лист(?:ы)?|стр\.|страниц[аы])\b", top_text
        ):
            has_page_col = True

    found: list[DocRef] = []
    # Предварительно находим номера страниц из столбца «Лист» для строк таблицы.
    row_table_pages: dict[int, tuple[int, ...]] = {}
    if has_page_col:
        for idx, row in enumerate(page_rows):
            if m := TABLE_PAGE_TAIL_RE.search(row.text):
                parsed = _parse_page_spec(m.group(1))
                if parsed:
                    row_table_pages[idx] = parsed

    for match in REPORT_REF_RE.finditer(text):
        kind = _match_kind(match)
        prefix_ctx = text[max(0, match.start() - 30) : match.start()]
        if kind == "invoice" and BANK_ACCOUNT_PREFIX.search(prefix_ctx):
            continue
        if (
            kind == "payment"
            and re.fullmatch(r"п\.?\s*/?\s*п\.?", match.group("payment"))
            and re.search(rf"{DOC_SIGN}\s*$", prefix_ctx)
        ):
            continue
        raw_num, had_ot = _split_attached_ot(match.group("num"))
        if not any(ch.isdigit() for ch in raw_num):
            continue
        raw_date = match.group("date")
        end_pos = match.end()
        if raw_date is None and had_ot:
            after_ot = re.match(rf"\s+({ANY_DATE})", text[end_pos:])
            if after_ot:
                raw_date = after_ot.group(1)
                end_pos += after_ot.end()
        day, short_date = _parse_any_date(raw_date)
        if raw_date and day is None and short_date is None:
            # Явно некорректная дата в ссылке: не используем её как валидную.
            continue
        line_idx, ref_id = _ref_for_offset(spans, match.start())
        tail = text[end_pos : end_pos + 50].split("\n", 1)[0]
        pages = None
        if pm := INLINE_PAGE_RE.match(tail):
            pages = _parse_page_spec(pm.group(1))
        if pages is None and has_page_col:
            # Проверяем текущую строку или ближайшую следующую строку той же записи (при переносе ячейки).
            if line_idx in row_table_pages:
                pages = row_table_pages[line_idx]
            elif (
                line_idx + 1 in row_table_pages
                and page_rows[line_idx + 1].ref == ref_id
            ):
                pages = row_table_pages[line_idx + 1]
        found.append(
            DocRef(
                kind=kind,
                number=raw_num.strip(),
                norm_number=_norm_number(raw_num),
                day=day,
                short_date=short_date,
                pages=pages,
                ref=ref_id,
                page=page,
            )
        )

    # Буквенно-цифровые номера табеля без знака «№» (прямая запись и перенос через строку сумм).
    seen_ts = {(r.norm_number, r.ref) for r in found if r.kind == "timesheet"}
    for match in TS_INLINE_RE.finditer(text):
        raw_num = match.group("num").strip()
        norm_num = _norm_number(raw_num)
        if norm_num in {"т-12", "т-13"}:
            continue
        line_idx, ref_id = _ref_for_offset(spans, match.start())
        if (norm_num, ref_id) in seen_ts:
            continue
        day, short_date = _parse_any_date(match.group("date"))
        if match.group("date") and day is None and short_date is None:
            continue
        tail = text[match.end() : match.end() + 50].split("\n", 1)[0]
        pages = None
        if pm := INLINE_PAGE_RE.match(tail):
            pages = _parse_page_spec(pm.group(1))
        if pages is None and has_page_col:
            pages = row_table_pages.get(line_idx) or (
                row_table_pages.get(line_idx + 1)
                if line_idx + 1 < len(page_rows) and page_rows[line_idx + 1].ref == ref_id
                else None
            )
        seen_ts.add((norm_num, ref_id))
        found.append(
            DocRef(
                kind="timesheet",
                number=raw_num,
                norm_number=norm_num,
                day=day,
                short_date=short_date,
                pages=pages,
                ref=ref_id,
                page=page,
            )
        )

    def _has_timesheet_context(line_i: int) -> bool:
        prev = " ".join(r.text for r in page_rows[max(0, line_i - 5) : line_i] if r.text)
        return "табел" in prev and ("учета" in prev or "рабочего" in prev)

    for idx, row in enumerate(page_rows):
        if not row.text:
            continue
        # Разрыв до «времени», но сам номер целиком в строке «времени 10ВГ-42352».
        if (inl_m := TS_INLINE_TAIL_RE.search(row.text)) and not TS_INLINE_RE.search(row.text):
            if _has_timesheet_context(idx):
                raw_num = inl_m.group("num").strip()
                norm_num = _norm_number(raw_num)
                if norm_num not in {"т-12", "т-13"} and (norm_num, row.ref) not in seen_ts:
                    day, short_date = _parse_any_date(inl_m.group("date"))
                    if not (inl_m.group("date") and day is None and short_date is None):
                        tail_after = row.text[inl_m.end() :]
                        pages = _parse_page_spec(pm.group(1)) if (pm := INLINE_PAGE_RE.match(tail_after)) else None
                        if pages is None and has_page_col:
                            for k in range(max(0, idx - 2), min(len(page_rows), idx + 3)):
                                if k in row_table_pages:
                                    pages = row_table_pages[k]
                                    break
                        seen_ts.add((norm_num, row.ref))
                        found.append(
                            DocRef(
                                kind="timesheet",
                                number=raw_num,
                                norm_number=norm_num,
                                day=day,
                                short_date=short_date,
                                pages=pages,
                                ref=row.ref,
                                page=page,
                            )
                        )

        start_m = TS_WRAP_START_RE.search(row.text)
        if not start_m:
            tail_m = TS_WRAP_TAIL_RE.search(row.text)
            if tail_m and _has_timesheet_context(idx):
                start_m = tail_m
        if not start_m:
            continue
        prefix = start_m.group("prefix").strip()
        pages = None
        if has_page_col:
            for k in range(max(0, idx - 2), idx + 1):
                if k in row_table_pages:
                    pages = row_table_pages[k]
                    break
        for nxt_idx in range(idx + 1, min(len(page_rows), idx + 6)):
            nxt = page_rows[nxt_idx]
            if not nxt.text:
                continue
            if pages is None and has_page_col and nxt_idx in row_table_pages:
                pages = row_table_pages[nxt_idx]
            cont_m = TS_WRAP_CONT_RE.match(nxt.text)
            if not cont_m:
                continue
            suffix = cont_m.group("suffix")
            raw_num = f"{prefix}-{suffix}"
            norm_num = _norm_number(raw_num)
            if norm_num in {"т-12", "т-13"} or (norm_num, row.ref) in seen_ts:
                break
            raw_date = cont_m.group("date")
            tail_after = nxt.text[cont_m.end() :]
            if raw_date is None and re.search(r"\bот\s*$", nxt.text):
                for d_idx in range(nxt_idx + 1, min(len(page_rows), nxt_idx + 4)):
                    d_row = page_rows[d_idx]
                    if pages is None and has_page_col and d_idx in row_table_pages:
                        pages = row_table_pages[d_idx]
                    if dm := re.match(rf"^({ANY_DATE})\b", d_row.text):
                        raw_date = dm.group(1)
                        tail_after = d_row.text[dm.end() :]
                        break
            day, short_date = _parse_any_date(raw_date)
            if raw_date and day is None and short_date is None:
                break
            if pages is None:
                if pm := INLINE_PAGE_RE.match(tail_after):
                    pages = _parse_page_spec(pm.group(1))
            seen_ts.add((norm_num, row.ref))
            found.append(
                DocRef(
                    kind="timesheet",
                    number=raw_num,
                    norm_number=norm_num,
                    day=day,
                    short_date=short_date,
                    pages=pages,
                    ref=row.ref,
                    page=page,
                )
            )
            break
    return found


def _extract_tabular_meta(page_rows) -> tuple[str | None, date | None, str | None]:
    """Извлекает номер документа и дату составления из шапки форм Т-12/Т-13/ТОРГ-12."""
    for i, row in enumerate(page_rows):
        nxt_text = page_rows[i + 1].text if i + 1 < len(page_rows) else ""
        split_hdr = (
            "номер" in row.text
            and "дата" in row.text
            and "документа" in nxt_text
            and "составления" in nxt_text
        )
        if not split_hdr and "номер документа" not in row.text and "дата составления" not in row.text:
            continue
        # Вариант с подписями в отдельных строках «номер документа: 3» / «дата составления: 31.03.2025».
        num_inline = re.search(rf"номер документа\s*:?\s*({DOC_ID})", row.text)
        date_inline = re.search(rf"дата составления\s*:?\s*({DATE})", row.text)
        if num_inline and any(ch.isdigit() for ch in num_inline.group(1)):
            d_val, _ = _parse_any_date(date_inline.group(1)) if date_inline else (None, None)
            if d_val is None:
                for nxt in page_rows[i + 1 : i + 4]:
                    if m := re.search(rf"дата составления\s*:?\s*({DATE})", nxt.text):
                        d_val, _ = _parse_any_date(m.group(1))
                        break
            return num_inline.group(1), d_val, row.ref
        # Табличная шапка: ищем значения в следующих строках до начала основной таблицы.
        start_idx = i + 2 if split_hdr else i + 1
        window = []
        for nxt in page_rows[start_idx : start_idx + 8]:
            if not nxt.text or TIMESHEET_BODY_STOP.match(nxt.text):
                break
            if nxt.text in {"дата составления", "отчетный период", "с", "по", "с по"}:
                continue
            window.append(nxt)
        if not window:
            continue
        joined = " ".join(r.text for r in window)
        dates = [m.group(0) for m in DATE_TOKEN_RE.finditer(joined)]
        parsed_dates = []
        for d_str in dates:
            d_val, _ = _parse_any_date(d_str)
            if d_val is not None:
                parsed_dates.append(d_val)
        # Ищем первый токен номера до первой даты.
        first_date_pos = DATE_TOKEN_RE.search(joined)
        prefix = joined[: first_date_pos.start()].strip() if first_date_pos else joined
        num_tokens = [
            tok
            for tok in re.findall(DOC_ID, prefix)
            if any(ch.isdigit() for ch in tok) and not re.fullmatch(r"(?:19|20)\d{2}", tok)
        ]
        doc_num = num_tokens[0] if num_tokens else None
        # При 3 датах в Т-12/Т-13: первая — дата составления, две последние — отчётный период.
        doc_date = parsed_dates[0] if len(parsed_dates) in (1, 3) else None
        if doc_num or doc_date:
            return doc_num, doc_date, window[0].ref
    return None, None, None


def _extract_attachments(page: int, page_rows) -> list[Attachment]:
    text, spans = _build_page_text(page_rows)
    if not text:
        return []
    found: list[Attachment] = []
    is_upd_page = bool(re.search(r"\bуниверсальн\w*\s+передаточн\w*\s+документ", text))
    # Ограничиваем зону поиска заголовка в платёжном поручении до «назначение платежа»,
    # кроме случая нескольких платёжных поручений на одной странице.
    for match in ATTACH_HDR_RE.finditer(text):
        kind = _match_kind(match)
        line_start = text.rfind("\n", 0, match.start()) + 1
        line_prefix = text[line_start : match.start()]
        if CROSS_REF_PREFIX.search(line_prefix):
            continue
        if kind == "invoice" and BANK_ACCOUNT_PREFIX.search(line_prefix):
            continue
        # Внутри платёжного поручения не принимаем ссылки из назначения платежа за заголовок.
        if kind != "payment":
            prior_ctx = text[max(0, match.start() - 160) : match.start()]
            if re.search(r"\bназначение\s+платежа\b", prior_ctx):
                continue
        if kind == "invoice_vat" and is_upd_page:
            kind = "upd"
        raw_num, had_ot = _split_attached_ot(match.group("num"))
        if not any(ch.isdigit() for ch in raw_num):
            continue
        raw_date = match.group("date") or (match.group("paydate") if kind == "payment" else None)
        day, _ = _parse_any_date(raw_date)
        line_idx, ref_id = _ref_for_offset(spans, match.start())
        # Дата на следующей строке сразу после заголовка (форма 0401060 или перенос строки).
        if day is None:
            for nxt in page_rows[line_idx + 1 : line_idx + 3]:
                if not nxt.text:
                    continue
                if m := re.match(rf"^(?:от\s+|дата(?:\s+составления)?\s*:?\s*)?({DATE})\b", nxt.text):
                    day, _ = _parse_any_date(m.group(1))
                    if day is not None:
                        break
                elif had_ot and (m := re.match(rf"^({DATE})\b", nxt.text)):
                    day, _ = _parse_any_date(m.group(1))
                    if day is not None:
                        break
        found.append(
            Attachment(
                kind=kind,
                number=raw_num.strip(),
                norm_number=_norm_number(raw_num),
                day=day,
                page=page,
                end_page=page,
                ref=ref_id,
            )
        )

    # Табеля в табличных формах (Т-12, Т-13) и без знака «№», даже ниже многострочного блока реквизитов.
    if not any(a.kind == "timesheet" for a in found):
        for idx, row in enumerate(page_rows):
            if not re.search(r"\bтабель(?:\s+учета(?:\s+использования)?\s+рабочего\s+времени)?\b", row.text):
                continue
            pos = row.text.find("табель")
            if CROSS_REF_PREFIX.search(row.text[:pos]):
                continue
            nxt_text = page_rows[idx + 1].text if idx + 1 < len(page_rows) else ""
            is_ts_hdr = (
                "учета" in row.text
                or "учета" in nxt_text
                or bool(DATE_TOKEN_RE.search(row.text))
                or bool(TS_INLINE_RE.search(row.text))
                or row.text.startswith("табель")
            )
            if not is_ts_hdr:
                continue
            doc_num, doc_date, meta_ref = _extract_tabular_meta(page_rows)
            if not doc_num and (m := TS_INLINE_RE.search(row.text)):
                cand = m.group("num").strip()
                if _norm_number(cand) not in {"т-12", "т-13"}:
                    doc_num = cand
                    if doc_date is None and m.group("date"):
                        doc_date, _ = _parse_any_date(m.group("date"))
            found.append(
                Attachment(
                    kind="timesheet",
                    number=doc_num,
                    norm_number=_norm_number(doc_num) if doc_num else None,
                    day=doc_date,
                    page=page,
                    end_page=page,
                    ref=meta_ref or row.ref,
                )
            )
            break
    # Бухгалтерская справка без номера (нужна для внутренней сверки заявок к договору).
    if not any(a.kind == "accounting_note" for a in found):
        for row in page_rows[:12]:
            if re.search(r"\b(?:бухгалтерская|бух\.?)\s*справка(?:[- ]расчет)?\b", row.text):
                pos = row.text.find("справк")
                if CROSS_REF_PREFIX.search(row.text[:pos]):
                    continue
                found.append(
                    Attachment(
                        kind="accounting_note",
                        number=None,
                        norm_number=None,
                        day=None,
                        page=page,
                        end_page=page,
                        ref=row.ref,
                    )
                )
                break
    if not any(a.kind == "waybill" for a in found):
        for row in page_rows[:15]:
            if re.search(r"\bтоварная\s+накладная\b", row.text):
                if CROSS_REF_PREFIX.search(row.text[: row.text.find("товарная")]):
                    continue
                doc_num, doc_date, meta_ref = _extract_tabular_meta(page_rows)
                if doc_num:
                    found.append(
                        Attachment(
                            kind="waybill",
                            number=doc_num,
                            norm_number=_norm_number(doc_num),
                            day=doc_date,
                            page=page,
                            end_page=page,
                            ref=meta_ref or row.ref,
                        )
                    )
                break
    return found


def _assign_page_spans(attachments: list[Attachment], attachment_pages: list[int], ocr_pages: set[int]) -> list[Attachment]:
    """Продлевает диапазон страниц многостраничного приложения до следующего заголовка."""
    pages_with_headers = {a.page for a in attachments}
    all_pages = sorted(set(attachment_pages))
    updated = []
    for att in attachments:
        end_page = att.page
        for p in all_pages:
            if p <= att.page:
                continue
            if p in pages_with_headers or p in ocr_pages:
                break
            if p == end_page + 1:
                end_page = p
            else:
                break
        updated.append(
            Attachment(
                kind=att.kind,
                number=att.number,
                norm_number=att.norm_number,
                day=att.day,
                page=att.page,
                end_page=end_page,
                ref=att.ref,
            )
        )
    return updated


def _extract_timesheet_period(page_rows) -> tuple[frozenset[tuple[int, int]] | None, frozenset[int] | None, str | None]:
    text, spans = _build_page_text(page_rows)
    if not text:
        return None, None, None
    dated_sets: list[tuple[frozenset[tuple[int, int]], str]] = []
    month_only_sets: list[tuple[frozenset[int], str]] = []

    for m in PERIOD_RANGE_RE.finditer(text):
        d1, _ = _parse_any_date(m.group(1))
        d2, _ = _parse_any_date(m.group(2))
        if d1 and d2 and d1 <= d2 and (d2 - d1).days <= 366:
            _, ref_id = _ref_for_offset(spans, m.start())
            dated_sets.append((frozenset(_period_months(d1, d2)), ref_id))

    # Табличный блок Т-12/Т-13: «отчетный период» -> две даты с/по в следующих строках.
    if not dated_sets:
        for i, row in enumerate(page_rows):
            if "отчетный период" not in row.text:
                continue
            header_ctx = " ".join(r.text for r in page_rows[max(0, i - 2) : i + 2])
            has_doc_date = "дата составления" in header_ctx or (
                "дата" in header_ctx and "составления" in header_ctx
            )
            expected = 3 if has_doc_date else 2
            parsed: list[tuple[date, str]] = []
            for nxt in page_rows[i + 1 : i + 8]:
                if not nxt.text or TIMESHEET_BODY_STOP.match(nxt.text):
                    break
                for dm in DATE_TOKEN_RE.finditer(nxt.text):
                    dv, _ = _parse_any_date(dm.group(0))
                    if dv is not None:
                        parsed.append((dv, nxt.ref))
                if len(parsed) >= expected:
                    break
            if len(parsed) >= 2:
                pair = parsed[1:3] if expected == 3 and len(parsed) >= 3 else parsed[:2]
                (d1, _), (d2, d2_ref) = pair
                if d1 <= d2 and (d2 - d1).days <= 366:
                    dated_sets.append((frozenset(_period_months(d1, d2)), d2_ref))

    for m in MONTH_YEAR_RE.finditer(text):
        month_num = MONTH_MAP[m.group(1)]
        year_num = int(m.group(2))
        _, ref_id = _ref_for_offset(spans, m.start())
        dated_sets.append((frozenset({(year_num, month_num)}), ref_id))

    if dated_sets:
        unique = {months for months, _ in dated_sets}
        if len(unique) != 1:
            return None, None, None
        return dated_sets[0][0], None, dated_sets[0][1]

    for m in MONTH_ONLY_RE.finditer(text):
        month_num = MONTH_MAP[m.group(1)]
        _, ref_id = _ref_for_offset(spans, m.start())
        month_only_sets.append((frozenset({month_num}), ref_id))

    if month_only_sets:
        unique = {months for months, _ in month_only_sets}
        if len(unique) != 1:
            return None, None, None
        return None, month_only_sets[0][0], month_only_sets[0][1]

    return None, None, None


def _extract_salary_purposes(page: int, page_rows) -> list[SalaryPurpose]:
    """Извлекает месяц назначения зарплатного платежа (включая переносы строк)."""
    purposes: list[SalaryPurpose] = []
    # Собираем связные фрагменты назначения платежа (останавливаясь на подписях/штампах).
    blocks: list[list] = []
    current: list = []
    for row in page_rows:
        if not row.text:
            continue
        if PURPOSE_STOP_RE.match(row.text):
            if current:
                blocks.append(current)
                current = []
            continue
        current.append(row)
    if current:
        blocks.append(current)

    for block in blocks:
        text, spans = _build_page_text(block)
        if not text:
            continue
        for cue in list(SALARY_CUE_RE.finditer(text)) + list(ADVANCE_SALARY_RE.finditer(text)):
            # Берём локальное окно вокруг упоминания зарплаты (до 140 символов вперёд и 40 назад).
            win_start = max(0, cue.start() - 40)
            win_end = min(len(text), cue.end() + 140)
            # Не выходим за границы следующего предложения с новым несвязанным контекстом.
            window = text[win_start:win_end]
            if SALARY_EXCLUDE_RE.search(window):
                continue
            months: set[tuple[int, int]] = set()
            month_nums: set[int] = set()
            ref_offset = cue.start()
            for m in PERIOD_RANGE_RE.finditer(window):
                d1, _ = _parse_any_date(m.group(1))
                d2, _ = _parse_any_date(m.group(2))
                if d1 and d2 and d1 <= d2 and (d2 - d1).days <= 366:
                    months.update(_period_months(d1, d2))
                    ref_offset = win_start + m.start()
            for m in MONTH_YEAR_RE.finditer(window):
                months.add((int(m.group(2)), MONTH_MAP[m.group(1)]))
                ref_offset = win_start + m.start()
            if months:
                for m in EXTRA_MONTH_YEAR_RE.finditer(window):
                    months.add((int(m.group(2)), MONTH_MAP[m.group(1)]))
            if not months:
                for m in MONTH_ONLY_RE.finditer(window):
                    month_nums.add(MONTH_MAP[m.group(1)])
                    ref_offset = win_start + m.start()
            if months or month_nums:
                _, ref_id = _ref_for_offset(spans, ref_offset)
                purposes.append(
                    SalaryPurpose(
                        months=frozenset(months),
                        month_nums=frozenset(month_nums),
                        ref=ref_id,
                        page=page,
                    )
                )
                break
    return purposes


def _format_months(months: frozenset[tuple[int, int]]) -> str:
    ordered = sorted(months)
    return ", ".join(f"{MONTH_NOM[m - 1]} {y}" for y, m in ordered)


def _format_month_nums(month_nums: frozenset[int]) -> str:
    return ", ".join(MONTH_NOM[m - 1] for m in sorted(month_nums))


def _check_timesheet_periods(result, fin_period, report_months, attachments, by_page, seen_conflicts):
    report_month_nums = {m for _, m in report_months}
    fin_refs = refs_for(fin_period)
    if not fin_refs:
        return
    checked_pages: set[int] = set()
    for att in attachments:
        if att.kind != "timesheet" or att.page in checked_pages:
            continue
        checked_pages.add(att.page)
        dated, month_only, period_ref = _extract_timesheet_period(by_page[att.page])
        if not period_ref:
            continue
        refs = list(dict.fromkeys([*fin_refs, period_ref]))
        if len(refs) < 2:
            continue
        if dated is not None:
            if dated <= report_months:
                result.compare(
                    "timesheet_period",
                    "covered",
                    f"Период табеля ({_format_months(dated)}) соответствует отчётному периоду.",
                    refs,
                )
            elif dated.isdisjoint(report_months):
                key = ("timesheet_period", refs[0], refs[-1])
                if key not in seen_conflicts:
                    seen_conflicts.add(key)
                    result.conflict(
                        "timesheet_period",
                        f"Месяц приложенного табеля ({_format_months(dated)}) не совпадает "
                        f"с отчётным периодом ({_format_months(frozenset(report_months))}).",
                        refs,
                        "Проверить принадлежность табеля к отчётному периоду и приложить корректный табель.",
                    )
        elif month_only is not None and month_only.isdisjoint(report_month_nums):
            key = ("timesheet_period", refs[0], refs[-1])
            if key not in seen_conflicts:
                seen_conflicts.add(key)
                result.conflict(
                    "timesheet_period",
                    f"Месяц приложенного табеля ({_format_month_nums(month_only)}) не совпадает "
                    f"с отчётным периодом ({_format_months(frozenset(report_months))}).",
                    refs,
                    "Проверить принадлежность табеля к отчётному периоду и приложить корректный табель.",
                )


def _check_salary_payments(result, fin_period, report_months, attachments, by_page, seen_conflicts):
    report_month_nums = {m for _, m in report_months}
    fin_refs = refs_for(fin_period)
    if not fin_refs:
        return
    checked_pages: set[int] = set()
    for att in attachments:
        if att.kind != "payment" or att.page in checked_pages:
            continue
        checked_pages.add(att.page)
        for purpose in _extract_salary_purposes(att.page, by_page[att.page]):
            refs = list(dict.fromkeys([*fin_refs, purpose.ref]))
            if len(refs) < 2:
                continue
            if purpose.months:
                if purpose.months <= report_months:
                    result.compare(
                        "salary_payment_period",
                        "covered",
                        f"Месяц назначения зарплатного платежа ({_format_months(purpose.months)}) "
                        f"соответствует отчётному периоду.",
                        refs,
                    )
                elif purpose.months.isdisjoint(report_months):
                    key = ("salary_payment_period", refs[0], refs[-1])
                    if key not in seen_conflicts:
                        seen_conflicts.add(key)
                        result.conflict(
                            "salary_payment_period",
                            f"Месяц в назначении зарплатного платежа ({_format_months(purpose.months)}) "
                            f"не совпадает с отчётным периодом ({_format_months(frozenset(report_months))}).",
                            refs,
                            "Проверить назначение платежа и соответствие платёжного поручения отчётному периоду.",
                        )
            elif purpose.month_nums and purpose.month_nums.isdisjoint(report_month_nums):
                key = ("salary_payment_period", refs[0], refs[-1])
                if key not in seen_conflicts:
                    seen_conflicts.add(key)
                    result.conflict(
                        "salary_payment_period",
                        f"Месяц в назначении зарплатного платежа ({_format_month_nums(purpose.month_nums)}) "
                        f"не совпадает с отчётным периодом ({_format_months(frozenset(report_months))}).",
                        refs,
                        "Проверить назначение платежа и соответствие платёжного поручения отчётному периоду.",
                    )


def _page_overlaps(cited_pages: tuple[int, ...], att: Attachment, offset: int = 0) -> bool:
    return any(att.page <= p + offset <= att.end_page for p in cited_pages)


def _detect_page_offset(exact_pairs: list[tuple[DocRef, Attachment]], report_end_page: int) -> int | None:
    """Определяет единую схему нумерации страниц: 0 (сквозная PDF) или report_end_page (от приложений)."""
    with_pages = [(ref, att) for ref, att in exact_pairs if ref.pages]
    if not with_pages:
        return None
    if all(_page_overlaps(ref.pages, att, 0) for ref, att in with_pages):
        return 0
    if report_end_page > 0 and all(_page_overlaps(ref.pages, att, report_end_page) for ref, att in with_pages):
        return report_end_page
    if any(_page_overlaps(ref.pages, att, 0) for ref, att in with_pages):
        return 0
    return None


def _check_reference_links(result, report_refs, attachments, report_end_page, ocr_pages, seen_conflicts):
    numbered_atts = [att for att in attachments if att.norm_number is not None]
    if not report_refs or not numbered_atts:
        return

    # 1. Ищем точные совпадения по (kind, norm_number) и совместимой дате.
    exact_matches: dict[int, list[Attachment]] = {}
    matched_att_ids: set[int] = set()
    for r_idx, ref in enumerate(report_refs):
        candidates = [
            (a_idx, att)
            for a_idx, att in enumerate(numbered_atts)
            if att.kind == ref.kind
            and att.norm_number == ref.norm_number
            and _dates_match(ref.day, ref.short_date, att.day) is not False
        ]
        if candidates:
            exact_matches[r_idx] = [att for _, att in candidates]
            matched_att_ids.update(a_idx for a_idx, _ in candidates)

    exact_pairs = [
        (report_refs[r_idx], atts[0])
        for r_idx, atts in exact_matches.items()
        if len(atts) == 1
    ]
    page_offset = _detect_page_offset(exact_pairs, report_end_page)

    # 2. Фиксируем подтверждённые совпадения и проверяем явные номера страниц.
    for r_idx, atts in exact_matches.items():
        ref = report_refs[r_idx]
        if len(atts) == 1:
            att = atts[0]
            refs = list(dict.fromkeys([ref.ref, att.ref]))
            if len(refs) >= 2:
                result.compare(
                    "archive_link",
                    "covered",
                    f"Ссылка «{KIND_LABELS[ref.kind]} № {ref.number}» подтверждена приложением на стр. {att.page}.",
                    refs,
                )
        if not ref.pages:
            continue
        # Если хотя бы один совпадающий документ лежит на указанной странице (с учётом offset) — всё верно.
        eff_offset = page_offset or 0
        if any(_page_overlaps(ref.pages, att, eff_offset) for att in atts):
            continue
        # Если схема нумерации не определена и единственная пара допускает относительную нумерацию — воздержимся.
        if (
            page_offset is None
            and report_end_page > 0
            and any(_page_overlaps(ref.pages, att, report_end_page) for att in atts)
        ):
            continue
        # Если любая из указанных страниц содержит OCR — там может быть дубликат/оригинал, воздержимся.
        if any((p + eff_offset) in ocr_pages or p in ocr_pages for p in ref.pages):
            continue
        if len(atts) == 1:
            att = atts[0]
            refs = list(dict.fromkeys([ref.ref, att.ref]))
            if len(refs) >= 2:
                key = ("archive_link_page", refs[0], refs[1])
                if key not in seen_conflicts:
                    seen_conflicts.add(key)
                    cited = (
                        str(ref.pages[0])
                        if len(ref.pages) == 1
                        else f"{ref.pages[0]}-{ref.pages[-1]}"
                    )
                    result.conflict(
                        "archive_link_page",
                        f"Неверный номер страницы для «{KIND_LABELS[ref.kind]} № {ref.number}»: "
                        f"в отчёте указан лист {cited}, фактически документ расположен на стр. {att.page}.",
                        refs,
                        "Исправить ссылку на номер листа в финансовом отчёте или порядок приложений.",
                    )

    # 3. Несовпадение даты при совпадении (kind, norm_number).
    unmatched_refs = [
        (r_idx, ref) for r_idx, ref in enumerate(report_refs) if r_idx not in exact_matches
    ]
    unmatched_atts = [
        (a_idx, att) for a_idx, att in enumerate(numbered_atts) if a_idx not in matched_att_ids
    ]
    date_conflict_refs: set[int] = set()
    date_conflict_atts: set[int] = set()

    for r_idx, ref in unmatched_refs:
        if ref.day is None and ref.short_date is None:
            continue
        same_num_atts = [
            (a_idx, att)
            for a_idx, att in unmatched_atts
            if att.kind == ref.kind
            and att.norm_number == ref.norm_number
            and _dates_match(ref.day, ref.short_date, att.day) is False
        ]
        same_num_refs = [
            idx
            for idx, other in unmatched_refs
            if other.kind == ref.kind and other.norm_number == ref.norm_number
        ]
        if len(same_num_atts) != 1:
            continue
        a_idx, att = same_num_atts[0]
        eff_offset = page_offset or 0
        page_points_here = bool(ref.pages and _page_overlaps(ref.pages, att, eff_offset))
        if len(same_num_refs) != 1 and not page_points_here:
            continue
        if ref.pages and not page_points_here and any((p + eff_offset) in ocr_pages or p in ocr_pages for p in ref.pages):
            continue
        if not ref.pages and ocr_pages:
            continue
        refs = list(dict.fromkeys([ref.ref, att.ref]))
        if len(refs) >= 2:
            key = ("archive_link_date", refs[0], refs[1])
            if key not in seen_conflicts:
                seen_conflicts.add(key)
                date_conflict_refs.add(r_idx)
                date_conflict_atts.add(a_idx)
                result.conflict(
                    "archive_link_date",
                    f"Расхождение даты документа «{KIND_LABELS[ref.kind]} № {ref.number}»: "
                    f"в отчёте указано от {_format_ref_date(ref.day, ref.short_date)}, "
                    f"в приложении — от {att.day:%d.%m.%Y}.",
                    refs,
                    "Сверить дату документа в таблице финансового отчёта с приложенным оригиналом.",
                )

    # 4. Несовпадение номера документа.
    rem_refs = [(i, r) for i, r in unmatched_refs if i not in date_conflict_refs]
    rem_atts = [(i, a) for i, a in unmatched_atts if i not in date_conflict_atts]

    for r_idx, ref in rem_refs:
        # 4a. Явная страница указывает на единственный документ того же вида с другим номером.
        if ref.pages:
            eff_offset = page_offset or 0
            if any((p + eff_offset) in ocr_pages or p in ocr_pages for p in ref.pages):
                continue
            on_page_same_kind = [
                att
                for _, att in rem_atts
                if att.kind == ref.kind and _page_overlaps(ref.pages, att, eff_offset)
            ]
            # Проверяем, что на этой странице нет другого уже сопоставленного документа того же вида.
            all_on_page_same_kind = [
                att
                for att in numbered_atts
                if att.kind == ref.kind and _page_overlaps(ref.pages, att, eff_offset)
            ]
            if len(on_page_same_kind) == 1 and len(all_on_page_same_kind) == 1:
                att = on_page_same_kind[0]
                date_ok = _dates_match(ref.day, ref.short_date, att.day)
                # При неизвестной схеме нумерации требуем совпадения дат для полной однозначности.
                if page_offset is not None or date_ok is True:
                    refs = list(dict.fromkeys([ref.ref, att.ref]))
                    if len(refs) >= 2:
                        key = ("archive_link_number", refs[0], refs[1])
                        if key not in seen_conflicts:
                            seen_conflicts.add(key)
                            result.conflict(
                                "archive_link_number",
                                f"Расхождение номера документа «{KIND_LABELS[ref.kind]}» на стр. {att.page}: "
                                f"в отчёте указан № {ref.number}, в приложении — № {att.number}.",
                                refs,
                                "Сверить номер документа в отчёте с приложенным документом.",
                            )
                            continue
            # 4b. Явная страница при подтверждённой сквозной нумерации указывает на документ ДРУГОГО вида.
            if page_offset == 0 and not all_on_page_same_kind:
                other_on_page = [
                    att for att in numbered_atts if _page_overlaps(ref.pages, att, 0)
                ]
                if len(other_on_page) == 1:
                    other = other_on_page[0]
                    refs = list(dict.fromkeys([ref.ref, other.ref]))
                    if len(refs) >= 2:
                        key = ("archive_link_page", refs[0], refs[1])
                        if key not in seen_conflicts:
                            seen_conflicts.add(key)
                            cited = (
                                str(ref.pages[0])
                                if len(ref.pages) == 1
                                else f"{ref.pages[0]}-{ref.pages[-1]}"
                            )
                            result.conflict(
                                "archive_link_page",
                                f"Неверный номер страницы для «{KIND_LABELS[ref.kind]} № {ref.number}»: "
                                f"на указанном листе {cited} расположен другой документ "
                                f"(«{KIND_LABELS[other.kind]} № {other.number}»).",
                                refs,
                                "Проверить номер листа в финансовом отчёте и состав приложений.",
                            )
                            continue

        # 4c. Без указания страницы: единственный документ данного вида в отчёте и единственный в приложениях
        # с точно совпадающей датой, другим номером и без OCR-страниц.
        if not ocr_pages and (ref.day is not None or ref.short_date is not None):
            all_refs_of_kind = [r for r in report_refs if r.kind == ref.kind]
            all_atts_of_kind = [a for a in attachments if a.kind == ref.kind]
            if len(all_refs_of_kind) == 1 and len(all_atts_of_kind) == 1:
                att = all_atts_of_kind[0]
                if (
                    att.norm_number is not None
                    and att.norm_number != ref.norm_number
                    and _dates_match(ref.day, ref.short_date, att.day) is True
                ):
                    refs = list(dict.fromkeys([ref.ref, att.ref]))
                    if len(refs) >= 2:
                        key = ("archive_link_number", refs[0], refs[1])
                        if key not in seen_conflicts:
                            seen_conflicts.add(key)
                            result.conflict(
                                "archive_link_number",
                                f"Расхождение номера документа «{KIND_LABELS[ref.kind]}» от {att.day:%d.%m.%Y}: "
                                f"в отчёте указан № {ref.number}, в приложении — № {att.number}.",
                                refs,
                                "Сверить номер документа в отчёте с приложенным документом.",
                            )


def _check_accounting_note_requests(result, attachments, by_page, seen_conflicts):
    """Сверяет два разных номера заявки к одному договору внутри одной бухгалтерской справки."""
    checked_pages: set[int] = set()
    for att in attachments:
        if att.kind != "accounting_note" or att.page in checked_pages:
            continue
        checked_pages.add(att.page)
        note_rows = [
            row
            for p in range(att.page, att.end_page + 1)
            if p in by_page
            for row in by_page[p]
        ]
        text, spans = _build_page_text(note_rows)
        if not text or ACC_NOTE_MULTI_CUE.search(text):
            continue
        by_contract: dict[str, list[tuple[str, str, str, str, int]]] = defaultdict(list)
        for m in ACC_NOTE_REQ_RE.finditer(text):
            raw_req = m.group("req").strip()
            raw_contract = m.group("contract").strip()
            if not any(ch.isdigit() for ch in raw_req) or not any(ch.isdigit() for ch in raw_contract):
                continue
            line_idx, ref_id = _ref_for_offset(spans, m.start())
            by_contract[_norm_number(raw_contract)].append(
                (_norm_number(raw_req), raw_req, raw_contract, ref_id, line_idx)
            )
        for norm_contract, items in by_contract.items():
            distinct: dict[str, tuple[str, str, str, int]] = {}
            for norm_req, raw_req, raw_contract, ref_id, line_idx in items:
                distinct.setdefault(norm_req, (raw_req, raw_contract, ref_id, line_idx))
            if len(distinct) == 1:
                refs = list(dict.fromkeys(r for _, _, _, r, _ in items))
                if len(refs) >= 2:
                    raw_req = items[0][1]
                    raw_contract = items[0][2]
                    result.compare(
                        "accounting_note_request",
                        "covered",
                        f"Номер заявки «{raw_req}» к договору «{raw_contract}» согласован в бухгалтерской справке.",
                        refs,
                    )
                continue
            if len(distinct) != 2:
                continue
            (raw_a, contract_a, ref_a, idx_a), (raw_b, _, ref_b, idx_b) = distinct.values()
            if ref_a == ref_b:
                continue
            # Если строки выглядят как разные нумерованные пункты работ — воздерживаемся.
            num_a = re.match(r"^(\d+)\.\s+", note_rows[idx_a].text)
            num_b = re.match(r"^(\d+)\.\s+", note_rows[idx_b].text)
            if num_a and num_b and num_a.group(1) != num_b.group(1):
                continue
            refs = [ref_a, ref_b]
            key = ("accounting_note_request", ref_a, ref_b)
            if key not in seen_conflicts:
                seen_conflicts.add(key)
                result.conflict(
                    "accounting_note_request",
                    f"В бухгалтерской справке на стр. {att.page} указаны разные номера заявки "
                    f"(№ {raw_a} и № {raw_b}) к одному договору «{contract_a}».",
                    refs,
                    "Проверить номер заявки в заголовке и тексте бухгалтерской справки по оригиналу.",
                )


def _extract_ocr_timesheets(fin_doc, report_pages: set[int]) -> list[OcrTimesheet]:
    """Извлекает заголовки табелей из OCR-фрагментов сканов (part.ocr == True)."""
    found: list[OcrTimesheet] = []
    for part in fin_doc.fragments:
        if not part.ocr or part.page is None or part.page in report_pages:
            continue
        lines_norm = [
            normalize(raw.replace("\u200b", "").replace("\xad", ""))
            for raw in part.text.splitlines()
        ]
        text = "\n".join(line for line in lines_norm if line)
        if not text:
            continue
        for m in OCR_TS_HDR_RE.finditer(text):
            line_start = text.rfind("\n", 0, m.start()) + 1
            if CROSS_REF_PREFIX.search(text[line_start : m.start()]):
                continue
            raw_num = (m.group("num") or m.group("alnum") or "").strip()
            if not any(ch.isdigit() for ch in raw_num):
                continue
            norm_num = _norm_number(raw_num)
            if norm_num in {"т-12", "т-13"}:
                continue
            if re.fullmatch(r"\d{1,2}-\d{1,2}-\d{2,4}|\d{4}-\d{1,2}-\d{1,2}", norm_num):
                continue
            day, _ = _parse_any_date(m.group("date"))
            found.append(
                OcrTimesheet(
                    number=raw_num,
                    norm_number=norm_num,
                    page=part.page,
                    ref=part.id,
                    day=day,
                )
            )
    return found


def _check_ocr_timesheet_links(
    result,
    report_refs: list[DocRef],
    attachments: list[Attachment],
    ocr_timesheets: list[OcrTimesheet],
    report_end_page: int,
    page_offset: int | None,
    seen_conflicts: set[tuple[str, str, str]],
):
    """При явном несовпадении номера табеля с OCR-заголовком выдаёт адресную ручную рекомендацию."""
    if not ocr_timesheets:
        return
    native_ts = [a for a in attachments if a.kind == "timesheet" and a.norm_number is not None]
    unmatched_ts_refs = [
        ref
        for ref in report_refs
        if ref.kind == "timesheet"
        and not any(
            a.norm_number == ref.norm_number and _dates_match(ref.day, ref.short_date, a.day) is not False
            for a in native_ts
        )
    ]
    if not unmatched_ts_refs:
        return
    unmatched_ocr = [
        o for o in ocr_timesheets if not any(_ocr_similar(r.number, o.number) for r in unmatched_ts_refs)
    ]
    if not unmatched_ocr:
        return

    for ref in unmatched_ts_refs:
        if any(_ocr_similar(ref.number, o.number) for o in ocr_timesheets):
            continue
        target: OcrTimesheet | None = None
        if ref.pages:
            eff_offset = page_offset or 0
            cands = [o for o in unmatched_ocr if any(o.page == p + eff_offset for p in ref.pages)]
            if not cands and page_offset is None and report_end_page > 0:
                cands = [o for o in unmatched_ocr if any(o.page == p + report_end_page for p in ref.pages)]
            if len(cands) == 1:
                target = cands[0]
        elif len(unmatched_ts_refs) == 1 and len(unmatched_ocr) == 1:
            target = unmatched_ocr[0]
        if target is None or ref.ref == target.ref:
            continue
        key = ("timesheet_ocr_number", ref.ref, target.ref)
        if key not in seen_conflicts:
            seen_conflicts.add(key)
            result.manual(
                "timesheet_ocr_number",
                "Номер табеля по OCR-заголовку",
                Field(refs=(ref.ref,)),
                Field(refs=(target.ref,)),
                reason=(
                    f"в отчёте указан номер табеля «{ref.number}», "
                    f"а в OCR-заголовке на стр. {target.page} распознан «{target.number}»"
                ),
                recommendation=(
                    f"Сверить номер табеля «{ref.number}» из финансового отчёта "
                    f"с оригиналом скана «{target.number}» на стр. {target.page}."
                ),
            )


def check_links(result, docs, rows, periods):
    """Сверяет ссылки финансового отчёта на первичку, номера страниц и период табелей/зарплатных платежей."""
    fin_doc = docs.get("financial")
    fin_rows = rows.get("financial")
    if not fin_doc or not fin_rows:
        return

    report_pages, attachment_pages, by_page = _split_pages(fin_rows)
    if not report_pages:
        return

    ocr_pages = (
        {p.page for p in fin_doc.fragments if p.ocr and p.page is not None}
        | set(fin_doc.unverified_raster_pages)
        | set(fin_doc.scans)
    )
    ocr_timesheets = _extract_ocr_timesheets(fin_doc, report_pages)
    if not attachment_pages and not ocr_timesheets:
        return

    report_refs: list[DocRef] = []
    for page in sorted(report_pages):
        report_refs.extend(_extract_report_refs(page, by_page[page]))

    raw_attachments: list[Attachment] = []
    mixed_acc_notes: list[Attachment] = []
    for page in attachment_pages:
        if page in ocr_pages:
            # На смешанной странице (например, скан печати в текстовой бух. справке)
            # проверяем только внутренние заявки по native-строкам этой одной страницы.
            if by_page[page]:
                mixed_acc_notes.extend(
                    att for att in _extract_attachments(page, by_page[page]) if att.kind == "accounting_note"
                )
            continue
        raw_attachments.extend(_extract_attachments(page, by_page[page]))

    attachments = _assign_page_spans(raw_attachments, attachment_pages, ocr_pages)
    seen_conflicts: set[tuple[str, str, str]] = set()

    # 1. Приоритет: период табелей и назначение зарплатных платежей против периода отчёта.
    fin_period = periods.get("financial") if periods else None
    if fin_period and isinstance(fin_period.value, tuple) and len(fin_period.value) == 2:
        start, end = fin_period.value
        if isinstance(start, date) and isinstance(end, date) and start <= end:
            report_months = _period_months(start, end)
            _check_timesheet_periods(
                result, fin_period, report_months, attachments, by_page, seen_conflicts
            )
            _check_salary_payments(
                result, fin_period, report_months, attachments, by_page, seen_conflicts
            )

    # 2. Сверка явно пронумерованных ссылок (№, дата, страница) с приложениями и бух. справок.
    report_end_page = max(report_pages)
    _check_reference_links(
        result, report_refs, attachments, report_end_page, ocr_pages, seen_conflicts
    )
    _check_accounting_note_requests(result, [*attachments, *mixed_acc_notes], by_page, seen_conflicts)

    # 3. Адресная ручная проверка явных расхождений номера табеля с OCR-заголовком скана.
    numbered_atts = [att for att in attachments if att.norm_number is not None]
    exact_pairs = []
    for ref in report_refs:
        cands = [
            att
            for att in numbered_atts
            if att.kind == ref.kind
            and att.norm_number == ref.norm_number
            and _dates_match(ref.day, ref.short_date, att.day) is not False
        ]
        if len(cands) == 1:
            exact_pairs.append((ref, cands[0]))
    page_offset = _detect_page_offset(exact_pairs, report_end_page)
    _check_ocr_timesheet_links(
        result, report_refs, attachments, ocr_timesheets, report_end_page, page_offset, seen_conflicts
    )
