"""Conservative comparison of unnumbered prose and explicit lists of work."""

import re
from collections import Counter
from dataclasses import dataclass, replace

from .rules_core import normalize
from .rules_tasks import OPPOSITE
from .rules_tasks_extract import (
    ACTION_PATTERN,
    ACTIONS,
    COMPLETED,
    HEADING,
    NOT_WORK,
    PAST_OR_PLAN,
    STOP_WORDS,
    TASK_DATE,
    TASK_HEAD,
    description_of,
    object_stem,
    read_works,
)

WORD = re.compile(r"[а-яa-z0-9]+(?:-[а-яa-z0-9]+)*")
PARALLEL = re.compile(
    r"[,;]\s+|\s+(?:а также|затем|после чего|после того как|но|а|и)\s+"
)
SENTENCES = re.compile(r"(?<!\bг)(?<=[.!?])\s+(?=[а-яёa-z0-9«])", re.IGNORECASE)
BULLET = re.compile(r"^[-•]\s+")
BULLET_LINE = re.compile(r"\n(?=\s*[-•]\s+)")
REQUEST_VERB = re.compile(r"[а-я]{3,}(?:ить|ать|ять|еть|уть|оть|ти|чь)$")
ACTIVE_PAST = re.compile(r"[а-я]{4,}[аияы]л[аио]?$")
KNOWN_PAST = re.compile(r"[а-я]{3,}[аеияы]л[аио]?$")
REPORTED_VERB = re.compile(r"[а-я]{3,}(?:ирован|ован|лен)[аоы]?$")
KNOWN_PASSIVE = re.compile(r"[а-я]{3,}[аея]н[аоы]?$")
VERB_END = re.compile(
    r"(?:ить|ать|ять|еть|уть|оть|лен[аоы]?|[аея]н[аоы]?|[аеияы]л[аио]?|к[аиу])$"
)
BUDGET_ACTION = re.compile(r"[а-я]{3,}овк[аиу]$")
NEGATION = re.compile(r"\bне\s+(?:(?:был[аио]?|были)\s+)?$")
PROHIBITION = r"(?:нельзя|запрещен[аоы]?|не допускается)"
PROHIBITED = re.compile(rf"\b{PROHIBITION}\s+$")
DOUBLE_NEGATION = re.compile(
    rf"\b(?:{PROHIBITION}\s+не|не\s+{PROHIBITION}|не\s+не)\s+$"
)
INLINE_EXTRA = re.compile(
    r"^(?:также\s+)?(?:дополнительно\s+|сверх\s+(?:плана|заказа|задания)\s+)"
)
UNCERTAIN = re.compile(
    r"\b(?:возможно|вероятно|может|планируется|предполагается|при условии|в случае|если|либо|или)\b"
)
AUXILIARY = re.compile(r"\b(?:чтобы|для)\s+[а-я]+")
LOCATIVE = re.compile(r"\s+(?:в|во|на|при|возле|около|у|после)\s+")
ADJECTIVE_END = re.compile(r"(?:ых|их)$")
FLEETING_VOWEL = re.compile(r"(?<=[бвгджзклмнпрстфхцчшщ])[ое](?=к$)")
ORDINAL_ROOTS = (
    "перв",
    "втор",
    "трет",
    "четверт",
    "пят",
    "шест",
    "седьм",
    "восьм",
    "девят",
    "десят",
    "одиннадцат",
    "двенадцат",
    "тринадцат",
    "четырнадцат",
    "пятнадцат",
    "шестнадцат",
    "семнадцат",
    "восемнадцат",
    "девятнадцат",
    "двадцат",
)
ORDINAL = re.compile(
    rf"\b(?:(?P<word>{'|'.join(ORDINAL_ROOTS)})ь?(?:ый|ой|ий|ом|ем|ой|ого|его|ому|ему|ую|я|е|ая|ое|юю)"
    r"|(?P<number>[0-9]+)-(?:й|м|ом|го|я|е))\s+(?P<head>[а-я]+)\b"
)
IDENTIFIER = re.compile(
    r"\b(?P<head>[а-я]+)\s*№\s*(?P<value>[a-zа-я0-9]+(?:[-./][a-zа-я0-9]+)*)"
)
WITH = re.compile(r"\b(?P<sign>с|со|без)\s+(?P<head>[а-я]{3,})\b")
GRAMMAR = {
    "просим",
    "необходимо",
    "нужно",
    "следует",
    "требуется",
    "выполнить",
    "провести",
    "производить",
    "осуществить",
    "включая",
    "все",
    "следующие",
    "не",
    "также",
}


