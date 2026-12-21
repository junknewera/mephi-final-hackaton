"""Сверка явно названных реквизитов одного задания в прозаических документах."""

import re
from bisect import bisect_right
from dataclasses import dataclass
from datetime import date
from itertools import groupby

from auditor.documents import Document
from auditor.rules_core import Field, normalize, refs_for
from auditor.rules_fields import DATE, MONTHS, fallback, parse_date

TASK = (
    r"(?:задач(?:а|е|и|у|ей)|(?:(?:техническ(?:ое|ого|ому|им|ом)|тех\.) )?"
    r"(?:тех)?задани(?:е|я|ю|ем|и)|тз)"
)
TASK_LIST = r"(?:задач(?:и|ам|ах|ами)?|(?:тех)?задани(?:я|й|ям|ях|ями))"
NUMBER_MARK = r"(?:№|#|n(?:o\.?)?)"
ID = r"[а-яa-z0-9]+(?:[-./][а-яa-z0-9]+|(?:- +| +- *)[а-яa-z]*[0-9][а-яa-z0-9]*)*"
NUMBER = re.compile(
    rf"\b(?:(?:(?:под )?номер(?:ом)?|№) +{TASK} *(?:[:=] *)?(?:{NUMBER_MARK} *)?"
    rf"|{TASK} *(?:{NUMBER_MARK} *|(?:(?:оформлен[ао]?|зарегистрирован[ао]?|учтен[ао]?) )?"
    rf"(?:под|с) номером +|номер *[:=]? *|: *))"
    rf"[«\"']?(?P<value>{ID})(?![\w/])"
)
BARE_NUMBER = re.compile(rf"\b{TASK} +(?P<value>{ID})(?=[»\"']?\s*(?:$|[.,;:!?)]))")
NUMBER_LIST = re.compile(rf"\b{TASK_LIST} *(?:{NUMBER_MARK} *|(?=\d))(?P<value>{ID})")
NUMBER_SERIES = re.compile(
    rf"^[»\"']?\s*(?:[,;]|\b(?:и|или|либо|по|до)\b|[-/])\s*"
    rf"(?:{NUMBER_MARK}\s*)?(?=[а-яa-z0-9./-]*\d)[а-яa-z0-9./-]+"
)
NUMERIC_RANGE = re.compile(r"[0-9]+-[0-9]+")

ORDINAL_DAYS = (
    "первого",
    "второго",
    "третьего",
    "четвертого",
    "пятого",
    "шестого",
    "седьмого",
    "восьмого",
    "девятого",
    "десятого",
    "одиннадцатого",
    "двенадцатого",
    "тринадцатого",
    "четырнадцатого",
    "пятнадцатого",
    "шестнадцатого",
    "семнадцатого",
    "восемнадцатого",
    "девятнадцатого",
)
WORD_DAYS = dict(zip(ORDINAL_DAYS, range(1, 20)))
WORD_DAYS.update(
    {f"двадцать {word}": number for number, word in enumerate(ORDINAL_DAYS[:9], 21)}
)
WORD_DAYS.update({"двадцатого": 20, "тридцатого": 30, "тридцать первого": 31})
MONTH = "|".join(MONTHS)
DAY_WORDS = "|".join(WORD_DAYS)
YEAR_TENS = (
    ("двадцать", "двадцатого"),
    ("тридцать", "тридцатого"),
    ("сорок", "сорокового"),
    ("пятьдесят", "пятидесятого"),
    ("шестьдесят", "шестидесятого"),
    ("семьдесят", "семидесятого"),
    ("восемьдесят", "восьмидесятого"),
    ("девяносто", "девяностого"),
)
WORD_YEARS = {f"две тысячи {word}": 2000 + n for n, word in enumerate(ORDINAL_DAYS, 1)}
WORD_YEARS["двухтысячного"] = 2000
for base, (cardinal, ordinal) in zip(range(2020, 2100, 10), YEAR_TENS, strict=True):
    WORD_YEARS[f"две тысячи {ordinal}"] = base
    for digit, word in enumerate(ORDINAL_DAYS[:9], 1):
        WORD_YEARS[f"две тысячи {cardinal} {word}"] = base + digit
