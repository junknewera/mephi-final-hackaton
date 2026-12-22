"""Сверка явно названных реквизитов одного задания в прозаических документах."""

import re
from bisect import bisect_right
from dataclasses import dataclass, replace
from itertools import combinations, groupby

from auditor import rules_narrative as narrative
from auditor.documents import Document
from auditor.rules_core import Field, normalize, refs_for
from auditor.rules_fields import DATE, MONTHS, parse_date
from auditor.rules_tasks_extract import (
    DAY,
    FRACTION,
    PARTIAL,
    PROGRESS,
    STATUS_LABEL,
    WorkDate,
    read_works,
    work_date,
)

TASK = (
    r"(?:задач(?:а|е|и|у|ей)|(?:(?:техническ(?:ое|ого|ому|им|ом)|тех\.) )?"
    r"(?:тех)?задани(?:е|я|ю|ем|и)|тз)"
)
TASK_LIST = r"(?:задач(?:и|ам|ах|ами)?|(?:тех)?задани(?:я|й|ям|ях|ями))"
NUMBER_MARK = r"(?:№|#|n(?:o\.?)?)"
ID = (
    r"[а-яa-z0-9]+(?:[-_./][а-яa-z0-9]+|(?:[-_] +| +[-_] *)[а-яa-z]*[0-9][а-яa-z0-9]*)*"
)
ID_MARK = re.compile(r"[\d_]")
NUMBER = re.compile(
    rf"\b(?:(?:(?:под )?номер(?:ом)?|№) +{TASK} *(?:[:=] *)?(?:{NUMBER_MARK} *)?"
    rf"|{TASK} *(?:{NUMBER_MARK} *|(?:(?:оформлен[ао]?|зарегистрирован[ао]?|учтен[ао]?) )?"
    rf"(?:под|с) номером +|номер *[:=]? *|(?P<label>: *)))"
    rf"[«\"']?(?P<value>{ID})(?![\w/])"
)
BARE_NUMBER = re.compile(rf"\b{TASK} +(?P<value>{ID})(?=[»\"']?\s*(?:$|[.,;:!?)]))")
NUMBER_LIST = re.compile(rf"\b{TASK_LIST} *(?:{NUMBER_MARK} *|(?=\d))(?P<value>{ID})")
NUMBER_SERIES = re.compile(
    rf"^[»\"']?\s*(?:[,;]|\b(?:и|или|либо|по|до)\b|[-/])\s*"
    rf"(?:{NUMBER_MARK}\s*)?(?=[а-яa-z0-9_./-]*{ID_MARK.pattern})[а-яa-z0-9_./-]+"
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
WORD_DAYS: dict[str, int] = dict(zip(ORDINAL_DAYS, range(1, 20)))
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
    rf"(?:\d{{4}}|{YEAR_WORDS})|{DATE}|{DAY}(?! (?:\d|две тысячи)))(?: года| г\.?)?(?!\w)"
)
DATE_SERIES = re.compile(
    rf"^\s*(?:[,;-]|и\b|или\b|либо\b|по\b|до\b)\s*(?:{DATE_VALUE})"
)
DELIVERY = r"(?:сдачи|передачи|представления|предоставления|подачи|выполнения|завершения|окончания|оказания)"
DELIVERABLE = r"(?:результат\w*|материал\w*|работ\w*|задани\w*|задач\w*|отчет\w*|документ\w*|проект\w*|услуг\w*)"
COLLECTIVE = r"(?:всех(?: [а-я0-9-]+)?|обеих|обоих) (?:задач|заданий|работ|услуг)\b"
OBJECT = re.compile(rf"\b(объект|этап)[аеу]? *{NUMBER_MARK} *({ID})(?![\w/])")
ORIGIN = (
    r"(?:(?:по|согласно|в) (?:заявке|тз|техническо(?:му заданию|м задании)|договору|договоре)"
    rf"|из (?:заявки|тз|договора))(?: *№ *{ID})?"
)
QUALIFIER = (
    rf"(?: {COLLECTIVE}|(?: {DELIVERABLE}){{0,2}})"
    rf"(?: (?:по|для) {OBJECT.pattern})?"
    rf"(?: по (?:плану|заданию)|,? (?:(?:указан\w*|установлен\w*) )?{ORIGIN},?)?"
)
CHANGED = r"(?:изменен|перенесен|продлен|пересмотрен|перенесли|продлили|изменили)"
AGREEMENT = r"(?:по соглашению сторон|по согласованию с \w+|по доп(?:олнительному|\.) соглашению)"
REVISION = re.compile(
    r"\b(?:(?:новый|измененный|перенесенный|продленный) (?:согласованный )?срок"
    rf"|{CHANGED}|{AGREEMENT}|доп(?:олнительн\w*|\.) соглашени\w*"
    r"|перенос согласован|(?:перенос|изменение|продление) срока)\b"
)
DEADLINE_NOTE = re.compile(rf"(?: *\([^()]{{1,120}}\)|,? {REVISION.pattern})")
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
    rf"срок(?:а|ом|е|у)?(?: {DELIVERY})?{QUALIFIER}(?: в отчете)?"
    rf"(?: (?:был )?{CHANGED})?(?: {AGREEMENT})?{CONNECTOR}{BOUND}"
    rf"(?P<shift>с {DATE_VALUE} (?:(?:был )?{CHANGED} )?на )?"
    rf"|(?:планов\w*|предусмотренн\w*) дат\w* {DELIVERY}{QUALIFIER}{CONNECTOR}{BOUND}"
    rf"|{ORIGIN} (?:указана |установлена )?дата {DELIVERY}{QUALIFIER}{CONNECTOR}{BOUND}"
    rf"|дат[аеыу] {DELIVERY}{QUALIFIER} (?:по (?:плану|заданию)|{ORIGIN}){CONNECTOR}{BOUND}"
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
EVENT_DATE = re.compile(rf"(?<!\S)(?P<value>{DATE_VALUE})(?:[,:-]? +|$)")
REPEATED_ACTION = re.compile(r"\b(?:повторно|вновь|заново|снова)\b")
SUBMITTED = r"(?:сдал[аи]?|сдан[аоы]?|передал[аи]?|передан[аоы]?|представил[аи]?|представлен[аоы]?)"
HANDOVER = re.compile(
    rf"\b(?:{SUBMITTED}|получ(?:ил[аи]?|ен[аоы]?)|вернул[аи]?|возвращен[аоы]?"
    r"|передач[аи]|получени[ея]|возврата?)\b"
)
TASK_COMPLETION = "срок по плану и дата выполнения"
EXECUTED = r"(?:(?:выполн|заверш|оконч)(?:ил[аи]?|ен[аоы]?)|оказан[аоы]?)"
PERCENT = r"\d{1,3}(?:[.,]\d+)? *(?:%|процент(?:а|ов)?\b)"
EXTENT = rf"(?:{PARTIAL.pattern}|полностью|в полном объеме|(?:на )?{PERCENT})"
WORK_SHARE = r"(?:работ|задачи|задания)\b"
RESULT_STATUS = (
    rf"(?:но )?(?:(?:работы|задача|задание) )?(?:{EXECUTED} )?"
    rf"(?:(?:(?:лишь|только) )?{PARTIAL.pattern}"
    rf"|(?:результат|выполнение) *[:=-]? *частичн(?:ый|ое)\b"
    rf"|{PROGRESS.pattern}(?: (?:{WORK_SHARE}(?: {EXECUTED})?|(?:от )?(?:общего )?объема(?: {WORK_SHARE})?))?"
    rf"|\b(?:готовность {WORK_SHARE}|(?:процент|доля) выполненных работ)"
    rf"(?: составляет)? *[:=-]? *(?P<share>{PERCENT}))"
)
BEFORE_RESULT = re.compile(rf"{RESULT_STATUS}(?:[.,;:] (?:работы|задача|задание))?$")
AFTER_RESULT = re.compile(rf"{RESULT_STATUS}(?= *(?:[).,;:!?-]|$))")
BEFORE_VERB = re.compile(rf"\bна {PERCENT}$")
ACTUAL_DATE = re.compile(
    rf"\b(?:(?:фактический срок |(?:фактическ(?:ая|ой|ую) )?дат[аеыу] (?:фактическ(?:ой|ого) )?)"
    rf"{DELIVERY}{QUALIFIER}{CONNECTOR}"
    rf"|(?:{SUBMITTED}|{EXECUTED})(?: {DELIVERABLE}){{0,2}}(?:\s*[:=-]\s*| +))"
    rf"(?:(?P<extent>{EXTENT})[, :] *)?(?P<value>{DATE_VALUE})"
)
NON_ACTUAL = re.compile(
    r"\b(?:не(?: был[аио]?)?|будет|будут|должен|должна|должно|должны|быть|планируется|"
    r"плановая|плановой|предусмотренная|предусмотренной|ожидаемая|ожидаемой)\s*$"
)
PLAN_SCOPE = re.compile(
    r"\b(?:в|по|согласно) (?:[а-я-]+(?:ом|ем|ой|ей|ому|ему) )?"
    r"(?:план(?:е|у|ах|ам)|смет(?:е|ах|ам))\b"
)
ACTION = re.compile(
    rf"\b(?:(?P<delivery>сдачи|передачи|представления|предоставления|подачи|"
    rf"сдать|передать|представить|предоставить|подать|{SUBMITTED})"
    rf"|(?P<execution>выполнения|завершения|окончания|оказания|выполнить|завершить|{EXECUTED}))\b"
)
TARGET = re.compile(
    r"\b(?:(?P<report>отчет(?:а|ы|ов)?)|(?P<result>результат(?:а|ы|ов)?)"
    r"|(?P<work>работ(?:а|ы|у|е)?)|(?P<task>задани(?:е|я|й)|задач[аиу]?)"
    r"|(?P<materials>материал(?:а|ы|ов)?)|(?P<documents>документ(?:а|ы|ов)?)"
    r"|(?P<drawing>чертеж(?:а|и|ей)?)|(?P<act>акт(?:а|ы|ов)?)"
    r"|(?P<service>услуг[аиеу]?)|(?P<project>проект(?:а|ы|ов)?))\b"
)
DENIED_MILESTONE = re.compile(
    rf"\b(?:не (?:был[аио]? )?(?:{SUBMITTED}|{EXECUTED})"
    rf"|(?:{SUBMITTED}|{EXECUTED}) не был[аио]?)\b"
)
CLAUSE_BOUNDARY = re.compile(r"[.!?;] +|, (?:а|но|при этом) +")
DATE_LABEL = re.compile(r"\b(?:срок|дат[аеыу]|дедлайн)\b")
DATE_CONNECTOR = re.compile(
    rf"^(?: *[:=-]| +(?:не позднее|не позже|к|до|по плану|{ORIGIN}|"
    rf"в отчете|был[аио]?|составлял[ао]?|составляет|истекает|"
    rf"установлен[ао]?|указан[ао]?|как|на|{MODAL})\b)"
)


