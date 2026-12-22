"""Строки калькуляции с адресами в исходной таблице Word или слое PDF."""

import re
from datetime import date
from itertools import pairwise, product
from math import prod
from xml.etree.ElementTree import Element

from auditor.documents import MAX_FRAGMENTS, WORD, DocumentError, Fragment, parse_number
from auditor.ocr_layout import word_groups
from auditor.rules_budget import (
    ADJUSTMENT,
    CURRENCY,
    HEADERS,
    REFERENCE_COLUMN,
    SCAN_NOTE,
    SERVICE,
    SUBTOTAL,
    SUFFIX,
    TOTAL,
    UNIT_COLUMN,
    TableCell,
    column_role,
    header,
    unit_declarations,
)
from auditor.rules_core import RUBLES, normalize


def _column(index):
    if not 1 <= index <= 18278:  # A..ZZZ, как в адресах ячеек книги.
        raise DocumentError("Неподдерживаемый номер столбца таблицы.")
    letters = ""
    while index:
        index, digit = divmod(index - 1, 26)
        letters = chr(65 + digit) + letters
    return letters


def _number(text):
    # У записи «1,000» две трактовки. Денежное поле должен проверить money().
    if re.search(r"[.,][0-9]{3,}$", text):
        return None
    try:
        return format(parse_number(text), "f")
    except ValueError:
        return None


def _row(prefix, location, index, values, page=None, ocr=False):
    ref = f"{prefix}:r{index}"
    location = f"{location}, строка {index}"
    cells: list[Fragment] = [
        TableCell(
            f"{ref}:{_column(column)}{index}",
            f"{location}, столбец {column}"
            if span == 1
            else f"{location}, столбцы {column}-{column + span - 1}",
            text,
            page=page,
            ocr=ocr,
            number=_number(text) if span == 1 else None,
            span=span,
        )
        for column, text, span in values
        if text
    ]
    return Fragment(
        ref,
        location,
        " | ".join(cell.text for cell in cells),
        page=page,
        ocr=ocr,
        cells=cells,
    )


def _word_text(cell):
    paragraphs = (
        "".join(
            (node.text or "") if node.tag == WORD + "t" else "\n"
            for node in paragraph.iter()
            if node.tag in {WORD + "t", WORD + "tab", WORD + "br", WORD + "cr"}
        ).strip()
        for paragraph in cell.findall(WORD + "p")
    )
    return "\n".join(filter(None, paragraphs))


def _grid_value(node, path, default):
    prop = node.find(path)
    if prop is None:
        return default
    value = prop.get(WORD + "val", "")
    if not re.fullmatch(r"[0-9]{1,5}", value) or int(value) < default:
        raise DocumentError("Некорректная разметка столбцов таблицы Word.")
    return int(value)


def docx_table_rows(table: Element, role: str, table_index: int) -> list[Fragment]:
    """Пустые строки и объединённые ячейки занимают свои места в сетке Word."""
    rows = []
    count = 0
    for index, tr in enumerate(table.findall(WORD + "tr"), 1):
        column = 1 + _grid_value(tr, f"{WORD}trPr/{WORD}gridBefore", 0)
        values = []
        for tc in tr.findall(WORD + "tc"):
            text = _word_text(tc)
            span = _grid_value(tc, f"{WORD}tcPr/{WORD}gridSpan", 1)
            if text:
                count += 1
                if count + len(rows) >= MAX_FRAGMENTS:
                    raise DocumentError("Слишком много ячеек в таблице Word.")
                values.append((column, text, span))
            column += span
        if values:
            rows.append(
                _row(f"{role}:t{table_index}", f"таблица {table_index}", index, values)
            )
    return rows


def _split(line):
    # Явные разделители сохраняют и пустые столбцы. В -layout один пробел
    # может быть внутри названия, суммы или единицы измерения.
    if "|" in line:
        fields = line.strip().removeprefix("|").removesuffix("|").split("|")
        return [field.strip() for field in fields], None
    if "\t" in line:
        return [field.strip() for field in line.split("\t")], None
    runs = list(re.finditer(r"[^ ]+(?: [^ ]+)*", line))
    return [run[0] for run in runs], [run.span() for run in runs]


