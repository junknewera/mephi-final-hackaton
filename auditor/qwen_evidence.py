"""Ground model-selected references in the original document fragments."""

import re
from dataclasses import replace

from .qwen_claims import (
    ATTRIBUTE,
    COMPLETE,
    COUNT,
    INJECTION,
    MODAL,
    MONEY,
    NEGATIVE,
    PAST,
    PROHIBITION,
    RELATIONS,
    REQUEST,
    RESULT,
    SENTENCE,
    STATE,
    TOKEN,
    UNIT,
    VERBS,
    WRAPPER,
    clauses,
    known_operation,
    numeric_text,
    search_keys,
    sentences,
    stem,
)
from .qwen_support import CLARIFIABLE, check_claims, focus_prose, support_issue
from .rules_fields import DATE, PRIMARY_TYPES
from .rules_tasks_extract import (
    ACTION_PATTERN,
    CONDITIONAL,
    DETAIL,
    DOCUMENT_META,
    HEADING,
    NOT_WORK,
    PARTIAL,
    PAST_OR_PLAN,
    PENDING,
    TASK_DATE,
    completion_issue,
    is_heading,
    standalone_status,
)

SOURCE_QUOTE_INCOMPLETE = "Цитата не охватывает исходное требование целиком."
FORMAL_CONTEXT = "Требование уже проверено локальными правилами."
CHECK_DETAILS = "Сверьте полноту выполнения, предмет работы и явные условия требования."
PRIMARY = re.compile(
    r"\b(?:акт(?:а|ом|ы)?|сч[её]т(?:а|ом|ы)?|упд|плат[её]жн\w* поручени\w*)\b",
    re.IGNORECASE,
)
PRIMARY_LABEL = re.compile(rf"\b(?:{'|'.join(PRIMARY_TYPES.values())})\b")
REFERENCE = re.compile(
    r"\b(?:номер\s+(?:заявки|договора)|(?:заявк\w*|договор)\s*№)", re.IGNORECASE
)
ATTACHMENT = re.compile(
    r"прилож|предостав|переда|выгруз|скриншот|сертификат|протокол", re.IGNORECASE
)
COMPOUND = re.compile(r"[;\n]|\b(?:и|либо|или|а также)\b", re.IGNORECASE)
HEADING_TITLE = re.compile(
    r"(?:(?:техническое )?задание|заявка|общие положения|предмет (?:договора|заявки)|"
    r"требования|(?:цели|задачи|этапы) проекта|раздел \d+)\s*[:.]?"
)
DIRECTIVE = re.compile(
    PROHIBITION.pattern
    + r"|\b(?:обязан\w*|обязател\w*|долж(?:ен|на|но|ны)|треб(?:у[ею]тся|овал[оаи]сь)|необходимо|нужно|следует)\b"
)
DOC_LABEL = r"(?:тз|заявк[аи]|договор[а]?|документ[а]?|техническо(?:е|го) задани[ея])"
REFERENCE_FIELD = re.compile(
    rf"(?:№|#|номер\s*[:=]?)\s*(?=[\w./-]*\d)[\w/-]+(?:\.[\w/-]+)*"
    rf"|(?:\bот|\bдата(?: {DOC_LABEL})?\s*[:=]?)\s*{TASK_DATE.pattern}"
)


def header_title(plain):
    """Strip only labelled reference fields, and only from a document heading."""
    if not re.match(rf"^(?:(?:номер|дата) )?{DOC_LABEL}\b", plain):
        return plain
    title = re.sub(rf"^(номер|дата) ({DOC_LABEL})\s*[:=]?\s*", r"\2 \1 ", plain)
    return REFERENCE_FIELD.sub(" ", title).strip(" .,:;-")


def normalized(text):
    return " ".join(text.casefold().replace("ё", "е").split())


