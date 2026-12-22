"""Чтение замкнутой сетки. Расчёты и исходные ключи здесь недоступны."""

import os
import re
from dataclasses import dataclass

from .documents import DocumentError
from .grid_advice import Advice
from .grid_consensus import _votes, recover_number
from .grid_consensus import lexeme as _lexeme
from .grid_decimal import _decimal_ink, confirm_decimal
from .grid_native import native_decimal, separator_token
from .grid_roles import _ANY, _normalize, _price, _quantity, infer_roles
from .grid_semantics import _dimensions, corroborate
from .grid_total import covers_items, is_table_total
from .ocr_grid import _digits, _grid, _read_cells, _single_line, grid_cells
from .ocr_layout import word_groups
from .ocr_structure import _MODIFIER
from .rules_budget import ADJUSTMENT, SUBTOTAL
from .rules_core import normalize
from .table_formats import _row


@dataclass(frozen=True)
class Reading:
    text: str
    confidence: float


def _reading(records):
    words = [word for line in word_groups(records).values() for word in line]
    return Reading(" ".join(w[0] for w in words), min((w[5] for w in words), default=0))


def _marks_match(image, text):
    return _single_line(image) and _digits(image, text)


def _number(pair, images, observed):
    small, large = pair
    value = _lexeme(small.text)
    if not value or value != _lexeme(large.text):
        return False
    if observed and _lexeme(observed) != value:
        return False
    if not all(0 <= x.confidence <= 100 for x in pair):
        return False
    if max(x.confidence for x in pair) < 80 and not observed:
        return False
    if min(x.confidence for x in pair) < 60:
        return False
    # Визуальный контроль числа штрихов не позволяет принять пропуск
    # знака или разделителя. Два масштаба должны совпасть по содержанию.
    return len(images) == 2 and all(
        _marks_match(image, reading.text)
        for image, reading in zip(images, pair, strict=True)
    )


def _tokens(text):
    return re.sub(r"[.,:;()]+", " ", normalize(text)).split()


def _consistent_labels(text, alternatives):
    expected = _tokens(text)
    return all(
        not tokens or tokens == expected for tokens in map(_tokens, alternatives)
    )


def _label(pair):
    a, b = pair
    return (
        bool(_tokens(a.text))
        and _tokens(a.text) == _tokens(b.text)
        and all(50 <= x.confidence <= 100 for x in pair)
        and any(c.isalpha() for c in a.text)
    )


def _crops(pgm, render):
    cells = grid_cells(pgm, embedded=True)
    if not cells or max(cells)[1] != 4 or max(cells)[0] < 4:
        return None
    other = render()
    large = _grid(other, embedded=True)
    if cells.keys() != large.keys():
        return None
    dims = [list(map(int, image.split(b"\n", 2)[1].split())) for image in (pgm, other)]
    scale = [b / a for a, b in zip(*dims)]
    if scale == [1, 1]:
        return None
    images = {}
    for key, (box, image) in cells.items():
        second, expanded = large[key]
        if bool(image) != bool(expanded) or any(
            abs(a * ratio - b) > 3 for a, b, ratio in zip(box, second, scale * 2)
        ):
            return None
        if image:
            images[0, key] = image
            images[1, key] = expanded
    return cells, images


def _references(cells, tsv, page=1):
    # Текст всей страницы используется для сверки. Конфликтующее число
    # нельзя заменить более удобным чтением из отдельной ячейки.
    groups = word_groups(tsv)
    if not groups or not cells:
        return None
    top_edge = min(box[1] for box, _ in cells.values())
    bottom_edge = max(box[3] for box, _ in cells.values())
    refs = {}
    for index, words in enumerate(groups.values(), 1):
        for text, left, right, top, bottom, _ in words:
            if (
                len(words) == 1
                and text == str(page)
                and (bottom <= top_edge or top >= bottom_edge)
            ):
                continue
            key = next(
                (
                    k
                    for k, ((x, y, u, v), _) in cells.items()
                    if x <= left < right <= u and y <= top < bottom <= v
                ),
                None,
            )
            if key is not None:
                if not cells[key][1] and re.search(r"\d|[+−±–—-]", text):
                    return None
                refs.setdefault(key, []).append((text, index))
            elif (
                re.search(r"\d|[+−±–—]", text)
                or text.strip() == "-"
                or (
                    top < bottom_edge
                    and bottom > top_edge
                    and re.search(r"[\w.,%₽-]", text)
                )
            ):
                # Слово на границе могло ограничивать охват «Итого».
                # Привязывать его или отдельный знак к ближайшей ячейке нельзя.
                return None
    return refs


