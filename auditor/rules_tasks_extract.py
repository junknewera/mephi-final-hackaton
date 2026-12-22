"""Извлечение позиций работ из строк и фрагментов документов."""

import re
from dataclasses import dataclass, field, replace
from datetime import date
from itertools import groupby

from auditor.documents import Document, Fragment, parse_number
from auditor.rules_core import DASHES, Field, clean, normalize
from auditor.rules_fields import (
    CONTRACT_MARKER,
    CONTRACT_PREFIX,
    DATE,
    MONTHS,
    Reference,
    join_issue_date,
    original_offset,
    parse_date,
)
from auditor.rules_tasks_attachments import (
    FUTURE_DELIVERY,
    attachment_requirements,
)

WORK_DASHES = str.maketrans("\u2010\u2012", "--")
NUMBER = r"[a-zа-я0-9]+(?:[-_./][a-zа-я0-9]+)*"
# A bare quantity is not an identifier. Keep every component of a marked
# number or a code with letters or underscores, including leading zeroes.
WORK_CODE = re.compile(
    r"(?:(?:№|#)\s*|(?:\b(?:номер|id|код(?:ом)?)\b\s*[:=]?\s*"
    r"|(?<![\w-])(?=[а-яa-z0-9_./-]*[а-яa-z_]))(?=[а-яa-z0-9_./-]*[0-9]))"
    rf"(?P<value>{NUMBER})(?!\w)"
)
TASK_HEAD = re.compile(
    rf"^(?:(?:задач[аи]|задани[ея]|работа|этап|(?:работы )?по задач[еи]|по заданию)"
    rf"\s*(?:(?:№|#|n\.?|no\.?)\s*"
    rf"(?P<number>{NUMBER})(?!\w)\s*[-:,.]?\s*(?P<description>.*)"
    r"|:\s*(?P<unnumbered>.*))"
    rf"|(?:номер задачи\s*[:=]?\s*|№\s*)(?P<bare>{NUMBER})(?!\w)"
    r"\s*[-:,.]?\s*(?P<bare_description>.*)"
    r"|позиция\s+(?P<position>[0-9]+)\s*[-:,.]\s*(?P<position_description>.*))$",
    re.IGNORECASE,
)
APPLICATION_REF = re.compile(
    rf"\b(?:(?:номер|№)\s+заявки\s*[:=]?\s*|"
    rf"(?:заявк[аеиуя]|заявлению)\s*(?:№|#|n\.?|no\.?|:)\s*)({NUMBER})"
)
APPLICATION_TITLE = re.compile(
    rf"^заявка\s+[^№#;.!?]+?\s*(?:№|#)\s*({NUMBER})(?=\s+от\b|[.]?$)"
)
TASK_REF = re.compile(rf"\b(?:по )?(?:задач[еиу]|заданию)\s*(?:№|#)\s*({NUMBER})")
CONTRACT_REF = re.compile(
    rf"(?:{CONTRACT_MARKER.pattern}|\b{CONTRACT_PREFIX}\s*#\s*)({NUMBER})(?!\w)"
)
DOCUMENT_REFS = (
    ("contract", CONTRACT_REF),
    ("application", APPLICATION_REF),
    ("task", TASK_REF),
)
REFERENCE_CONTEXT = re.compile(
    r"\b(?:по|к)\s+(?:"
    + "|".join(pattern.pattern for _, pattern in DOCUMENT_REFS)
    + ")"
)
CATEGORY = re.compile(
    r"\b(?:категори[яиюе]|кат\.)(?: (?:работы|работ|задачи|сложности))?"
    r"(?:\s*[:=-]\s*[«\"']?(?P<label>[a-zа-я0-9]+(?:[- ][a-zа-я0-9]+){0,3})(?![\w-])"
    r"|\s+[«\"']?(?P<code>[a-zа-я0-9](?:-?[0-9]{1,3})?|[0-9]{1,4})(?![\w-]))"
)
HOUR_UNIT = r"(?:чел(?:овеко)?[. -]*ч(?:ас(?:а|ов)?)?|ч(?:ас(?:а|ов)?)?|h)"
HOUR_LABEL = (
    r"(?:трудозатрат[ыа]|(?:плановая |фактическая )?трудоемкость|"
    r"(?:затрачено|отработано)(?: часов)?|часы|количество часов)"
)
HOUR_VALUE = r"[0-9]+(?:[,.][0-9]+)?"
HOURS = re.compile(rf"(?:^|[ ,:;(])({HOUR_VALUE})\s*{HOUR_UNIT}(?!\w|\s*[/×])")
LABELED_HOURS = re.compile(
    rf"^{HOUR_LABEL}\s*[:=]\s*({HOUR_VALUE})(?:\s*{HOUR_UNIT})?[ .]*$"
)
DAY = rf"[0-9]{{1,2}} (?:{'|'.join(MONTHS)})"
TASK_DATE = re.compile(rf"(?:{DATE}(?: года)?|{DAY})(?![\w/-])")
DUE = re.compile(r"\b(?:(?:крайний )?срок(?: [а-я]+){0,4}\s*[:=-]?|не позднее|к|до)\s*")
DONE = re.compile(
    r"\b(?:фактическая дата|дата(?: (?:выполнения|завершения))?|"
    r"выполнен[аоы]?|завершен[аоы]?|передан[аоы]?|сдан[аоы]?)\s*[:=-]?\s*"
)
COMPLETED = re.compile(
    r"\b(?:выполнен[аоы]?|завершен[аоы]?|проведен[аоы]?|произведен[аоы]?|"
    r"сделан[аоы]?|был[аио]?)\b"
)
PLAN_INTRO = re.compile(
    r"^(?:необходимо |требуется |следует )?"
    r"(?:завершить|выполнить|провести|осуществить|обеспечить)\s+"
)
DENIED = re.compile(
    r"\b(?:не\s+(?:(?:был[аио]?|будет|будут)\s+)?"
    r"(?:начат[аоы]?|начинал[аио]?(?:сь|ся)?|приступал[аио]?|приступил[аио]?|"
    r"выполн\w*|провод\w*|провед\w*|заверш\w*|смонтир\w*|"
    r"демонтир\w*|установ\w*|настро\w*|провер\w*|протестир\w*|"
    r"запущ\w*|ремонтир\w*|реализ\w*|производ\w*|произвед\w*|включ\w*|отправ\w*|"
    r"осуществ\w*|дела\w*|сдела\w*)|не подлеж\w*|не требу\w*|"
    r"(?:отменен|отложен|приостановлен)[аоы]?|"
    r"(?:отказ|отсутствие) от)\b"
)
CONDITIONAL = re.compile(
    r"\b(?:возможно|вероятно|может|планируется|предполагается|при условии|в случае|если|либо|или)\b"
)
PENDING = re.compile(
    r"\b(?:долж(?:ен|на|но|ны) быть|буд(?:у|ем|ет|ут)|предстоит|планиру(?:ю|ем|ет|ют)(?:ся)?|"
    r"(?:запланирован|намечен)[аоы]?|"
    r"(?:выполня|заверша|продолжа)(?:ется|ются)|готов(?:ится|ятся)|"
    r"выполн(?:ю|им|ит|ят)|заверш(?:у|им|ит|ат)|провед(?:у|ем|ет|ут))\b"
)
IN_PROGRESS = re.compile(r"\b(?:начат[аоы]?|в процессе|в работе)\b")
PARTIAL = re.compile(
    r"\b(?:частично|отчасти|наполовину|не (?:все|весь|вся|полностью|целиком|до конца|в полн(?:ом объеме|ой мере))|"
    r"не (?:выполнен|завершен|сделан|готов)[аоы]? (?:полностью|до конца|в полном объеме)|"
    r"в неполном объеме|(?:лишь|только) часть|"
    r"(?:выполнена|завершена|сделана|готова) часть)\b"
)
FRACTION = (
    r"(?:[0-9]{1,2}(?:[.,][0-9]+)?\s*(?:%|процент(?:а|ов)?\b)|"
    r"(?:половину|треть|четверть)\b)"
)
PROGRESS = re.compile(
    r"(?:^|\b(?:(?:готовность|(?:процент|степень) выполнения)(?: составляет)?|"
    r"(?:выполнен|завершен|сделан|проведен|реализован|готов)[аоы]?|только|лишь)\b\s*[:=-]?\s*)"
    rf"(?:на )?{FRACTION}"
)
ACTION_PROGRESS = re.compile(
    rf"\b(?P<verb>[а-я]{{3,}}[аея]н[аоы]?)\s+(?:{TASK_DATE.pattern}\s+)?на\s+{FRACTION}"
)
STATUS_LABEL = re.compile(r"^(?:статус(?: выполнения)?|состояние)\s*[:=-]\s*")
EDIT_ACTION = r"(?:редактир(?:овани\w*|овать)|измен(?:ять|ить|ени\w*))"
PERMIT = r"разреш(?:ен[аоы]?|ил[аио]?)"
GRANT_RESULT = re.compile(
    rf"\b(?:{PERMIT}|(?:выдан|дан|предоставлен|открыт|назначен|присвоен|наделен)[аоы]?"
    r"|(?:выда|да|предостави|откры|назначи|присвои|получи|надели)л[аио]?)\b"
)
# Separate the name from predicates, including negated and planned ones.
# Accepting a name boundary does not establish that a right was granted.
PROHIBIT = r"(?:запрещен[аоы]?|запрещается|запретить)"
RIGHT = r"прав(?:о|а|ом|ами|ам|ах)?"
GRANT_EVENT = re.compile(
    rf"^(?:выдача|назначение|предоставление|присвоение) (?:{RIGHT}|доступа)\b"
)
EVENT_RESULT = re.compile(r"\b(?:выполнен|завершен|произведен|осуществлен)[аоы]?\b")


