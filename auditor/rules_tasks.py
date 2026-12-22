"""Локальная сверка описания, реквизитов и подтверждения работ."""

import re
from collections import defaultdict
from dataclasses import dataclass, replace
from itertools import groupby

from auditor.documents import NUMBER, Document
from auditor.qwen_quantities import measurement_scope_issue
from auditor.rules_attributes import WORD_DAYS, YEAR_TENS
from auditor.rules_budget import REFERENCE_COLUMN, column_role
from auditor.rules_conditions import condition_conflict
from auditor.rules_core import Field, normalize, refs_for
from auditor.rules_fields import fallback, period
from auditor.rules_narrative import (
    COUNT_SCOPE_REASON,
    LOCATIVE,
    PARALLEL,
    WITH,
    claim,
    clause_claims,
    derived_result,
    differences,
    different_count_context,
    directional_ids,
    emit,
    identifiers_swapped,
    order_issue,
    review_measurements,
    sequence_edges,
)
from auditor.rules_tasks_attachments import (
    OPTIONAL,
    attachment_mention,
    attachment_requirements,
)
from auditor.rules_tasks_extract import (
    ACCESS_GROUP,
    ACTION_MODIFIER,
    ACTION_PATTERN,
    CARDINAL,
    COMPLETED,
    EDIT_ACTION,
    EVENT_RESULT,
    GRANT_EVENT,
    GRANT_RESULT,
    KNOWN_PASSIVE,
    OPPOSITE,
    PAST_OR_PLAN,
    PERMIT,
    PROHIBIT,
    READ_ONLY,
    RELATED_ACTIONS,
    RIGHT,
    Work,
    WorkDate,
    completion_issue,
    counted_delivery,
    customer_supply,
    description_of,
    different_identity,
    logical_lines,
    named_people,
    object_stem,
    permission_ending,
    quantity_issue,
    read_works,
    result_predicate,
    same_day,
    standalone_status,
    without_status,
    word_counts,
    work_sentences,
)

