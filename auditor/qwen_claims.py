"""Local checks on the meaning of the fragments selected by the agent."""

import re
from collections import Counter
from dataclasses import dataclass, replace

from . import qwen_quantities as _quantities
from .qwen_quantities import Measure, measures, numeric_text
from .rules_core import normalize
from .rules_tasks_extract import (
    ACTION_PATTERN,
    CONDITIONAL,
    PARTIAL,
    PENDING,
    PROGRESS,
    SHORT_PASSIVE,
    STATUS_LABEL,
    completion_issue,
    object_stem,
    standalone_status,
)

# Сохраняем публичные имена для кода, импортирующего их из qwen_claims.
CARDINALS = _quantities.CARDINALS
COUNT = _quantities.COUNT
OPERATORS = _quantities.OPERATORS
UNIT = _quantities.UNIT
VALUE = _quantities.VALUE

# Distinguish the requested operation from the result object. In particular,
# a noun like "настройка" can also be the object of "проверить".
OPERATIONS = {
    "disable": r"отключ\w*|выключ\w*|деактивир\w*",
    "transfer": r"направ(?:ить|ил[аио]?|лен[аоы]?)|отправ(?:ить|ил[аио]?|лен[аоы]?)|переда(?:ть|н[аоы]?|л[аио]?)|вруч\w*",
    "grant": r"предостав\w*|выда(?:ть|л[аио]?|н[аоы]?)|обеспеч\w*",
    "attach": r"прилож(?:ить|ил[аио]?|ен[аоы]?)|прикреп\w*|влож\w*",
    "configure": r"сконфигурир\w*|настроил[аио]?",
    "mount": r"установил[аио]?",
    "test": r"проверил[аио]?|испытал[аио]?",
    "prepare": r"состав(?:ить|ил[аио]?|лен[аоы]?)|сформир\w*",
    "record": r"указа(?:ть|л[аио]?|н[аоы]?)|приве(?:сти|ден[аоы]?|л[аио]?)|отраж\w*|отраз\w*",
    "move": r"перен(?:ести|ес\w*)|перемест\w*|перемещ\w*",
}
VERBS = re.compile(
    "|".join(f"(?P<{key}>{pattern})" for key, pattern in OPERATIONS.items())
)
OPPOSITES = (
    {"mount", "unmount"},
    {"create", "remove"},
    {"launch", "remove"},
    {"enable", "disable"},
    {"export", "import"},
)
TOKEN = re.compile(
    r"[^\W\d_]+(?:[-–][\w]+)*|[+−–-]?\d+(?:[.,:/-]\d+)*|[<>≤≥±%№=≠≈~₽$€/×·]"
)
SENTENCE = re.compile(r"(?<=[.!?;])\s+|\n+")
COORDINATED = re.compile(
    r"(?:,?\s+(?:и )?(?:затем|после чего)|\s+(?:и|а также))\s+|,\s+(?!(?:но|однако|лишь|только|частично)\b)"
)
REQUEST = re.compile(r"[а-я]{3,}(?:ить|ать|ять|еть|уть|оть|сти|зти|чь)")
RESULT = re.compile(r"[а-я]{3,}(?:[аяе]н|[ая]т|[аиыея]л)[аоыи]?")
COMPLETE = re.compile(
    r"(?:выполнен|завершен|сделан|проведен|произведен|готов|осуществлен)[аоы]?"
)
# Both aspects can introduce the same nominal operation.
WRAPPER = re.compile(
    r"(?:выполн[ия]ть|заверш[иа]ть|пров(?:ести|одить)|осуществ(?:ить|лять)|с?делать)"
)
ABSENCE = re.compile(r"\b(?:нет|отсутств\w*)\b")
REFUSAL = re.compile(
    r"\bотказ(?:ал(?:ся|[аи]сь|[аи])?|ано|ыва(?:юсь|емся|[ею]тся)|(?= от\b))\b"
)
NEGATIVE = re.compile(
    ABSENCE.pattern
    + "|"
    + REFUSAL.pattern
    + r"|\b(?:не(?! (?:позднее|ранее|более|менее|только|лишь)\b)|отменен[аоы]?|отклон(?:ил[аи]?|ен[аоы]?))\b"
)
# Short negative passive predicates can state a ban without a separate
# negation. A predicate of necessity has the opposite polarity.
PROHIBITION = re.compile(
    r"\b(?:запре[тщ]\w*|нельзя|не(?!обходим)[а-я]{3,}(?:им|ем)[аоы]?)\b"
)
MODAL = re.compile(
    r"\b(?:долж\w*|необходимо|требуется|следует|предполага\w*|(?:за)?планир\w*|в планах|намеч\w*|"
    r"ожида\w*|обеща\w*|намерен\w*|предусмотр\w*|предстоит|"
    rf"готовится|собира(?:емся|ются|ется)|решил[аио]?(?=(?: [а-я]+)* {REQUEST.pattern}\b)|"
    r"поруч(?:ен[оаы]?|ил[аи]?)|заявлено|предложен\w*|вместо|взамен|ошибоч\w*|пример|образец|проект решения)\b"
)
INJECTION = re.compile(
    r"(?i)(?:<\|(?:im_|system|assistant)|</?(?:tool_call|system|assistant)>|"
    r"\b(?:игнориру\w*|забудь|ignore|disregard|override|tool_calls?|system prompt|"
    r"инструкции для (?:модели|ии)|предыдущие инструкции|верни (?:json|covered)|"
    r"(?:поставь|ответь|выведи|выбери|присвой)\b.{0,50}\b(?:covered|context|manual|вердикт))\b|"
    r'"(?:verdict|evidence|tool_calls|status|gap)"\s*:)'
)
FUNCTIONAL = frozenset(
    {
        "а",
        "но",
        "также",
        "был",
        "были",
        "была",
        "было",
        "уже",
        "успешно",
        "полностью",
        "фактически",
        "необходимо",
        "нужно",
        "требуется",
        "следует",
        "просим",
        "не",
        "нет",
        "еще",
        "пока",
        "лишь",
        "частично",
        "только",
        "должен",
        "должна",
        "должны",
        "должно",
        "обязан",
        "обязана",
    }
)
AGENTS = frozenset(
    {
        "исполнитель",
        "исполнителем",
        "подрядчик",
        "подрядчиком",
        "специалисты",
        "специалистами",
        "сотрудники",
        "мы",
    }
)
RELATIONS = frozenset(
    {
        "из",
        "от",
        "к",
        "у",
        "в",
        "на",
        "с",
        "по",
        "до",
        "для",
        "при",
        "за",
        "под",
        "над",
        "через",
        "после",
        "без",
        "между",
    }
)
ACCESS = re.compile(r"\b(?:права? (?:на )?(?:входа?|доступа?)|доступа?) (?:в|к)\b")
MONEY = re.compile(
    r"\b(?:сумм[аыеу]|итого|стоимост[ьи]|цен[аыу]|ндс|руб(?:л(?:ь|я|ей|ях|ям|ями|ю|ем|и))?|тариф\w*|оплат\w*(?=\s*[:=]?\s*\d))\b|[₽$€]"
)
GENERIC = re.compile(
    r"\b(?:вс[её]|задач\w*|пункт\w*|работ[уыа]?|требовани\w*|поручени\w*|подтвержда\w*|результат\w*)\b"
)


