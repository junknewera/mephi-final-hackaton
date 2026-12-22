"""Look for hard counterevidence in the original fragments cited by a proof."""

import re
from dataclasses import dataclass, field, replace
from itertools import pairwise
from os.path import commonprefix

from .qwen_claims import (
    ABSENCE,
    ACCESS,
    ATTRIBUTE,
    COMPLETE,
    COORDINATED,
    COUNT,
    FUNCTIONAL,
    GENERIC,
    MONEY,
    NEGATIVE,
    OPPOSITES,
    PAST,
    PROHIBITION,
    REFUSAL,
    RELATIONS,
    REQUEST,
    RESULT,
    ROLE,
    STATE,
    TOKEN,
    VALUE,
    VERBS,
    WRAPPER,
    Claim,
    clauses,
    known_operation,
    lexical,
    listed_property,
    negative_scope,
    nominal_stem,
    numeric_text,
    operation,
    parse,
    stem,
)
from .qwen_quantities import quantity_stem
from .rules_core import normalize
from .rules_tasks import FIELD_DIRECTIVE
from .rules_tasks_extract import (
    ACTION_PATTERN,
    PENDING,
    PROGRESS,
    REASON,
    standalone_status,
)

CLARIFIABLE = {
    "object",
    "binding",
    "outcome",
    "conflict",
    "gap",
    "result",
    "incomplete",
}
# Existing parser labels with overlapping outcomes can be disambiguated
# semantically. Different concrete operations stay separate by default.
RESULT_KINDS = (
    {"inspect", "test", "measure", "monitor", "analyze"},
    {"prepare", "create", "develop", "manufacture"},
    {"transfer", "deliver", "mail", "grant"},
    {"document", "record", "register"},
)
BLOCKS = {
    "invalid_reverse": "При обратной проверке получен некорректный ответ или неверные ссылки.",
    "": "В приведённых фрагментах отчёта подтверждены результаты по условию.",
    "slice": "Сверке доступна лишь часть указанного абзаца отчёта.",
    "injection": "Фрагмент содержит инструкции для модели. Сверьте оригинал.",
    "conflict": "Обнаружено возможное противоречие между условием и отчётом.",
    "unlinked": "Заявлено противоречие без ссылки на отчёт. Проверьте вручную.",
    "context": "Не удалось исключить наличие проверяемого условия.",
    "denied": "В отчёте найден отказ или противоположный результат.",
    "binding": "По описанию результата нельзя однозначно установить участников или условия выполнения.",
    "outcome": "Из описания неясно, выполнена ли работа или только назван ожидаемый результат.",
    "substitution": "В отчёте указаны другие свойства объекта либо действие относится к другому предмету.",
    "rules": "Локальная проверка выявила расхождение. Сверьте текст, реквизиты и значения в документах.",
    "scope": "Сопоставьте формальные условия требования с результатами локальных проверок.",
    "incomplete": "Не все перечисленные работы или объекты подтверждены в отчёте.",
    "gap": "В приведённом описании результата подтверждены не все условия задания.",
    "missing": "В проверенном отчёте не найдено основания, по которому можно установить выполнение задания.",
    "status": "В отчёте есть ограничение, отрицание или незавершённое действие.",
    "quantity": "Проверьте значения, единицы и принадлежность чисел нужному объекту.",
    "role": "Проверьте исполнителя, адресата и направление действия.",
    "object": "Проверьте, о том ли объекте и его свойствах говорится в отчёте.",
    "action": "Указанное действие может отличаться от требуемого.",
    "result": "Нет явного результата работы в выбранных фрагментах.",
    "condition": "Проверьте, что соблюдены все ограничения требования.",
}


def content(text):
    """Object terms, excluding predicates, grammatical words and participants."""
    return {
        stem(w)
        for w in TOKEN.findall(GENERIC.sub(" ", lexical(text)))
        if len(w) > 2
        and w.isalpha()
        and not COUNT.fullmatch(w)
        and w not in FUNCTIONAL | RELATIONS
        and not any(
            p.fullmatch(w)
            for p in (
                COMPLETE,
                WRAPPER,
                ROLE,
                VERBS,
                ACTION_PATTERN,
                REQUEST,
                PAST,
                STATE,
            )
        )
    }


def direct(text):
    text = ACCESS.sub("доступ к", lexical(text))
    return content(
        re.split(r"\s+(?:в|на|у|из|около|для|при|к|с|без)\s+", text, maxsplit=1)[0]
    )


def attributes(text):
    return {
        stem(w)
        for w in TOKEN.findall(lexical(normalize(text)))
        if ATTRIBUTE.fullmatch(w) and not w.endswith("ние")
    }


@dataclass
class Evidence:
    need: Claim
    prohibition: bool = False
    contextual: bool = False
    positive: list = field(default_factory=list)
    negative: list = field(default_factory=list)
    uncertain: list = field(default_factory=list)
    quantity: list = field(default_factory=list)
    opposed: dict = field(default_factory=dict)
    details: set = field(default_factory=set)
    reviewable: bool = False


def different_identifier(left, right):
    """A negation of another explicitly marked instance is not counterevidence."""
    for v in left.values:
        if not v.role.startswith("id"):
            continue
        codes = {w.value for w in right.values if v.same_slot(w)}
        if not codes and v.target:
            codes = {
                w.value
                for w in right.values
                if w.role.startswith("id") and w.target == v.target
            }
        if codes and v.value not in codes:
            return True
    return False


def nominal_action(word):
    """Resolve case before using the same operation names as the claims parser."""
    action = known_operation(word) or known_operation(stem(word) + "ь")
    if action:
        return action.lastgroup
    lemma = re.sub(r"(?<=ни)[яию]$", "е", word)
    return nominal_stem(re.sub(r"(?<=к)[иеу]$", "а", lemma))


def postponed_action(fact):
    """A moved operation on a numbered item, distinct from moving the item."""
    if fact.action != "move" or not fact.values:
        return ""
    plain = normalize(fact.text)
    if NEGATIVE.search(plain):
        return ""
    words = TOKEN.findall(lexical(plain))
    for i, word in enumerate(words):
        if RESULT.fullmatch(word) and operation(word) == fact.action:
            subject = words[:i] or words[i + 1 :]
            break
    else:
        return ""
    targets = {v.target for v in fact.values if v.role == "id:"}
    if not any(quantity_stem(w) in targets for w in subject[1:]):
        return ""
    return nominal_action(subject[0])


def counterevent(fact):
    """Resolve the action governed by a refusal or a plan for comparison only."""
    if action := postponed_action(fact):
        return replace(fact, action=action, status="uncertain", contextual=False)
    if fact.action or fact.status not in ("denied", "uncertain"):
        return fact
    plain = normalize(fact.text)
    if REFUSAL.search(plain):
        prepositions = {"от", "в"}
    elif PENDING.search(plain):
        prepositions = {"к"}
    else:
        return fact
    for prep, word in pairwise(TOKEN.findall(lexical(plain))):
        if prep in prepositions and (action := nominal_action(word)):
            # An identifier on a location or beneficiary cannot replace
            # the direct object of the refused operation.
            indirect = {w for p, w in fact.relations if p != prep}
            indirect.add(stem(word))
            return replace(
                fact,
                action=action,
                objects=tuple(w for w in fact.objects if w not in indirect),
                relations=tuple((p, w) for p, w in fact.relations if p != prep),
            )
    return fact


def same_event(left, right):
    """Match the subject without making a missing count or inflection decisive."""
    if left.action and right.action and left.action != right.action:
        # A refused infinitive can have a raw stem where the corresponding
        # verbal noun already has a canonical parser label.
        if not REFUSAL.search(normalize(right.text)):
            return False
        action = known_operation(right.action + "ь")
        if not action or action.lastgroup != left.action:
            return False
        right = replace(right, action=left.action)
    if different_identifier(left, right):
        return False
    if (
        left.roles
        and right.roles
        and not {stem(w) for w in left.roles}.intersection(stem(w) for w in right.roles)
    ):
        return False
    # A count and its governing identifiers identify the event even when
    # word order changes which nouns follow the preposition. Compare the
    # values later, otherwise a correction would describe a different event.
    if (
        left.action
        and left.action == right.action
        and any(
            v.scope
            and v.scope == w.scope
            and v.target
            and not v.symbol
            and v.same_slot(w)
            for v in left.values
            for w in right.values
        )
    ):
        return True
    if (
        left.relations
        and right.relations
        and any(
            p == q and a != b and (p, a) not in right.relations
            for p, a in left.relations
            for q, b in right.relations
        )
    ):
        return False
    plain = normalize(left.text)
    head = subjects(left) & content(plain) or subjects(left)
    if head and head <= set(right.objects) or left.matches(right):
        return True
    return bool(
        right.status in ("denied", "uncertain")
        and left.action
        and left.action == right.action
        and shortened_reference(left, head, right, set(right.objects))
    )