def _resolve(readings, height, width):
    occupied = [j for j in range(1, width + 1) if (height, j) in readings]
    if len(occupied) != 2 or not all((1, j) in readings for j in range(1, width + 1)):
        return None
    names = [j for j in occupied if _label(readings[height, j])]
    if len(names) != 1:
        return None
    name = names[0]
    amount = next(j for j in occupied if j != name)
    if not all(_label(readings[1, j]) for j in range(1, width + 1)):
        return None
    headings = [readings[1, j][0].text for j in range(1, width + 1)]
    roles = infer_roles(headings, name_col=name - 1, amount_col=amount - 1)
    method = "units"
    if not roles:
        roles = corroborate(headings, name - 1, amount - 1)
        # corroborate также работает без весов и не сообщает источник голоса.
        method = "local"
    if not roles:
        return None
    return roles, name, method


def _recheck(readings, images, refs, name, run, directory, *, conflicts):
    model = os.getenv("AUDIT_NUMERIC_OCR")
    if not model:
        return {}
    # Отдельный проход лишь для неразрешённых чисел на тех же координатах.
    pending = {}
    for key, pair in readings.items():
        if key[0] == 1 or key[1] == name:
            continue
        observed = " ".join(t for t, _ in refs.get(key, ()))
        crops = tuple(images[k, key] for k in (0, 1))
        if _number(pair, crops, observed):
            continue
        if any(
            _lexeme(r.text) and not _marks_match(image, r.text)
            for image, r in zip(crops, pair, strict=True)
        ):
            conflicts.add(key)
            continue
        pending[key] = (pair, observed, crops)
    if not pending or os.getenv("AUDIT_GRID_RECHECK") == "0":
        return {}
    subset = {k: v for k, v in images.items() if k[1] in pending}
    try:
        extra = _read_cells(
            subset, run, directory, "rus+eng", block=False, allow_missing=True
        )
    except (OSError, DocumentError):
        extra = {}
    confirmed = {}
    for key, (pair, observed, crops) in pending.items():
        # При аварии нет результата проверки. Пустое чтение с известным
        # адресом, напротив, означает пропуск текста в конкретном кропе.
        if any((n, key) not in extra for n in (0, 1)):
            conflicts.add(key)
            continue
        alt = tuple(_reading(extra[n, key]) for n in (0, 1))
        # Пропуск запятой у всей страницы проверяется отдельно. Два
        # чтения самих ячеек не вправе расходиться даже в одном знаке.
        if not _votes(r.text for r in (*pair, *alt)):
            conflicts.add(key)
            continue
        text = recover_number(pair, alt, observed, crops, model)
        if text is not None:
            confirmed[key] = text
    return confirmed


def _advice(readings, height, width, votes):
    occupied = [j for j in range(1, width + 1) if (height, j) in readings]
    if len(occupied) != 2 or not all(
        (1, j) in readings and _label(readings[1, j]) for j in range(1, width + 1)
    ):
        return None
    labels = [j for j in occupied if _label(readings[height, j])]
    if len(labels) != 1:
        return None
    name = labels[0]
    amount = next(j for j in occupied if j != name)
    if not all((i, name) in readings for i in range(2, height)):
        return None
    return Advice.accept(
        votes,
        [readings[1, j][0].text for j in range(1, width + 1)],
        name,
        amount,
        readings[height, name][0].text,
        [readings[i, name][0].text for i in range(2, height)],
    )