def _tight_header(line, spans, following):
    # При выравнивании чисел вправо совпадают просветы, а не начала слов.
    _, sample = _split(following)
    if not sample or len(sample) < 4 or not 1 <= len(sample) - len(spans) <= 3:
        return spans
    gaps = [(a[1], b[0]) for a, b in pairwise(spans)]
    choices = []
    for (_, left), (right, _) in pairwise(sample):
        if any(start < right and left < end for start, end in gaps):
            continue
        choices.append(
            [i for i in range(left, min(right, len(line))) if line[i] == " "]
        )
    # Не перебираем произвольные разбиения длинного текста.
    if len(spans) + len(choices) != len(sample) or prod(map(len, choices)) > 64:
        return spans
    candidate = None
    for cuts in product(*choices):
        borders = sorted([*gaps, *((pos, pos + 1) for pos in cuts)])
        starts = [spans[0][0], *(end for _, end in borders)]
        ends = [*(start for start, _ in borders), spans[-1][1]]
        parts = list(zip(starts, ends))
        roles = [column_role(normalize(line[a:b]))[0] for a, b in parts]
        if any(roles.count(key) != 1 for key in ("quantity", "price", "amount")):
            continue
        if any(
            not role or role == "invalid"
            for part, role in zip(parts, roles)
            if part not in spans
        ):
            continue
        if candidate is not None:
            return spans
        candidate = parts
    return candidate or spans


def _aligned(values, spans, layout, width):
    if spans is None or layout is None:
        return (
            values if spans is None and layout is None and len(values) == width else []
        )
    if len(values) > width:
        return []
    if len(values) == width:
        # У соседних столбцов должен быть общий просвет в заголовке и строке.
        for i in range(1, width):
            if max(layout[i - 1][1], spans[i - 1][1]) >= min(layout[i][0], spans[i][0]):
                return []
        return values
    # В разреженной строке (в частности, «Итого») недостаточно порядка
    # значений. Каждое должно перекрывать ровно один столбец заголовка.
    aligned = []
    column = 0
    for (_, field, _), (left, right) in zip(values, spans):
        if column and left < layout[column - 1][1]:
            return []
        while column < width and layout[column][1] <= left:
            column += 1
        first = column
        while column < width and layout[column][0] < right:
            column += 1
        span = column - first
        if not span or (
            span > 1 and not TOTAL.fullmatch(normalize(field).rstrip(":."))
        ):
            return []
        aligned.append((first + 1, field, span))
    return aligned


def _ocr_role(label):
    if REFERENCE_COLUMN.fullmatch(label) or re.fullmatch(r"№ *п */ *п", label):
        return "index"
    if UNIT_COLUMN.fullmatch(label):
        return "unit"
    role, _ = column_role(label)
    if role in HEADERS:
        # Один лишь суффикс «ч» у неизвестной колонки недостаточен.
        base = CURRENCY.sub("", label).strip()
        if re.fullmatch(HEADERS[role], base) or SUFFIX.fullmatch(base):
            return role
        suffix = SUFFIX.search(base)
        if (
            suffix
            and re.fullmatch(HEADERS[role], base[: suffix.start()].strip())
            and not re.fullmatch(HEADERS[role], suffix[0].strip())
        ):
            return role
    return None


def _ocr_plain_text(text):
    # Только связный текст. Поправки, размерности, валюта и масштаб
    # могут менять смысл всей таблицы даже без единой цифры.
    label = normalize(text)
    if not re.fullmatch(r"[а-я]+(?:[,-]? [а-я]+)*[.!]?", label):
        return False
    if SUBTOTAL.search(label) or re.search(
        r"\b(?:валют|рубл|евро|доллар|единиц|тыс|млн|млрд|миллион|миллиард|"
        r"налог|сумм|стоимост|оплат|платеж|итог|скидк|наценк|измерен|"
        r"выражен|приведен|указан|исчислен|масштаб|коэффициент)\w*",
        label,
    ):
        return False
    return all(
        not ADJUSTMENT.match(word) and column_role(word)[0] in {None, "name"}
        for word in re.findall("[а-я]+", label)
    )


