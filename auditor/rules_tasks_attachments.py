"""Языковые признаки требований к материалам и их названий."""

import re
from dataclasses import dataclass

# Only grammatical heads are classified. The name and its modifiers come
# from the documents and are matched independently.
HEAD = re.compile(
    r"^(?:(?P<export>выгрузк|экспорт|выписк)|"
    r"(?P<visual>схем|график|диаграмм|карт(?=[ауыей]\b|ами\b|ах\b|ам\b)|чертеж|эскиз|рисун)|"
    r"(?P<document>протокол|реестр|отчет|документ|сертификат|инструкци|паспорт|"
    r"записк|журнал|таблиц|ведомост|опись|перечень|список|презентаци|"
    r"файл|лист|план|снимок|справк|заключени|макет|формуляр|распечатк|"
    r"приложени|акт|счет|упд|платежн|фото))[а-я]*\b"
)
PRIMARY = re.compile(r"^(?:акт\w*|счет\w*|упд|платежн\w* поручени\w*|фото\w*)\b")
CONTAINER = re.compile(
    r"\b(?:в(?: состав| содержание)?|к)\s+(?:(?:[а-я]+(?:ую|ой|ый|ому|ом|ей))\s+){0,3}"
    r"(?:отчет\w*|записк\w*|сводк\w*|приложени\w*|доклад\w*|отчетност\w*|памятк\w*)"
    r"(?:\s*[:,])?\s*"
)
CONTAINER_SUBJECT = re.compile(
    r"\b(?:отчет|записка|сводка|приложение|доклад|отчетность)\b"
)
COMMAND = re.compile(
    r"\b(?:(?P<attach>приложить|прикрепить|вложить)|"
    r"(?P<include>включить|поместить|добавить|привести|представить|предоставить|"
    r"отразить|долж[а-я]* содержать|требуется))\s*[:=]?\s*(?=\S|$)"
)
OPTIONAL = re.compile(
    r"\b(?:не (?:требу\w*|нуж\w*|обязател\w*|надо|следует)|необязател\w*|"
    r"при необходимости|по желанию|по возможности|факультативн\w*)\b"
)
FUTURE_DELIVERY = re.compile(
    r"\b(?:(?:при|вы|ото|до)шл(?:ю|ем|ет|ют)|"
    r"(?:отправ|направ|предостав|представ|достав|прикреп)(?:лю|им|ит|ят)|"
    r"прилож(?:у|им|ит|ат)|переда(?:м|ст|дим|дут)|"
    r"(?:при|вы|ото)слать|направить|отправить|предоставить|передать)\b"
)
TITLE_END = re.compile(
    r"\s+(?:(?:в|к) (?:[а-я]+ )?(?:отчет\w*|записк\w*|сводк\w*|приложени\w*|доклад\w*)|"
    r"в (?:целях|составе)|"
    r"согласно|до [0-9]|не позднее|"
    r"приложен[аоы]?|представлен\w*|приведен\w*|"
    r"показан\w*|включен\w*|отсутству\w*|не (?:прилож\w*|включ\w*|представ\w*)|"
    r"(?:условные )?обозначения(?=\s*[:=-])|легенда(?=\s*[:=-])|экспликация(?=\s*[:=-]))\b"
)
TITLE_MODIFIER = re.compile(r"^(?:(?:[а-я]+(?:ый|ой|ая|ую|ое|ий|яя|юю))\s+){0,2}")
TITLE_PREFIX = re.compile(
    r"^(?:см\.\s+)?(?:(?:рисунок|рис\.?|приложение|вложение|раздел)\s*"
    r"(?:(?:№\s*)?[0-9]+(?:[.-][0-9]+)?|[а-я])\s*[.:-]\s*)?"
)
ABSTRACT_SCHEME = re.compile(
    r"^(?:оплат|платеж|финансирован|тарификац|налогообложен|скид|мошенн|мотивац|расчет)"
)
INFLECTION = re.compile(
    r"(?:ами|ями|ыми|ими|ого|его|ому|ему|ах|ях|ов|ев|ей|ом|ям|ам|"
    r"ая|яя|ые|ие|ия|ый|ий|ое|ее|ую|юю|а|я|ы|и|у|ю|е|о)$"
)
IDENTIFIER = re.compile(
    r"(?:№\s*|\b(?:номер|id)\s*[:=]?\s*)"
    r"(?P<marked>[а-яa-z0-9]+(?:[-./][а-яa-z0-9]+)*)"
    r"|(?<![\w-])(?P<mixed>(?=[а-яa-z0-9./-]*[а-яa-z])"
    r"(?=[а-яa-z0-9./-]*[0-9])[а-яa-z0-9]+(?:[-./][а-яa-z0-9]+)*)"
)