def permission_ending(title, ending):
    """A detached predicate belongs to an unfinished permission phrase."""
    title = normalize(title)
    if (
        title.endswith((".", "!", "?", ";", ":"))
        or GRANT_RESULT.search(title)
        or EVENT_RESULT.search(title)
    ):
        return False
    head = title.split(" ", 1)[0]
    if not GRANT_EVENT.match(title) and head not in {"права", "право", "доступ"}:
        return False
    verb = re.sub(r"^(?:не )?(?:был[оаи]? )?", "", normalize(ending).rstrip(".!"))
    if not (
        DENIED.fullmatch(verb)
        or GRANT_RESULT.fullmatch(verb)
        or EVENT_RESULT.fullmatch(verb)
    ):
        return False
    suffix = (
        "ы"
        if head == "права"
        else "а"
        if head.endswith("а")
        else ""
        if head == "доступ"
        else "о"
    )
    return (verb[-1] if verb.endswith(("а", "о", "ы")) else "") == suffix


ACCESS_GROUP = re.compile(
    r"\b(?:эт(?:ой|а|у) групп[аеуы]|групп[аеуы] "
    r'(?P<name>(?:[\w-]+ )?[«"][^»"]+[»"]|[\w-]+(?: (?:[№#] ?)?[\w-]+)*?'
    rf"(?= (?:{GRANT_RESULT.pattern}|{PROHIBIT}|{EDIT_ACTION}|доступ\w*|{RIGHT}"
    rf"|[а-я]+ть|не|был[аио]?|только|без|с|(?:в|на) (?!{GRANT_RESULT.pattern})\w+)\b|[.!?]?$)|[\w-]+))"
)
READ_ONLY = re.compile(
    rf"\bтолько (?:(?:для|на) )?чтени\w*\b|\b{EDIT_ACTION}\b[^.!?]* {PROHIBIT}\b"
    rf"|\b(?:{PROHIBIT} (?:{ACCESS_GROUP.pattern} )?(?:{RIGHT} )?|без {RIGHT} )(?:на )?{EDIT_ACTION}\b"
)
REASON = re.compile(r"\s+(?:из-за|по причине|в связи с|поскольку|так как|потому что)\b")
STATUS_WORDS = frozenset(
    [
        "работа",
        "работы",
        "задача",
        "задание",
        "еще",
        "пока",
        "только",
        "лишь",
        "но",
        "однако",
        "позднее",
        "позже",
        "завтра",
    ]
)


def completion_issue(text):
    """Classify a normalized report clause. No marker alone proves completion."""
    # A target level or a change in a property is not a completion fraction.
    if (
        CONDITIONAL.search(text)
        or PARTIAL.search(text)
        or PROGRESS.search(text)
        or any(
            ACTION_PATTERN.fullmatch(match["verb"])
            or COMPLETED.fullmatch(match["verb"])
            for match in ACTION_PROGRESS.finditer(text)
        )
    ):
        return "manual"
    if DENIED.search(text):
        return "conflict"
    if (
        PENDING.search(text)
        or IN_PROGRESS.search(text)
        and not COMPLETED.search(text)
        or FUTURE_DELIVERY.search(text)
    ):
        return "manual"
    return None


def without_status(text):
    for pattern in (PARTIAL, PROGRESS, IN_PROGRESS, PENDING, CONDITIONAL):
        text = pattern.sub(" ", text)
    return text


def standalone_status(text):
    """A status can follow the title, but a new subject starts a different claim."""
    text = STATUS_LABEL.sub("", text)
    head = REASON.split(text, maxsplit=1)[0].rstrip(",")
    if PARTIAL.search(head):
        head = re.sub(r"\([^()]*\)\s*[.!?]?$", "", head)
    rest = without_status(DENIED.sub(" ", TASK_DATE.sub(" ", head)))
    return all(
        word in STATUS_WORDS for word in re.findall(r"\w+", COMPLETED.sub(" ", rest))
    )


