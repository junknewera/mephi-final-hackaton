"""Сверка распознанных слов с независимым серым рендером той же страницы."""

import re
from collections import Counter
from dataclasses import dataclass
from itertools import pairwise


def numeric_lines(text):
    # Сравниваем целые строки с учётом повторов, знаков и разделителей.
    return Counter(
        " ".join(line.casefold().split())
        for line in text.splitlines()
        if re.search(r"\d", line)
    )


def uncontested(rows, conflicts):
    # Совпадение слов может лишь исключить строку из расчёта. Если
    # одинаковых названий несколько, выбывают все. Числа не переносим.
    def words(text):
        return tuple(re.findall(r"[^\W\d_]+", text.casefold()))

    disputed = {words(line) for line in conflicts}
    if () in disputed or not disputed <= {words(row.text) for row in rows}:
        return []
    return [row for row in rows if words(row.text) not in disputed]


def word_groups(tsv):
    groups = {}
    for record in tsv.splitlines():
        fields = record.split("\t", 11)
        if fields[0] != "5":
            continue
        if len(fields) != 12 or not all(
            re.fullmatch(r"\d{1,5}", v) for v in fields[6:10]
        ):
            return {}
        # Разделитель может дать в TSV пробельное слово или целую
        # пустую строку. В TXT им не соответствует ни одного токена.
        if not fields[11].strip():
            continue
        x, y, w, h = map(int, fields[6:10])
        if not w or not h:
            return {}
        try:
            confidence = float(fields[10])
        except ValueError:
            return {}
        key = tuple(fields[1:5])
        groups.setdefault(key, []).append((fields[11], x, x + w, y, y + h, confidence))
    return groups


@dataclass
class RasterCheck:
    complete: bool = False
    # None означает, что отнести штрихи к конкретным строкам невозможно.
    disputed: set[int] | None = None


def _unread_bands(ink, pixels, width, height, paper, edges):
    """Сохраняем даже очень светлый непрерывный штрих, в том числе в один пиксель высотой."""
    for y in range(height):
        start = y * width
        line = ink[start : start + width]
        if 1 not in line:
            continue
        for x, bit in enumerate(line):
            if not bit:
                continue
            i = start + x
            # Изолированная светлая точка или вертикальная кайма
            # с градиентом до штриха. Горизонтальные знаки не фильтруем.
            contrast = abs(paper - pixels[i])
            if (
                contrast <= paper // 16
                and 0 < x < width - 1
                and 0 < y < height - 1
                and not line[x - 1]
                and not line[x + 1]
            ):
                isolated = (
                    1 not in ink[i - width - 1 : i - width + 2]
                    and 1 not in ink[i + width - 1 : i + width + 2]
                )
                if isolated or any(
                    0 <= x + 3 * d < width
                    and paper
                    > pixels[i]
                    >= pixels[i + d]
                    >= pixels[i + 2 * d]
                    >= pixels[i + 3 * d]
                    # На конце вертикальной каймы тёмная часть изгиба
                    # может быть смещена на соседнюю строку растра.
                    and any(
                        ink[i + dy] and paper - pixels[i + dy + 3 * d] > paper // 16
                        for dy in (0, -width, width)
                    )
                    for d in (-1, 1)
                ):
                    continue
                # После масштабирования возможна ещё одна вертикальная
                # кромка через светлый зазор. Требуем параллельный штрих
                # слова и сравниваем контраст с ним. Боковых соседей
                # проверяем до маскирования, чтобы не обрезать минус.
                if (
                    (ink[i - width] or ink[i + width])
                    and pixels[i - 1] == pixels[i + 1] == paper
                    and any(
                        top <= y < bottom
                        and 64 * contrast <= paper - min(pixels[start + a : start + b])
                        for top, bottom, a, b in edges.get(x, ())
                    )
                ):
                    continue
            yield y
            break


def _number_margin(pixels, start, edge, width, paper):
    """Можно ли отнести поле слева от числа к сглаживанию цифры."""
    if pixels[edge] >= paper:
        return False
    # Внешний фон не относится к штриху. Просвет внутри него оставляем.
    while start < edge and pixels[start] == paper:
        start += 1
    margin = pixels[start:edge]
    if all(
        paper >= outer > inner for outer, inner in pairwise(pixels[start : edge + 1])
    ):
        return True
    # На изгибе градиент бывает вертикальным. Нужна связь с цифрой
    # без просвета и более тёмное продолжение, иначе сохраняем знак.
    return max(margin) < paper and any(
        0 <= start + dy
        and edge + dy < len(pixels)
        and max(pixels[start + dy : edge + dy]) < paper
        and min(pixels[start + dy : edge + dy]) < min(margin)
        for dy in (-width, width)
    )


def _broken_digits(text, pixels, stride, box, paper, nonpaper):
    """Ищем лишний знак или пробел внутри слитного числового токена."""
    left, right, top, bottom = box
    strips = [
        pixels[y * stride + left : y * stride + right] for y in range(top, bottom)
    ]
    # Вертикальная проекция ядра штрихов без светлой каймы букв.
    mid = (paper + min(map(min, strips))) // 2
    projection = bytes(min(column) <= mid for column in zip(*strips))
    glyphs = list(re.finditer(rb"\x01+", projection))
    if len(glyphs) > len(text):
        return True
    pitch = (right - left) / len(text)
    if not glyphs:
        return True
    # Слабый знак мог попасть внутрь рамки числа, но не распознаться.
    # Отделённый от ядра цифр горизонтальный штрих не является сглаживанием.
    edge = glyphs[0].start()
    if edge > pitch / 2 and any(
        b"\x01\x01" in row[:edge].translate(nonpaper) for row in strips
    ):
        return True
    if not text.isdecimal():
        return False
    for i, (a, b) in enumerate(pairwise(glyphs), 1):
        # Широкий пробел допустим только на границе группы тысяч.
        if b.start() - a.end() > pitch / 2 and (len(text) - i) % 3:
            return True
    return False


