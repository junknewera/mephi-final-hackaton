"""Локальная сверка описания, реквизитов и подтверждения работ."""

import re
from collections import defaultdict
from dataclasses import replace
from itertools import groupby

from auditor.documents import Document
from auditor.rules_attributes import WORD_DAYS, YEAR_TENS
from auditor.rules_core import Field, normalize, refs_for
from auditor.rules_fields import fallback, period
from auditor.rules_tasks_attachments import (
    IDENTIFIER,
    OPTIONAL,
    attachment_mention,
    attachment_requirements,
)
from auditor.rules_tasks_extract import (
    ACTION_PATTERN,
    DENIED,
    Work,
    WorkDate,
    logical_lines,
    object_stem,
    read_works,
)

FIELDS = {
    "category": ("task_category", "категория"),
    "hours": ("task_hours", "часы"),
    "deadline": ("task_deadline", "срок"),
    "completed": ("task_deadline", "дата выполнения"),
}
OPPOSITE = ({"mount", "unmount"}, {"create", "remove"}, {"launch", "remove"})
RELATED_ACTIONS = (
    {"create", "develop", "manufacture", "prepare"},
    {"place", "replace", "update"},
)
ATTACHMENT_DENIED = re.compile(
    r"\bне (?:прилож\w*|предоставлен\w*|прикреп\w*|влож\w*|"
    r"включен\w*|представлен\w*|приведен\w*)\b"
    r"|(?:^|[,;] )\s*(?:нет|отсутству\w*)\b|\bотсутствует[.!]?$"
)
ATTACHMENT_CONTENT = re.compile(
    r"\b[0-9]{1,4}[./-][0-9]{1,2}[./-][0-9]{2,4}\s+[0-9]{1,2}:[0-9]{2}\b"
    r"|\b[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?\s*(?:\||[-])"
    r"|\|[^|]+\|.*[0-9]|[0-9].*\|[^|]+\|"
    r"|(?:,\s*[а-я][а-я -]* [а-яa-z0-9-]*[0-9][а-яa-z0-9-]*){2}"
)
DIAGRAM_CONTENT = re.compile(
    r"\b(?:(?:условные )?обозначения|легенда|экспликация)\s*[:=-]\s*\S"
    r"|\b[а-яa-z]+[0-9]+\s*(?:→|←|↔|->|<->)\s*[а-яa-z]+[0-9]+\b"
)
ATTACHMENT_SECTION = re.compile(
    r"^(?:рисунок|рис\.|чертеж|приложение|вложение|итог[ои]?|сумма|заключение)\b"
)


def work_refs(*works, fields=()):
    refs = [ref for item in works if item for ref in item.refs]
    refs.extend(ref for field in fields for ref in field.refs)
    return list(dict.fromkeys(refs))


def finding(result, code, kind, message, refs, recommendation):
    result.compare(code, kind, message, refs)
    result.finding(code, kind, message, refs, recommendation)


def label(work, quote=None):
    number = f"№ {work.number.value.upper()}" if work.number else ""
    text = quote.strip(' .«»"') if quote else work.description
    description = f"«{text}»" if text else ""
    return " ".join(part for part in (number, description) if part)


def same_number(left, right):
    return bool(
        left.number
        and right.number
        and left.number.value == right.number.value
        and (left.style == "position") == (right.style == "position")
    )


def similar_work(left, right):
    if not (left.description and right.description):
        return False
    if left.actions != right.actions:
        return False
    if left.objects == right.objects:
        return bool(left.objects or left.actions)
    # A shorter wording can omit qualifiers, but must name the same operation
    # and at least one object. Competing short matches remain unresolved.
    return bool(
        left.actions
        and left.objects
        and right.objects
        and (left.objects <= right.objects or right.objects <= left.objects)
    )


def related_work(left, right):
    return bool(left.objects & right.objects)


def likely_renumbering(left, right):
    shared = left.objects & right.objects
    return bool(
        left.number
        and right.number
        and left.style != "position"
        and right.style != "position"
        and left.actions & right.actions
        and len(shared) >= 2
        and len(shared) * 2 >= min(len(left.objects), len(right.objects))
    )


def opposed(left, right):
    return any(
        left.actions & pair
        and right.actions & pair
        and left.actions & pair != right.actions & pair
        for pair in OPPOSITE
    )


LOCATION_CONTEXT = re.compile(r"\s+(?:в|на|у|около|возле|при)\s+")
LEADING_CONTEXT = re.compile(r"^(?:в|на|у|около|возле|при|по|для)\s+")
ACTION_MODIFIER = re.compile(r"[а-я]+(?:ый|ий|ой|ая|яя|ое|ее|ые|ие|ых|их|ого|его)")
COORDINATED_ACTIONS = re.compile(r"[,;]|\b(?:и|затем|а также|после чего)\s+")
REQUIRED_CLAUSE = re.compile(
    r"^(?:(?:необходимо|нужно|следует|требуется)\s+)?[а-я]+(?:ть|ти|чь)\b"
)