FIELDS = {
    "category": ("task_category", "категория"),
    "hours": ("task_hours", "часы"),
    "deadline": ("task_deadline", "срок"),
    "completed": ("task_deadline", "дата выполнения"),
}
ATTACHMENT_DENIED = re.compile(
    r"\bне (?:прилож\w*|предоставлен\w*|прикреп\w*|влож\w*|"
    r"включен\w*|представлен\w*|приведен\w*)\b"
    r"|(?:^|[,;] )\s*(?:нет|отсутству\w*)\b|\bотсутствует[.!]?$"
)
ATTACHMENT_CONTENT = re.compile(
    r"(?:^|:\s*)[0-9]{1,4}[./-][0-9]{1,2}[./-][0-9]{2,4}\s+"
    r"[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?\s+\w"
    r"|\b[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?\s*[|-]\s*\S"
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
    if not (left.description and right.description) or different_identity(left, right):
        return False
    if left.actions != right.actions:
        return False
    if (left.objects or right.objects) and not related_work(left, right):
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


def matching_object(left, right):
    return bool(
        left.codes & right.codes or left.qualifiers & right.qualifiers
    ) and similar_work(left, right)


def related_work(left, right):
    # Quantities can be compared once the subject is known. Marked numbers
    # remain usable as identifiers even when their value is purely numeric.
    return bool(left.codes & right.codes) or any(
        not term.isdecimal() for term in left.objects & right.objects
    )


def likely_renumbering(left, right):
    shared = {term for term in left.objects & right.objects if not term.isdecimal()}
    return bool(
        left.number
        and right.number
        and left.style != "position"
        and right.style != "position"
        and not different_identity(left, right)
        and left.actions & right.actions
        and len(shared) >= 2
        and len(shared) * 2 >= min(len(left.objects), len(right.objects))
    )


def opposed(left, right):
    return any(
        left.actions & pair
        and right.actions & pair
        and not left.actions & right.actions & pair
        for pair in OPPOSITE
    )


LOCATION_CONTEXT = re.compile(r"\s+(?:в|на|у|около|возле|при)\s+")
LEADING_CONTEXT = re.compile(r"^(?:в|на|у|около|возле|при|по|для)\s+")
COORDINATED_ACTIONS = re.compile(r"[,;]|\b(?:и|затем|а также|после чего)\s+")
REQUIRED_CLAUSE = re.compile(
    r"^(?:(?:необходимо|нужно|следует|требуется)\s+)?"
    rf"(?!{CARDINAL}\b)[а-я]+(?:ть|ти|чь)\b"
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
    expected_ids, actual_ids = left.codes, right.codes
    if expected_ids - actual_ids and actual_ids - expected_ids:
        expected = ", ".join(sorted(expected_ids)).upper()
        actual = ", ".join(sorted(actual_ids)).upper()
        return f"Внутренние идентификаторы различаются ({expected} и {actual})."
    if different_identity(left, right):
        return "При совпадающем номере задачи различаются реквизиты объекта."
    if "transfer" in left.actions and named_people(left.description) - named_people(
        right.description
    ):
        return "Не подтверждено совпадение получателя."
    continuations = [
        item
        for quote, ref in right.details
        if not (item := Work(normalize(quote), (ref,), "prose")).status
    ]
    if reason := quantity_issue(
        word_counts(left.description), word_counts(right.description), right.objects
    ):
        return reason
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
                and item.qualifiers == work.qualifiers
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
            and first.status == work.status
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
            or first.status != work.status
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
    for candidate in (same_number, matching_object, similar_work, likely_renumbering):
        by_left, by_right = defaultdict(list), defaultdict(list)
        for i, planned in left.items():
            # Do not let a similar action on another date consume a stage
            # with a local result, including one reporting the opposite action.
            local = [
                j
                for j, done in right.items()
                if candidate is not same_number
                and same_day(planned.day, done.day)
                and planned.objects
                and planned.objects == done.objects
                and not different_identity(planned, done)
                and (similar_work(planned, done) or opposed(planned, done))
            ]
            for j, done in right.items():
                if local and j not in local:
                    continue
                if (
                    done.denied
                    and planned.number
                    and done.number
                    and not same_number(planned, done)
                ):
                    continue
                if candidate(planned, done):
                    by_left[i].append(j)
                    by_right[j].append(i)
        for i, matches in by_left.items():
            if len(matches) == 1 and len(by_right[matches[0]]) == 1:
                pairs.append((left.pop(i), right.pop(matches[0])))
    return pairs, list(left.values()), list(right.values())


def compare_value(result, name, expected, actual, left, right, seen, *, latest=False):
    if (
        not (expected.refs and actual.refs)
        or not (expected or expected.issue)
        or not (actual or actual.issue)
        or not set(expected.refs).isdisjoint(actual.refs)
    ):
        return
    code, title = FIELDS[name]
    key = (
        code,
        name,
        expected.value,
        actual.value,
        actual.refs,
        expected.issue,
        actual.issue,
        latest,
        right.number.value,
    )
    if key in seen:
        return
    seen.add(key)
    if latest:
        title = "срок по плану и дата выполнения"
    refs = refs_for(expected, actual)
    if expected.issue or actual.issue:
        finding(
            result,
            code,
            "manual",
            f"Несколько значений поля «{title}» для {label(left or right)}.",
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
    prefix = f"{label(left)}. " if left else ""
    message = (
        f"{prefix}{title.capitalize()} по исходным данным - {planned}, "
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


def supports_scope(left, right):
    if not set(left.refs).isdisjoint(right.refs):
        return False
    if customer_supply(left.description) or customer_supply(right.description):
        return False
    if not left.number and len(left.codes) > 1 and not left.codes <= right.codes:
        return False
    nominal = right.objects <= left.objects
    if not nominal and (marker := COMPLETED.search(right.description)):
        # A progress modifier or a later independent clause need not belong
        # to the subject of the completion predicate.
        subject = Work(without_status(right.description[: marker.start()]), (), "prose")
        nominal = subject.actions == left.actions and subject.objects == left.objects
    if not (
        right.status_quote
        or right.completed
        and right.style == "table"
        or result_predicate(right.description, nominal=nominal)
    ):
        return False
    if named_people(left.description) - named_people(right.description):
        return False
    if (
        "export" in left.actions
        and (required := EXPORT_FORMAT.search(left.description))
        and (required[1] or required[2]) not in right.objects
    ):
        return False
    # A partial action vocabulary can make an entire request look identical
    # to its first clause. Leave such prose to the per-predicate comparison.
    parts = COORDINATED_ACTIONS.split(left.description)
    if not left.number and len(parts) > 1 and right.objects < left.objects:
        return False
    commands = [
        word
        for part in parts
        for word in part.split()
        if REQUIRED_CLAUSE.fullmatch(word)
    ]
    if (
        not left.number
        and len(commands) > 1
        and (
            any(REQUIRED_CLAUSE.fullmatch(part.strip()) for part in parts)
            or not all(ACTION_PATTERN.fullmatch(verb) for verb in commands)
            or left.codes != right.codes
        )
    ):
        return False
    counts = word_counts(left.description)
    if counts and quantity_issue(counts, word_counts(right.description), right.objects):
        return False
    # A shortened handover may need a preceding result sentence. A nominal
    # heading alone is never confirmation of a completed transfer.
    if counts and counted_delivery(left.description):
        return left.objects <= right.objects and any(
            KNOWN_PASSIVE.fullmatch(word) or PAST_OR_PLAN.fullmatch(word)
            for word in right.description.split()
        )
    return True


def work_claims(work, role):
    rows = [
        (work.description, work.refs),
        *((text, (ref,)) for text, ref in work.details),
    ]
    previous = None
    for index, (text, refs) in enumerate(rows):
        sentence = normalize(text).strip(" .!?;")
        items, complete = clause_claims(
            PARALLEL.split(sentence), refs, role, antecedent=previous
        )
        previous = None
        for item in items:
            previous = replace(
                item,
                sentence=sentence,
                group=refs if complete else (),
                sentence_index=index,
            )
            yield previous


def numbered_predicates(left, right):
    """Task numbers locate the row. The individual predicate owns its polarity and IDs."""
    multiple = len(left.codes) > 1
    numbered = same_number(left, right)
    if different_identity(left, right) or not numbered and not multiple:
        return None
    edges = sequence_edges(left.description)
    if (
        not multiple
        and not edges
        and not any(
            re.search(r"\bне\b", normalize(text))
            for text in [
                left.description,
                right.description,
                *(quote for quote, _ in right.details),
            ]
        )
    ):
        return None
    planned = list(work_claims(left, "specification"))
    reported = list(work_claims(right, "report"))
    if multiple:
        for request in planned:
            if request.denied or request.uncertain or len(request.codes) < 2:
                continue
            candidates = [
                item
                for item in reported
                if request.action == item.action
                and request.codes == item.codes
                and (request.objects - request.codes) == (item.objects - item.codes)
            ]
            if len(candidates) == 1:
                (item,) = candidates
                if not (item.uncertain or item.denied) and identifiers_swapped(
                    request, item
                ):
                    return (
                        "conflict",
                        f"В требовании «{request.text}» и отчёте «{item.text}» изменена привязка номеров к объектам операции.",
                        item.refs,
                    )
            if (
                numbered
                and directional_ids(request)
                and not any(map(directional_ids, candidates))
            ):
                return (
                    "manual",
                    "Не подтверждена роль каждого номера в операции.",
                    [ref for item in reported for ref in item.refs],
                )
    if not numbered:
        return None
    confirmed = set()
    positions = []
    evidence = []
    for request in planned:
        matches = []
        for j, item in enumerate(reported):
            if (
                request.action != item.action
                or request.objects != item.objects
                or different_identity(request, item)
                or request.uncertain
                or item.uncertain
                or identifiers_swapped(request, item)
            ):
                continue
            if request.denied != item.denied:
                return (
                    "conflict",
                    f"Для «{request.text}» в отчёте указано «{item.text}». Различается статус выполнения.",
                    item.refs,
                )
            if not (request.denied or item.denied):
                confirmed.update(
                    (request.action, request.objects, code)
                    for code in request.codes & item.codes
                )
                evidence.extend(item.refs)
                if request.codes <= item.codes:
                    matches.append(j)
        if len(matches) == 1:
            positions.extend(matches)
    if edges and len(planned) == len(set(positions)) == len(
        PARALLEL.split(left.description)
    ):
        matched = [reported[j] for j in positions]
        replies = list(dict.fromkeys(item.sentence for item in matched))
        if issue := order_issue(edges, matched, positions, replies):
            return (*issue, evidence)
    if multiple:
        required = {
            (item.action, item.objects, code) for item in planned for code in item.codes
        }
        missing = left.codes - {code for _, _, code in confirmed}
        missing = missing.union(code for _, _, code in required - confirmed)
        if missing:
            ids = ", ".join(sorted(missing)).upper()
            return (
                "manual",
                f"Не подтверждены действия для идентификаторов {ids}.",
                [ref for item in reported for ref in item.refs],
            )
        return "covered", "", evidence
    return None


def table_readings(work):
    """Keep the original values and compare only within a named property."""
    readings = defaultdict(list)
    for title, title_ref, value, ref in work.attributes:
        label = normalize(title)
        role, dimension = column_role(label)
        if (
            REFERENCE_COLUMN.search(label)
            or role in {"price", "amount", "money", "invalid"}
            or dimension == "hours"
            or not re.search(r"\d", value)
        ):
            continue
        # A bare number is evidence only if the column supplies a unit or the
        # matching field on the other side is explicitly dimensioned.
        reading = value if measurement_scope_issue(value, "") == "manual" else None
        if number := NUMBER.match(value):
            unit = re.search(r"(?:^|[, (\[]+)([^, ()\[\]]+)[)\]]?$", title)
            if (
                unit
                and measurement_scope_issue(implied := f"{number[0]} {unit[1]}", "")
                == "manual"
            ):
                label = normalize(title[: unit.start()])
                if number.end() == len(value):
                    reading = implied
                elif measurement_scope_issue(implied, value) == "manual":
                    # The column and cell disagree even before comparing documents.
                    reading = ""
        readings[label].append((reading, f"«{title}» — «{value}»", title_ref, ref))
    return readings


def compare_readings(result, left, right, refs, message):
    expected, actual = table_readings(left), table_readings(right)
    rows = []
    issues = []
    for label in dict.fromkeys([*expected, *actual]):
        planned, reported = expected[label], actual[label]
        cells = planned + reported
        if all(value is None for value, *_ in cells):
            continue
        rows.extend(cells)
        if (
            len(planned) != 1
            or len(reported) != 1
            or not planned[0][0]
            or not reported[0][0]
            or measurement_scope_issue(planned[0][0], reported[0][0]) == "manual"
        ):
            issues.extend(cells)
    selected = issues or rows
    if issues:
        # Price, dates and identifiers have their own comparisons and evidence.
        refs = [work.quote[1] if work.quote else work.refs[0] for work in (left, right)]
    sources = list(
        dict.fromkeys(
            [*refs, *(ref for _, _, header, cell in selected for ref in (header, cell))]
        )
    )
    if selected:
        quotes = ", ".join(quote for _, quote, _, _ in selected)
        message += f" Значения в таблицах - {quotes}."
    if issues:
        finding(
            result,
            "task_scope",
            "manual",
            message + " Совпадение величин по столбцам не подтверждено.",
            sources,
            "Сверить значения и единицы измерения в указанных ячейках.",
        )
    else:
        result.compare("task_scope", "covered", message, sources)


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
        if conflict := condition_conflict(left, right):
            explanation, sources = conflict
            result.conflict(
                "task_scope",
                explanation,
                sources,
                "Сверить состав результата и условия отбора с заданием.",
            )
            return
        attribute = attribute_status(left, right)
        if attribute == "match":
            attribute = "manual"
        if same_number(left, right) and WITH.search(left.description):
            for quote, ref in right.details:
                status = attribute_status(left, Work(normalize(quote), (ref,), "prose"))
                if status:
                    refs = list(dict.fromkeys([*refs, ref]))
                    message += f" В отчёте также сказано «{quote.strip(' .')}»."
                    if status == "conflict" or not attribute:
                        attribute = status
        if attribute == "conflict":
            result.conflict(
                "task_scope",
                message + " Состав объекта противоречит требованию.",
                refs,
                "Сверить состав объекта по указанным источникам.",
            )
            return
        if issue := incomplete_evidence(left, right):
            kind, excerpt, sources = issue
            planned_excerpt, plan_source = left.quote or (
                left.description,
                left.refs[0],
            )
            reported = (
                f"для работы {label(right, right.quote[0])}"
                if right.status_quote and right.quote
                else "по этой работе"
            )
            evidence = [plan_source]
            if left.qualifiers:
                evidence.extend(left.refs)
            if right.qualifiers or right.status_quote:
                evidence.extend(right.refs)
            evidence.extend(sources)
            finding(
                result,
                "task_scope",
                kind,
                f"Требование по работе {label(left, planned_excerpt)}. "
                f"В отчёте {reported} сказано «{excerpt.strip().rstrip('.')}»."
                + (" Полное выполнение не подтверждено." if kind == "manual" else ""),
                list(dict.fromkeys(evidence)),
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
        detail = numbered_predicates(left, right)
        if detail:
            kind, reason, additional = detail
            refs = list(dict.fromkeys([*refs, *additional]))
            if kind == "conflict":
                result.conflict(
                    "task_scope",
                    message + " " + reason,
                    refs,
                    "Сверить выполнение указанной операции.",
                )
                return
        if attribute == "manual":
            scope_review(
                reviews,
                left,
                message,
                "Сообщение о детали не подтверждает все требования к основному объекту.",
                refs,
            )
        elif detail and detail[0] == "manual":
            scope_review(reviews, left, message, detail[1], refs)
        elif reason := scope_uncertainty(left, right, check_partial=True):
            scope_review(reviews, left, message, reason, refs)
        elif (
            allow_coverage
            and attribute != "defer"
            and not left.denied
            and similar_work(left, right)
            and supports_scope(left, right)
        ):
            source = left.quote[0] if left.quote else left.description
            report = right.quote[0] if right.quote else right.description
            original = f"Исходная работа {label(left, source)}, в отчёте {label(right, report)}."
            if word_counts(left.description) and different_count_context(
                source, claim(right.description, right.refs, "report")
            ):
                emit(
                    result,
                    "task_scope",
                    "manual",
                    original + " " + COUNT_SCOPE_REASON,
                    refs,
                    report,
                )
            elif not review_measurements(result, source, report, refs, original):
                if left.attributes or right.attributes:
                    compare_readings(result, left, right, refs, original)
                else:
                    result.compare("task_scope", "covered", message, refs)
    if left.denied or right.status or opposed(left, right):
        return
    for name in FIELDS:
        expected = getattr(left, name)
        actual = (
            right.completed
            if name == "deadline" and right.completed.refs
            else getattr(right, name)
        )
        latest = name == "deadline" and actual is right.completed
        compare_value(result, name, expected, actual, left, right, seen, latest=latest)


def can_infer_absence(document):
    return bool(
        document and document.fragments and not document.unverified_raster_pages
    )


def has_numbered(works):
    return any(work.number and work.style != "position" for work in works)


def compare_unmatched(
    result, unmatched, unpaired, all_counterparts, other_document, *, extra=False
):
    mentions = None
    for work in unmatched:
        if work.denied or extra and work.status:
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
        if not related and clearer_ordinal and other_document:
            candidates = [
                item
                for item in unpaired
                if not (work.codes or item.codes or item.number or item.status)
                and not opposed(work, item)
                and derived_result(work.description, item.description)
            ]
            if candidates:
                quotes = ", ".join(
                    label(item, item.quote[0] if item.quote else None)
                    for item in candidates
                )
                finding(
                    result,
                    "task_scope",
                    "manual",
                    f"Для работы {label(work)} найден возможный результат {quotes}. Требуется сверить предмет действия.",
                    work_refs(work, *candidates),
                    "Сопоставить предмет и результат работы с исходной позицией.",
                )
                continue
            # A noun phrase without a recognized predicate is evidence of a
            # mention, but cannot by itself confirm performance.
            if mentions is None:
                mentions = [
                    item
                    for line, ref in logical_lines(other_document)
                    for text in work_sentences(line, other_document.role)
                    if not (
                        item := Work(description_of(normalize(text)), (ref,), "prose")
                    ).actions
                ]
            related = [
                item
                for item in mentions
                if related_work(work, item) and not different_identity(work, item)
            ]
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


def check_application_ref(result, application, specification, report):
    groups, disputed, different = result.reference_groups(
        "application_ref",
        "Номер заявки",
        {"заявка": application, "ТЗ": specification, "отчёт": report},
    )
    if len(groups) < 2 or (disputed and not different):
        return
    if different:
        groups = {role: g for role, g in groups.items() if role in different}
    if all(g.single for g in groups.values()):
        if len({g.single.value for g in groups.values()}) > 1:
            native = {
                g.single.value
                for g in groups.values()
                if g.single.refs[-1] not in result.ocr_refs
            }
            groups = {
                role: g
                for role, g in groups.items()
                if g.single.value not in native
                or g.single.refs[-1] not in result.ocr_refs
            }
        if not different and result.review_ocr_reference(
            "application_ref", "Номер заявки", [g.single for g in groups.values()]
        ):
            return
    if (
        different
        and "заявка" in groups
        and "ТЗ" in groups
        and (groups["заявка"].numbers.keys() == groups["ТЗ"].numbers.keys())
    ):
        preferred = result.number_proofs(groups, ("заявка", "ТЗ"))
        if preferred == groups["заявка"].numbers:
            del groups["ТЗ"]
        elif preferred == groups["ТЗ"].numbers:
            del groups["заявка"]
    refs = refs_for(*(g.support for g in groups.values()))
    if len(refs) < 2:
        return
    message = (
        "Номер заявки. "
        + ", ".join(
            f"{role} - {' / '.join(sorted(number.upper() for number in group.numbers))}"
            for role, group in groups.items()
        )
        + "."
    )
    if different:
        result.conflict(
            "application_ref",
            message,
            refs,
            "Сверить номер заявки в указанных документах.",
        )
    elif all(g.single for g in groups.values()):
        if report:
            result.compare(
                "application_ref",
                "covered",
                message,
                refs_for(*(g.coverage for g in groups.values())),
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
        if not completed or work.status:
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
            # A status in an event column describes the event, not the attachment.
            if not complete_title or completion_issue(line.partition("|")[0]):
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
                if pattern.search(record) and not completion_issue(
                    record.partition("|")[0]
                ):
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


def different_subject(left, right):
    return bool(
        different_identity(left, right)
        or left.actions
        and right.actions
        and left.actions.isdisjoint(right.actions)
        or left.objects
        and right.objects
        and left.objects.isdisjoint(right.objects)
    )


def attribute_status(left, right):
    """Distinguish a predicate about a component from one about its host."""
    if (
        left.denied
        or not (
            WITH.search(left.description) or LOCATIVE.search(" " + right.description)
        )
        or different_identity(left, right)
    ):
        return None
    plan = claim(left.description, left.refs, "specification")
    fact = claim(right.description, right.refs, "report")
    if not plan or not fact or plan.action != fact.action:
        return None
    if plan.objects == fact.objects:
        if fact.review_polarity and any(
            key.startswith("условие ") for key, _, _ in differences(plan, fact)
        ):
            # Prose is reconciled with a possible second plan source downstream.
            return "defer" if left.style == right.style == "prose" else "conflict"
    elif fact.context and plan.objects.isdisjoint(fact.objects):
        keys = {"условие " + word for word in fact.objects}
        signs = {value for key, value in plan.conditions if key in keys}
        if plan.objects == fact.context:
            if (
                len(signs) == len(fact.objects) == 1
                and fact.review_polarity is not None
            ):
                return (
                    "conflict" if ("без" in signs) == fact.review_polarity else "match"
                )
            return "manual"
        if signs:
            return "manual"
    return None


def incomplete_evidence(left, right):
    if left.denied:
        return None
    if right.status:
        if attribute_status(left, right):
            return None
        quote, ref = (
            right.status_quote or right.quote or (right.description, right.refs[0])
        )
        if different_subject(left, right) and not standalone_status(right.description):
            return "manual", quote, (ref,)
        return right.status, quote, (ref,)
    for quote, sources in wrapped_statements(
        right.details, permissions=True, join_lowercase=False
    ):
        text = normalize(quote)
        if status := completion_issue(text):
            detail = Work(text, sources, "prose")
            if attribute_status(left, detail):
                continue
            if not different_subject(left, detail) and (
                left.actions & detail.actions or left.objects & detail.objects
            ):
                return status, quote, sources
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
DESTINATION = re.compile(r"\bк\s+")
EDIT_GRANTED = re.compile(
    rf"\b(?:{RIGHT}|доступ\w*|{PERMIT})\b[^.!?]*\b{EDIT_ACTION}\b"
    rf"|\b{EDIT_ACTION}\b[^.!?]*\b{PERMIT}\b"
)
ACCESS_RECIPIENT = re.compile(
    rf"(?:^\s*(?:(?:[а-я]+(?:ть|ти)|{PROHIBIT}) )?|{GRANT_RESULT.pattern} )"
    r"([а-я-]+(?:ам|ям))\b"
)
ACCESS_CONTEXT = re.compile(rf"\b(?:доступ\w*|{RIGHT}|{EDIT_ACTION}|чтени\w*)\b")
GRANTED_NOUN = re.compile(
    r"(?:[а-я-]+(?:ые|ие|ое|ее|ый|ий|ой) )?(?:прав[ао]|правом|правами|доступ)\b"
)
ACCESS_BOUNDARY = re.compile(
    rf"\b(?:{GRANT_RESULT.pattern}|{EVENT_RESULT.pattern}|{PROHIBIT}|{EDIT_ACTION}|{RIGHT}|доступ\w*|был[аио]?"
    r"|только|без|не|для|с|в|на)\b"
)
ACCESS_MODIFIER = re.compile(r"(?:ых|их|ые|ие|ого|его|ую|юю|ой|ый|ая|яя|ое|ее)$")


def wrapped_statements(lines, *, permissions=False, join_lowercase=True):
    """Reassemble wrapped clauses while retaining each contributing line."""
    pending = ""
    refs = []
    for text, ref in lines:
        text = text.strip()
        if not text:
            continue
        if pending and (
            pending.endswith((".", "!", "?", ";"))
            or not (join_lowercase and text[0].islower())
            and not (permissions and permission_ending(pending, text))
        ):
            yield pending, tuple(dict.fromkeys(refs))
            pending, refs = "", []
        pending = f"{pending} {text}".lstrip()
        refs.append(ref)
    if pending:
        yield pending, tuple(dict.fromkeys(refs))


@dataclass(frozen=True)
class AccessTarget:
    resource: tuple[str, ...]
    subject: tuple[str, ...] = ()

    def restricts(self, actual):
        if not self.resource or not actual.resource:
            return False
        if self.subject:
            return self == actual
        return self.resource in (actual.resource, actual.subject + actual.resource)


def access_words(text):
    phrase = ACCESS_BOUNDARY.split(text, maxsplit=1)[0]
    return re.findall(r"[\w-]+", phrase)


def access_stems(words):
    stems = []
    for word in words:
        stem = object_stem(re.sub(r"и[июе]$", "ия", word))
        # Genitive plural adjective endings and a fleeting vowel in -ок.
        stems.append(re.sub(r"(?<=[а-я]{3})(?:о(?=к$)|[ыи]х$)", "", stem))
    return tuple(stems)


def access_resource(text):
    if match := re.search(r"\bдоступ\w* к |\bв |^на ", text):
        return access_stems(access_words(text[match.end() :]))
    return ()


def access_target(text, resource):
    edit = re.search(rf"\b{EDIT_ACTION}\b", text)
    if not edit:
        return AccessTarget(resource)
    tail = text[edit.end() :]
    tokens = access_words(tail)
    # Unqualified data means the contents of the resource as a whole.
    if tokens and tokens[0] in {"данные", "данных"}:
        tokens = tokens[1:]
    words = access_stems(tokens)
    head = next(
        (i for i, word in enumerate(tokens) if not ACCESS_MODIFIER.search(word)),
        len(tokens),
    )
    # A local complement can name a different container from the access clause.
    if location := re.search(r"\b(?:в|на) ", tail):
        resource = access_stems(access_words(tail[location.end() :]))
    elif resource and words == resource:
        return AccessTarget(resource)
    elif (
        resource
        and head < len(words) - len(resource)
        and words[-len(resource) :] == resource
    ):
        words = words[: -len(resource)]
    elif head + 1 < len(tokens) and tokens[head + 1].endswith(
        ("а", "я", "ов", "ев", "ей", "и", "ы", "ого", "его", "ой")
    ):
        # A genitive names the parent. Keep the governed noun as well.
        words, resource = words[: head + 1], words[head + 1 :]
    elif words and (
        not resource
        or not tokens[-1].endswith(("ей", "ов", "ий", "ок", "ек", "ых", "ые", "ы", "и"))
    ):
        return AccessTarget(words)
    return AccessTarget(resource, words)


def grants_editing(scope, resource):
    permission = EDIT_GRANTED.search(scope)
    if not permission or READ_ONLY.search(scope):
        return False
    if resource and re.match(r"с прав(?:ом|ами) ", scope):
        return True
    if GRANT_EVENT.match(scope) and (event := EVENT_RESULT.search(scope)):
        return permission_ending(scope[: event.start()].strip(), scope[event.start() :])
    for grant in GRANT_RESULT.finditer(scope):
        if re.fullmatch(PERMIT, grant[0]):
            return True
        # When the predicate comes first, its object must be the permission
        # itself. A review of permissions can also be assigned.
        if grant.start() < permission.start():
            if GRANTED_NOUN.match(scope[grant.end() :].strip()):
                return True
        elif GRANTED_NOUN.match(scope, permission.start()):
            return True
    return False


def access_conditions(work, *, granted):
    """Keep an unqualified permission with its nearest explicit access target."""
    resource, origin = (), ()
    group, group_refs = None, ()
    first = work.quote or (work.description, work.refs[0])
    for text, refs in wrapped_statements([first, *work.details], permissions=True):
        for clause in re.split(rf"[,;]|\s+и\s+(?!{EDIT_ACTION})", normalize(text)):
            scope = clause.strip()
            parties = list(ACCESS_GROUP.finditer(scope))
            if len(parties) > 1 or not parties and not ACCESS_CONTEXT.search(scope):
                group, group_refs, resource, origin = None, (), (), ()
                continue
            previous = group
            if parties:
                party = parties[0]
                if (
                    party[0].startswith("группы ")
                    and not scope[: party.start()].endswith("для ")
                    or granted
                    and party[0].startswith(("группа ", "эта группа "))
                    and GRANT_RESULT.search(scope)
                    and not re.search(r"\b(?:получил[аио]?|наделена)\b", scope)
                ):
                    group, group_refs, resource, origin = None, (), (), ()
                    continue
                if party["name"]:
                    group, group_refs = party["name"].strip('«»"'), refs
                elif not group:
                    continue
                scope = normalize(ACCESS_GROUP.sub(" ", clause))
            elif recipient := ACCESS_RECIPIENT.search(clause):
                group, group_refs = recipient[1], refs
                scope = normalize(
                    clause[: recipient.start(1)] + clause[recipient.end(1) :]
                )
            if previous and previous != group:
                resource, origin = (), ()
            if explicit := access_resource(scope):
                resource, origin = explicit, refs
            if granted:
                if (
                    not grants_editing(scope, resource)
                    or re.search(r"\?|\b(?:без|не|нет|отсутству\w*)\b", clause)
                    or completion_issue(clause)
                ):
                    continue
            elif not READ_ONLY.search(scope) or re.search(
                rf"\bне (?:только|{PROHIBIT})\b", scope
            ):
                continue
            target = access_target(scope, resource)
            yield group, target, clause.strip(" ."), (*group_refs, *origin, *refs)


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
            direction = list(DIRECTION.finditer(clause))
            destination = list(DESTINATION.finditer(clause))
            if len(direction) == len(destination) == 1:
                turn, start = direction[0], destination[0].end()
                target = (
                    clause[start : turn.start()]
                    if start < turn.start()
                    else clause[start:]
                )
                target = re.split(r"\s+долж\w*\s+", target, maxsplit=1)[0].strip(" .:-")
                if target:
                    side = "влево" if "лев" in turn[0] else "вправо"
                    directions[target][side] = ref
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
    if same_number(left, right) and not different_identity(left, right):
        for group, target, limit, sources in access_conditions(left, granted=False):
            for recipient, actual, grant, refs in access_conditions(
                right, granted=True
            ):
                if (group and group != recipient) or not target.restricts(actual):
                    continue
                result.conflict(
                    "task_scope",
                    f"В задаче № {left.number.value.upper()} указано «{limit}», в отчёте «{grant}». Разрешено редактирование при установленном ограничении.",
                    list(
                        dict.fromkeys(
                            [*left.number.refs, *sources, *right.number.refs, *refs]
                        )
                    ),
                    "Сверить выданные права с ограничением в задании.",
                )
                return True
    return False


def check_standalone_deadlines(result, requirements, actual, seen):
    grouped = defaultdict(list)
    for target, deadline in requirements:
        grouped[target, deadline.value].append(deadline)
    for (target, _), fields in grouped.items():
        deadline = replace(fields[0], refs=tuple(refs_for(*fields)))
        evidence = [
            work
            for work in actual
            if work.completed
            and not work.status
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
            compare_value(
                result,
                "deadline",
                deadline,
                work.completed,
                None,
                work,
                seen,
                latest=True,
            )


FILE_FORMAT = r"(csv|xlsx?|tsv|json|xml|pdf|docx|jpe?g|png|mp4)"
EXPORT = re.compile(r"\b(?:выгруз\w*|экспорт\w*)\b")
EXPORT_FORMAT = re.compile(
    rf"\b(?:(?:в формате|формата|формат|в виде) ([a-z][a-z0-9]+)|в {FILE_FORMAT})\b"
)


def export_formats(document):
    if not document:
        return {}
    found = {}
    operations = 0
    for _, parts in groupby(document.fragments, key=lambda part: part.page):
        context = None
        rows = (
            (sentence, part.id)
            for part in parts
            for line in part.text.splitlines()
            for sentence in work_sentences(line, document.role)
        )
        for line, refs in wrapped_statements(rows):
            line = normalize(line)
            operations += len(EXPORT.findall(line))
            if document.role == "report" and (
                completion_issue(line) or re.search(r"\bне\b", line)
            ):
                context = None
                continue
            if operation := EXPORT.search(line):
                line = line.split(",", 1)[0]
                if (
                    operation.start() >= len(line)
                    or document.role == "report"
                    and not (
                        result_predicate(line)
                        or any(
                            KNOWN_PASSIVE.fullmatch(word)
                            for word in re.findall(r"[а-я]+", line)
                        )
                    )
                ):
                    context = None
                    continue
                tail = line[operation.end() :]
                subject = EXPORT_FORMAT.sub("", tail).strip(" .")
                if document.role == "report":
                    subject = " ".join(
                        word
                        for word in subject.split()
                        if not KNOWN_PASSIVE.fullmatch(word)
                    )
                if not subject and KNOWN_PASSIVE.fullmatch(operation[0]):
                    subject = line[: operation.start()]
                objects = Work(subject, refs, "prose").objects
                context = line, refs, objects
                line = tail
            elif context:
                previous, origin, objects = context
                context = None
                if not (
                    re.match(r"^он[аои]?\b", line)
                    or (pronoun := re.match(r"^эт(?:от|а|о|и) (\w+)\b", line))
                    and pronoun[1] in previous.split()
                ):
                    continue
                refs = tuple(dict.fromkeys((*origin, *refs)))
            else:
                continue
            for match in EXPORT_FORMAT.finditer(line):
                found[match[1] or match[2]] = refs, objects
    return found if operations == 1 else {}


def check_deliverables(result, specification, report):
    required_formats = export_formats(specification)
    if len(required_formats) == 1 and report is not None:
        reported_formats = export_formats(report)
        if len(reported_formats) == 1:
            ((wanted, (source, planned)),) = required_formats.items()
            ((found, (evidence, actual)),) = reported_formats.items()
            if planned and actual and planned.isdisjoint(actual):
                return
            message = f"ТЗ требует формат выгрузки {wanted.upper()}, в отчёте указан {found.upper()}."
            if wanted != found:
                result.conflict(
                    "task_scope",
                    message,
                    [*source, *evidence],
                    "Сверить формат файла с заданием.",
                )
            else:
                result.compare("task_scope", "covered", message, [*source, *evidence])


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
        result, planned.applications, required.applications, reported.applications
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