def primary_roles(text) -> frozenset[str]:
    """Reserve document requirements, not every use of a document noun."""
    plain = normalized(text)
    labels = list(PRIMARY_LABEL.finditer(plain)) or list(PRIMARY.finditer(plain))
    if not labels:
        return frozenset()
    if len(labels) == 1 and not (REFERENCE_FIELD.search(plain) or MONEY.search(plain)):
        label = labels[0]
        before, after = plain[: label.start()], plain[label.end() :].strip(" .")
        # Capture/reproduction of a qualified subject. Use existing action
        # roles and retain formal names, document numbers and ambiguous lists.
        operation = ACTION_PATTERN.search(before)
        if (
            " " not in label[0]
            and label[0] != "упд"
            and after
            and all(word.isalpha() for word in after.split())
            and operation
            and operation.lastgroup in {"scan", "print", "photo"}
            and not COMPOUND.search(plain)
            and not ATTACHMENT.search(plain)
        ):
            return frozenset()
    return frozenset(
        role
        for role, name in PRIMARY_TYPES.items()
        if any(re.fullmatch(name, label[0]) for label in labels)
    ) or frozenset(PRIMARY_TYPES)


def rule_scope(source):
    if COMPOUND.search(source) or len(clauses(source, False)) != 1:
        return ()
    if roles := primary_roles(source):
        return tuple(f"missing_{role}" for role in PRIMARY_TYPES if role in roles)
    if ATTACHMENT.search(source):
        return ("task_attachment",)
    if REFERENCE.search(source):
        return "application_ref", "contract_ref"
    return ()


def neutral_heading(source):
    text = normalized(source)
    if "\n" in source or INJECTION.search(text) or DIRECTIVE.search(text):
        return False
    if HEADING.fullmatch(text) or HEADING_TITLE.fullmatch(text):
        return True
    return bool(
        is_heading(text)
        and (text.endswith(":") or DOCUMENT_META.match(text))
        and ":" not in text.removesuffix(":")
        and not any(
            pattern.search(text)
            for pattern in (ACTION_PATTERN, PAST_OR_PLAN, NEGATIVE, PRIMARY, ATTACHMENT)
        )
    )


def document_title(text):
    """Only the document type and optional labelled reference fields."""
    return bool(re.fullmatch(DOC_LABEL, header_title(normalized(text))))


REPORT_COMPLEMENT = re.compile(
    r"(?P<base>[а-я]+[еая]н)(?:и[июя]|н(?:ы[хм]|ой|ом|ому)) "
    r"(?:(?:работ|задач|услуг)(?:ы|и|е|ам|ах)?|(?:задани|поручени)(?:[ийю]|я[хм]?))"
)


def report_heading(text):
    """Only whole, generic headings. Metadata and annotated titles are evidence."""
    plain = normalized(text).rstrip(" .:")
    if HEADING.fullmatch(plain) or HEADING_TITLE.fullmatch(plain):
        return True
    title = NOT_WORK.match(plain)
    if not title or not title[0].endswith("отчет"):
        return False
    if title.end() == len(plain):
        return True
    prep, _, body = plain[title.end() :].strip().partition(" ")
    if prep not in {"о", "об", "по"}:
        return False
    # A verbal noun and a full participle share the short completion stem.
    # Require each coordinated group to be generic, including its object.
    for group in re.split(r", | и ", body):
        match = REPORT_COMPLEMENT.fullmatch(group)
        if not match or not (
            COMPLETE.fullmatch(match["base"])
            or match["base"] in {"оказан", "проделан", "исполнен", "предоставлен"}
        ):
            return False
    return True


def observation(part, words):
    return bool(
        PAST.search(part)
        or STATE.search(part)
        or any(
            RESULT.fullmatch(w) or re.fullmatch(r"[а-я]{3,}ыт[аоы]?", w) for w in words
        )
    )


OBSERVATION_DATE = re.compile(
    rf"\b(?:(?:в|с) \d{{4}} г(?:од\w*)?|(?:{DATE})(?: года)?)\b\.?"
)
NOUN_GROUP = rf"(?:\d+ )?(?:{ATTRIBUTE.pattern} )*[а-я]{{2,}}"
LOCATION = rf"(?:в|на|у) (?:[а-я]+[ое]м )?{NOUN_GROUP}"
PAST_VERB = r"[а-я]+[аеияы]л(?:ся|[аио](?:сь)?)?"
OBSERVATION = re.compile(
    rf"(?:{LOCATION} )?(?:(?P<subject>{NOUN_GROUP}) (?P<verb>{PAST_VERB})"
    rf"|(?P<inverted>{PAST_VERB}) (?P<following>{NOUN_GROUP}))(?: {LOCATION})?"
)