def object_phrase(work, actions):
    """Keep the action's object phrase apart from place and action modifiers."""
    text = work.description
    action = next(
        (
            match
            for match in ACTION_PATTERN.finditer(text)
            if not actions or match.lastgroup in actions
        ),
        None,
    )
    if action:
        prefix = text[: action.start()].strip()
        suffix = text[action.end() :].strip(" ,:-")
        procedural = ACTION_PATTERN.match(suffix) is not None
        if LEADING_CONTEXT.match(text) or all(
            ACTION_MODIFIER.fullmatch(word) for word in prefix.split()
        ):
            anchored = LOCATION_CONTEXT.split(suffix, maxsplit=1)[0]
            if not LEADING_CONTEXT.match(anchored) and (
                objects := Work(anchored, (), "prose").objects
            ):
                return objects, procedural
            if LEADING_CONTEXT.match(text):
                return work.objects, procedural
    else:
        procedural = False
    head = LOCATION_CONTEXT.split(text, maxsplit=1)[0]
    return Work(head, (), "prose").objects or work.objects, procedural


def scope_uncertainty(left, right, *, check_partial=False):
    if not same_number(left, right):
        return None
    expected_ids, actual_ids = (work_identifiers(work) for work in (left, right))
    if expected_ids - actual_ids and actual_ids - expected_ids:
        expected = ", ".join(sorted(expected_ids)).upper()
        actual = ", ".join(sorted(actual_ids)).upper()
        return f"Внутренние идентификаторы различаются ({expected} и {actual})."
    continuations = [
        Work(text, (ref,), "prose")
        for quote, ref in right.details
        if not DENIED.search(text := normalize(quote))
    ]
    common_actions = left.actions & right.actions
    left_object, left_procedure = object_phrase(left, common_actions)
    right_object, right_procedure = object_phrase(right, common_actions)
    if (
        left_object & right_object
        and left_object - right_object
        and right_object - left_object
        and not left_object
        <= right_object.union(*(item.objects for item in continuations))
    ):
        return "Часть описания совпадает, но различающиеся детали есть с обеих сторон."
    if not (left.actions and right.actions):
        return None
    related_actions = not common_actions and any(
        left.actions & group and right.actions & group for group in RELATED_ACTIONS
    )
    if (
        left_object
        and right_object
        and left_object.isdisjoint(right_object)
        and (not (left_procedure or right_procedure) or related_work(left, right))
        and not related_actions
        and not left_object
        <= frozenset().union(*(item.objects for item in continuations))
    ):
        return "Совпадает номер задачи, соответствие объектов или содержания не установлено."
    if (
        not common_actions
        and not related_actions
        and left.objects
        and left.objects == right.objects
        and not any(left.actions & item.actions for item in continuations)
    ):
        return "Совпадает номер задачи, но указаны разные действия."
    if check_partial and common_actions and related_work(left, right):
        requirements = [left.description]
        requirements.extend(
            text
            for sentence, _ in left.details
            if REQUIRED_CLAUSE.match(text := normalize(sentence))
        )
        clauses = [
            item.actions
            for requirement in requirements
            for text in COORDINATED_ACTIONS.split(requirement)
            if (item := Work(text, (), "prose")).actions
        ]
        documented = right.actions.union(*(item.actions for item in continuations))
        if len(clauses) > 1 and not frozenset().union(*clauses) <= documented:
            return (
                "В отчёте прослеживается только часть перечисленных в задании действий."
            )
        if (
            len(left.actions) == 1
            and re.search(r"\b(?:и|а также)\b", left.description)
            and right.objects < left.objects
            and not left.objects
            <= right.objects.union(*(item.objects for item in continuations))
        ):
            return "В отчёте указана только часть перечисленных в задании объектов."
    return None


def work_identifiers(work):
    # The description is already separated from the task number, dates and
    # time fields. An ordinary quantity is not an identifier.
    values = (
        item["marked"] or item["mixed"]
        for item in IDENTIFIER.finditer(work.description)
    )
    return {value for value in values if any(char.isdigit() for char in value)}


def deduplicate(result, works, role):
    distinct = []
    for work in works:
        previous = [
            item
            for item in distinct
            if same_number(item, work)
            or (
                item.style == work.style
                and work.style in {"table", "explicit"}
                and not item.number
                and not work.number
                and item.description == work.description
                and item.category.value == work.category.value
                and item.completed.value == work.completed.value
                and item.hours.value == work.hours.value
            )
        ]
        if not previous:
            distinct.append(work)
            continue
        first = previous[0]
        if (
            first.style != work.style
            and (
                similar_work(first, work)
                or not (first.description and work.description)
            )
            and first.denied == work.denied
        ):
            # One record can have a table row and a narrative description.
            if first.description:
                distinct[distinct.index(first)] = combine_work(first, work)
            else:
                distinct[distinct.index(first)] = combine_work(work, first)
            continue
        finding(
            result,
            "task_duplicate",
            "conflict",
            f"{role}: повторяется позиция {label(work)}.",
            work_refs(first, work),
            "Уточнить состав позиций и исключить повторный учёт одной работы.",
        )
        if (
            not similar_work(first, work)
            or any(
                getattr(first, field)
                and getattr(work, field)
                and getattr(first, field).value != getattr(work, field).value
                for field in FIELDS
            )
            or first.denied != work.denied
        ):
            # Incompatible copies establish a duplicate without providing a
            # reliable value for downstream comparisons.
            distinct[distinct.index(first)] = combine_work(first, work, ambiguous=True)
    return distinct


def combine_work(first, other, ambiguous=False):
    fields = {}
    for name in FIELDS:
        left, right = getattr(first, name), getattr(other, name)
        if left and right and left.value != right.value or left.issue or right.issue:
            fields[name] = Field(
                refs=(*left.refs, *right.refs), issue="разные значения"
            )
        else:
            fields[name] = left if left else right
    refs = tuple(work_refs(first, other))
    return replace(
        first,
        refs=refs,
        description="" if ambiguous else first.description,
        quote=None if ambiguous else first.quote,
        **fields,
    )