def read_semantic_grid(
    pgm,
    layer,
    tsv,
    page,
    run,
    directory,
    render,
    *,
    votes=(),
    enlarged=None,
    native=None,
):
    if not tsv or _MODIFIER.search(normalize(layer)):
        return []
    crops = _crops(pgm, render)
    if not crops:
        return []
    cells, images = crops
    refs = _references(cells, tsv, page)
    if refs is None or not images:
        return []
    records = _read_cells(images, run, directory, "rus", block=True, allow_missing=True)
    readings = {
        key: tuple(_reading(records.get((i, key), "")) for i in (0, 1))
        for key in cells
        if (0, key) in images
    }
    if any(
        _MODIFIER.search(normalize(r.text)) for pair in readings.values() for r in pair
    ):
        return []
    height, width = max(cells)
    enlarged_words = {}
    if enlarged:
        large = grid_cells(render(), embedded=True)
        refs2 = _references(large, enlarged, page)
        if refs2 is None:
            return []
        for key, seq in refs2.items():
            enlarged_words[key] = " ".join(t for t, _ in seq)
    native = native or {}

    def context(key):
        return (
            " ".join(t for t, _ in refs.get(key, ())),
            enlarged_words.get(key, ""),
            *(reading.text for reading in native.get(key, ())[1:]),
        )

    if native or enlarged:
        for j in range(1, width + 1):
            key = (1, j)
            pair = readings.get(key)
            if not pair or _label(pair):
                continue
            alternatives = context(key)
            observed = alternatives[0]
            # Дополняем пропуск или низкую уверенность, но не выбираем
            # между разными названиями, размерностями или ставками.
            if not _consistent_labels(pair[0].text, (pair[1].text, *alternatives)):
                continue
            if key in native:
                _, fresh, extra = native[key]
                if all(_label((pair[0], x)) for x in (fresh, extra)) and (
                    min(fresh.confidence, extra.confidence) >= 80
                    or (
                        pair[0].confidence >= 80
                        and _price(_normalize(pair[0].text))
                        and normalize(fresh.text)
                        == normalize(extra.text)
                        == normalize(pair[0].text)
                        and not _price(_normalize(pair[1].text))
                        and re.findall(r"\w+|[/₽%+-]", normalize(pair[1].text))
                        == re.findall(r"\w+|[/₽%+-]", normalize(pair[0].text))
                    )
                ):
                    readings[key] = (pair[0], fresh)
                    continue
            if not (
                observed
                and enlarged
                and pair[0].confidence >= 80
                and normalize(observed) == normalize(pair[0].text)
                and normalize(enlarged_words.get(key, "")) == normalize(observed)
            ):
                continue
            x, y, u, v = large[key][0]
            boxwords = [
                w
                for line in word_groups(enlarged).values()
                for w in line
                if x <= w[1] < w[2] <= u and y <= w[3] < w[4] <= v
            ]
            fresh = Reading(
                enlarged_words[key], min((w[5] for w in boxwords), default=0)
            )
            if _label((pair[0], fresh)):
                readings[key] = (pair[0], fresh)
    suggestion = _advice(readings, height, width, votes) if votes else None
    schema = _resolve(readings, height, width)
    if suggestion and not schema:
        schema = (suggestion.roles, suggestion.roles.index("name") + 1, "qwen")
    if not schema:
        return []
    roles, name, method = schema
    amount = roles.index("amount") + 1
    # Даже два совпавших кропа могут потерять единицу. Все явно
    # прочитанные размерности множителей должны быть совместимы.
    units = _ANY
    for role, parse in (("quantity", _quantity), ("price", _price)):
        key = (1, roles.index(role) + 1)
        for label in (readings[key][0].text, readings[key][1].text, *context(key)):
            label = _normalize(label)
            units &= _dimensions(label)
            units &= parse(label) or _ANY
    if not units:
        return []
    heading = readings[1, name][0].text
    if not _consistent_labels(heading, context((1, name))):
        heading = ""
    # Конфликт в любом чтении ячейки исключает все способы восстановления.
    conflicts = set()
    confirmed = _recheck(
        readings, images, refs, name, run, directory, conflicts=conflicts
    )
    for key, (_, first, second) in native.items():
        if key not in readings or key[0] == 1 or key[1] == name:
            continue
        candidate = confirmed.get(key, readings[key][0].text)
        if _votes([candidate, first.text, second.text]) != _lexeme(candidate):
            conflicts.add(key)
            confirmed.pop(key, None)
    decimals = set()
    original = set()
    if enlarged:
        for key, pair in readings.items():
            if key[0] <= 1 or key[1] == name or key in confirmed or key in conflicts:
                continue
            observed = " ".join(t for t, _ in refs.get(key, ()))
            value = _lexeme(pair[0].text)
            if (
                not observed
                or not value
                or "." not in value
                or value == _lexeme(observed)
            ):
                continue
            if key in native and key in enlarged_words:
                source, first, second = native[key]
                box, image = cells[key]
                x, y, u, v = box
                words = [
                    w
                    for row in word_groups(tsv).values()
                    for w in row
                    if x <= w[1] < w[2] <= u and y <= w[3] < w[4] <= v
                ]
                compact = separator_token(words, box, image, value)
                text = native_decimal(
                    pair,
                    tuple(images[k, key] for k in (0, 1)),
                    compact or observed,
                    enlarged_words[key],
                    source,
                    (first, second),
                    os.getenv("AUDIT_NUMERIC_OCR"),
                )
                if text is not None:
                    confirmed[key] = text
                    original.add(key)
                    continue
                # Отказ посимвольной сверки оригинала нельзя отменить
                # повторным чтением двух рендеров. При пропуске OCR
                # на оригинале всё равно проверяем видимые знаки.
                if source and (
                    all(
                        80 <= r.confidence <= 100 and "," in r.text
                        for r in (first, second)
                    )
                    or not _decimal_ink(source, value)
                ):
                    conflicts.add(key)
                    continue
            if _lexeme(enlarged_words.get(key, "")) != value:
                continue
            text = confirm_decimal(
                pair,
                tuple(images[k, key] for k in (0, 1)),
                observed,
                os.getenv("AUDIT_NUMERIC_OCR"),
            )
            if text is not None:
                confirmed[key] = text
                decimals.add(key)
    rows = []
    complete = True
    for i in range(1, height + 1):
        trusted = True
        grand_total = False
        caption_conflict = False
        values = []
        for j in range(1, width + 1):
            key = (i, j)
            if key not in readings:
                if i < height:
                    return []
                continue
            pair = readings[key]
            text = pair[0].text or pair[1].text
            if i > 1 and j != name:
                observed = " ".join(t for t, _ in refs.get(key, ()))
                if key in conflicts:
                    trusted = False
                elif key in confirmed:
                    text = confirmed[key]
                else:
                    trusted &= _number(pair, [images[k, key] for k in (0, 1)], observed)
            elif i > 1:
                if i < height and (
                    ADJUSTMENT.match(normalize(text)) or SUBTOTAL.match(normalize(text))
                ):
                    return []
                trusted &= _label(pair)
                if i < height:
                    # Усечённое название не доказывает состав итога,
                    # даже если оба чтения ячейки совпадают.
                    complete &= _consistent_labels(text, context(key))
                else:
                    # Часть подписи может попасть в соседнюю пустую ячейку.
                    keys = [(i, col) for col in range(1, width + 1) if col != amount]
                    captions = (
                        " ".join(t for k in keys for t, _ in refs.get(k, ())),
                        " ".join(enlarged_words.get(k, "") for k in keys),
                        *(r.text for r in native.get(key, ())[1:]),
                    )
                    caption_conflict = not _consistent_labels(text, captions)
                    grand_total = (
                        complete
                        and not caption_conflict
                        and all(is_table_total(r.text) for r in pair)
                        and covers_items(
                            text,
                            heading,
                            (readings[n, name][0].text for n in range(2, height)),
                        )
                    )
            if text:
                values.append((j, text, 1))
        if not values:
            return []
        complete &= trusted
        row = _row(f"budget:p{page}", f"стр. {page}, сетка", i, values, page, True)
        for (j, _, _), cell in zip(values, row.cells, strict=True):
            left, top, right, bottom = cells[i, j][0]
            cell.location += f" (пикс. {left},{top} - {right},{bottom})"
            cell.ocr_lines = tuple(dict.fromkeys(n for _, n in refs.get((i, j), ())))
            if (i, j) in confirmed:
                cell.location += ", сверено Tesseract и PP-OCRv5"
            if (i, j) in original:
                cell.location += ", запятая подтверждена по исходному растру"
            if (i, j) in decimals:
                cell.location += ", запятая проверена на увеличенной странице"
            if not trusted:
                cell.number = None
                cell.disputed = True
            if i == 1:
                cell.grid_role = roles[j - 1]
                cell.grid_method = method
            elif i == height and j == name:
                # Противоречие в подписи не стирает проверенное число.
                cell.disputed |= caption_conflict
                cell.grid_role = "grand_total" if trusted and grand_total else "footer"
        rows.append(row)
    return rows if any(not row.cells[0].disputed for row in rows[1:-1]) else []