@dataclass(frozen=True)
class Milestone:
    action: str | None
    target: str | None
    day: WorkDate | None = None
    basis: str | None = None
    revised: bool = False
    task: str | None = None
    collective: bool = False
    object_id: str | None = None
    partial: bool = False

    def matches(self, evidence, *, single=False):
        if self.object_id != evidence.object_id:
            return False
        if (
            single
            and self.task
            and self.task == evidence.task
            and self.action == evidence.action == "execution"
            and evidence.target in (None, "task", "work")
        ):
            return True
        if self.target == "unknown":
            return False
        if evidence.action is None:
            return single and bool(evidence.basis or evidence.revised)
        if self.action != evidence.action:
            return False
        if single and self.target is None:
            return True
        if {self.target, evidence.target} == {None, "work"}:
            return single or self.collective and evidence.collective
        return self.target == evidence.target


def page_texts(document, *, split_lines=False):
    """Склеивает переносы в пределах одной страницы с индексом фрагментов."""
    for _, parts in groupby(document.fragments, lambda part: part.page):
        content, starts, refs = [], [], []
        offset = 0
        for part in parts:
            for line in part.text.splitlines() if split_lines else (part.text,):
                if not (text := normalize(line)):
                    continue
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


def is_task_code(match):
    value = match["value"]
    return bool(ID_MARK.search(value)) or (
        match.re is NUMBER and not match["label"] and "-" in value
    )