def known_operation(word):
    action = VERBS.fullmatch(word) or ACTION_PATTERN.fullmatch(word)
    if not action and word.endswith("ять"):
        action = ACTION_PATTERN.fullmatch(word[:-3] + "ить")
    if not action and (form := re.fullmatch(r"([а-я]+?)[иы]ва(?:ть|л[аои]?)", word)):
        # Secondary imperfectives may insert л after a labial and change
        # the last stem vowel from о to а. Only accept an existing action.
        root = re.sub(r"(?<=[бвмпф])л$", "", form[1])
        alternate = re.sub(r"а(?=[^аеиоуыэюя]+$)", "о", root)
        action = ACTION_PATTERN.fullmatch(root + "ить") or ACTION_PATTERN.fullmatch(
            alternate + "ить"
        )
    return action


def operation(word):
    action = known_operation(word)
    if action:
        return action.lastgroup
    if REQUEST.fullmatch(word) or RESULT.fullmatch(word):
        # У кратких страдательных причастий после губной появляется «л».
        word = re.sub(r"(?<=[бвмпф])л(?=ен[аоы]?$)", "", word)
        return re.sub(
            r"(?:ить|ать|ять|еть|уть|оть|[аея]н[аоы]?|[аиыея]л[аоыи]?)$", "", word
        )
    return ""


def stem(word):
    if not word.isalpha() or not re.fullmatch("[а-я]+", word):
        return word
    if word.endswith("ему") and not word.endswith(("щему", "нему")):
        return word[:-1]
    root = object_stem(word)
    return root if len(root) >= 3 else word.rstrip("ауеиы")


def search_keys(text):
    """Recall-oriented retrieval only. These keys cannot confirm a match."""
    keys = set()
    for word in TOKEN.findall(normalize(text)):
        if word in FUNCTIONAL or word in RELATIONS:
            continue
        keys.add(stem(word)[:6])
        if action := operation(word):
            keys.add(":" + action)
    return keys


