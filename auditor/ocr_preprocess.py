"""Дополнительные локальные чтения спорных ячеек одностраничной сметы."""

import os
import re
from collections import Counter
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from . import documents, ocr_grid
from . import grid_recovery as grid
from .grid_consensus import _votes, lexeme
from .ocr_grid import grid_cells
from .ocr_layout import word_groups
from .rules_budget import row_cells
from .rules_core import normalize
from .table_formats import _ocr_role


def _read_batches_once(run):
    # _read_cells создаёт новый временный список файлов при каждом проходе.
    # В пределах одной сетки сохраняем первое показание, в том числе для
    # _recheck. Номер страницы TSV зависит от порядка изображений в списке.
    results = {}

    def execute(*args):
        if (
            len(args) < 4
            or args[0] != "tesseract"
            or args[2] != "stdout"
            or args[-1] != "tsv"
            or Path(args[1]).name != "cells.txt"
        ):
            return run(*args)
        paths = Path(args[1]).read_text(encoding="utf-8").splitlines()
        key = args[2:], tuple(sha256(Path(p).read_bytes()).digest() for p in paths)
        if key not in results:
            results[key] = None
            results[key] = run(*args)
        if results[key] is None:
            raise documents.DocumentError("Не удалось прочитать ячейки таблицы.")
        return results[key]

    return execute


def _original(path, work, run):
    # До распаковки ограничиваем размер тем же пределом, что и у сетки.
    listing = run("pdfimages", "-list", str(path)).strip().splitlines()[2:]
    if len(listing) != 1:
        return None
    meta = re.match(r"\s*1\s+\d+\s+image\s+(\d{1,5})\s+(\d{1,5})\b", listing[0])
    if not meta or not all(0 < int(n) <= 2400 for n in meta.groups()):
        return None
    run("pdfimages", str(path), str(work / "raw"))
    files = list(work.glob("raw-*"))
    if len(files) != 1 or files[0].stat().st_size > 32_000_000:
        return None
    image = files[0].read_bytes()
    head = re.match(rb"P([56])\n(\d{1,5}) (\d{1,5})\n255\n", image)
    if not head or tuple(map(int, head.groups()[1:])) != tuple(map(int, meta.groups())):
        return None
    if head[1] == b"6":
        pixels = image[head.end() :]
        if not pixels[::3] == pixels[1::3] == pixels[2::3]:
            return None
        image = b"P5" + image[2 : head.end()] + pixels[::3]
    return image


def _native_read(path, pgm, cells, run):
    with TemporaryDirectory(dir=path.parent) as tmp:
        work = Path(tmp)
        original = _original(path, work, run)
        if not original:
            return {}
        native = grid_cells(original, embedded=True)
        if native.keys() != cells.keys():
            return {}
        w, h = map(int, pgm.split(b"\n", 2)[1].split())
        u, v = map(int, original.split(b"\n", 2)[1].split())
        scale = (u / w, v / h) * 2
        for key, (box, image) in cells.items():
            other, crop = native[key]
            if bool(image) != bool(crop) or any(
                abs(a * ratio - b) > 3 for a, b, ratio in zip(box, other, scale)
            ):
                return {}
        pics = {k: pic for k, (_, pic) in native.items() if pic}
        primary = grid._read_cells(
            pics, run, work, "rus", block=True, allow_missing=True
        )
        other = grid._read_cells(pics, run, work, "rus+eng", allow_missing=True)
        return {
            k: (pic, grid._reading(primary.get(k, "")), grid._reading(other.get(k, "")))
            for k, pic in pics.items()
        }


def _conflict(records, cells, refs):
    for key in cells:
        if (0, key) not in records:
            continue
        pair = tuple(grid._reading(records.get((n, key), "")) for n in (0, 1))
        if key[0] == 1:
            if not grid._label(pair):
                return True
        elif key in refs:
            observed = " ".join(t for t, _ in refs[key])
            value = lexeme(pair[0].text)
            if value and value != lexeme(observed):
                return True
    return False


