"""Сверка часов и ставок сметы с заявкой, ТЗ и отчётом."""

import re
from collections import defaultdict
from decimal import Decimal, localcontext
from itertools import islice, pairwise

from auditor.rules_budget import column_role, row_cells
from auditor.rules_core import Field, money, normalize, round_money, show_money
from auditor.rules_tasks_extract import (
    HOUR_LABEL,
    HOUR_UNIT,
    HOUR_VALUE,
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
RUBLES = r"(?P<price>\d[\d ]*(?:[.,]\d+)?)\s*(?:руб(?:\.|лей|ля|ль)?|₽|р\.)"
PER_HOUR = rf"\s*(?:/|за\b|в\b)\s*{HOUR_UNIT}\b"
RATE_VALUE = RUBLES + PER_HOUR
RATE = re.compile(rf"\b(?:ставк[аеу]|тариф[ау]?)\s*[:=]?\s*{RATE_VALUE}")
PAID = r"оплач(?:иваем|енн)[а-я]*"
VOLUME = re.compile(
    rf"(?<![\w.,/-])(?P<qty>{HOUR_VALUE}) *(?:{PAID} +)?{HOUR_UNIT}(?!\w| */)"
)
PAIR = re.compile(
    rf"{VOLUME.pattern}\.?(?P<work>(?: +[а-яa-z][а-яa-z-]*)*?) *"
    rf"(?:по +(?:(?:ставке|тарифу) +)?|[×хx*] *)"
    rf"{RUBLES}(?:{PER_HOUR}|(?= *(?:[,;)+=]|и\b|\.?$)))"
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
HOUR_FIELD = re.compile(rf"\b(?:{HOUR_LABEL}|(?:количество|число) (?:{PAID} )?часов)\b")
COUNT_FIELD = re.compile(
    rf"{HOUR_FIELD.pattern} *[:=-]? *(?P<qty>{HOUR_VALUE}) *(?:{HOUR_UNIT})?\.?$"
)
SUMMARY = re.compile(
    rf"^(?:(?:всего|итого|суммарно)(?: +(?:к оплате|отработано|затрачено|оплачено|оплачивается))?"
    rf"|(?:общ|суммарн)(?:ая трудоемкость|ие трудозатраты|ее количество|ий объем(?: работ)?)"
    rf"|оплачиваемое время"
    rf"|к оплате|оплачивается|оплачено) *(?P<label>(?:{PAID} +)?часов)? *[:=-]? *"
    rf"(?P<qty>{HOUR_VALUE})(?(label)| *(?:{PAID} +)?{HOUR_UNIT}\b)"
    rf"(?= *[.:,;(+](?!\d)| *$| +(?:из них|в том числе)\b)"
)
TIME_PREFIX = re.compile(
    r"(?:\d *:|\b(?:в|к|с|до|после|около|(?:перерыв\w*|обед\w*)(?: на)?|не менее|не более)"
    r" *[:=-]?|\d+ *-|\b(?:за вычетом|без учета)) *$"
)
BREAK = re.compile(r"\b(?:перерыв|обед)[а-я]*\b")
PAYMENT = re.compile(r"\b(?:к оплате|оплачивается|оплачено|оплачиваемое время)\b")
TOTAL_SCOPE = re.compile(
    r"\b(?:итогов[а-я]+|полн[а-я]+|суммарн[а-я]+|общ[а-я]+|весь|всего) +"
    r"(?P<head>стоимость|сумма|цена|объем) +(?:[а-я]+(?:ых|их) +)*(?:работ|услуг)\b"
)
TOTAL_PREDICATE = re.compile(
    r"(?:по (?:договору|контракту|заказу|заявке|тз|смете|отчету)\b *)?"
    r"(?:[а-я]+(?:ла|ло|ли|ит|ет|на|но|ен|ан|ется))?"
)
TOTAL_AMOUNT = re.compile(rf"{RUBLES}(?: *(?P<kop>\d{{1,2}}) *коп(?:еек|ейки|ейка)?\.?)? *[.]?$")
DURATION = re.compile(r"\b(?:продолжительност\w*|длительност\w*|(?:про)?дли\w*с[яь])\b")
UNALLOCATED = "название работы и тариф не выделяют одну позицию сметы"


def labor_value(sentence, match):
    """Часы работы не выводятся из расписания или длительности перерыва."""
    before = sentence[: match.start()].rstrip()
    after = sentence[match.end() :].lstrip()
    if TIME_PREFIX.search(before) or re.match(
        r"(?:(?:\d+ *)?мин\w*|перерыв\w*|обед\w*|до +\d)\b", after
    ):
        return None
    if DURATION.search(before) and not (
        WORK_TIME.search(before) or PAYMENT.search(before)
    ):
        return None
    return hours(match["qty"])


def duplicate_rows(result, budget):
    groups = defaultdict(list)
    amounts = {col for key, col in budget.columns.items() if key in {"quantity", "price", "amount"}}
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
            full = stemmed(name)
            keys["name", full].add(index)
            keys["title", full].add(index)
            # После «часов» первое существительное стоит в родительном
            # падеже. У его формы и заголовка могут быть разные основы.
            head, space, rest = name.partition(" ")
            if re.fullmatch(r"[а-я]+[бвгджзйклмнпрстфхцчшщ]", head):
                genitive = head[:-1] + "я" if head.endswith("й") else head + "а"
                keys["name", stemmed(genitive + space + rest)].add(index)
            # В перечислении у первого действия может быть опущено
            # дополнение. Сохраняем оба действия и второе дополнение.
            if short := re.fullmatch(r"([а-я]+) (?:[а-я]+ )+и ([а-я]+ .+)", full):
                keys["name", f"{short[1]} и {short[2]}"].add(index)
            identities[index].append(row[name_col].id)
        for value in numbers:
            keys["number", value].add(index)
        for value in categories:
            keys["category", value].add(index)
        if identities[index] and entry.price:
            keys["rate", entry.price.value].add(index)
        if identities[index] and entry.quantity:
            keys["hours", entry.quantity.value].add(index)
    return keys, identities


def stemmed(text):
    return re.sub(r"[а-я]+", lambda m: object_stem(m[0]), text)


def tariff_text(text):
    """Между готовыми парами перенос разделяет работы, внутри пары - слова."""
    lines = list(filter(None, map(normalize, TASK_LINE.sub("; ", text).splitlines())))
    for i, (left, right) in enumerate(pairwise(lines)):
        if any(m.end() == len(left) for m in PAIR.finditer(left)) and PAIR.search(right):
            lines[i] += ","
    return " ".join(lines)


def tariff_sections(text):
    """Сохраняем точки внутри пары и отделяем следующую подписанную пару."""
    text = re.sub(
        r"\b(руб|р|ч)\. (?=(?:за|в|по|и)\b|[+×хx*])",
        lambda m: "руб " if m[1] == "р" else m[1] + " ",
        text,
    )
    start = 0
    previous = None
    for token in re.finditer(rf"{PAIR.pattern}|[;!?]|\.\s+", text):
        if not token["qty"]:
            yield text[start : token.start()]
            start = token.end()
            previous = None
            continue
        # После нормализации перенос строки выглядит как один пробел.
        if (
            previous
            and (previous["work"] or token["work"])
            and re.fullmatch(r"[.,+ ]*(?:и +)?", text[previous.end() : token.start()])
        ):
            yield text[start : previous.end()]
            start = token.start()
        previous = token
    yield text[start:]


def cost_clauses(text, label):
    """Разделяем перечисление по границе двух подписанных объёмов."""
    for sentence in tariff_sections(text):
        start = 0
        for join in re.finditer(rf"{PAIR.pattern}|, +| +и +| +\+ +", sentence):
            # Союз внутри подписи между часами и ставкой связывает действия
            # одной работы. Разделять можно только за границей этой пары.
            if join["qty"]:
                continue
            left = sentence[start : join.start()]
            right = sentence[join.end() :]
            if not VOLUME.search(left) or not (volume := VOLUME.search(right)):
                continue
            prefix = right[: volume.start()].strip()
            if (
                prefix
                and not BREAK.search(prefix)
                and (
                    label
                    and label.search(stemmed(prefix))
                    or not PLAN_PREFIX.fullmatch(prefix)
                    and not re.fullmatch(
                        r"(?:из них|в том числе|оплачивается|к оплате) *[:=-]?", prefix
                    )
                )
            ):
                yield left.strip()
                start = join.end()
        yield sentence[start:].strip()


def rates_for(matches):
    for match in matches:
        try:
            yield money(match["price"])
        except ValueError:
            continue


def short_rows(sentence, pair, keys):
    """Сокращать можно конец названия, сохраняя все названные дополнения."""
    caption = pair["work"] or WORK_TIME.sub(" ", sentence[: pair.start()])
    caption = re.sub(r"^(?:на|для|за|по) +", "", caption.strip(" .:=-"))
    if not caption:
        return set()
    prefix = stemmed(caption) + " "
    return {
        i
        for (kind, name), indices in keys.items()
        if kind == "name" and name.startswith(prefix)
        for i in indices
    }


def breakdown(sentence, pairs, keys, indices, total):
    """Полное распределение по разным тарифам без подбора по количеству."""
    if len(pairs) != len(indices) or any(p["work"] for p in pairs) or any(
        not re.fullmatch(r"[ ,+]*(?:и *)?", sentence[a.end() : b.start()])
        for a, b in pairwise(pairs)
    ):
        return
    remaining = set(indices)
    rows = []
    for pair in pairs:
        value = labor_value(sentence, pair)
        rate = next(rates_for([pair]), None)
        candidates = keys.get(("rate", rate), set()) & indices
        if value is None or len(candidates) != 1 or not candidates <= remaining:
            return
        remaining -= candidates
        rows.append((next(iter(candidates)), value, rate))
    if not total or sum(value for _, value, _ in rows) == hours(total["qty"]):
        return rows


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
    # Разбиение PDF на абзацы не должно скрывать вторую пару без связи.
    pairs = (m for p in document.fragments for m in PAIR.finditer(normalize(p.text)))
    multiple = next(islice(pairs, 1, 2), None) is not None
    preceding_hours = None
    for part in document.fragments:
        # У ставки в конце строки может не быть точки перед новой задачей.
        text = tariff_text(part.text)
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
        for sentence in cost_clauses(text, label):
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
            paired = [
                m
                for m in PAIR.finditer(sentence)
                if labor_value(sentence, m) is not None
            ]
            matches = label.finditer(stemmed(sentence)) if label else ()
            candidates = [keys["name", match[0]] for match in matches]
            if not candidates and len(paired) == 1:
                pair = paired[0]
                options = short_rows(sentence, pair, keys)
                if options:
                    same_hours = keys.get(("hours", hours(pair["qty"])), set())
                    if len(options) > 1 or not options <= same_hours:
                        reason = (
                            "сокращённому названию соответствуют несколько работ"
                            if len(options) > 1 else "объём не подтверждает сокращённое название"
                        )
                        yield tuple(sorted(options)), "cost_binding", f"для «{pair[0]}» {reason}", part.id
                        selected = set()
                        continue
                    candidates.append(options)
            if group and "category" in kinds:
                candidates.append(keys.get(("category", group.value), set()))
            if task_rows is not None and (task or candidates):
                candidates.append(task_rows)
            if (
                selected
                and not (candidates or task or group)
                and PAYMENT.match(sentence)
            ):
                candidates.append(selected)
            # Сводка без подписи относится ко всей смете. Подписанная
            # сводка охватывает только одноимённые строки.
            scope = set.intersection(*candidates) if candidates else single
            if paired and not scope and len(candidates) > 1:
                options = set.union(*candidates)
                if len(options) > 1:
                    reason = f"для «{paired[0][0]}» {UNALLOCATED}"
                    yield tuple(sorted(options)), "cost_binding", reason, part.id
                selected = set()
                continue
            total = None
            if len(scope) > 1 and not (task or group or numbered):
                if not candidates:
                    total = SUMMARY.match(sentence)
                elif label and len(candidates) == 1:
                    caption = re.split(r" *[:=-] *", sentence, maxsplit=1)
                    if len(caption) == 2 and label.fullmatch(stemmed(caption[0])):
                        total = SUMMARY.match(caption[1])
            if total and (value := hours(total["qty"])) is not None:
                yield tuple(sorted(scope)), "cost_hours", value, part.id
                selected = set()
                if len(paired) < 2:
                    continue
            # Подписанная справа работа не становится анонимной сводкой
            # или продолжением предыдущей строки из-за совпадения ставки.
            prefix = sentence[: paired[0].start()].strip() if paired else ""
            summary = paired and PLAN_PREFIX.fullmatch(prefix)
            if not candidates and paired and (
                any(p["work"] for p in paired)
                or multiple and len(paired) == 1 and not (summary or task or group or total)
            ):
                if multiple:
                    for pair in paired:
                        yield (), "cost_binding", f"для «{pair[0]}» нет одноимённой позиции сметы", part.id
                selected = set()
                continue
            if len(paired) > 1:
                selected = set()
                if not single_entry and (total or prefix and summary and not candidates):
                    rows = breakdown(sentence, paired, keys, scope, total)
                    if not rows:
                        yield tuple(sorted(scope)), "cost_binding", UNALLOCATED, part.id
                    for index, value, rate in rows or ():
                        yield index, "task_hours", value, part.id
                        yield index, "task_rate", rate, part.id
                elif scope and (summary or candidates):
                    yield (
                        tuple(sorted(scope)),
                        "cost_binding",
                        "неясно, как распределены часы по работам и ставкам",
                        part.id,
                    )
                continue
            if (
                anonymous
                and not group
                and not candidates
                and (summary or WORK_TIME.search(sentence))
            ):
                candidates.append(single)
            if candidates:
                continuation = None
                selected = scope
            elif task or group or not numbered:
                # Только самостоятельное поле может продолжать предыдущую позицию.
                continuation_field = HOUR_FIELD.match(sentence) or RATE.match(sentence)
                if paired:
                    continuation_field = PAIR.match(sentence.strip())
                if task or group or not continuation_field:
                    selected = set()
            rates = list(rates_for([*RATE.finditer(sentence), *paired]))
            if len(selected) > 1 and any(
                labor_value(sentence, m) is not None for m in VOLUME.finditer(sentence)
            ):
                priced = (
                    selected & keys.get(("rate", rates[0]), set())
                    if len(set(rates)) == 1
                    else set()
                )
                # Тариф может уточнить одноимённые строки, но не выбрать
                # одну из разных работ, совпавших по сокращённой подписи.
                if len(priced) == 1 and any(
                    kind == "title" and selected <= rows for (kind, _), rows in keys.items()
                ):
                    selected = priced
                else:
                    reason = f"для «{paired[0][0]}» {UNALLOCATED}" if paired else UNALLOCATED
                    yield tuple(sorted(selected)), "cost_binding", reason, part.id
            if len(selected) != 1:
                if not selected and summary and not candidates and not numbered and len(single) > 1:
                    yield tuple(sorted(single)), "cost_binding", UNALLOCATED, part.id
                continue
            index = next(iter(selected))
            if HOUR_FIELD.search(sentence) or paired or candidates:
                labeled = COUNT_FIELD.search(sentence)
                volumes = (
                    [hours(labeled[1])]
                    if labeled
                    else (
                        labor_value(sentence, match)
                        for match in VOLUME.finditer(sentence)
                    )
                )
                for value in volumes:
                    if value is not None:
                        if BREAK.search(sentence) and not (
                            paired
                            or labeled
                            or re.search(r"\b(?:оплач\w*|к оплате)\b", sentence)
                        ):
                            yield (
                                (index,),
                                "cost_binding",
                                "неясно, входит ли перерыв в оплачиваемые часы",
                                part.id,
                            )
                            continue
                        if part.page is not None and not paired and not RATE.search(sentence):
                            preceding_hours = part, index
                        yield index, "task_hours", value, part.id
            for value in rates:
                if continuation:
                    yield index, "task_rate", value, continuation
                yield index, "task_rate", value, part.id
            if paired:
                selected = set()


def product(quantity, rate):
    with localcontext() as context:
        context.prec = 100
        return round_money(quantity * rate)


def cost_impact(budget, index, code, observations, refs):
    """Пересчёт по первичным данным не является ошибкой умножения в смете."""
    entry = budget.entries[index]
    if not (entry.quantity and entry.price and entry.amount):
        return "", None
    if product(entry.quantity.value, entry.price.value) != entry.amount.value:
        return "", None
    operands = []
    sources = []
    for kind, field in (("task_hours", entry.quantity), ("task_rate", entry.price)):
        values = {
            value: group
            for role in observations.get((index, kind), {}).values()
            for value, group in role.items()
        }
        if len(values) > 1:
            return "", None
        value = next(iter(values), field.value)
        if code == "task_rate" and kind == "task_hours" and value != field.value:
            return "", None  # Пересчёт уже относится к расхождению часов.
        operands.append(value)
        sources.append(values.get(value, field.refs)[0])
    computed = product(*operands)
    delta = entry.amount.value - computed
    refs.extend([*entry.quantity.refs, *entry.price.refs, *entry.amount.refs, *sources])
    message = (
        f" Условный пересчёт при {operands[0]:f} ч по {operands[1]:f} руб./ч даёт "
        f"{show_money(computed)} В смете {show_money(entry.amount.value)}"
    )
    if delta:
        message += f" В смете {'больше' if delta > 0 else 'меньше'} на {show_money(abs(delta))}"
    if (
        budget.total
        and not budget.issues
        and all(
            item.quantity
            and item.price
            and item.amount
            and product(item.quantity.value, item.price.value) == item.amount.value
            for item in budget.entries
        )
        and sum(item.amount.value for item in budget.entries) == budget.total.value
    ):
        message += f" При замене только этой позиции итог составит {show_money(budget.total.value - delta)}"
        refs.extend(budget.total.refs)
    return message, {
        "code": code,
        "label": f"Условная стоимость работы «{entry.name}» (разница = смета минус пересчёт)",
        "operation": "product",
        "operands": [format(value, "f") for value in operands],
        "computed": format(computed, "f"),
        "claimed": format(entry.amount.value, "f"),
        "delta": format(delta, "f"),
        "matches": not delta,
        "sources": [*sources, entry.amount.refs[0]],
    }


def merge_total(result, budget, calculation, message, refs, evidence):
    """Объединяем только сверку того же документа с тем же итогом сметы."""
    if (
        not calculation
        or not budget.total
        or not set(budget.total.refs).intersection(refs)
    ):
        return False
    expected = budget.total.value - Decimal(calculation["delta"])
    for finding in result.findings:
        if finding["code"] not in {
            "contract_total",
            "report_total",
            "budget_report_total",
        }:
            continue
        other = finding.get("calculation")
        if not other or other["operation"] != "equal":
            continue
        sources = other["sources"]
        if not sources or not any(ref.partition(":")[0] in evidence for ref in sources):
            continue
        # У равенства первый источник задаёт расчёт, последний - указанную сумму.
        amounts = Decimal(other["computed"]), Decimal(other["claimed"])
        if sources[0] in budget.total.refs:
            budget_amount, primary_amount = amounts
        elif sources[-1] in budget.total.refs:
            primary_amount, budget_amount = amounts
        else:
            continue
        if budget_amount != budget.total.value or primary_amount != expected:
            continue
        finding["sources"] = list(dict.fromkeys([*finding["sources"], *refs]))
        finding["explanation"] += " " + message
        if result.ocr_refs.intersection(refs):
            finding["confidence"] = "medium"
        return True
    return False


def check_summary(result, budget, indices, by_role, observations, identities):
    entries = [budget.entries[i] for i in indices]
    if budget.issues or not all(e.quantity for e in entries):
        return
    totals = {value for values in by_role.values() for value in values}
    sources = [
        ref for values in by_role.values() for group in values.values() for ref in group
    ]
    refs = [ref for e in entries for ref in e.quantity.refs] + sources
    refs.extend(ref for i in indices for ref in identities[i])
    if len(totals) != 1:
        result.manual(
            "cost_hours",
            "Общие трудозатраты",
            Field(refs=tuple(refs)),
            reason="первичные документы указывают разные общие трудозатраты",
        )
        return
    total = totals.pop()
    expected = sum(e.quantity.value for e in entries)
    message = (
        f"По позициям сметы {expected:f} ч, в первичных документах всего {total:f} ч."
    )
    if total == expected:
        result.compare("cost_hours", "covered", message, refs)
        return
    # Не дублируем невозможность разнести строки отдельным замечанием,
    # когда разница уже доказана для всей группы.
    allocation = observations.get((indices, "cost_binding"), {})
    for reasons in allocation.values():
        if UNALLOCATED in reasons:
            reasons[UNALLOCATED] = [
                ref for ref in reasons[UNALLOCATED] if ref not in sources
            ]
    # Тот же разрыв в итоговых часах подкрепляет уже найденную позицию.
    differences = []
    for i in indices:
        groups = observations.get((i, "task_hours"), {})
        values = {v for group in groups.values() for v in group}
        if len(values) > 1:
            break
        if values and budget.entries[i].quantity.value not in values:
            differences.append((i, values.pop()))
    else:
        if len(differences) == 1:
            index, value = differences[0]
            if value - budget.entries[index].quantity.value == total - expected:
                return index, (message, refs)
    refs.extend(ref for e in entries for ref in e.price.refs)
    if all(e.price for e in entries) and len({e.price.value for e in entries}) == 1:
        message += f" При единой ставке разница составляет {show_money(abs(total - expected) * entries[0].price.value)}"
    result.conflict(
        "cost_hours",
        message + " Распределение по работам и ставкам требует ручной сверки.",
        refs,
        "Сверить распределение оплачиваемых часов по работам и ставкам.",
    )


def full_report_total(document):
    """Явный полный объём работ с денежным сказуемым, без цены отдельной операции."""
    values = {}
    for part in document.fragments:
        # У точки после валюты может быть продолжение с единицей тарифа.
        # Границы предложений определяем до потери регистра.
        for raw in re.split(r"[;!?]|\.\s+(?=[А-ЯЁA-Z])", part.text):
            clause = normalize(raw)
            scope = TOTAL_SCOPE.search(clause)
            if not scope:
                continue
            # Не начинаем повторный разбор с середины числа или после
            # другого числового реквизита.
            number = re.search(r"\d", clause[scope.end():])
            if not number:
                continue
            amount = TOTAL_AMOUNT.match(clause, scope.end() + number.start())
            if not amount:
                continue
            before = clause[: scope.start()].strip()
            between = clause[scope.end() : amount.start()]
            if scope["head"] == "объем" and (
                not PAYMENT.search(clause) or PAYMENT.sub("", before).strip() != "за"
            ):
                continue
            if between.endswith("-") or not TOTAL_PREDICATE.fullmatch(PAYMENT.sub("", between).strip(" :=-")):
                continue
            try:
                price = money(amount["price"])
            except ValueError:
                continue
            if amount["kop"]:
                if re.search(r"[.,]", amount["price"]):
                    continue
                price += Decimal(amount["kop"]) / 100
            values.setdefault(price, []).append(part.id)
    if not values:
        return None
    refs = tuple(dict.fromkeys(ref for group in values.values() for ref in group))
    if len(values) > 1:
        return Field(refs=refs, issue="отчёт содержит разные суммы за полный объём работ")
    return Field(next(iter(values)), refs)


def check_full_total(result, budget, report):
    # Дополняем только пропущенное поле. Готовую сверку или установленную
    # неоднозначность общего итога не заменяем повторным расчётом.
    status = result.checks.get("report_total")
    if not report or status != {"not_applicable": 1}:
        return
    claimed = full_report_total(report)
    if claimed is None:
        return
    if budget.total:
        fields = [budget.total]
        operation = "equal"
    elif budget.total.absent and budget.entries and not budget.issues and all(
        e.quantity and e.price and e.amount
        and product(e.quantity.value, e.price.value) == e.amount.value
        for e in budget.entries
    ):
        fields = [e.amount for e in budget.entries]
        operation = "sum"
    else:
        return
    label = "Итог калькуляции и итог отчёта"
    if claimed.issue:
        result.manual("report_total", label, *fields, claimed, reason=claimed.issue)
    else:
        result.calculate("report_total", label, operation, fields, claimed)
    del status["not_applicable"]


def check_costs(result, budget, documents):
    check_full_total(result, budget, documents.get("report"))
    if not budget.entries or "name" not in budget.columns:
        return
    duplicate_rows(result, budget)
    title = row_cells(budget.title)
    if not any(
        column_role(normalize(title[budget.columns[key]].text))[1] == "hours"
        for key in ("quantity", "price")
        if key in budget.columns
    ):
        return
    keys, identities = row_keys(budget)
    if not keys:
        return
    labels = {"application": "в заявке", "specification": "в ТЗ", "report": "в отчёте"}
    observations = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    changed_rows = defaultdict(set)
    for role in labels:
        if document := documents.get(role):
            for index, code, value, ref in cost_fields(
                document, keys, len(budget.entries) == 1
            ):
                observations[index, code][role][value].append(ref)
                if code in {"task_hours", "task_rate"}:
                    entry = budget.entries[index]
                    expected = entry.quantity if code == "task_hours" else entry.price
                    if expected and value != expected.value:
                        changed_rows[role].add(index)
    summaries = {}
    for index, code in list(observations):
        if code == "cost_hours":
            summary = check_summary(
                result,
                budget,
                index,
                observations.pop((index, code)),
                observations,
                identities,
            )
            if summary:
                summaries[summary[0]] = summary[1]
    for index, code in list(observations):
        if code == "cost_binding":
            values = observations.pop((index, code))
            sources = [
                ref
                for groups in values.values()
                for group in groups.values()
                for ref in group
            ]
            if not sources:
                continue
            reasons = dict.fromkeys(
                reason for groups in values.values() for reason in groups
            )
            reason = ", ".join(reasons)
            if not index:
                result.compare(code, "manual", reason, sources)
                continue
            names = ", ".join(f"«{budget.entries[i].name}»" for i in index)
            result.manual(
                code,
                "Оплачиваемые часы и ставка",
                Field(
                    refs=tuple(sources + [ref for i in index for ref in identities[i]])
                ),
                *(
                    field
                    for i in index
                    for field in (budget.entries[i].quantity, budget.entries[i].price)
                ),
                reason=f"{reason}. Позиции сметы - {names}",
            )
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
            else:
                refs = tuple(ref for group in values.values() for ref in group)
                field = "трудозатраты" if is_hours else "ставки"
                result.manual(
                    "cost_binding",
                    entry.name,
                    expected,
                    Field(refs=refs),
                    reason=f"{labels[role]} для одной позиции указаны разные {field}",
                )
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
            calculation = None
            if not matches:
                message += f" Отклонение от сметы {actual - expected.value:+f} {unit}."
                if is_hours and index in summaries:
                    summary_message, summary_refs = summaries[index]
                    message += " " + summary_message
                    refs.extend(summary_refs)
                detail, calculation = cost_impact(
                    budget, index, code, observations, refs
                )
                message += detail
                refs = list(dict.fromkeys(refs))
                if calculation:
                    result.calculations.append(calculation)
            if merge_previous(
                result, code, anchors, sources, refs, message, matches, calculation
            ):
                continue
            if matches:
                result.compare(code, "covered", message, refs)
            else:
                result.compare(code, "conflict", message, refs)
                # Замена одной позиции объясняет общий итог, только если в
                # том же документе не изменились и другие позиции.
                origins = {role for role in evidence if changed_rows[role] == {index}}
                if merge_total(result, budget, calculation, message, refs, origins):
                    continue
                result.finding(
                    code,
                    "conflict",
                    message,
                    refs,
                    "Сверить трудозатраты и ставку с согласованной сметой.",
                    calculation,
                )


def merge_previous(
    result, code, anchors, sources, refs, message, matches, calculation=None
):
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
                if calculation:
                    finding["calculation"] = calculation
                break
        previous.update(evidence=merged[1:], explanation=message)
        result.reviewed.update(result.parents.get(ref, ref) for ref in refs)
        return True
    return False