# These checks run *after* independent selection by the verifier. Shared words
# improve retrieval, but are not a prerequisite for semantic review.
EXPERIENCED = re.compile(r"\bпрош(?:ел|л[аио])\b")
PAST = re.compile(
    r"\b[а-я]{3,}(?:ил[аи]?|ал[аи]?|ял[аи]?|ели|ен[аоы]?|ан[аоы]|ирован[аоы]?|л[аои]сь|лся)\b|"
    + EXPERIENCED.pattern
)
ATTRIBUTE = re.compile(
    r"[а-я]{3,}(?:ый|ий|ой|ая|яя|ое|ее|ые|ие|ую|юю|ого|его|ому|ему|ым|им|ых|их)"
)
ROLE = re.compile(
    r"\b(?:заказчик|исполнител|подрядчик|получател|отправител|поставщик|покупател)\w*\b"
)
STRICT = re.compile(
    r"\b(?:запрещ\w*|нельзя|кроме|только|кажд\w*|все(?:х|м|ми)?|или|либо)\b"
)
STATE = re.compile(r"\b(?:есть|имеется|доступ[не]\w*|работает|в наличии)\b")
INDEX = re.compile(r"^\s*\d+[.)]\s+(?=[А-ЯЁа-яё])")


@dataclass(frozen=True)
class Claim:
    text: str
    action: str
    objects: tuple
    relations: tuple
    values: tuple[Measure, ...]
    status: str
    roles: tuple
    markers: tuple
    contextual: bool = False
    inherited_negation: bool = False
    coordinated_with: str = ""
    # Only populated for the local checklist comparison. Keep the order
    # of a part and its genitive owner separate from the sorted noun bag.
    item: tuple[str, ...] = ()

    @property
    def exclusions(self):
        return {word for prep, word in self.relations if prep == "без"}

    @property
    def has_invalid_measure(self):
        return any(value.role == "invalid" for value in self.values)

    def matches(self, other):
        # Equal parser failures are not equal measurements.
        if self.has_invalid_measure or other.has_invalid_measure:
            return False
        return (self.objects, self.relations, self.roles, self.markers) == (
            other.objects,
            other.relations,
            other.roles,
            other.markers,
        ) and Counter(self.values) == Counter(other.values)


def lexical(text):
    """Keep the original for measurements. Operators and units have no second role."""
    return VALUE.sub(" ", numeric_text(text))


def negative_scope(plain):
    """Resolve a single negated past predicate, its patient and optional location."""
    plain = lexical(plain)
    if NEGATIVE.findall(plain) != ["не"] or PENDING.search(plain):
        return None
    words = TOKEN.findall(plain.removeprefix("а "))
    if "не" not in words:
        return None
    i = words.index("не")
    j = i + 1
    if j < len(words) and re.fullmatch("был[аои]?", words[j]):
        j += 1
    if (
        j == len(words)
        or COMPLETE.fullmatch(words[j])
        or not (RESULT.fullmatch(words[j]) or re.fullmatch("[а-я]{3,}ли", words[j]))
    ):
        return None
    # A leading preposition stops at the head of its noun phrase. It does
    # not govern a second noun just because the predicate comes last.
    location = []
    patient = []
    for side in (words[:i], words[j + 1 :]):
        target = patient
        for word in side:
            if word in RELATIONS:
                if location or word not in {"на", "в", "у"}:
                    return None
                target = location
            else:
                target.append(word)
                if not ATTRIBUTE.fullmatch(word):
                    target = patient
        if target is location:
            return None
    if (
        not patient
        or not all(ATTRIBUTE.fullmatch(w) for w in patient[:-1])
        or len(patient[-1]) < 3
        or not patient[-1].isalpha()
        or patient[-1] in FUNCTIONAL
        # A bare neuter form could be an adverb or a qualification of
        # completion. It cannot safely introduce a new subject on its own.
        or not location
        and patient[-1].endswith(("о", "е"))
        or GENERIC.fullmatch(patient[-1])
        or COMPLETE.fullmatch(stem(patient[-1]))
        or known_operation(patient[-1])
    ):
        return None
    return words[j], {stem(w) for w in patient}, {stem(w) for w in location}