@dataclass(frozen=True)
class Claim:
    text: str
    refs: tuple[str, ...]
    action: str
    objects: frozenset[str]
    conditions: tuple[tuple[str, str], ...]
    denied: bool = False
    extra: bool = False
    uncertain: bool = False
    group: tuple[str, ...] = ()
    review_polarity: bool | None = None


def stem(word):
    if len(word) <= 4:
        return word
    reduced = FLEETING_VOWEL.sub("", ADJECTIVE_END.sub("", word))
    if reduced != word:
        return reduced
    candidate = object_stem(word)
    return candidate if len(candidate) >= 4 else word.rstrip("аяуыиеюо")


def stems(text):
    return frozenset(
        stem(word)
        for word in WORD.findall(text)
        if word not in STOP_WORDS and word not in GRAMMAR and not word.isdecimal()
    )


def constraints(text):
    values = []
    for match in ORDINAL.finditer(text):
        value = match["number"] or str(ORDINAL_ROOTS.index(match["word"]) + 1)
        values.append(
            (
                "порядок " + stem(match["head"]),
                value.lstrip("0") or "0",
            )
        )
    for match in IDENTIFIER.finditer(text):
        values.append(("номер " + stem(match["head"]), match["value"]))
    for match in WITH.finditer(text):
        values.append(
            (
                "условие " + stem(match["head"]),
                "без" if match["sign"] == "без" else "с",
            )
        )
    body = WITH.sub(" ", IDENTIFIER.sub(r"\g<head>", ORDINAL.sub(r"\g<head>", text)))
    return tuple(values), body


def actions_of(text, role):
    pattern = {"report": REPORTED_VERB, "budget": BUDGET_ACTION}.get(role, REQUEST_VERB)
    matches = [
        match
        for match in WORD.finditer(text)
        if match[0] not in GRAMMAR
        and not COMPLETED.fullmatch(match[0])
        and (
            pattern.fullmatch(match[0])
            or role == "report"
            and ACTIVE_PAST.fullmatch(match[0])
            or role == "report"
            and ACTION_PATTERN.fullmatch(match[0])
            and (KNOWN_PAST.fullmatch(match[0]) or KNOWN_PASSIVE.fullmatch(match[0]))
            or role == "report"
            and ACTION_PATTERN.fullmatch(match[0])
            and COMPLETED.search(text)
        )
    ]
    if not matches and role != "report":
        matches = list(ACTION_PATTERN.finditer(text))
    return matches


def passive_form(token):
    return bool(
        REPORTED_VERB.fullmatch(token)
        or ACTION_PATTERN.fullmatch(token)
        and KNOWN_PASSIVE.fullmatch(token)
    )


def claim(text, refs, role, inherited=None):
    plain = normalize(text)
    marker = INLINE_EXTRA.match(plain)
    if marker:
        plain = plain[marker.end() :]
    actions = actions_of(plain, role)
    review_polarity = None
    uncertain = bool(UNCERTAIN.search(plain))
    if len(actions) == 1:
        (match,) = actions
        known = ACTION_PATTERN.fullmatch(match[0])
        name = known.lastgroup if known else VERB_END.sub("", match[0])
        before, after = plain[: match.start()], plain[match.end() :]
        prefixes = [
            before,
            *(plain[: status.start()] for status in COMPLETED.finditer(plain)),
        ]
        denied = any(NEGATION.search(prefix) for prefix in prefixes)
        prohibited = any(PROHIBITED.search(prefix) for prefix in prefixes)
        double = any(DOUBLE_NEGATION.search(prefix) for prefix in prefixes)
        if not (uncertain or double):
            review_polarity = not (denied or prohibited)
        # Modal prohibitions and double negation are only used for tentative review.
        uncertain = uncertain or prohibited or double
        values, _ = constraints(plain)
        passive = role == "report" and passive_form(match[0])
        body = before if passive and stems(TASK_DATE.sub(" ", before)) else after
    elif inherited and not PAST_OR_PLAN.search(plain) and not re.search(r"\d|№", plain):
        name, denied = inherited.action, inherited.denied
        body = plain
        values, _ = constraints(plain)
    elif role == "budget" and not actions:
        name, denied = "", False
        body = plain
        values, _ = constraints(plain)
    else:
        return None
    _, body = constraints(COMPLETED.sub(" ", TASK_DATE.sub(" ", body)))
    body = LOCATIVE.split(body.strip(), maxsplit=1)[0]
    objects = stems(body)
    if not objects:
        return None
    return Claim(
        text,
        refs,
        name,
        objects,
        values,
        denied,
        bool(marker) and not AUXILIARY.search(plain),
        uncertain,
        review_polarity=review_polarity,
    )