def action_scope(text):
    """After a completed predicate, 'в процессе ...' describes its context."""
    head, _, context = text.partition(" в процессе ")
    if context and COMPLETED.search(head) and ACTION_PATTERN.search(head):
        return head
    return text


SECTION = re.compile(
    r"^(?:описание|перечень|состав|список|объем|виды) (?:работ|задач)"
    r"|^(?:выполненные|планируемые|предусмотренные) (?:работы|задачи)"
    r"|^(?:результаты (?:работ|выполнения работ)|ход выполнения работ)$"
)
HEADING = re.compile(rf"^(?:(?:{SECTION.pattern})|работы|задачи|результаты)\s*[:.]?$")
DETAIL = re.compile(
    r"^(?:описание(?: работ[ы]?)?|перечень работ|работы|вид работ|"
    r"выполненные работы|фактически выполнено|(?:планируемый )?результат(?: работ[ы]?)?)\s*:\s*"
)
NOT_WORK = re.compile(
    r"^(?:заявк[аиуе]|по заявке|основание|договор|исполнитель|заказчик|"
    r"итог(?:о|овый отчет)?|отчет|дата (?:фото|съемки)|фото|сумма|ставка|цена|"
    r"срок|период|категория|приложени[ея]|вложени[ея]|приложить|"
    r"требуется приложить|необходимо приложить|комментарий|примечание|"
    r"планируемый результат|акт|счет|упд|платежное поручение|лист|страница)\b"
)
STOP_SCOPE = re.compile(
    r"^(?:приложени[ея]|заключение|реквизиты|документы к сдаче|"
    r"подписи|примечания|итого)\b"
)
ROW_INDEX = re.compile(r"^(?:[0-9]+[.)]|[-•])\s+")
SENTENCE_END = r"(?<!\bг)(?<!\bим)(?:(?<!\b(?-i:[А-ЯЁA-Z]))\.|[!?])\s+(?=[а-яёa-z0-9«])"
SENTENCE = re.compile(rf"{SENTENCE_END}|;\s*|, (?:но|а) (?=\w)", re.IGNORECASE)
INITIAL_NAME = re.compile(r"\b(?:[а-яa-z]\.\s*){2}[а-яa-z-]+\b")


def named_people(text):
    return frozenset(match[0].replace(" ", "") for match in INITIAL_NAME.finditer(text))


TABLE_SEPARATOR = re.compile(r"\s*\|\s*|\t| {2,}")
# Match before whitespace normalization to keep OCR column breaks as boundaries.
PRINTED_DATE = TASK_DATE.pattern.replace(" ", r"\s+")
ISSUE_DATE = re.compile(
    rf"от\s+({PRINTED_DATE})(?:\s*[.;,:-]\s*|{TABLE_SEPARATOR.pattern}|\s*$)",
    re.IGNORECASE,
)
DATED_NUMBER = re.compile(rf"^№\s*{NUMBER}\s+{ISSUE_DATE.pattern}", re.IGNORECASE)
CATEGORY_MAP = str.maketrans("abcehkmoptxy", "авсенкмортху")

OPPOSITE = ({"mount", "unmount"}, {"create", "remove"}, {"launch", "remove"})
RELATED_ACTIONS = (
    {"create", "develop", "manufacture", "prepare"},
    {"place", "replace", "update"},
)
ACTION_MODIFIER = re.compile(r"[а-я]+(?:ый|ий|ой|ая|яя|ое|ее|ые|ие|ых|их|ого|его)")
FILE_NOUN = r"файл"
ACTIONS = {
    "mount": r"закреп\w*|монтаж\w*|монтир\w*|смонтир\w*|установ(?:к\w*|ить|лен\w*|или)",
    "unmount": r"демонтаж\w*|демонтир\w*|сняти\w*|снять|снят[аоы]?",
    "test": r"свер\w*|проверк\w*|провер(?:ить|ен\w*|или|ял\w*)|"
    r"тестирован\w*|тестир\w*|протестир\w*|испытан\w*|испытать",
    "configure": r"задать|настрой\w*|настро(?:ить|ен\w*|или)|конфигурирован\w*",
    "monitor": r"мониторинг\w*|наблюдени\w*|наблюдать|отслеж\w*",
    "launch": r"запуск\w*|запущ\w*|запуст\w*",
    "repair": r"ремонт\w*|отремонтир\w*|почин\w*|восстановл\w*|восстановить",
    "assemble": r"сборк\w*|собрать|собра(?:н\w*|ли)",
    "paint": r"покраск\w*|покрас\w*|окраск\w*|окраш\w*",
    "replace": r"замен\w*",
    "remove": r"удал(?:ени\w*|ить|ен\w*)",
    "create": r"созда(?:ни\w*|ть|н\w*)",
    "prepare": r"подготов\w*",
    "develop": r"разработ\w*",
    "manufacture": r"изготов\w*",
    "clean": r"очист\w*|уборк\w*",
    "measure": r"измер\w*|замер\w*",
    "inspect": r"осмотр\w*|обследован\w*|обследов\w*",
    "calibrate": r"калибров\w*|откалибр\w*",
    "update": r"обнов\w*|актуализ\w*",
    "connect": r"подключ\w*|подсоедин\w*",
    "analyze": r"анализ\w*|проанализир\w*",
    "deliver": r"достав\w*",
    "transfer": r"переда(?:ть|н\w*|ч\w*|ли)|сда(?:ть|н\w*|ч\w*)",
    "mail": r"рассыл\w*|отправ\w*",
    "enable": r"включ\w*|активир\w*",
    "print": r"напечата\w*|печать|распечата\w*|отпечат\w*",
    "scan": r"скан\w*|отсканир\w*|оцифр\w*",
    "photo": r"съ[её]мк\w*|сфотографир\w*",
    "color": r"цветокоррекц\w*",
    "export": r"выгруз\w*|экспорт\w*",
    "import": r"импорт\w*|загруз\w*",
    "inventory": r"опись|описи|инвентаризаци\w*",
    "register": r"зарегистрир\w*|регистраци\w*",
    "mark": r"размет\w*",
    "document": r"описан\w*|задокументир\w*",
    "organize": r"организаци\w*|организов\w*",
    "decorate": r"оформлен\w*|оформить|оформили",
    "place": r"размещ\w*|размест\w*",
}
ACTION_PATTERN = re.compile(
    "|".join(rf"(?P<{key}>\b(?:{pattern})\b)" for key, pattern in ACTIONS.items())
)
KNOWN_PASSIVE = re.compile(r"[а-я]{3,}[аея]н[аоы]?$")
KNOWN_PAST = re.compile(r"[а-я]{2,}[аеияы]л[аио]?$")
# Distinguish participles ending in -нят from future plural verbs in -ят.
SHORT_PASSIVE = re.compile(r"[а-я]*[бвгджзклмнпрстфхцчшщ]нят[аоы]?$")


