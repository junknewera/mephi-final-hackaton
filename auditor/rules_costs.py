"""Сверка часов и ставок сметы с заявкой, ТЗ и отчётом."""

import re
from collections import defaultdict

from auditor.rules_budget import column_role, row_cells
from auditor.rules_core import money, normalize, show_money
from auditor.rules_tasks_extract import (
    HOUR_LABEL,
    HOUR_UNIT,
    HOURS,
    LABELED_HOURS,
    NUMBER,
    category,
    hours,
    identifier,
    object_stem,
    read_columns,
    text_fields,
)

TASK = re.compile(rf"\b(?:задач[аеиу]|работа|этап|задание)\s*[№#]\s*({NUMBER})")
TASK_LINE = re.compile(rf"\n[ \t]*(?={TASK.pattern})", re.IGNORECASE)
RATE_VALUE = (
    rf"(\d[\d ]*(?:[.,]\d+)?)\s*(?:руб(?:\.|лей|ля|ль)?|₽|р\.)"
    rf"\s*(?:/|за\b|в\b)\s*{HOUR_UNIT}\b"
)
RATE = re.compile(rf"\b(?:ставк[аеу]|тариф[ау]?)\s*[:=]?\s*{RATE_VALUE}")
PAIR = re.compile(
    rf"(?<![\w.,-])\d+(?:[.,]\d+)?\s*{HOUR_UNIT}\.? +по +(?:ставке +)?{RATE_VALUE}"
)
WORK_TIME = re.compile(
    r"\b(?:на (?:выполнение работ|оказание услуг|работу)|(?:фактически )?"
    r"(?:отработали|отработано|затратили|затрачено|трудозатраты))\b"
)
# Для единственной строки допускаем сводный план без названия. Предлог
# «для» или «на» с другим объектом не является ссылкой на эту строку.
PLAN_PREFIX = re.compile(
    r"(?:(?:в|по|согласно) (?:заявк[еи]|тз|договор[еу]|смет[еы]) )?"
    r"(?:(?:предусмотрен[оы]|запланирован[оы]|согласован[оы]|выделен[оы]|"
    r"утвержден[оы]|заложен[оы]|требуется|объем работ|трудозатраты|всего) *)?[:=-]? *"
)
HOUR_FIELD = re.compile(rf"\b(?:{HOUR_LABEL}|трудоемкость)\b")


def duplicate_rows(result, budget):
    groups = defaultdict(list)
    amounts = {budget.columns[key] for key in ("quantity", "price", "amount")}
    for entry in budget.entries:
        if not (entry.amount and entry.quantity and entry.price):
            continue
        details = tuple(
            sorted(
                (col, normalize(cell.text))
                for col, cell in row_cells(entry.row).items()
                if col not in amounts
            )
        )
        key = (details, entry.quantity.value, entry.price.value, entry.amount.value)
        groups[key].append(entry)
    for group in groups.values():
        if len(group) < 2:
            continue
        refs = [cell.id for entry in group for cell in entry.row.cells]
        if any(
            f["code"] == "task_duplicate" and set(refs).intersection(f["sources"])
            for f in result.findings
        ):
            continue
        first = group[0]
        message = (
            f"Одинаковых строк «{first.name}» в смете - {len(group)}, каждая "
            f"по {show_money(first.amount.value)}"
        )
        if (
            budget.total
            and not budget.issues
            and all(entry.amount for entry in budget.entries)
        ):
            total = sum(entry.amount.value for entry in budget.entries)
            if total == budget.total.value:
                refs.extend(budget.total.refs)
                message += f" Если оставить одну строку, итог составит {show_money(total - first.amount.value * (len(group) - 1))}"
        result.conflict(
            "budget_duplicate",
            message,
            refs,
            "Проверить основание повторного включения позиции в смету.",
        )