def pair_works(expected, actual):
    """Match only reciprocal unique candidates, preferring explicit identifiers."""
    left, right = dict(enumerate(expected)), dict(enumerate(actual))
    pairs = []
    for candidate in (same_number, similar_work, likely_renumbering):
        by_left, by_right = defaultdict(list), defaultdict(list)
        for i, planned in left.items():
            for j, done in right.items():
                if candidate(planned, done):
                    by_left[i].append(j)
                    by_right[j].append(i)
        for i, matches in by_left.items():
            if len(matches) == 1 and len(by_right[matches[0]]) == 1:
                pairs.append((left.pop(i), right.pop(matches[0])))
    return pairs, list(left.values()), list(right.values())


def compare_value(result, code, title, expected, actual, left, right, *, latest=False):
    if not (expected.refs and actual.refs):
        return
    refs = refs_for(expected, actual)
    if expected.issue or actual.issue:
        finding(
            result,
            code,
            "manual",
            f"Несколько значений поля «{title}» для {label(left)}.",
            refs,
            "Уточнить значение по указанным фрагментам.",
        )
        return
    before, after = expected.value, actual.value
    if isinstance(before, WorkDate) and isinstance(after, WorkDate):
        first, second = before.key(after), after.key(before)
        matches = second <= first if latest else second == first
        planned, reported = before.show(), after.show()
    else:
        matches = before == after
        planned, reported = str(before), str(after)
    message = (
        f"{label(left)}. {title.capitalize()} по исходным данным - {planned}, "
        f"в отчёте по позиции {label(right)} - {reported}."
    )
    if matches:
        result.compare(code, "covered", message, refs)
    else:
        result.conflict(
            code, message, refs, f"Сверить поле «{title}» по указанным источникам."
        )


def scope_review(reviews, work, message, reason, refs):
    key = (work.style == "position", work.number.value)
    reviews[key].append((message, reason, refs))


def compare_pair(
    result, left, right, *, reviews, scope=True, allow_coverage=True, seen
):
    refs = work_refs(left, right)
    if scope:
        message = f"Исходная работа {label(left)}, в отчёте {label(right)}."
        if (
            left.number
            and right.number
            and left.style != "position"
            and right.style != "position"
            and not same_number(left, right)
        ):
            result.conflict(
                "task_number",
                message,
                work_refs(left, right, fields=(left.number, right.number)),
                "Сверить номер задачи в исходном документе и отчёте.",
            )
        denied = negative_evidence(left, right)
        if denied:
            excerpt, source = denied
            planned_excerpt, plan_source = left.quote or (
                left.description,
                left.refs[0],
            )
            result.conflict(
                "task_scope",
                f"Требование по работе {label(left, planned_excerpt)}. "
                f"В отчёте по этой работе сказано «{excerpt.strip().rstrip('.')}».",
                list(dict.fromkeys([plan_source, source])),
                "Уточнить статус работы и приложить подтверждение её выполнения.",
            )
            return
        if opposed(left, right):
            result.conflict(
                "task_scope",
                message + " В отчёте указано противоположное действие.",
                refs,
                "Уточнить, какая работа выполнена, и приложить подтверждение.",
            )
            return
        if check_scope_constraints(result, left, right, message):
            return
        if reason := scope_uncertainty(left, right, check_partial=True):
            scope_review(reviews, left, message, reason, refs)
        elif similar_work(left, right) and not left.denied and allow_coverage:
            result.compare("task_scope", "covered", message, refs)
    if left.denied or right.denied or opposed(left, right):
        return
    for name, (code, title) in FIELDS.items():
        expected = getattr(left, name)
        actual = (
            right.completed
            if name == "deadline" and right.completed.refs
            else getattr(right, name)
        )
        latest = name == "deadline" and actual is right.completed
        dedup = (
            code,
            name,
            expected.value,
            actual.value,
            actual.refs,
            expected.issue,
            actual.issue,
        )
        if dedup in seen or not (expected.refs and actual.refs):
            continue
        seen.add(dedup)
        if latest:
            title = "срок по плану и дата выполнения"
        compare_value(result, code, title, expected, actual, left, right, latest=latest)


def can_infer_absence(document):
    return bool(
        document and document.fragments and not document.unverified_raster_pages
    )


def has_numbered(works):
    return any(work.number and work.style != "position" for work in works)