def inspect_raster(pgm, tsv, *, layer=None, headings=()):
    """Проверяем полноту страницы и отдельно целостность каждой строки TXT."""
    return _inspect(pgm, word_groups(tsv), layer, headings, strip_rules=True)


def inspect_cell(pgm, words):
    """Внутри вырезанной ячейки нет линий, которые можно удалить."""
    return _inspect(pgm, {1: words}, None, (), strip_rules=False).complete


def _inspect(pgm, groups, layer, headings, *, strip_rules):
    header = re.match(rb"P5\s+(\d{1,5})\s+(\d{1,5})\s+255\n", pgm)
    if not header:
        return RasterCheck()
    width, height = map(int, header.groups())
    if not groups or not 0 < width <= 1800 or not 0 < height <= 1800:
        return RasterCheck()
    pixels = pgm[header.end() :]
    if len(pixels) != width * height:
        return RasterCheck()
    indices = (
        [i for i, line in enumerate(layer.splitlines(), 1) if line.strip()]
        if layer is not None
        else range(1, len(groups) + 1)
    )
    if len(indices) != len(groups):
        return RasterCheck()
    # Цвет бумаги должен преобладать. Даже очень светлый сплошной фон
    # нельзя превращать в сетку, которая затем сотрёт все символы.
    ((paper, area),) = Counter(pixels).most_common(1)
    if paper < 128 or area * 2 <= len(pixels):
        return RasterCheck()
    raw = pixels.translate(bytes([1]) * paper + bytes(256 - paper))
    core = pixels.translate(bytes([1]) * (paper // 2) + bytes(256 - paper // 2))
    # Необъяснённый штрих может быть и светлее подложки. Сами слова
    # и линии сетки по-прежнему подтверждаем только тёмной краской.
    nonpaper = bytes([1]) * paper + b"\0" + bytes([1]) * (255 - paper)
    ink = bytearray(pixels.translate(nonpaper))
    # Убираем лишь непрерывные длинные линии сетки. Короткий штрих
    # (например, минус) должен остаться видимым.
    axes = ((width, height), (1, width)) if strip_rules else ()
    for step, length in axes:
        rule = re.compile(rb"\x01{%d,}" % max(80, length // 5))
        for i in range(len(ink) // length):
            start = i if step == width else i * length
            for match in rule.finditer(raw[start : start + length * step : step]):
                a, b = match.span()
                # У линии должно быть тёмное непрерывное ядро. Сплошная
                # светлая подложка за строкой такой проверке не отвечает.
                offset = 1 if step == width else width
                # Концы отрезка включают пересечения с поперечными линиями.
                edge = (b - a) // 20
                if not any(
                    0
                    not in core[
                        j * offset + (a + edge) * step : j * offset
                        + (b - edge) * step : step
                    ]
                    for j in range(max(0, i - 2), min(len(ink) // length, i + 3))
                ):
                    continue
                ink[start + a * step : start + b * step : step] = bytes(b - a)
    disputed = set()
    bands = {}
    edges = {}
    padding = 2
    for index, group in zip(indices, groups.values()):
        bands[index] = min(v[3] for v in group), max(v[4] for v in group)
        for text, left, right, top, bottom, confidence in group:
            if right > width or bottom > height:
                return RasterCheck()
            if not any(
                b"\x01" in raw[y * width + left : y * width + right]
                for y in range(top, bottom)
            ):
                # В подтверждённой шапке тире между подписями может
                # соответствовать пустому месту. У чисел такого исключения нет.
                if index not in headings or not re.fullmatch(r"[-—–]+", text):
                    disputed.add(index)
                continue
            if re.search(r"\d", text) and not 80 <= confidence <= 100:
                disputed.add(index)
            if text[:1].isdecimal() and _broken_digits(
                text, pixels, width, (left, right, top, bottom), paper, nonpaper
            ):
                disputed.add(index)
            a, b = max(0, left - padding), min(width, right + padding)
            # Только ближайший столбец за маской и оставленный перед
            # числом зазор. Саму рамку распознанного слова не расширяем.
            for x in range(a - 1, left):
                edges.setdefault(x, []).append(
                    (top, bottom, left, min(right, left + padding + 1))
                )
            edges.setdefault(b, []).append(
                (top, bottom, max(left, right - padding - 1), right)
            )
            for y in range(max(0, top - padding), min(height, bottom + padding)):
                edge = y * width + left
                start = a
                if text[:1].isdecimal() and not _number_margin(
                    pixels, y * width + a, edge, width, paper
                ):
                    start = left
                ink[y * width + start : y * width + b] = bytes(b - start)
    unread = set(_unread_bands(ink, pixels, width, height, paper, edges))
    for index, (top, bottom) in bands.items():
        if not unread.isdisjoint(range(top, bottom)):
            disputed.add(index)
    return RasterCheck(not unread and not disputed, disputed)


def covered(pgm, tsv):
    return inspect_raster(pgm, tsv).complete