def independent_absence(need, fact):
    """Distinguish a missing property at a location from a missing result."""
    if not need.action or fact.status != "denied":
        return False
    plain = normalize(fact.text)
    owners = subjects(need)
    if not ABSENCE.search(plain):
        scope = negative_scope(plain)
        if not scope:
            return False
        _, patient, location = scope
        return bool(owners and owners == location and patient.isdisjoint(need.objects))
    if fact.action:
        return False
    locations = {w for p, w in fact.relations if p in {"на", "в", "у"}}
    return bool(
        owners
        and owners <= locations
        and subjects(fact).intersection(content(plain))
        and subjects(fact).isdisjoint(need.objects)
        and not any(
            content(commonprefix((name, detail)))
            for name in set(need.objects) - owners
            for detail in subjects(fact)
        )
    )


def outside_event(need, fact, anchors):
    """A prior state or a predicate about cost does not deny the work."""
    if not need.action or fact.status != "denied":
        return False
    before, negation, after = normalize(fact.text).partition(" не ")
    if not negation or NEGATIVE.search(before) or NEGATIVE.search(after):
        return False
    words = TOKEN.findall(before)
    if not words:
        return False
    # A named operation can be the complement of the cost, even
    # when the subject of the price statement follows the predicate.
    if (
        not MONEY.search(normalize(need.text))
        and re.match(r"[а-я]+л(?:[аои]сь|ся)\b", after)
        and (
            MONEY.match(before)
            or MONEY.fullmatch(words[-1])
            or MONEY.match(after.partition(" ")[2])
        )
    ):
        return True
    if (
        any(prep == "до" for prep, _ in need.relations)
        or any(not v.role.startswith("id") for v in need.values + fact.values)
        or not any(
            prep in {"до", "перед"}
            and (operation(noun) == need.action or noun in {"начала", "началом"})
            for prep, noun in pairwise(words)
        )
    ):
        return False
    # Require the actual subject of a cited completion in the same case.
    # A genitive complement of the event alone does not name a prior state.
    return any(
        word in words and stem(word) in subjects(anchor)
        for anchor in anchors
        if anchor.status == "done"
        and anchor.action == need.action
        and same_event(need, anchor)
        for word in TOKEN.findall(normalize(anchor.text))
    )


def independent_detail(need, fact):
    """A property or a separate denied predicate beside a literal completion."""
    if fact.status != "denied" or fact.markers or fact.roles:
        return False
    if fact.values and (
        not need.values
        or any(not v.role.startswith("id") for v in fact.values)
        or different_identifier(need, fact)
    ):
        return False
    if independent_absence(need, fact):
        return True
    actions = {need.action, fact.action}
    plain = normalize(fact.text)
    return bool(
        fact.action
        and (
            need.action in VERBS.groupindex or need.action in ACTION_PATTERN.groupindex
        )
        and len(actions) == 2
        and actions not in OPPOSITES
        and not any(actions <= group for group in RESULT_KINDS)
        and need.matches(fact)
        and NEGATIVE.findall(plain) == ["не"]
        and not PENDING.search(plain)
        and any(
            RESULT.fullmatch(w) and operation(w) == fact.action
            for w in TOKEN.findall(plain)
        )
    )


def focus_prose(source, refs, facts):
    """Scope only clauses within a cited paragraph, retaining every original row."""
    mixed = [r for r in refs if len(facts[r]) > 1]
    if not mixed:
        return facts
    needs = clauses(source, False)
    if len(needs) != 1:
        return facts
    need = needs[0]
    if (
        not need.action
        or len(need.objects) != 1
        or need.relations
        or need.roles
        or any(not v.role.startswith("id") for v in need.values)
        or need.markers
        or prohibition(need)
    ):
        return facts
    scoped = {}
    for ref in mixed:
        group = facts[ref]
        if any(
            f.status == "done" and f.action == need.action and need.matches(f)
            for f in group
        ):
            scoped[ref] = [f for f in group if not independent_detail(need, f)]
    return {**facts, **scoped} if scoped else facts


def property_forms(claim, terms):
    """Compare case forms of a property without merging short owner names."""
    forms = {term: term for term in terms}
    for word in TOKEN.findall(normalize(claim.text)):
        if (len(word) <= 4 or word.endswith("мя")) and (term := stem(word)) in forms:
            forms[term] = (
                word[:-1] + "ен" if word.endswith("мя") else quantity_stem(word)
            )
    return forms


def absent_properties(need, result, detail):
    """A missing property of this object is distinct from a denied operation."""
    plain = normalize(detail.text)
    if (
        detail.status != "denied"
        or PENDING.search(plain)
        or different_identifier(need, detail)
        or different_identifier(result, detail)
    ):
        return set()
    terms = set(detail.objects)
    before = complement = ""
    if ABSENCE.search(plain):
        if detail.action or NEGATIVE.search(ABSENCE.sub(" ", plain)):
            return set()
        before, _, complement = lexical(plain).partition(" нет ")
        if not complement and COORDINATED.search(plain):
            # A final absence predicate can govern the list following
            # the named location. Do not remove nouns from inside it.
            words = TOKEN.findall(lexical(plain))
            names = subjects(result) - need.exclusions
            end = 1 + len(names)
            if (
                names
                and words[0] in {"на", "в", "у"}
                and ABSENCE.fullmatch(words[-1])
                and {stem(w) for w in words[1:end]} == names
            ):
                before = " ".join(words[:end])
                complement = " ".join(words[end:-1])
    elif NEGATIVE.findall(plain) != ["не"]:
        return set()
    elif detail.action == "mount":
        scope = negative_scope(plain)
        if not scope:
            return set()
        verb, terms, location = scope
        owner = subjects(result) - need.exclusions
        location_keys = set(property_forms(detail, location).values())
        if (
            operation(verb) != detail.action
            or not owner
            or not terms.isdisjoint(owner)
            or any(
                not v.role.startswith("id") or v.target not in location_keys
                for v in detail.values
            )
        ):
            return set()
        if location:
            if location_keys != set(property_forms(result, owner).values()):
                return set()
        elif detail.coordinated_with != result.text:
            return set()
    elif detail.action == "record":
        if not any(
            RESULT.fullmatch(w) and operation(w) == detail.action
            for w in TOKEN.findall(plain)
        ):
            return set()
    else:
        # A negated verb proves absence only if it expresses inclusion.
        # Reuse the field grammar in its modal infinitive form. Check which
        # side names the owner before taking the complement as a property.
        before, _, after = lexical(plain).partition(" не ")
        verb, _, complement = after.partition(" ")
        match = re.fullmatch(r"([а-я]+?)(?:а[ею]т|[аи]т)", verb)
        owner = subjects(result) - need.exclusions
        named = content(before)
        if (
            not match
            or not FIELD_DIRECTIVE.fullmatch(f"должен {match[1]}ать")
            or not named
            or not named <= owner
            or named != owner
            and not shortened_reference(result, owner, detail, named)
        ):
            return set()
        terms = {stem(w) for w in TOKEN.findall(complement) if w != "и"}
    requested = property_forms(need, need.exclusions)
    other = terms - (set(result.objects) - need.exclusions)
    observed = set(property_forms(detail, other).values())
    if not observed <= set(requested.values()):
        # Extra nouns governed by the same absence predicate may be
        # unrelated exclusions. Never drop a qualification of one noun.
        items = COORDINATED.split(complement)
        if (
            len(items) < 2
            or not content(before) <= set(result.objects)
            or any(len(TOKEN.findall(item.removeprefix("ни "))) != 1 for item in items)
        ):
            return set()
    return {term for term, key in requested.items() if key in observed}


def confirms_exclusions(need, result, evidence):
    observed = result.exclusions
    for detail in evidence:
        observed.update(absent_properties(need, result, detail))
    return need.exclusions <= observed and not any(
        p == "с" and word in need.exclusions for p, word in result.relations
    )


def event_anchors(need, anchors):
    """Keep distinct positive events even when they share a document row."""
    candidates = [a for a in anchors if not different_identifier(need, a)]
    named = [a for a in candidates if same_event(need, a)]
    if named:
        return named
    actions = [a for a in candidates if need.action and a.action == need.action]
    # When the report renames the subject, an identifier on the direct
    # object still separates its result from other results of that operation.
    codes = {
        v.value for v in need.values if v.role == "id:" and v.target in subjects(need)
    }
    if codes:
        marked = [
            a
            for a in actions
            if any(
                v.role == "id:" and v.target in subjects(a) and v.value in codes
                for v in a.values
            )
        ]
        if marked:
            return marked
    return actions or candidates