def _ocr_heading(line, words, spans):
    # Шум допустим только между подписями. Ни одно слово или число
    # не может исчезнуть из разбиения. Порядок ролей не задан.
    tokens = [
        i
        for i, word in enumerate(words)
        if not re.fullmatch(r"[|¦—–_\-~+=:./\\]+", word[0])
    ]
    if not 4 <= len(tokens) <= 24:
        return None
    runs = dict(pairwise(_ocr_starts(words, spans)))

    def partitions(start, columns):
        if start == len(tokens):
            if "description" in columns:
                if columns.keys() == {"description", "quantity", "price", "amount"}:
                    yield columns
            elif {"name", "quantity", "price", "amount"} <= columns.keys():
                yield columns
            return
        left = tokens[start]
        for end in range(start, min(len(tokens), start + 6)):
            right = tokens[end]
            text = line[words[left].start() : words[right].end()]
            role = _ocr_role(normalize(text))
            # Неизвестная подпись допустима только как одна отдельная
            # текстовая колонка. Её исходное имя проверит infer_names.
            if (
                not role
                and runs.get(left) == right + 1
                and _ocr_plain_text(text)
                and not REFERENCE_COLUMN.search(normalize(text))
                and all(column_role(normalize(w))[0] is None for w in text.split())
            ):
                role = "description"
            if role and role not in columns:
                yield from partitions(end + 1, {**columns, role: (left, right)})

    options = partitions(0, {})
    first = next(options, None)
    return first if next(options, None) is None else None


def _preamble_numbers(line):
    """Сколько числовых полей осталось вне явно оформленных реквизитов."""
    if not re.search(r"\d", line) or SERVICE.fullmatch(normalize(line)):
        return 0

    def calendar_day(match):
        parts = re.split(r"[./-]", match[1])
        if len(parts[0]) != 4:
            parts.reverse()
        try:
            date(*map(int, parts))
        except ValueError:
            return match[0]
        return " "

    # Исключаем только календарную дату и явно обозначенный номер.
    # Остальные цифры той же строки по-прежнему требуют сверки.
    without_date = re.sub(
        r"(?:\bот\s+)?(?<![\w.,])(\d{1,2}([./-])\d{1,2}\2\d{4}|\d{4}-\d{2}-\d{2})"
        r"(?![\w.,])(?:\s*г\.)?",
        calendar_day,
        line,
        count=1,
        flags=re.IGNORECASE,
    )
    rest = re.sub(
        rf"(?:{REFERENCE_COLUMN.pattern}|\bno\.?)\s*:?\s*\d+(?![\w.,])",
        " ",
        without_date,
        count=1,
        flags=re.IGNORECASE,
    )
    # Пробел между разрядами одного числа не разделяет столбцы.
    fields = re.findall(
        r"\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?", rest
    )
    # После последнего реквизита не должно оставаться пояснения:
    # там может быть единица суммы, в том числе неизвестная нам.
    if (
        not fields
        and rest != without_date
        and not re.search(r"\d[\s.)]*$", without_date)
    ):
        return 1
    return len(fields)


def _ocr_lines(lines, tsv):
    if tsv is None:
        return [([index], line, None) for index, line in lines]
    # Привязываем пиксели ко всему исходному слою, а не только к найденным
    # числам. Второй проход никогда не заменяет текст первого.
    groups = word_groups(tsv)
    if len(groups) != len(lines):
        return []
    bands = []
    for (index, line), group in zip(lines, groups.values()):
        if line.split() != [v[0] for v in group]:
            return []
        top, bottom = max(v[3] for v in group), min(v[4] for v in group)
        if 2 * (bottom - top) < min(v[4] - v[3] for v in group):
            return []
        bands.append((top, bottom, [(v[1], v[2]) for v in group], index, line))

    # Tesseract иногда читает по столбцам. Склеивать соседние блоки
    # можно лишь при общей полосе высоты и непересекающихся словах.
    rows = []
    common_end = row_end = height = 0
    for top, bottom, spans, index, line in sorted(bands):
        if top >= row_end:
            rows.append([])
            common_end = row_end = bottom
            height = bottom - top
        else:
            common_end = min(common_end, bottom)
            row_end = max(row_end, bottom)
            height = max(height, bottom - top)
            if 2 * (common_end - top) < height:
                return []
        rows[-1].append((spans, index, line))
    result = []
    for row in rows:
        chunks, indices, texts = zip(*sorted(row))
        spans = [span for chunk in chunks for span in chunk]
        if any(a[1] >= b[0] for a, b in pairwise(spans)):
            return []
        result.append((indices, "\n".join(texts), spans))
    return result


