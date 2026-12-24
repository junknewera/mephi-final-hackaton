"""Безопасный локальный анализ дат и периодов на иллюстрациях содержательного отчёта."""

from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
import re

from auditor.rules_core import Field, normalize, refs_for

_RU_MONTHS = {
    "января": 1,
    "январь": 1,
    "январе": 1,
    "янв": 1,
    "февраля": 2,
    "февраль": 2,
    "феврале": 2,
    "фев": 2,
    "февр": 2,
    "марта": 3,
    "март": 3,
    "марте": 3,
    "мар": 3,
    "апреля": 4,
    "апрель": 4,
    "апреле": 4,
    "апр": 4,
    "мая": 5,
    "май": 5,
    "мае": 5,
    "июня": 6,
    "июнь": 6,
    "июне": 6,
    "июн": 6,
    "июля": 7,
    "июль": 7,
    "июле": 7,
    "июл": 7,
    "августа": 8,
    "август": 8,
    "августе": 8,
    "авг": 8,
    "сентября": 9,
    "сентябрь": 9,
    "сентябре": 9,
    "сен": 9,
    "сент": 9,
    "октября": 10,
    "октябрь": 10,
    "октябре": 10,
    "окт": 10,
    "ноября": 11,
    "ноябрь": 11,
    "ноябре": 11,
    "ноя": 11,
    "нояб": 11,
    "декабря": 12,
    "декабрь": 12,
    "декабре": 12,
    "дек": 12,
}
_EN_MONTHS = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}
_RU_MONTH_RE = "|".join(sorted(_RU_MONTHS, key=len, reverse=True))
_EN_MONTH_RE = "|".join(sorted(_EN_MONTHS, key=len, reverse=True))

_DATE_TOKEN = (
    rf"(?:"
    rf"(?P<iso>20\d{{2}}[-./]\d{{1,2}}[-./]\d{{1,2}})"
    rf"|(?P<dmy>\d{{1,2}}[./-]\d{{1,2}}[./-]20\d{{2}})"
    rf"|(?P<ru_text>\d{{1,2}}\s+(?:{_RU_MONTH_RE})\.?\s+20\d{{2}}(?:\s*г(?:ода|\.)?)?)"
    rf"|(?P<en_dmy>\d{{1,2}}\s+(?:{_EN_MONTH_RE})\.?\s+20\d{{2}})"
    rf"|(?P<en_mdy>(?:{_EN_MONTH_RE})\.?\s+\d{{1,2}},?\s+20\d{{2}})"
    rf")"
)
_DATE_RE = re.compile(
    rf"(?<![\w./-]){_DATE_TOKEN}(?![\w/-]|\.\d)",
    re.IGNORECASE,
)
_SHORT_DATE_RE = re.compile(
    r"(?<![\w./-])(\d{2})\.(\d{2})\.(\d{2})(?![\w./-])"
)
_SAME_MONTH_RANGE_RE = re.compile(
    rf"(?<![\w./-])(?:с\s+)?(\d{{1,2}})\s*(?:-|по|до)\s*(\d{{1,2}})\s+"
    rf"({_RU_MONTH_RE})\.?\s+(20\d{{2}})(?:\s*г(?:ода|\.)?)?(?![\w/-]|\.\d)",
    re.IGNORECASE,
)
_RU_MONTH_PERIOD_RE = re.compile(
    rf"\b(?:за|период\s*:?|отчет\s+за|статистика\s+за|аналитика\s+за|данные\s+за|в)\s+"
    rf"({_RU_MONTH_RE})\.?\s+(20\d{{2}})(?:\s*г(?:ода|\.)?)?\b",
    re.IGNORECASE,
)
_EN_MONTH_PERIOD_RE = re.compile(
    rf"\b(?:period\s*:?|for|report\s+for|stats\s+for|analytics\s+for)\s+"
    rf"({_EN_MONTH_RE})\.?\s+(20\d{{2}})\b",
    re.IGNORECASE,
)
_RANGE_SEP_RE = re.compile(r"^\s*(?:-|по|до|to)\s*$", re.IGNORECASE)
_TIME_AFTER_RE = re.compile(r"^\s*[,@]?\s*\d{1,2}:\d{2}(?::\d{2})?\b")
_TIME_BEFORE_RE = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\s*[,@]?\s*$")

