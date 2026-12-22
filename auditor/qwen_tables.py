"""Именованные условия одной строки задания и их проверка по строкам отчёта."""

import re
from dataclasses import replace
from decimal import Decimal, localcontext

from .documents import NUMBER, ROLES, parse_number
from .qwen_claims import ATTRIBUTE, TOKEN, clauses, parse, stem
from .qwen_evidence import ATTACHMENT, PRIMARY, context_allowed
from .qwen_quantities import (
    PREFIXED_WORD,
    case_sensitive_unit,
    measures,
    unit_scale,
    unit_spans,
)
from .qwen_support import same_event, subjects
from .rules_budget import (
    CURRENCY,
    HEADERS,
    PIECE_UNIT,
    SCALED_RUBLES,
    SUFFIX,
    column_role,
)
from .rules_core import clean, money, normalize
from .rules_fields import DATE, NUM_SIGN, parse_date
from .rules_tasks import FILE_FORMAT
from .rules_tasks_attachments import HEAD
from .rules_tasks_extract import (
    HOUR_UNIT,
    PAST_OR_PLAN,
    read_columns,
    table_work,
    work_codes,
    work_columns,
)

QUANTITY = re.compile(
    r"(?:количество|кол[-. ]?во|объ[её]м)(?:[, (]+([^,() ]+)\)?)?", re.IGNORECASE
)
UNIT = re.compile(r"(?:ед\.?|единица)(?: *(?:изм\.?|измерения))?")
MEASURE = re.compile(
    rf"({NUMBER.pattern})(?: *([^\W\d_]+(?:[²³]|\^?[23]| */ *[^\W\d_]+)?\.?|%|°[CС]))?"
)
FIELD_UNIT = re.compile(r"(.+?)(?:, *([^(), ]+)| *\(([^(), ]+)\)| *\[([^\[\] ]+)\])")
TEXT_LABELS = {"объект", "ответственный", "исполнитель", "примечание", "комментарий"}
DOCUMENT_HEADS = {stem(normalize(title.split()[-1])) for title, _ in ROLES.values()}
# Без единицы в шапке размерность должна следовать из самого имени показателя.
MEASURE_FIELDS = {
    "length": {
        "длина", "ширина", "высота", "глубина", "толщина", "диаметр", "радиус", "расстояние",
    },
    "area": {"площадь"},
    "mass": {"масса", "вес"},
    "volume": {"объем", "вместимость"},
    "duration": {"длительность", "продолжительность"},
    "speed": {"скорость"},
    "pressure": {"давление"},
    "power": {"мощность"},
    "voltage": {"напряжение"},
    "current": {"ток", "сила тока"},
    "frequency": {"частота"},
    "force": {"сила"},
    "energy": {"энергия", "работа"},
    "charge": {"заряд"},
    "resistance": {"сопротивление"},
    "capacitance": {"емкость"},
    "inductance": {"индуктивность"},
    "magnetic_flux": {"магнитный поток"},
    "magnetic_flux_density": {"магнитная индукция"},
    "luminous_flux": {"световой поток"},
    "illuminance": {"освещенность"},
    "activity": {"активность"},
    "absorbed_dose": {"поглощенная доза"},
    "dose_equivalent": {"эквивалентная доза"},
    "angle": {"угол"},
    "percent": {"доля", "влажность"},
}


def column(label, kind):
    """Сохраняем роли правил. Остальные реквизиты различаем по полному заголовку."""
    if kind == "object_code" or PRIMARY.fullmatch(
        re.sub(r"^(?:номер|№) *", "", normalize(label))
    ):
        return f"object_code:{normalize(label)}", ""
    if kind not in {None, "other"}:
        return kind, ""
    label = clean(label).rstrip(":")
    if UNIT.fullmatch(normalize(label)):
        return "unit", ""
    if match := QUANTITY.fullmatch(label):
        return "quantity", match[1] or ""
    plain = normalize(label)
    role, dimension = column_role(plain)
    if role in {"price", "amount"} and not SCALED_RUBLES.search(plain):
        return role if not dimension else f"{role}/{dimension}", ""
    # У именованного показателя единица может быть частью подписи.
    if FIELD_UNIT.fullmatch(label):
        return f"field:{label}", ""
    name, _, symbol = label.rpartition(" ")
    if case_sensitive_unit(symbol.rstrip(".")) or (name and PREFIXED_WORD.match(symbol)):
        return f"field:{name}({symbol})", ""
    return f"field:{plain}", ""