def _ocr_starts(words, boxes):
    # Учитываем боковые поля глифов: пробел в числе может быть чуть шире
    # цифры. Стыки колонок должны оставаться свободными на всех строках.
    yield 0
    for i, (left, right) in enumerate(boxes[1:], 1):
        gap = left - boxes[i - 1][1]
        if gap > 1.5 * (right - left) / len(words[i][0]):
            yield i
    yield len(words)


def _ocr_fields(line, words, boxes, layout, bounds):
    fields = [""] * len(layout)
    for start, end in pairwise(_ocr_starts(words, boxes)):
        left, right = boxes[start][0], boxes[end - 1][1]
        hits = [i for i, (a, b) in enumerate(layout) if a < right and left < b]
        if len(hits) != 1 or fields[hits[0]]:
            return []
        column = hits[0]
        a, b = bounds[column]
        bounds[column] = min(a, left), max(b, right)
        fields[column] = line[words[start].start() : words[end - 1].end()]
    if any(a[1] >= b[0] for a, b in pairwise(bounds)):
        return []
    return fields


def _ocr_complete(data, total):
    name = normalize(data["name"])
    # Размер внутри названия не является дополнительным операндом.
    label = re.sub(r"\b\d+(?:[.,]\d+)? *(?:[кдсм]?м|[kdcm]?m)[²³]?\b", "", name)
    if not SCAN_NOTE.match(name) and (
        not re.search(r"[^\W\d_]", label) or re.search(r"\b\d|[+±-](?:\s|$)", label)
    ):
        return False
    if total:
        if any(data.get(key) for key in ("index", "unit", "price")):
            return False
    else:
        if "index" in data and not data["index"].isdecimal():
            return False
        if "unit" in data and not data["unit"].removesuffix(".").isalpha():
            return False
    for role in ("quantity", "price", "amount"):
        value = data[role]
        if total and role != "amount" and not value:
            continue
        if role != "quantity":
            value = re.sub(rf"\s*{RUBLES}$", "", value, flags=re.IGNORECASE)
        if not value[:1].isdecimal() or _number(value) is None:
            return False
    return True


