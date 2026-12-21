"""Извлечение позиций работ из строк и фрагментов документов."""

import re
from dataclasses import dataclass, field
from datetime import date
from itertools import groupby

from auditor.documents import Document, parse_number
from auditor.rules_core import Field, clean, normalize
from auditor.rules_fields import DATE, MONTHS, parse_date
from auditor.rules_tasks_attachments import IDENTIFIER, attachment_requirements

NUMBER = r"[a-zа-я0-9]+(?:[-./][a-zа-я0-9]+)*"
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
TASK_REF = re.compile(rf"\b(?:по )?(?:задач[еиу]|заданию)\s*(?:№|#)\s*({NUMBER})")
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
    r"\b(?:не\s+(?:(?:был[аио]?|будет|были)\s+)?"
    r"(?:выполн\w*|провод\w*|провед\w*|заверш\w*|смонтир\w*|"
    r"демонтир\w*|установ\w*|настро\w*|провер\w*|протестир\w*|"
    r"запущ\w*|ремонтир\w*|реализ\w*|производ\w*|произвед\w*|включ\w*|отправ\w*|"
    r"осуществ\w*|дела\w*|сдела\w*)|не подлеж\w*|не требу\w*|"
    r"(?:отменен|отложен|приостановлен)[аоы]?|"
    r"(?:отказ|отсутствие) от)\b"
)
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
SENTENCE = re.compile(
    r"(?<!\bг)(?<!\bим)[.!?]\s+(?=[а-яёa-z0-9«])|;\s*|, (?:но|а) (?=\w)",
    re.IGNORECASE,
)
TABLE_SEPARATOR = re.compile(r"\s*\|\s*|\t+| {2,}")
CATEGORY_MAP = str.maketrans("abcehkmoptxy", "авсенкмортху")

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
    r"ая|яя|ые|ие|ия|ый|ий|ой|ое|ее|ою|ею|а|я|ы|и|у|ю|е|о|ь)$"
)
FLEETING_VOWEL = re.compile(r"(?<=[бвгджзклмнпрстфхцчшщ])е(?=к$)")
VERB_FORM = re.compile(r"[а-я]{3,}(?:[аеия]ть|лен[аоы]?)$")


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
    "number": r"(?:№|номер|id)\s+(?:задачи|задания|работы|этапа)|"
    r"(?:задача|задание)\s*(?:№|id)|id",
    "description": r"(?:выполненная |запланированная )?работа|работы|"
    r"(?:наименование|описание|вид|виды|перечень) (?:работ[ы]?|задач[и]?|услуг)|"
    r"выполненные работы|наименование|описание|задача|задание|операция|услуга",
    "status": r"статус(?: выполнения)?|состояние",
    "category": r"категория(?: (?:работы|задачи|сложности))?",
    "hours": rf"(?:{HOUR_LABEL}|чел[. -]*ч)(?:[, (]+{HOUR_UNIT}\)?)?|"
    rf"(?:количество|кол-во|объем)[, (]+{HOUR_UNIT}\)?",
    "deadline": r"срок(?: выполнения| сдачи| завершения)?|плановая дата",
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
    denied: bool = False
    quote: tuple[str, str] | None = None
    status_quote: tuple[str, str] | None = None
    details: list[tuple[str, str]] = field(default_factory=list)
    actions: frozenset[str] = frozenset()
    objects: frozenset[str] = frozenset()

    def __post_init__(self):
        self.denied = self.denied or bool(DENIED.search(self.description))
        self.describe()

    def add_clause(self, text, quote, ref):
        if not self.description:
            self.description = text
            self.quote = (quote, ref)
            self.denied = self.denied or bool(DENIED.search(text))
            self.describe()
        else:
            self.details.append((quote, ref))

    def describe(self):
        content = COMPLETED.sub(" ", self.description)
        content = IDENTIFIER.sub(
            lambda match: " " if any(char.isdigit() for char in match[0]) else match[0],
            content,
        )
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
            and word != "-"
            and not VERB_FORM.fullmatch(word)
            and not re.fullmatch(r"кажд\w*|обо\w*|соответствующ\w*", word)
        )


@dataclass
class WorkDocument:
    works: list[Work] = field(default_factory=list)
    applications: list[Field] = field(default_factory=list)
    standalone_deadlines: list[tuple[str | None, Field]] = field(default_factory=list)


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
    return [
        match.lastgroup if (match := HEADERS.fullmatch(normalize(value[0]))) else None
        for value in values
    ]


def work_columns(columns, role):
    return (
        columns.count("description") == 1
        and len(columns) >= 2
        and len([col for col in columns if col not in {None, "other"}])
        == len({col for col in columns if col not in {None, "other"}})
        and (role != "budget" or any(col in {"hours", "number"} for col in columns))
    )