def result_predicate(text, *, nominal=True):
    """Only a report of performance can turn similarity into a scope check."""
    return any(
        KNOWN_PAST.fullmatch(match[0])
        or KNOWN_PASSIVE.fullmatch(match[0])
        or SHORT_PASSIVE.fullmatch(match[0])
        for pattern in ((ACTION_PATTERN, COMPLETED) if nominal else (ACTION_PATTERN,))
        for match in pattern.finditer(text)
    )


STOP_WORDS = frozenset(
    {
        "а",
        "без",
        "будет",
        "будут",
        "в",
        "во",
        "весь",
        "все",
        "для",
        "до",
        "за",
        "из",
        "и",
        "или",
        "к",
        "ко",
        "на",
        "не",
        "о",
        "об",
        "от",
        "по",
        "при",
        "с",
        "со",
        "необходимо",
        "требуется",
        "работа",
        "работы",
        "работ",
        "задача",
        "задачи",
        "задание",
        "задания",
        "успешно",
        "полностью",
        "фактически",
        "ранее",
        "уже",
    }
)
CASE_END = re.compile(
    r"(?:иями|ами|ями|ыми|ими|ого|его|ому|ему|иях|ах|ях|ов|ев|ей|ую|юю|ом|ям|ам|"
    r"ая|яя|ые|ие|ия|ию|ый|ий|ой|ое|ее|ою|ею|а|я|ы|и|у|ю|е|о|ь)$"
)
FLEETING_VOWEL = re.compile(r"(?<=[бвгджзклмнпрстфхцчшщ])е(?=к$)")
# Cardinal forms whose endings also match the infinitive patterns below.
CARDINAL = r"(?:двести|(?:пят|шест|девят|[а-я]*десят|[а-я]+дцат)[ьи])"
COUNT = re.compile(
    r"(?<![\w./,:-])(?P<value>[0-9]+)\s+(?:[а-я]+(?:ых|их|ые|ие)\s+)*(?P<head>[а-я]+)\b"
)
VERB_FORM = re.compile(rf"(?!{CARDINAL}\b)" r"[а-я]{3,}(?:[аеия]ть|лен[аоы]?)$")


def object_stem(word):
    if len(word) <= 4:
        return word
    # In some genitives a vowel appears inside a suffix (рамок, дверец,
    # чашек); handle the productive -ек pattern without listing nouns.
    if word.endswith("оек"):
        return word[:-2] + "йк"
    if word.endswith("ек"):
        return FLEETING_VOWEL.sub("", word)
    return CASE_END.sub("", word)


TABLE_HEADERS = {
    "number": r"(?:№|номер|id|код|идентификатор|шифр)\s+(?:задачи|задания|работы|этапа)|"
    r"(?:задача|задание)\s*(?:№|id)|id",
    "object": r"(?:наименование )?объект(?: работ[ы]?| обслуживания)?",
    "equipment": r"оборудование|изделие",
    "object_code": r"(?:код|идентификатор|шифр)(?: [а-я]+)?|"
    r"(?:id|номер|№)\s*(?:объекта|оборудования|изделия)|(?:инвентарный|серийный) (?:номер|№)",
    "location": r"место(?: выполнения)? работ[ы]?|место|адрес(?: объекта)?|участок|площадка",
    "description": r"(?:выполненная |запланированная )?работа|работы|"
    r"(?:наименование|описание|вид|виды|перечень) (?:работ[ы]?|задач[и]?|услуг)|"
    r"выполненные работы|наименование|описание|задача|задание|операция|услуга",
    "status": r"статус(?: выполнения)?|состояние",
    "category": r"категория(?: (?:работы|задачи|сложности))?",
    "hours": rf"(?:{HOUR_LABEL}|чел[. -]*ч)(?:[, (]+{HOUR_UNIT}\)?)?|"
    rf"(?:количество|кол-во|объем)[, (]+{HOUR_UNIT}\)?",
    "deadline": r"срок(?: выполнения| сдачи| завершения)?",
    "planned": r"плановая дата",
    "completed": r"дата выполнения|дата завершения|фактическая дата|факт",
    "application": r"(?:№|номер) заявки|заявка",
    "position": r"№|№ п\s*/\s*п|п\s*/\s*п|позиция",
    "other": r"цена.*|ставка.*|сумма.*|заявленная сумма.*|стоимость.*|"
    r"количество|ед\..*|единица измерения|примечание|комментарий",
}
HEADERS = re.compile(
    "|".join(
        rf"(?P<{field_name}>{pattern})" for field_name, pattern in TABLE_HEADERS.items()
    )
)
OBJECT_FIELDS = {"object", "object_code", "equipment", "location"}


def normalize_counts(text):
    # The project's deterministic numeral parser imports the action patterns
    # above. Load it after those patterns are defined, without a second lexicon.
    from auditor.qwen_quantities import COUNT as NUMBER_WORD
    from auditor.qwen_quantities import numeric_text

    return numeric_text(text) if NUMBER_WORD.search(text) else text


def word_counts(text):
    text = normalize_counts(text)
    for pattern in (WORK_CODE, TASK_DATE, HOURS):
        text = pattern.sub(" | ", text)
    return frozenset(
        (object_stem(match["head"]), match["value"])
        for match in COUNT.finditer(text)
        if match["head"] not in STOP_WORDS
        and not ACTION_PATTERN.fullmatch(match["head"])
    )


def different_identity(left, right):
    """Only comparable, populated identifiers can distinguish two subjects."""
    if left.codes - right.codes and right.codes - left.codes:
        return True
    earlier = left.context_codes - right.context_codes
    later = right.context_codes - left.context_codes
    if any(key == other for key, _ in earlier for other, _ in later):
        return True
    return any(
        key == other and value != actual
        for key, value in left.qualifiers
        for other, actual in right.qualifiers
    )


def quantity_issue(requested, reported, objects):
    shared = {head for head, _ in requested & reported}
    if any(head in shared for head, _ in reported - requested):
        return "Одному предмету соответствуют разные количества."
    missing = requested - reported
    if not missing:
        return None
    subjects = {head for head, _ in reported}
    if any(
        head not in subjects and (reported or head not in objects)
        for head, _ in missing
    ):
        return "Не установлено, что количество относится к тому же предмету работы."
    return "Не подтверждено указанное в задании количество."


def counted_delivery(text):
    return word_counts(text) if FUTURE_DELIVERY.search(text) else frozenset()