def excluded_property(need, owner, fact):
    """A property can be an attribute of a result or the subject located on it."""
    present = need.exclusions.intersection(fact.objects) - fact.exclusions
    if not present or different_identifier(owner, fact):
        return False
    if same_event(owner, fact) and (
        any(p == "с" and word in present for p, word in fact.relations)
        or not fact.action
        and STATE.search(normalize(fact.text))
    ):
        return True
    locations = {word for prep, word in fact.relations if prep in {"на", "в", "у"}}
    names = subjects(owner) - need.exclusions
    # With a final predicate the leading preposition can absorb the subject.
    # Only use the remainder of this location if there is no other head.
    heads = subjects(fact) or (locations - names)
    return bool(
        names
        and names <= locations
        and present.intersection(heads)
        and fact.status == "done"
    )


def identifier_terms(claim, terms):
    """Compare the original words in the same form as Measure.target."""
    roots = {term: term for term in terms}
    for word in TOKEN.findall(normalize(claim.text)):
        if word.isalpha() and (term := stem(word)) in roots:
            roots[term] = quantity_stem(word)
    return set(roots.values())


def shortened_reference(owner, names, fact, terms):
    """Allow an omitted modifier, but retain the noun and its own complete ID."""
    if not owner.values or not fact.values:
        return False
    names = identifier_terms(owner, names - attributes(owner.text))
    terms = identifier_terms(fact, terms)
    if not names <= terms:
        return False
    # A direct object can be a location in the property statement. Preserve
    # the complete identifier and the noun to which it is attached.
    return any(
        v.target in names
        and v.target in terms
        and v.role.startswith("id:")
        and w.role.startswith("id:")
        and v.target == w.target
        and v.value == w.value
        for v in owner.values
        for w in fact.values
    )


def property_mention(need, owner, fact):
    """Keep ambiguous co-mentions for review even without a recognised verb."""
    names = subjects(owner) - need.exclusions
    if not names or different_identifier(owner, fact):
        return False
    # A noun can also be the name of an operation and disappear from
    # fact.objects. Use the original clause only to raise doubt.
    terms = set(fact.objects) | {stem(w) for w in TOKEN.findall(normalize(fact.text))}
    if not (names <= terms or shortened_reference(owner, names, fact, terms)):
        return False
    properties = property_forms(need, need.exclusions - fact.exclusions)
    return not set(properties.values()).isdisjoint(property_forms(fact, terms).values())


def property_lists_in_row(group):
    """Look in both directions for noun phrases sharing a numbered owner's predicate."""
    for i, owner in enumerate(group):
        if owner.status in ("denied", "uncertain") or not any(
            v.role.startswith("id") for v in owner.values
        ):
            continue
        words = TOKEN.findall(lexical(normalize(owner.text)))
        if not words:
            continue
        # A finite predicate before its objects, or a plural predicate
        # following its coordinated subjects and preceding their location.
        if any(
            prep in {"на", "в", "у"}
            and (STATE.fullmatch(w) or RESULT.fullmatch(w) and w.endswith(("ы", "и")))
            for w, prep in pairwise(words)
        ):
            step = -1
        elif re.fullmatch(r"[а-я]+[еиюяау]т(?:ся)?", words[-1]) or RESULT.fullmatch(
            words[-1]
        ):
            step = 1
        else:
            continue
        terms = set(owner.objects)
        for j in range(i + step, len(group) if step == 1 else -1, step):
            part = group[j]
            left = group[j - 1] if step == 1 else part
            if (
                left.text.rstrip().endswith((".", "!", "?", ";"))
                or part.status in ("denied", "uncertain")
                or not listed_property(
                    replace(
                        part,
                        status="unknown",
                        text=normalize(part.text).removeprefix("и "),
                    )
                )
            ):
                break
            terms.update(part.objects)
        if terms - set(owner.objects):
            # Only a warning. A reconstructed list is never a positive witness.
            yield replace(owner, objects=tuple(sorted(terms)), status="unknown")


def competing_subject(need, opposed):
    """A lexical tie can prevent discarding a denial, never prove identity."""
    names = subjects(need) - attributes(need.text)
    return any(
        content(commonprefix((name, other)))
        for claim in opposed
        for other in subjects(claim) - attributes(claim.text)
        for name in names
    )


def property_of(need, anchors, detail, owners):
    """Bind the same nominal detail for both corroboration and contradiction."""
    if not (detail.contextual or detail.status == "unknown") or not detail.values:
        return False
    if not anchors or different_identifier(need, detail):
        return False
    if any(same_event(a, detail) for a in anchors):
        return True
    if not detail.action:
        return False
    # A bare property or possessive may inherit a subject only if the
    # cited operation has a single possible owner. No new noun is allowed.
    names = {w for w in subjects(detail) if w} - attributes(detail.text)
    names -= {stem(w) for w in ("его", "ее", "их")}
    if len(names) != 1 or not any(a.action == detail.action for a in anchors):
        return False
    return len(owners.get(detail.action, ())) == 1


def corrected_count(need, anchors, fact):
    """Compare an uncited update to the quantity actually attributed to the work."""
    if not fact.values or not need.values or not anchors:
        return False
    counts = [
        v
        for v in need.values
        if v.target and not v.symbol and not v.role.startswith("id")
    ]
    if len(counts) != 1:
        return False
    required = counts[0]
    for anchor in anchors:
        if (need.action and anchor.action != need.action) or (
            fact.action and anchor.action != fact.action
        ):
            continue
        for value in anchor.values:
            if (
                not value.target
                or value.symbol
                or value.scope != required.scope
                or value.role != required.role
            ):
                continue
            bound = required
            if not required.same_slot(value):
                # Only a shared identifier can bind a renamed count. For
                # ordinary inflection use the measure's canonical noun.
                if not required.scope or not same_event(anchor, fact):
                    continue
                bound = replace(required, target=value.target)
            # Two cited parts can support the total even though neither
            # reaches it alone. An uncited reading must still be checked.
            if not bound.accepts(value) and (
                fact in anchors
                or not any(
                    other is not anchor
                    and other.action == anchor.action
                    and any(value.same_slot(v) for v in other.values)
                    for other in anchors
                )
            ):
                continue
            if any(
                v.scope == value.scope
                and value.same_slot(v)
                and (v.subject == value.subject or value.scope)
                and _qualifiers(value, anchor) == _qualifiers(v, fact)
                and not bound.accepts(v)
                for v in fact.values
            ):
                return True
    return False


def exclusive_violation(need, fact):
    if "только" not in need.markers or fact.action != need.action:
        return False
    head = subjects(need) - {stem(w) for w in need.roles}
    if not head or not head <= set(fact.objects):
        return False
    return bool(set(fact.roles) - set(need.roles)) or any(
        p == q and a != b and (q, b) not in need.relations
        for p, a in need.relations
        for q, b in fact.relations
    )


def conflicting_detail(need, fact, local):
    """Check all measurements of the object, including uncited corrections."""
    if not need.values or not fact.values:
        return False
    owner = subjects(need)
    for given in fact.values:
        if not given.symbol or given.role.startswith("id"):
            continue
        # A following clause can name just the property or omit the owner.
        # Inherit only a single compatible measurement in this paragraph.
        named = owner.intersection(fact.objects)
        if not named or not any(v.same_slot(given) for v in need.values):
            # Keep nouns that can actually name an owner. Adjectives,
            # possessives and adverbial modifiers describe the measurement.
            words = TOKEN.findall(lexical(normalize(fact.text)))
            heads = {
                stem(w).rstrip("ь")
                for w in words
                if stem(w) in subjects(fact)
                and not ATTRIBUTE.fullmatch(w)
                and w not in {"его", "ее", "их"}
                and not PAST.fullmatch(w)
                and not re.fullmatch(r"[а-я]+ост(?:ь|и|ью)", w)
            }
            candidates = {
                v.subject
                for other in local
                for v in other.values
                if v is not given
                and owner.intersection(other.objects)
                and given.target == v.target
                and given.role == v.role
                and heads <= v.subject | {w.rstrip("ь") for w in owner}
                and any(w.same_slot(v) for w in need.values)
            }
            if len(candidates) != 1:
                continue
            given = replace(given, subject=candidates.pop())
        elif fact.status != "unknown" and not same_event(need, fact):
            continue
        required = [v for v in need.values if v.same_slot(given)]
        if required and not any(v.accepts(given) for v in required):
            return True
    return False


def prohibition(need):
    # Numeric bounds such as "не менее" already have their own polarity.
    plain = lexical(normalize(need.text))
    return bool(
        need.inherited_negation or NEGATIVE.search(plain) or PROHIBITION.search(plain)
    )