def counted_description(text):
    """One finite predicate and one subject, optionally located in a place."""
    plain = " ".join(numeric_text(text).split())
    match = OBSERVATION.fullmatch(plain)
    if not match or any(p.search(plain) for p in (NEGATIVE, PARTIAL, MODAL)):
        return False
    words = plain.split()
    if any(known_operation(w) or COMPLETE.fullmatch(w) for w in words):
        return False
    subject = match["subject"] or match["following"]
    predicate = match["verb"] or match["inverted"]
    if predicate.endswith(("л", "ла", "ли")):
        # A bare label followed by a count can look like an inverted
        # clause. A word ending alone is insufficient to identify a verb.
        if (
            match["inverted"]
            and subject[0].isdigit()
            and (
                not predicate.endswith("ли")
                or plain == f"{predicate} {subject}"
                and not STATE.fullmatch(predicate[:-2] + "ет")
            )
        ):
            return False
        # A personal predicate can govern the counted object of a
        # completed operation. Retain the task when aspect is ambiguous.
        infinitive = re.sub(r"л[аи]?$", "ть", predicate)
        if (
            known_operation(infinitive)
            or WRAPPER.fullmatch(infinitive)
            or subject[0].isdigit()
            and re.match(
                r"(?:вы|до|за|из|на|об|от|по|пере|при|про|раз|со|у)", predicate
            )
            and not predicate.endswith(("ивали", "ывали", "ствовали"))
        ):
            return False
    # Measurements remain constraints even with intervening adjectives.
    bare = " ".join(w for w in words if not ATTRIBUTE.fullmatch(w))
    return not (UNIT.search(plain) or UNIT.search(bare))


def past_description(part, words):
    """A calendar reference cannot turn a quantity constraint into history."""
    if COMPOUND.search(part) or re.search(r"[,;:=]|\s[-–—]\s|\b(?:до|к)\b", part):
        return False
    body, dates = OBSERVATION_DATE.subn(" ", part)
    if re.search(r"\d", body) or COUNT.search(body):
        return counted_description(body)
    return bool(dates and observation(part, words))


GENITIVE = re.compile(r"[а-я]{2,}(?:[аяиы]|ов|ев|ей|ий)")


def dependent_action(words):
    """The action is governed by the preceding noun, not a new predicate."""
    return bool(
        len(words) > 1
        and GENITIVE.fullmatch(words[1])
        and (
            ACTION_PATTERN.fullmatch(words[1])
            or re.fullmatch(r"[а-я]{3,}(?:[аеия]ния|[иыая]тия|[ое]вки)", words[1])
        )
        and all(GENITIVE.fullmatch(w) or ATTRIBUTE.fullmatch(w) for w in words[2:])
    )


def nominal_task(words):
    """A standalone action noun governing a genitive complement can be a task."""
    if not re.fullmatch(r"[а-я]{3,}(?:[аеия]ние|[иыая]тие|[ое]вка)", words[0]):
        return False
    # A following location or coordination does not remove a direct object.
    # Retain ambiguous chains of noun endings for the two context votes.
    for i, word in enumerate(words[1:], 1):
        if word in RELATIONS:
            break
        if GENITIVE.fullmatch(word) and (
            i + 1 == len(words)
            or words[i + 1] in RELATIONS
            or words[i + 1] == "и"
            or word.endswith(("ов", "ев", "ей"))
        ):
            return True
        if not ATTRIBUTE.fullmatch(word):
            break
    return dependent_action(words)


def descriptive_prose(part, words):
    """Check each observation separately, including text after a caption."""
    if " и " in part:
        return all(
            past_description(piece, TOKEN.findall(piece)) for piece in part.split(" и ")
        )
    pieces = re.split(r",\s+|:\s+|\s+[-–—]\s+", part)
    if len(pieces) == 1:
        return past_description(part, words)
    first, *rest = pieces
    title = TOKEN.findall(first)
    caption = (
        not part.startswith(first + ",")
        and len(title) > 1
        and not re.search(r"[\d=:]", first)
        and not (COUNT.search(first) or UNIT.search(first))
        and not any(
            pattern.fullmatch(w)
            for i, w in enumerate(title)
            if i or not DETAIL.fullmatch(w + ":")
            for pattern in (VERBS, ACTION_PATTERN, PAST)
        )
    )
    for piece in rest if caption else pieces:
        terms = TOKEN.findall(piece)
        if past_description(piece, terms):
            continue
        if (
            len(terms) < 2
            or not observation(piece, terms)
            or re.search(r"[\d=:]", piece)
            or UNIT.search(piece)
            or COUNT.search(piece)
            or COMPOUND.search(piece)
        ):
            return False
    return True


