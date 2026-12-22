"""Прямые противоречия в составе результата и условиях отбора одной задачи."""

import re
from dataclasses import dataclass

from auditor.qwen_quantities import OPERATORS
from auditor.rules_attributes import WORD_DAYS
from auditor.rules_core import normalize
from auditor.rules_fields import MONTHS
from auditor.rules_tasks_extract import STOP_WORDS, Work, completion_issue, object_stem

_REQUEST = re.compile(
    r"\b(?:не )?(?:(?P<include>включ(?:ать|ить))"
    r"|(?P<contains>долж(?:ен|на|но|ны) (?:содержать|включать))"
    r"|(?P<show>выводить|вывести|показать|показывать|отображать|отобразить)"
    r"|(?P<select>отобрать|отбирать)|(?P<export>выгрузить|экспортировать)"
    r"|(?P<make>сформировать|подготовить|создать))\b"
)
_REPORT = re.compile(
    r"\b(?:не )?(?:(?P<include>включ(?:ен[аоы]?|или|а[ею]тся))"
    r"|(?P<contains>содерж(?:ит|ат)|включа[ею]т)"
    r"|(?P<show>(?:выведен|показан|отображен)[аоы]?|вывели|показали|отобразили"
    r"|вывод[ия]тся|(?:показыва|отобража)[ею]тся)"
    r"|(?P<select>отобра(?:н[аоы]?|ли)|отбира[ею]тся)"
    r"|(?P<export>выгружен[аоы]?|выгрузили|экспортирован[аоы]?)"
    r"|(?P<make>(?:сформирован|подготовлен|создан)[аоы]?))\b"
)
_UNBOUND = re.compile(
    r"[^\w -]|\b(?:и|а|но|кроме|если|при|не|ли|бы|могут|можно|"
    r"он[аои]?|н?(?:его|ему|ей|ее|их|им|ем)|это|туда)\b"
)
_TARGET = re.compile(r"\b(?:в|на) ")
_NAMED_TARGET = re.compile(r"(?:в|на) (?!формат[аеу]?\b)[а-я]{2,}\b")
_FEATURE = re.compile(r" (без|со?) ")
_ONLY = re.compile(r"\b(?:только|исключительно) ")
_ORDINAL = re.compile(r"([0-9]+)-(?:й|я|ой|го|ого|ей|му|ому|м|ом|ую|ю|ый|ая|ое)")
_ENDING = re.compile(r"(?:ого|его|ой|ей|ый|ий|ая|яя|ое|ее|ую|юю|ом|ем|ому|ему)$")
_LABEL = re.compile(r"[а-я]+(?:[аяыиь]|ом|ем|ой|ей|ью)")


@dataclass(frozen=True)
class _Condition:
    action: str
    target: str
    subject: str
    included: bool
    only: bool
    feature: bool = False


def _arguments(before, after, target):
    """Глагол или предлог разделяет именную группу и адресат вывода."""
    if before and after:
        if _TARGET.match(before):
            return before, after
        if _TARGET.match(after):
            return after, before
        return None
    text = before or after
    if target and text.startswith(target + " "):
        return target, text[len(target) + 1 :]
    if match := _TARGET.search(text):
        return text[match.start() :], text[: match.start()].strip()
    return "", text


def _accusative(phrase):
    """В пассивной конструкции подлежащее стоит в именительном падеже."""
    head, space, tail = phrase.partition(" ")
    if head.isalpha() and head.endswith(("а", "я")) and not head.endswith(("ая", "яя")):
        head = head[:-1] + ("у" if head.endswith("а") else "ю")
    return head + space + tail


def _parse(text, verb, anchor):
    before, after = text[: verb.start()].strip(), text[verb.end() :].strip()
    action = verb.lastgroup
    included = not verb[0].startswith("не ")
    if _UNBOUND.search(f"{before} {after}"):
        return None
    if action == "contains":
        if not before or not after:
            return None
        if verb[0].endswith(("ит", "ет")) or "должна " in verb[0]:
            before = _accusative(before)
        action, target, subject = "include", f"в {before}", after
    elif action in {"make", "export"}:
        if not included or before and after and not re.match(r"(?:в|со?|без) ", after):
            return None
        target, subject = "", f"{before} {after}".strip()
    elif args := _arguments(before, after, anchor):
        target, subject = args
    else:
        return None
    if not subject or _ONLY.search(target) or len(_TARGET.findall(target)) > 1:
        return None
    # Одиночный код или указание формата не называют носитель результата.
    if target and not _NAMED_TARGET.match(target):
        return None
    subject, only = _ONLY.subn("", subject)
    if only > 1 or (not included and only) or (action == "include" and not target):
        return None
    if verb[0].endswith("а"):
        subject = _accusative(subject)
    # Не переносим отрицание глагола на признак вложенной выборки.
    if action in {"make", "export"} and (feature := _FEATURE.search(subject)):
        base, field = subject[: feature.start()], subject[feature.end() :]
        if _TARGET.match(base) or _FEATURE.search(field):
            return None
        if action == "make":
            action, base = "include", f"в {base}"
        return _Condition(action, base, field, feature[1] != "без", False, True)
    return _Condition(action, target, subject, included, bool(only))