def compare_unmatched(
    result, unmatched, unpaired, all_counterparts, other_document, *, extra=False
):
    for work in unmatched:
        if work.denied:
            continue
        related = [
            item
            for item in unpaired
            if not opposed(work, item)
            and (
                same_number(work, item)
                or similar_work(work, item)
                or related_work(work, item)
            )
        ]
        closed_list = (
            has_numbered(all_counterparts) and work.number and work.style != "position"
        )
        clearer_ordinal = (
            not extra
            and work.style == "position"
            and work.actions
            and not any(work.actions & item.actions for item in all_counterparts)
            and any(item.actions for item in all_counterparts)
        )
        outside_area = extra and is_outside_area(work, all_counterparts)
        certain = (
            not related and (closed_list or clearer_ordinal) or outside_area
        ) and can_infer_absence(other_document)
        evidence = all_counterparts if certain else related or all_counterparts
        evidence_refs = work_refs(*evidence) or list(fallback(other_document))
        refs = list(dict.fromkeys([*work.refs, *evidence_refs]))
        if not certain:
            if work.number:
                finding(
                    result,
                    "task_scope",
                    "manual",
                    f"Нет однозначной пары для работы {label(work)}.",
                    refs,
                    "Найти соответствующую позицию по номеру и описанию работы.",
                )
        elif extra:
            scope = (
                " Указанное место выходит за пределы зоны работ."
                if outside_area
                else ""
            )
            finding(
                result,
                "task_extra",
                "conflict",
                f"В отчёте указана работа {label(work)}, которой нет в перечне исходных работ.{scope}",
                refs,
                "Уточнить основание для включения работы в отчёт.",
            )
        else:
            finding(
                result,
                "task_missing",
                "missing",
                f"В перечне выполненных работ отчёта отсутствует подтверждение работы {label(work)}.",
                refs,
                "Добавить в отчёт сведения о выполнении этой работы.",
            )


def check_application_ref(result, application, report):
    values = [
        {field.value: field for field in fields} for fields in (application, report)
    ]
    expected, actual = values
    if not expected or not actual:
        return
    refs = refs_for(*expected.values(), *actual.values())
    numbers = [
        " / ".join(sorted(number.upper() for number in group)) for group in values
    ]
    message = (
        f"Номер заявки в исходном документе - {numbers[0]}, в отчёте - {numbers[1]}."
    )
    if set(expected) == set(actual) and len(expected) == 1:
        result.compare("application_ref", "covered", message, refs)
    elif len(expected) == len(actual) == 1:
        result.conflict(
            "application_ref", message, refs, "Сверить номер заявки в отчёте."
        )
    else:
        finding(
            result,
            "application_ref",
            "manual",
            message,
            refs,
            "Уточнить, к какой заявке относится каждая из работ.",
        )


def check_period(result, specification, actual, seen):
    window = period(specification)
    if not window or not isinstance(window.value, tuple):
        return
    start, end = window.value
    for work in actual:
        completed = work.completed
        if not completed or work.denied:
            continue
        value = completed.value
        # Work without an explicit year can cross a year boundary.
        if value.year is None and start.year != end.year:
            continue
        when = value.year or start.year, value.month, value.day
        if when > (end.year, end.month, end.day) and any(
            item[0] == "task_deadline"
            and item[2] == WorkDate(end.month, end.day, end.year)
            and item[4] == completed.refs
            for item in seen
        ):
            continue
        refs = refs_for(window, completed)
        message = (
            f"Дата выполнения {label(work)} - {value.show()}, "
            f"период работ - {start:%d.%m.%Y} - {end:%d.%m.%Y}."
        )
        if (
            (start.year, start.month, start.day)
            <= when
            <= (end.year, end.month, end.day)
        ):
            result.compare("task_deadline", "covered", message, refs)
        else:
            result.conflict(
                "task_deadline",
                message + " Дата за пределами периода.",
                refs,
                "Сверить дату выполнения работы с периодом ТЗ.",
            )


def attachment_lines(document, *, split=True):
    if document:
        for part in document.fragments:
            for line in part.text.splitlines():
                clauses = (
                    re.split(r";|(?<=[.!?])\s+(?=[А-ЯЁ])", line) if split else [line]
                )
                for clause in clauses:
                    if clause.strip():
                        yield normalize(clause), part.id, part.page


def attachment_logical_lines(document):
    if document:
        pages = {part.id: part.page for part in document.fragments}
        for line, ref in logical_lines(document):
            yield normalize(line), ref, pages[ref]


def attachment_checks(sources, report_lines):
    required = {}
    for document in sources:
        for text, ref, _ in attachment_logical_lines(document):
            for clause in re.split(r";|[.!?]\s+(?=[а-я])", text):
                for title in attachment_requirements(clause):
                    key = (title.head, title.topic, title.identifiers)
                    _, refs = required.setdefault(key, (title, []))
                    refs.append(ref)

    report_titles = [attachment_mention(line) for line, _, _ in report_lines]
    for title, requirements in required.values():
        mentions, confirmed, denied = [], [], []
        for index, (line, ref, page) in enumerate(report_lines):
            other = report_titles[index]
            if other is None or not title.relates_to(other) or OPTIONAL.search(line):
                continue
            complete_title = title.is_confirmed_by(other)
            if complete_title and ATTACHMENT_DENIED.search(line):
                denied.append(ref)
                continue
            mentions.append(ref)
            if not complete_title or ATTACHMENT_DENIED.search(line):
                continue
            pattern = DIAGRAM_CONTENT if title.kind == "visual" else ATTACHMENT_CONTENT
            for position in range(index, min(index + 4, len(report_lines))):
                record, record_ref, record_page = report_lines[position]
                if (
                    (record_page != page and page is not None)
                    or position != index
                    and (ATTACHMENT_SECTION.match(record) or report_titles[position])
                ):
                    break
                if pattern.search(record):
                    confirmed.extend((ref, record_ref))
                    break
        yield title, requirements, mentions, confirmed, denied