def negative_evidence(row, fact, ref, selected):
    """Absence must be observed for the requested subject, not merely promised."""
    need = row.need
    plain = normalize(need.text)
    names = content(PROHIBITION.sub(" ", NEGATIVE.sub(" ", plain))) - {
        "быть"
    } or subjects(need)
    if need.inherited_negation and not need.action:
        names = set(need.objects)
    if not names or different_identifier(need, fact):
        return
    text = normalize(fact.text)
    if need.action and fact.action and fact.action != need.action:
        # Unclassified aspectual variants may retain the entire verb stem.
        # This is reason to preserve a possible violation, not to prove it.
        if (
            fact.status in ("done", "asserted", "indirect")
            and names <= set(fact.objects)
            and (fact.action.endswith(need.action) or need.action.endswith(fact.action))
        ):
            row.uncertain.append(ref)
        return
    if (
        need.action
        and not fact.action
        and subjects(need) <= names
        and not PAST.search(text)
    ):
        return
    if not {stem(w) for w in names} <= {stem(w) for w in fact.objects}:
        if fact.status != "denied" and shortened_reference(
            need, names, fact, set(fact.objects)
        ):
            row.uncertain.append(ref)
            return
        # A positive assertion at the same endpoint can call a claimed
        # absence into question. It cannot itself establish the absence.
        if (
            not need.action
            and fact.status == "asserted"
            and STATE.search(text)
            and set(need.relations).intersection(fact.relations)
        ):
            row.uncertain.append(ref)
        return
    if fact.status in ("done", "asserted", "indirect"):
        row.negative.append(ref)
    elif fact.status == "unknown":
        row.uncertain.append(ref)
    elif (
        fact.status == "denied"
        and (fact.inherited_negation or NEGATIVE.search(lexical(text)))
        and ("не" not in TOKEN.findall(text) or PAST.search(text))
        and not PENDING.search(text)
        and not any(REQUEST.fullmatch(w) for w in TOKEN.findall(text))
        and role_check(need, fact, [fact]) != "role"
        and not quantity_check(need, fact, [fact])
    ):
        if ref in selected:
            row.positive.append(ref)
    elif fact.status != "unknown":
        row.uncertain.append(ref)


def explicitly_ordered(source, needs):
    remaining = source
    previous = ""
    for need in needs:
        between, found, remaining = remaining.partition(need.text)
        if not found or (
            previous
            and previous != need.action
            and not re.search(r"\b(?:затем|после чего)\b", normalize(between))
        ):
            return False
        previous = need.action
    return True


def ordered_reversals(source, rows, facts, selected):
    """Only exempt explicitly requested reversals in actual document order."""
    if len(rows) < 2:
        return set()
    exempt = set()
    for pair in OPPOSITES:
        needs = [r.need for r in rows if not r.prohibition and r.need.action in pair]
        if {n.action for n in needs} != pair or not explicitly_ordered(source, needs):
            continue
        events = [
            (ref, fact)
            for ref, group in facts.items()
            for fact in group
            if fact.action in pair and any(n.matches(fact) for n in needs)
        ]
        if len(events) == len(needs) and all(
            ref in selected
            and fact.status == "done"
            and fact.action == n.action
            and n.matches(fact)
            for n, (ref, fact) in zip(needs, events)
        ):
            exempt.update(
                (ref, fact, action)
                for ref, fact in events
                for action in pair
                if action != fact.action
            )
    return exempt


def interrupted_event(left, right):
    """Only join unfinished adjacent clauses for adverse evidence."""
    if left.text.rstrip().endswith((".", "!", "?", ";")):
        return None
    before, after = normalize(left.text), normalize(right.text)
    if not before or not after or different_identifier(left, right):
        return None
    last, first = before.split()[-1], after.split()[0].rstrip(".,;:!?")
    if last == "не":
        continues = RESULT.fullmatch(first) or PAST.fullmatch(first)
    elif REFUSAL.fullmatch(last):
        continues = REQUEST.fullmatch(first) or first == "от"
    elif PENDING.fullmatch(last):
        continues = first == "к"
    elif left.objects and left.status != "done":
        predicate = REASON.split(after, maxsplit=1)[0].rstrip(",.!?")
        continues = (
            (right.status == "denied" and right.action and not right.objects)
            or REFUSAL.fullmatch(predicate)
            or (right.action == "move" and RESULT.fullmatch(first))
        )
    else:
        return None
    if not continues:
        return None
    event = counterevent(parse(f"{left.text} {right.text}", True))
    if event.status in ("denied", "uncertain") and event.action and event.objects:
        return event
    return None