def customer_supply(text):
    """Distinguish the customer as supplier from a dative recipient."""
    if re.search(
        r"\bзаказчик\s+(?:должен\s+|обязан\s+)?(?:переда(?:л|ет)|предостав(?:ил|ляет))\b",
        text,
    ):
        return True
    active = re.search(r"\bзаказчик\s+(?:(?:должен|обязан)\s+)?", text)
    if active and FUTURE_DELIVERY.match(text, active.end()):
        return True
    return bool(
        re.search(r"\bзаказчиком\b", text)
        and re.search(r"\b(?:передан|предоставлен)[аоы]?\b", text)
    )


def document_codes(text):
    return frozenset(
        (role, match[1])
        for role, pattern in DOCUMENT_REFS
        for match in pattern.finditer(text)
    )


def work_codes(text, *, bare=False):
    # Remove occurrences, not values. An object can repeat a document number.
    for _, pattern in DOCUMENT_REFS:
        text = pattern.sub(" ", text)
    return frozenset(
        match["value"]
        for match in WORK_CODE.finditer(text)
        if not bare or match.start() == match.start("value")
    )


@dataclass(frozen=True)
class WorkDate:
    month: int
    day: int
    year: int | None = None

    def key(self, other):
        if self.year is not None and other.year is not None:
            return self.year, self.month, self.day
        return self.month, self.day

    def show(self):
        day_month = f"{self.day:02}.{self.month:02}"
        return f"{day_month}.{self.year}" if self.year is not None else day_month


def stage_date(text):
    """Use only a single local event date, never a document date or a deadline."""
    dates = list(TASK_DATE.finditer(text))
    if len(dates) != 1:
        return None
    (match,) = dates
    prefix = text[: match.start()]
    if re.search(r"\bот\s*$", prefix) or any(
        m.end() == len(prefix) for m in DUE.finditer(prefix)
    ):
        return None
    return work_date(match[0])


def stage_heading(text):
    """A date by itself or with an operation label can head a stage."""
    if not (day := stage_date(text)):
        return None
    label = TASK_DATE.sub("", text).strip(" .:-")
    if not label or (
        ACTION_PATTERN.fullmatch(label)
        and not label.endswith(("ть", "ти", "чь"))
        and not result_predicate(label)
    ):
        return day
    return None


def same_day(first, second):
    return (
        first is not None
        and second is not None
        and first.key(second) == second.key(first)
    )


@dataclass
class Work:
    description: str
    refs: tuple[str, ...]
    style: str
    number: Field = field(default_factory=Field)
    category: Field = field(default_factory=Field)
    hours: Field = field(default_factory=Field)
    deadline: Field = field(default_factory=Field)
    completed: Field = field(default_factory=Field)
    status: str | None = None
    quote: tuple[str, str] | None = None
    status_quote: tuple[str, str] | None = None
    details: list[tuple[str, str]] = field(default_factory=list)
    # Unclassified columns keep both original cells. They are not task IDs or prose.
    attributes: list[tuple[str, str, str, str]] = field(default_factory=list)
    actions: frozenset[str] = frozenset()
    objects: frozenset[str] = frozenset()
    qualifiers: frozenset[tuple[str, str]] = frozenset()
    codes: frozenset[str] = field(init=False)
    context_codes: frozenset[tuple[str, str]] = field(init=False)
    day: WorkDate | None = field(init=False)

    def __post_init__(self):
        self.status = self.status or completion_issue(self.description)
        self.describe()

    @property
    def denied(self):
        return self.status == "conflict"

    def set_status(self, issue, quote, ref):
        self.status = issue
        self.status_quote = (quote, ref)
        self.refs = tuple(dict.fromkeys((*self.refs, ref)))

    def add_clause(self, text, quote, ref):
        if not self.description:
            self.description = text
            self.quote = (quote, ref)
            self.status = self.status or completion_issue(text)
            self.describe()
        else:
            self.details.append((quote, ref))

    def describe(self):
        # description_of strips application and task links from the wording.
        original = (
            normalize(self.quote[0]).translate(WORK_DASHES)
            if self.quote
            else self.description
        )
        self.context_codes = document_codes(original)
        self.day = stage_date(original)
        self.codes = work_codes(self.description).union(
            value
            for key, value in self.qualifiers
            if key == "object_code" or key != "location" and identifier(value)
        )
        content = action_scope(self.description)
        if self.status:
            content = without_status(content)
        content = COMPLETED.sub(" ", content)
        content = WORK_CODE.sub(" ", content)
        content = normalize_counts(content)
        content = re.sub(
            r"\b(?:выполня\w*|проводил\w*|осуществля\w*|произвед\w*)\b", " ", content
        )
        actions = {
            group
            for match in ACTION_PATTERN.finditer(content)
            if (group := match.lastgroup)
        }
        self.actions = frozenset(actions)
        self.objects = frozenset(
            object_stem(word)
            for word in re.findall(r"[\w-]+", ACTION_PATTERN.sub(" ", content))
            if word not in STOP_WORDS
            and not (self.status and word in {"еще", "пока", "только", "лишь"})
            and word != "-"
            and not VERB_FORM.fullmatch(word)
            and not re.fullmatch(r"кажд\w*|обо\w*|соответствующ\w*", word)
        )


@dataclass
class WorkDocument:
    works: list[Work] = field(default_factory=list)
    applications: list[Field] = field(default_factory=list)
    standalone_deadlines: list[tuple[str | None, Field]] = field(default_factory=list)
    prose_rows: list[Fragment] = field(default_factory=list)


def work_date(value):
    value = value.strip().rstrip(".")
    try:
        if re.fullmatch(DAY, value):
            day, month_name = value.split()
            month = MONTHS.index(month_name) + 1
            date(2000, month, int(day))
            return WorkDate(month, int(day))
        parsed = parse_date(re.sub(r" года$", "", value))
        return WorkDate(parsed.month, parsed.day, parsed.year)
    except ValueError:
        return None


def identifier(value):
    value = re.sub(r"^(?:№|#)\s*", "", value)
    if re.fullmatch(NUMBER, value) and re.search(r"[0-9]", value):
        return re.sub(r"\s+", "", value)
    return None


def category(value):
    value = value.strip(" «»\"'.,")
    if len(value) == 1:
        value = value.translate(CATEGORY_MAP)
    if re.fullmatch(r"[a-zа-я0-9][a-zа-я0-9 -]{0,40}", value):
        return value


def hours(value):
    try:
        number = parse_number(value)
        return number if number >= 0 else None
    except ValueError:
        return None


def with_value(value, ref):
    return Field(value, (ref,)) if value is not None else Field()


def read_columns(values):
    columns = [
        match.lastgroup if (match := HEADERS.fullmatch(normalize(value[0]))) else None
        for value in values
    ]
    # A separate task number leaves a generic ID available for the object.
    if columns.count("number") > 1:
        for index, (text, _) in enumerate(values):
            if normalize(text) == "id":
                columns[index] = "object_code"
    return columns