def check_attachments(result, sources, report):
    report_lines = [
        (clause, ref, page)
        for line, ref, page in attachment_logical_lines(report)
        for clause in re.split(r";|(?<=[.!?])\s+(?=[а-я])", line)
        if clause
    ]
    reviewed_refs = list(dict.fromkeys(ref for _, ref, _ in report_lines))
    pages = sorted({page for _, _, page in report_lines if page is not None})
    reviewed_scope = (
        "Проверены текстовые фрагменты отчёта"
        if reviewed_refs
        else "Текст отчёта недоступен"
    )
    if len(pages) == 1:
        reviewed_scope += f" на странице {pages[0]}"
    elif pages:
        reviewed_scope += " на страницах " + ", ".join(map(str, pages))

    for title, requirements, mentions, confirmed, denied in attachment_checks(
        sources, report_lines
    ):
        refs = list(dict.fromkeys([*requirements, *confirmed, *denied, *mentions]))
        code = "task_attachment"
        image_pages = (
            report.raster_pages | report.unverified_raster_pages
            if report and title.kind == "visual"
            else set()
        )
        if confirmed and not denied:
            result.compare(
                code, "covered", f"В отчёте представлен материал «{title.title}».", refs
            )
        elif (mentions or not can_infer_absence(report) or image_pages) and (
            confirmed or not denied
        ):
            image_scope = (
                " Не проверено содержимое изображений на страницах "
                + ", ".join(map(str, sorted(image_pages)))
                + "."
                if image_pages
                else ""
            )
            finding(
                result,
                code,
                "manual",
                f"Наличие материала «{title.title}» не подтверждено. {reviewed_scope}.{image_scope}",
                list(dict.fromkeys([*refs, *reviewed_refs])),
                "Проверить наличие запрошенного материала и его содержимое.",
            )
        else:
            absence = (
                "В отчёте прямо указано, что материал отсутствует."
                if denied
                else "Материал не найден."
            )
            finding(
                result,
                code,
                "missing",
                f"Исходные требования предусматривают материал «{title.title}». {reviewed_scope}. {absence}",
                list(dict.fromkeys([*refs, *reviewed_refs])),
                "Приложить запрошенный материал к отчёту.",
            )


def negative_evidence(left, right):
    if left.denied:
        return None
    if right.denied:
        return right.status_quote or right.quote or (right.description, right.refs[0])
    for quote, ref in right.details:
        text = normalize(quote)
        if DENIED.search(text):
            detail = Work(text, (ref,), "prose")
            if left.actions & detail.actions or left.objects & detail.objects:
                return quote, ref
    return None


ORDINAL_CASE = re.compile(r"(?:ый|ой|ий|ом|ем|ого|его|ому|ему|ым|им|ую|ая|яя|ое|ее)$")
ORDINAL_UNITS = {
    ORDINAL_CASE.sub("", word).rstrip("ь"): value
    for word, value in WORD_DAYS.items()
    if " " not in word
}
ORDINAL_UNITS.update(
    {
        ORDINAL_CASE.sub("", ordinal).rstrip("ь"): decade * 10
        for decade, (_, ordinal) in enumerate(YEAR_TENS, 2)
    }
)
CARDINAL_TENS = {word: value * 10 for value, (word, _) in enumerate(YEAR_TENS, 2)}
FLOOR = re.compile(r"\bэтаж(?:а|е|у|ом)?\b")
ORDINAL_BEFORE_FLOOR = re.compile(
    r"\b(?:(?P<number>[0-9]+)(?:-(?:й|м|ом|го|му|ый|ое))?|(?P<ordinal>[а-я]+))\s+$"
)
FLOOR_LABEL = re.compile(r"\s*(?:[:№]\s*)?([0-9]+)\b")
DIRECTION = re.compile(r"\b(?:влево|налево|вправо|направо)\b")
DESTINATION = re.compile(r"\bк ([а-я]+)\b")
READ_ONLY = re.compile(
    r"\bтолько (?:для )?чтени\w*\b|\bредактирован\w*[^.!?]* запрещен\w*\b"
)
EDIT_GRANTED = re.compile(r"\b(?:права?|доступ)[^.!?]*\bредактирован\w*\b")


def floor_numbers(text):
    numbers = set()
    for match in FLOOR.finditer(text):
        before = ORDINAL_BEFORE_FLOOR.search(text[: match.start()])
        previous = text[: before.start()].split() if before else []
        if len(previous) >= 2 and previous[-1] in {"и", "или", "по", "до"}:
            endpoint = previous[-2]
            if (
                endpoint[0].isdigit()
                or ORDINAL_CASE.sub("", endpoint).rstrip("ь") in ORDINAL_UNITS
            ):
                return None
        if before and (number := before["number"]):
            numbers.add(number.lstrip("0") or "0")
            continue
        ordinal = ORDINAL_UNITS.get(
            ORDINAL_CASE.sub("", before["ordinal"]).rstrip("ь") if before else ""
        )
        if ordinal is None:
            if match[0] == "этаж" and (after := FLOOR_LABEL.match(text[match.end() :])):
                if re.match(r"\s*-\s*[0-9]", text[match.end() + after.end() :]):
                    return None
                numbers.add(after[1].lstrip("0") or "0")
            else:
                return None
            continue
        if previous and (tens := CARDINAL_TENS.get(previous[-1])):
            if ordinal >= 10:
                return None
            ordinal += tens
            previous = previous[:-1]
        if previous and re.fullmatch(
            r"(?:сто|двести|триста|четыреста|[а-я]+сот|тысяч\w*|миллион\w*|[0-9]+)",
            previous[-1],
        ):
            return None
        numbers.add(str(ordinal))
    return numbers