def local_claims(part, refs, role, inherited):
    """Keep local candidates even when adjacent predicates cannot be separated safely."""
    if item := claim(part, refs, role, inherited):
        return [item]
    text = normalize(part)
    verbs = actions_of(text, role)
    output = []
    for index, verb in enumerate(verbs):
        start = verbs[index - 1].end() if index else 0
        end = verbs[index + 1].start() if index + 1 < len(verbs) else len(text)
        if role == "report" and passive_form(verb[0]):
            end = verb.end()
        else:
            start = verb.start()
        if item := claim(text[start:end].strip(), refs, role):
            output.append(replace(item, uncertain=True, review_polarity=None))
    return output if len(verbs) > 1 else []


def paragraphs(document):
    """Join physical PDF lines and retain the contributing fragment IDs."""
    pending = ""
    refs = ()
    page = None
    for part in document.fragments:
        if part.cells:
            continue
        physical = part.text
        if document.role == "report":
            physical = re.sub(r"(?<=[а-я])[-‐\u00ad]\s*\n\s*(?=[а-я])", "", physical)
        for block in BULLET_LINE.split(physical):
            text = " ".join(block.split())
            if not text:
                continue
            if (
                document.role == "report"
                and pending
                and not BULLET.match(pending)
                and page == part.page
                and text[0].islower()
                and (pending.endswith("-") or pending[-1] not in ".!?;:")
            ):
                pending = (
                    pending[:-1] + text
                    if pending.endswith("-")
                    else pending + " " + text
                )
                refs += (part.id,)
            else:
                if pending:
                    yield pending, refs
                pending, refs, page = text, (part.id,), part.page
    if pending:
        yield pending, refs


def extract(document):
    if document is None:
        return []
    numbered = {
        ref for work in read_works(document).works if work.number for ref in work.refs
    }
    output = []
    bullet_group = ()
    list_verb = ""
    heading_refs = ()
    for paragraph, refs in paragraphs(document):
        bullet = BULLET.match(paragraph)
        if bullet:
            bullet_group = bullet_group or (*refs, "bullet")
            paragraph = paragraph[bullet.end() :]
            if list_verb and not actions_of(normalize(paragraph), document.role):
                paragraph = f"{list_verb} {paragraph}"
                refs = tuple(dict.fromkeys([*heading_refs, *refs]))
        else:
            bullet_group, list_verb, heading_refs = (), "", ()
        prefix = TASK_HEAD.fullmatch(paragraph)
        if numbered.intersection(refs) or prefix and not prefix["unnumbered"]:
            continue
        paragraph = prefix["unnumbered"] if prefix else paragraph
        plain = normalize(paragraph)
        if not bullet and plain.endswith(":"):
            verbs = actions_of(plain[:-1], document.role)
            if len(verbs) == 1 and not stems(
                plain[: verbs[0].start()] + plain[verbs[0].end() :]
            ):
                list_verb, heading_refs = verbs[0][0], refs
                bullet_group = (*refs, "bullet")
                continue
        if HEADING.fullmatch(plain) or (
            NOT_WORK.match(plain) and not actions_of(plain, document.role)
        ):
            continue
        for index, sentence in enumerate(SENTENCES.split(paragraph)):
            sentence = sentence.strip(" .!?;")
            uncertain = bool(UNCERTAIN.search(normalize(sentence)))
            chunks = PARALLEL.split(sentence)
            group = (*refs, str(index))
            introduction, colon, content = chunks[0].partition(":")
            verbs = actions_of(normalize(introduction), document.role) if colon else []
            if len(verbs) == 1 and not stems(
                introduction[: verbs[0].start()] + introduction[verbs[0].end() :]
            ):
                verb = verbs[0][0]
                chunks[0] = f"{verb} {content.strip()}"
            elif colon and document.role == "report":
                chunks[0] = content.strip()
            items = []
            exhaustive = len(chunks) > 1
            for part in chunks:
                found = local_claims(
                    part, refs, document.role, items[0] if items else None
                )
                exhaustive = exhaustive and len(found) == 1
                items.extend(found)
            # Do not let an uncertain split turn prose into a closed list.
            output.extend(
                replace(
                    item,
                    uncertain=item.uncertain or uncertain,
                    review_polarity=None if uncertain else item.review_polarity,
                    group=(bullet_group if bullet else group if exhaustive else ())
                    if not uncertain
                    else (),
                )
                for item in items
            )
    return output