YEAR_WORDS = "|".join(WORD_YEARS)
NUMERIC_DATE = (
    r"(?:\d{4} *- *\d{1,2} *- *\d{1,2}|\d{1,2} *[./-] *\d{1,2} *[./-] *\d{4})"
)
DATE_VALUE = (
    rf"(?:{NUMERIC_DATE}|(?:\d{{1,2}}|{DAY_WORDS}) (?:{MONTH}) "
    rf"(?:\d{{4}}|{YEAR_WORDS})|{DATE})(?: года| г\.?)?(?!\w)"
)
DATE_SERIES = re.compile(
    rf"^\s*(?:[,;-]|и\b|или\b|либо\b|по\b|до\b)\s*(?:{DATE_VALUE})"
)
DELIVERY = (
    r"(?:сдачи|передачи|представления|предоставления|подачи|выполнения|завершения)"
)
DELIVERABLE = r"(?:результат\w*|материал\w*|работ\w*|задани\w*|задач\w*|отчет\w*|документ\w*|проект\w*)"
QUALIFIER = rf"(?:(?: {DELIVERABLE}){{0,2}})(?: по (?:плану|тз|заданию))?"
CONNECTOR = (
    r"(?: *[:=-] *| +)(?:был[аио]? )?"
    r"(?:составлял[ао]? |составляет |истекает |установлен[ао]? |указан[ао]? )?"
    r"(?:как |на )?"
)
BOUND = r"(?:не позднее |не позже |к |до )?"
VERB = r"(?:сдать|передать|представить|предоставить|завершить|выполнить|подать)"
MODAL = (
    r"(?:необходимо|требовалось|требуется|следовало|следует|надлежало|надлежит|нужно)"
)
PLAN_DEADLINE = re.compile(
    rf"\b(?:"
    rf"(?:крайн(?:ий|его|ему|им|ем) |планов(?:ый|ого|ому|ым|ом) |первоначальн(?:ый|ого|ому|ым|ом) )?"
    rf"срок(?:а|ом|е|у)?(?: {DELIVERY})?{QUALIFIER}(?: в отчете)?{CONNECTOR}{BOUND}"
    rf"|(?:планов\w*|предусмотренн\w*) дат\w* {DELIVERY}{QUALIFIER}{CONNECTOR}{BOUND}"
    rf"|дат[аеыу] {DELIVERY}{QUALIFIER} по (?:плану|тз|заданию){CONNECTOR}{BOUND}"
    rf"|дедлайн{CONNECTOR}{BOUND}"
    rf"|(?:{MODAL} +)?{VERB}\b(?: [а-я-]+){{0,4}}?(?: {MODAL})? +(?:не позднее |не позже |до |к )"
    rf"|(?:{MODAL} {VERB}|{VERB} {MODAL}){QUALIFIER}{CONNECTOR}{BOUND}"
    rf"|(?:долж(?:ен|на|но|ны)|(?:по плану|по тз) (?:был[аои]? )?) *"
    rf"(?:быть )?(?:сдан[аоы]?|передан[аоы]?|завершен[аоы]?|выполнен[аоы]?){QUALIFIER}{CONNECTOR}{BOUND}"
    rf")(?P<value>{DATE_VALUE})"
)
FRONT_DEADLINE = re.compile(
    rf"\b(?:не позднее|не позже|до|к) (?P<value>{DATE_VALUE})"
    rf"(?:,? {DELIVERABLE})? (?:{MODAL} {VERB}|долж(?:ен|на|но|ны) быть "
    rf"(?:сдан[аоы]?|передан[аоы]?|завершен[аоы]?|выполнен[аоы]?))\b"
)
SUBMITTED = r"(?:сдал[аи]?|сдан[аоы]?|передал[аи]?|передан[аоы]?|представил[аи]?|представлен[аоы]?)"
EXECUTED = r"(?:выполнил[аи]?|выполнен[аоы]?|завершил[аи]?|завершен[аоы]?)"
ACTUAL_DATE = re.compile(
    rf"\b(?:(?:фактическ(?:ая|ой|ую) )?дат[аеыу] (?:фактическ(?:ой|ого) )?"
    rf"{DELIVERY}{QUALIFIER}{CONNECTOR}"
    rf"|(?:{SUBMITTED}|{EXECUTED})(?: {DELIVERABLE}){{0,2}}(?:\s*[:=-]\s*| +))"
    rf"(?P<value>{DATE_VALUE})"
)
NON_ACTUAL = re.compile(
    r"\b(?:не(?: был[аио]?)?|будет|будут|должен|должна|должно|должны|быть|планируется|"
    r"плановая|плановой|предусмотренная|предусмотренной|ожидаемая|ожидаемой)\s*$"
)
ACTION = re.compile(
    rf"\b(?:(?P<delivery>сдачи|передачи|представления|предоставления|подачи|"
    rf"сдать|передать|представить|предоставить|подать|{SUBMITTED})"
    rf"|(?P<execution>выполнения|завершения|выполнить|завершить|{EXECUTED}))\b"
)
TARGET = re.compile(
    r"\b(?:(?P<report>отчет(?:а|ы|ов)?)|(?P<result>результат(?:а|ы|ов)?)"
    r"|(?P<work>работ(?:а|ы|у|е)?)|(?P<task>задани(?:е|я|й)|задач[аиу]?)"
    r"|(?P<materials>материал(?:а|ы|ов)?)|(?P<documents>документ(?:а|ы|ов)?)"
    r"|(?P<drawing>чертеж(?:а|и|ей)?)|(?P<act>акт(?:а|ы|ов)?)"
    r"|(?P<project>проект(?:а|ы|ов)?))\b"
)
DENIED_MILESTONE = re.compile(
    rf"\b(?:не (?:был[аио]? )?(?:{SUBMITTED}|{EXECUTED})"
    rf"|(?:{SUBMITTED}|{EXECUTED}) не был[аио]?)\b"
)
CLAUSE_BOUNDARY = re.compile(r"[.!?;] +|, (?:а|но|при этом) +")
DATE_LABEL = re.compile(r"\b(?:срок|дат[аеыу]|дедлайн)\b")
DATE_CONNECTOR = re.compile(
    rf"^(?: *[:=-]| +(?:не позднее|не позже|к|до|по плану|по тз|"
    rf"в отчете|был[аио]?|составлял[ао]?|составляет|истекает|"
    rf"установлен[ао]?|указан[ао]?|как|на|{MODAL})\b)"
)