def is_outside_area(work, expected):
    floors = floor_numbers(work.description)
    locations = [floor_numbers(item.description) for item in expected]
    if not floors or any(location is None for location in locations):
        return False
    allowed = set().union(*(location for location in locations if location))
    return len(allowed) == 1 and floors.isdisjoint(allowed)


def direction_by_destination(work):
    directions = defaultdict(dict)
    for sentence, ref in [(work.description, work.refs[0]), *work.details]:
        for clause in normalize(sentence).split(","):
            direction = DIRECTION.findall(clause)
            destination = DESTINATION.findall(clause)
            if len(direction) == len(destination) == 1:
                side = "влево" if "лев" in direction[0] else "вправо"
                directions[destination[0]][side] = ref
    return {
        target: next(iter(values.items()))
        for target, values in directions.items()
        if len(values) == 1
    }


def check_scope_constraints(result, left, right, message):
    planned = direction_by_destination(left)
    actual = direction_by_destination(right)
    different = [
        (target, planned[target], actual[target])
        for target in sorted(planned.keys() & actual.keys())
        if planned[target][0] != actual[target][0]
    ]
    if different:
        refs = list(
            dict.fromkeys(
                ref for _, before, after in different for ref in (before[1], after[1])
            )
        )
        changes = ", ".join(
            f"к {target}: {before[0]} → {after[0]}"
            for target, before, after in different
        )
        result.conflict(
            "task_scope",
            message + f" В отчёте изменено направление ({changes}).",
            refs,
            "Сверить направления указателей с заданием.",
        )
        return True
    grant = EDIT_GRANTED.search(right.description)
    if grant and not DENIED.search(right.description) and same_number(left, right):
        for text, ref in [(left.description, left.refs[0]), *left.details]:
            if READ_ONLY.search(normalize(text)):
                result.conflict(
                    "task_scope",
                    message
                    + " В отчёте указано право редактирования при доступе только для чтения.",
                    list(dict.fromkeys([ref, *right.refs])),
                    "Сверить выданные права с ограничением в задании.",
                )
                return True
    return False


def check_standalone_deadlines(result, requirements, actual, seen):
    for target, deadline in requirements:
        evidence = [
            work
            for work in actual
            if work.completed
            and not work.denied
            and (
                not target
                or target in work.actions
                or any(
                    target in Work(normalize(text), (ref,), "prose").actions
                    for text, ref in work.details
                )
            )
        ]
        if len(evidence) == 1 and (target or len(actual) == 1):
            work = evidence[0]
            compare_pair(
                result,
                replace(work, deadline=deadline, completed=Field()),
                work,
                reviews=None,
                scope=False,
                seen=seen,
            )


FILE_FORMAT = r"(csv|xlsx?|tsv|json|xml|pdf|docx|jpe?g|png|mp4)"
EXPORT_FORMAT = re.compile(
    rf"\b(?:выгруз\w*|экспорт\w*|книг\w*|файл\w*)[^.!?\n]{{0,100}}?"
    rf"\b(?:в формате|формата|формат|в виде) {FILE_FORMAT}\b"
)


def check_deliverables(result, specification, report):
    plan = list(attachment_lines(specification, split=False))
    required_formats = {
        match[1]: ref
        for line, ref, _ in plan
        if re.search(r"\b(?:выгруз\w*|экспорт\w*)\b", line)
        if (match := EXPORT_FORMAT.search(line))
    }
    if len(required_formats) == 1 and report is not None:
        reported_formats = {}
        context = False
        for line, ref in logical_lines(report):
            line = normalize(line)
            is_export = bool(re.search(r"\b(?:выгруз\w*|экспорт\w*)\b", line))
            if (is_export or context) and (match := EXPORT_FORMAT.search(line)):
                reported_formats[match[1]] = ref
            context = is_export
        if len(reported_formats) == 1:
            ((wanted, source),) = required_formats.items()
            ((found, evidence),) = reported_formats.items()
            message = f"ТЗ требует формат выгрузки {wanted.upper()}, в отчёте указан {found.upper()}."
            if wanted != found:
                result.conflict(
                    "task_scope",
                    message,
                    [source, evidence],
                    "Сверить формат файла с заданием.",
                )
            else:
                result.compare("task_scope", "covered", message, [source, evidence])


ENTRY_SCOPE = re.compile(r"\bкажд\w*\s+(?:строк\w*|запис\w*|позици\w*|пункт\w*)\b")
FIELD_DIRECTIVE = re.compile(
    r"\b(?:указать|привести|заполнить|долж\w*\s+(?:содержать|включать)|"
    r"обязательн\w*\s+(?:пол[еяй]|столбц\w*|колонк\w*)[^:]*:)\s*[:=-]?\s*"
)
FIELD_NAME = re.compile(r"[а-яa-z][а-яa-z0-9-]*(?: [а-яa-z0-9][а-яa-z0-9-]*)*")
FIELD_SEPARATOR = re.compile(r"\s*[,;]\s*|\s+(?:и|а также)\s+")
VALUE_SEPARATOR = re.compile(r"\s*[:=]\s*|\s+-\s+")
ROW_SEPARATOR = re.compile(r"\s*[;|]\s*|,\s+")


def field_key(label):
    label = normalize(label).strip(' .«»"')
    if FIELD_NAME.fullmatch(label):
        return tuple(object_stem(word) for word in label.split())
    return None