@dataclass(frozen=True)
class Attachment:
    title: str
    kind: str
    head: str
    topic: frozenset[str]
    identifiers: frozenset[str]

    def relates_to(self, other):
        return (
            self.head == other.head
            and (self.topic <= other.topic or other.topic <= self.topic)
            and (
                not self.identifiers
                or not other.identifiers
                or self.identifiers == other.identifiers
            )
        )

    def is_confirmed_by(self, other):
        return (
            self.head == other.head
            and self.topic <= other.topic
            and (not self.identifiers or self.identifiers == other.identifiers)
        )


def title_from(text, *, allow_quoted=False):
    text = text.strip(" .,:;")
    if allow_quoted and (quoted := re.match(r'[«"]([^»"]+)[»"]', text)):
        text = quoted[1]
        allow_named = True
    else:
        allow_named = False
    modifiers = ""
    if not (match := HEAD.match(text)) and (modifier := TITLE_MODIFIER.match(text)):
        modifiers = modifier[0]
        text = text[modifier.end() :]
        match = HEAD.match(text)
    if not match and not allow_named:
        return None
    if PRIMARY.match(text):
        return None
    raw_title = re.split(
        r"[,;!?]|\.(?=\s|$)|\s+(?:и|или)\s+(?=" + HEAD.pattern.removeprefix("^") + ")",
        text,
        maxsplit=1,
    )[0]
    text = TITLE_END.split(raw_title, maxsplit=1)[0].strip(' «»"')
    if not text:
        return None
    identifiers = frozenset(
        item["marked"] or item["mixed"] for item in IDENTIFIER.finditer(text)
    )
    if not match:
        return Attachment(text, "document", text, frozenset(), identifiers)
    qualifiers = re.findall(
        r"[а-яa-z0-9][а-яa-z0-9-]*", modifiers + IDENTIFIER.sub("", text[match.end() :])
    )
    if (
        match[0].startswith("схем")
        and qualifiers
        and ABSTRACT_SCHEME.match(qualifiers[0])
    ):
        return None
    topics = {
        INFLECTION.sub("", word) or word
        for word in qualifiers
        if word not in {"из", "на", "для", "по", "при", "за", "в", "к", "с", "о", "об"}
    }
    kind = match.lastgroup or "document"
    head = "export" if kind == "export" else match[kind]
    return Attachment(modifiers + text, kind, head, frozenset(topics), identifiers)


def attachment_requirements(clause):
    """Recognize direct append requests or an explicit place in a report."""
    if OPTIONAL.search(clause):
        return []
    found = []
    for command in COMMAND.finditer(clause):
        before, after = clause[: command.start()].strip(), clause[command.end() :]
        container = CONTAINER.match(after)
        after = after[container.end() :] if container else after
        if not (
            command["attach"]
            or container
            or CONTAINER.search(before)
            or command[0].startswith("долж")
            and CONTAINER_SUBJECT.search(before)
        ):
            continue
        direct = title_from(after, allow_quoted=True)
        if direct:
            found.append(direct)
            remainder = after
            for separator in re.finditer(r"[,;]|\b(?:и|или)\b", remainder):
                if more := title_from(remainder[separator.end() :], allow_quoted=True):
                    found.append(more)
        elif reverse := title_from(
            CONTAINER.split(before, maxsplit=1)[0], allow_quoted=True
        ):
            found.append(reverse)
    return list(dict.fromkeys(found))


def attachment_mention(line):
    """Find a title, including one embedded in an explicit assertion."""
    line = TITLE_PREFIX.sub("", line, count=1)
    if title := title_from(line, allow_quoted=True):
        return title
    for match in FUTURE_DELIVERY.finditer(line):
        if title := title_from(line[match.end() :], allow_quoted=True):
            return title
    for match in re.finditer(
        r"\b(?:приложен\w*|приведен\w*|показан\w*|"
        r"предоставлен\w*|направлен\w*|отправлен\w*|передан[аоы]?|"
        r"представлен\w*|включен\w*|отсутству\w*|нет)\s+",
        line,
    ):
        if title := title_from(line[match.end() :], allow_quoted=True):
            return title
    return None