def work_columns(columns, role):
    return (
        columns.count("description") == 1
        and not ("planned" in columns and "deadline" in columns)
        and len(columns) >= 2
        and len([col for col in columns if col not in {None, "other"}])
        == len({col for col in columns if col not in {None, "other"}})
        and (role != "budget" or any(col in {"hours", "number"} for col in columns))
    )


def table_work(values, columns, strict=False, *, headings=()):
    data = {}
    qualifiers = []
    sources = []
    for name, (raw, ref) in zip(columns, values, strict=True):
        if name is None or name == "other" or not raw.strip() or raw.strip() == "-":
            continue
        quote = clean(raw)
        value = normalize(raw).translate(WORK_DASHES)
        if name == "description":
            if NOT_WORK.match(value) or HEADING.fullmatch(value):
                return None, Field()
            data["description"] = value
            data["refs"] = (ref,)
            data["quote"] = (quote, ref)
            continue
        if name == "status":
            data["status"] = (quote, ref)
            continue
        if name in OBJECT_FIELDS:
            qualifiers.append((name, identifier(value) or value))
            sources.append(ref)
            continue
        if name == "number":
            # A labelled cell delimits the whole ID, including any internal space.
            if value in {"-", "нет", "б/н", "н/д"}:
                continue
            code = re.sub(r"^(?:№|#)\s*", "", value)
            parsed = code if re.fullmatch(rf"{NUMBER}(?: {NUMBER})*", code) else None
        elif name in {"application", "position"}:
            parsed = identifier(value)
        elif name == "hours":
            value = re.sub(rf"\s*{HOUR_UNIT}\.?$", "", value)
            parsed = hours(value)
        elif name == "category":
            parsed = category(value)
        else:
            parsed = work_date(value)
        if parsed is None and (strict or name == "position"):
            return None, Field()
        if name == "application" and parsed is not None:
            original = re.sub(r"^(?:№|#)\s*", "", raw.strip())
            data[name] = Reference(parsed, (ref,), originals=((original, None, ref),))
        elif name != "position" and parsed is not None:
            data[name] = Field(parsed, (ref,))
    application = data.pop("application", Field())
    status, status_ref = data.pop("status", ("", ""))
    if "description" not in data:
        return None, application
    data["refs"] = tuple(dict.fromkeys((*data["refs"], *sources)))
    planned = data.pop("planned", None)
    if planned:
        data["deadline"] = planned
    work = Work(style="table", qualifiers=frozenset(qualifiers), **data)
    if headings:
        work.attributes = [
            (clean(title), title_ref, clean(value), ref)
            for kind, (title, title_ref), (value, ref) in zip(
                columns, headings, values, strict=True
            )
            if kind is None and title.strip() and value.strip()
        ]
    stage = work.completed or planned
    if stage and isinstance(stage.value, WorkDate) and not work.day:
        work.day = stage.value
        work.refs = tuple(dict.fromkeys((*work.refs, *stage.refs)))
    if issue := completion_issue(normalize(status)):
        work.set_status(issue, status, status_ref)
    elif (
        not work.status
        and COMPLETED.fullmatch(normalize(status))
        and result_predicate(normalize(status))
    ):
        work.set_status(None, status, status_ref)
    return work, application


def workbook_tasks(document):
    output = WorkDocument()
    for _, rows in groupby(
        document.fragments, lambda row: row.location.rpartition(",")[0]
    ):
        schema = {}
        headings = []
        prose = []
        for row in rows:
            cells = {
                re.sub(r"[0-9]+$", "", cell.id.rsplit(":", 1)[-1]): cell
                for cell in row.cells
            }
            values = [(cell.text, cell.id) for cell in cells.values()]
            columns = read_columns(values)
            if work_columns(columns, document.role):
                schema = dict(zip(cells, columns, strict=True))
                headings = values
                continue
            if columns and "description" in columns:
                schema = {}
            if not schema:
                # Without column headings, keep the same explicit statements as
                # in a paragraph. Never interpret a spreadsheet formula as prose.
                text = row.text
                if row.cells:
                    text = " ".join(
                        cell.text for cell in row.cells if cell.formula is None
                    )
                if text.strip():
                    prose.append(replace(row, text=text, cells=[]))
                continue
            values = []
            for address in schema:
                cell = cells.get(address)
                value = (
                    ""
                    if cell is None
                    else (cell.number or "" if cell.formula else cell.text)
                )
                values.append((value, cell.id if cell else row.id))
            work, application = table_work(
                values, list(schema.values()), headings=headings
            )
            if work is not None:
                output.works.append(work)
            if application:
                output.applications.append(application)
        if prose:
            sheet = read_text_works(replace(document, fragments=prose))
            output.prose_rows.extend(sheet.prose_rows)
            output.works.extend(sheet.works)
            output.applications.extend(sheet.applications)
            output.standalone_deadlines.extend(sheet.standalone_deadlines)
    return output


LINE_BOUNDARY = re.compile(
    r"^(?:задач[аи]|задани[ея]|позиция [0-9]|№\s*[0-9]|"
    r"по задач[еи]|по заданию|заявк[аи]|договор|дата фото|итого|стоимость|общая (?:сумма|стоимость)|"
    r"приложение|период работ)\b"
)
DOCUMENT_META = re.compile(
    r"^(?:итого|общая (?:сумма|стоимость)|итоговая стоимость|стоимость работ|"
    r"сумма по отчету|договор|заявк[аи]|по заявке|"
    r"работы (?:окончены|завершены|выполнены)|результат по заявке)\b"
)
META_ONLY = re.compile(
    rf"^(?:{HOUR_LABEL}|категори[яиюе]|кат\.|(?:крайний )?срок|"
    r"дата (?:выполнения|сдачи|завершения|фото|съемки)|фактическая дата|"
    r"работа выполнена|фото|период|ставка|"
    rf"сумма|(?:{DOCUMENT_META.pattern}))\b"
)
PAST_OR_PLAN = re.compile(
    rf"\b(?!{CARDINAL}\b)"
    r"(?:[а-я]{3,}(?:ить|ать|ять|еть|нуть|лись|лись|или|али|ена|ены|ено|"
    r"ана|ано|аны|лен|лил|ыла|чли|шла)|провести|внести|передать|снять|"
    r"сделать|собрать|дать|просим|поручены)\b"
)


def is_heading(text):
    return not re.search(r"[.!?]$|[0-9]", text) and len(text.split()) <= 12


def statement_after_reference(text):
    """A reference alone can be metadata. A following predicate starts a clause."""
    if reference := REFERENCE_CONTEXT.match(text):
        body = text[reference.end() :].lstrip(" ,:-")
        if any(
            PAST_OR_PLAN.fullmatch(action[0]) or KNOWN_PASSIVE.fullmatch(action[0])
            for action in ACTION_PATTERN.finditer(body)
        ):
            return body
    return text