def required_field_labels(clause):
    directive = FIELD_DIRECTIVE.search(clause)
    if (
        not (directive and ENTRY_SCOPE.search(clause))
        or OPTIONAL.search(clause)
        or re.search(r"\b(?:если|либо|или)\b", clause)
    ):
        return {}
    names = [
        name.strip(' .:«»"')
        for name in FIELD_SEPARATOR.split(clause[directive.end() :])
    ]
    keys = [field_key(name) for name in names]
    if len(keys) >= 2 and all(keys) and len(set(keys)) == len(keys):
        return dict(zip(keys, names, strict=True))
    return {}


def required_field_lists(specification):
    requirements = {}
    for text, ref, _ in attachment_logical_lines(specification):
        for clause in re.split(r"(?<=[.!?])\s+", text):
            if labels := required_field_labels(clause):
                _, refs = requirements.setdefault(frozenset(labels), (labels, []))
                refs.append(ref)
    return requirements.values()


def labelled_record(text, fields):
    labels = set()
    anchored = set()
    for cell in ROW_SEPARATOR.split(text.rstrip(".")):
        name, *value = VALUE_SEPARATOR.split(cell, maxsplit=1)
        if value:
            if (key := field_key(name)) in fields:
                labels.add(key)
                if value[0].strip():
                    anchored.add(key)
            continue
        # A known label followed by an unambiguous numeric value also
        # identifies a field in a record printed without colons.
        words = cell.split()
        for size in {len(key) for key in fields}:
            if len(words) <= size:
                continue
            key = field_key(" ".join(words[:size]))
            if key in fields:
                labels.add(key)
                if re.fullmatch(
                    r"№?\s*[а-яa-z0-9./-]*[0-9][а-яa-z0-9./-]*", " ".join(words[size:])
                ):
                    anchored.add(key)
    return labels, anchored


def structured_field_rows(lines, fields):
    # A table identifies its schema by the column headers and at least two rows.
    table_line = [
        ([cell.strip() for cell in line.split("|")] if "|" in line else [], ref)
        for line, ref, _ in lines
    ]
    for index, (cells, ref) in enumerate(table_line):
        if not cells:
            continue
        left, right = int(not cells[0]), int(not cells[-1])
        headers = [field_key(cell) for cell in cells[left : len(cells) - right]]
        present = set(headers) & fields
        if len(present) < 2 or len(set(headers)) != len(headers):
            continue
        rows = []
        for row, row_ref in table_line[index + 1 :]:
            # The header's outer bars are framing. An empty cell in a row
            # of the expected width is a value position, even at either end.
            if (
                len(row) == len(cells)
                and (not left or not row[0])
                and (not right or not row[-1])
            ):
                row = row[left : len(row) - right]
            elif len(row) > len(headers):
                row = row[int(not row[0]) : len(row) - int(not row[-1])]
            if len(row) != len(headers) or set(map(field_key, row)) & fields:
                break
            empty = {
                key
                for key, value in zip(headers, row, strict=True)
                if key in present and not value
            }
            rows.append((present - empty, empty, row_ref))
        if len(rows) >= 2:
            yield "table", ref, rows

    # Otherwise use only consecutive labeled records with a shared structure.
    records = [
        (labels, anchors, ref)
        for line, ref, _ in lines
        for labels, anchors in [labelled_record(line, fields)]
    ]
    for structured, entries in groupby(records, lambda row: len(row[1]) >= 2):
        rows = list(entries)
        if (
            structured
            and len(rows) >= 2
            and len(set.intersection(*(row[1] for row in rows))) >= 2
        ):
            yield (
                "records",
                None,
                [(anchors, labels - anchors, ref) for labels, anchors, ref in rows],
            )


def check_required_fields(result, specification, report):
    lines = list(attachment_lines(report, split=False))
    for labels, requirements in required_field_lists(specification):
        fields = set(labels)
        groups = list(structured_field_rows(lines, fields))
        if len(groups) != 1:
            continue
        ((kind, header, rows),) = groups
        incomplete = [
            (fields - present, uncertain, ref)
            for present, uncertain, ref in rows
            if fields - present
        ]
        missing = {key for absent, _, _ in incomplete for key in absent}
        uncertain_values = any(
            absent & uncertain for absent, uncertain, _ in incomplete
        )
        row_evidence = (
            rows if not missing or (header and not uncertain_values) else incomplete
        )
        names = ", ".join(
            f"«{name}»" for key, name in labels.items() if not missing or key in missing
        )
        refs = list(
            dict.fromkeys(
                [
                    *requirements,
                    *([header] if header else []),
                    *(ref for _, _, ref in row_evidence),
                ]
            )
        )
        if not missing:
            result.compare(
                "task_attachment",
                "covered",
                f"В проверенных строках отчёта есть обязательные поля {names}.",
                refs,
            )
            continue
        certain = can_infer_absence(report) and not uncertain_values
        if kind == "table" and all(
            absent <= uncertain for absent, uncertain, _ in incomplete
        ):
            message = f"В указанных строках таблицы оставлены пустыми обязательные значения полей {names}."
        elif not certain:
            message = (
                f"В доступных строках отчёта не подтверждены обязательные поля {names}."
            )
        elif kind == "table":
            column = (
                "отсутствует обязательный столбец"
                if len(missing) == 1
                else "отсутствуют обязательные столбцы"
            )
            message = f"В заголовке найденной таблицы отчёта {column} {names}."
        else:
            field_name = (
                "отсутствует обязательное поле"
                if len(missing) == 1
                else "отсутствуют обязательные поля"
            )
            message = f"В указанных строках отчёта {field_name} {names}."
        finding(
            result,
            "task_attachment",
            "missing" if certain else "manual",
            message,
            refs,
            "Добавить обязательные поля в найденные строки или сверить их с оригиналом.",
        )