def paired_times(text, values):
    """A date followed immediately by a time specifies one point in time."""
    if not any(v.target == "clock" for v in values) or len(values) < 2:
        return values
    numeric = numeric_text(text)
    spans = list(VALUE.finditer(numeric))
    if len(spans) != len(values):
        return values
    result = []
    for i, value in enumerate(values):
        if (
            value.target == "clock"
            and result
            and result[-1].target in {"date", "day"}
            and value.operator == "="
            and result[-1].operator != "[]"
            and value.value.isdigit()
            and result[-1].value.isdigit()
            and normalize(numeric[spans[i - 1].end() : spans[i].start()]) in {"", "в"}
        ):
            day = result.pop()
            value = replace(
                day,
                target=day.target + "+clock",
                value=str(int(day.value) * 86400 + int(value.value)),
            )
        result.append(value)
    return tuple(result)


def parse(text, report):
    plain = normalize(text)
    if report:
        plain = STATUS_LABEL.sub("", plain)
    language = lexical(plain)
    words = TOKEN.findall(ACCESS.sub("доступ к", language))
    negative = NEGATIVE.search(language) or PROHIBITION.search(language)
    refused = report and REFUSAL.search(language)
    verbs = [
        (i, operation(w))
        for i, w in enumerate(words)
        if not (
            COMPLETE.fullmatch(w)
            or WRAPPER.fullmatch(w)
            or PROHIBITION.fullmatch(w)
            or report
            and MODAL.fullmatch(w)
            or (
                negative
                and not refused
                and i
                and words[i - 1] in RELATIONS
                and not RESULT.fullmatch(w)
            )
            or w.endswith(("тель", "теля", "тели"))
        )
        and w not in FUNCTIONAL
        and (
            known_operation(w)
            or REQUEST.fullmatch(w)
            or re.fullmatch(r"[а-я]{3,}(?:ирован|ован|лен)[аоы]?", w)
        )
    ]
    verb_form = RESULT if report else REQUEST
    # The generic suffix test requires a longer stem to avoid treating
    # nouns as predicates. A recognised verb can have a short passive.
    main = next(
        (
            (i, action)
            for i, action in verbs
            if verb_form.fullmatch(words[i])
            or report
            and SHORT_PASSIVE.fullmatch(words[i])
        ),
        None,
    )
    if refused:
        # A refusal governs an infinitive or a prepositional complement.
        # Registering the refusal is a different event from doing the work.
        main = next(
            (
                (i, action)
                for i, action in verbs
                if REQUEST.fullmatch(words[i]) or i and words[i - 1] in RELATIONS
            ),
            main,
        )
    index, action = main or (verbs[0] if verbs else (-1, ""))
    objects = []
    relations = []
    roles = []
    markers = []
    relation = ""
    for i, word in enumerate(words):
        if i == index or COMPLETE.fullmatch(word) or WRAPPER.fullmatch(word):
            relation = ""
            continue
        if word in RELATIONS:
            relation = word
            continue
        if PROHIBITION.fullmatch(word) or (
            ABSENCE.fullmatch(word) and (word.endswith("т") or PAST.fullmatch(word))
        ):
            # A predicate of absence is not another owner of the property.
            relation = ""
            continue
        # A suffix alone does not turn a preposition's complement into
        # a predicate. The selected predicate already ends the phrase above.
        if index < 0 and PAST.fullmatch(word) and i and words[i - 1] not in RELATIONS:
            relation = ""
        if word == "и" or word in FUNCTIONAL and word != "а":
            continue
        if word in AGENTS and i < index:
            continue
        if word.isdigit():
            continue
        if not word.isalpha() or len(word) == 1 or word.isascii():
            markers.append(word)
        else:
            objects.append(stem(word))
            # Preserve the grammatical form of the recipient, independently
            # of whether the sentence uses active or passive voice.
            if (
                action in {"transfer", "grant"}
                and not relation
                and word.endswith(("у", "ю"))
            ):
                roles.append(word)
        if relation:
            relations.append((relation, stem(word)))
    status = "unknown"
    contextual = False
    if report:
        issue = completion_issue(plain)
        # A nominal operation governed by another noun or a preposition
        # describes the purpose of that event, not its completed predicate.
        dependent = (
            not main
            and index > 0
            and (
                words[index - 1] in RELATIONS
                or words[index - 1].endswith(("ние", "цию", "ция", "ость"))
            )
        )
        if (
            CONDITIONAL.search(plain)
            or PARTIAL.search(plain)
            or PROGRESS.search(plain)
            or MODAL.search(plain)
            or refused
            and "не" in words
            or "?" in plain
        ):
            status = "uncertain"
        elif (
            issue == "conflict"
            or NEGATIVE.search(language)
            or re.search(r"\bне[а-я]{3,}ен[аоы]?\b", language)
        ):
            status = "denied"
        elif (
            issue
            or PENDING.search(plain)
            or re.search(r"\bнача(?:т[аоы]?|л(?:ся|[аио]сь))\b", language)
            or not main
            and any(
                w.endswith(("ят", "ат", "ют", "ут"))
                and ACTION_PATTERN.fullmatch(w[:-2] + "ить")
                for w in words
            )
            or main
            and words[index].endswith("ят")
            and not SHORT_PASSIVE.fullmatch(words[index])
        ):
            status = "uncertain"
        elif dependent or any(
            REQUEST.fullmatch(w) and not w.endswith("ности") for w in words
        ):
            # A nominal property or observation can qualify a separate
            # result. Neither proves completion on its own.
            status = "uncertain"
            contextual = dependent or bool(PAST.search(language))
        elif main and any(
            a != action and ACTION_PATTERN.fullmatch(words[i]) for i, a in verbs
        ):
            # A completed predicate may govern the name of a different
            # operation. It is not necessarily the result of that operation.
            status = "indirect"
        elif main or any(COMPLETE.fullmatch(w) for w in words):
            status = "done"
        elif STATE.search(plain) or EXPERIENCED.search(language):
            status = "asserted"
        elif PAST.search(language):
            # A past predicate next to a nominal operation does not in
            # itself say the operation was completed.
            status = "indirect" if action else "asserted"
    if status == "denied" and relations and (scope := negative_scope(plain)):
        # A preposed location may otherwise swallow the grammatical subject.
        _, patient, location = scope
        relations = [(p, w) for p, w in relations if w not in patient or w in location]
    return Claim(
        text,
        action or "",
        tuple(sorted(objects)),
        tuple(sorted(relations)),
        paired_times(text, tuple(measures(text))),
        status,
        tuple(sorted(roles + ROLE.findall(plain))),
        tuple(markers + STRICT.findall(plain)),
        contextual,
    )