def ledger(source, selected, facts, *, semantic=False):
    """Counterevidence is independent of the order and subset of cited rows."""
    cited = [f for ref in selected for f in facts[ref]]
    anchors = [f for f in cited if f.status in ("done", "asserted", "indirect")]
    rows = [
        Evidence(selected_alternative(part, anchors), semantic and prohibition(part))
        for part in clauses(source, False)
    ]
    relevant = [event_anchors(row.need, anchors) for row in rows]
    reversals = ordered_reversals(source, rows, facts, selected)
    # Selection must not make an otherwise ambiguous property unique.
    owners = {}
    if any(row.need.values for row in rows):
        for group in facts.values():
            for event in group:
                if event.action and event.status in ("done", "asserted", "indirect"):
                    identifiers = tuple(
                        v for v in event.values if v.role.startswith("id")
                    )
                    owners.setdefault(event.action, set()).add(
                        (frozenset(subjects(event)), identifiers)
                    )
    order = list(facts)
    constraints = [row for row in rows if row.prohibition or row.need.exclusions]
    continuation = None
    for position, ref in enumerate(order):
        if constraints and len(facts[ref]) > 1:
            for statement in property_lists_in_row(facts[ref]):
                for row in constraints:
                    if row.prohibition:
                        negative_evidence(row, statement, ref, selected)
                    elif property_mention(row.need, row.need, statement):
                        row.uncertain.append(ref)
        for index, fact in enumerate(facts[ref]):
            if not index and continuation == ref:
                continuation = None
                continue
            links = (ref,)
            fact = counterevent(fact)
            if index == len(facts[ref]) - 1 and position + 1 < len(order):
                following = order[position + 1]
                if facts[following] and (
                    event := interrupted_event(fact, facts[following][0])
                ):
                    fact = event
                    continuation = following
                    links = (ref, following)
            adverse = fact.status in ("denied", "uncertain")
            detached = adverse and standalone_status(normalize(fact.text))
            if fact.status == "denied" and ref in selected and not fact.action:
                # An absent result without a separate subject qualifies
                # the cited work. A named missing property has its own scope.
                plain = normalize(fact.text)
                if (
                    ABSENCE.search(plain)
                    and GENERIC.search(plain)
                    and not content(ABSENCE.sub(" ", plain))
                ):
                    detached = True
            previous = order[position - 1] if position else None
            caption = None
            if (
                detached
                and fact is facts[ref][0]
                and previous is not None
                and facts[previous]
            ):
                event = facts[previous][-1]
                if event.objects and (
                    event.action
                    or event.status == "unknown"
                    or any(v.role.startswith("id") for v in event.values)
                ):
                    # The status belongs to the preceding named event. A
                    # selected result on the other side cannot claim it.
                    caption = replace(
                        event, action=event.action or fact.action, status=fact.status
                    )
            for i, row in enumerate(rows):
                need = row.need
                if row.prohibition:
                    negative_evidence(
                        row, fact, ref, selected if len(links) == 1 else ()
                    )
                    # Even when an action is paraphrased, the report may
                    # affirm and deny the exact same event in different rows.
                    if (
                        fact.status in ("done", "asserted")
                        and not different_identifier(need, fact)
                        and any(
                            f.status == "denied"
                            and f.action
                            and f.action == fact.action
                            and set(need.objects).intersection(f.objects)
                            and f.matches(fact)
                            for f in cited
                        )
                    ):
                        row.uncertain.append(ref)
                    continue
                aligned = need.action == fact.action and need.matches(fact)
                if need.exclusions and not different_identifier(need, fact):
                    if excluded_property(need, need, fact) and not adverse:
                        if (
                            fact.status != "done"
                            or fact.action != need.action
                            or not subjects(fact)
                        ):
                            row.uncertain.append(ref)
                        else:
                            row.negative.append(ref)
                    elif fact.status != "denied" and property_mention(need, need, fact):
                        row.uncertain.append(ref)
                    elif not adverse:
                        for anchor in relevant[i]:
                            if property_mention(need, anchor, fact):
                                row.opposed.setdefault(anchor, []).append(
                                    (ref, "uncertain")
                                )
                if (
                    need.values
                    and fact.values
                    and property_of(need, relevant[i], fact, owners)
                ):
                    if (
                        any(v.same_slot(w) for v in need.values for w in fact.values)
                        and quantity_check(need, fact, [fact]) == "quantity"
                    ):
                        row.quantity.append(ref)
                    elif semantic and ref in selected:
                        row.contextual = True
                        row.details.add(fact)
                    continue
                if adverse:
                    if caption is not None:
                        if (
                            not fact.action or fact.action == caption.action
                        ) and same_event(need, caption):
                            denied = caption.action and fact.status == "denied"
                            target = row.negative if denied else row.uncertain
                            target.extend((previous, ref))
                        continue
                    if (
                        different_identifier(need, fact)
                        or independent_absence(need, fact)
                        or outside_event(need, fact, relevant[i])
                    ):
                        continue
                    if need.exclusions and absent_properties(need, need, fact):
                        continue
                    if (
                        fact.action == "mount"
                        and not fact.relations
                        and any(
                            p == "с" and term in subjects(fact)
                            for p, term in need.relations
                        )
                    ):
                        # The component is required. An unqualified denial
                        # raises doubt even if the owner wasn't repeated.
                        row.uncertain.extend(links)
                        continue
                    if need.exclusions and property_mention(need, need, fact):
                        # A denied action involving the excluded property
                        # does not by itself establish the property's absence.
                        row.uncertain.extend(links)
                        continue
                    if (
                        semantic
                        and fact.contextual
                        and anchors
                        and need.values
                        and fact.values
                    ):
                        if ref in selected:
                            row.contextual = True
                        continue
                    adjacent = detached and any(
                        order[j] in selected
                        for j in (position - 1, position, position + 1)
                        if 0 <= j < len(order)
                    )
                    if (
                        adjacent
                        or aligned
                        or same_event(need, fact)
                        or need.action == fact.action
                        and fact.action
                        and not (subjects(fact) & content(normalize(fact.text)))
                        and any(
                            set(need.objects).intersection(c.objects)
                            for c in facts[ref]
                        )
                    ):
                        target = (
                            row.negative if fact.status == "denied" else row.uncertain
                        )
                        target.extend(links)
                    else:
                        for anchor in relevant[i]:
                            if same_event(anchor, fact):
                                row.opposed.setdefault(anchor, []).extend(
                                    (link, fact.status) for link in links
                                )
                    continue
                if anchors and (
                    conflicting_detail(need, fact, facts[ref])
                    or corrected_count(need, relevant[i], fact)
                ):
                    row.quantity.append(ref)
                if fact.status not in ("done", "asserted", "indirect"):
                    continue
                if (
                    aligned
                    and need.objects
                    and ref in selected
                    and fact.status == "done"
                ):
                    row.positive.append(ref)
                if (
                    {need.action, fact.action} in OPPOSITES
                    and (ref, fact, need.action) not in reversals
                    and same_event(replace(need, action=fact.action), fact)
                ):
                    row.negative.append(ref)
                if exclusive_violation(need, fact):
                    row.uncertain.append(ref)
                if (
                    not relevant[i]
                    or fact.action != need.action
                    or not same_event(need, fact)
                ):
                    continue
                if (
                    any(
                        v.target and not v.role.startswith("id") and v.same_slot(w)
                        for v in need.values
                        for w in fact.values
                    )
                    and quantity_check(need, fact, [fact]) == "quantity"
                    and any(
                        a.values and not quantity_check(need, a, [a])
                        for a in relevant[i]
                    )
                ):
                    row.quantity.append(ref)
    for row, choices in zip(rows, relevant):
        if (
            row.prohibition
            and all(v.role.startswith("id") for v in row.need.values)
            and (
                row.need.inherited_negation
                or PROHIBITION.search(normalize(row.need.text))
            )
            and not (row.positive or row.negative)
        ):
            # A nominal ban needs an observation of absence for the whole
            # subject. A matching location alone cannot establish compliance.
            row.uncertain.extend(selected)
        if (
            semantic
            and row.need.exclusions
            and not row.prohibition
            and not any(confirms_exclusions(row.need, a, cited) for a in choices)
        ):
            row.uncertain.extend(selected)
        if row.opposed and all(a in row.opposed for a in choices):
            for entries in row.opposed.values():
                for ref, status in entries:
                    (row.negative if status == "denied" else row.uncertain).append(ref)
        elif row.opposed and not (row.negative or row.uncertain or row.quantity):
            # A shortened list of citations must not silently choose another
            # subject. Only a review that sees the opposing rows may resolve it.
            row.reviewable = not competing_subject(row.need, row.opposed)
            row.uncertain.extend(
                ref for entries in row.opposed.values() for ref, _ in entries
            )
    return rows


def check_claims(source, selected, facts):
    rows = ledger(source, selected, facts)
    positive = [row.positive[0] for row in rows if row.positive]
    negative = [r for row in rows for r in row.negative]
    uncertain = [r for row in rows for r in row.uncertain + row.quantity]
    ids = list(dict.fromkeys(positive + negative + uncertain))
    if negative:
        return (
            "insufficient"
            if any(r.positive and r.negative for r in rows)
            else "contradicted"
        ), ids
    if not rows or uncertain or len(positive) != len(rows):
        return "insufficient", ids
    if any(
        "только" in row.need.markers and any(len(facts[r]) > 1 for r in row.positive)
        for row in rows
    ):
        return "insufficient", ids
    return "supported", ids


def different_object(need, fact):
    left, right = lexical(normalize(need.text)), lexical(normalize(fact.text))
    shared = {word for _, word in set(need.relations).intersection(fact.relations)}
    planned, actual = direct(left) - shared, direct(right) - shared
    if not planned or not actual:
        return False
    if planned.isdisjoint(actual):
        # A shared circumstance or qualifier does not identify a direct object.
        # With no such overlap leave lexical substitutions to the second vote.
        return bool(content(left) & content(right))
    if actual < planned and len(actual) == 1:
        return True
    if planned - actual and actual - planned:
        a, b = attributes(left), attributes(right)
        return bool(a - b and b - a)
    return False


def subjects(claim):
    """Exclude attributes and participants when tying facts to an object."""
    names = (
        set(claim.objects)
        - {w for _, w in claim.relations}
        - {stem(w) for w in claim.roles if ROLE.fullmatch(w)}
    )
    if (
        not names
        and not claim.action
        and (claim.inherited_negation or PROHIBITION.search(normalize(claim.text)))
    ):
        # A leading preposition can absorb the entire subject of a verbless
        # prohibition. Keep the scope as a whole instead of guessing its head.
        return set(claim.objects)
    return names


def _quantity_terms(claim):
    # Короткие слова сохраняют падежное окончание в общем индексе поиска.
    return {
        re.sub(r"^([а-я]{3})[ыиауе]$", r"\1", term)
        for term in subjects(claim)
    }


def _quantity_sources(fact, evidence):
    values = list(fact.values)
    own = _quantity_terms(fact)
    for extra in evidence:
        if extra is fact or not extra.values or extra.status != "unknown":
            continue
        if own.intersection(_quantity_terms(extra)) and set(extra.relations) <= set(
            fact.relations
        ):
            values.extend(extra.values)
    return values


def _qualifiers(value, claim):
    return {
        stem(word)
        for word in value.qualifiers
        if not (action := ACTION_PATTERN.fullmatch(word)) or action.lastgroup != claim.action
    }


def _quantity_links(need, fact, values):
    # Сначала связываем предметы без сравнения чисел. Безымянный параметр
    # для нескольких разных предметов нельзя назначить по совпадению числа.
    links = [[] for _ in need.values]
    ambiguous = set()
    free = []
    qualifiers = [_qualifiers(v, need) for v in need.values]
    for i, value in enumerate(values):
        attrs = _qualifiers(value, fact)
        candidates = [
            j for j, required in enumerate(need.values)
            if required.same_slot(value)
            and qualifiers[j] == attrs
        ]
        if not candidates:
            free.append(value)
        elif len({(need.values[j].subject, need.values[j].scope) for j in candidates}) > 1:
            ambiguous.update(candidates)
        else:
            for j in candidates:
                links[j].append(i)
    return links, ambiguous, free


def _possible_binding(required, value, need, fact):
    if value.role == "invalid":
        return True
    if required.role != value.role:
        return False
    if required.target == value.target:
        return True
    if required.symbol or value.symbol:
        return False
    # Количество участников события не заменяется числом предметов
    # другого явно названного действия, не связанного с этим событием.
    if (
        need.action and fact.action and need.action != fact.action
        and any(term == required.target for _, term in need.relations)
        and value.target in subjects(fact)
        and _quantity_terms(need).isdisjoint(_quantity_terms(fact))
    ):
        return False
    return required.accepts(replace(value, target=required.target))