def value_for(role, cell):
    if role == "description":
        return cell.text
    # У числовых ячеек Excel возможна экспонента. Номера задач остаются
    # строками, включая ведущие нули. Кэш формул сюда не попадает.
    if (
        cell.number is not None
        and (role in {"quantity", "hours", "amount"} or role.startswith("price"))
        and re.search(r"[eE][+-]?[0-9]+$", cell.text)
    ):
        return cell.number
    if role in {"unit", "quantity"} or role.startswith("field:"):
        return clean(cell.text)
    return normalize(cell.text)


def header_label(label, role, unit):
    """Роль для сравнения значений может быть шире, чем достоверная подпись."""
    label = normalize(label).rstrip(":")
    if role.startswith("object_code:"):
        # У подписи с зависящей от соседей ролью нет однозначного смысла.
        return read_columns([(label, "")])[0] == "object_code"
    if role.startswith("field:"):
        return label in TEXT_LABELS
    if role == "quantity" and unit:
        if re.fullmatch(PIECE_UNIT, normalize(unit)):
            return True
        try:
            return unit_scale(unit.rstrip(".")) is not None
        except ValueError:
            return False
    if role.startswith("price"):
        # Размерность ставки может встречаться и в конце поручения.
        base = SUFFIX.sub("", CURRENCY.sub("", label)).strip()
        return any(re.fullmatch(HEADERS[k], base) for k in ("price", "amount"))
    return True


def row_cells(row):
    return {re.sub(r"[0-9]+$", "", c.id.rsplit(":", 1)[-1]): c for c in row.cells}


def complete_row(row):
    return (
        not row.ocr
        and all(getattr(c, "span", 1) == 1 for c in row.cells)
        and clean(row.text) in {
            sep.join(clean(c.text) for c in row.cells) for sep in (" ", " | ")
        }
    )


def work_in_description(cells, kinds, schema, report):
    return any(
        addr in schema
        and schema[addr][1] == "description"
        and kind != "description"
        and parse(cell.text, report).action
        for (addr, cell), kind in zip(cells.items(), kinds, strict=True)
    )


def measured_layout(cells, schema, previous_roles):
    """В единственной текстовой колонке глагол может быть незнакомым."""
    names = set()
    for addr, (_, role, _) in schema.items():
        value = clean(cells[addr].text)
        if role == "description":
            if MEASURE.fullmatch(value) or not re.search(r"[^\W\d_]{2,}", value):
                return False
            continue
        if not role.startswith("field:"):
            return False
        label = role.removeprefix("field:")
        if not FIELD_UNIT.fullmatch(label):
            # Повтор той же подписи с кодом не заменяет обязательное измерение.
            if role not in previous_roles or not standalone_code(normalize(value)):
                return False
            continue
        try:
            name, reading = field_condition(role, value)
        except ValueError:
            return False
        if (
            not isinstance(reading, tuple)
            or name in names
            or not context_allowed(name.removeprefix("field:"), candidate=True)
        ):
            return False
        names.add(name)
    return bool(names)