def context_allowed(text, *, candidate=False):
    """Two independent context votes stand unless there is a concrete obligation."""
    plain = header_title(normalized(text.replace("\n", " ; ")))
    # Section numbering and list markers do not specify work quantities.
    if not candidate:
        plain = re.sub(r"^(?:\d+(?:\.\d+)*[.)]|[а-яa-z][.)]|[•–-])\s+", "", plain)
    if any(
        p.search(plain) for p in (INJECTION, DIRECTIVE, MONEY, PENDING, CONDITIONAL)
    ):
        return False
    if candidate and NEGATIVE.search(plain):
        return False
    if not candidate and not TASK_DATE.match(plain):
        plain = re.sub(r"^\d+(?:\.\d+)+\s+(?=[а-я])", "", plain)
    if HEADING.fullmatch(plain) or HEADING_TITLE.fullmatch(plain):
        return True
    if re.search(
        r"\b(?:срок\w*|предусмотр\w*|подлеж\w*|регламент\w*|"
        r"необходим\w*|не позднее|еже[а-я]+|по графику|только|кажд\w*|требования к)\b|[<>≤≥%]",
        plain,
    ):
        return False
    # Guard the entire paragraph, including conditions following a heading.
    for part in re.split(r"(?:(?<!\d{4} г)\.|[!?;])\s+|\n", plain):
        part = part.strip(" .")
        words = TOKEN.findall(part)
        if not words:
            continue
        if any(
            REQUEST.fullmatch(w) and not w.endswith("ности") and not COUNT.fullmatch(w)
            for w in words
        ):
            return False
        # A present-tense negative predicate can impose a condition on
        # the result, including after a descriptive caption.
        if re.search(r"\bне [а-я]+(?:[еиюяау]т)(?:ся)?\b", part):
            return False
        if "без" in words or any(
            m.start() == 0 or m[0] not in {"не", "нет"} for m in NEGATIVE.finditer(part)
        ):
            return False
        # A present passive can specify how a deliverable must be provided.
        # Do not infer background solely from the reflexive ending.
        for i, word in enumerate(words):
            if not word.endswith("тся"):
                continue
            infinitive = re.sub(r"(?:[ею]тся|[ия]тся)$", "ть", word)
            if any(
                pattern.fullmatch(form)
                for form in (word, infinitive)
                for pattern in (VERBS, ACTION_PATTERN)
            ) or not re.fullmatch(
                r"(?:в|на) [а-я]+ (?:№?\s*\d+|[а-я]+[ая])", " ".join(words[i + 1 :])
            ):
                return False
        # A labelled identifier or a location in a description is not a
        # quantity. Dates outside previously stripped metadata remain guarded.
        location = re.search(r"\bв [а-я]+ №?\s*\d+$", part) and any(
            w.endswith(("тся", "на", "но", "ны", "ен")) for w in words[1:]
        )
        if not candidate and "\t" not in text and descriptive_prose(part, words):
            continue
        if re.search(r"[:=]|\s[-–—]\s", part if candidate else part.removesuffix(":")):
            return False
        if re.search(r"\b[a-z]+\b", part) and (candidate or not PAST.search(part)):
            return False
        if (
            UNIT.search(part)
            or COUNT.search(part)
            or (re.search(r"\d", REFERENCE_FIELD.sub("", part)) and not location)
        ):
            return False
        if re.match(rf"^(?:{DOC_LABEL} на|[а-я]+ (?:о|об)) ", part):
            continue
        if (
            not candidate
            and is_heading(text.strip())
            and DETAIL.fullmatch(words[0] + ":")
            and dependent_action(words)
        ):
            continue
        if nominal_task(words):
            return False
        if VERBS.fullmatch(words[0]):
            return False
        if ACTION_PATTERN.fullmatch(words[0]) and not (
            location and any(w.endswith("тся") for w in words[1:])
        ):
            return False
    return True