def quantity_check(need, fact, evidence):
    if not need.values:
        return ""
    values = _quantity_sources(fact, evidence)
    links, ambiguous, free = _quantity_links(need, fact, values)
    choices = []
    risk = ""
    for j, required in enumerate(need.values):
        bound = links[j]
        if not bound:
            if (
                not free or required.role == "invalid" or j in ambiguous
                or any(_possible_binding(required, v, need, fact) for v in free)
            ):
                risk = "binding"
                continue
            return "quantity"
        # Отдельная подпись уточняет пропущенное свойство, но не заменяет
        # уже указанное при том же предмете значение.
        local = [i for i in bound if i < len(fact.values)]
        options = {i for i in local or bound if required.accepts(values[i])}
        if not options:
            return "quantity"
        if not required.symbol and all(i >= len(fact.values) for i in options):
            risk = "binding"
        choices.append(options)
    if choices and not matching(choices):
        return "binding"
    return risk


def attributed_elsewhere(need, term, evidence):
    """A stated attribute of another result is not a detail of this one."""
    named = [f for f in evidence if term in f.objects]
    own = subjects(need) - {term}
    return bool(
        own
        and named
        and all(
            (f.status in ("done", "asserted") or f.relations)
            and (subjects(f) or content(normalize(f.text))) - {term}
            and not own.intersection(f.objects)
            for f in named
        )
    )


ACTOR = re.compile(r"\b([а-я]+)\s+(?:должен|должна|должны|обязан|обязана|обязаны)\b")


def receipt_conflict(need, fact):
    """Compare the noun governed by 'от' and the nominative participant."""
    if (
        need.action not in {"transfer", "grant"}
        or need.action == fact.action
        or not any(p == "от" for p, _ in fact.relations)
    ):
        return None
    actor = ACTOR.search(normalize(need.text))
    recipients = {stem(w) for w in need.roles if w.endswith(("у", "ю"))}
    if not actor or not recipients:
        return None
    words = TOKEN.findall(lexical(normalize(fact.text)))
    origins = set()
    for i, word in enumerate(words):
        if word == "от":
            # The parser can attach the next subject to a fronted phrase.
            for noun in words[i + 1 :]:
                if not ATTRIBUTE.fullmatch(noun):
                    origins.add(stem(noun))
                    break
    if origins != {stem(actor[1])}:
        return True
    return not any(
        w.rstrip("ьй") in recipients and (i == 0 or words[i - 1] not in RELATIONS)
        for i, w in enumerate(words)
    )


def role_check(need, fact, evidence):
    left, right = lexical(normalize(need.text)), lexical(normalize(fact.text))
    actor = ACTOR.search(left)
    words = TOKEN.findall(right)
    stems = {stem(w) for w in words}
    same_action = bool(need.action and need.action == fact.action)
    if (
        actor
        and actor[1] in words
        and any(re.fullmatch(r"[а-я]{3,}(?:[аея]н|[ая]т)[аоы]?", w) for w in words)
    ):
        # A passive reverses the roles if the required actor is now the
        # subject and the other participant has moved to the instrumental.
        others = subjects(need) - {stem(actor[1])}
        if len(others) == 1 and any(
            w.endswith(("ом", "ем"))
            and stem(w) in others
            and w not in TOKEN.findall(left)
            and (not i or words[i - 1] not in RELATIONS)
            for i, w in enumerate(words)
        ):
            return "role"
    if actor and any(
        PAST.fullmatch(w) and w.endswith(("л", "ла", "ли")) for w in words
    ):
        # Either participant can precede the predicate. Look for an exchange
        # of grammatical forms, not an exchange of positions.
        owner = stem(actor[1])
        if (
            owner in stems
            and actor[1] not in words
            and ("от", owner) not in fact.relations
        ):
            participants = subjects(need) - {owner}
            if any(
                stem(w) in participants and stem(w) in stems and w not in words
                for w in TOKEN.findall(left)
            ):
                return "role"
    if need.action in {"transfer", "grant"}:
        if (conflict := receipt_conflict(need, fact)) is not None:
            return "role" if conflict else ""
        if actor and stem(actor[1]) in {
            stem(w) for w in fact.roles if w.endswith(("у", "ю"))
        }:
            return "role"
    risk = ""
    if actor and stem(actor[1]) not in stems:
        if (
            same_action
            and len(words) > 1
            and PAST.fullmatch(words[1])
            and words[1].endswith(("ил", "ал", "ял"))
        ):
            return "role"
        risk = "binding"
    for role in set(need.roles) - set(fact.roles):
        term = stem(role)
        if any(
            stem(w) == term
            and (
                role.endswith(("у", "ю"))
                and w.endswith(("а", "я"))
                or actor
                and actor[1] == role
                and w.endswith(("ом", "ем"))
            )
            for w in words
        ):
            continue
        if same_action and (
            term in stems
            or any(w.endswith(("у", "ю")) and w not in need.roles for w in fact.roles)
        ):
            return "role"
        if ROLE.fullmatch(role) and any(
            ROLE.fullmatch(w) and stem(w) != term for w in fact.roles
        ):
            return "role"
        if (
            need.action in {"transfer", "grant"}
            and ROLE.fullmatch(role)
            and role.endswith(("у", "ю"))
            and not any(
                term in f.objects or any(stem(w) == term for w in f.roles)
                for f in evidence
            )
        ):
            return "role"
        if term not in stems and (
            attributed_elsewhere(need, term, evidence)
            or same_action
            and set(fact.objects) == set(need.objects) - {term}
            and not any(term in f.objects for f in evidence)
        ):
            return "role"
        risk = "binding"

    # A parser may attach an entire phrase to the first preposition.
    # Only a crossed endpoint or a direct competing value proves a mismatch.
    for prep, term in set(need.relations) - set(fact.relations):
        if prep not in {"из", "от", "до", "после", "в", "на", "у", "при"}:
            continue
        risk = "binding"
        origins = {"из", "от"}
        destinations = {"в", "на", "до"}
        if term in stems:
            if need.action in {"move", "transfer"} and any(
                word == term
                and (
                    prep in origins
                    and p in destinations
                    or prep in destinations
                    and p in origins
                )
                for p, word in fact.relations
            ):
                return "role"
            continue

        owner = subjects(need).intersection(fact.objects)
        requested = {w for p, w in need.relations if p == prep}
        actual = {w for p, w in fact.relations if p == prep} - owner
        if (
            requested & actual
            and len(requested - actual) == len(actual - requested) == 1
        ):
            return "role"
        if not owner or len(requested) != 1:
            continue
        if any(
            f.status == "unknown"
            and term in f.objects
            and owner.intersection(f.objects)
            for f in evidence
        ):
            continue
        if prep in {"в", "на", "у"} and same_action:
            actual |= {w for p, w in fact.relations if p in {"в", "на", "у"}} - owner
        if len(actual) == 1 and (same_action or prep in origins | destinations):
            return "role"
        if same_action and set(fact.objects) == set(need.objects) - {term}:
            return "role"
    return risk


def event_issue(need, fact, evidence):
    """Local prohibitions shared by literal and semantic matches."""
    if need.values and (need.has_invalid_measure or fact.has_invalid_measure):
        return "quantity"
    if {need.action, fact.action} in OPPOSITES:
        return "action"
    if (
        need.action
        and not fact.action
        and fact.status == "asserted"
        and STATE.search(normalize(fact.text))
        and subjects(need)
        and subjects(need) <= {w for _, w in fact.relations}
        and subjects(fact)
    ):
        return "substitution"
    if "часть" in TOKEN.findall(normalize(fact.text)) and "часть" not in TOKEN.findall(
        normalize(need.text)
    ):
        return "status"
    if any(v.target == "percent" for v in fact.values) and not any(
        v.target == "percent" for v in need.values
    ):
        text = normalize(fact.text)
        if any(PROGRESS.match(text[m.end() :].lstrip()) for m in PAST.finditer(text)):
            return "status"
    if (
        "unmount" in (need.action, fact.action)
        and need.action != fact.action
        and need.action
        and fact.action
    ):
        return "action"
    role = role_check(need, fact, evidence)
    if role == "role":
        return role
    if need.exclusions and not confirms_exclusions(need, fact, evidence):
        return "condition"
    missing = set(need.markers) - set(fact.markers) - {"или", "либо", "о"}
    if missing:
        if (
            "только" in missing
            or any(
                t for t in missing if re.search(r"\d", t) and re.search(r"[^\W\d_]", t)
            )
            or (
                any(t.isalnum() and (len(t) == 1 or t.isascii()) for t in missing)
                and any(
                    t.isalnum() and (len(t) == 1 or t.isascii())
                    for t in set(fact.markers) - set(need.markers)
                )
            )
        ):
            return "condition"
        return "binding"
    return role