def row_keys(budget):
    cells = row_cells(budget.title)
    columns = dict(
        zip(
            cells,
            read_columns([(cell.text, cell.id) for cell in cells.values()]),
            strict=True,
        )
    )
    keys = defaultdict(set)
    identities = defaultdict(list)
    name_col = budget.columns["name"]
    for index, entry in enumerate(budget.entries):
        row = row_cells(entry.row)
        name = normalize(entry.name)
        numbers = set()
        if match := TASK.match(name):
            numbers.add(identifier(match[1]))
            identities[index].append(row[name_col].id)
            name = name[match.end() :].lstrip(" .,:-")
        categories = set()
        for col, cell in row.items():
            kind = columns.get(col)
            if kind in {"number", "category"}:
                parse = identifier if kind == "number" else category
                if value := parse(normalize(cell.text)):
                    if kind == "number":
                        numbers.add(value)
                    else:
                        categories.add(value)
                    identities[index].append(cell.id)
        if len(numbers) > 1 or None in numbers:
            continue
        if name and name_col in row:
            keys["name", stemmed(name)].add(index)
            identities[index].append(row[name_col].id)
        for value in numbers:
            keys["number", value].add(index)
        for value in categories:
            keys["category", value].add(index)
    return keys, identities


def stemmed(text):
    return re.sub(r"[а-я]+", lambda m: object_stem(m[0]), text)


def cost_fields(document, keys, single_entry):
    # Не переносим соответствие между страницами или через чужую задачу.
    names = sorted(
        (value for kind, value in keys if kind == "name"), key=len, reverse=True
    )
    label = (
        re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, names)) + r")(?!\w)")
        if names
        else None
    )
    kinds = {kind for kind, _ in keys}
    single = set.union(*keys.values())
    anonymous = single_entry and not any(
        TASK.search(normalize(p.text)) for p in document.fragments
    )
    preceding_hours = None
    for part in document.fragments:
        # У ставки в конце строки может не быть точки перед новой задачей.
        text = normalize(TASK_LINE.sub("; ", part.text))
        selected = set()
        # PDF может разбить часы и следующую ставку на два абзаца.
        # Связь действительна только для соседних блоков одного слоя страницы.
        continuation = None
        if preceding_hours and RATE.match(text):
            previous, index = preceding_hours
            if previous.page == part.page and previous.ocr == part.ocr:
                selected = {index}
                continuation = previous.id
        # Отдельная сводка с единственной позицией, без чужих названий и номеров.
        if anonymous and (HOUR_FIELD.match(text) or RATE.match(text)):
            selected = single
        task_rows = None
        numbered = False
        text = re.sub(r"\b(руб|р|ч)\. (?=(?:за|в|по) )", r"\1 ", text)
        for sentence in re.split(r"[;!?]|\.\s+(?!\d)", text):
            preceding_hours = None
            tasks = TASK.findall(sentence)
            task = bool(tasks)
            if task:
                numbered = True
                task_rows = None
                if "number" in kinds:
                    task_rows = keys.get(("number", identifier(tasks[0])), set())
                    if len(task_rows) != 1 or len(tasks) != 1:
                        task_rows = set()
            group = text_fields(sentence, part.id, document.role).get("category")
            paired = list(PAIR.finditer(sentence))
            matches = label.finditer(stemmed(sentence)) if label else ()
            candidates = [keys["name", match[0]] for match in matches]
            if group and "category" in kinds:
                candidates.append(keys.get(("category", group.value), set()))
            if task_rows is not None and (task or candidates):
                candidates.append(task_rows)
            if len(paired) > 1:
                selected = set()
                continue
            summary = paired and PLAN_PREFIX.fullmatch(
                sentence[: paired[0].start()].strip()
            )
            if (
                anonymous
                and not group
                and not candidates
                and (summary or WORK_TIME.search(sentence))
            ):
                candidates.append(single)
            if candidates:
                continuation = None
                selected = set.intersection(*candidates)
            elif task or group or not numbered:
                # Только самостоятельное поле может продолжать предыдущую позицию.
                continuation_field = HOUR_FIELD.search(sentence) or RATE.search(
                    sentence
                )
                if paired:
                    continuation_field = PAIR.match(sentence.strip())
                if task or group or not continuation_field:
                    selected = set()
            if len(selected) != 1:
                continue
            index = next(iter(selected))
            if (
                HOUR_FIELD.search(sentence)
                or paired
                or candidates
                and HOURS.search(sentence)
            ):
                labeled = LABELED_HOURS.fullmatch(sentence)
                for match in [labeled] if labeled else HOURS.finditer(sentence):
                    if (value := hours(match[1])) is not None:
                        if part.page is not None and not RATE.search(sentence):
                            preceding_hours = part, index
                        yield index, "task_hours", value, part.id
            for match in [*RATE.finditer(sentence), *paired]:
                try:
                    value = money(match[1])
                except ValueError:
                    continue
                if continuation:
                    yield index, "task_rate", value, continuation
                yield index, "task_rate", value, part.id