def _caption(cells, tsv):
    top = min(box[1] for box, _ in cells.values())
    bottom = max(box[3] for box, _ in cells.values())
    return any(
        (b <= top or y >= bottom) and re.search(r"[^\W\d_]{2}", text)
        for line in word_groups(tsv).values()
        for text, _, _, y, b, _ in line
    )


def _clean_margins(pgm):
    # Встроенный детектор разрешает касание шапки и рамки. Даже в этом
    # случае за внешними линиями отдельной сетки не должно быть штрихов.
    if not pgm.startswith(b"P5\n"):
        return False
    _, dims, _, pixels = pgm.split(b"\n", 3)
    width = int(dims.split()[0])
    paper = Counter(pixels).most_common(1)[0][0]
    white = bytes([paper])
    rows = [pixels[i : i + width] for i in range(0, len(pixels), width)]
    cols = [pixels[i::width] for i in range(width)]
    return ocr_grid._extent(rows, white) == ocr_grid._span(
        cols, paper
    ) and ocr_grid._extent(cols, white) == ocr_grid._span(rows, paper)


def _plain_grid(args, cells, images, *, strict_attempted):
    _, layer, tsv, _, run, directory, _ = args
    refs = ocr_grid._page_words(cells, layer, tsv)
    keys = {key for key, (_, image) in cells.items() if image}
    if not refs or refs.keys() != keys:
        return []
    # _page_words сверил строки TXT и TSV и назначил слову не более
    # одной ячейки. Даже одно слово за рамкой запрещает восстановление.
    if sum(map(len, refs.values())) != len(layer.split()):
        return []
    # Разные ячейки могут чередоваться в OCR. Внутри каждой порядок
    # слов должен совпадать с обоими чтениями её прямоугольника.
    expected = {key: " ".join(t for t, _ in words) for key, words in refs.items()}
    wrapped = {
        key
        for key, words in refs.items()
        if len({line for _, line in words}) > 1
        and not ocr_grid._single_line(cells[key][1])
    }
    # У строгого разбора уже есть проверка обычных однострочных сеток.
    if (
        strict_attempted
        and not wrapped
        and all(_ocr_role(normalize(expected.get((1, j), ""))) for j in range(1, 5))
    ):
        return []
    rows = grid.read_semantic_grid(*args)
    if (
        len(rows) != max(cells)[0]
        or any(c.grid_method != "units" for c in rows[0].cells)
        or any(c.disputed for row in rows for c in row.cells)
    ):
        return []
    if _values(rows) != expected:
        return []
    # Независимый режим чтения отдельных строк должен воспроизвести
    # каждую ячейку на обоих масштабах, включая знак и разделитель.
    records = {}
    for block in (False, True):
        subset = {k: img for k, img in images.items() if (k[1] in wrapped) == block}
        if subset:
            records.update(ocr_grid._read_cells(subset, run, directory, block=block))
    for (scale, key), image in images.items():
        reading = grid._reading(records.get((scale, key), ""))
        if reading.text != expected[key] or not 80 <= reading.confidence <= 100:
            return []
        if (
            key[0] > 1
            and lexeme(reading.text)
            and (
                not ocr_grid._single_line(image)
                or not ocr_grid._digits(image, reading.text)
            )
        ):
            return []
    return rows


def _values(rows):
    values = {}
    for i, row in enumerate(rows, 1):
        fields = row_cells(row)
        for j, column in enumerate("ABCD", 1):
            if column in fields:
                values[i, j] = fields[column].text
    return values


def _extra_readings(path, pgm, cells, render, run):
    extra = path.with_name("second.pgm")
    extra.write_bytes(render())
    _, enlarged = documents._tesseract(run, extra, True, True)
    if not enlarged:
        return {}
    try:
        native = _native_read(path, pgm, cells, run)
    except (OSError, documents.DocumentError):
        native = {}
    return {"native": native, "enlarged": enlarged}