def binding_issue(need, fact, evidence):
    role = event_issue(need, fact, evidence)
    if role and role != "binding":
        return role
    risk = quantity_check(need, fact, evidence)
    if risk == "quantity":
        return risk
    same = bool(need.action and need.action == fact.action)
    if same and different_object(need, fact):
        return "object"
    planned, actual = direct(normalize(need.text)), direct(normalize(fact.text))
    if same and planned and actual and planned - actual and actual - planned:
        return "object"
    if need.action and fact.action and not same and not (role or risk):
        return "outcome"
    return role or risk


def matching(options):
    """Augment paths so that an earlier flexible choice cannot starve another part."""
    owners = {}

    def assign(part, seen):
        for fact in sorted(options[part], key=repr):
            if fact in seen:
                continue
            seen.add(fact)
            if fact not in owners or assign(owners[fact], seen):
                owners[fact] = part
                return True
        return False

    if all(assign(i, set()) for i in range(len(options))):
        return {part: fact for fact, part in owners.items()}
    return {}


def obligations(rows):
    """Attach separate numeric constraints to their governing task."""
    tasks = []
    prefix = []
    for row in rows:
        part = row.need
        if part.action:
            if prefix:
                part = replace(
                    part,
                    text=" ".join(p.text for p in [*prefix, part]),
                    values=tuple(v for p in prefix for v in p.values) + part.values,
                )
                prefix.clear()
            tasks.append(part)
        elif part.values:
            if tasks:
                prev = tasks[-1]
                tasks[-1] = replace(
                    prev,
                    text=f"{prev.text} {part.text}",
                    values=prev.values + part.values,
                )
            else:
                prefix.append(part)
    return tasks or [row.need for row in rows]


def span(phrase, clause):
    """Intersect a verified literal span with one parsed clause, on word boundaries."""
    a, b = (" ".join(TOKEN.findall(normalize(s))) for s in (phrase, clause))
    if a and f" {a} " in f" {b} ":
        return a
    if b and f" {b} " in f" {a} ":
        return b
    return ""


def align(need, evidence, pairs):
    """Preserve the row and clause each quotation belongs to."""
    links = {}
    for condition, ref, quote in pairs:
        left = span(condition, need.text)
        if not left:
            continue
        for fact in evidence:
            if fact.status in ("denied", "uncertain") or ref not in evidence[fact]:
                continue
            if right := span(quote, fact.text):
                links.setdefault(fact, []).append((left, right))
    return links


def quoted(fact, phrases):
    """A span cannot borrow a result or measurement from outside the quotation."""
    whole = span(fact.text, fact.text)
    if whole in phrases:
        return True
    tokens = " ".join(phrases)
    if fact.values:

        def amounts(text):
            return [m[0] for m in VALUE.finditer(numeric_text(text))]

        if amounts(whole) != amounts(tokens):
            return False
    names = content(whole)
    if names and not names.intersection(content(tokens)):
        return False
    predicates = {
        word
        for word in TOKEN.findall(whole)
        if PAST.fullmatch(word) or COMPLETE.fullmatch(word) or STATE.fullmatch(word)
    }
    return not predicates or bool(predicates.intersection(TOKEN.findall(tokens)))


def quantity_sources(need, anchors, facts, details):
    """Include details of an event without borrowing from a different operation."""
    for fact in facts:
        if not fact.values or different_identifier(need, fact):
            continue
        if fact in anchors or fact in details:
            yield fact
            continue
        if not fact.contextual and fact.status not in ("unknown", "asserted"):
            continue
        if (
            fact.contextual
            and subjects(need)
            and not any(subjects(a).intersection(fact.objects) for a in anchors)
        ):
            continue
        if (
            fact.action
            and fact.action != need.action
            and not (fact.contextual and subjects(need).intersection(fact.objects))
        ):
            continue
        if role_check(need, fact, facts) != "role":
            yield fact


def verified_bounds(need, anchors, facts, details):
    """Resolve names only. Compare original bounds, dimensions and IDs in code."""
    if not need.values:
        return True
    sources = list(quantity_sources(need, anchors, facts, details))
    owners = subjects(need)
    options = []
    for required in need.values:
        exact, renamed = {}, {}
        for f in sources:
            local = f in anchors
            attached = local or f in details
            if not attached and not required.symbol:
                if f.status == "unknown" and not any(
                    subjects(a).intersection(f.objects) for a in anchors
                ):
                    continue
                if f.status == "asserted" and required.target in owners:
                    continue
            for i, v in enumerate(f.values):
                if _qualifiers(required, need) != _qualifiers(v, f):
                    continue
                if required.same_slot(v):
                    if (
                        not attached
                        and v.subject - required.subject - attributes(f.text)
                        and not owners.intersection(f.objects)
                    ):
                        continue
                    exact[f, i] = required.accepts(v)
                    continue
                if required.owner or v.owner:
                    continue
                if required.role.startswith("id"):
                    # The owner noun can be a synonym. Keep the whole code and
                    # its direction, and never swap it with a second identifier.
                    if (
                        local
                        and required.role == "id:"
                        and len(need.values) == len(f.values) == 1
                    ):
                        renamed[f, i] = required.accepts(
                            replace(v, target=required.target)
                        )
                elif required.symbol or v.symbol:
                    # An isolated result may rephrase the property, never
                    # its dimension. With competing owners require exact slots.
                    if (
                        local
                        and f.action == need.action
                        and f.action
                        and len(need.values) == len(f.values) == 1
                    ):
                        renamed[f, i] = required.accepts(
                            replace(v, subject=required.subject)
                        )
                elif required.target and v.target and f.status != "unknown":
                    if required.target in need.markers or v.target in f.markers:
                        continue
                    if required.role != v.role and not (
                        local
                        and f.action
                        and need.action == f.action
                        and {required.role, v.role} <= RELATIONS | {""}
                        and set(f.objects).intersection(need.objects)
                    ):
                        continue
                    renamed[f, i] = required.accepts(
                        replace(v, target=required.target, role=required.role)
                    )
        # Never replace a contradictory literal count with an incidental number.
        candidates = exact or renamed
        options.append({k for k, valid in candidates.items() if valid})
    return bool(matching(options))


def result_candidate(need, fact):
    """Distinguish a reported result from a heading or an embedded operation."""
    if fact.status == "unknown":
        return not fact.action and not fact.values and bool(fact.relations)
    if fact.status == "indirect" and need.action and fact.action == need.action:
        predicates = PAST.findall(normalize(fact.text))
        return not predicates or any(
            w.endswith(("лся", "сь")) or operation(w) == need.action for w in predicates
        )
    return fact.status in ("done", "asserted", "indirect")


def incompatible_operation(need, fact):
    return (
        need.action != fact.action
        and fact.status == "done"
        and all(
            c.action in VERBS.groupindex or c.action in ACTION_PATTERN.groupindex
            for c in (need, fact)
        )
        and not any({need.action, fact.action} <= group for group in RESULT_KINDS)
    )


def event_conflict(need, results, evidence, details):
    """Check contradictions in a set of real rows, not a second syntactic proof."""
    terms = subjects(need)
    completed = [f for f in results if result_candidate(need, f)]
    if not completed:
        return "outcome"
    named = [f for f in completed if terms.intersection(f.objects)]
    candidates = named or completed
    same = [f for f in candidates if need.action and need.action == f.action]
    compatible = same or [f for f in candidates if not incompatible_operation(need, f)]
    if not compatible:
        return "action"
    anchors = []
    errors = set()
    for fact in compatible:
        issue = event_issue(need, fact, evidence)
        if issue and issue != "binding":
            errors.add(issue)
        else:
            anchors.append(fact)
    if not anchors:
        return min(errors)
    if not verified_bounds(need, anchors, evidence, details):
        return "quantity"
    if not terms:
        return ""
    # Only a shared location, with different named objects at that location.
    if (
        not named
        and all(
            f.relations
            and (f.action or f.status == "asserted")
            and (set(need.relations).intersection(f.relations) or not f.action)
            for f in anchors
        )
        and not any(
            f.status == "unknown" and f.values and terms.intersection(f.objects)
            for f in evidence
        )
    ):
        return "object"
    required = direct(normalize(need.text))
    if required and not need.values:
        for f in anchors:
            actual = direct(normalize(f.text))
            if not (actual and actual < required and need.action == f.action):
                break
            missing = required - actual
            if any(
                missing.intersection(other.objects)
                and actual.intersection(other.objects)
                for other in evidence
                if other.status == "unknown"
            ):
                break
        else:
            return "incomplete"
    if all(
        attributes(need.text) - attributes(f.text)
        and attributes(f.text) - attributes(need.text)
        and terms.intersection(f.objects)
        for f in anchors
    ):
        return "substitution"
    return ""