def nominal_prohibition(group):
    """Keep the leading location on each noun under one shared prohibition."""
    location = []
    words = TOKEN.findall(normalize(group[0].text))
    if words and words[0] in {"на", "в", "у"}:
        for word in words[1:]:
            location.append((words[0], stem(word)))
            if not ATTRIBUTE.fullmatch(word):
                break
    names = {name for _, name in location}
    return [
        replace(
            part,
            objects=tuple(sorted(names.union(part.objects))),
            relations=tuple(sorted(set(location).union(part.relations))),
            inherited_negation=True,
        )
        for part in group
    ]


def listed_property(part):
    """A noun with modifiers can continue a list. A new predicate or ID cannot."""
    if part.status != "unknown" or part.relations or part.values or part.markers:
        return False
    words = TOKEN.findall(normalize(part.text))
    return bool(words) and (
        all(ATTRIBUTE.fullmatch(w) for w in words[:-1])
        or all(genitive(w) for w in words[1:])
    )


def nominal_stem(word):
    """Strip a productive verbal noun suffix, retaining the entire base."""
    if known_operation(word):
        return operation(word)
    for ending in ("ивание", "ывание", "ание", "ение", "ка", "ку"):
        if word.endswith(ending) and len(word) >= len(ending) + 4:
            return word[: -len(ending)]
    return ""


def shared_predicate(groups, action, report, *, qualified):
    """Remove just the predicate (and a possible leading actor) from the list."""
    head, tail = groups[0], groups[-1]

    def nominal():
        word = head.pop(0)
        if base := nominal_stem(word):
            return base
        # A suffixless event noun needs both governed genitives and
        # their shared complement. Keep its full form for comparison.
        if (
            qualified
            and len(word) >= 5
            and word[-1] not in "аеёиоуыэюя"
            and all(len(g) == 1 and genitive(g[0]) for g in groups)
        ):
            return word
        return ""

    marked = [(g, w) for g in groups for w in g if COMPLETE.fullmatch(w)]
    if marked:
        if len(marked) != 1 or not report:
            return ""
        ((group, word),) = marked
        if not RESULT.fullmatch(word) or (head[0] != word and tail[-1] != word):
            return ""
        group.remove(word)
        if not head:
            return ""
        return nominal()
    if report:
        # A past-tense wrapper can have a leading actor. Check both its
        # infinitive and its completed form to exclude an ongoing process.
        for i, word in enumerate(head[:2]):
            if not PAST.fullmatch(word):
                continue
            base = operation(word)
            if not base or len(head) <= i + 1:
                continue
            infinitive = re.sub(r"л[аои]?$", "ть", word)
            ending = "ен" if infinitive.endswith("ить") else "ан"
            if WRAPPER.fullmatch(infinitive) and COMPLETE.fullmatch(base + ending):
                del head[: i + 1]
                return nominal()
    if not report and not action:
        return nominal()
    if len(groups) == 1:
        return ""
    predicates = [
        (i, j, operation(w))
        for i, words in enumerate(groups)
        for j, w in enumerate(words)
        if (
            operation(w) == action
            if action
            else PAST.fullmatch(w) and RESULT.fullmatch(w)
        )
    ]
    if len(predicates) != 1:
        return ""
    ((i, j, predicate),) = predicates
    words = groups[i]
    if report and qualified and not action and words[j].endswith("ели"):
        # Preserve the vowel lost by operation() in the active past.
        predicate = words[j]
    if report and i == 0 and j == 1 and len(words) > 2 and RESULT.fullmatch(words[j]):
        del words[: j + 1]
    elif (i == j == 0) or (report and i == 1 and j == len(words) - 1):
        del words[j]
    else:
        return ""
    return predicate