NO_WORK_DONE = re.compile(
    r"(?:никакие )?работы не (?:выполнялись|выполнены|проводились|проведены|"
    r"производились|осуществлялись)[.!]?"
)


def check_no_work(result, baseline, actual, report):
    if not baseline or any(not work.denied for work in actual):
        return
    for text, ref, _ in attachment_logical_lines(report):
        for sentence in re.split(r"(?<=[.!?])\s+", text):
            if not NO_WORK_DONE.fullmatch(sentence):
                continue
            for work in baseline:
                if not work.denied:
                    finding(
                        result,
                        "task_missing",
                        "missing",
                        f"Исходные документы предусматривают работу {label(work)}. "
                        f"В отчёте прямо указано «{sentence.rstrip('.!')}».",
                        list(dict.fromkeys([*work.refs, ref])),
                        "Приложить сведения о выполнении работы или уточнить статус задачи.",
                    )
            return


def check_planned_scope(result, plan, spec, reviews):
    conflicted = set()
    for requested in plan:
        for required in spec:
            if not same_number(requested, required):
                continue
            message = f"В заявке указана работа {label(requested)}, в ТЗ указано {label(required)}."
            refs = work_refs(
                requested, required, fields=(requested.number, required.number)
            )
            recommendation = "Уточнить согласованный состав работ в заявке и ТЗ."
            if opposed(requested, required):
                result.conflict(
                    "task_scope",
                    message + " Указаны противоположные действия.",
                    refs,
                    recommendation,
                )
                conflicted.add(required.number.value)
            elif reason := scope_uncertainty(requested, required):
                scope_review(reviews, required, message, reason, refs)
                conflicted.add(required.number.value)
    return conflicted


def check_tasks(result, documents: dict[str, Document]) -> None:
    """Сверяет задачи и требования перед формированием результата."""
    application = documents.get("application")
    specification = documents.get("specification")
    report = documents.get("report")
    planned = read_works(application)
    required = read_works(specification)
    reported = read_works(report)
    check_application_ref(
        result, planned.applications or required.applications, reported.applications
    )

    plan = deduplicate(result, planned.works, "Заявка")
    spec = deduplicate(
        result,
        [
            work
            for work in required.works
            if not required_field_labels(
                normalize(work.quote[0]) if work.quote else work.description
            )
        ],
        "ТЗ",
    )
    actual = deduplicate(result, reported.works, "Отчёт")
    reviews = defaultdict(list)
    conflicted = check_planned_scope(result, plan, spec, reviews)
    baseline = spec or plan
    if spec:
        baseline = [
            *spec,
            *(
                work
                for work in plan
                if (work.number or not has_numbered(spec) and work.style != "prose")
                and not any(
                    same_number(work, item) or similar_work(work, item) for item in spec
                )
            ),
        ]
    seen = set()
    pairs, missing, extra = pair_works(baseline, actual)
    for left, right in pairs:
        compare_pair(
            result,
            left,
            right,
            reviews=reviews,
            allow_coverage=left.number.value not in conflicted,
            seen=seen,
        )
        if spec and left in spec:
            companion = [
                work
                for work in plan
                if same_number(work, left) or similar_work(work, left)
            ]
            if len(companion) == 1:
                compare_pair(
                    result, companion[0], right, reviews=None, scope=False, seen=seen
                )
    for issues in reviews.values():
        messages = dict.fromkeys(message for message, _, _ in issues)
        reasons = dict.fromkeys(reason for _, reason, _ in issues)
        refs = list(dict.fromkeys(ref for _, _, refs in issues for ref in refs))
        finding(
            result,
            "task_scope",
            "manual",
            " ".join((*messages, *reasons)),
            refs,
            "Уточнить согласованный предмет работы и сопоставить его с отчётом.",
        )
    if len(missing) == len(extra) == 1 and any(same_number(a, b) for a, b in pairs):
        left, right = missing[0], extra[0]
        # A numbered list can establish a displaced identifier without
        # establishing that the two descriptions mean the same thing.
        shared = {word for word in left.objects & right.objects if word.isalpha()}
        if (
            left.number
            and right.number
            and left.style != "position"
            and right.style != "position"
            and not same_number(left, right)
            and not opposed(left, right)
            and len(shared) >= 3
            and (left.objects <= right.objects or right.objects <= left.objects)
        ):
            result.conflict(
                "task_number",
                f"В исходном перечне осталась позиция {label(left)}, а в перечне отчёта "
                f"указана позиция {label(right)}. Номера различаются.",
                work_refs(left, right, fields=(left.number, right.number)),
                "Сверить номера и уточнить, относятся ли позиции к одной работе.",
            )
            missing, extra = [], []
    if baseline and actual:
        compare_unmatched(result, missing, extra, actual, report)
        compare_unmatched(
            result, extra, missing, baseline, specification or application, extra=True
        )
    check_no_work(result, baseline, actual, report)
    check_standalone_deadlines(
        result,
        planned.standalone_deadlines + required.standalone_deadlines,
        actual,
        seen,
    )
    check_period(result, specification, actual, seen)
    check_attachments(result, (application, specification), report)
    check_deliverables(result, specification, report)
    check_required_fields(result, specification, report)