def explicit_conflict(rows, results, evidence):
    """A second independent decision may resolve wording, never a conflicting fact."""
    if not rows:
        return ""
    if not results:
        return "result"
    tasks = obligations(rows)
    owners = set().union(*(subjects(t) for t in tasks))
    for row in rows:
        part = row.need
        if part.action or part.values or not any(t.action for t in tasks):
            continue
        modifiers = attributes(part.text)
        if modifiers and not any(
            modifiers <= set(f.objects)
            and (owners.intersection(f.objects) or subjects(f) <= set(part.objects))
            for f in evidence
            if f.status not in ("denied", "uncertain")
        ):
            return "condition"
    predicates = set()
    for need in tasks:
        words = TOKEN.findall(normalize(need.text))
        explicit = any(REQUEST.fullmatch(w) for w in words)
        if explicit and need.action:
            predicates.add(need.action)
        if len(tasks) > 1 and not explicit and not need.values:
            # A coordinated complement can inherit the first verb, or itself
            # name the purpose of that verb. It need not create a new event.
            terms = content(normalize(need.text))
            if not terms:
                continue
            if not any(terms.intersection(f.objects) for f in results) and not any(
                not owners.intersection(f.objects)
                or any(prep == "с" and term not in owners for prep, term in f.relations)
                for f in results
            ):
                return "incomplete"
        related = [row for row in rows if row.need == need] or [
            row for row in rows if row.need.action == need.action
        ]
        blocked = {a for row in related for a in row.opposed}
        details = {f for row in related for f in row.details}
        candidates = [f for f in results if f not in blocked]
        issues = [
            event_conflict(v, candidates, evidence, details) for v in alternatives(need)
        ]
        if all(issues):
            return min(issues)
    if len(predicates) > 1 and len(predicates) > len(
        {f for f in results if f.status != "unknown"}
    ):
        return "incomplete"
    return ""


def selected_alternative(need, anchors):
    """Only a complete literal result may narrow an explicit disjunction."""
    if not {"или", "либо"}.intersection(need.markers) or prohibition(need):
        return need
    valid = [
        option
        for option in alternatives(need)
        if option.action
        and option.objects
        and set(need.relations) <= set(option.relations)
        and set(need.roles) <= set(option.roles)
        and set(need.markers) - {"или", "либо"} <= set(option.markers)
        and any(
            a.status == "done" and option.action == a.action and option.matches(a)
            for a in anchors
        )
    ]
    return valid[0] if len(valid) == 1 else need


def alternatives(need):
    if not {"или", "либо"}.intersection(need.markers):
        yield need
        return
    parts = re.split(r"\s+(?:или|либо)\s+", need.text, flags=re.IGNORECASE)
    if (
        len(parts) == len(need.values) > 1
        and all(v.role == "id:" for v in need.values)
        and not any(v.target and v.target not in need.markers for v in need.values[1:])
    ):
        base = parse(parts[0], False)
        for value in need.values:
            yield replace(base, values=(replace(need.values[0], value=value.value),))
        return
    # Coordinate place phrases within the same clause, not independent
    # tasks. Rebind the shared complement to each local identifier.
    prepositions = [
        m.start()
        for m in re.finditer(r"\s+(\w+)\b", parts[0])
        if m[1].casefold() in RELATIONS
    ]
    if prepositions and all(
        p.split() and p.split()[0].casefold() in RELATIONS for p in parts[1:]
    ):
        common = parts[0][: prepositions[-1]]
        parts[1:] = [f"{common} {p}" for p in parts[1:]]
    options = [parse(part, False) for part in parts]
    owners = [p for p in options if p.objects]
    measured = [p for p in options if p.values]
    for choice in options:
        # A bare alternative verb governs the same complement, regardless
        # of its position. A shared bound also applies to nominal choices.
        if not choice.objects and len(owners) == 1:
            yield replace(owners[0], action=choice.action)
        else:
            yield replace(
                choice,
                action=choice.action or need.action,
                values=measured[0].values if len(measured) == 1 else choice.values,
            )


def witnesses(need, results, evidence, links):
    same = [f for f in results if need.action and f.action == need.action]
    terms = subjects(need)
    named = [f for f in same or results if terms.intersection(f.objects)]
    choices = named or same or results
    options = {}
    errors = set()
    for fact in choices:
        issue = binding_issue(need, fact, evidence)
        if not issue and terms and not set(need.objects).intersection(fact.objects):
            issue = "object"
        if not issue and fact.status in ("unknown", "indirect"):
            issue = "outcome"
        if issue and issue not in CLARIFIABLE:
            errors.add(issue)
            continue
        if links is not None:
            if (
                issue
                or fact not in links
                or not quoted(fact, [b for _, b in links[fact]])
            ):
                errors.add(issue or "binding")
                continue
            issue = ""
        # Repetition of the same assertion, even in another row, is one
        # event for the purposes of satisfying independent obligations.
        key = (
            fact.action,
            fact.objects,
            fact.roles,
            fact.relations,
            fact.values,
            fact.markers,
            fact.status,
        )
        if not issue or key not in options:
            options[key] = issue
    return options, min(errors, default="incomplete")


def support_issue(source, refs, facts, *, pairs=(), reverse=False):
    """Bind the required events to distinct results, checking all counterevidence."""
    rows = ledger(source, refs, facts, semantic=True)
    contrary = list(
        dict.fromkeys(
            r
            for row in rows
            if not row.reviewable
            for r in row.negative + row.uncertain + row.quantity
        )
    )
    if contrary:
        if any(row.negative and not row.positive for row in rows):
            return "denied", contrary
        return ("quantity" if any(row.quantity for row in rows) else "status"), contrary
    if not reverse and any(row.contextual or row.opposed for row in rows):
        return "binding", [r for row in rows if row.reviewable for r in row.uncertain]
    constraints = [row for row in rows if row.prohibition]
    if constraints:
        if any(not row.positive for row in constraints):
            return "condition", []
        if not reverse:
            return "binding", []
        rows = [row for row in rows if not row.prohibition]
    elif not rows:
        return "result", []
    evidence = {}
    for ref in refs:
        for fact in facts[ref]:
            evidence.setdefault(fact, set()).add(ref)
    words = set(TOKEN.findall(normalize(source)))
    results = []
    for fact in evidence:
        plain = normalize(fact.text)
        if not (content(plain) or fact.objects and fact.action):
            continue
        if fact.status == "done" or (
            fact.status in ("asserted", "indirect", "unknown")
            and set(TOKEN.findall(plain)) - words
        ):
            results.append(fact)
    if reverse:
        return explicit_conflict(rows, results, evidence), []
    issue, extra = direct_issue(rows, results, evidence, pairs)
    # A failed local assignment is a reason to ask for independent
    # identification, unless the original facts actually disagree.
    if (
        issue
        and not pairs
        and issue not in CLARIFIABLE
        and not explicit_conflict(rows, results, evidence)
    ):
        return "binding", []
    return issue, extra


def direct_issue(rows, results, evidence, pairs):
    if not results:
        return "result", []
    # A separate nominal condition may qualify the same event. It does
    # not consume another event, but cannot disappear during assignment.
    condition = False
    owners = set().union(*(subjects(row.need) for row in rows if row.need.action))
    if any(row.need.action for row in rows):
        for row in rows:
            part = row.need
            if part.action or part.values:
                continue
            terms = content(normalize(part.text))
            if terms and not any(
                terms.issubset(f.objects)
                for f in evidence
                if f.status not in ("denied", "uncertain")
                and (
                    not owners
                    or owners.intersection(f.objects)
                    or not (subjects(f) - set(part.objects))
                )
            ):
                condition = True
    options = []
    for need in obligations(rows):
        links = align(need, evidence, pairs) if pairs else None
        choices = {}
        failure = "incomplete"
        for variant in alternatives(need):
            candidates, failure = witnesses(variant, results, evidence, links)
            for key, risk in candidates.items():
                if key not in choices or not risk:
                    choices[key] = risk
        if not choices:
            return failure, []
        options.append(choices)
    if matching([{key for key, risk in c.items() if not risk} for c in options]):
        return ("binding" if condition else ""), []
    assignment = matching(options)
    if not assignment:
        return "incomplete", []
    return next(options[i][j] for i, j in assignment.items() if options[i][j]), []