def number_candidates(documents):
    for document in documents:
        for text, starts, refs in page_texts(document):
            for pattern in (NUMBER, BARE_NUMBER):
                for match in pattern.finditer(text):
                    value = re.sub(r"\s+", "", match["value"])
                    tail = text[match.end() :]
                    is_code = is_task_code(match)
                    # После «Задача:» может начинаться описание без номера.
                    if not is_code and (pattern is BARE_NUMBER or match["label"]):
                        continue
                    if (
                        not is_code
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


def full_date(value) -> WorkDate | None:
    if re.fullmatch(DAY, value):
        return work_date(value)
    value = re.sub(r" (?:года|г\.?)$", "", value)
    value = re.sub(r" *(?P<separator>[./-]) *(?=\d)", r"\g<separator>", value)
    if match := re.fullmatch(rf"(.+) ({MONTH}) (.+)", value):
        day, month, year = match.groups()
        value = f"{WORD_DAYS.get(day, day)} {month} {WORD_YEARS.get(year, year)}"
    parsed = parse_date(value)
    return WorkDate(parsed.month, parsed.day, parsed.year)


def milestone(text, match, day=None):
    start, end = match.span()
    label = text[start:end]
    action = ACTION.search(label)
    if action is None:
        return Milestone(None, None, day), start
    after = label[action.end() :]
    if action.lastgroup == "execution" and re.search(COLLECTIVE, after):
        target = "service" if "услуг" in after else "work"
        return Milestone("execution", target, day, collective=True), start
    for candidate in (after, label[: action.start()]):
        if target := TARGET.search(candidate):
            return Milestone(action.lastgroup, target.lastgroup, day), start
    if "value" in match.groupdict() and action.end() <= match.start("value") - start:
        until = (
            match.start("extent")
            if match.groupdict().get("extent")
            else match.start("value")
        )
        between = text[start + action.end() : until]
        if re.search(r"[а-я]", between) and not DATE_CONNECTOR.match(between):
            return Milestone(action.lastgroup, "unknown", day), start
    if not DATE_LABEL.search(label):
        # A nearby subject can precede the verb, but cannot come from a prior sentence.
        prefix_start = max(0, start - 100)
        prefix = text[prefix_start:start]
        # Слова внутри названия места не меняют подлежащее.
        if action.lastgroup == "execution" and (subject := WORK_SUBJECT.search(prefix)):
            return Milestone("execution", "work", day), prefix_start + subject.start()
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
    selected = refs[bisect_right(starts, start) - 1 : bisect_right(starts, end - 1)]
    return list(dict.fromkeys(selected))


def deadline_context(text, start, end, value, left, right):
    """Основание и перенос срока относятся только к текущей оговорке."""
    context = text[left:end]
    if note := DEADLINE_NOTE.match(text, end, right):
        context += note[0]
        end = note.end()
    source = re.search(rf"\b{ORIGIN}\b", context)
    change = REVISION.search(context)
    basis = None
    if source:
        if "заявк" in source[0]:
            basis = "application"
        elif "договор" in source[0]:
            basis = "contract"
        else:
            basis = "specification"
    for cue in (source, change):
        if cue:
            start = min(start, left + cue.start())
    return (
        replace(value, basis=basis, revised=value.revised or bool(change)),
        start,
        end,
    )


def task_starts(text):
    """Границы записей задаёт локальный номер, а не разбиение PDF на фрагменты."""
    starts = {}
    for pattern in (NUMBER, BARE_NUMBER):
        for match in pattern.finditer(text):
            number = match["value"].replace(" ", "")
            if (
                is_task_code(match)
                and not re.fullmatch(NUMERIC_DATE, number)
                and not re.match(rf"^ +(?:{MONTH})\b", text[match.end() :])
                and not NUMBER_SERIES.match(text[match.end() :])
            ):
                starts[match.start()] = number
    return sorted(starts.items())


def task_for_event(text, starts, index, fragment, start, value, repeated, actual):
    # Уточнение после «все работы» проверяем вместе с местом и границами задачи.
    qualified = (
        actual
        and value.action == "execution"
        and text.startswith(("работы в ", "работы во ", "работы на "), start)
    )
    if value.collective or (
        not qualified
        and re.search(r"\b(?:все|обе|оба|общий) $", text[max(0, start - 10) : start])
    ):
        return replace(value, collective=True)
    if index < 0:
        return value
    position, task = starts[index]
    if (
        not actual
        and not repeated
        and len(starts) > 1
        and (position < fragment or value.basis and re.match(ORIGIN, text[start:]))
    ):
        # Отдельная итоговая запись после перечня не принадлежит последней
        # позиции. Повторяющиеся поля позиций могут идти с новой строки.
        return value
    return replace(value, task=task)


# Обстоятельство места: определение, предложный падеж и зависимое имя.
# Указание на часть объёма или этап ограничивает само утверждение.
PLACE_NAME = "|".join(
    rf"{left} *\w[\w .,&№+/-]*{right}"
    for left, right in ("«»", '""', "„“", "“”", "‹›", "‘’", "''")
)
WORK_PLACE = re.compile(
    r"(?:в|во|на) (?:[а-я-]+(?:ом|ем|ой|ей|их|ых) ){0,3}"
    r"(?!(?:части|этапе|рамках|план(?:е|ах)|смет(?:е|ах))\b)[а-я-]+(?:е|и|у|ю|о|ах|ях|ой|ей)"
    rf"(?: [а-я-]+(?:а|я|ы|и|ов|ей))?(?: *№ *{ID})?"
    rf"(?: *(?:{PLACE_NAME}))?"
)
WORK_SUBJECT = re.compile(rf"\bработы {WORK_PLACE.pattern} $")


def independent_completion(text, match, start, clause, fragment, entries, index, done):
    """Самостоятельное утверждение о целом объёме без уточнения операции."""
    if start != clause and text[clause:start] not in ("общая ", "все ", "обе "):
        return False
    phrase = text[
        start : match.start("extent") if match["extent"] else match.start("value")
    ]
    verb = ACTION.search(phrase, match.start() - start)
    if not verb:
        return False
    label = DATE_LABEL.search(match[0])
    if label:
        # У краткого поля нет своего объекта. «Работ» обозначает весь
        # объём, а родительный падеж единственного числа уточняет операцию.
        if verb[0] == "оказания" or not re.fullmatch(
            rf"(?: работ)?{CONNECTOR}", phrase[verb.end() :]
        ):
            return False
    else:
        if not verb[0].endswith("ы") or not re.search(r"\bработы\b", phrase):
            return False
        remainder = TARGET.sub(
            "", phrase[: verb.start()] + phrase[verb.end() :], count=1
        )
        place = remainder.strip(" :=-")
        if (
            place
            and not WORK_PLACE.fullmatch(place)
            and not re.fullmatch(EXTENT, place)
        ):
            return False
    if index < 0:
        return True
    position = entries[index][0]
    # Дата внутри отдельной строки последней задачи остаётся локальной.
    if entries[0][0] < fragment <= position:
        return False
    if label and done and index not in done:
        return False
    header = NUMBER.match(text, position) or BARE_NUMBER.match(text, position)
    # Само поле, непосредственно следующее за номером, относится к позиции.
    return bool(header and re.search(r"[а-яa-z]", text[header.end() : start]))


def partial_result(text, match, previous_end, next_task):
    """Уточнение должно примыкать к дате или сказуемому той же записи."""
    if match["extent"] and AFTER_RESULT.fullmatch(match["extent"]):
        return match.span("extent")
    separators = " .,:;()-"
    left = text[: match.start()].rstrip()
    if (
        not DATE_LABEL.match(match[0])
        and (before := BEFORE_VERB.search(left, previous_end))
        and PROGRESS.fullmatch(before[0])
    ):
        return before.span()
    left = left.rstrip(separators)
    if (before := BEFORE_RESULT.search(left, max(previous_end, len(left) - 100))) and (
        not before["share"] or PROGRESS.fullmatch(before["share"])
    ):
        return before.span()
    right = text[match.end() : next_task].lstrip(separators)
    right = STATUS_LABEL.sub("", right)
    if (after := AFTER_RESULT.match(right)) and (
        not after["share"] or PROGRESS.fullmatch(after["share"])
    ):
        offset = next_task - len(right)
        return offset, offset + after.end()
    return None


def date_candidates(documents, *, actual=False, common_term=False):
    for document in documents:
        for text, starts, refs in page_texts(
            document, split_lines=actual and common_term
        ):
            plans = [
                match
                for pattern in (PLAN_DEADLINE, FRONT_DEADLINE)
                for match in pattern.finditer(text)
                if not text.endswith("фактический ", 0, match.start())
            ]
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
            entries = task_starts(text)
            positions = [position for position, _ in entries]
            scoped = [(m, bisect_right(positions, m.start()) - 1) for m in matches]
            repeated = len({i for _, i in scoped if i >= 0}) > 1
            completed_entries = set()
            local_layouts = set()
            header_summary = False
            previous_end = 0
            for match, task_index in scoped:
                day = None
                try:
                    if not DATE_SERIES.match(text[match.end() :]):
                        day = full_date(match["value"])
                except ValueError:
                    pass
                value, start = milestone(text, match, day)
                index = bisect_right(starts, start) - 1
                fragment = starts[index]
                if index and re.fullmatch(
                    rf"{ORIGIN},?", text[starts[index - 1] : fragment].strip()
                ):
                    fragment = starts[index - 1]
                clause = max(fragment, start - 120)
                for boundary in CLAUSE_BOUNDARY.finditer(text, clause, start):
                    clause = boundary.end()
                if (
                    actual
                    and value.action == "execution"
                    and PLAN_SCOPE.search(
                        re.sub(PLACE_NAME, "", text[clause : match.start()])
                    )
                ):
                    # Оставляем источник, чтобы прежняя сверка по строке
                    # не приняла эту же дату за подтверждённое выполнение.
                    value, start = Milestone(None, None, day), clause
                if obj := OBJECT.search(text, clause, match.end()):
                    object_id = obj[1] + " № " + obj[2].replace(" ", "").upper()
                    value = replace(value, object_id=object_id)
                end = match.end()
                if not actual and document.role == "report":
                    if match.groupdict().get("shift"):
                        value = replace(value, revised=True)
                    following = bisect_right(starts, end - 1)
                    right = starts[following] if following < len(starts) else len(text)
                    value, start, end = deadline_context(
                        text, start, end, value, clause, right
                    )
                value = task_for_event(
                    text, entries, task_index, fragment, start, value, repeated, actual
                )
                if actual and value.action and day:
                    next_task = (
                        positions[task_index + 1]
                        if task_index + 1 < len(positions)
                        else len(text)
                    )
                    if qualifier := partial_result(
                        text, match, previous_end, next_task
                    ):
                        value = replace(value, partial=True)
                        start = min(start, qualifier[0])
                        end = max(end, qualifier[1])
                    previous_end = end
                if actual and value.action == "execution" and day:
                    # Отдельное резюме возможно и у перечня без дат по позициям.
                    field = DATE_LABEL.search(match[0])
                    if (
                        (
                            value.target == "work"
                            or common_term
                            and value.target is None
                            and field
                        )
                        and not value.object_id
                        and (common_term or len(entries) > 1)
                    ):
                        outside_list = task_index < 0 or (
                            len(entries) > 1 and task_index == len(entries) - 1
                        )
                        # Разное оформление локальных дат само по себе не
                        # доказывает общий срок. При наличии итога в шапке
                        # проверяем и возможный противоречащий ему итог в конце.
                        inline = task_index >= 0 and positions[task_index] >= fragment
                        separate = len(completed_entries) == len(entries) or (
                            common_term
                            and (
                                not local_layouts
                                or task_index in completed_entries
                                or header_summary
                                and inline not in local_layouts
                            )
                        )
                        if (
                            outside_list
                            and separate
                            and independent_completion(
                                text,
                                match,
                                start,
                                clause,
                                fragment,
                                entries,
                                task_index,
                                completed_entries,
                            )
                        ):
                            value = replace(
                                value, target="work", task=None, collective=True
                            )
                            header_summary |= task_index < 0
                        elif value.task and not field:
                            local_layouts.add(inline)
                    if value.task and value.target in (None, "task", "work"):
                        completed_entries.add(task_index)
                sources = milestone_refs(start, end, starts, refs)
                yield value, sources


def denied_milestones(report, deadline):
    for text, starts, refs in page_texts(report):
        if not DENIED_MILESTONE.search(text):
            continue
        entries = task_starts(text)
        positions = [position for position, _ in entries]
        for match in DENIED_MILESTONE.finditer(text):
            index = bisect_right(positions, match.start()) - 1
            if index >= 0 and deadline.task and entries[index][1] != deadline.task:
                continue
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
    if len(values) == 2 and all(isinstance(v, WorkDate) for v in values):
        first, second = values
        if first.key(second) == second.key(first):
            full = first if first.year else second
            return Field(full, tuple(dict.fromkeys(values[first] + values[second])))
    if len(values) != 1 or None in values:
        refs = tuple(dict.fromkeys(ref for items in values.values() for ref in items))
        return Field(refs=refs, issue="Реквизит неоднозначен")
    value, refs = next(iter(values.items()))
    return Field(value, tuple(dict.fromkeys(refs)))


def same_deadline(item, planned, task):
    """Сравнение пары работ может делить обе ссылки с другой парой."""
    message = item["explanation"].casefold()
    match = re.match(r"№ (\S+)", message)
    if match and match[1].rstrip(".") != task:
        return False
    if isinstance(planned.value, WorkDate) and "по исходным данным -" in message:
        return f"по исходным данным - {planned.value.show()}," in message
    return True


def known_comparison(
    result, code, verdict, planned, reported, *, actual, message=None, task=None
):
    for item in result.comparisons:
        if item.get("code") != code or item["verdict"] != verdict:
            continue
        if code == "task_deadline":
            if not same_deadline(item, planned, task):
                continue
            explanation = item["explanation"].casefold()
            # В одном абзаце могут быть разные сроки по нескольким объектам.
            if (
                message
                and "по исходному документу -" in explanation
                and item["explanation"] != message
            ):
                continue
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
        if not reported.refs and verdict == "manual" and refs == set(planned.refs):
            return True
        if refs.intersection(planned.refs) and refs.intersection(reported.refs):
            return True
    return False


def compare(
    result, code, planned, reported, message, *, matches, actual=False, task=None
):
    verdict = "covered" if matches else "conflict"
    if known_comparison(
        result,
        code,
        verdict,
        planned,
        reported,
        actual=actual,
        message=message,
        task=task,
    ):
        return
    refs = refs_for(planned, reported)
    if matches:
        result.compare(code, verdict, message, refs)
    else:
        result.conflict(
            code, message, refs, "Сверить реквизит по указанным источникам."
        )


def discard_unscoped_deadlines(
    result,
    planned,
    quoted,
    completed,
    task,
    *,
    secondary=None,
    report=None,
    partial_refs=(),
):
    """Убирает решения прежней сверки по этой дате, если она взяла другое событие."""
    removed = []
    for item in result.comparisons:
        if item.get("code") != "task_deadline" or item["source"] not in planned.refs:
            continue
        message = item["explanation"].casefold()
        if item["verdict"] == "manual":
            # Разбор по строкам мог присоединить итог или промежуточную дату.
            # Снимаем только неоднозначность ровно этих двух наборов ссылок,
            # включая число вхождений в одном фрагменте.
            if not task or not re.search(
                rf"«{TASK_COMPLETION}» для № {re.escape(task)}(?: |\.$)", message
            ):
                continue
            if partial_refs and set(item["evidence"]) == set(partial_refs):
                # Тот же номер и те же фрагменты получат точную причину сверки.
                removed.append(item)
            elif (
                completed
                and secondary
                and set(item["evidence"]) == {*completed.refs, *secondary.refs}
                and any(
                    work.number.value == task
                    and work.completed.issue
                    and sorted(work.completed.refs)
                    == sorted((*completed.refs, *secondary.refs))
                    for work in read_works(report).works
                )
            ):
                removed.append(item)
            continue
        if item["verdict"] not in {"covered", "conflict"} or not same_deadline(
            item, planned, task
        ):
            continue
        if TASK_COMPLETION in message:
            if completed is None:
                continue
            evidence = completed
        elif "срок по исходным данным" in message:
            evidence = quoted
        else:
            continue
        if not (
            evidence
            and set(item["evidence"]).intersection(evidence.refs)
            and message.rstrip(".").endswith(evidence.value.show())
        ):
            removed.append(item)
    if not removed:
        return
    for item in removed:
        result.comparisons.remove(item)
        status = {"covered": "passed", "conflict": "failed", "manual": "manual"}[
            item["verdict"]
        ]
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


def single_work(documents):
    """Общую дату выполнения можно отнести только к одной согласованной работе."""
    works = []
    for document in documents:
        items = read_works(document).works
        if len(items) > 1:
            return False
        works.extend(items)
    for left, right in combinations(works, 2):
        if left.number and right.number and left.number.value != right.number.value:
            return False
        if left.actions and right.actions and left.actions.isdisjoint(right.actions):
            return False
        if left.objects and right.objects and left.objects.isdisjoint(right.objects):
            return False
    return bool(works)


def resolve_short_quotes(result, groups, quotes):
    """Без названия события цитату можно отнести лишь к одному сроку источника."""
    for value, refs in quotes:
        if value.action or not value.basis or len(groups) == 1:
            yield value, refs
            continue
        matching = {}
        for key, group in groups.items():
            for event, sources, role in group:
                if role != value.basis:
                    continue
                if value.object_id and value.object_id != event.object_id:
                    continue
                if value.task and value.task != event.task:
                    continue
                matching.setdefault(key, []).extend(sources)
        if len(matching) == 1:
            action, target, obj, task = next(iter(matching))
            yield (
                replace(value, action=action, target=target, object_id=obj, task=task),
                refs,
            )
        else:
            candidates = tuple(ref for parts in matching.values() for ref in parts)
            unconfirmed_deadline(
                result,
                Field(refs=candidates),
                Field(refs=tuple(refs)),
                "ссылка в отчёте не определяет единственный срок в названном источнике",
            )


def common_work_term(group):
    return any(
        event.collective
        and event.action == "execution"
        and event.target in (None, "work")
        and not (event.task or event.object_id)
        for event, _, _ in group
    )


def recover_task_dates(result, report, facts, summaries):
    """Вернуть дату из глагола операции, если к строке был приклеен итог."""
    if not summaries or not any(
        item["verdict"] == "manual"
        and TASK_COMPLETION in item["explanation"].casefold()
        for item in result.comparisons
    ):
        return
    summary_refs = {ref for _, refs in summaries for ref in refs}
    known = {value.task for value, _ in facts if value.action == "execution"}
    # Повторный разбор ограничен задачами с двумя источниками даты.
    # Строку с двумя датами в одном фрагменте делить по ссылке нельзя.
    pending = {
        work.number.value: set(work.completed.refs) - summary_refs
        for work in read_works(report).works
        if work.number
        and work.number.value not in known
        and work.completed.issue
        and summary_refs.intersection(work.completed.refs)
    }
    if not pending:
        return
    local = replace(
        report, fragments=[p for p in report.fragments if p.id not in summary_refs]
    )
    for work in read_works(local).works:
        task = work.number.value
        day = work.completed.value
        if (
            isinstance(task, str)
            and isinstance(day, WorkDate)
            and pending.get(task) == set(work.completed.refs)
        ):
            event = Milestone("execution", "task", day, task=task)
            facts.append((event, list(work.completed.refs)))


def check_deadline(result, originals, report, *, ambiguous_tasks=False):
    groups = {}
    for doc in originals:
        events = list(date_candidates([doc]))
        local = []
        if len(events) > 1:
            local = [w.deadline for w in read_works(doc).works if w.deadline]
        for value, refs in events:
            if not value.action or (ambiguous_tasks and value.target == "task"):
                continue
            if (
                ambiguous_tasks
                and value.action == "execution"
                and value.target in (None, "work")
                and not (value.task or value.object_id)
            ):
                value = replace(value, collective=True)
            # У отдельных работ может повторяться название поля срока.
            # Их парную сверку нельзя заменять одной общей датой документа.
            if (
                len(local) > 1
                and not (value.task or value.collective or value.object_id)
                and any(
                    field.value == value.day
                    and set(field.refs).intersection(refs)
                    and task_completion_refs(result, field, None)
                    for field in local
                )
            ):
                continue
            key = value.action, value.target, value.object_id, value.task
            groups.setdefault(key, []).append((value, refs, doc.role))
    if not groups:
        return
    # Уточнение «работ» не создаёт второе событие при единственном объекте.
    generic = ("execution", None, None, None)
    work = ("execution", "work", None, None)
    if generic in groups and work in groups and len(groups) == 2:
        groups[work].extend(groups.pop(generic))
    quotes = list(resolve_short_quotes(result, groups, date_candidates([report])))
    common_term = any(common_work_term(group) for group in groups.values())
    facts = list(date_candidates([report], actual=True, common_term=common_term))
    summaries = [
        (v, refs)
        for v, refs in facts
        if common_term and v.collective and v.target == "work" and not v.object_id
    ]
    single = len(groups) == 1
    separate_tasks = len({key[3] for key in groups}) > 1
    if separate_tasks:
        recover_task_dates(result, report, facts, summaries)
    missing = []
    for group in groups.values():
        deadline = group[0][0]
        if (
            deadline.action == "execution"
            and deadline.target == "unknown"
            and not ambiguous_tasks
            and single
            and single_work([*originals, report])
        ):
            deadline = replace(deadline, target="work")
        if separate_tasks:
            scoped_quotes = [(v, refs) for v, refs in quotes if v.task == deadline.task]
            scoped_facts = [(v, refs) for v, refs in facts if v.task == deadline.task]
            if common_work_term(group):
                # Для общего срока сохраняем и локальные даты как основания
                # ручной сверки, если отдельной даты всего объёма нет.
                scoped_facts = facts
        else:
            scoped_quotes, scoped_facts = quotes, facts
        only_term = single or bool(
            deadline.task and sum(key[3] == deadline.task for key in groups) == 1
        )
        unmatched = check_milestone(
            result,
            deadline,
            group,
            scoped_quotes,
            scoped_facts,
            report,
            single=only_term,
            summaries=summaries,
        )
        if unmatched:
            missing.append(unmatched)
    if missing:
        planned_refs = tuple(dict.fromkeys(ref for plan, _ in missing for ref in plan))
        report_refs = tuple(dict.fromkeys(ref for _, refs in missing for ref in refs))
        handover = any(
            part.id in report_refs and HANDOVER.search(normalize(part.text))
            for part in report.fragments
        )
        unconfirmed_deadline(
            result,
            Field(refs=planned_refs),
            Field(refs=report_refs),
            "сообщение о передаче, получении или возврате не устанавливает дату по тому же действию и объекту"
            if handover
            else "в отчёте нет однозначной даты по тому же действию и объекту",
        )


def mixed_tasks(group, candidates):
    events = [v for v, _, _ in group] + [v for v, _ in candidates]
    tasks = {v.task for v in events if v.task}
    return len(tasks) > 1 or bool(tasks) and any(v.collective for v in events)


def task_completion_refs(result, planned, task, explicit=()):
    """У пар задач есть свои даты из описаний действий без общего поля даты."""
    return tuple(
        ref
        for item in result.comparisons
        if item.get("code") == "task_deadline"
        and item["source"] in planned.refs
        and item["verdict"] in {"covered", "conflict"}
        and same_deadline(item, planned, task)
        and TASK_COMPLETION in (message := item["explanation"].casefold())
        # У сравнения общего срока нет заголовка исходной работы. Одна
        # передача подтверждает дату этой операции, но не всего объёма.
        and not (message.startswith(TASK_COMPLETION) and HANDOVER.search(message))
        and not any(
            set(refs).intersection(item["evidence"])
            and (not v.day or item["explanation"].rstrip(".").endswith(v.day.show()))
            for v, refs in explicit
        )
        for ref in item["evidence"]
    )


def matching_events(deadline, events, single):
    matches = [(v, refs) for v, refs in events if deadline.matches(v, single=single)]
    # При точной паре отбрасываем чужие номера. Без пары сохраняем
    # несовпадение и его источник для ручной сверки.
    if deadline.task and any(v.task == deadline.task for v, _ in matches):
        return [
            (v, refs) for v, refs in matches if not v.task or v.task == deadline.task
        ]
    return matches


def operation_key(item, role):
    """Сопоставляем сказуемое с его собственным предметом и уточнениями."""
    text = normalize(item.text)
    verbs = narrative.actions_of(text, role)
    if (
        len(verbs) != 1
        or item.review_polarity is not True
        or item.extra
        or not item.objects
        or item.context_codes
    ):
        return None
    verb = verbs[0]
    prefix = text[: verb.start()].strip(" :")
    if role != "report":
        if not narrative.infinitive(verb[0]) or (
            prefix and not re.fullmatch(MODAL, prefix)
        ):
            return None
        prefix = ""
    elif not narrative.passive_form(verb[0]):
        actor = narrative.PLACE.sub("", prefix).strip()
        if not re.search(r"л[аои]?$", verb[0]) or (
            actor and not narrative.WORD.fullmatch(actor)
        ):
            return None
        prefix = " ".join(narrative.PLACE.findall(prefix))
    # Условия «с/без» проверяет сверка содержания. Для срока сохраняем
    # предмет, объём, место и идентификаторы, включая числа без знака номера.
    details = narrative.normalize_counts(prefix + " " + text[verb.end() :])
    context = tuple(
        word
        for word in narrative.WORD.findall(narrative.WITH.sub(" ", details))
        if narrative.stem(word) not in item.objects
    )
    identity = tuple((k, v) for k, v in item.conditions if v not in ("с", "без"))
    key = item.action, item.objects, identity, item.codes, item.measures, context
    return key, verb[0]


def same_operation(plan, infinitive, fact, verb):
    # Новое уточнение может относиться к другому предмету или к доработке.
    if dict(fact.conditions).keys() - dict(plan.conditions).keys():
        return False
    if narrative.passive_form(verb):
        return True
    base = re.sub(r"л[аои]?$", "ть", verb)
    if base == infinitive:
        return True
    # Одной общей группы недостаточно при смене вида того же глагола.
    known = narrative.known_verb(base)
    return bool(
        known
        and known.lastgroup == plan.action
        and narrative.VERB_END.sub("", base) != narrative.VERB_END.sub("", infinitive)
    )


def dated_operations(report):
    for paragraph, refs in narrative.paragraphs(report):
        for sentence in narrative.SENTENCES.split(paragraph):
            text = normalize(sentence).strip(" .")
            match = EVENT_DATE.search(text)
            if not match:
                continue
            if match.start():
                if match.end() != len(text) or re.search(
                    r"\b(?:от|до|к|с|по) $", text[: match.start()]
                ):
                    continue
                body = text[: match.start()].rstrip()
            else:
                body = text[match.end() :]
            if (
                not body
                or "?" in paragraph
                or ";" in body
                or DATE_LABEL.search(body)
                or PLAN_DEADLINE.search(text)
                or narrative.TASK_DATE.search(body)
                or narrative.AUXILIARY.search(body)
                or re.search(rf"\b{FRACTION}", body)
                or narrative.completion_issue(body)
                or PLAN_SCOPE.search(body)
            ):
                continue
            try:
                day = full_date(match["value"])
            except ValueError:
                continue
            if not day:
                continue
            # Связь по времени задаёт порядок, но не общую дату двух событий.
            for link in narrative.PARALLEL.finditer(body):
                if link[0].strip(" ,") not in ("и", "а также"):
                    # Конечную дату нельзя переносить через границу оговорки.
                    body = "" if match.start() else body[: link.start()]
                    break
            chunks = narrative.PARALLEL.split(body)
            if all(narrative.actions_of(chunk, "report") for chunk in chunks):
                yield chunks, day, refs


def late_operation(day, due):
    return (
        isinstance(day, WorkDate)
        and (day.month == due.month or (day.year is not None and due.year is not None))
        and day.key(due) > due.key(day)
    )


def operation_date(source, report, due, previous=()):
    """Даже одна поздняя обязательная операция нарушает общий срок."""
    events = list(dated_operations(report))
    if not (events or previous) or any(number_candidates([source, report])):
        return Field()
    required = {}
    located = set()
    for item in narrative.extract(source):
        if pair := operation_key(item, source.role):
            key, verb = pair
            required.setdefault(key, []).append((item, verb))
            if item.context:
                # Ключ без контекста допустим только для ручной сверки.
                located.add(key[:-1])
    if sum(map(len, required.values())) < 2:
        return Field()
    dates = {}
    disputed = []
    for chunks, day, refs in events:
        matched = []
        after_repeat = False
        for chunk in chunks:
            # Маркер у следующего сказуемого не меняет уже описанный факт.
            if narrative.FREQUENCY.search(chunk) or REPEATED_ACTION.search(chunk):
                after_repeat = True
                continue
            item = narrative.claim(chunk, refs, "report")
            if item and (pair := operation_key(item, "report")):
                key, verb = pair
                plans = [
                    plan
                    for plan, infinitive in required.get(key, ())
                    if same_operation(plan, infinitive, item, verb)
                ]
                exact = [
                    p for p in plans if sorted(p.conditions) == sorted(item.conditions)
                ]
                choices = exact or plans
                if len(choices) == 1 and not after_repeat:
                    matched.append((choices[0], bool(exact)))
                    continue
                if late_operation(day, due) and (
                    choices or (not item.context and key[:-1] in located)
                ):
                    disputed.extend(refs)
            # Спорное место или номер может уточнять всю фразу.
            if narrative.LOCATIVE.search(" " + chunk) or narrative.work_codes(chunk):
                break
        else:
            for plan, exact_match in matched:
                dates.setdefault(plan, []).append((day, refs, exact_match))
    review = []
    for plan, candidates in dates.items():
        # Приоритет полного совпадения действует и при выборе даты в отчёте.
        precise = [(day, refs) for day, refs, exact_match in candidates if exact_match]
        fact = unique(precise or [(day, refs) for day, refs, _ in candidates])
        if late_operation(fact.value, due):
            return Field(fact.value, tuple(refs_for(plan, fact)))
        target = (
            disputed
            if any(late_operation(day, due) for day, _, _ in candidates)
            else review
        )
        target.extend(ref for _, refs, _ in candidates for ref in refs)
    if disputed:
        return Field(
            refs=tuple(disputed),
            issue="позднюю дату нельзя однозначно связать с обязательной операцией",
        )
    # У составной работы дата из строки без подтверждённой привязки
    # остаётся основанием сверки, даже если построчный разбор её принял.
    return Field(refs=tuple(review or previous))


def check_milestone(
    result, deadline, group, quotes, facts, report, *, single, summaries
):
    planned = unique((value.day, refs) for value, refs, _ in group)
    matching = matching_events(deadline, quotes, single)
    quoted_candidates = [(v, refs) for v, refs in matching if not v.revised]
    changed = [ref for v, refs in matching if v.revised for ref in refs]
    actual_candidates = matching_events(deadline, facts, single)
    whole = common_work_term(group)
    if whole and not actual_candidates:
        actual_candidates = [
            (v, refs) for v, refs in facts if v.task and v.action == deadline.action
        ]
    has_summary = any(value.collective for value, _ in actual_candidates)
    if not deadline.task and has_summary:
        actual_candidates = [(v, refs) for v, refs in actual_candidates if not v.task]
    quoted = unique((value.day, refs) for value, refs in quoted_candidates)
    partial = [(v, refs) for v, refs in actual_candidates if v.partial]
    completed = unique((v.day, refs) for v, refs in actual_candidates if not v.partial)
    sources = {role for _, _, role in group}
    bases = {v.basis for v, _ in quoted_candidates if v.basis}
    due = planned.value
    if not isinstance(due, WorkDate):
        if all(v.day for v, _, _ in group):
            issue = "в исходных документах указаны разные сроки одного события"
        else:
            issue = "в исходном документе не указан однозначный срок"
        discard_unscoped_deadlines(result, planned, Field(), Field(), deadline.task)
        unconfirmed_deadline(result, planned, quoted, issue)
        return

    # Для цитаты важен именно названный источник. Для факта учитываем
    # все согласующиеся исходные документы.
    cited = unique(
        (v.day, refs) for v, refs, role in group if not bases or role in bases
    )
    quote_issue = ""
    if mixed_tasks(group, quoted_candidates):
        quote_issue = (
            "срок в отчёте относится к другой задаче или только к части общего объёма"
        )
    elif bases - sources:
        names = {"application": "заявки", "specification": "ТЗ", "contract": "договора"}
        missing = ", ".join(names[role] for role in sorted(bases - sources))
        quote_issue = f"не найден срок из {missing}, на который ссылается отчёт"
    elif quoted.issue:
        quote_issue = "в отчёте неоднозначно указан исходный срок для этого события"
    denied = list(dict.fromkeys(denied_milestones(report, deadline)))
    previous = ()
    if (
        not actual_candidates
        and deadline.action == "execution"
        and (deadline.task or deadline.target in (None, "work", "task"))
        and not changed
        and not denied
    ):
        previous = task_completion_refs(
            result, planned, deadline.task, [*quotes, *facts, *summaries]
        )
    operation = Field()
    if (
        single
        and deadline.action == "execution"
        and deadline.target in (None, "work")
        and not (deadline.task or deadline.object_id or changed or denied or partial)
        and not completed.issue
        and not any(v.task for v, _ in actual_candidates)
        and len(sources) == 1
    ):
        operation = operation_date(result.documents[group[0][2]], report, due, previous)
        if operation:
            completed = operation
    keep_completion = bool(previous) and not operation.refs
    review_refs = []
    reason = ""
    if changed:
        review_refs = [*changed, *completed.refs]
        reason = (
            "в отчёте указано изменение срока, нужно подтвердить основание и новую дату"
        )
    elif denied:
        review_refs = [*denied, *completed.refs]
        reason = "в отчёте отрицается исполнение именно того действия, для которого указан срок"
    elif partial and (
        not isinstance(final := completed.value, WorkDate)
        or any(v.day.key(final) >= final.key(v.day) for v, _ in partial)
    ):
        review_refs = [ref for _, refs in actual_candidates for ref in refs]
        reason = "дата частичного выполнения не подтверждает завершение работ"
    elif mixed_tasks(group, actual_candidates) or (
        whole and actual_candidates and not has_summary
    ):
        review_refs = list(completed.refs)
        reason = "дата отдельной операции не подтверждает завершение всего объёма работ"
    elif completed.issue:
        review_refs = list(completed.refs)
        reason = "в отчёте неоднозначно указана фактическая дата для этого события"
    elif (
        isinstance(completed.value, WorkDate)
        and (due.year is None or completed.value.year is None)
        and due.month != completed.value.month
    ):
        review_refs = list(completed.refs)
        reason = "даты относятся к разным месяцам, а год указан не для обеих дат"
    elif operation.issue and not late_operation(completed.value, due):
        review_refs = refs_for(completed, operation)
        reason = operation.issue
    elif operation.refs and not completed:
        review_refs = list(operation.refs)
        reason = "по датам отдельных операций нельзя подтвердить завершение всего объёма работ"
    elif not completed and not keep_completion and not quote_issue and not quoted:
        review_refs = [ref for _, refs in (facts or quotes) for ref in refs]
        for part in report.fragments:
            text = normalize(part.text)
            if deadline.task and (entries := task_starts(text)):
                if all(task != deadline.task for _, task in entries):
                    continue
                if summaries and not (facts or quotes):
                    review_refs.append(part.id)
            if HANDOVER.search(text) or (
                not (facts or quotes)
                and any(m.lastgroup == deadline.target for m in TARGET.finditer(text))
            ):
                review_refs.append(part.id)
        discard_unscoped_deadlines(result, planned, Field(), Field(), deadline.task)
        return planned.refs, review_refs
    discard_unscoped_deadlines(
        result,
        planned,
        quoted if not reason and not quote_issue else Field(),
        None
        if keep_completion
        else completed
        if not (reason or operation)
        else Field(),
        deadline.task,
        secondary=unique((v.day, refs) for v, refs in (partial or summaries)),
        report=report,
        partial_refs=review_refs if partial and reason else (),
    )
    action = "выполнения" if deadline.action == "execution" else "сдачи"
    if deadline.object_id:
        action += f" ({deadline.object_id})"
    if deadline.task:
        action += f" (задача № {deadline.task.upper()})"
    stated = quoted.value
    source_day = cited.value
    if quote_issue:
        unconfirmed_deadline(result, planned, quoted, quote_issue)
    elif isinstance(stated, WorkDate) and isinstance(source_day, WorkDate):
        agrees = stated.key(source_day) == source_day.key(stated)
        if not reason or not agrees:
            compare(
                result,
                "task_deadline",
                cited,
                quoted,
                f"Срок {action} по исходному документу - {source_day.show()}, "
                f"заявленный срок в отчёте - {stated.show()}.",
                matches=agrees,
                task=deadline.task,
            )
    if reason:
        unconfirmed_deadline(
            result,
            planned,
            Field(refs=tuple(dict.fromkeys(review_refs))),
            reason,
        )
    elif completed and isinstance(completed.value, WorkDate):
        actual = "выполнено" if deadline.action == "execution" else "сдано"
        if operation:
            actual = "выполнена обязательная операция"
        compare(
            result,
            "task_deadline",
            planned,
            completed,
            f"Срок {action} по исходному документу - {due.show()}, "
            f"фактически {actual} - {completed.value.show()}.",
            matches=completed.value.key(due) <= due.key(completed.value),
            actual=True,
            task=deadline.task,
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
    if (
        expected
        and stated
        and isinstance(expected.value, str)
        and isinstance(stated.value, str)
    ):
        compare(
            result,
            "task_number",
            expected,
            stated,
            f"В исходном документе номер задания № {expected.value.upper()}, "
            f"в отчёте — № {stated.value.upper()}.",
            matches=expected.value == stated.value,
        )
    check_deadline(
        result, originals, report, ambiguous_tasks=bool(expected.issue or stated.issue)
    )