def budget_claims(budget):
    if budget is None:
        return []
    output = []
    for entry in budget.entries:
        source = next(
            (
                cell.id
                for cell in entry.row.cells
                if normalize(cell.text) == normalize(entry.name)
            ),
            entry.row.id,
        )
        if item := claim(entry.name, (source,), "budget"):
            output.append(item)
    return output


def source_ids(*items):
    return list(dict.fromkeys(ref for item in items for ref in item.refs))


def distinct(items):
    positions = {}
    for item in items:
        key = (
            item.action,
            item.objects,
            item.conditions,
            item.denied,
            item.extra,
            item.review_polarity,
        )
        previous = positions.get(key)
        positions[key] = (
            replace(
                previous,
                refs=tuple(source_ids(previous, item)),
                group=previous.group or item.group,
            )
            if previous
            else item
        )
    return list(positions.values())


def differences(left, right):
    left_values = Counter(key for key, _ in left.conditions)
    right_values = Counter(key for key, _ in right.conditions)
    return [
        (key, value, other)
        for key, value in left.conditions
        for other_key, other in right.conditions
        if key == other_key
        and value != other
        and left_values[key] == right_values[key] == 1
    ]


def remove_superseded_coverage(result, refs, planned_quote, report_quote):
    # Both excerpts distinguish multiple work items recorded in the same paragraphs.
    excerpts = tuple(
        description_of(normalize(text)) for text in (planned_quote, report_quote)
    )
    if not all(excerpts):
        return
    sources = set(refs)
    before = len(result.comparisons)
    result.comparisons[:] = [
        item
        for item in result.comparisons
        if not (
            item["code"] == "task_scope"
            and item["verdict"] == "covered"
            and (
                (covered_sources := {item["source"], *item["evidence"]}) <= sources
                or sources <= covered_sources
            )
            and all(
                f"«{excerpt}»" in normalize(item["explanation"]) for excerpt in excerpts
            )
        )
    ]
    removed = before - len(result.comparisons)
    if removed:
        counts = result.checks["task_scope"]
        counts["passed"] -= removed
        if not counts["passed"]:
            del counts["passed"]


def emit(result, code, kind, message, refs, quote):
    for old in result.findings:
        if (
            old["code"] == code
            and old["type"] == kind
            and set(refs) <= set(old["sources"])
            and normalize(quote) in normalize(old["explanation"])
        ):
            return
    result.compare(code, kind, message, refs)
    result.finding(
        code,
        kind,
        message,
        refs,
        "Сверить формулировки и объём работ по указанным источникам.",
    )


def opposite(left, right):
    return left.action != right.action and any(
        {left.action, right.action} == pair for pair in OPPOSITE
    )


def polarity_disagrees(left, right):
    return {left.review_polarity, right.review_polarity} == {False, True}