def _ocr_table(lines, page, tsv):
    rows = []
    layout = []
    bounds = []
    roles = []
    separator = ""
    has_items = False
    inferred = False
    total = False
    for indices, line, boxes in _ocr_lines(lines, tsv):
        index = indices[0]
        disputed = False
        compact = not layout and line.count("|") >= 3
        pattern = r"\S+" if (layout or boxes) and not compact else r"[^\s|¦]+"
        words = list(re.finditer(pattern, line))
        spans = boxes if boxes and not compact else [word.span() for word in words]
        if not layout:
            columns = _ocr_heading(line, words, spans)
            if not columns:
                # Сохраняем объявленную валюту и масштаб перед таблицей.
                parts, _ = _split(line)
                values = [(i, f, 1) for i, f in enumerate(parts, 1)]
                note = _row(
                    f"budget:p{page}", f"стр. {page}", index, values, page, True
                )
                # Вертикальная черта тоже разделяет значения. Нельзя
                # отбросить расход перед повторной шапкой как преамбулу.
                unresolved = _preamble_numbers(line)
                if unresolved >= 2:
                    return []
                if unresolved or any(unit_declarations(note)):
                    note.text = line.strip()
                    if unresolved:
                        # Сохраняем цитату для предупреждения, не присваивая
                        # числу роль в таблице и не оспаривая её шапку.
                        for cell in note.cells:
                            if isinstance(cell, TableCell):
                                cell.disputed = True
                                cell.number = None
                                cell.ocr_lines = tuple(indices)
                    rows.append(note)
                continue
            inferred = "description" in columns
            roles = ["name" if key == "description" else key for key in columns]
            layout = [(spans[a][0], spans[b][1]) for a, b in columns.values()]
            bounds = layout.copy()
            fields = [
                line[words[a].start() : words[b].end()] for a, b in columns.values()
            ]
            if inferred and any(
                SUFFIX.fullmatch(normalize(field))
                and not re.fullmatch(HEADERS[role], normalize(field))
                for role, field in zip(roles, fields)
            ):
                return []
            separator = "|" if "|" in line else "\t"
            if separator not in line or _split(line)[0] != fields:
                separator = ""
        else:
            if re.fullmatch(r"[-:| \t]+", line) and "---" in line:
                continue
            if (
                total
                and len(indices) == 1
                and spans[0][0] < layout[0][1]
                and spans[-1][1] > layout[-1][0]
                and list(_ocr_starts(words, spans)) == [0, len(words)]
                and _ocr_plain_text(line)
            ):
                continue
            marker = SERVICE.fullmatch(normalize(line))
            if marker and not marker["included"] and not re.search(r"\d", line):
                continue
            if separator and separator not in line:
                if has_items:
                    return []
                separator = ""
            if separator:
                fields, _ = _split(line)
            else:
                fields = _ocr_fields(line, words, spans, layout, bounds)
            if total:
                return []
            data = dict(zip(roles, fields)) if len(fields) == len(roles) else {}
            label = (
                data["name"]
                if data
                else re.split(r"\d", line, maxsplit=1)[0].strip(" \t|")
            )
            total = bool(TOTAL.fullmatch(normalize(label).rstrip(":.")))
            if not data or not _ocr_complete(data, total):
                if total and has_items:
                    # Итоговая подпись видна, но операнд не установлен.
                    # Оставляем исходную строку целиком и не достраиваем число.
                    row = _row(
                        f"budget:p{page}",
                        f"стр. {page}",
                        index,
                        [(1, line.strip(), len(roles))],
                        page,
                        True,
                    )
                    rows.append(row)
                    continue
                # У полностью размеченной позиции сохраняем цитаты и ссылки,
                # но не используем ни одно число из сомнительной строки.
                if total or not boxes or not data or not all(data.values()):
                    return []
                disputed = True
            if not total:
                has_items = True
        values = [(i, field, 1) for i, field in enumerate(fields, 1)]
        row = _row(f"budget:p{page}", f"стр. {page}", index, values, page, True)
        for cell in row.cells:
            if isinstance(cell, TableCell):
                cell.ocr_lines = tuple(indices)
                if disputed:
                    cell.disputed = True
                    cell.number = None
        if len(indices) > 1:
            offset = 0
            for cell in row.cells:
                # Не собираем ни подпись, ни число из разных строк OCR.
                if "\n" in cell.text:
                    return []
                offset = line.index(cell.text, offset) + len(cell.text)
                source = indices[line.count("\n", 0, offset)]
                cell.location += f" (строка OCR {source})"
        row.text = line.strip()
        rows.append(row)
    return rows if has_items and (not inferred or total) else []


def pdf_table_rows(
    layer: str, role: str, page: int, ocr: bool = False, *, tsv: str | None = None
) -> list[Fragment]:
    """Разбирает исходные строки страницы до удаления отступов и пустых строк."""
    rows = []
    width = 0
    layout = None
    prefix, location = f"{role}:p{page}", f"стр. {page}"
    lines = [(i, s) for i, s in enumerate(layer.splitlines(), 1) if s.strip()]
    if ocr and role == "budget":
        return _ocr_table(lines, page, tsv)
    for position, (index, line) in enumerate(lines):
        fields, spans = _split(line)
        if not any(fields) or all(re.fullmatch(r":?-{3,}:?", f) for f in fields):
            continue
        if spans and not width and position + 1 < len(lines):
            spans = _tight_header(line, spans, lines[position + 1][1])
            fields = [line[left:right] for left, right in spans]
        values = [(i, field, 1) for i, field in enumerate(fields, 1)]
        row = _row(prefix, location, index, values, page, ocr)
        if {"quantity", "price", "amount"} <= header(row).keys():
            width, layout = len(fields), spans
        elif not any(unit_declarations(row)):
            if not width:
                continue
            aligned = _aligned(values, spans, layout, width)
            # Не отбрасываем неразобранные строки: итог по части таблицы
            # не должен превращаться в подтверждённое расхождение.
            if aligned != values:
                values = aligned or [(1, line.strip(), width)]
                row = _row(prefix, location, index, values, page, ocr)
        row.text = line.strip()
        rows.append(row)
    return rows if width else []
