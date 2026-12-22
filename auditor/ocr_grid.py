"""Закрытая сетка одной калькуляции. Независимое чтение исходных ячеек."""

import logging
import re
from collections import Counter
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory

from .ocr_layout import inspect_cell, word_groups
from .rules_budget import TOTAL, UNIT, TableCell
from .rules_core import normalize
from .table_formats import _ocr_complete, _ocr_role, _row


def _extent(lines, paper):
    occupied = [i for i, line in enumerate(lines) if line.strip(paper)]
    return (occupied[0], occupied[-1] + 1) if occupied else (0, 0)


def _rules(lines, span, paper, strict):
    """Линия должна пересекать всю таблицу, кроме торцов внешней рамки."""
    a, b = span
    edge = (b - a) // 20
    if not edge:
        return []
    lightest = [max(line[a + edge : b - edge]) for line in lines]
    mask = bytes(v < paper for v in lightest)
    bands = [m.span() for m in re.finditer(rb"\x01+", mask)]
    if strict:
        # После растеризации край рамки может занимать долю пикселя.
        # Внутренние границы обязаны быть тёмными. Допускаем один светлый
        # внешний край, непрерывный на обоих масштабах вплоть до пересечений.
        weak = [n for n, (i, j) in enumerate(bands) if min(lightest[i:j]) >= paper // 2]
        if len(weak) > 1 or (weak and weak[0] not in (0, len(bands) - 1)):
            return []
        if weak:
            start, end = bands[weak[0]]
            if 16 * (paper - min(lightest[start:end])) < paper:
                return []
    return bands


def _gaps(lines, bands, cross, paper):
    # Проверяем также концы линий между крайними пересечениями.
    start, end = cross[0][1], cross[-1][0]
    thickness = max(b - a for a, b in bands)
    if start >= end or any(
        max(lines[i][start:end]) >= paper for a, b in bands for i in range(a, b)
    ):
        return []
    gaps = [(a, b) for (_, a), (b, _) in pairwise(bands)]
    return gaps if all(b - a >= max(12, 4 * thickness) for a, b in gaps) else []


def _span(lines, paper):
    # A closed grid has several long straight strokes with the same endpoints.
    # Work in page coordinates so source links never move with the crop.
    mask = b"\1" * paper + b"\0" * (256 - paper)
    runs = Counter(
        m.span()
        for line in lines
        for m in re.finditer(rb"\x01{80,}", line.translate(mask))
    )
    spans = [span for span, n in runs.items() if n >= 3]
    if not spans:
        return (0, 0)
    return max(spans, key=lambda ab: ab[1] - ab[0])


def _grid(pgm, *, strict=True, embedded=False):
    head = re.match(rb"P5\s+(\d{1,5})\s+(\d{1,5})\s+255\n", pgm)
    if not head:
        return {}
    w, h = map(int, head.groups())
    pixels = pgm[head.end() :]
    if not (0 < w <= 2400 and 0 < h <= 2400 and len(pixels) == w * h):
        return {}
    ((paper, area),) = Counter(pixels).most_common(1)
    if paper < 128 or area * 2 <= len(pixels):
        return {}
    white = bytes([paper])
    rows = [pixels[i : i + w] for i in range(0, len(pixels), w)]
    cols = [pixels[i::w] for i in range(w)]
    if embedded:
        x, y = _span(rows, paper), _span(cols, paper)
        if not x[1] or not y[1]:
            return {}
    else:
        x = _extent(cols, white)
        y = _extent(rows, white)
    xs, ys = _rules(cols, y, paper, strict), _rules(rows, x, paper, strict)
    if not (5 <= len(xs) <= 7 and 4 <= len(ys) <= 26):
        return {}
    # Никогда не теряем внешние подписи, валюту или отдельные позиции.
    if (xs[0][0], xs[-1][1]) != x or (ys[0][0], ys[-1][1]) != y:
        return {}
    across = _gaps(cols, xs, ys, paper)
    down = _gaps(rows, ys, xs, paper)
    cells = {}
    for i, (top, bottom) in enumerate(down, 1):
        for j, (left, right) in enumerate(across, 1):
            strips = [line[left:right] for line in rows[top:bottom]]
            # A long caption may touch a vertical rule. Only in a cropped
            # header, re-read it at both scales. Numeric cells remain sealed.
            if (
                strips[0].strip(white)
                or strips[-1].strip(white)
                or (
                    not (embedded and i == 1)
                    and any(s[0] != paper or s[-1] != paper for s in strips)
                )
            ):
                return {}
            data = b"".join(strips)
            box = left, top, right, bottom
            header = b"P5\n%d %d\n255\n" % (right - left, bottom - top)
            cells[i, j] = box, header + data if data.strip(white) else b""
    return cells


def _page_words(cells, layer, tsv, *, embedded=False):
    # Страница может не найти число вообще. Явное противоречие, знак
    # либо число без однозначного адреса исключают автоматическую сверку.
    groups = word_groups(tsv or "")
    lines = [(i, s.split()) for i, s in enumerate(layer.splitlines(), 1) if s.strip()]
    relevant = re.compile(r"\d|[+−±–—-]")
    if len(lines) != len(groups):
        return None
    assigned = {}
    top_edge = min(box[1] for box, _ in cells.values())
    bottom_edge = max(box[3] for box, _ in cells.values())
    for (index, tokens), group in zip(lines, groups.values()):
        if tokens != [v[0] for v in group]:
            return None
        for text, left, right, top, bottom, confidence in group:
            if embedded and (bottom <= top_edge or top >= bottom_edge):
                continue
            key = next(
                (
                    k
                    for k, ((x, y, u, v), _) in cells.items()
                    if x <= left < right <= u and y <= top < bottom <= v
                ),
                None,
            )
            # Цифра в смешанной подписи требует отдельного чтения шапки.
            label = key and key[0] == 1 and re.search(r"[^\W\d_]", text)
            # Уточнение подписи на границе или в пустой ячейке нельзя
            # молча отбросить при последующем чтении отдельных ячеек.
            if (
                top < bottom_edge
                and bottom > top_edge
                and (not key or not cells[key][1])
                and re.search(r"[\w%₽$€/]", text)
            ):
                return None
            if (
                relevant.search(text)
                and not label
                and (not key or not cells[key][1] or not 80 <= confidence <= 100)
            ):
                return None
            if key:
                assigned.setdefault(key, []).append((text, index))
    return assigned


def _cross(data, width, left, top, size, height):
    # У плюса две перекладины через центр, углы пусты. При округлении
    # растровая ширина бывает чуть меньше высоты, как у цифры.
    if min(size, height) < 3 or 2 * size < height:
        return False
    for y in range(height // 3):
        for row in (top + y, top + height - 1 - y):
            start = row * width + left
            line = data[start : start + size]
            if 2 * min(line[: size // 3] + line[-(size // 3) :]) < data[0]:
                return False
    return True


def _symbol_shapes(data, width, boxes, count, symbols):
    # При повторном подтверждении целого соприкасающиеся цифры могут
    # образовать одно ядро. Отдельные знаки всё равно должны быть цифрами.
    if not boxes or (symbols is not None and len(boxes) != len(symbols)):
        return False
    boxes.sort()
    digits = [
        box for i, box in enumerate(boxes) if symbols is None or symbols[i].isdecimal()
    ]
    if not digits:
        return False
    top = min(box[1] for box in digits)
    base = max(box[2] for box in digits)
    height = base - top
    max_joined = 1 + count - len(boxes)
    for left, y, end, size in digits:
        h = end - y
        if h < 3 or 3 * h < 2 * height or size >= h * max_joined:
            return False
        if _cross(data, width, left, y, size, h):
            return False
    if symbols is None:
        return True
    for mark in re.finditer(r"(?<=\d)[.,](?=\d)", symbols):
        _, y, end, size = boxes[mark.start()]
        h = end - y
        # Точка может быть однопиксельной, хвост запятой уходит ниже строки.
        if not (
            2 * h <= height
            and size <= h + 1
            and 3 * size <= height
            and top + height // 2 <= y < base <= end + 1
        ):
            return False
    return True


def _components(data, width, paper, count, *, symbols=None):
    """Отдельный знак может оказаться прямо под штрихом цифры."""

    # Рамка ячейки пуста. Собственная точка шрифта в замкнутой
    # полости не принадлежит внешнему контуру глифа.
    def enclosed(start):
        if not any(2 * v < paper for v in data[start % width : start : width]):
            return False
        seen = {start - width}
        stack = list(seen)
        while stack:
            i = stack.pop()
            if i < width or i >= len(data) - width or i % width in (0, width - 1):
                return False
            for j in (i - width, i + width, i - 1, i + 1):
                if j not in seen and 2 * data[j] >= paper:
                    seen.add(j)
                    stack.append(j)
        return True

    steps = (-width - 1, -width, -width + 1, -1, 1, width - 1, width, width + 1)
    boxes = []
    for strict in (True, False):
        table = bytes(2 * v < paper if strict else v != paper for v in range(256))
        ink = bytearray(data.translate(table))
        start = 0
        while (start := ink.find(1, start)) >= 0:
            # Считаем внешние ядра один раз. С каймой проверяем лишь наличие ядра.
            external = strict and not enclosed(start)
            if external and len(boxes) >= count:
                return False
            left = right = start % width
            last = start
            ink[start] = 0
            stack = [start]
            core = False
            while stack:
                i = stack.pop()
                core |= 2 * data[i] < paper
                if external:
                    x = i % width
                    left, right = min(left, x), max(right, x)
                    last = max(last, i)
                for step in steps:
                    j = i + step
                    if ink[j]:
                        ink[j] = 0
                        stack.append(j)
            if not core:
                return False
            if external:
                top, end, size = start // width, last // width + 1, right - left + 1
                boxes.append((left, top, end, size))
    return _symbol_shapes(data, width, boxes, count, symbols)


def _digits(image, text):
    """Все знаки числа должны иметь раздельные тёмные ядра без лишних штрихов."""
    _, dims, _, data = image.split(b"\n", 3)
    w = int(dims.split()[0])
    paper = data[0]
    projection = [data[i::w] for i in range(w)]
    ink = bytes(bool(c.strip(bytes([paper]))) for c in projection)
    dark = bytes(2 * min(c) < paper for c in projection)
    outer = list(re.finditer(rb"\x01+", ink))
    core = list(re.finditer(rb"\x01+", dark))
    symbols = re.sub(r"[ \u00a0\u202f]", "", text)
    if len(core) != len(symbols) or any(
        not any(a.start() <= b.start() < b.end() <= a.end() for b in core)
        for a in outer
    ):
        return False
    # Кайма соседних цифр может соприкасаться. Ограничиваем её двумя
    # пикселями у ядра, в том числе на изгибе штриха. Отдельная полоса
    # без ядра уже исключена проверкой проекций.
    for x, bit in enumerate(ink):
        if not bit or dark[x]:
            continue
        for y, pixel in enumerate(projection[x]):
            if pixel == paper:
                continue
            if pixel > paper or not any(
                dark[j] and min(projection[j][max(0, y - 2) : y + 3]) < pixel
                for j in range(max(0, x - 2), min(w, x + 3))
            ):
                return False
    return _components(data, w, paper, len(core), symbols=symbols)


def _read_cells(
    images, run, directory, language="rus+eng", *, block=False, allow_missing=False
):
    # Один последовательный запуск. Номер страницы TSV задаёт исходный
    # прямоугольник даже при пропуске одной из картинок распознавателем.
    with TemporaryDirectory(dir=directory) as tmp:
        paths = []
        for i, image in enumerate(images.values()):
            path = Path(tmp) / f"{i}.pgm"
            path.write_bytes(image)
            paths.append(str(path))
        names = Path(tmp) / "cells.txt"
        names.write_text("\n".join(paths) + "\n", encoding="utf-8")
        tsv = run(
            "tesseract",
            str(names),
            "stdout",
            "-l",
            language,
            "--psm",
            "6" if block else "7",
            "tsv",
        )
    pages = {}
    for record in tsv.splitlines():
        if record.startswith("5\t"):
            pages.setdefault(record.split("\t", 2)[1], []).append(record)
    expected = {str(i) for i in range(1, len(images) + 1)}
    if not pages.keys() <= expected or (not allow_missing and pages.keys() != expected):
        return {}
    return {key: "\n".join(pages.get(str(i), [])) for i, key in enumerate(images, 1)}


def _single_line(image):
    _, dims, _, data = image.split(b"\n", 3)
    w = int(dims.split()[0])
    paper = bytes([data[0]])
    occupied = bytes(bool(data[i : i + w].strip(paper)) for i in range(0, len(data), w))
    return re.fullmatch(rb"\x00*\x01+\x00*", occupied) is not None


def _read_field(image, records, *, multiline=False, description=False):
    groups = word_groups(records)
    if multiline and 1 < len(groups) <= 3:
        words = [w for g in groups.values() for w in g]
        text = " ".join(w[0] for w in words)
        if (
            (description or _ocr_role(normalize(text)))
            and all(w[5] >= 70 for w in words)
            and not re.search(r"\d", text)
            and inspect_cell(image, words)
        ):
            return text
        return None
    if len(groups) != 1:
        return None
    group = next(iter(groups.values()))
    if any(
        not 0 <= v[5] <= 100 or any(c.isdigit() for c in v[0]) and v[5] < 80
        for v in group
    ) or any(
        a[2] >= b[1] or max(a[3], b[3]) >= min(a[4], b[4]) for a, b in pairwise(group)
    ):
        return None
    if not inspect_cell(image, group):
        return None
    text = " ".join(v[0] for v in group)
    if re.search(r"\d", text) and not _digits(image, text):
        return None
    return text


def _confirmed_number(images, records, key, small, large, confirm):
    # No majority vote. One render must pass all checks, the raw digits of
    # the other must match exactly, and the independent OCR can only veto.
    text = small or large
    scale = 0 if large else 1
    alt = images[scale, key]
    groups = word_groups(records.get((scale, key), ""))
    if len(groups) != 1 or not re.fullmatch(r"[0-9]+", text):
        return False
    group = next(iter(groups.values()))
    if len(group) != 1 or group[0][0] != text or not 80 <= group[0][5] <= 100:
        return False
    if not _digits(alt, text):
        # If adjacent digits touch, still require every ink component to
        # belong to a real glyph. A faint extra mark cannot be ignored.
        _, dims, _, body = alt.split(b"\n", 3)
        width = int(dims.split()[0])
        if not inspect_cell(alt, group) or not _components(
            body, width, body[0], len(text)
        ):
            return False
    return confirm(alt, text)


def grid_cells(pgm, *, embedded=False):
    return _grid(pgm, strict=False, embedded=embedded)


def _label_tokens(text):
    return re.sub(r"""[.,:;!?…«»„“”‘’"']""", " ", normalize(text)).split()


def _retains_words(source, value, *, header):
    # Страница может пропустить слово. Каждое найденное слово должно
    # сохраниться в той же ячейке и в том же порядке, включая ограничения.
    observed, local = _label_tokens(source), _label_tokens(value)
    remaining = iter(local)
    if all(word in remaining for word in observed):
        return True
    # После перечитывания шапки допускаем одиночное искажённое слово
    # со смешением алфавитов. Дополнительные слова и единицы не удаляем.
    if (
        header
        and len(observed) == len(local) == 1
        and re.fullmatch(r"[а-я]{4,}", local[0])
    ):
        word = observed[0].translate(str.maketrans("aceopxy", "асеорху"))
        if word != observed[0] and re.fullmatch(r"[а-я]*\d[а-я]*", word):
            return bool(re.fullmatch(re.sub(r"\d", ".", word), local[0]))
    return False


def read_grid(
    pgm,
    layer,
    tsv,
    page,
    run,
    directory,
    render,
    *,
    cells=None,
    partial=False,
    embedded=False,
    confirm=None,
):
    # На исходном масштабе тонкий контур может быть серым. Требуем
    # непрерывность и совпадение всех границ с тёмной сеткой второго рендера.
    if cells is None:
        cells = grid_cells(pgm)
    if not cells:
        return []
    words = _page_words(cells, layer, tsv, embedded=embedded)
    if words is None:
        return []
    large = render()
    second = _grid(large, embedded=embedded)
    if cells.keys() != second.keys():
        return []
    w, h = map(int, pgm.split(b"\n", 2)[1].split())
    u, v = map(int, large.split(b"\n", 2)[1].split())
    if max(u, v) == max(w, h):
        return []
    images = {}
    multi = False
    wrapped = set()
    for key, (box, image) in cells.items():
        other, expanded = second[key]
        if bool(image) != bool(expanded) or any(
            abs(a * ratio - b) > 3
            for a, b, ratio in zip(box, other, (u / w, v / h, u / w, v / h))
        ):
            return []
        if image:
            if not _single_line(image) or not _single_line(expanded):
                if not partial:
                    return []
                if key[0] == 1:
                    multi = True
                else:
                    wrapped.add(key)
            images[0, key] = image
            images[1, key] = expanded
    if not images:
        return []
    if partial:
        local = _read_cells(images, run, directory, allow_missing=True)
        if wrapped:
            long_labels = {k: v for k, v in images.items() if k[1] in wrapped}
            local.update(
                _read_cells(
                    long_labels, run, directory, "rus", block=True, allow_missing=True
                )
            )
    else:
        local = _read_cells(images, run, directory)
    fields = dict.fromkeys(cells, "")
    disputed = set()

    def read_pair(key, records, roles):
        small, large = (
            _read_field(
                images[scale, key],
                records.get((scale, key), ""),
                multiline=(multi and key[0] == 1) or key in wrapped,
                description=key in wrapped,
            )
            for scale in (0, 1)
        )
        if key[0] == 1:
            roles.update(_ocr_role(normalize(v)) for v in (small, large) if v)
        if small and small == large:
            return small
        if (
            key[0] != 1
            and partial
            and confirm
            and (small or large)
            and not (small and large)
            and _confirmed_number(images, records, key, small, large, confirm)
        ):
            return small or large
        if key[0] != 1 or not small or not large or not _ocr_role(normalize(small)):
            return None

        # В заголовке различия типографской пунктуации не меняют роль.
        return small if _label_tokens(small) == _label_tokens(large) else None

    russian = None
    for key in fields:
        if (0, key) not in images:
            continue
        source = " ".join(s for s, _ in words.get(key, ()))
        roles = set()
        value = read_pair(key, local, roles)
        if key in wrapped and _ocr_role(normalize(fields[1, key[1]])) != "name":
            value = None
        if key[0] == 1:
            role = _ocr_role(normalize(source)) if source else None
            roles.add(role)
            if (
                multi
                or (source and not role)
                or not value
                or not _ocr_role(normalize(value))
            ):
                # Только сомнительная шапка. Нельзя переопределить уже
                # установленную роль ни на одном из двух масштабов.
                if russian is None:
                    labels = {k: img for k, img in images.items() if k[1][0] == 1}
                    russian = _read_cells(labels, run, directory, "rus", block=multi)
                value = read_pair(key, russian, roles)
            if len(roles - {None}) != 1:
                return []
        conflict = source != value and any(
            re.search(r"\d|[+−±–—-]", s)
            and (key[0] != 1 or not re.search(r"[^\W\d_]", s))
            for s in source.split()
        )
        if (
            not value
            or conflict
            or (source and not _retains_words(source, value, header=key[0] == 1))
        ):
            if key[0] == 1 or not partial:
                return []
            disputed.add(key[0])
            if (
                source
                and value
                and key[0] == max(cells)[0]
                and _ocr_role(normalize(fields[1, key[1]])) == "name"
                and TOTAL.fullmatch(normalize(value).rstrip(":."))
                and TOTAL.match(normalize(source))
            ):
                # Сохраняем ограничение итога для пояснения, без признания суммы.
                fields[key] = source
            continue
        fields[key] = value
    return _rows(fields, cells, words, page, disputed=disputed, partial=partial)


def _rows(fields, cells, words, page, *, disputed=None, partial=False):
    disputed = set(disputed or ())
    height, width = max(cells)
    columns = range(1, width + 1)
    roles = [_ocr_role(normalize(fields[1, j])) for j in columns]
    if (
        None in roles
        or len(set(roles)) != width
        or not {"name", "quantity", "price", "amount"} <= set(roles)
    ):
        return []
    rows = []
    for i in range(1, height + 1):
        values = [fields[i, j] for j in columns]
        if i > 1 and i not in disputed:
            data = dict(zip(roles, values))
            total = bool(TOTAL.fullmatch(normalize(data["name"]).rstrip(":.")))
            if total and i != height:
                return []
            if (
                total != (i == height)
                or not _ocr_complete(data, total)
                or data.get("unit")
                and not re.fullmatch(UNIT, normalize(data["unit"]))
            ):
                if not partial:
                    return []
                disputed.add(i)
        if i in disputed and not any(values):
            # Preserve the physical row without inventing cell contents.
            return []
        row = _row(
            f"budget:p{page}",
            f"стр. {page}, сетка",
            i,
            [(j, fields[i, j], 1) for j in columns],
            page,
            True,
        )
        for j, cell in zip((j for j in columns if fields[i, j]), row.cells):
            x, y, r, b = cells[i, j][0]
            cell.location += f" (пикс. {x},{y} - {r},{b})"
            if isinstance(cell, TableCell):
                if i in disputed:
                    cell.disputed = True
                    cell.number = None
                cell.ocr_lines = tuple(
                    dict.fromkeys(line for _, line in words.get((i, j), ()))
                )
        rows.append(row)
    return rows


def verifier_for(path):
    def confirm(image, expected):
        try:
            from .ocr_reader import read_number

            text, score = read_number(path, image)
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).warning(
                "Второй OCR недоступен. Число не подтверждено."
            )
            return False
        return text == expected and 0.95 <= score <= 1.0

    return confirm


def read_embedded(gray, page, layer, tsv, run, directory, render, read_tsv, confirm):
    from .ocr_structure import _MODIFIER

    cells = grid_cells(gray, embedded=True)
    if not cells:
        return []
    # Notes outside the grid may change the scale of every number.
    observed = word_groups(read_tsv())
    if (
        not layer.strip()
        or not observed
        or _MODIFIER.search(normalize(layer))
        or any(
            _MODIFIER.search(normalize(" ".join(w[0] for w in group)))
            for group in observed.values()
        )
    ):
        return []
    return read_grid(
        gray,
        layer,
        tsv,
        page,
        run,
        directory,
        render,
        cells=cells,
        partial=True,
        embedded=True,
        confirm=confirm,
    )