@dataclass(frozen=True)
class Milestone:
    action: str | None
    target: str | None
    day: date | None = None

    def matches(self, evidence):
        return (
            self.action is not None
            and self.action == evidence.action
            and self.target != "unknown"
            and (self.target is None or self.target == evidence.target)
        )


def page_texts(document):
    """Склеивает переносы в пределах одной страницы с индексом фрагментов."""
    for _, parts in groupby(document.fragments, lambda part: part.page):
        content, starts, refs = [], [], []
        offset = 0
        for part in parts:
            if text := normalize(part.text):
                content.append(text)
                starts.append(offset)
                refs.append(part.id)
                offset += len(text) + 1
        if refs:
            yield " ".join(content), starts, refs


def match_refs(match, starts, refs):
    first = bisect_right(starts, match.start()) - 1
    last = bisect_right(starts, match.end() - 1)
    return refs[first:last]


def number_candidates(documents):
    for document in documents:
        for text, starts, refs in page_texts(document):
            for pattern in (NUMBER, BARE_NUMBER):
                for match in pattern.finditer(text):
                    value = re.sub(r"\s+", "", match["value"])
                    tail = text[match.end() :]
                    has_digits = any(char.isdecimal() for char in value)
                    if pattern is BARE_NUMBER and not has_digits:
                        continue
                    if (
                        not has_digits
                        or NUMERIC_RANGE.fullmatch(value)
                        or pattern is BARE_NUMBER
                        and re.fullmatch(NUMERIC_DATE, value)
                        or NUMBER_SERIES.match(tail)
                        or re.match(rf"^ +(?:{MONTH})\b", tail)
                    ):
                        value = None
                    yield value, match_refs(match, starts, refs)
            for match in NUMBER_LIST.finditer(text):
                if NUMBER_SERIES.match(text[match.end() :]):
                    yield None, match_refs(match, starts, refs)


def full_date(value):
    value = re.sub(r" (?:года|г\.?)$", "", value)
    value = re.sub(r" *(?P<separator>[./-]) *(?=\d)", r"\g<separator>", value)
    if match := re.fullmatch(rf"(.+) ({MONTH}) (.+)", value):
        day, month, year = match.groups()
        value = f"{WORD_DAYS.get(day, day)} {month} {WORD_YEARS.get(year, year)}"
    return parse_date(value)