_PHOTO_LABEL_RE = re.compile(
    r"\b(?:дата\s+(?:фото(?:графии)?|съемки|фотосъемки|снимка)"
    r"|снимок\s+от|фото\s+от|снято|сфотографировано|photo\s+date|taken\s+on)\b",
    re.IGNORECASE,
)
_LOGO_OR_COPYRIGHT_RE = re.compile(
    r"(?:©|\(c\)|[™®]|\bcopyright\b|\bвсе права защищены\b|\ball rights reserved\b"
    r"|\bsince\b|\best\.?\s+\d{4}\b|\bоснован[ао]?\b|\bна рынке с\b)",
    re.IGNORECASE,
)
_SERVICE_LINE_RE = re.compile(
    r"(?:https?://|\bwww\.|\bpage\s+\d+\s+of\s+\d+\b|\bстр\.?\s*\d+\s*(?:из|/)\s*\d+\b"
    r"|\b(?:printed|exported|generated|downloaded|saved|last\s+updated)\b"
    r"|\b(?:напечатан[оа]?|распечатан[оа]?|выгружен[оа]?|сформирован[оа]?"
    r"|экспортирован[оа]?|скачан[оа]?|сохранен[оа]?|обновлен[оа]?"
    r"|дата\s+(?:формирования|выгрузки|печати|экспорта|составления|отчета)"
    r"|отчет\s+сформирован)\b)",
    re.IGNORECASE,
)
_DOCUMENT_CONTEXT_RE = re.compile(
    r"\b(?:договор\w*|контракт\w*|соглашени\w*|акт\w*|счет\w*|упд|приложени\w*"
    r"|протокол\w*|приказ\w*|постановлени\w*|решени\w*|закон\w*|фз|гост|снип"
    r"|лицензи\w*|свидетельств\w*|сертификат\w*|утвержден\w*|согласован\w*"
    r"|редакци\w*|действует\s+до|действителен\s+до|срок\s+(?:действия|годности)"
    r"|дата\s+(?:регистрации|создания|основания|рождения|выдачи)"
    r"|выдан\w*|зарегистрирован\w*|инн|огрн|кпп|бик)\b",
    re.IGNORECASE,
)
_NUMBER_PREFIX_RE = re.compile(
    r"(?:№|#|(?:\bno|\bid|\bарт|\bартикул|\bкод|\bп|\bпп|\bст|\bver|\bверси\w*|\bbuild|\bтел|\bphone|\bv)\.?)\s*$",
    re.IGNORECASE,
)
_FILENAME_SUFFIX_RE = re.compile(r"^\.[a-z0-9]{2,5}\b", re.IGNORECASE)
_CONTRACT_DATE_RE = re.compile(
    r"\bдоговор\w*[^.\n]{0,80}\bот\s+(\d{1,2}\.\d{1,2}\.20\d{2}|20\d{2}-\d{2}-\d{2})",
    re.IGNORECASE,
)
_IMG_ID_RE = re.compile(r"^[^:]+:(\d+):img(\d+):")
_MAX_PERIOD_SPAN_DAYS = 400
_MAX_TASKBAR_GRACE_DAYS = 45
_MAX_REPORTED_VALUES = 3
_DATE_ONLY_LINE_RE = re.compile(
    r"^\s*\d{2}\.\d{2}\.20\d{2}(?:[\s,;]+\d{2}\.\d{2}\.20\d{2})*\s*$"
)
_TIME_ONLY_LINE_RE = re.compile(
    r"^\s*\d{1,2}[.:]\d{2}(?:[\s,;]+\d{1,2}[.:]\d{2})*\s*$"
)
_CAPTION_START_RE = re.compile(
    r"^(?:рис\.?|рисунок|фото(?:графия)?)\s*(?:№\s*)?\d+\b",
    re.IGNORECASE,
)
_DURING_EVENT_RE = re.compile(
    r"\b(?:во\s+время(?:\s+(?:работы|проведения))?\s+выставк\w*"
    r"|в\s+(?:дни|период|ходе)\s+(?:работы|проведения)\s+выставк\w*)\b",
    re.IGNORECASE,
)
_NON_EVENT_STAGE_RE = re.compile(
    r"\b(?:монтаж\w*|демонтаж\w*|застройк\w*|сборк\w*|разборк\w*|подготовк\w*"
    r"|до\s+(?:начала|открытия|проведения|выставк\w*)"
    r"|после\s+(?:окончания|завершения|закрытия|проведения|выставк\w*)"
    r"|накануне|вне\s+(?:дней|выставк\w*))\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class _Observation:
    kind: str  # "period" | "photo_label" | "timestamp" | "date"
    start: date
    end: date
    ref: str
    line_index: int
    total_lines: int
    has_clock: bool = False


def _is_period_field(field) -> bool:
    return (
        bool(field)
        and isinstance(field.value, tuple)
        and len(field.value) == 2
        and all(isinstance(item, date) for item in field.value)
        and field.value[0] <= field.value[1]
    )


def _reporting_period(periods):
    if not periods:
        return None
    report_period = periods.get("report")
    if _is_period_field(report_period):
        return report_period
    valid = [field for field in periods.values() if _is_period_field(field)]
    if not valid:
        return None
    if len({field.value for field in valid}) != 1:
        return None
    return Field(valid[0].value, tuple(refs_for(*valid)))


def _known_service_dates(rows) -> set[date]:
    found: set[date] = set()
    for role in ("contract", "report", "financial"):
        for line in (rows or {}).get(role, ()):
            for match in _CONTRACT_DATE_RE.finditer(line.text):
                parsed = _parse_numeric_date(match[1], has_cyrillic=True)
                if parsed is not None:
                    found.add(parsed)
    return found


def _safe_date(year: int, month: int, day: int) -> date | None:
    if not (2000 <= year <= 2099 and 1 <= month <= 12 and 1 <= day <= 31):
        return None
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _parse_numeric_date(token: str, *, has_cyrillic: bool) -> date | None:
    parts = re.split(r"[-./]", token)
    if len(parts) != 3:
        return None
    a, b, c = map(int, parts)
    if a >= 2000:
        return _safe_date(a, b, c)
    if c >= 2000:
        if "/" in token:
            if a > 12 and b <= 12:
                return _safe_date(c, b, a)
            if a <= 12 and b > 12:
                return _safe_date(c, a, b)
            if a == b <= 12 or has_cyrillic:
                return _safe_date(c, b, a)
            return None
        return _safe_date(c, b, a)
    return None


def _parse_date_match(match: re.Match, *, has_cyrillic: bool) -> date | None:
    if raw := match.group("iso") or match.group("dmy"):
        return _parse_numeric_date(raw, has_cyrillic=has_cyrillic)
    if raw := match.group("ru_text"):
        parts = re.match(
            rf"(\d{{1,2}})\s+({_RU_MONTH_RE})\.?\s+(20\d{{2}})", raw, re.IGNORECASE
        )
        if parts:
            return _safe_date(
                int(parts[3]), _RU_MONTHS[parts[2].casefold()], int(parts[1])
            )
    if raw := match.group("en_dmy"):
        parts = re.match(
            rf"(\d{{1,2}})\s+({_EN_MONTH_RE})\.?\s+(20\d{{2}})", raw, re.IGNORECASE
        )
        if parts:
            return _safe_date(
                int(parts[3]), _EN_MONTHS[parts[2].casefold()], int(parts[1])
            )
    if raw := match.group("en_mdy"):
        parts = re.match(
            rf"({_EN_MONTH_RE})\.?\s+(\d{{1,2}}),?\s+(20\d{{2}})", raw, re.IGNORECASE
        )
        if parts:
            return _safe_date(
                int(parts[3]), _EN_MONTHS[parts[1].casefold()], int(parts[2])
            )
    return None


def _month_bounds(year: int, month: int) -> tuple[date, date]:
    return date(year, month, 1), date(year, month, monthrange(year, month)[1])


def _clean_ocr_line(raw: str) -> str:
    text = normalize(raw.replace("\u200b", "").replace("\xad", ""))
    return re.sub(r"«\s*(\d{1,2})\s*»", r"\1", text)


def _is_excluded_span(line: str, start: int, end: int) -> bool:
    before = line[max(0, start - 60) : start]
    near_before = line[max(0, start - 20) : start]
    after = line[end : end + 16]
    if _NUMBER_PREFIX_RE.search(near_before):
        return True
    if _FILENAME_SUFFIX_RE.match(after):
        return True
    if start > 0 and line[start - 1] in "_/" and end < len(line) and line[end] in "_/.":
        return True
    if _DOCUMENT_CONTEXT_RE.search(before) and not _PHOTO_LABEL_RE.search(before):
        return True
    return False


def _extract_line_observations(
    line: str, ref: str, line_index: int, total_lines: int
) -> list[_Observation]:
    if not line or _LOGO_OR_COPYRIGHT_RE.search(line) or _SERVICE_LINE_RE.search(line):
        return []
    has_cyrillic = any("а" <= ch <= "я" for ch in line)
    observations: list[_Observation] = []
    consumed: list[tuple[int, int]] = []

    def overlaps(start: int, end: int) -> bool:
        return any(not (end <= s or start >= e) for s, e in consumed)

    # 1. Короткие диапазоны внутри одного месяца: «с 1 по 28 февраля 2026».
    for match in _SAME_MONTH_RANGE_RE.finditer(line):
        if _is_excluded_span(line, match.start(), match.end()):
            continue
        year = int(match[4])
        month = _RU_MONTHS[match[3].casefold()]
        first = _safe_date(year, month, int(match[1]))
        second = _safe_date(year, month, int(match[2]))
        if first and second and first <= second:
            observations.append(
                _Observation("period", first, second, ref, line_index, total_lines)
            )
            consumed.append((match.start(), match.end()))

    # 2. Полные даты и диапазоны полных дат.
    matches = [
        (m, parsed)
        for m in _DATE_RE.finditer(line)
        if not overlaps(m.start(), m.end())
        and (parsed := _parse_date_match(m, has_cyrillic=has_cyrillic)) is not None
    ]
    idx = 0
    while idx < len(matches):
        m1, d1 = matches[idx]
        if idx + 1 < len(matches):
            m2, d2 = matches[idx + 1]
            between = line[m1.end() : m2.start()]
            if (
                _RANGE_SEP_RE.match(between)
                and d1 <= d2
                and (d2 - d1).days <= _MAX_PERIOD_SPAN_DAYS
                and not _is_excluded_span(line, m1.start(), m2.end())
            ):
                observations.append(
                    _Observation("period", d1, d2, ref, line_index, total_lines)
                )
                consumed.append((m1.start(), m2.end()))
                idx += 2
                continue
        if not _is_excluded_span(line, m1.start(), m1.end()):
            before = line[max(0, m1.start() - 40) : m1.start()]
            after = line[m1.end() : m1.end() + 20]
            has_clock = bool(_TIME_AFTER_RE.match(after) or _TIME_BEFORE_RE.search(before))
            if _PHOTO_LABEL_RE.search(before):
                kind = "photo_label"
            elif has_clock:
                kind = "timestamp"
            else:
                kind = "date"
            observations.append(
                _Observation(kind, d1, d1, ref, line_index, total_lines, has_clock)
            )
            consumed.append((m1.start(), m1.end()))
        idx += 1

    # 3. Короткие даты DD.MM.YY только рядом со временем или явной подписью фото.
    for match in _SHORT_DATE_RE.finditer(line):
        if overlaps(match.start(), match.end()) or _is_excluded_span(
            line, match.start(), match.end()
        ):
            continue
        before = line[max(0, match.start() - 40) : match.start()]
        after = line[match.end() : match.end() + 20]
        has_clock = bool(_TIME_AFTER_RE.match(after) or _TIME_BEFORE_RE.search(before))
        has_photo = bool(_PHOTO_LABEL_RE.search(before))
        if not (has_clock or has_photo):
            continue
        parsed = _safe_date(2000 + int(match[3]), int(match[2]), int(match[1]))
        if parsed is not None:
            kind = "photo_label" if has_photo else "timestamp"
            observations.append(
                _Observation(kind, parsed, parsed, ref, line_index, total_lines, has_clock)
            )
            consumed.append((match.start(), match.end()))

    # 4. Периоды вида «за февраль 2026» / «период: февраль 2026».
    for pattern, months in (
        (_RU_MONTH_PERIOD_RE, _RU_MONTHS),
        (_EN_MONTH_PERIOD_RE, _EN_MONTHS),
    ):
        for match in pattern.finditer(line):
            if overlaps(match.start(), match.end()) or _is_excluded_span(
                line, match.start(), match.end()
            ):
                continue
            start, end = _month_bounds(int(match[2]), months[match[1].casefold()])
            observations.append(
                _Observation("period", start, end, ref, line_index, total_lines)
            )
            consumed.append((match.start(), match.end()))

    return observations


def _illustration_group(part) -> tuple[int | None, str, str]:
    match = _IMG_ID_RE.match(part.id)
    if match:
        page = part.page if part.page is not None else int(match[1])
        img_num = match[2]
        return page, f"img{img_num}", f"стр. {page}, иллюстрация {img_num}"
    page = part.page
    place = f"стр. {page}" if page is not None else part.location
    return page, "page", place


def _format_day(day: date) -> str:
    return day.strftime("%d.%m.%Y")


def _format_span(start: date, end: date) -> str:
    if start == end:
        return _format_day(start)
    return f"{_format_day(start)}–{_format_day(end)}"


def _parse_date_only_line(text: str) -> list[date] | None:
    if not _DATE_ONLY_LINE_RE.fullmatch(text):
        return None
    dates: list[date] = []
    for token in re.findall(r"\d{2}\.\d{2}\.20\d{2}", text):
        day, month, year = map(int, token.split("."))
        parsed = _safe_date(year, month, day)
        if parsed is None:
            return None
        dates.append(parsed)
    return dates or None


def _is_time_only_line(text: str) -> bool:
    if not _TIME_ONLY_LINE_RE.fullmatch(text):
        return False
    for token in re.findall(r"\d{1,2}[.:]\d{2}", text):
        hour, minute = map(int, re.split(r"[.:]", token))
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            return False
    return True


def check_event_caption_dates(result, docs, rows):
    """Сверяет нативные даты перед подписями иллюстраций с явными днями выставки."""
    contract_rows = (rows or {}).get("contract") or []
    report_rows = (rows or {}).get("report") or []
    if not contract_rows or not report_rows:
        return
    from auditor.archive import event_dates

    contract_events = event_dates(contract_rows)
    if (
        not contract_events
        or not isinstance(contract_events.value, frozenset)
        or not contract_events.value
    ):
        return
    report_events = event_dates(report_rows)
    if report_events.issue or (
        report_events and report_events.value != contract_events.value
    ):
        return

    allowed = contract_events.value
    by_page = defaultdict(list)
    for row in report_rows:
        if row.page is not None and not row.formula:
            by_page[row.page].append(row)

    allowed_text = ", ".join(_format_day(day) for day in sorted(allowed))
    for page, page_rows in by_page.items():
        used_date_indices: set[int] = set()
        for idx, row in enumerate(page_rows):
            if not _CAPTION_START_RE.match(row.text):
                continue
            caption_text = row.text
            caption_refs = [row.ref]
            if (
                idx + 1 < len(page_rows)
                and not caption_text.endswith((".", "!", "?"))
                and not _CAPTION_START_RE.match(page_rows[idx + 1].text)
                and _parse_date_only_line(page_rows[idx + 1].text) is None
                and not _is_time_only_line(page_rows[idx + 1].text)
            ):
                caption_text = f"{caption_text} {page_rows[idx + 1].text}"
                caption_refs.append(page_rows[idx + 1].ref)
            if not _DURING_EVENT_RE.search(caption_text) or _NON_EVENT_STAGE_RE.search(
                caption_text
            ):
                continue

            date_idx = None
            found_dates = None
            if idx - 1 >= 0 and (idx - 1) not in used_date_indices:
                found_dates = _parse_date_only_line(page_rows[idx - 1].text)
                if found_dates is not None:
                    date_idx = idx - 1
            if (
                date_idx is None
                and idx - 2 >= 0
                and (idx - 2) not in used_date_indices
                and _is_time_only_line(page_rows[idx - 1].text)
            ):
                found_dates = _parse_date_only_line(page_rows[idx - 2].text)
                if found_dates is not None:
                    date_idx = idx - 2
            if date_idx is None or not found_dates:
                continue

            used_date_indices.add(date_idx)
            outside = list(dict.fromkeys(day for day in found_dates if day not in allowed))
            if not outside:
                continue
            outside_text = ", ".join(_format_day(day) for day in outside)
            preview = caption_text[:100].rstrip(" .")
            refs = list(
                dict.fromkeys(
                    [*contract_events.refs, page_rows[date_idx].ref, *caption_refs]
                )
            )
            result.conflict(
                "image_event_date",
                (
                    f"Даты в текстовом слое перед подписью иллюстрации "
                    f"(стр. {page}: «{preview}») выходят за дни проведения выставки "
                    f"по договору: указаны {outside_text} при установленных днях "
                    f"выставки {allowed_text}."
                ),
                refs,
                (
                    "Сверить даты в подписях и текстовом слое отчёта с графиком "
                    "проведения выставки по договору и уточнить, к какому этапу работ "
                    "относятся иллюстрации."
                ),
            )


def check_images(result, docs, rows, periods):
    """Выявляет вероятные выходы дат и периодов на иллюстрациях отчёта за отчётный период."""
    report = (docs or {}).get("report")
    if not report or not report.fragments:
        return
    check_event_caption_dates(result, docs, rows)
    period_field = _reporting_period(periods)
    if not period_field:
        return
    rep_start, rep_end = period_field.value
    service_dates = _known_service_dates(rows)

    groups = defaultdict(list)
    places = {}
    for part in report.fragments:
        if not part.ocr:
            continue
        page, key, place = _illustration_group(part)
        groups[(page, key)].append(part)
        places[(page, key)] = place

    for (page, key), parts in groups.items():
        lines = [
            (_clean_ocr_line(raw), part.id)
            for part in parts
            for raw in part.text.splitlines()
        ]
        lines = [(text, ref) for text, ref in lines if text]
        if not lines:
            continue
        total_lines = len(lines)
        observations: list[_Observation] = []
        for idx, (text, ref) in enumerate(lines):
            observations.extend(_extract_line_observations(text, ref, idx, total_lines))
        if not observations:
            continue

        has_in_period_range = any(
            obs.kind == "period" and rep_start <= obs.start and obs.end <= rep_end
            for obs in observations
        )
        has_any_in_period = any(
            rep_start <= obs.start and obs.end <= rep_end for obs in observations
        )

        outside: dict[tuple[date, date], tuple[str, list[str]]] = {}
        for obs in observations:
            if rep_start <= obs.start and obs.end <= rep_end:
                continue
            # Известная дата договора в верхней шапке иллюстрации — служебная.
            if (
                obs.kind != "photo_label"
                and obs.start == obs.end
                and obs.start in service_dates
                and obs.line_index < 2
            ):
                continue
            # Если на скриншоте показан корректный отчётный период, одиночная
            # дата после него обычно относится к моменту снятия скриншота.
            if (
                has_in_period_range
                and obs.kind in {"date", "timestamp"}
                and obs.start > rep_end
            ):
                continue
            # Системные часы на верхней/нижней кромке многострочного скриншота.
            if (
                has_any_in_period
                and obs.kind == "timestamp"
                and total_lines >= 4
                and obs.line_index in {0, total_lines - 1}
                and rep_end < obs.start <= rep_end + timedelta(days=_MAX_TASKBAR_GRACE_DAYS)
            ):
                continue
            span_key = (obs.start, obs.end)
            if span_key not in outside:
                outside[span_key] = (obs.kind, [obs.ref])
            elif obs.ref not in outside[span_key][1]:
                outside[span_key][1].append(obs.ref)

        if not outside:
            continue

        place = places[(page, key)]
        ordered = list(outside.items())[:_MAX_REPORTED_VALUES]
        img_refs = tuple(
            dict.fromkeys(ref for _, (_, refs) in ordered for ref in refs)
        )
        formatted = ", ".join(_format_span(s, e) for (s, e), _ in ordered)
        rep_text = _format_span(rep_start, rep_end)
        if len(ordered) == 1:
            (s, e), _ = ordered[0]
            noun = "период" if s != e else "дата"
            verb = "выходящий" if s != e else "выходящая"
            reason = (
                f"на иллюстрации ({place}) по OCR читается {noun} {formatted}, "
                f"{verb} за отчётный период {rep_text}"
            )
        else:
            reason = (
                f"на иллюстрации ({place}) по OCR читаются даты/периоды {formatted}, "
                f"выходящие за отчётный период {rep_text}"
            )
        result.manual(
            "image_date",
            f"Дата на иллюстрации ({place})",
            period_field,
            Field(formatted, img_refs),
            reason=reason,
            recommendation=(
                "Проверить дату снимка или отображаемый период на оригинале иллюстрации "
                "в отчёте и подтвердить её отношение к работам за отчётный период."
            ),
        )
