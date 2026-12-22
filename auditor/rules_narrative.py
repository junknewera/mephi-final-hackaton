"""Conservative comparison of unnumbered prose and explicit lists of work."""

import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, replace
from itertools import pairwise

from .qwen_quantities import measurement_scope_issue
from .rules_core import normalize
from .rules_tasks_attachments import FUTURE_DELIVERY
from .rules_tasks_extract import (
    ACTION_MODIFIER,
    ACTION_PATTERN,
    ACTIONS,
    CARDINAL,
    COMPLETED,
    CONDITIONAL,
    COUNT,
    FILE_NOUN,
    HEADING,
    INITIAL_NAME,
    KNOWN_PASSIVE,
    KNOWN_PAST,
    NOT_WORK,
    NUMBER,
    OPPOSITE,
    PAST_OR_PLAN,
    REFERENCE_CONTEXT,
    RELATED_ACTIONS,
    SENTENCE_END,
    SHORT_PASSIVE,
    STOP_WORDS,
    TASK_DATE,
    TASK_HEAD,
    WORK_CODE,
    WORK_DASHES,
    WorkDate,
    action_scope,
    completion_issue,
    counted_delivery,
    customer_supply,
    description_of,
    different_identity,
    document_codes,
    named_people,
    normalize_counts,
    object_stem,
    quantity_issue,
    read_works,
    same_day,
    stage_date,
    standalone_status,
    without_status,
    word_counts,
    work_codes,
)

WORD = re.compile(r"[а-яa-z0-9]+(?:-[а-яa-z0-9]+)*")
SEQUENCE = r"(?:затем|после чего)"
NEXT_STEP = re.compile(rf"^{SEQUENCE}\s+")
FIRST_STEP = re.compile(r"^(?:сначала|вначале)\s+")
COMPARISON = r"как\s+(?:в|во|на|у|из|по)\s+"
PARALLEL = re.compile(
    rf"(?:[,;]\s+|\s+)(?:и\s+)?{SEQUENCE}\s+|[,;](?!\s+{COMPARISON})(?:\s+|(?=[№#]))|\s+(?:а также|после того как|но|а|и)\s+"
)
SENTENCES = re.compile(SENTENCE_END, re.IGNORECASE)
PARTY = re.compile(r"(заказчик|исполнитель)\s*[-:]\s*([^:;.!?]+)")
BULLET = re.compile(r"^[-•]\s+")
BULLET_LINE = re.compile(r"\n(?=\s*[-•]\s+)")
# A plural noun in -ости is not an infinitive in -ти.
REQUEST_VERB = re.compile(
    rf"(?!{CARDINAL}\b)" r"[а-я]{3,}(?:ить|ать|ять|еть|уть|оть|(?<!ос)ти|чь)$"
)
ACTIVE_PAST = re.compile(r"[а-я]{4,}[аияы]л[аио]?$")
SHORT_PAST = re.compile(r"[а-я]{2,}[ияыу]л[аио]?(?= [а-я])")
FREQUENCY = re.compile(r"\b[а-я]+(?:жды|кратно)\b")
NOMINAL_TOTAL = re.compile(r"(?:итог(?:и)?|результат(?:ы)?) ([а-я]+)\s*[-:]\s*(.+)")
INSTRUMENTAL = re.compile(
    r"(?:[а-я]+(?:ой|ей|[ыи]ми?) )+[а-я]+(?:ом|ем|ой|ей|[ая]ми)\b"
)
REPORTED_VERB = re.compile(r"[а-я]{3,}(?:ирован|ован|лен|[жчшщ]ен)[аоы]?$")
# Productive alternation in prefixed verbs ending in -вести.
ALTERNATING_PAST = re.compile(r"([а-я]+в)е(?:л[аио]?|ден[аоы]?)$")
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
AUXILIARY = re.compile(r"\b(?:чтобы|для)\s+[а-я]+")
LOCATIVE = re.compile(r"\s+(?:в|во|на|при|возле|около|у|после)\s+")
PLACE = re.compile(r"\b(?:в|во|на)\s+(?:[а-я-]+(?:ом|ем|ой|ей|ых|их)\s+)?[а-я-]+\b")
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
IDENTIFIER = re.compile(rf"\b(?P<head>[а-я]+)\s*[№#]\s*(?P<value>{NUMBER})(?!\w)")
WITH = re.compile(
    r"\b(?P<sign>с|со|без)\s+(?P<head>[а-я]{3,})\b"
    r"(?:\s+(?P<measure>[0-9]+(?:[.,][0-9]+)?\s+(?:[а-яa-z]+(?:/[а-яa-z]+)?|%))"
    r"(?=$|[\s,;.!?]))?"
)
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
    codes: frozenset[str] = frozenset()
    qualifiers: frozenset[tuple[str, str]] = frozenset()
    measures: frozenset[tuple[str, str]] = frozenset()
    context_codes: frozenset[tuple[str, str]] = frozenset()
    bare_terms: frozenset[str] = frozenset()
    destination: frozenset[str] = frozenset()
    sentence: str = ""
    day: WorkDate | None = None
    context: frozenset[str] = frozenset()
    count_context: frozenset[str] = frozenset()
    comparison: str = ""
    commitment: bool = False
    sentence_index: int | None = None
    total: str = ""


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
    # A quantity can follow a locative preposition outside the object window.
    measures = set(word_counts(text))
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
        # A unit following a named attribute belongs to the condition, even
        # when the passive predicate separates it from the grammatical object.
        if match["measure"]:
            measures.add((stem(match["head"]), match["measure"]))
    body = normalize_counts(text)
    body = WITH.sub(" ", IDENTIFIER.sub(r"\g<head>", ORDINAL.sub(r"\g<head>", body)))
    return tuple(values), frozenset(measures), body


def known_verb(word):
    """Resolve productive consonant alternation only for an existing action."""
    if known := ACTION_PATTERN.fullmatch(word):
        return known
    # Past-tense number and gender endings do not change the infinitive's stem.
    if (past := re.fullmatch(r"([а-я]{2,}[аеияы])л[аио]?", word)) and (
        known := ACTION_PATTERN.fullmatch(past[1] + "ть")
    ):
        return known
    for ending, passive in (("сить", "шен"), ("зить", "жен"), ("тить", "чен")):
        if word.endswith(ending):
            return ACTION_PATTERN.fullmatch(word[: -len(ending)] + passive)
        if match := re.fullmatch(rf"(.+){passive}[аоы]?", word):
            return ACTION_PATTERN.fullmatch(match[1] + ending)
    return None


def infinitive(word):
    return bool(
        REQUEST_VERB.fullmatch(word)
        or word.endswith(("ть", "ти", "чь"))
        and known_verb(word)
    )


def actions_of(text, role):
    if role == "report":
        text = action_scope(text)
    pattern = {"report": REPORTED_VERB, "budget": BUDGET_ACTION}.get(role, REQUEST_VERB)
    matches = [
        match
        for match in WORD.finditer(text)
        if match[0] not in GRAMMAR
        and not COMPLETED.fullmatch(match[0])
        and (
            pattern.fullmatch(match[0])
            or role == "report"
            and (
                ACTIVE_PAST.fullmatch(match[0]) or ALTERNATING_PAST.fullmatch(match[0])
            )
            or role == "report"
            and (
                KNOWN_PAST.fullmatch(match[0])
                or KNOWN_PASSIVE.fullmatch(match[0])
                or SHORT_PASSIVE.fullmatch(match[0])
            )
            and known_verb(match[0])
            or role == "report"
            and ACTION_PATTERN.fullmatch(match[0])
            and COMPLETED.search(text)
            # A completion marker can govern a nominal action at the
            # head of a clause, not a dependent noun of a different result.
            and not stems(COMPLETED.sub("", TASK_DATE.sub("", text[: match.start()])))
        )
    ]
    if not matches and role != "report":
        matches = list(ACTION_PATTERN.finditer(text))
    if role == "report" and len(matches) == 2:
        for noun, verb in (matches, matches[::-1]):
            if not (
                passive_form(verb[0]) and ACTIVE_PAST.fullmatch(noun[0])
            ) or known_verb(noun[0]):
                continue
            if (
                noun.start() == 0
                and not text[noun.end() : verb.start()].strip()
                or any(noun.span() == part.span("head") for part in WITH.finditer(text))
            ):
                return [verb]
            # A neuter noun can look like a past tense verb. Require agreement
            # and a single free subject outside the place phrase.
            if (
                noun[0].endswith("ло")
                and verb[0].endswith("о")
                and not PARALLEL.search(text)
            ):
                rest = text[: verb.start()] + " " + text[verb.end() :]
                if stems(PLACE.sub(" ", COMPLETED.sub(" ", rest))) == {stem(noun[0])}:
                    return [verb]
    return matches