def context_denied(source, reader):
    """Reopen a description for review, without selecting or reading evidence."""
    plain = normalized(source)
    if NEGATIVE.search(plain) or neutral_heading(source):
        return False
    # Count lexical keys only once, not again through their action aliases.
    # Require the predicate as well as its subject in one negative clause.
    words = TOKEN.findall(plain)
    predicates = {
        key
        for word in words
        if re.fullmatch(r"[а-я]{3,}[аеиуюя]т(?:ся)?", word)
        for key in search_keys(word)
    }
    source_keys = search_keys(source)
    keys = {k for k in source_keys if len(k) >= 3 and k.isalpha()}
    if not predicates or not keys - predicates:
        return False
    labels = {k for k in source_keys if re.search(r"\d", k)}
    owners = {stem(w) for w in words if stem(w)[:6] in keys - predicates}
    for ref, indexed in reader.index.items():
        if ref in reader.tools.table_headers or not predicates & indexed:
            continue
        if len(keys - indexed) > 1:
            continue
        for fact in reader.tools.facts[ref]:
            if fact.status != "denied":
                continue
            for clause in re.split(r",\s+|\s+(?:но|а)\s+", normalized(fact.text)):
                if not NEGATIVE.search(clause):
                    continue
                local = search_keys(clause)
                if not predicates & local or not labels <= local:
                    continue
                # The retrieval index truncates words. Reject a collision
                # between two named subjects sharing just that prefix.
                nouns = {stem(w) for w in TOKEN.findall(clause)}
                if any(w[:6] in local and w not in nouns for w in owners):
                    continue
                terms = {k for k in local if len(k) >= 3 and k.isalpha()}
                if keys <= terms or (
                    len(terms) >= 3 and terms < keys and len(keys - terms) == 1
                ):
                    return True
    return False


def reported_status(text, fact):
    """Keep the original span when the parser folded a separate status into a result."""
    if fact.status != "uncertain" or not fact.action or text == fact.text:
        return fact
    start = text.find(fact.text)
    if start < 0 or text.find(fact.text, start + 1) >= 0:
        return fact
    boundary = SENTENCE.match(text, start + len(fact.text))
    if not boundary:
        return fact
    status = next(sentences(text[boundary.end() :]))
    plain = normalized(status)
    if not standalone_status(plain) or not completion_issue(plain):
        return fact
    return replace(fact, text=text[start : boundary.end() + len(status)])


def scoped_facts(tools, source, refs):
    """Keep row positions and isolate unrelated clauses or table identifiers."""
    from .qwen_tables import different_identity, table_identity

    required = table_identity(tools.columns.get(source, {}))
    if not required:
        if not tools.columns.get(source) and not any(
            tools.columns.get(r) for r in refs
        ):
            facts = tools.facts.copy()
            for ref, group in tools.facts.items():
                if not tools.columns.get(ref) and any(
                    f.status == "uncertain" for f in group
                ):
                    facts[ref] = [
                        reported_status(tools.semantic_text[ref], f) for f in group
                    ]
            return focus_prose(tools.semantic_text[source], refs, facts)
        return tools.facts
    result = {}
    for ref, facts in tools.facts.items():
        other = table_identity(tools.columns.get(ref, {}))
        result[ref] = [] if ref not in refs and different_identity(required, other) else facts
    return result


