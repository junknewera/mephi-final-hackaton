"""Verify individual lines in an otherwise unreadable scanned estimate."""

import logging
import re
from itertools import pairwise

from .ocr_columns import _header_groups, _line, _verify_rows
from .ocr_grid import _read_cells
from .ocr_layout import inspect_raster, word_groups
from .rules_budget import SUBTOTAL, TOTAL
from .rules_core import normalize
from .table_formats import _ocr_complete, _row

# These notes can change the meaning of an entire column, even outside the crop.
_MODIFIER = re.compile(
    r"[$€%]|\b(?:тыс|млн|миллион|миллиард|млрд|валют|евро|доллар|usd|eur|ндс|скидк|наценк|удержан|доплат|аванс|коэффициент|копе)\w*"
)


def _bands(groups, boxes):
    # Table Transformer labels 1, 2 and 5 are columns, rows and spanning cells.
    if any(box[0] == 5 for box in boxes):
        return []
    bands = sorted((b for b in boxes if b[0] == 2), key=lambda b: b[3])
    if len(bands) < 2:
        return []
    selected = []
    for _, score, left, top, right, bottom in bands:
        if score < 0.9:
            return []
        hits = [
            i
            for i, g in enumerate(groups)
            if any(top <= (w[3] + w[4]) / 2 < bottom for w in g)
        ]
        if len(hits) != 1:
            return []
        (i,) = hits
        if selected and i != selected[-1] + 1:
            return []
        if not all(
            x < right and r > left and top <= (y + b) / 2 < bottom
            for _, x, r, y, b, _ in groups[i]
        ):
            return []
        selected.append(i)
    return selected


def _rows(page, groups, selected, heading, boxes):
    # A long label can cover several predicted columns. The actual number
    # must overlap that label, always in the same unique column. Accept only
    # one token per numeric field; a split amount is left for a human.
    columns = [(b[2], b[4]) for b in boxes if b[0] == 1 and b[1] >= 0.9]
    assigned = {}
    rows = []
    h = groups[selected[0]]
    for i in selected:
        words = groups[i]
        if len(words) < len(heading) or any(a[2] >= b[1] for a, b in pairwise(words)):
            return []
        if min(w[4] for w in words) <= max(w[3] for w in words):
            return []
        data = {}
        offset = 0
        for role, (a, b) in heading.items():
            if not rows:
                data[role] = _line(h[a : b + 1])
                continue
            count = len(words) - len(heading) + 1 if role == "name" else 1
            parts = words[offset : offset + count]
            offset += count
            data[role] = _line(parts)
            left, right = parts[0][1], parts[-1][2]
            if left >= h[b][2] or right <= h[a][1]:
                return []
            if role == "name":
                continue
            centre = (left + right) / 2
            hits = [c for c in columns if c[0] <= centre < c[1]]
            if len(hits) != 1 or assigned.setdefault(role, hits[0]) != hits[0]:
                return []
        if rows and (
            not _ocr_complete(data, False)
            or SUBTOTAL.match(normalize(data["name"]))
            or TOTAL.fullmatch(normalize(data["name"]))
        ):
            return []
        values = [(n, text, 1) for n, text in enumerate(data.values(), 1)]
        row = _row(f"budget:p{page}", f"стр. {page}", i + 1, values, page, True)
        row.text = _line(words)
        for cell in row.cells:
            cell.ocr_lines = (i + 1,)
        rows.append(row)
    return rows if len(set(assigned.values())) == len(heading) - 1 else []


def _confirm(rows, groups, heading, gray, rendered, run, directory):
    # The two full-page OCR passes can share the same digit error. Re-read
    # only already agreed numbers as independent crops at another resolution.
    w, h = map(int, gray.split(b"\n", 2)[1].split())
    _, dims, _, pixels = rendered.split(b"\n", 3)
    width, height = map(int, dims.split())
    if (w, h) == (width, height) or len(pixels) != width * height:
        return False
    images = {}
    for i, row in enumerate(rows):
        if any(c.disputed for c in row.cells):
            continue
        offset = 0
        for j, (role, cell) in enumerate(zip(heading, row.cells, strict=True)):
            _, x, r, y, b, _ = groups[i][offset]
            offset += len(cell.text.split())
            if role in {"name", "index"}:
                continue
            pad = max(3, round((b - y) * height / h / 3))
            left = max(0, round(x * width / w) - pad)
            right = min(width, round(r * width / w) + pad)
            top = max(0, round(y * height / h) - pad)
            bottom = min(height, round(b * height / h) + pad)
            body = b"".join(
                pixels[t * width + left : t * width + right] for t in range(top, bottom)
            )
            images[i, j] = f"P5\n{right - left} {bottom - top}\n255\n".encode() + body
    if not images:
        return False
    found = _read_cells(images, run, directory, "eng")
    for i, j in images:
        groups_found = list(word_groups(found.get((i, j), "")).values())
        if len(groups_found) == 1 and len(groups_found[0]) == 1:
            word = groups_found[0][0]
            if word[0] == rows[i].cells[j].text and 80 <= word[5] <= 100:
                continue
        for cell in rows[i].cells:
            cell.disputed = True
            cell.number = None
    return True


def _recover(gray, page, first, tsv, boxes, render, run, directory):
    groups = list(word_groups(tsv).values())
    if not first or not 2 <= len(groups) <= 200 or any(len(g) > 100 for g in groups):
        return []
    if any(_MODIFIER.search(normalize(_line(g))) for g in groups + first):
        return []
    headers = _header_groups(groups)
    if len(headers) != 1:
        return []
    ((start, heading),) = headers
    if set(heading) - {"index"} != {"name", "quantity", "price", "amount"}:
        return []
    selected = _bands(groups, boxes)
    if not selected or start != selected[0]:
        return []
    # Rebuild the first reading of the heading in physical order. A swap
    # between hours and rate leaves the product unchanged but corrupts the audit.
    top = min(w[3] for w in groups[start])
    bottom = max(w[4] for w in groups[start])
    original = sorted(
        (w for g in first for w in g if top <= (w[3] + w[4]) / 2 < bottom),
        key=lambda w: w[1],
    )
    if normalize(_line(original)) != normalize(_line(groups[start])):
        return []
    checked = inspect_raster(gray, tsv, headings={start + 1})
    if checked.disputed is None or start + 1 in checked.disputed:
        return []
    rows = _rows(page, groups, selected, heading, boxes)
    if not rows or not _verify_rows(rows, groups, first, start, heading, checked):
        return []
    rendered = render()
    if not rendered or not _confirm(
        rows[1:],
        groups[start + 1 : selected[-1] + 1],
        heading,
        gray,
        rendered,
        run,
        directory,
    ):
        return []
    return rows


def read_structure(
    root, gray, page, layer, original_tsv, read_tsv, render, run, directory
):
    first = list(word_groups(original_tsv).values())
    if (
        not first
        or len(first) > 200
        or [w[0] for g in first for w in g] != layer.split()
    ):
        return []
    try:
        from .table_transformer import locate

        boxes = locate(root, gray)
    except Exception:  # noqa: BLE001
        # Optional native runtime has its own set of exception types.
        logging.getLogger(__name__).warning(
            "Table Transformer недоступен. Страница оставлена для ручной проверки."
        )
        return []
    if not boxes:
        return []
    return _recover(gray, page, first, read_tsv(), boxes, render, run, directory)