def table_rows(document, *, headers=None):
    sheet = None
    schema = {}
    ambiguous = False
    previous_roles = set()
    alternative = None
    report = document.role == "report"
    for row in document.fragments:
        if not row.cells:
            if row.text.strip():
                sheet = None
            continue
        page = row.location.rpartition(",")[0]
        if page != sheet:
            sheet, schema, ambiguous, previous_roles = page, {}, False, set()
            alternative = None
        cells = row_cells(row)
        invalid = len(cells) != len(row.cells) or any(
            c.formula is not None for c in row.cells
        )
        kinds = read_columns([(cell.text, cell.id) for cell in cells.values()])
        if "description" in kinds and len(cells) > 1 and all(
            c.number is None for c in row.cells
        ):
            alternative = None
            candidate = {
                addr: (cell.text, *column(cell.text, kind))
                for (addr, cell), kind in zip(cells.items(), kinds, strict=True)
            }
            roles = [normalize(role) for _, role, _ in candidate.values()]
            recognized = sum(header_label(*spec) for spec in candidate.values())
            uncertain = (
                invalid
                or not work_columns(roles, document.role)
                or not complete_row(row)
            )
            if not uncertain and recognized == len(candidate):
                schema, ambiguous, previous_roles = candidate, False, set()
                if headers is not None:
                    headers.add(row.id)
                continue
            # Одна подпись может начать новую секцию или быть значением в строке.
            previous_roles = {role for _, role, _ in schema.values()} if recognized == 1 else set()
            if previous_roles and not uncertain and work_in_description(
                cells, kinds, schema, report
            ):
                alternative = candidate
            else:
                schema, ambiguous = candidate, uncertain
                yield row.id, row.text, {}, {"unverified": "1"}
                continue
        if previous_roles:
            # Адреса должны совпасть. Полный набор именованных измерений
            # привязывает данные независимо от разбора глагола в описании.
            matches = [
                layout
                for layout in (schema, alternative)
                if layout
                and cells.keys() == layout.keys()
                and (
                    work_in_description(cells, kinds, layout, report)
                    or "description" not in kinds
                    and measured_layout(cells, layout, previous_roles)
                )
            ]
            if ambiguous or invalid or len(matches) != 1 or not complete_row(row):
                yield row.id, row.text, {}, {"unverified": "1"}
                continue
            if matches[0] is alternative or "description" not in kinds:
                schema, alternative = matches[0], None
        fields = {}
        values = {}
        if schema:
            # Отличаем повторные заголовки и безымянные заполненные ячейки.
            # Ни одно значение не должно затереть другое в запросе проверки.
            labels = {addr: label for addr, (label, _, _) in schema.items()}
            for addr in cells.keys() - schema.keys():
                labels[addr] = f"[{addr}]"
                invalid = True
            invalid |= ambiguous
            duplicate = len(set(labels.values())) != len(labels)
            for addr, cell in cells.items():
                label = labels[addr]
                key = f"{label} [{addr}]" if duplicate else label
                fields[key] = cell.text
                if addr not in schema or cell.formula is not None:
                    continue
                _, role, unit = schema[addr]
                values[role] = value_for(role, cell)
                if unit:
                    values["quantity_unit"] = unit
            if not values.get("description"):
                invalid = True
            if not report and any(
                schema[addr][1].split("/")[0]
                in {"number", "quantity", "hours", "unit", "price", "amount"}
                for addr in schema.keys() - cells.keys()
            ):
                invalid = True
        elif len(cells) > 1:
            invalid = True
        if invalid:
            values["unverified"] = "1"
        plain = values.get("description")
        if plain and values.get("status"):
            plain += " " + values["status"]
        if not plain:
            plain = " ".join(c.text for c in row.cells if c.formula is None)
        yield row.id, plain, fields, values


def possible_label(label):
    """Одно короткое слово без признаков поручения или обозначения единицы."""
    word = normalize(label)
    if (
        not re.fullmatch(r"[а-я]{2,24}", word)
        # Учитываем и краткие повелительные формы, и инфинитивы.
        or re.search(r"(?:й|и|те|чь|ся|сь|[аеёиоуыэюя]ть)$", word)
        or not context_allowed(word, candidate=True)
        or any(p.search(word) for p in (PAST_OR_PLAN, PRIMARY, ATTACHMENT))
    ):
        return False
    try:
        return unit_scale(clean(label)) is None
    except ValueError:
        return False


def provisional_schema(header, body, values):
    """Проверяем первую строку данных по адресам столбцов спорной шапки."""
    if (
        len(header.cells) < 3
        or len(header.cells) != len(body.cells)
        or header.location.rpartition(",")[0] != body.location.rpartition(",")[0]
        or not complete_row(header)
        or not complete_row(body)
        or "description" not in values
        or "unverified" in values
    ):
        return None
    labels, cells = row_cells(header), row_cells(body)
    if labels.keys() != cells.keys() or len(labels) != len(header.cells):
        return None
    kinds = read_columns([(c.text, c.id) for c in labels.values()])
    unknown = []
    signature = set()
    sample = []
    for (addr, label), kind in zip(labels.items(), kinds, strict=True):
        cell = cells[addr]
        text = normalize(label.text)
        if (
            label.number is not None
            or label.formula is not None
            or not any(c.isalnum() for c in cell.text)
            or kind == "number" and not any(c.isdecimal() for c in cell.text)
            or normalize(cell.text) == text
        ):
            return None
        role, unit = column(label.text, kind)
        if not header_label(label.text, role, unit):
            if kind is not None or not role.startswith("field:"):
                return None
            unknown.append(label.text)
        signature.add((text, unit))
        sample.append((cell.text, cell.id))
    if len(unknown) != 1 or not possible_label(unknown[0]):
        return None
    work, _ = table_work(sample, kinds, strict=True)
    if (
        not work
        or not re.search(r"[^\W\d_]{2,}", work.description)
        or "description" in read_columns(sample)
    ):
        return None
    try:
        conditions(values)
    except ValueError:
        return None
    return frozenset(signature)