def potential_polarity_mismatch(left, right):
    if not polarity_disagrees(left, right):
        return False
    shared = len(left.objects & right.objects)
    widest = max(len(left.objects), len(right.objects))
    if left.action == right.action:
        return shared > 0 and shared * 2 >= widest
    # Distinct known actions are separate checks. An unrecognized wording needs
    # several matching object details before we ask anyone to compare it.
    return (
        not (left.action in ACTIONS and right.action in ACTIONS)
        and shared >= 2
        and shared * 3 >= widest * 2
    )


def anchor_score(left, right, frequencies):
    """Require a distinguishing object in the grammatical window of the action."""
    shared = left.objects & right.objects
    if not shared or not (
        left.action == right.action or not left.action or opposite(left, right)
    ):
        return None
    if left.objects != right.objects and not (
        len(shared) >= 2
        and left.objects <= right.objects
        and len(shared) * 2 > len(right.objects)
        and any(frequencies[word] == 1 for word in shared)
    ):
        return None
    return (
        left.objects == right.objects,
        len(set(left.conditions) & set(right.conditions)),
    )


def report_mentions(report, claim, siblings):
    """Find mentions that distinguish the item from the rest of its own list."""
    distinctive = claim.objects.difference(*(item.objects for item in siblings))
    return list(
        dict.fromkeys(
            ref
            for text, refs in paragraphs(report)
            for sentence in SENTENCES.split(normalize(text))
            if (words := stems(sentence)) & distinctive
            or len(claim.objects) >= 2
            and claim.objects <= words
            for ref in refs
        )
    )


