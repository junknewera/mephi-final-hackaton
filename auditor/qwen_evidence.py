"""Conservative grounding for model suggestions."""

import re

from .rules_tasks_extract import (
    ACTION_PATTERN,
    DOCUMENT_META,
    HEADING,
    PAST_OR_PLAN,
    is_heading,
)

WORD = re.compile(r"[а-яa-z]{3,}", re.IGNORECASE)
TOKEN = re.compile(
    r"[^\W\d_]+(?:[-–][\w]+)*|[+−–-]?\d+(?:[.,:/-]\d+)*|[<>≤≥±%№=≠≈~₽$€/×·]"
)
ACTION_END = re.compile(r"(?:ить|ать|ять|еть|уть|оть|лен[аоы]?|[нт][аоы]?)$")
COMPLETION_MARKER = re.compile(
    r"(?:выполнить|выполнен[аоы]?|завершить|завершен[аоы]?|сделать|сделан[аоы]?|готов[аоы]?)"
)
SOURCE_QUOTE_INCOMPLETE = "Цитата не охватывает исходное требование целиком."
PRIMARY = re.compile(
    r"\b(?:акт(?:а|ом|ы)?|сч[её]т(?:а|ом|ы)?|упд|плат[её]жн\w* поручени\w*)\b",
    re.IGNORECASE,
)
REFERENCE = re.compile(
    r"\b(?:номер\s+(?:заявки|договора)|(?:заявк\w*|договор)\s*№)", re.IGNORECASE
)
ATTACHMENT = re.compile(
    r"прилож|предостав|переда|выгруз|скриншот|сертификат|протокол", re.IGNORECASE
)
COMPLETED = re.compile(
    r"\b(?:приложен(?:а|о|ы)?|предоставлен\w*|передан\w*|выполнен\w*|готов(?:а|о|ы)?|"
    r"создан\w*|сделан\w*|подготовлен\w*|установлен\w*|запущен\w*|реализован\w*|"
    r"завершен\w*|содержит)\b",
    re.IGNORECASE,
)
UNCERTAIN = re.compile(
    r"\b(?:не(?!\s+(?:позднее|ранее|более|менее)\b)|нет|без|отсутств\w*|необходим\w*|"
    r"требуется|планир\w*|запланир\w*|отлож\w*|перенес\w*|готовит\w*|"
    r"начат\w*|в процессе|будет|следует|вместо|взамен|ошибоч\w*)\b",
    re.IGNORECASE,
)
CLAUSE_BOUNDARY = re.compile(r"(?<=[.!?;])\s+|,\s+")
COMPOUND = re.compile(r"[;\n]|\b(?:и|либо|или|а также)\b", re.IGNORECASE)
STOPWORDS = {
    "для",
    "или",
    "при",
    "над",
    "под",
    "это",
    "который",
    "итоговый",
    "итоговому",
    "итоговом",
    "итогового",
    "отчет",
    "отчете",
    "отчету",
    "отчета",
    "работ",
    "работы",
    "работа",
    "выполнить",
    "подготовить",
    "приложить",
    "предоставить",
    "создать",
    "указать",
}


def normalized(text):
    return " ".join(text.casefold().replace("ё", "е").split())


def keywords(text):
    return {
        (word.rstrip("аяуыиеюо") if len(word) == 5 else word[:5])
        for word in WORD.findall(normalized(text))
        if word not in STOPWORDS
    }


def terms_match(source, evidence):
    terms = keywords(source)
    matched = terms & keywords(evidence)
    return len(matched) >= 2 and matched == terms


def signature(text):
    """Keep ordered objects, relations and values. Normalize known action forms."""
    actions, terms = [], []
    for token in TOKEN.findall(normalized(text)):
        if action := ACTION_PATTERN.fullmatch(token):
            stem = ACTION_END.sub("", token)
            actions.append((action.lastgroup, stem if len(stem) >= 4 else token))
        elif not COMPLETION_MARKER.fullmatch(token):
            # Only a single Russian case vowel may vary. Keep every other character.
            if len(token) >= 5 and token.isalpha() and token[-1] in "аеёиоуыэюя":
                token = token[:-1]
            terms.append(token)
    return tuple(actions), tuple(terms)


def rule_scope(source):
    """Select a rule family only for a standalone explicit requirement."""
    if COMPOUND.search(source):
        return ()
    if PRIMARY.search(source):
        return "missing_act", "missing_invoice", "missing_upd", "missing_payment"
    if ATTACHMENT.search(source):
        return ("task_attachment",)
    if REFERENCE.search(source):
        return "application_ref", "contract_ref"
    return ()


def useful_candidate(source, quote):
    return terms_match(source, quote) or (
        not PRIMARY.search(source)
        and not ATTACHMENT.search(source)
        and len(keywords(quote)) >= 2
        and bool(COMPLETED.search(quote))
    )


def completed_citation(source, quote, evidence):
    citation = normalized(quote)
    if not citation or UNCERTAIN.search(source):
        return False
    expected_actions, expected_terms = signature(source)
    if not expected_terms or len(expected_actions) > 1:
        return False
    clauses = [
        clause
        for text in evidence
        for clause in CLAUSE_BOUNDARY.split(normalized(text))
    ]
    for clause in clauses:
        actions, terms = signature(clause)
        if UNCERTAIN.search(clause) and (
            not actions
            or actions == expected_actions
            and set(expected_terms) <= set(terms)
        ):
            return False
    return any(
        clause in citation
        and COMPLETED.search(clause)
        and not UNCERTAIN.search(clause)
        and signature(clause) == (expected_actions, expected_terms)
        for clause in clauses
    )


def neutral_heading(source):
    text = normalized(source)
    if "\n" in source or not is_heading(text):
        return False
    if HEADING.fullmatch(text):
        return True
    return bool(
        (text.endswith(":") or DOCUMENT_META.match(text))
        and ":" not in text.removesuffix(":")
        and not any(
            pattern.search(text)
            for pattern in (
                ACTION_PATTERN,
                PAST_OR_PLAN,
                UNCERTAIN,
                PRIMARY,
                ATTACHMENT,
            )
        )
    )


def assess(source, verdict, source_quote, quote, evidence):
    """Return a grounded decision and an explanation when it needs manual review."""
    if verdict == "context":
        if neutral_heading(source):
            return "context", None
        return (
            "manual",
            "Модель отнесла эти фрагменты к контексту. Уточните, содержат ли они требования.",
        )
    if verdict == "manual":
        return "manual", None
    if verdict == "missing":
        return (
            "manual",
            "Модель не нашла подтверждение. Проверьте требование по отчёту.",
        )
    if PRIMARY.search(source):
        return (
            "manual",
            "Наличие первичного документа нужно проверить по самому документу.",
        )
    if normalized(source_quote) != normalized(source):
        return "manual", SOURCE_QUOTE_INCOMPLETE
    if verdict == "covered":
        if not quote or not any(
            normalized(quote) in normalized(text) for text in evidence
        ):
            return (
                "manual",
                "Подтверждающая цитата отсутствует в указанных фрагментах отчёта.",
            )
        if not completed_citation(source, quote, evidence):
            return "manual", "Цитата не подтверждает требование и его явные реквизиты."
        return "covered", None
    return "manual", "Смысловое соответствие требует ручной сверки."