def block_samples(document, columns):
    """Первая полная строка своей секции. Неполные строки остаются в проверке."""
    header = None
    for row in document.fragments:
        if not row.cells and not row.text.strip():
            continue
        values = columns.get(row.id)
        if not values:
            # Обычная шапка или выход из таблицы.
            header = None
        elif len(row.cells) > 1 and values == {"unverified": "1"}:
            header = row
        elif header is not None and len(row.cells) >= len(header.cells):
            yield header, row, values
            header = None


def shared_headers(documents, columns):
    """Подтвердить схему можно только между требованием и независимым отчётом."""
    sources, reports = {}, {}
    for role, doc in documents.items():
        if role not in {"application", "specification", "report"}:
            continue
        index = reports if role == "report" else sources
        for header, body, values in block_samples(doc, columns):
            key = provisional_schema(header, body, values)
            if key:
                index.setdefault(key, set()).add(header.id)
    return {
        ref
        for key in sources.keys() & reports.keys()
        for ref in sources[key] | reports[key]
    }


def table_unit(unit):
    """Неоднозначная приставка вызывает ValueError даже при совпадении текста."""
    unit = unit.rstrip(".")
    if re.fullmatch(HOUR_UNIT, unit):
        unit = "ч"
    # Неизвестные единицы сравнимы только при совпадении обозначений.
    return unit_scale(unit) or (("literal", unit), 1)


def measurement(value, *units):
    match = MEASURE.fullmatch(value)
    if not match:
        raise ValueError
    scales = {table_unit(u) for u in (*units, match[2]) if u}
    if len(scales) > 1:
        raise ValueError
    dimension, factor = next(iter(scales), ("", 1))
    with localcontext() as context:
        context.prec = 48
        return dimension, parse_number(match[1]) * factor


def field_text(value):
    """Сохраняем обозначения величин внутри текста, пропуская номера и даты."""
    parts = []
    start = 0
    for left, right in unit_spans(value):
        parts.extend((normalize(value[start:left]), value[left:right]))
        start = right
    parts.append(normalize(value[start:]))
    return " ".join(filter(None, parts))


def field_condition(role, value):
    """Сравниваем величины только в пределах одного именованного показателя."""
    if label := FIELD_UNIT.fullmatch(role):
        unit = label[2] or label[3] or label[4]
        if unit_scale(unit.rstrip(".")) is not None:
            return normalize(label[1]), measurement(value, unit)
        if PREFIXED_WORD.match(unit):
            # Не назначаем неизвестной подписи множитель или тип величины.
            return f"{normalize(label[1])}({unit})", field_text(value)
    match = MEASURE.fullmatch(value)
    if match and match[2] and (scale := unit_scale(match[2].rstrip("."))):
        if role.removeprefix("field:") in MEASURE_FIELDS.get(scale[0], ()):
            return normalize(role), measurement(value)
        # Пробел перед буквами не превращает текстовый реквизит в число.
        return normalize(role), value
    return normalize(role), field_text(value)


def conditions(row):
    """Описание и статус проверяются как текст. Остальные поля связаны с их ролью."""
    result = {}
    for role, value in row.items():
        if role in {"description", "status", "quantity_unit"}:
            continue
        if role == "position" and "number" in row:
            continue
        if role == "unit" and "quantity" in row:
            continue
        if role == "quantity":
            value = measurement(value, row.get("unit"), row.get("quantity_unit"))
        elif role == "hours":
            value = measurement(value, "ч")
        elif role == "unit":
            value = table_unit(value)
        elif role.startswith("field:"):
            role, value = field_condition(role, value)
        elif role == "amount" or role.split("/")[0] == "price":
            value = money(value)
        elif role in {"number", "application"}:
            value = re.sub(r"^[№#] *", "", value)
        if role in result:
            raise ValueError
        result[role] = value
    return result