def check_narrative(result, budget, documents):
    """Run after task rules. Only explicit, uniquely grounded claims become findings."""
    report = documents.get("report")
    planned = distinct(
        [
            *extract(documents.get("specification")),
            *extract(documents.get("application")),
            *budget_claims(budget),
        ]
    )
    actual = distinct(extract(report))
    if not planned or not actual:
        return

    frequencies = Counter(word for item in planned for word in item.objects)
    candidates = []
    for left in planned:
        ranked = {
            j: score
            for j, right in enumerate(actual)
            if (score := anchor_score(left, right, frequencies)) is not None
        }
        best = max(ranked.values(), default=None)
        candidates.append([j for j, score in ranked.items() if score == best])
    usage = Counter(j for choices in candidates for j in choices)
    paired = {
        i: choices[0]
        for i, choices in enumerate(candidates)
        if len(choices) == 1 and usage[choices[0]] == 1
    }
    confirmed = set()
    used = set(paired.values())
    isolated_conflicts = set()
    for i, choices in enumerate(candidates):
        if i in paired or planned[i].uncertain or not planned[i].action:
            continue
        left = planned[i]
        adverse = [
            j
            for j in choices
            if usage[j] == 1
            and not actual[j].uncertain
            and (left.denied != actual[j].denied or opposite(left, actual[j]))
        ]
        if adverse:
            proof = [actual[j] for j in adverse]
            for item in proof:
                remove_superseded_coverage(
                    result, source_ids(left, item), left.text, item.text
                )
            emit(
                result,
                "task_scope",
                "conflict",
                f"Исходное требование «{left.text}», в отчёте есть несовместимое утверждение «{proof[0].text}».",
                source_ids(left, *proof),
                proof[0].text,
            )
            isolated_conflicts.add(i)
            used.update(adverse)
    for i, j in paired.items():
        left, right = planned[i], actual[j]
        changes = differences(left, right)
        if (
            left.action
            and not (left.uncertain or right.uncertain)
            and (left.denied != right.denied or changes or opposite(left, right))
        ):
            refs = source_ids(left, right)
            remove_superseded_coverage(result, refs, left.text, right.text)
            reason = (
                "В отчёте изменён статус выполнения."
                if left.denied != right.denied
                else "В отчёте указано противоположное действие."
                if opposite(left, right)
                else (
                    "Различаются условия: "
                    + "; ".join(
                        f"{key} — «{before}» и «{after}»"
                        for key, before, after in changes
                    )
                    + "."
                )
            )
            emit(
                result,
                "task_scope",
                "conflict",
                f"Исходное требование «{left.text}», отчёт «{right.text}». {reason}",
                refs,
                right.text,
            )
        elif not (
            left.uncertain or right.uncertain or left.denied or right.denied
        ) and (set(left.conditions) <= set(right.conditions)):
            confirmed.add(i)
        elif not (
            left.denied
            and right.denied
            or left.review_polarity is False
            and right.review_polarity is False
        ):
            refs = source_ids(left, right)
            if polarity_disagrees(left, right):
                remove_superseded_coverage(result, refs, left.text, right.text)
            emit(
                result,
                "task_scope",
                "manual",
                f"По «{left.text}» и «{right.text}» нельзя однозначно сверить условия или статус.",
                refs,
                right.text,
            )

    readable = not report.unverified_raster_pages
    found_mentions = set()
    for i, left in enumerate(planned):
        if (
            i in paired
            or i in isolated_conflicts
            or left.denied
            or left.uncertain
            or not left.group
        ):
            continue
        siblings = {
            k for k, item in enumerate(planned) if k != i and item.group == left.group
        }
        ambiguous = any(
            j not in used
            and (
                left.objects & right.objects
                or left.action == right.action
                and not right.extra
            )
            for j, right in enumerate(actual)
        )
        if not (siblings and siblings <= confirmed and not ambiguous):
            continue
        if mentions := report_mentions(report, left, [planned[k] for k in siblings]):
            emit(
                result,
                "task_scope",
                "manual",
                f"Предмет пункта «{left.text}» упомянут в отчёте. "
                "По этому фрагменту не удалось подтвердить, какое действие выполнено.",
                list(dict.fromkeys([*left.refs, *mentions])),
                left.text,
            )
            found_mentions.add(i)
        elif readable:
            proof = [actual[paired[k]] for k in sorted(siblings)]
            emit(
                result,
                "task_missing",
                "missing",
                f"Из исходного перечня не подтверждён пункт «{left.text}». Остальные позиции перечня найдены в отчёте.",
                source_ids(left, *proof),
                left.text,
            )
    for j, right in enumerate(actual):
        if j in used or right.denied or right.uncertain or not right.extra:
            continue
        if not any(
            (not left.action or left.action == right.action)
            and left.objects & right.objects
            for left in planned
        ):
            anchors = [planned[i] for i in sorted(confirmed)] or planned
            emit(
                result,
                "task_extra",
                "conflict",
                f"В отчёте отдельно указана дополнительная работа «{right.text}», для которой нет исходной позиции.",
                source_ids(right, *anchors),
                right.text,
            )

    # A plausible but non-exact pair is useful to the reviewer, never proof of a conflict.
    unpaired = [
        (left, right)
        for i, left in enumerate(planned)
        for j, right in enumerate(actual)
        if i not in paired
        and i not in isolated_conflicts
        and i not in found_mentions
        and j not in used
        and not right.extra
    ]
    polarity_reviews = [
        (left, right)
        for left, right in unpaired
        if potential_polarity_mismatch(left, right)
    ]
    if polarity_reviews:
        for left, right in polarity_reviews:
            remove_superseded_coverage(
                result, source_ids(left, right), left.text, right.text
            )
        left, right = polarity_reviews[0]
        emit(
            result,
            "task_scope",
            "manual",
            f"Возможное расхождение с запретом или отрицанием: «{left.text}» и «{right.text}». "
            "Предметы частично совпадают, но привязка действий неоднозначна.",
            source_ids(*(item for pair in polarity_reviews for item in pair)),
            right.text,
        )
    ambiguous = [
        (left, right)
        for left, right in unpaired
        if left.action == right.action
        and bool(left.objects & right.objects)
        and not (left.review_polarity is False and right.review_polarity is False)
        and not potential_polarity_mismatch(left, right)
    ]
    if ambiguous:
        refs = source_ids(*(item for pair in ambiguous for item in pair))
        left, right = ambiguous[0]
        emit(
            result,
            "task_scope",
            "manual",
            f"Нет однозначной пары для формулировок вроде «{left.text}» и «{right.text}»: "
            "действие совпадает, но уточнения предмета или состав позиций различаются.",
            refs,
            right.text,
        )