def table_work(values, columns, strict=False):
    data = {}
    for name, (value, ref) in zip(columns, values, strict=True):
        if name is None or name == "other" or not value.strip() or value.strip() == "-":
            continue
        quote = clean(value)
        value = normalize(value)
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
        if name in {"number", "application", "position"}:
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
        if name != "position" and parsed is not None:
            data[name] = Field(parsed, (ref,))
    application = data.pop("application", Field())
    status, status_ref = data.pop("status", ("", ""))
    if "description" not in data:
        return None, application
    work = Work(style="table", **data)
    if DENIED.search(normalize(status)) or normalize(status) in {
        "запланировано",
        "в работе",
        "не начато",
    }:
        work.denied = True
        work.status_quote = (status, status_ref)
        work.refs = tuple(dict.fromkeys((*work.refs, status_ref)))
    return work, application


def workbook_tasks(document):
    output = WorkDocument()
    for _, rows in groupby(
        document.fragments, lambda row: row.location.rpartition(",")[0]
    ):
        schema = {}
        for row in rows:
            cells = {
                re.sub(r"[0-9]+$", "", cell.id.rsplit(":", 1)[-1]): cell
                for cell in row.cells
            }
            values = [(cell.text, cell.id) for cell in cells.values()]
            columns = read_columns(values)
            if work_columns(columns, document.role):
                schema = dict(zip(cells, columns, strict=True))
                continue
            if columns and "description" in columns:
                schema = {}
            if not schema:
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
            work, application = table_work(values, list(schema.values()))
            if work is not None:
                output.works.append(work)
            if application:
                output.applications.append(application)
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
    r"\b(?:[а-я]{3,}(?:ить|ать|ять|еть|нуть|лись|лись|или|али|ена|ены|ено|"
    r"ана|ано|аны|лен|лил|ыла|чли|шла)|провести|внести|передать|снять|"
    r"сделать|собрать|дать|просим|поручены)\b"
)


def is_heading(text):
    return not re.search(r"[.!?]$|[0-9]", text) and len(text.split()) <= 12


INLINE_TASKS = re.compile(
    r"(?<=[.!?;])\s+(?=(?:задача|задание|этап)\s*(?:№|#))", re.IGNORECASE
)


def logical_lines(document):
    for part in document.fragments:
        pending = ""
        lines = (
            item for line in part.text.splitlines() for item in INLINE_TASKS.split(line)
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
    flat = False
    index = 0
    while index < len(lines):
        line, ref = lines[index]
        values = [(value, ref) for value in TABLE_SEPARATOR.split(line)]
        headers = read_columns(values)
        if work_columns(headers, document.role):
            columns, flat = headers, False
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
                index = end
                continue
        if flat:
            values = lines[index : index + len(columns)]
        if columns and len(values) == len(columns):
            work, application = table_work(values, columns, strict=True)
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


def read_works(document: Document | None):
    if document is None:
        return WorkDocument()
    if any(fragment.cells for fragment in document.fragments):
        return workbook_tasks(document)
    output = WorkDocument()
    current = None
    scoped = False
    attachments = False
    loose_hours = []
    for row_index, (entry, source, application) in enumerate(text_tables(document)):
        if isinstance(entry, Work):
            output.works.append(entry)
            current = None
            if application:
                output.applications.append(application)
            continue
        line = normalize(entry)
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

        quote_line = clean(entry)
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
            current = Work(
                "",
                (source,),
                "position" if head["position"] else "explicit",
                number=with_value(identifier(normalize(number)), source),
            )
            output.works.append(current)

        for index, sentence in enumerate(SENTENCE.split(quote_line)):
            text = normalize(sentence)
            for match in APPLICATION_REF.finditer(text):
                value = with_value(identifier(match[1]), source)
                if value:
                    output.applications.append(value)
            if document.role != "report" and attachment_requirements(text):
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

            duration = re.search(r"\bзаня(?:л|ла|ло|ли)\b", text) and "hours" in fields
            metadata = META_ONLY.match(text) or (duration and current is not None)
            if metadata and not re.match(
                r"^(?:дата (?:фото|съемки)|фото|период)\b", text
            ):
                if current is not None and not DOCUMENT_META.match(text):
                    for name, value in fields.items():
                        if (
                            name == "hours"
                            and source not in current.refs
                            and not current.number
                        ):
                            loose_hours.append((current, value))
                        else:
                            merge_field(current, name, value)
                if DOCUMENT_META.match(text):
                    current = None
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
            if not head and NOT_WORK.match(text) and not DETAIL.match(text):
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
                output.works.append(record)
                current = record
    if len(output.works) == 1:
        for work, value in loose_hours:
            merge_field(work, "hours", value)
    return output