def passive_form(token):
    return bool(
        REPORTED_VERB.fullmatch(token)
        or ALTERNATING_PAST.fullmatch(token)
        and KNOWN_PASSIVE.fullmatch(token)
        or (KNOWN_PASSIVE.fullmatch(token) or SHORT_PASSIVE.fullmatch(token))
        and known_verb(token)
    )


def plural_past(token):
    return token.endswith("ли") and bool(
        ACTIVE_PAST.fullmatch(token)
        or ALTERNATING_PAST.fullmatch(token)
        or known_verb(token)
    )


def count_context_terms(text):
    # A numeric qualifier alone can identify the period or location of a total.
    return stems(text).union(re.findall(r"\b[0-9]+\b", text))


def counted_phrase(before, after):
    """Keep the other argument of a counted predicate outside the object."""
    for body, other in ((after, before), (before, after)):
        counted, *location = LOCATIVE.split(body.strip(), maxsplit=1)
        if COUNT.fullmatch(normalize_counts(counted)) and word_counts(counted):
            context = " ".join((other, *location))
            context = re.sub(r"\b(?:всего|итого)\b", "", COMPLETED.sub("", context))
            return body, count_context_terms(context)
    return None


def claim(text, refs, role, inherited=None, *, coordinated=False, delivery=None):
    plain = normalize(text).translate(WORK_DASHES)
    comparison = re.search(rf",\s+({COMPARISON}.+)$", plain)
    if comparison:
        plain = plain[: comparison.start()]
    if role == "report":
        plain = FIRST_STEP.sub("", NEXT_STEP.sub("", plain))
    if customer_supply(plain):
        return None
    marker = INLINE_EXTRA.match(plain)
    if marker:
        plain = plain[marker.end() :]
    actions = [delivery] if delivery else actions_of(plain, role)
    if (
        role == "report"
        and inherited
        and coordinated
        and not actions
        and (verb := SHORT_PAST.match(plain, 3 if plain.startswith("не ") else 0))
    ):
        actions = [verb]
    refusal = False
    if (
        role == "report"
        and not actions
        and not re.search(r"\bне\b", plain)
        and (refused := re.search(r"\bотказал[аио]?с[ья]\s+", plain))
        and (verb := WORD.match(plain, refused.end()))
        and infinitive(verb[0])
    ):
        refusal = True
        actions = [verb]
    review_polarity = None
    status = completion_issue(plain) if role == "report" else None
    uncertain = status == "manual" or bool(CONDITIONAL.search(plain))
    before = after = ""
    count_context = frozenset()
    if len(actions) == 1:
        (match,) = actions
        known = known_verb(match[0])
        name = (
            known.lastgroup if known and known.lastgroup else VERB_END.sub("", match[0])
        )
        if not known and (alternating := ALTERNATING_PAST.fullmatch(match[0])):
            name = alternating[1] + "ести"
        if delivery:
            name = re.sub(r"(?:ит|ят|им)$", "", name)
        before, after = plain[: match.start()], plain[match.end() :]
        prefixes = [
            before,
            *(plain[: marker.start()] for marker in COMPLETED.finditer(plain)),
        ]
        denied = (
            refusal
            or status == "conflict"
            or any(NEGATION.search(prefix) for prefix in prefixes)
        )
        prohibited = any(PROHIBITED.search(prefix) for prefix in prefixes)
        double = any(DOUBLE_NEGATION.search(prefix) for prefix in prefixes)
        if not (uncertain or double):
            review_polarity = not (denied or prohibited)
        # Modal prohibitions and double negation are only used for tentative review.
        uncertain = uncertain or prohibited or double
        passive = role == "report" and passive_form(match[0])
        before = REFERENCE_CONTEXT.sub(" ", before)
        if denied:
            before = re.sub(r"\b(?:еще|пока)\s+(?=не\b)", "", before)
        fronted = (
            (
                coordinated
                and role in {"application", "specification"}
                and infinitive(match[0])
                or role == "report"
                and plural_past(match[0])
            )
            and not after.strip()
            and not LOCATIVE.match(" " + before)
        )
        if (
            passive
            and INSTRUMENTAL.fullmatch(before.strip())
            and COUNT.fullmatch(normalize_counts(after.strip()))
            and word_counts(after)
        ):
            body, uncertain, review_polarity = after, True, None
            count_context = stems(before)
        elif (
            role == "report"
            and name != "transfer"
            and (counted := counted_phrase(before, after))
        ):
            body, count_context = counted
        elif (
            passive
            and (
                LOCATIVE.match(" " + before)
                or before.strip() in {"всего", "итого"}
                and COUNT.fullmatch(normalize_counts(after.strip()))
            )
            and (
                word_counts(after)
                or LOCATIVE.match(" " + before)
                and re.match(r"\s+[а-я]{3,}\b", after)
                and stems(without_status(after))
            )
            and not word_counts(before)
        ):
            body = after
        elif (
            passive
            and not after.strip()
            and (place := PLACE.match(before))
            and stems(COMPLETED.sub("", before[place.end() :]))
        ):
            body = before[place.end() :]
        elif (
            passive
            and name == "transfer"
            and (
                word_counts(after)
                and re.fullmatch(r"[а-я]+[ую]", before.strip())
                or word_counts(before)
                and re.fullmatch(r"[а-я]+[ую]", after.strip())
            )
        ):
            body = before + after
        else:
            body = (
                before
                if (passive or fronted) and stems(TASK_DATE.sub(" ", before))
                else after
            )
    elif (
        inherited
        and not actions
        and (
            not re.search(r"\d|№", plain)
            or inherited.codes
            and IDENTIFIER.search(plain)
        )
        and (
            not PAST_OR_PLAN.search(plain)
            or coordinated
            and (
                role != "report"
                or not COMPLETED.search(plain)
                and any(
                    passive_form(word) and word.endswith("ы")
                    for word in WORD.findall(normalize(inherited.text))
                )
            )
        )
    ):
        # A suffix resembling a past participle is insufficient to break a
        # noun list governed by one infinitive.
        name, denied = inherited.action, inherited.denied
        body = plain
    elif role == "budget" and not actions:
        name, denied = "", False
        body = plain
    else:
        return None
    if status:
        body = without_status(body)
    # A prepositional reference qualifies the operation. Keep its requirements
    # on the full clause, without treating it as the object of the verb.
    values, measures, _ = constraints(plain)
    if name == "transfer":
        measures = measures.union(
            ("получатель", person) for person in named_people(plain)
        )
        body = INITIAL_NAME.sub(" ", body)
    body = REFERENCE_CONTEXT.sub(" ", body)
    _, _, body = constraints(COMPLETED.sub(" ", TASK_DATE.sub(" ", body)))
    body, *context = LOCATIVE.split(body.strip(), maxsplit=1)
    objects = stems(WORK_CODE.sub(" ", body)) or work_codes(body)
    destination = frozenset()
    codes = work_codes(plain)
    references = document_codes(plain)
    pronoun, _, recipient = body.partition(" ")
    if (
        inherited
        and pronoun in {"его", "ее", "их"}
        and (
            not recipient
            or name == "transfer"
            and re.fullmatch(r"[а-я]+(?:у|ю|ам|ям)", recipient)
        )
    ):
        objects = inherited.objects | stems(recipient)
        values += tuple(
            pair for pair in inherited.conditions if pair[1] in inherited.codes
        )
        codes = codes | inherited.codes
        references = references | inherited.context_codes
        destination = stems(context[0]) if context else stems(recipient)
    # Keep a bare predicate only until the whole coordination is available.
    if not objects and not (
        coordinated
        and len(actions) == 1
        and (
            passive_form(actions[0][0]) or plural_past(actions[0][0])
            if role == "report"
            else infinitive(actions[0][0])
        )
        and not stems(without_status(COMPLETED.sub("", before + " " + after)))
        and not (values or codes or measures or references or re.search(r"\d", plain))
    ):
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
        codes=codes,
        context_codes=references,
        bare_terms=work_codes(body, bare=True),
        destination=destination,
        measures=measures,
        day=stage_date(plain),
        commitment=bool(delivery),
        count_context=count_context,
        comparison=comparison[1] if comparison else "",
        context=stems(TASK_DATE.sub(" ", before + " " + after)) - objects
        if len(actions) == 1 and LOCATIVE.search(" " + plain)
        else frozenset(),
    )