def populated(value):
    return any(c.isalnum() for c in value) and value not in {"нет", "б/н", "н/д"}


def table_identity(row):
    """Только полные значения сопоставимых реквизитов из проверенной схемы."""
    if "unverified" in row:
        return {}
    key = {}
    for role, value in row.items():
        if role in {"number", "application", "object", "equipment"} or role.startswith(
            "object_code:"
        ):
            code = re.sub(r"^[№#] *", "", normalize(value))
            if populated(code):
                key[role] = code
    return key


def different_identity(left, right):
    return any(left[k] != right[k] for k in left.keys() & right.keys())


def is_object_code(code):
    try:
        return (
            any(c.isalpha() for c in code)
            and any(c.isdigit() for c in code)
            and not re.fullmatch(FILE_FORMAT, code)
            and unit_scale(code) is None
        )
    except ValueError:
        return False


def standalone_code(code):
    if not is_object_code(code) or code not in work_codes(code):
        return False
    parts = list(measures(code))
    return len(parts) == 1 and parts[0].role == "id:" and parts[0].value == code


def document_or_format(names):
    if names & DOCUMENT_HEADS or "формат" in names:
        return True
    return any((head := HEAD.fullmatch(word)) and head["document"] == word for word in names)


def field_codes(row):
    """Дополнительная метка годится только для поиска встречных результатов."""
    codes = {}
    for role, value in row.items():
        if not role.startswith("field:"):
            continue
        label = normalize(role.removeprefix("field:"))
        code = normalize(value)
        if (
            label not in TEXT_LABELS
            and standalone_code(code)
            and not document_or_format({stem(word) for word in label.split()})
        ):
            codes[normalize(role)] = code
    return codes


def reading_roles(checks):
    """Координаты и показатели задаёт задание. Пометки отчёта не разделяют замеры."""
    context = {}
    indicators = set()
    for role, value in checks.items():
        if role.startswith("field:"):
            label = role.removeprefix("field:")
            if read_columns([(label, "")])[0] == "other":
                continue
            if isinstance(value, tuple) or (
                NUMBER.fullmatch(value) and not re.match(rf"{NUM_SIGN} +\w", label)
            ):
                indicators.add(role)
                continue
        if role != "position" and isinstance(value, str) and populated(value):
            context[role] = value
    return context, indicators


def report_identity(row, codes, context):
    """Заполненное значение в той же колонке сравниваем даже при смене формата."""
    key = table_identity(row)
    for role, value in row.items():
        name = normalize(role)
        if name in key or not populated(value):
            continue
        if name == "location" or name in codes:
            key[name] = normalize(value)
        elif name in context:
            if re.fullmatch(DATE, context[name]):
                try:
                    key[name] = parse_date(value)
                except ValueError:
                    continue
            else:
                key[name] = normalize(value)
    return key


def compatible_identity(required, other):
    """Пропуск уточнения допустим при общем коде. Разные значения разделяют строки."""
    if different_identity(required, other):
        return False
    if required.keys() <= other.keys():
        return True
    shared = required.keys() & other.keys()
    codes = {k for k in required if k.startswith(("object_code:", "field:"))}
    if codes:
        return bool(shared & codes)
    return any(standalone_code(required[k]) for k in shared & {"number", "equipment"})


def described_object(event):
    """Маркировка прямого предмета действия внутри одного высказывания."""
    names = subjects(event)
    if not names or document_or_format(names):
        return None
    codes = set()
    for value in event.values:
        if not value.role.startswith("id:") or not is_object_code(normalize(value.value)):
            continue
        if value.role == "id:":
            # При перестановке слов разбор может не привязать код к существительному.
            if value.target not in names and not (
                len(names) == 1 and (not value.target or not event.relations)
                or not value.target and not event.action and not event.relations
            ):
                continue
        elif len(names) != 1 or read_columns([(value.target, "")])[0] != "object_code":
            continue
        codes.add(normalize(value.value))
    return (event.action, names, codes.pop()) if len(codes) == 1 else None


def reading_event(event, need, indicators):
    """Сохраняем предмет из задания. В отчёте он может иметь определение и название замера."""
    if not indicators or not need or not need.action or need.action != event.action:
        return event
    names = subjects(need)
    actual = subjects(event)
    if not names or not names < actual:
        return event
    extra = actual - names
    modifiers = {stem(w) for w in TOKEN.findall(normalize(event.text)) if ATTRIBUTE.fullmatch(w)}
    if extra <= indicators | modifiers:
        return replace(event, objects=tuple(w for w in event.objects if w not in extra))
    return event