INLINE_TASKS = re.compile(
    r"(?<=[.!?;])\s+(?=(?:задача|задание|этап)\s*(?:№|#))", re.IGNORECASE
)


def logical_lines(document):
    for part in document.fragments:
        pending = ""
        lines = (
            item
            for line in join_issue_date(part.text).splitlines()
            for item in INLINE_TASKS.split(line)
        )
        for line in lines:
            line = line.strip()
            if not line:
                if pending:
                    yield pending, part.id
                    pending = ""
                continue
            plain = normalize(line)
            separated = TABLE_SEPARATOR.search(line) or TABLE_SEPARATOR.search(pending)
            continuation = (
                pending
                and not separated
                and not stage_heading(normalize(pending))
                and not (
                    DATED_NUMBER.fullmatch(normalize(pending).translate(WORK_DASHES))
                    or DATED_NUMBER.match(plain)
                    and application_numbers(
                        normalize(pending) + " " + plain, document.role
                    )
                )
                and (
                    pending.endswith(("№", "-", "–", "—"))
                    or not LINE_BOUNDARY.match(plain)
                    and not pending.endswith((".", "!", "?"))
                )
            )
            if continuation:
                pending += " " + line
                continue
            if pending:
                yield pending, part.id
            pending = line
        if pending:
            yield pending, part.id


def text_tables(document):
    """DOCX exposes consecutive cell paragraphs; PDF may preserve column gaps."""
    lines = list(logical_lines(document))
    columns = []
    headings = []
    flat = False
    index = 0
    while index < len(lines):
        line, ref = lines[index]
        values = [(value, ref) for value in TABLE_SEPARATOR.split(line)]
        headers = read_columns(values)
        if work_columns(headers, document.role):
            columns, flat = headers, False
            headings = values
            index += 1
            continue
        if len(values) == 1 and headers[0] is not None:
            end = index
            while end < len(lines) and end - index < 12:
                next_header = HEADERS.fullmatch(normalize(lines[end][0]))
                if next_header is None:
                    break
                end += 1
            headers = read_columns(lines[index:end])
            if work_columns(headers, document.role) and any(
                col not in {"description", "other", None} for col in headers
            ):
                columns, flat = headers, True
                headings = lines[index:end]
                index = end
                continue
        if flat:
            values = lines[index : index + len(columns)]
        if columns and len(values) == len(columns):
            work, application = table_work(
                values, columns, strict=True, headings=headings
            )
            if work is not None:
                yield work, "", application
                index += len(columns) if flat else 1
                continue
        columns, flat = [], False
        yield line, ref, Field()
        index += 1


def text_fields(text, ref, role):
    fields = {}
    if match := CATEGORY.search(text):
        fields["category"] = with_value(category(match["label"] or match["code"]), ref)
    if match := LABELED_HOURS.fullmatch(text) or HOURS.search(text):
        fields["hours"] = with_value(hours(match[1]), ref)
    for match in TASK_DATE.finditer(text):
        prefix = text[: match.start()].rstrip()
        # A date immediately after a deadline label is planned even in a report.
        if any(due.end() == len(prefix) + 1 for due in DUE.finditer(prefix + " ")):
            fields["deadline"] = with_value(work_date(match[0]), ref)
        elif role == "report" and (
            any(done.end() == len(prefix) for done in DONE.finditer(prefix))
            or ACTION_PATTERN.search(prefix)
            and not re.search(r"\b(?:дата|фото|съемк\w*|публикаци\w*)\W*$", prefix)
            and not TASK_DATE.search(prefix)
        ):
            fields["completed"] = with_value(work_date(match[0]), ref)
    return {name: value for name, value in fields.items() if value}


def description_of(text):
    text = DETAIL.sub("", text)
    text = PLAN_INTRO.sub("", text)
    text = ROW_INDEX.sub("", text)
    text = APPLICATION_REF.sub("", text)
    text = TASK_REF.sub("", text)
    text = CATEGORY.sub("", text)
    text = LABELED_HOURS.sub("", text)
    text = HOURS.sub(" ", text)
    text = re.split(
        rf"\b(?:срок|{HOUR_LABEL}|ставка|сумма|заня(?:л|ла|ло|ли))\b",
        text,
        maxsplit=1,
    )[0]
    for match in reversed(list(TASK_DATE.finditer(text))):
        prefix = text[: match.start()]
        suffix = re.search(r"(?:\b(?:к|до(?: конца)?|не позднее)\s+)?$", prefix)
        start = suffix.start() if suffix else match.start()
        end = match.end()
        text = text[:start] + " " + text[end:]
    return text.strip(" .,:;«»\"'-")


def merge_field(work, name, value):
    current = getattr(work, name)
    if not current.refs:
        setattr(work, name, value)
    elif current.value != value.value:
        setattr(
            work,
            name,
            Field(refs=(*current.refs, *value.refs), issue="разные значения"),
        )


def work_sentences(line, role):
    for sentence in SENTENCE.split(line):
        if role == "report" and ", " in sentence:
            # A second predicate with its own subject cannot change the first
            # work's status. Keep qualifications such as ", лишь частично".
            first, _, tail = sentence.partition(", ")
            plain, rest = normalize(first), normalize(tail)
            if (
                completion_issue(rest)
                and not standalone_status(rest)
                and (
                    COMPLETED.search(plain)
                    or any(
                        KNOWN_PASSIVE.fullmatch(m[0])
                        for m in ACTION_PATTERN.finditer(plain)
                    )
                )
            ):
                yield first
                sentence = tail
        yield sentence


def read_works(document: Document | None):
    if document is None:
        return WorkDocument()
    if any(fragment.cells for fragment in document.fragments):
        return workbook_tasks(document)
    return read_text_works(document)


def application_numbers(line, role):
    references = list(APPLICATION_REF.finditer(line))
    if (
        not references
        and role == "application"
        and not (CONTRACT_REF.search(line) or TASK_REF.search(line))
        and (title := APPLICATION_TITLE.match(line))
    ):
        references.append(title)
    return references


def application_reference(text, match, refs):
    number = identifier(match[1])
    if not number:
        return None
    start, end = (original_offset(text, pos) for pos in match.span(1))
    original = text[start:end]
    tail = normalize(text[end:])
    issued = None
    if when := re.match(rf"от ({DATE})(?!\w)", tail):
        try:
            issued = parse_date(when[1])
        except ValueError:
            return Field(number, refs)
    return Reference(number, refs, originals=((original, issued, refs[-1]),))