def bind_shared_object(items, role):
    """Resolve ellipsis in either direction without copying a verb's polarity."""
    anchors = [item for item in items if item.objects]
    if len(anchors) != 1 or anchors[0] not in (items[0], items[-1]):
        return anchors
    (anchor,) = anchors
    verbs = actions_of(normalize(anchor.text), role)
    if (
        len(verbs) != 1
        or len(anchor.codes) > 1
        or not (
            passive_form(verbs[0][0]) or plural_past(verbs[0][0])
            if role == "report"
            else infinitive(verbs[0][0])
        )
    ):
        return anchors
    result = []
    for item in items:
        if item.objects:
            result.append(item)
            continue
        uncertain = item.uncertain
        if role == "report":
            remaining = actions_of(normalize(item.text), role)
            if len(remaining) != 1 or plural_past(remaining[0][0]) != plural_past(
                verbs[0][0]
            ):
                return anchors
            (verb,) = remaining
            first, second = verbs[0][0][-1], verb[0][-1]
            if first != second and (first in "аоы" or second in "аоы"):
                uncertain = True
        result.append(
            replace(
                item,
                objects=anchor.objects,
                codes=anchor.codes,
                bare_terms=anchor.bare_terms,
                context_codes=anchor.context_codes,
                conditions=tuple(
                    (key, value)
                    for key, value in anchor.conditions
                    if value in anchor.codes
                ),
                measures=frozenset(
                    pair for pair in anchor.measures if pair[0] in anchor.objects
                ),
                uncertain=uncertain,
                review_polarity=None if uncertain else item.review_polarity,
            )
        )
    return result


def local_claims(part, refs, role, inherited, *, coordinated=False):
    """Keep local candidates even when adjacent predicates cannot be separated safely."""
    if item := claim(part, refs, role, inherited, coordinated=coordinated):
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


def paragraphs(document) -> Iterator[tuple[str, tuple[str, ...]]]:
    """Join physical PDF lines and retain the contributing fragment IDs."""
    pending = ""
    refs: tuple[str, ...] = ()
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


def final_predicate(chunks, refs):
    """A plural passive can govern a preceding list of nominal subjects."""
    last = normalize(chunks[-1])
    verbs = actions_of(last, "report")
    if (
        len(verbs) == 1
        and verbs[0].end() == len(last)
        and verbs[0][0].endswith("ы")
        and passive_form(verbs[0][0])
        and not completion_issue(last)
        and not any(actions_of(normalize(chunk), "report") for chunk in chunks[:-1])
    ):
        return claim(chunks[-1], refs, "report")
    return None


def clause_claims(chunks, refs, role, previous=None, *, antecedent=None):
    """Resolve shared predicates and subjects inside one grammatical sequence."""
    if (
        antecedent
        and role == "report"
        and len(chunks) == 1
        and NEXT_STEP.match(normalize(chunks[0]))
        and not antecedent.group
        and not antecedent.uncertain
        and not PARALLEL.search(antecedent.sentence)
        and (item := claim(chunks[0], refs, role, antecedent, coordinated=True))
    ):
        if not item.objects:
            bound = bind_shared_object([antecedent, item], role)
            if len(bound) == 2:
                return [
                    replace(bound[1], refs=tuple(source_ids(antecedent, item)))
                ], False
        elif item.objects == antecedent.objects and re.search(
            r"\b(?:его|ее|их)\b", normalize(item.text)
        ):
            return [replace(item, refs=tuple(source_ids(antecedent, item)))], False
    original = chunks
    if len(chunks) > 1 and any(part.startswith(("№", "#")) for part in chunks[1:]):
        # A repeated number marker can omit its head noun. Retain the
        # literal source for citations and resolve only the adjacent list.
        chunks = chunks.copy()
        for i in range(1, len(chunks)):
            before = normalize(chunks[i - 1])
            if (
                chunks[i].startswith(("№", "#"))
                and (head := IDENTIFIER.search(before))
                and head.end() == len(before)
                and head["value"] in work_codes(before)
            ):
                chunks[i] = f"{head['head']} {chunks[i]}"
    items = []
    exhaustive = len(chunks) > 1
    shared = final_predicate(chunks, refs) if exhaustive and role == "report" else None
    for part in chunks:
        # The splitter can detach a qualification from its predicate.
        prior = items or previous
        if (
            role == "report"
            and prior
            and completion_issue(qualifier := normalize(part)) == "manual"
            and standalone_status(qualifier)
        ):
            prior[-1] = replace(
                prior[-1], uncertain=True, review_polarity=None, group=()
            )
            exhaustive = False
            continue
        antecedent = items[0] if items and exhaustive else shared
        if (
            len(items) > 1
            and actions_of(normalize(part), role)
            and (
                role != "report"
                or any(
                    item.objects != items[0].objects or item.codes != items[0].codes
                    for item in items[1:]
                )
            )
        ):
            antecedent = None
        found = local_claims(part, refs, role, antecedent, coordinated=len(chunks) > 1)
        exhaustive = exhaustive and len(found) == 1
        items.extend(found)
    if any(not item.objects for item in items):
        if exhaustive or [item.text for item in items] == chunks[: len(items)]:
            items = bind_shared_object(items, role)
        else:
            items = [item for item in items if item.objects]
        exhaustive = exhaustive and len(items) == len(chunks)
    if original is not chunks:
        # A qualifier of the head applies to the whole list. Never quote
        # the synthetically restored noun as though it appeared in the source.
        if not exhaustive:
            return [item for item in items if item.text in original], False
        for i, text in enumerate(original):
            if text != chunks[i]:
                items[i] = replace(items[i], text=text, objects=items[i - 1].objects)
    return items, exhaustive


def declared_parties(document):
    """Use only explicit, unambiguous definitions in this document."""
    declarations = defaultdict(list)
    for paragraph, refs in paragraphs(document):
        for sentence in SENTENCES.split(paragraph):
            if match := PARTY.fullmatch(normalize(sentence).rstrip(".")):
                declarations[match[2]].append((match[1], refs))
    return {
        name: rows[0]
        for name, rows in declarations.items()
        if len({role for role, _ in rows}) == 1
    }


def local_total(previous, total, sentence, refs, index):
    """A nominal total can quantify only the preceding, unqualified operation."""
    if (
        previous.group
        or previous.uncertain
        or previous.denied
        or previous.extra
        or previous.conditions
        or previous.codes
        or previous.context
        or previous.day
        or previous.context_codes
        or not (verb := WORD.match(normalize(previous.text)))
        or not (known := known_verb(verb[0]))
        or known.lastgroup != previous.action
        or not (action := ACTION_PATTERN.fullmatch(total[1]))
        or action.lastgroup != previous.action
        or not (count := COUNT.fullmatch(normalize_counts(total[2])))
        or stems(normalize_counts(total[2])) != previous.objects
        or stem(count["head"]) not in previous.objects
    ):
        return None
    counts = word_counts(total[2])
    different = bool(previous.measures and counts != previous.measures)
    return replace(
        previous,
        refs=tuple(dict.fromkeys((*previous.refs, *refs))),
        measures=previous.measures | counts,
        uncertain=different,
        review_polarity=None if different else previous.review_polarity,
        total=f"{previous.total}. {sentence}" if previous.total else sentence,
        sentence_index=index,
    )