def _field(text):
    # Согласуем падежи только при сравнении разных предлогов.
    return tuple(
        re.sub(r"(?:ых|их)$", "", object_stem(word)) if word.isalpha() else word
        for word in text.split()
    )


def _selector(phrase):
    """Ключ выборки без значения признака и единственное значение признака."""
    words = phrase.split()
    if not words or words[0] in STOP_WORDS or words[-1] in MONTHS:
        return None
    if set(words).intersection(OPERATORS) or "по" in words:
        return None
    values = []
    for i, word in enumerate(words):
        if match := _ORDINAL.fullmatch(word):
            value = match[1]
        elif word.isdecimal():
            if i != len(words) - 1 or i < 2 or not _LABEL.fullmatch(words[i - 1]):
                return None
            value = word
        elif _ENDING.search(word):
            stem = _ENDING.sub("", word)
            value = WORD_DAYS.get(stem + "ого") or WORD_DAYS.get(stem + "его")
            if not value:
                continue
        elif re.search(r"\d", word):
            return None
        else:
            continue
        values.append((i, str(value).lstrip("0")))
    parts = _FEATURE.split(phrase)
    if len(parts) > 3:
        return None
    if len(values) == 1:
        i, number = values[0]
        # «С» обозначает и начало диапазона. Для числового признака
        # принимаем только явно выраженный творительный падеж.
        if len(parts) == 3 and not re.search(
            r" со? [а-я]+(?:ом|ем|ой|ей|ью) \d+$", phrase
        ):
            return None
        if i and number and (words[i].isdecimal() or i == len(words) - 2):
            return (words[:i], words[i + 1 :]), number
    if not values and len(parts) == 3:
        base, preposition, field = parts
        return (base, _field(field)), preposition != "без"
    return None


def _unique(work, pattern, anchor=""):
    if not work.description or not work.quote or len(work.details) > 1:
        return None
    if work.status == "manual" or work.status_quote and work.denied:
        return None
    header = None
    quote, ref = work.quote
    if work.details:
        # Условие в продолжении относится к тому же явно названному результату.
        title = normalize(quote).removesuffix(".")
        verbs = list(pattern.finditer(title))
        if (
            len(verbs) != 1
            or verbs[0].lastgroup not in {"make", "export"}
            or _FEATURE.search(title)
            or _UNBOUND.search(title)
        ):
            return None
        header = verbs[0].lastgroup, _field(pattern.sub("", title))
        quote, ref = work.details[0]
    text = normalize(quote).removesuffix(".")
    verbs = list(pattern.finditer(text))
    if len(verbs) != 1 or not ref or completion_issue(text) == "manual":
        return None
    if condition := _parse(text, verbs[0], anchor):
        return condition, quote, ref, header
    return None


def condition_conflict(left: Work, right: Work) -> tuple[str, list[str]] | None:
    """Для сопоставленной пары вернуть объяснение и ссылки на условие и факт."""
    number = left.number.value
    if (
        not isinstance(number, str)
        or not number
        or not left.number
        or not right.number
        or number != right.number.value
        or "position" in (left.style, right.style)
        or left.qualifiers != right.qualifiers
        or left.context_codes != right.context_codes
    ):
        return None
    plan, fact = _unique(left, _REQUEST), _unique(right, _REPORT)
    # После начального предлога граница двух групп может быть видна
    # только во второй фразе. Без такой границы не подбираем разбиение.
    if fact and not plan:
        plan = _unique(left, _REQUEST, fact[0].target)
    elif plan and not fact:
        fact = _unique(right, _REPORT, plan[0].target)
    if not plan or not fact:
        return None
    expected, request, source, title = plan
    actual, report, evidence, result = fact
    if (
        title != result
        or expected.action != actual.action
        or expected.target != actual.target
    ):
        return None
    if expected.included != actual.included:
        key = _field if expected.feature or actual.feature else str
        if not expected.target or key(expected.subject) != key(actual.subject):
            return None
        reason = "Противоречие в составе результата."
    elif expected.only and expected.included:
        a, b = _selector(expected.subject), _selector(actual.subject)
        if not a or not b or a[0] != b[0] or a[1] == b[1]:
            return None
        reason = "Для одной выборки указаны разные условия отбора."
    else:
        return None
    message = (
        f"В задаче № {number.upper()} указано «{request.rstrip('.')}», "
        f"в отчёте «{report.rstrip('.')}». {reason}"
    )
    return message, [source, evidence]