def read_text_works(document):
    output = WorkDocument()
    current = None
    scoped = False
    attachments = False
    loose_hours = []
    prose = {}
    filtered_refs = set()
    previous = None
    heading = None
    pages = {part.id: part.page for part in document.fragments}
    for row_index, (entry, source, application) in enumerate(text_tables(document)):
        stage, heading = heading, None
        if isinstance(entry, Work):
            previous = None
            filtered_refs.update(entry.refs)
            output.works.append(entry)
            current = None
            if application:
                output.applications.append(application)
            continue
        # A bare number followed by an issue date identifies a document, not
        # a work item. Parse a separated clause afresh, with its own heading.
        if (
            reference := DATED_NUMBER.match(
                entry.translate(DASHES).translate(WORK_DASHES)
            )
        ) and work_date(normalize(reference[1])):
            if previous:
                title, origin = previous
                joined = title + " " + " ".join(entry[: reference.end()].split())
                refs = tuple(dict.fromkeys((origin, source)))
                for match in application_numbers(normalize(joined), document.role):
                    if match.start(1) > len(title) and (
                        value := application_reference(joined, match, refs)
                    ):
                        output.applications.append(value)
            previous = None
            filtered_refs.add(source)
            current = None
            entry = entry[reference.end() :].strip()
            if not entry:
                continue
        line = normalize(entry)
        if not attachments and (day := stage_heading(line)):
            heading = day, source
            filtered_refs.add(source)
            current = previous = None
            continue
        prose.setdefault(source, []).append(entry)
        previous = line, source
        # A heading or an annex can carry a reference without containing work.
        for match in application_numbers(line, document.role):
            if value := application_reference(
                " ".join(entry.split()), match, (source,)
            ):
                output.applications.append(value)
        if HEADING.fullmatch(line):
            scoped, attachments, current = True, False, None
            continue
        if STOP_SCOPE.match(line):
            scoped, current = False, None
            attachments = line.startswith(("приложен", "вложен"))
        if attachments:
            continue
        if output.works and line.startswith("планируемый результат:"):
            continue

        quote_line = clean(entry).translate(WORK_DASHES)
        head = TASK_HEAD.fullmatch(quote_line)
        number = None
        if head:
            number = head["number"] or head["bare"] or head["position"]
            if not number and head["unnumbered"]:
                quote_line = head["unnumbered"]
            else:
                quote_line = (
                    head["description"]
                    or head["bare_description"]
                    or head["position_description"]
                    or ""
                )
        if number and head:
            # An explicit task label owns its number even when dated.
            if (issued := ISSUE_DATE.match(quote_line)) and work_date(
                normalize(issued[1])
            ):
                quote_line = quote_line[issued.end() :]
            current = Work(
                "",
                (source,),
                "position" if head["position"] else "explicit",
                number=with_value(identifier(normalize(number)), source),
            )
            output.works.append(current)

        for index, sentence in enumerate(work_sentences(quote_line, document.role)):
            text = normalize(sentence)
            if (
                not number
                and customer_supply(text)
                and not re.search(r"[,;]|\bи\b", text)
            ):
                continue
            if document.role != "report" and attachment_requirements(text):
                continue
            if (
                document.role == "report"
                and current is not None
                and current.description
                and (issue := completion_issue(STATUS_LABEL.sub("", text)))
                and standalone_status(text)
            ):
                if (
                    current.details
                    and pages[current.details[-1][1]] == pages[source]
                    and permission_ending(current.details[-1][0], sentence)
                ):
                    current.details.append((sentence, source))
                else:
                    current.set_status(issue, sentence, source)
                continue
            fields = text_fields(text, source, document.role)
            if (
                "deadline" in fields
                and re.match(r"^(?:крайний )?срок\b", text)
                and (
                    current is None
                    or re.search(r"\b(?:передач\w*|работ|обеих задач)\b", text)
                    or source not in current.refs
                    and document.role != "report"
                )
            ):
                target = "transfer" if re.search(r"\bпередач\w*\b", text) else None
                output.standalone_deadlines.append((target, fields.pop("deadline")))

            statement = text
            if DOCUMENT_META.match(text):
                current = None
                statement = statement_after_reference(text)
            duration = re.search(r"\bзаня(?:л|ла|ло|ли)\b", text) and "hours" in fields
            metadata = META_ONLY.match(statement) or (duration and current is not None)
            if metadata and not re.match(
                r"^(?:дата (?:фото|съемки)|фото|период)\b", text
            ):
                if current is not None:
                    for name, value in fields.items():
                        if (
                            name == "hours"
                            and source not in current.refs
                            and not current.number
                        ):
                            loose_hours.append((current, value))
                        else:
                            merge_field(current, name, value)
                continue
            if metadata:
                continue

            description = description_of(text)
            if (
                current is not None
                and current.number
                and not number
                and document.role != "report"
            ):
                if current.quote:
                    prior, origin = (
                        current.details[-1] if current.details else current.quote
                    )
                    if (
                        pages[source] == pages[origin]
                        and re.search(r"\bдоступ\w*\b", normalize(prior))
                        and (
                            READ_ONLY.search(text)
                            or not prior.endswith((".", "!", "?"))
                            and READ_ONLY.search(f"{normalize(prior)} {text}")
                        )
                    ):
                        current.details.append((sentence, source))
                        continue
                # DOCX numbered tasks stay open across paragraphs only for an
                # explicit field; a new narrative paragraph is a separate scope.
                current = None
            if current is not None and current.number:
                for name, value in fields.items():
                    merge_field(current, name, value)
                if description:
                    current.add_clause(description, sentence, source)
                continue
            if not description:
                continue
            if (
                index == 0
                and row_index == 0
                and not scoped
                and not head
                and is_heading(entry)
                and not PAST_OR_PLAN.search(text)
                and not (
                    document.role == "report"
                    and (COMPLETED.search(text) or completion_issue(text))
                )
            ):
                continue
            if not (
                head
                or DETAIL.match(text)
                or PAST_OR_PLAN.search(text)
                or document.role == "report"
                and ACTION_PATTERN.search(description)
                or (
                    document.role != "report"
                    and ACTION_PATTERN.search(description)
                    and not is_heading(text)
                )
                or scoped
                and (ACTION_PATTERN.search(description) or ROW_INDEX.match(text))
            ):
                continue
            if not head and NOT_WORK.match(statement) and not DETAIL.match(statement):
                continue
            record = Work(
                description,
                (source,),
                "explicit"
                if head or DETAIL.match(text) or ROW_INDEX.match(text)
                else "prose",
                quote=(sentence, source),
                **fields,
            )
            if record.actions or record.objects:
                if (
                    stage
                    and index == 0
                    and not record.day
                    and pages[source] == pages[stage[1]]
                ):
                    record.day = stage[0]
                    record.refs = tuple(dict.fromkeys((source, stage[1])))
                output.works.append(record)
                current = record
    if len(output.works) == 1:
        for work, value in loose_hours:
            merge_field(work, "hours", value)
    # Keep the original fragment IDs when isolating prose from tables and headings.
    output.prose_rows = [
        replace(part, text="\n".join(prose[part.id]))
        if part.id in filtered_refs
        else part
        for part in document.fragments
        if part.id in prose
    ]
    return output