def check_costs(result, budget, documents):
    if not budget.entries:
        return
    duplicate_rows(result, budget)
    title = row_cells(budget.title)
    if not any(
        column_role(normalize(title[budget.columns[key]].text))[1] == "hours"
        for key in ("quantity", "price")
    ):
        return
    keys, identities = row_keys(budget)
    if not keys:
        return
    labels = {"application": "в заявке", "specification": "в ТЗ", "report": "в отчёте"}
    observations = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for role in labels:
        if document := documents.get(role):
            for index, code, value, ref in cost_fields(
                document, keys, len(budget.entries) == 1
            ):
                observations[index, code][role][value].append(ref)
    for (index, code), by_role in observations.items():
        entry = budget.entries[index]
        is_hours = code == "task_hours"
        expected = entry.quantity if is_hours else entry.price
        if not expected:
            continue
        # Несколько разных значений в одном документе не выбираем по близости.
        by_value = defaultdict(dict)
        for role, values in by_role.items():
            if len(values) == 1:
                value, sources = next(iter(values.items()))
                by_value[value][role] = sources
        anchors = list(expected.refs)
        for group in by_value.get(expected.value, {}).values():
            anchors.extend(group)
        for actual, evidence in by_value.items():
            matches = actual == expected.value
            if matches and len(by_value) > 1:
                continue
            sources = [ref for group in evidence.values() for ref in group]
            refs = list(dict.fromkeys([*anchors, *identities[index], *sources]))
            title, unit = ("Часы", "ч") if is_hours else ("Ставка", "руб./ч")
            origin = ", ".join(labels[role] for role in evidence)
            message = (
                f"{title} по работе «{entry.name}». В смете {expected.value:f} {unit}, "
                f"{origin} {actual:f} {unit}."
            )
            if not matches:
                message += f" Разница {actual - expected.value:+f} {unit}."
            if merge_previous(result, code, anchors, sources, refs, message, matches):
                continue
            if matches:
                result.compare(code, "covered", message, refs)
            else:
                result.conflict(
                    code,
                    message,
                    refs,
                    "Сверить трудозатраты и ставку с согласованной сметой.",
                )


def merge_previous(result, code, anchors, sources, refs, message, matches):
    # Сверка ТЗ и отчёта могла уже установить расхождение. Добавляем
    # ячейку только при совпадении работы, значения и фрагмента отчёта.
    previous = next(
        (
            item
            for item in result.comparisons
            if item["code"] == code
            and item["source"] in anchors
            and item["verdict"] == ("covered" if matches else "conflict")
            and set(item["evidence"]).intersection(sources)
        ),
        None,
    )
    if previous:
        merged = list(dict.fromkeys([previous["source"], *previous["evidence"], *refs]))
        for finding in result.findings:
            if finding["code"] == code and finding["sources"] == [
                previous["source"],
                *previous["evidence"],
            ]:
                finding.update(sources=merged, explanation=message)
                break
        previous.update(evidence=merged[1:], explanation=message)
        result.reviewed.update(result.parents.get(ref, ref) for ref in refs)
        return True
    return False