def milestone(text, match, day=None):
    start, end = match.span()
    label = text[start:end]
    action = ACTION.search(label)
    if action is None:
        return Milestone(None, None, day), start
    after = label[action.end() :]
    for candidate in (after, label[: action.start()]):
        if target := TARGET.search(candidate):
            return Milestone(action.lastgroup, target.lastgroup, day), start
    if "value" in match.groupdict() and action.end() <= match.start("value") - start:
        between = text[start + action.end() : match.start("value")]
        if re.search(r"[а-я]", between) and not DATE_CONNECTOR.match(between):
            return Milestone(action.lastgroup, "unknown", day), start
    if not DATE_LABEL.search(label):
        # A nearby subject can precede the verb, but cannot come from a prior sentence.
        prefix_start = max(0, start - 100)
        prefix = text[prefix_start:start]
        for boundary in CLAUSE_BOUNDARY.finditer(prefix):
            prefix_start = max(0, start - 100) + boundary.end()
        targets = list(TARGET.finditer(text[prefix_start:start]))
        if targets:
            target = targets[-1]
            return Milestone(action.lastgroup, target.lastgroup, day), (
                prefix_start + target.start()
            )
    return Milestone(action.lastgroup, None, day), start


def milestone_refs(start, end, starts, refs):
    return refs[bisect_right(starts, start) - 1 : bisect_right(starts, end - 1)]


def date_candidates(documents, *, actual=False):
    for document in documents:
        for text, starts, refs in page_texts(document):
            plans = [*PLAN_DEADLINE.finditer(text), *FRONT_DEADLINE.finditer(text)]
            if actual:
                matches = (
                    match
                    for match in ACTUAL_DATE.finditer(text)
                    if not any(
                        plan.start() <= match.start() < plan.end() for plan in plans
                    )
                    and not NON_ACTUAL.search(
                        text[max(0, match.start() - 70) : match.start()].rstrip()
                    )
                )
            else:
                matches = plans
            for match in matches:
                day = None
                try:
                    if not DATE_SERIES.match(text[match.end() :]):
                        day = full_date(match["value"])
                except ValueError:
                    pass
                value, start = milestone(text, match, day)
                sources = milestone_refs(start, match.end(), starts, refs)
                yield value, sources


def denied_milestones(report, deadline):
    for text, starts, refs in page_texts(report):
        for match in DENIED_MILESTONE.finditer(text):
            value, start = milestone(text, match)
            if value.action == deadline.action and (
                value.target is None
                or deadline.target is None
                or value.target == deadline.target
            ):
                yield from milestone_refs(start, match.end(), starts, refs)


def unique(candidates):
    values = {}
    for value, refs in candidates:
        values.setdefault(value, []).extend(refs)
    if not values:
        return Field(absent=True)
    if len(values) != 1 or None in values:
        refs = tuple(dict.fromkeys(ref for items in values.values() for ref in items))
        return Field(refs=refs, issue="Реквизит неоднозначен")
    value, refs = next(iter(values.items()))
    return Field(value, tuple(dict.fromkeys(refs)))


def known_comparison(result, code, verdict, planned, reported, *, actual):
    for item in result.comparisons:
        if item.get("code") != code or item["verdict"] != verdict:
            continue
        if code == "task_deadline":
            explanation = item["explanation"].casefold()
            actual_comparison = any(
                phrase in explanation
                for phrase in (
                    "дата выполнения",
                    "фактическая дата",
                    "фактически сдан",
                    "фактически выполнен",
                )
            )
            if actual_comparison != actual:
                continue
        refs = {item["source"], *item["evidence"]}
        if refs.intersection(planned.refs) and refs.intersection(reported.refs):
            return True
    return False


def compare(result, code, planned, reported, message, *, matches, actual=False):
    verdict = "covered" if matches else "conflict"
    if known_comparison(result, code, verdict, planned, reported, actual=actual):
        return
    refs = refs_for(planned, reported)
    if matches:
        result.compare(code, verdict, message, refs)
    else:
        result.conflict(
            code, message, refs, "Сверить реквизит по указанным источникам."
        )