def _enlarged_words(cells, tsv, page):
    """Дополнительное чтение может оспорить число даже при низкой уверенности."""
    groups = word_groups(tsv)
    if not cells or not groups:
        return None
    top = min(box[1] for box, _ in cells.values())
    bottom = max(box[3] for box, _ in cells.values())
    refs = {}
    for line in groups.values():
        for text, left, right, y, b, _ in line:
            if len(line) == 1 and text == str(page) and (b <= top or y >= bottom):
                continue
            for key, ((x, a, u, v), image) in cells.items():
                if image and x <= left < right <= u and a <= y < b <= v:
                    refs.setdefault(key, []).append(text)
                    break
            else:
                # Знак на границе или число в пустой ячейке нельзя
                # безопасно приписать одной позиции.
                if re.search(r"\d|[+−±–—-]", text):
                    return None
    return refs


def _dispute(row):
    for item in row.cells:
        item.number = None
        item.disputed = True


def check_alternatives(rows, render, *, native=None, enlarged=None):
    """Расхождение цифр остаётся запретом и при запасном способе сверки запятой."""
    native = native or {}
    refs = {}
    if enlarged and rows:
        refs = _enlarged_words(
            grid_cells(render(), embedded=True), enlarged, rows[0].page
        )
        if refs is None:
            for row in rows[1:]:
                _dispute(row)
            return
    for i, row in enumerate(rows[1:], 2):
        fields = row_cells(row)
        for j, column in enumerate("ABCD", 1):
            cell = fields.get(column)
            if cell is None or cell.number is None:
                continue
            key = i, j
            value = lexeme(cell.text)
            raw = [r.text for r in native[key][1:]] if key in native else []
            observed = " ".join(refs.get(key, ()))
            # При пропущенной запятой на обоих рендерах страницы требуется
            # согласие обоих чтений исходного растра с проверенной ячейкой.
            if (
                value
                and "." in value
                and len(raw) == 2
                and all(lexeme(t) == value for t in raw)
                and observed.removesuffix(" ,") == value.replace(".", "")
            ):
                continue
            if _votes([cell.text, observed, *raw]) != value:
                _dispute(row)
                break


def read_supported_grid(path, pgm, layer, tsv, page, run, render, plain, advise_grid):
    run = _read_batches_once(run)
    args = (pgm, layer, tsv, page, run, path.parent, render)
    crops = grid._crops(pgm, render)
    if not crops:
        return []
    cells, images = crops
    if plain:
        if plain != cells:
            return []
        return _plain_grid(args, cells, images, strict_attempted=True)
    if not _caption(cells, tsv):
        if not _clean_margins(pgm) or not _clean_margins(render()):
            return []
        return _plain_grid(args, cells, images, strict_attempted=False)
    if advise_grid is not None:
        context = advise_grid(path, pgm, tsv, render, run) or {}
    else:
        rows = grid.read_semantic_grid(*args)
        if os.getenv("AUDIT_GRID_RECHECK") == "0" or (
            rows and not any(c.disputed for r in rows for c in r.cells)
        ):
            return rows
        refs = grid._references(cells, tsv)
        if not refs or not images:
            return rows
        if not rows:
            records = grid._read_cells(
                images, run, path.parent, "rus", block=True, allow_missing=True
            )
            if not _conflict(records, cells, refs):
                return []
        try:
            context = _extra_readings(path, pgm, cells, render, run)
        except (OSError, documents.DocumentError):
            return rows
        if not context:
            return rows
    recovered = grid.read_semantic_grid(*args, **context)
    native, enlarged = context.get("native"), context.get("enlarged")
    if recovered and (native or enlarged):
        check_alternatives(recovered, render, native=native, enlarged=enlarged)
    return recovered