def review_proof(
    tools,
    source,
    label,
    refs,
    *,
    gap,
    rechecked,
    links,
    conflict,
    unlinked,
    reverse=False,
):
    """Only a cited proof can support a task. Search can request scrutiny, never settle it."""
    text = tools.refs[source].text
    if INJECTION.search(text) or any(INJECTION.search(tools.report[r]) for r in refs):
        return "insufficient", "injection", []
    if not refs and label == "contradicted":
        return "insufficient", "unlinked", []
    if label == "contradicted":
        return "contradicted", "conflict", refs
    if unlinked:
        return "insufficient", "unlinked", refs
    if conflict is not None and label != "supported":
        return "insufficient", "conflict", list(dict.fromkeys([*refs, *conflict]))
    if label == "context":
        return "insufficient", "context", []
    if not refs:
        return "insufficient", "missing", []
    if rechecked and not reverse and label == "supported" and not links:
        if conflict is not None:
            return "insufficient", "conflict", list(dict.fromkeys([*refs, *conflict]))
        return "insufficient", "binding", refs
    issue, extra = support_issue(
        tools.semantic_text[source],
        refs,
        scoped_facts(tools, source, refs),
        pairs=links,
        reverse=reverse,
    )
    ids = list(dict.fromkeys([*refs, *extra]))
    if issue == "denied":
        return "contradicted", issue, ids
    if label != "supported" or issue and issue not in CLARIFIABLE:
        return "insufficient", issue or "gap", ids
    if tools.disputed(source, refs):
        return "insufficient", "rules", refs
    plain = normalized(text)
    if MONEY.search(plain) or primary_roles(plain) or neutral_heading(text):
        return "insufficient", "scope", refs
    if issue:
        return "insufficient", issue, ids
    if gap:
        return "insufficient", "gap", refs
    if not rechecked and conflict is not None:
        return "insufficient", "conflict", refs
    return "supported", "", refs


def restricted(text):
    if primary_roles(text) or MONEY.search(text) or REFERENCE.search(text):
        return "Документы, реквизиты и суммы требуют формальной сверки."
    if (
        NEGATIVE.search(text)
        or PROHIBITION.search(text)
        or re.search(r"\b(?:либо|или)\b", text)
    ):
        return "Нужна проверка ограничения или альтернативы в требовании."
    return ""


def invalid_quote(text, item, report):
    if "source_quote" in item and normalized(item["source_quote"]) != text:
        return SOURCE_QUOTE_INCOMPLETE
    if (quote := item.get("evidence_quote")) and not any(
        normalized(quote) in normalized(report[ref]) for ref in item.get("evidence", [])
    ):
        return "Цитата отсутствует в указанных фрагментах отчёта."
    return ""


def ground(source, item, report, facts, *, subject=None):
    """Return assessment, explanation and IDs. A model never supplies factual text."""
    verdict = item["verdict"]
    refs = list(dict.fromkeys(item.get("evidence", [])))
    text = normalized(source)
    if INJECTION.search(text) or any(INJECTION.search(report[r]) for r in refs):
        return (
            "insufficient",
            "Фрагмент содержит инструкции для модели. Нужна проверка по оригиналу.",
            [],
        )
    if neutral_heading(source):
        return "context", "Заголовок документа или раздела.", []
    if verdict == "context":
        return (
            "insufficient",
            "Проверьте, содержит ли фрагмент самостоятельное требование.",
            [],
        )
    if reason := invalid_quote(text, item, report):
        return "insufficient", reason, []
    if verdict == "missing":
        return (
            "insufficient",
            "В выбранных фрагментах нет полного подтверждения. Сверьте с отчётом.",
            refs,
        )
    if reason := restricted(text):
        return "insufficient", reason, []
    assessment, used = check_claims(subject or source, refs, facts)
    if assessment == "supported" and verdict == "covered":
        return (
            assessment,
            "Для всех частей требования найдены действия и объекты в отчёте.",
            used,
        )
    if assessment == "contradicted":
        return (
            assessment,
            "В отчёте есть отрицание или противоположное действие. Сверьте с требованием.",
            used,
        )
    terms = search_keys(source)
    useful = [ref for ref in refs if (terms & search_keys(report[ref]))]
    return "insufficient", CHECK_DETAILS, used or useful


def assess(source, verdict, source_quote, quote, evidence):
    """Compatibility for callers explicitly requesting a quotation check."""
    report = dict(enumerate(evidence))
    item = {
        "source_quote": source_quote,
        "verdict": verdict,
        "evidence": list(report),
        "evidence_quote": quote,
    }
    if verdict == "covered" and not quote:
        return "manual", "Отсутствует цитата отчёта."
    status, reason, _ = ground(
        source, item, report, {r: clauses(t, True) for r, t in report.items()}
    )
    if status == "supported":
        return "covered", None
    if status == "context":
        return "context", None
    return "manual", reason