def same_reading(anchor, event, need, indicators):
    if anchor.action != event.action or not anchor.action and anchor.objects != event.objects:
        return False
    if same_event(anchor, event):
        return True
    # Уточнение может быть и в выбранной строке. После его снятия требуем
    # тот же предмет целиком, иначе можно приписать изделию замер его детали.
    core = reading_event(anchor, need, indicators)
    if core is anchor:
        return False
    other = reading_event(event, need, indicators)
    return subjects(core) == subjects(other) and same_event(core, other)


def matching_descriptions(need, indicators, columns, facts):
    """Встречный результат должен относиться к той же работе и тому же коду."""
    if not need or not (scope := described_object(need)):
        return {}
    _, names, code = scope
    if code not in work_codes(normalize(need.text)):
        return {}
    result = {}
    for ref, events in facts.items():
        row = columns.get(ref, {})
        text = normalize(row.get("description", ""))
        if "unverified" in row or code not in text or code not in work_codes(text):
            continue
        for fact in events:
            event = reading_event(fact, need, indicators)
            actual = described_object(event)
            # Неизвестное сказуемое остаётся среди слов предмета. Сопоставим
            # его между результатами отчёта, не угадывая связь с инфинитивом.
            if actual == scope or (
                actual and not event.action and actual[2] == code and names <= actual[1]
            ):
                result.setdefault(ref, []).append(event)
    return result


def table_conflicts(columns, source, refs, facts):
    """Вернуть встречные строки отчёта, не добавляя их к доказательствам."""
    required = columns.get(source, {})
    if not required or "unverified" in required:
        return []
    try:
        checks = conditions(required)
    except ValueError:
        return []
    codes = field_codes(required)
    key = table_identity(required) | codes
    description = required.get("description", "")
    if not key and not any(c.isdigit() for c in description):
        return []
    context, fields = reading_roles(checks)
    indicators = {
        stem(word) for role in fields for word in role.removeprefix("field:").split()
    }
    needs = clauses(description, False)
    need = needs[0] if len(needs) == 1 else None
    if key.keys() <= {"object", "equipment"}:
        described = matching_descriptions(need, indicators, columns, facts)
        if described:
            # Код уже совпал внутри операции. Название объекта уточняет связь.
            facts, key = described, {}
        elif not key:
            return []
    anchors = []
    for ref in refs:
        row = columns.get(ref, {})
        if ref not in facts or "unverified" in row:
            continue
        identity = report_identity(row, codes, context)
        if not key.items() <= identity.items():
            continue
        try:
            values = conditions(row)
        except ValueError:
            continue
        # Два измеренных результата могут противоречить друг другу и без
        # заданного в ТЗ значения. Произвольные примечания так не сравниваем.
        readings = {
            k: v for k, v in values.items()
            if k not in identity and k != "position"
            and (isinstance(v, (tuple, Decimal)) or k in fields)
        }
        if readings:
            anchors.extend(
                (identity, fact, readings) for fact in facts[ref] if fact.action or fact.objects
            )
    if not anchors:
        return []
    conflicts = []
    for ref, events in facts.items():
        row = columns.get(ref, {})
        if "unverified" in row:
            continue
        identity = report_identity(row, codes, context)
        if not compatible_identity(key, identity):
            continue
        related = [
            readings for original, anchor, readings in anchors
            if not different_identity(original, identity)
            and any(same_reading(anchor, e, need, indicators) for e in events)
        ]
        if not related:
            continue
        try:
            other = conditions(row)
        except ValueError:
            conflicts.append(ref)
            continue
        if any(v != other[k] for group in related for k, v in group.items() if k in other):
            conflicts.append(ref)
    return conflicts


def table_dispute(columns, source, refs):
    required = columns.get(source, {})
    evidence = [columns.get(ref, {}) for ref in refs]
    if any("unverified" in row for row in [required, *evidence]):
        return True
    try:
        checks = conditions(required)
        # Нельзя взять действие из одной задачи, а реквизиты из соседней.
        return bool(checks) and (
            not evidence
            or any(not checks.items() <= conditions(row).items() for row in evidence)
        )
    except ValueError:
        return True