def nominal_result(text, sentence, refs, index):
    """Keep a completed verbal noun as review evidence, never as a predicate."""
    completed = list(COMPLETED.finditer(text))
    if len(completed) != 1 or completion_issue(text):
        return None
    (status,) = completed
    if status[0].startswith("был") or status.start() and status.end() != len(text):
        return None
    body = COMPLETED.sub("", text).strip()
    if not (match := re.fullmatch(r"([а-я]{3,}(?:ка|ние|ция|тие)) ([а-я]+)", body)):
        return None
    action, noun = match.groups()
    if not status[0].endswith("а" if action.endswith(("а", "я")) else "о"):
        return None
    return Claim(sentence, refs, action, stems(noun), (), sentence_index=index)


def extract(document, *, review_only=None):
    if document is None:
        return []
    parsed = read_works(document)
    positions = {part.id: (i, part.page) for i, part in enumerate(document.fragments)}
    document = replace(document, fragments=parsed.prose_rows)
    parties = (
        declared_parties(document)
        if document.role in {"specification", "application"}
        else {}
    )
    numbered = {
        ref
        for work in parsed.works
        if work.number and work.style != "table"
        for ref in work.refs
    }
    output = []
    stages = defaultdict(list)
    for work in parsed.works:
        if work.number or not work.quote:
            continue
        if work.style != "table":
            key = work.quote[1], normalize(work.quote[0]).strip(" .!?;")
            stages[key].append(
                (work.day if not stage_date(key[1]) else None, work.refs)
            )
            continue
        # A flattened table can put the predicate and its object code in
        # different paragraphs. Use the complete row for polarity checks.
        if item := claim(work.quote[0], work.refs, document.role):
            output.append(
                replace(
                    item,
                    codes=work.codes,
                    context_codes=work.context_codes,
                    qualifiers=work.qualifiers,
                    day=work.day,
                )
            )
    bullet_group = ()
    list_verb = ""
    heading_refs = ()
    sentence_index = 0
    previous = None
    for paragraph, refs in paragraphs(document):
        # A filtered row, page break or heading interrupts an implicit subject.
        current = positions.get(refs[0])
        if (
            previous
            and current
            and (previous[1] != current[1] or current[0] > previous[0] + 1)
        ):
            sentence_index += 1
        previous = positions.get(refs[-1])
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
            sentence_index += 1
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
                sentence_index += 1
                continue
        if HEADING.fullmatch(plain):
            sentence_index += 1
            continue
        for index, sentence in enumerate(SENTENCES.split(paragraph)):
            sentence_index += 1
            sentence = sentence.strip(" .!?;")
            text = normalize(sentence).translate(WORK_DASHES)
            if (
                document.role in {"specification", "application"}
                and (delivery := FUTURE_DELIVERY.search(text))
                and not PARALLEL.search(text)
            ):
                actor = text[: delivery.start()].strip()
                role, origins = parties.get(actor, (actor, ()))
                if role == "заказчик":
                    continue
                if role == "исполнитель" and not infinitive(delivery[0]):
                    sources = tuple(dict.fromkeys((*refs, *origins)))
                    if item := claim(
                        sentence, sources, document.role, delivery=delivery
                    ):
                        output.append(replace(item, sentence=sentence))
                    continue
            if (
                document.role == "report"
                and output
                and output[-1].sentence_index == sentence_index - 1
                and (total := NOMINAL_TOTAL.fullmatch(text))
                and (
                    quantified := local_total(
                        output[-1], total, sentence, refs, sentence_index
                    )
                )
            ):
                output[-1] = quantified
                continue
            if NOT_WORK.match(text) and not actions_of(text, document.role):
                continue
            stages_here = stages.get((refs[0], normalize(sentence))) if refs else None
            day, sources = stages_here.pop(0) if stages_here else (None, ())
            uncertain = bool(CONDITIONAL.search(normalize(sentence)))
            chunks = PARALLEL.split(sentence)
            group = (*refs, str(index))
            introduction, colon, content = chunks[0].partition(":")
            if introduction[-1:].isdigit() and content[:1].isdigit():
                colon = ""
            verbs = actions_of(normalize(introduction), document.role) if colon else []
            if len(verbs) == 1 and not stems(
                introduction[: verbs[0].start()] + introduction[verbs[0].end() :]
            ):
                verb = verbs[0][0]
                chunks[0] = f"{verb} {content.strip()}"
            elif colon and document.role == "report":
                chunks[0] = content.strip()
            antecedent = (
                output[-1]
                if output
                and output[-1].sentence_index == sentence_index - 1
                and not output[-1].total
                and not day
                else None
            )
            items, exhaustive = clause_claims(
                chunks,
                refs,
                document.role,
                output if index else None,
                antecedent=antecedent,
            )
            if (
                review_only is not None
                and not items
                and (nominal := nominal_result(text, sentence, refs, sentence_index))
            ):
                review_only.append(nominal)
            # Do not let an uncertain split turn prose into a closed list.
            output.extend(
                replace(
                    item,
                    sentence=sentence,
                    sentence_index=sentence_index,
                    day=item.day or day,
                    refs=tuple(dict.fromkeys((*item.refs, *sources)))
                    if day
                    else item.refs,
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
            item.codes,
            item.context_codes,
            item.bare_terms,
            item.destination,
            item.qualifiers,
            item.measures,
            item.denied,
            item.extra,
            item.review_polarity,
            item.day,
            item.context,
            item.count_context,
            item.comparison,
            item.commitment,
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


def identifier_roles(item):
    """Keep the complement of a preposition distinct from a list of peers."""
    roles = defaultdict(set)
    text = normalize(item.text).translate(WORK_DASHES)
    start = 0
    for code in WORK_CODE.finditer(text):
        prefix = text[start : code.start()]
        start = code.end()
        if code["value"] not in item.codes:
            continue
        words = WORD.findall(prefix)
        if words and words[-1] not in STOP_WORDS and not known_verb(words[-1]):
            roles["номер " + stem(words[-1])].add(code["value"])
        for word in reversed(words):
            if known_verb(word):
                break
            if word in {"на", "в", "во", "из", "от", "к", "до", "с", "со"}:
                roles["предлог " + word].add(code["value"])
                break
    return roles


def identifiers_swapped(left, right):
    if len(left.codes) < 2 or left.codes != right.codes or left.action != right.action:
        return False
    planned, reported = identifier_roles(left), identifier_roles(right)
    return any(
        len(planned[key]) == len(reported[key]) and planned[key] != reported[key]
        for key in planned.keys() & reported.keys()
    )


def directional_ids(item):
    return len(item.codes) > 1 and any(
        key.startswith("предлог ") and codes < item.codes
        for key, codes in identifier_roles(item).items()
    )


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


def matching_coverage(result, refs, planned_quote, report_quote):
    # Both excerpts distinguish multiple work items recorded in the same paragraphs.
    excerpts = tuple(
        normalize(description_of(normalize(text).translate(WORK_DASHES)))
        for text in (planned_quote, report_quote)
    )
    if not all(excerpts):
        return
    sources = set(refs)
    for item in result.comparisons:
        if (
            item["code"] == "task_scope"
            and item["verdict"] == "covered"
            and (
                (covered_sources := {item["source"], *item["evidence"]}) <= sources
                or sources <= covered_sources
            )
            and all(
                f"«{excerpt}»" in normalize(item["explanation"]) for excerpt in excerpts
            )
        ):
            yield item


def remove_superseded_coverage(result, refs, planned_quote, report_quote):
    discarded = list(matching_coverage(result, refs, planned_quote, report_quote))
    for item in discarded:
        result.comparisons.remove(item)
    removed = len(discarded)
    if removed:
        counts = result.checks["task_scope"]
        counts["passed"] -= removed
        if not counts["passed"]:
            del counts["passed"]
        # A manual review must not inherit the previous check mark. Other
        # comparisons and calculations can still cover the same row.
        released = {
            result.parents.get(ref, ref)
            for item in discarded
            for ref in (item["source"], *item["evidence"])
        }
        released.difference_update(
            result.parents.get(ref, ref)
            for item in result.comparisons
            if item["verdict"] not in {"manual", "context"}
            for ref in (item["source"], *item["evidence"])
        )
        released.difference_update(
            result.parents.get(ref, ref)
            for calculation in result.calculations
            for ref in calculation["sources"]
        )
        result.reviewed.difference_update(released)


def revoke_claim_coverage(result, left, right):
    refs = source_ids(left, right)
    remove_superseded_coverage(result, refs, left.text, right.text)
    if (
        left.sentence
        and right.sentence
        and (left.sentence != left.text or right.sentence != right.text)
    ):
        remove_superseded_coverage(result, refs, left.sentence, right.sentence)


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


def different_count_context(source, fact):
    return bool(
        fact
        and fact.count_context - count_context_terms(normalize(source))
        and word_counts(normalize(source))
    )


COUNT_SCOPE_REASON = (
    "Нужно сверить, к какому исполнителю, месту или периоду относится количество."
)


def review_measurements(result, source, report, refs, message):
    """Keep the original case of unit prefixes in both evidence and comparison."""
    if measurement_scope_issue(source, report) != "manual":
        return False
    emit(
        result,
        "task_scope",
        "manual",
        message + " Требуется сверить физические величины и масштаб единиц измерения.",
        refs,
        report,
    )
    return True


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


def object_modifiers(text, objects):
    return {
        stem(word)
        for word, head in pairwise(WORD.findall(text))
        if ACTION_MODIFIER.fullmatch(word)
        and not word.endswith(("ение", "ание"))
        and stem(head) in objects
    }


def anchor_score(left, right, frequencies):
    """Require a distinguishing object in the grammatical window of the action."""
    shared = left.objects & right.objects
    if not shared or not (
        left.action == right.action or not left.action or opposite(left, right)
    ):
        return None
    # A changed number in an affirmative description is still a discrepancy.
    # A denial about another object says nothing about this one's completion.
    if different_identity(left, right) and (
        left.qualifiers
        or right.qualifiers
        or left.denied
        or right.denied
        or opposite(left, right)
    ):
        return None
    # A fronted prepositional phrase may end up inside the passive subject.
    # Match the entire phrase on both sides, never a free context word.
    moved = bool(left.context or right.context) and (
        left.objects | left.context == right.objects | right.context
    )
    if left.objects != right.objects and not moved:
        extra = right.objects - left.objects
        text = normalize(right.text)
        frequency = {stem(word) for word in FREQUENCY.findall(text)}
        if not (left.objects < right.objects and extra <= frequency) and not (
            len(shared) >= 2
            and left.objects <= right.objects
            and len(shared) * 2 > len(right.objects)
            and any(frequencies[word] == 1 for word in shared)
        ):
            return None
        # A leading noun can be the part that was actually inspected.
        # A trailing qualifier leaves the head of the original phrase intact.
        modifiers = frequency | object_modifiers(text, left.objects)
        for word in WORD.findall(text):
            term = stem(word)
            if term in left.objects:
                break
            if term in extra and term not in modifiers:
                return None
    return (
        bool(left.codes & right.codes),
        len(left.qualifiers & right.qualifiers),
        left.objects == right.objects or moved,
        same_day(left.day, right.day),
        moved,
        left.action == right.action,
        not identifiers_swapped(left, right),
        len(set(left.conditions) & set(right.conditions))
        + len(left.measures & right.measures),
    )


def related_form(source, candidate):
    """Inflected and derived forms are clues for review only."""

    def bases(word):
        body = VERB_END.sub("", word)
        if body == word:
            body = stem(word)
        body = re.sub(r"(?:иров|ическ)$", "", body)
        return {
            body,
            re.sub(
                r"^(?:пере|при|под|вы|за|на|по|про|от|об|о|с)(?=[а-я]{4})", "", body
            ),
        }

    return bool(bases(source) & bases(candidate))


def derived_result(source, sentence, *, siblings=()):
    """A related predicate, or a derived modifier of a result on the same subject."""
    verbs = actions_of(normalize(source), "specification")
    reported = actions_of(sentence, "report")
    if (
        len(verbs) != 1
        or len(reported) != 1
        or INLINE_EXTRA.match(sentence)
        or completion_issue(sentence)
    ):
        return False
    if (
        siblings
        and (predicate := known_verb(reported[0][0]))
        and any(predicate.lastgroup == item.action for item in siblings)
    ):
        return False
    return any(
        related_form(verbs[0][0], word)
        for word in WORD.findall(sentence)
        if word == reported[0][0] or siblings and ACTION_MODIFIER.fullmatch(word)
    )


def report_mentions(report, claim, siblings):
    """Find mentions that distinguish the item from the rest of its own list."""
    distinctive = claim.destination | claim.objects.difference(
        *(item.objects for item in siblings)
    )
    shared = not distinctive and all(claim.action != item.action for item in siblings)
    for text, refs in paragraphs(report):
        for quote in SENTENCES.split(text):
            sentence = normalize(quote)
            if (
                (words := stems(sentence)) & distinctive
                or shared
                and claim.objects <= words
                and (
                    derived_result(claim.text, sentence, siblings=siblings)
                    or any(
                        match.lastgroup == claim.action
                        for match in ACTION_PATTERN.finditer(sentence)
                    )
                )
                or not claim.destination
                and len(claim.objects) >= 2
                and claim.objects <= words
                or COMPLETED.search(sentence)
                and any(
                    BUDGET_ACTION.fullmatch(word)
                    and VERB_END.sub("", word) == claim.action
                    for word in WORD.findall(sentence)
                )
            ):
                yield quote.strip(" .!?;"), refs


def same_enumeration(planned, reported):
    """Match the subjects of a shared final predicate, preserving each phrase."""
    request, reply = normalize(planned), normalize(reported)
    verbs = actions_of(request, "specification")
    predicates = actions_of(reply, "report")
    if (
        len(verbs) != 1
        or verbs[0].start() != 0
        or len(predicates) != 1
        or predicates[0].start() != 0
        and predicates[0].end() != len(reply)
        or not passive_form(predicates[0][0])
        or not predicates[0][0].endswith("ы")
        or completion_issue(reply)
    ):
        return False

    def phrases(text):
        return Counter(
            tuple(stem(word) for word in WORD.findall(part))
            for part in re.split(r",\s+|\s+и\s+", text.strip())
        )

    expected = phrases(request[verbs[0].end() :])
    predicate = predicates[0]
    return expected.total() > 1 and expected == phrases(
        reply[: predicate.start()] + reply[predicate.end() :]
    )


def sequence_edges(text):
    return {
        (i, i + 1)
        for i, link in enumerate(PARALLEL.finditer(text))
        if re.search(rf"\b{SEQUENCE}\b", link[0])
    }


def order_issue(edges, right, positions, replies):
    """Only explicit links or distinct event dates establish relative order."""
    ranks = {pos: rank for rank, pos in enumerate(sorted(positions))}
    stated = (
        sequence_edges(replies[0])
        if (
            len(replies) == 1
            and len(PARALLEL.split(replies[0])) == len(right)
            and all(item.group and item.group == right[0].group for item in right)
        )
        else set()
    )
    unknown = False
    for i, j in edges:
        before, after = right[i].day, right[j].day
        earlier, later = ranks[positions[i]], ranks[positions[j]]
        if (later, earlier) in stated or follows(right[i], right[j]):
            return "conflict", "Указан обратный порядок действий."
        if before and after and not same_day(before, after):
            if before.key(after) > after.key(before):
                return "conflict", "Даты указывают на обратный порядок действий."
        elif (earlier, later) not in stated and not follows(right[j], right[i]):
            unknown = True
    return ("manual", "Порядок действий не подтверждён.") if unknown else None


def follows(item, previous):
    return bool(
        previous.sentence_index is not None
        and item.sentence_index == previous.sentence_index + 1
        and NEXT_STEP.match(normalize(item.sentence))
    )


def confirm_shared_actions(result, planned, actual, paired, confirmed):
    """Keep the complete quotations and sources for a single shared subject."""
    groups = {}
    for i, item in enumerate(planned):
        if item.group and item.sentence:
            groups.setdefault(item.group, []).append(i)
    for indices in groups.values():
        if len(indices) < 2 or not confirmed.issuperset(indices):
            continue
        left = [planned[i] for i in indices]
        positions = [paired[i] for i in indices]
        right = [actual[j] for j in positions]
        request = left[0].sentence
        reported = [actual[j] for j in sorted(positions)]
        replies = list(dict.fromkeys(item.sentence for item in reported))
        reply = "», «".join(replies)
        refs = source_ids(*left, *reported)
        if (
            not all(replies)
            or any(item.sentence != request for item in left)
            or len(PARALLEL.split(request)) != len(indices)
        ):
            continue
        if (edges := sequence_edges(request)) and (
            issue := order_issue(edges, right, positions, replies)
        ):
            kind, reason = issue
            for sentence in replies:
                remove_superseded_coverage(result, refs, request, sentence)
            emit(
                result,
                "task_scope",
                kind,
                f"Требование «{request}», отчёт «{reply}». {reason}",
                refs,
                reply,
            )
            continue
        if (
            sum(len(PARALLEL.split(text)) for text in replies) != len(indices)
            or len({item.objects for item in left}) != 1
            and len({item.action for item in left}) != 1
            and not edges
            or any(item.extra or item.destination for item in (*left, *right))
            or any(
                a.action != b.action
                or a.objects != b.objects
                or a.codes != b.codes
                or a.context_codes != b.context_codes
                or a.conditions != b.conditions
                or a.comparison != b.comparison
                or a.measures != b.measures
                or a.context != b.context
                for a, b in zip(left, right, strict=True)
            )
            or any(matching_coverage(result, refs, request, reply))
        ):
            continue
        message = f"Исходная работа «{request}», в отчёте «{reply}»."
        if not review_measurements(result, request, reply, refs, message):
            result.compare("task_scope", "covered", message, refs)


RECEIPT = re.compile(r"\b(?P<neg>не )?получил[аио]?\b")
SAVED_RESULT = re.compile(
    r"(?P<body>.+?) сохранен[аоы]? в (?:формате )?(?P<format>[a-z][a-z0-9]+)"
)


def delivery_sentence(text, refs):
    # Keep a nonverbal mention for the reviewer and preserve sentence distance.
    # It cannot establish that the object was handed over.
    plain = normalize(text).translate(WORK_DASHES)
    if saved := SAVED_RESULT.fullmatch(plain):
        body = saved["body"]
        return Claim(
            text,
            refs,
            "saved",
            stems(normalize_counts(body)) | {saved["format"]},
            (),
            uncertain=bool(
                completion_issue(plain)
                or re.search(r"\bне\b", body)
                or PARALLEL.search(body)
            ),
            measures=word_counts(body),
            codes=work_codes(plain),
        )
    if receipt := RECEIPT.search(plain):
        before, after = plain[: receipt.start()].strip(), plain[receipt.end() :].strip()
        actor, body = (before, after) if " " not in before else (after, before)
        body = re.sub(r"^об[ае]\s+", "2 ", body)
        return Claim(
            text,
            refs,
            "receipt",
            stems(normalize_counts(body)) | stems(actor),
            (),
            denied=bool(receipt["neg"]),
            uncertain=not re.fullmatch(r"[а-я]+", actor)
            or bool(completion_issue(plain)),
            destination=stems(actor),
            measures=word_counts(body),
            codes=work_codes(plain),
        )
    if item := claim(text, refs, "report"):
        return item
    return Claim(
        text,
        refs,
        "",
        stems(plain),
        (),
        uncertain=True,
        codes=work_codes(plain),
        context_codes=document_codes(plain),
    )


def detailed_confirmation(result, left, right):
    """Only reuse an actual check of the same two excerpts with all details intact."""
    if not left.objects < right.objects:
        return False
    modifiers = object_modifiers(normalize(right.text), left.objects)
    return (
        not (left.uncertain or right.uncertain or left.denied or right.denied)
        and right.objects - left.objects <= modifiers
        and left.codes <= right.codes
        and left.context_codes <= right.context_codes
        and left.qualifiers <= right.qualifiers
        and left.measures == right.measures
        and set(left.conditions) == set(right.conditions)
        and any(
            matching_coverage(result, source_ids(left, right), left.text, right.text)
        )
    )


def review_alternatives(result, pairs, reason):
    """One review per set of alternatives. Every quotation keeps its source."""
    by_requirement = {}
    for left, right in pairs:
        by_requirement.setdefault(left, []).append(right)
    groups = {}
    for left, alternatives in by_requirement.items():
        groups.setdefault(tuple(source_ids(*alternatives)), []).append(
            (left, alternatives)
        )
    for rows in groups.values():
        items = []
        messages = []
        for left, alternatives in rows:
            items.extend([left, *alternatives])
            quotes = [
                f"«{item.text}» ({', '.join(item.refs)})"
                if len(rows) > 1 or len(alternatives) > 1
                else f"«{item.text}»"
                for item in (left, *alternatives)
            ]
            messages.append(
                f"Требование {quotes[0]}, в отчёте {', '.join(quotes[1:])}."
            )
        message = " ".join([reason, *messages])
        emit(
            result,
            "task_scope",
            "manual",
            message,
            source_ids(*items),
            items[-1].text if len(items) == 2 else message,
        )


def delivery_review(result, left, head, quantity, sentences, unique, single):
    """Use at most one adjacent result sentence to resolve a shortened object."""
    related = []
    handovers = []
    mentions = []
    saved = [item for item in sentences if item.action == "saved"]
    carriers = []
    for index, item in enumerate(sentences):
        if item.action == "saved" and head not in item.objects:
            # A zero-ending genitive can itself look like a suffixed word.
            # Require the complete original token, never a shared prefix.
            original = WORD.findall(normalize(left.text))
            common = {
                term for term in item.objects if term in original and stem(term) == head
            }
            if common:
                item = replace(item, objects=(item.objects - common) | {head})
        if (
            item.action in {"transfer", "receipt"}
            and item.objects - item.destination == {FILE_NOUN}
            and saved
            and head != FILE_NOUN
        ):
            carriers.append((index, item))
            continue
        if (
            head not in item.objects if head else not left.objects <= item.objects
        ) or different_identity(left, item):
            continue
        mentions.append(item)
        if item.action in {"transfer", left.action, "receipt"}:
            handovers.append((index, item))
        elif left.objects <= item.objects:
            related.append(item)

    if any(item.action == "saved" for item in mentions):
        handovers.extend(carriers)
    evidence = related or mentions
    kind = "manual"
    reason = "Передача требуемого результата не подтверждена."

    def direct_match(item):
        if item.action == "receipt":
            # The named actor must be the requested recipient, not the
            # sender or a qualifier of the deliverable.
            recipients = {
                stem(word)
                for word in WORD.findall(normalize(left.text))
                if word.endswith(("у", "ю"))
            }
            if not (
                unique and item.destination and item.destination <= recipients - {head}
            ):
                return False
        return left.objects == item.objects

    denials = [
        item
        for _, item in handovers
        if item.denied
        and not item.uncertain
        and direct_match(item)
        and left.codes <= item.codes
    ]
    if denials:
        evidence = denials
        kind = "conflict"
        reason = "В отчёте передача прямо отрицается."
    elif len(handovers) > 1:
        evidence = [item for _, item in handovers]
        reason = "Несколько сообщений о передаче. Не установлено, какое относится к требованию."
    elif handovers:
        index, item = handovers[0]
        evidence = [item]
        previous = sentences[index - 1] if index else None
        direct = direct_match(item)
        carrier = item.objects - item.destination == {FILE_NOUN} and head != FILE_NOUN
        if carrier and previous and previous.action == "saved" and related:
            evidence = [*related, item]
        digital = (
            carrier
            and item.action == "transfer"
            and single
            and len(saved) == 1
            and previous == saved[0]
            and len(related) == 1
            and related[0].action == "saved"
            and related[0].objects == left.objects
            and not saved[0].uncertain
            and not different_identity(left, saved[0])
            and not (saved[0].measures - {(head, quantity)})
        )
        linked = (
            unique
            and item.action != "receipt"
            and not direct
            and item.objects < left.objects
            and previous is not None
            and related == [previous]
            and previous.objects == left.objects
            and not PARALLEL.search(normalize(previous.text))
            and not (previous.uncertain or previous.denied)
        )
        if linked:
            evidence.insert(0, previous)
        counts = (
            item.measures
            if item.action == "receipt"
            else word_counts(normalize(item.text))
        )
        if digital:
            counts = frozenset(
                (head if noun == FILE_NOUN else noun, value) for noun, value in counts
            )
        if item.action == "receipt" and not direct:
            statement = "Получение отрицается" if item.denied else "Получение указано"
            reason = f"{statement}. Требуется сверить получателя и предмет передачи."
        elif item.uncertain or item.extra:
            reason = "Нельзя однозначно установить факт передачи."
        elif not (direct or linked or digital):
            reason = "Не установлено, что передан именно требуемый предмет."
        elif item.denied and left.codes <= item.codes:
            kind = "conflict"
            reason = "В отчёте передача прямо отрицается."
        elif item.denied:
            reason = "Не установлено, к какому предмету относится отрицание передачи."
        elif (
            linked
            and previous
            and word_counts(normalize(previous.text)) - {(head, quantity)}
        ):
            reason = (
                "В описании результата и в сообщении о передаче различаются количества."
            )
        elif quantity and counts and head not in {subject for subject, _ in counts}:
            reason = "Указанное при передаче количество относится к другому предмету."
        elif quantity and counts != {(head, quantity)}:
            reason = "Не подтверждено указанное в задании количество при передаче."
        elif (
            left.measures <= (counts if digital else item.measures)
            and set(left.conditions) <= set(item.conditions)
            and left.codes <= item.codes
            and set(left.refs).isdisjoint(item.refs)
        ):
            kind = "covered"
            reason = (
                "Подтверждена передача указанного количества."
                if quantity
                else "Передача подтверждена."
            )
        else:
            reason = "Не подтверждены все условия передачи."
    refs = source_ids(left, *evidence)
    quotes = " ".join(f"«{item.text}»" for item in evidence)
    message = f"Требование «{left.text}». {reason}"
    if quotes:
        message += f" В отчёте {quotes}."
    if kind == "covered":
        if not review_measurements(result, left.text, quotes, refs, message):
            result.compare("task_scope", kind, message, refs)
    else:
        emit(result, "task_scope", kind, message, refs, left.text)


def possible_rewording(request, result, siblings, *, only_candidate=False):
    """A loose link is only grounds for review, never a successful match."""
    if (
        result.extra
        or result.uncertain
        or result.denied
        or request.action == result.action
        or different_identity(request, result)
        or request.destination
        or result.destination
        or any(
            item.action in (request.action, result.action)
            or item.objects & (request.objects | result.objects)
            for item in siblings
        )
    ):
        return False
    if request.codes & result.codes or any(
        {request.action, result.action} <= family for family in RELATED_ACTIONS
    ):
        return True
    # A derived predicate can survive a change of wording in a longer list.
    if not (
        request.codes or result.codes or request.context_codes or result.context_codes
    ) and derived_result(request.text, normalize(result.text)):
        return True
    # Two local parallel results with one exact match can justify a question.
    # Never substitute a second result with incompatible known actions or IDs.
    if (
        not only_candidate
        or len(siblings) != 1
        or request.action in ACTIONS
        and result.action in ACTIONS
        or request.codes
        or result.codes
        or request.context_codes
        or result.context_codes
        or request.measures
        or result.measures
        or request.conditions
        or result.conditions
        or request.context
        or result.context
        or result.day
        or len(request.objects) != 1
        or len(result.objects) != 1
    ):
        return False
    (other,) = siblings
    return bool(
        result.group
        and result.group == other.group
        or not result.group
        and not other.group
        and other.sentence_index is not None
        and result.sentence_index is not None
        and abs(result.sentence_index - other.sentence_index) == 1
        and request.action not in ACTIONS
        and result.action not in ACTIONS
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
    review_only = []
    observations = extract(report, review_only=review_only)
    actual = distinct(observations)
    if not planned or report is None:
        return

    frequencies = Counter(word for item in planned for word in item.objects)
    candidates = []
    for left in planned:
        if left.commitment:
            candidates.append([])
            continue
        ranked = {
            j: score
            for j, right in enumerate(actual)
            if (score := anchor_score(left, right, frequencies)) is not None
        }
        best = max(ranked.values(), default=None)
        choices = [j for j, score in ranked.items() if score == best]
        if (
            best
            and left.measures
            and any(left.measures <= actual[j].measures for j in choices)
        ):
            # A matching total can complete an unqualified statement, but
            # cannot override an explicit reservation or a different count.
            heads = {noun for noun, _ in left.measures}
            competing = [
                j
                for j, score in ranked.items()
                if score[:-1] == best[:-1]
                and j not in choices
                and (
                    actual[j].denied
                    or actual[j].uncertain
                    or any(
                        noun in heads for noun, _ in actual[j].measures - left.measures
                    )
                )
            ]
            if competing:
                choices.extend(competing)
                for j in choices:
                    revoke_claim_coverage(result, left, actual[j])
        candidates.append(choices)
    # Reserve evidence for its own operation before considering it as
    # counterevidence for a separate, opposite operation.
    allocated = {
        j
        for left, choices in zip(planned, candidates, strict=True)
        for j in choices
        if left.action == actual[j].action and not different_identity(left, actual[j])
    }
    candidates = [
        [
            j
            for j in choices
            if j not in allocated
            or not (opposite(left, actual[j]) or different_identity(left, actual[j]))
        ]
        for left, choices in zip(planned, candidates, strict=True)
    ]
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
            for j in choices:
                revoke_claim_coverage(result, left, actual[j])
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
        if different_count_context(left.text, right):
            right = replace(right, uncertain=True, review_polarity=None)
        changes = differences(left, right)
        # A separate result for another ID cannot establish that the
        # operation on the shared subject was replaced or denied.
        split_identity = (
            left.group
            and left.codes - right.codes
            and right.codes - left.codes
            and any(
                left.codes & other.codes and left.objects == other.objects
                for other in actual
            )
        )
        if (
            left.action
            and not split_identity
            and not (left.uncertain or right.uncertain)
            and (left.denied != right.denied or changes or opposite(left, right))
        ):
            refs = source_ids(left, right)
            revoke_claim_coverage(result, left, right)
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
            listed = left.group and left.codes and right.group and right.codes
            request_quote = left.sentence if listed else left.text
            result_quote = right.sentence if listed else right.text
            emit(
                result,
                "task_scope",
                "conflict",
                f"Исходное требование «{request_quote}», отчёт «{result_quote}». {reason}",
                refs,
                result_quote,
            )
        elif (
            not (left.uncertain or right.uncertain or left.denied or right.denied)
            and not different_identity(left, right)
            and set(left.conditions) <= set(right.conditions)
            and left.measures <= right.measures
        ):
            confirmed.add(i)
            if left.comparison and left.comparison != right.comparison:
                revoke_claim_coverage(result, left, right)
                emit(
                    result,
                    "task_scope",
                    "manual",
                    f"Требование «{left.text}», отчёт «{right.text}». Нужно сверить соответствие указанному образцу.",
                    source_ids(left, right),
                    right.text,
                )
                continue
            if (
                right.total
                and left.measures
                and left.objects == right.objects
                and left.codes <= right.codes
                and not any(
                    matching_coverage(
                        result, source_ids(left, right), left.text, right.text
                    )
                )
            ):
                refs = source_ids(left, right)
                message = f"Требование «{left.text}», отчёт «{right.text}». Итог «{right.total}»."
                if not review_measurements(
                    result, left.text, right.text + " " + right.total, refs, message
                ):
                    result.compare("task_scope", "covered", message, refs)
        elif not (
            left.denied
            and right.denied
            or left.review_polarity is False
            and right.review_polarity is False
        ):
            refs = source_ids(left, right)
            if (
                right.uncertain
                or split_identity
                or polarity_disagrees(left, right)
                or left.measures - right.measures
                or left.context_codes - right.context_codes
            ):
                revoke_claim_coverage(result, left, right)
            excerpt = f"{right.text}. {right.total}" if right.total else right.text
            reason = quantity_issue(
                word_counts(normalize(left.text)),
                word_counts(normalize(excerpt)),
                right.objects,
            )
            if split_identity:
                reason = "Действие указано для другого идентификатора. Выполнение на исходном объекте не подтверждено."
            if different_count_context(left.text, right):
                reason = COUNT_SCOPE_REASON
            if left.action == "transfer" and named_people(
                normalize(left.text)
            ) - named_people(normalize(right.text)):
                reason = "Не подтверждено совпадение получателя."
            emit(
                result,
                "task_scope",
                "manual",
                f"Требование «{left.text}», отчёт «{excerpt}». "
                + (reason or "Нельзя однозначно сверить условия или статус."),
                refs,
                right.text,
            )

    confirm_shared_actions(result, planned, actual, paired, confirmed)
    found_mentions = set()
    deliveries = {}
    receipts = defaultdict(list)
    for item in observations:
        if not (item.uncertain or item.extra) and RECEIPT.search(normalize(item.text)):
            receipt = delivery_sentence(item.text, item.refs)
            receipts[receipt.objects].append(receipt)
    for i, left in enumerate(planned):
        if not (left.denied or left.uncertain or left.group) and left.action:
            counts = counted_delivery(normalize(left.text))
            if left.commitment and not counts:
                deliveries[i] = (None, None)
            elif (
                left.action == "transfer"
                and not left.measures
                and len(left.objects) >= 2
                and left.objects in receipts
                and i not in paired
                and i not in isolated_conflicts
            ):
                delivery_review(
                    result, left, None, None, receipts[left.objects], True, False
                )
                found_mentions.add(i)
            if len(counts) == 1:
                ((head, quantity),) = counts
                if head in left.objects:
                    deliveries[i] = (head, quantity)
    pending = deliveries.keys() - paired.keys() - isolated_conflicts
    if pending:
        sentences = [
            delivery_sentence(sentence.strip(" .!?"), refs)
            for paragraph, refs in paragraphs(report)
            for sentence in SENTENCES.split(paragraph)
        ]
        subjects = Counter(head for head, _ in deliveries.values())
        for i in sorted(pending):
            head, quantity = deliveries[i]
            delivery_review(
                result,
                planned[i],
                head,
                quantity,
                sentences,
                subjects[head] == 1,
                len(deliveries) == 1,
            )
            found_mentions.add(i)

    readable = not report.unverified_raster_pages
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
            and not any(
                right.action == planned[k].action != left.action
                and left.objects == planned[k].objects <= right.objects
                for k in siblings & confirmed
            )
            and (
                left.objects & right.objects
                or left.action == right.action
                and not right.extra
            )
            for j, right in enumerate(actual)
        )
        if i in found_mentions:
            continue
        if left.codes and any(planned[k].codes - left.codes for k in siblings):
            pending_ids = {
                k
                for k in siblings | {i}
                if planned[k].codes and k not in paired and k not in isolated_conflicts
            }
            missing = set().union(*(planned[k].codes for k in pending_ids))
            proof = [actual[paired[k]] for k in sorted(siblings & confirmed)]
            related = [
                item
                for item in actual
                if missing & item.codes
                and (item.objects & left.objects or item.action == left.action)
            ]
            if related or proof:
                ids = ", ".join(sorted(missing)).upper()
                emit(
                    result,
                    "task_scope",
                    "manual",
                    f"В перечне «{left.sentence}» не подтверждено действие для идентификаторов {ids}.",
                    source_ids(left, *(related or proof)),
                    left.sentence,
                )
                found_mentions.update(pending_ids)
                continue
        if not (siblings and siblings <= confirmed):
            continue
        proof = [actual[paired[k]] for k in sorted(siblings)]
        mentions = list(report_mentions(report, left, [planned[k] for k in siblings]))
        if ambiguous and (
            not mentions
            or any(
                j not in used
                and left.objects & right.objects
                and left.action == right.action
                for j, right in enumerate(actual)
            )
        ):
            alternatives = [
                (left, right)
                for j, right in enumerate(actual)
                if j not in used
                and not right.extra
                and left.action == right.action
                and left.objects.isdisjoint(right.objects)
                and not different_identity(left, right)
            ]
            if alternatives:
                for _, other in alternatives:
                    remove_superseded_coverage(
                        result, source_ids(left, other), left.sentence, other.sentence
                    )
                review_alternatives(
                    result,
                    alternatives,
                    "Действие указано, но названия предметов различаются. Нужно сверить, об одном ли предмете идёт речь.",
                )
                found_mentions.add(i)
            continue
        refs = source_ids(left, *proof)
        # A partial parse can drop subjects preceding a shared predicate.
        # Only the check of these exact sentences can resolve that ambiguity.
        if (
            left.sentence
            and all(planned[k].sentence == left.sentence for k in siblings)
            and proof[0].sentence
            and all(item.sentence == proof[0].sentence for item in proof)
            and any(matching_coverage(result, refs, left.sentence, proof[0].sentence))
        ):
            if all(item.action == left.action for item in proof) and same_enumeration(
                left.sentence, proof[0].sentence
            ):
                continue
            remove_superseded_coverage(result, refs, left.sentence, proof[0].sentence)
        if mentions:
            excerpts = ", ".join(f"«{quote}»" for quote, _ in mentions)
            sources = [ref for _, refs in mentions for ref in refs]
            emit(
                result,
                "task_scope",
                "manual",
                f"Предмет пункта «{left.text}» упомянут в отчёте {excerpts}. "
                "По этому фрагменту не удалось подтвердить, какое действие выполнено.",
                list(dict.fromkeys([*left.refs, *sources])),
                left.text,
            )
            found_mentions.add(i)
        elif alternatives := [
            (left, right)
            for j, right in enumerate((*actual, *review_only))
            if j not in used
            and possible_rewording(
                left,
                right,
                proof,
                only_candidate=len(planned)
                == len(observations) + len(review_only)
                == 2,
            )
        ]:
            review_alternatives(
                result,
                alternatives,
                "В отчёте есть отдельный результат с другим действием и названием предмета. Требуется сверить, относится ли он к этому пункту.",
            )
            found_mentions.add(i)
        elif readable:
            emit(
                result,
                "task_missing",
                "missing",
                f"Из исходного перечня не подтверждён пункт «{left.text}». Остальные позиции перечня найдены в отчёте.",
                refs,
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
        and not different_identity(left, right)
    ]
    polarity_reviews = [
        (left, right)
        for left, right in unpaired
        if potential_polarity_mismatch(left, right)
    ]
    for left, right in polarity_reviews:
        remove_superseded_coverage(
            result, source_ids(left, right), left.text, right.text
        )
    review_alternatives(
        result,
        polarity_reviews,
        "Возможное расхождение с запретом или отрицанием. Предметы частично совпадают, но привязка действий неоднозначна.",
    )
    ambiguous = [
        (left, right)
        for left, right in unpaired
        if left.action == right.action
        # A shared code can be the sole lexical clue to a candidate. It
        # cannot establish a conflict without the grammatical object above.
        and bool(left.objects & right.objects or left.bare_terms & right.bare_terms)
        and not (left.review_polarity is False and right.review_polarity is False)
        and not potential_polarity_mismatch(left, right)
        and not detailed_confirmation(result, left, right)
    ]
    for left, right in ambiguous:
        refs = source_ids(left, right)
        if directional_ids(left) and not directional_ids(right):
            revoke_claim_coverage(result, left, right)
        if (
            left.measures - right.measures
            or left.context_codes - right.context_codes
            or left.objects != right.objects
        ):
            remove_superseded_coverage(result, refs, left.text, right.text)
    review_alternatives(
        result,
        ambiguous,
        "Нет однозначной пары. Действие совпадает, но уточнения предмета или состав позиций различаются.",
    )