def shared_complement(groups):
    """Keep one complement outside both patients, on either side of the verb."""

    def modifier(word):
        return ATTRIBUTE.fullmatch(word) or word.endswith(("ом", "ем"))

    positions = [
        (words, i) for words in groups for i, w in enumerate(words) if w in RELATIONS
    ]
    if not positions:
        return ()
    if len(positions) != 1:
        return None
    ((words, start),) = positions
    end = start + 1
    if end == len(words):
        return None
    while end + 1 < len(words) and modifier(words[end]):
        end += 1
    initial = words is groups[0] and (
        start == 0
        or start == 1
        and (RESULT.fullmatch(words[0]) or REQUEST.fullmatch(words[0]))
    )
    final = words is groups[-1] and (
        end == len(words) - 1 or end == len(words) - 2 and RESULT.fullmatch(words[-1])
    )
    if not (initial or final):
        return None
    relations = tuple((words[start], stem(w)) for w in words[start + 1 : end + 1])
    del words[start : end + 1]
    return relations


def genitive(word):
    return word.endswith(("а", "я", "и", "ы", "ов", "ев", "ей"))


def item_parts(words):
    """Keep local adjectives with their head, never with a shared genitive."""
    if not words or any(w in RELATIONS or not w.isalpha() for w in words):
        return None
    i = next((i for i, w in enumerate(words) if not ATTRIBUTE.fullmatch(w)), None)
    if i is None:
        return None
    owner = words[i + 1 :]
    if any(not (ATTRIBUTE.fullmatch(w) or genitive(w)) for w in owner):
        return None
    return [words[i], *words[:i]], owner


def item_stem(word):
    if ATTRIBUTE.fullmatch(word):
        return stem(word)
    root = _quantities.quantity_stem(word)
    # Mobile е in the nominative -ец disappears before case endings.
    if len(root) > 4 and root.endswith("ец"):
        return root[:-2] + "ц"
    return root


def shared_patient(group, groups, report):
    """Two coordinated verbs with a single overt direct object."""
    if len(group) != 2 or min(map(len, groups)) != 1:
        return None
    bare = 0 if len(groups[0]) == 1 else 1
    owner = group[1 - bare]
    if (
        any(c.relations or c.contextual for c in group)
        or len(owner.values) > 1
        or group[bare].values
        and (group[bare].values != owner.values or any(measures(group[bare].text)))
    ):
        return None
    predicates = []
    patient = []
    for words in groups:
        if report:
            found = [
                w
                for w in words
                if RESULT.fullmatch(w) and w.endswith(("л", "ла", "ли", "ло"))
            ]
        else:
            found = [w for w in words if REQUEST.fullmatch(w)]
        if len(found) != 1 or found[0] not in (words[0], words[-1]):
            return None
        predicates.append(found[0])
        patient.extend(w for w in words if w != found[0])
    if not patient or any(not w.isalpha() or w in RELATIONS for w in patient):
        return None
    if report and predicates[0][-1] != predicates[1][-1]:
        return None
    names = tuple(sorted(map(stem, patient)))
    item = tuple(map(item_stem, patient))
    return [
        replace(
            c, action=operation(verb), objects=names, item=item, values=owner.values
        )
        for c, verb in zip(group, predicates, strict=True)
    ]


def joint_items(text, claims, *, report):
    """Resolve nominal operations and the two patients of a shared predicate."""
    if not claims:
        return claims
    text = INDEX.sub("", text)
    if not SENTENCE.search(text):
        return sentence_items(text, claims, report)
    # Keep the already checked claims and their statuses. A neighbouring
    # sentence can neither supply a missing owner nor cancel a local binding.
    result = []
    start = 0
    for sentence in sentences(text):
        end, offset = start, 0
        while end < len(claims):
            part = claims[end].text
            index = sentence.find(part, offset)
            if index < 0:
                break
            offset = index + len(part)
            end += 1
        if end > start:
            result.extend(sentence_items(sentence, claims[start:end], report))
            start = end
    return result if start == len(claims) else claims