def discard_unscoped_deadlines(result, planned, quoted, completed):
    """Убирает решения прежней сверки по этой дате, если она взяла другое событие."""
    removed = []
    for item in result.comparisons:
        if (
            item.get("code") != "task_deadline"
            or item["source"] not in planned.refs
            or item["verdict"] not in {"covered", "conflict"}
        ):
            continue
        message = item["explanation"].casefold()
        if "срок по плану и дата выполнения" in message:
            evidence = completed
        elif "срок по исходным данным" in message:
            evidence = quoted
        else:
            continue
        if not (
            evidence
            and set(item["evidence"]).intersection(evidence.refs)
            and message.rstrip(".").endswith(evidence.value.strftime("%d.%m.%Y"))
        ):
            removed.append(item)
    if not removed:
        return
    for item in removed:
        result.comparisons.remove(item)
        status = "passed" if item["verdict"] == "covered" else "failed"
        counts = result.checks["task_deadline"]
        counts[status] -= 1
        if not counts[status]:
            del counts[status]
        result.findings[:] = [
            finding
            for finding in result.findings
            if not (
                finding["code"] == "task_deadline"
                and finding["type"] == item["verdict"]
                and finding["explanation"] == item["explanation"]
                and finding["sources"] == [item["source"], *item["evidence"]]
            )
        ]
    retained = {
        result.parents.get(ref, ref)
        for item in result.comparisons
        if item["verdict"] not in {"manual", "context"}
        for ref in (item["source"], *item["evidence"])
    }
    retained.update(
        result.parents.get(ref, ref)
        for item in result.calculations
        for ref in item["sources"]
    )
    removed_refs = {
        result.parents.get(ref, ref)
        for item in removed
        for ref in (item["source"], *item["evidence"])
    }
    result.reviewed.difference_update(removed_refs - retained)


def scoped_dates(candidates, deadline):
    return unique(
        (value.day, refs) for value, refs in candidates if deadline.matches(value)
    )


def unconfirmed_deadline(result, planned, evidence, reason):
    if not known_comparison(
        result, "task_deadline", "manual", planned, evidence, actual=False
    ):
        result.manual(
            "task_deadline",
            "Срок по исходному документу",
            planned,
            evidence,
            reason=reason,
        )


def check_deadline(result, originals, report):
    planned = unique(date_candidates(originals))
    if not planned.refs:
        return
    if not planned or not planned.value.day:
        discard_unscoped_deadlines(result, planned, Field(), Field())
        unconfirmed_deadline(
            result,
            planned,
            Field(refs=fallback(report)),
            "в исходном документе не указан однозначный срок",
        )
        return
    deadline = planned.value
    quoted_candidates = list(date_candidates([report]))
    actual_candidates = list(date_candidates([report], actual=True))
    quoted = scoped_dates(quoted_candidates, deadline)
    completed = scoped_dates(actual_candidates, deadline)
    denied = list(dict.fromkeys(denied_milestones(report, deadline)))
    review_refs = []
    reason = ""
    if denied:
        review_refs = [*denied, *completed.refs]
        reason = "в отчёте отрицается исполнение именно того действия, для которого указан срок"
    elif (
        quoted.issue
        or completed.issue
        or (quoted_candidates and not quoted)
        or (not completed and (not quoted or actual_candidates))
    ):
        review_refs = [
            ref for _, refs in [*actual_candidates, *quoted_candidates] for ref in refs
        ]
        reason = "в отчёте нет однозначной даты по тому же действию и объекту"
    discard_unscoped_deadlines(
        result,
        planned,
        quoted if not reason else Field(),
        completed if not reason else Field(),
    )
    action = "выполнения" if deadline.action == "execution" else "сдачи"
    if quoted and (not reason or quoted.value != deadline.day):
        compare(
            result,
            "task_deadline",
            planned,
            quoted,
            f"Срок {action} по исходному документу — {deadline.day:%d.%m.%Y}, "
            f"заявленный срок в отчёте — {quoted.value:%d.%m.%Y}.",
            matches=quoted.value == deadline.day,
        )
    if reason:
        unconfirmed_deadline(
            result,
            planned,
            Field(refs=tuple(dict.fromkeys(review_refs)) or fallback(report)),
            reason,
        )
    elif completed:
        actual = "выполнено" if deadline.action == "execution" else "сдано"
        compare(
            result,
            "task_deadline",
            planned,
            completed,
            f"Срок {action} по исходному документу — {deadline.day:%d.%m.%Y}, "
            f"фактически {actual} — {completed.value:%d.%m.%Y}.",
            matches=completed.value <= deadline.day,
            actual=True,
        )


def check_attributes(result, documents: dict[str, Document]) -> None:
    """Дополняет общие правила проверкой реквизитов однозначного задания."""
    report = documents.get("report")
    originals = [
        documents[role]
        for role in ("specification", "application")
        if role in documents
    ]
    if not report or not originals:
        return
    expected = unique(number_candidates(originals))
    stated = unique(number_candidates([report]))
    if expected.issue or stated.issue:
        return
    if expected and stated:
        compare(
            result,
            "task_number",
            expected,
            stated,
            f"В исходном документе номер задания № {expected.value.upper()}, "
            f"в отчёте — № {stated.value.upper()}.",
            matches=expected.value == stated.value,
        )
    check_deadline(result, originals, report)