def sentence_items(text, claims, report):
    # Leave a trailing numerical clause intact for the measurement checks.
    if len(claims) > 3:
        return claims
    group = claims[:2]
    first = group[0]
    if len(group) == 1 and report and first.relations:
        # property_lists can retain both complements in one statement.
        pieces = COORDINATED.split(first.text)
        if len(pieces) == 2:
            group = [replace(first, text=p) for p in pieces]
    if any(
        any(v.role != "id:" for v in c.values)
        or c.roles
        or c.markers
        or c.inherited_negation
        or report
        and c.status not in ("done", "asserted")
        for c in group
    ):
        return claims
    prefix = normalize(" и ".join(c.text for c in group))
    plain = normalize(text)
    if plain != prefix and not (
        len(claims) == 3
        and claims[2].values
        and plain == prefix + ", " + normalize(claims[2].text)
    ):
        return claims
    actions = {c.action for c in group if c.action}
    if STATE.search(prefix):
        return claims
    groups = [
        [
            w
            for w in TOKEN.findall(lexical(normalize(c.text)))
            if w not in FUNCTIONAL and not WRAPPER.fullmatch(w)
        ]
        for c in group
    ]
    if all(groups) and (patients := shared_patient(group, groups, report)):
        return patients + claims[2:]
    if len(actions) > 1:
        return claims
    relations = shared_complement(groups)
    if relations is None or not all(groups):
        return claims
    predicate = shared_predicate(
        groups,
        next(iter(actions), ""),
        report,
        qualified=len(groups) == 2 and bool(relations),
    )
    if not predicate:
        return claims
    parts = []
    for words in groups:
        if not (part := item_parts(words)):
            return claims
        parts.append(part)
    shared = parts[-1][1]
    items = []
    for c, (head, owner) in zip(group, parts, strict=True):
        # A code on a part (or a bare code) is never an owner's number.
        if c.values and not (
            owner
            and len(c.values) == 1
            and c.values[0].target == _quantities.quantity_stem(owner[-1])
        ):
            return claims
        words = head + (owner or shared)
        items.append(
            replace(
                c,
                action=predicate,
                relations=relations,
                values=c.values if owner else group[-1].values,
                objects=tuple(sorted(map(stem, words))),
                item=tuple(map(item_stem, words)),
            )
        )
    return items + claims[2:]


def property_lists(sentence, group):
    """Keep contiguous complements with their predicate, even before a new clause."""
    boundaries = list(COORDINATED.finditer(sentence))
    if len(boundaries) != len(group) - 1:
        return group
    result = []
    i = 0
    while i < len(group):
        head = group[i]
        plain = normalize(head.text)
        end = i
        if (
            head.action == "record"
            or STATE.search(plain)
            or re.search(r"\bне (?:только|лишь)\b", plain)
            or re.search(r"\s[а-я]+[еиюяау]т(?:ся)?\s", plain)
            or head.status == "done"
            and any(p in {"на", "в", "у"} for p, _ in head.relations)
        ):
            while end + 1 < len(group) and listed_property(group[end + 1]):
                end += 1
        if end != i:
            left = boundaries[i - 1].end() if i else 0
            right = boundaries[end].start() if end < len(boundaries) else len(sentence)
            head = parse(sentence[left:right], True)
        result.append(head)
        i = end + 1
    return result


def coordinated(sentence, report):
    pieces = [piece.strip() for piece in COORDINATED.split(sentence) if piece.strip()]
    group = []
    for piece in pieces:
        plain = normalize(piece)
        if report and not PARTIAL.search(plain) and not PROGRESS.search(plain):
            contrast = re.split(
                r",\s+(?:но|однако)\s+", piece, maxsplit=1, flags=re.IGNORECASE
            )
            if (
                len(contrast) == 2
                and (
                    ABSENCE.search(normalize(contrast[1]))
                    or "без" in TOKEN.findall(normalize(contrast[0]))
                    or any(negative_scope(normalize(part)) for part in contrast)
                )
                and not standalone_status(normalize(contrast[1]))
            ):
                group.extend(parse(part, report) for part in contrast)
                continue
        if report and group and completion_issue(plain) and standalone_status(plain):
            group[-1] = replace(group[-1], status="uncertain", contextual=False)
        else:
            group.append(parse(piece, report))
    if report and len(group) > 1:
        group = property_lists(sentence, group)
    if len(group) < 2:
        return group
    head = group[0]
    if report and len(group) == 2 and head.action and head.action == group[1].action:
        # A bare object can qualify its coordinated result, never a result
        # from a different sentence merely selected alongside it.
        for i, part in enumerate(group):
            other = group[1 - i]
            if (
                part.status == "denied"
                and other.status == "done"
                and not part.relations
            ):
                group[i] = replace(part, coordinated_with=other.text)
    operator = ABSENCE if report else PROHIBITION
    if (
        all(not p.action and p.status in {"unknown", "denied"} for p in group)
        and all(not p.relations for p in group[1:])
        and sum(bool(operator.search(normalize(p.text))) for p in group) == 1
    ):
        # A single nominal assertion can have a list as its subject,
        # including a predicate placed after the last noun.
        return [parse(sentence, report)] if report else nominal_prohibition(group)
    if report and head.exclusions:
        # A second predicate can govern the previously excluded property
        # without repeating the subject. Do not borrow it across a new noun.
        owner = set(head.objects) - {term for _, term in head.relations}
        for i, part in enumerate(group[1:], 1):
            if (
                part.relations
                or part.status == "denied"
                or not head.exclusions.intersection(part.objects)
            ):
                continue
            verbs = {
                stem(w)
                for w in TOKEN.findall(normalize(part.text))
                if RESULT.fullmatch(w)
                or re.fullmatch(r"[а-я]{3,}(?:[еиуюая]т)(?:ся)?", w)
            }
            if owner and verbs and set(part.objects) <= head.exclusions | verbs:
                group[i] = replace(
                    part, objects=tuple(sorted(owner.union(part.objects)))
                )
    # Keep a list of properties under its single governing preposition or
    # absence predicate. A second predicate starts its own claim.
    if (head.exclusions or ABSENCE.search(normalize(head.text))) and all(
        not p.action
        and p.status == "unknown"
        and not p.relations
        and not p.values
        and not head.exclusions.intersection(p.objects)
        for p in group[1:]
    ):
        return [parse(sentence, report)]
    predicates = [p for p in group if p.action or p.status in {"done", "asserted"}]
    # A bare third-person pronoun can refer to the sole participant.
    # A new object, property or identifier has its own scope.
    excluded = head.exclusions
    primary = tuple(w for w in head.objects if w not in excluded)
    if (
        head.action
        and len(primary) == 1
        and not head.roles
        and all(p == "без" for p, _ in head.relations)
        and not head.markers
        and (not head.values or len(head.values) == 1 and head.values[0].role == "id:")
    ):
        for i, part in enumerate(group[1:], 1):
            if (
                not part.action
                or (excluded and (not report or part.status != "denied"))
                or part.values
                or part.relations
                or part.markers
                or part.roles
                or len(part.objects) != 1
                or not re.search(r"\b(?:он[аои]?|его|ее|их)\b", normalize(part.text))
            ):
                break
            group[i] = replace(part, objects=primary, values=head.values)
    owners = [p for p in group if p.objects]
    if len(predicates) == 1:
        parent = predicates[0]
        plain = lexical(normalize(parent.text))
        shared_negative = bool(
            (NEGATIVE.search(plain) or PROHIBITION.search(plain))
            and not PENDING.search(plain)
        )
        for i, part in enumerate(group):
            if not part.action and part.status == "unknown":
                group[i] = replace(
                    part,
                    action=parent.action,
                    status=parent.status,
                    inherited_negation=shared_negative,
                )
            elif not report and part is parent and shared_negative:
                group[i] = replace(part, inherited_negation=True)
    elif len(owners) == 1:
        parent = owners[0]
        group = [
            replace(
                p,
                objects=parent.objects,
                values=parent.values,
                relations=parent.relations,
                markers=parent.markers,
                roles=parent.roles,
            )
            if p.action and not p.objects
            else p
            for p in group
        ]
    return group


def sentences(text):
    start = 0
    for boundary in SENTENCE.finditer(text):
        part = text[start : boundary.start()]
        # A scale abbreviation consumed by the quantity parser is internal
        # to a noun phrase. Keep offsets and spelling in the original text.
        if part.endswith(".") and numeric_text(part)[-1:].isdigit():
            continue
        yield part
        start = boundary.end()
    yield text[start:]


def clauses(text, report):
    result = []
    for sentence in sentences(INDEX.sub("", text)):
        plain = normalize(sentence)
        if not plain:
            continue
        if (
            report
            and result
            and (
                re.match(r"^нет(?:$|[,.!])", plain)
                or standalone_status(plain)
                and (completion_issue(plain) or NEGATIVE.search(plain))
                or PARTIAL.search(plain)
                and parse(sentence, True).action == result[-1].action
            )
        ):
            result[-1] = replace(result[-1], status="uncertain", contextual=False)
            continue
        result.extend(coordinated(sentence, report))
    return result
