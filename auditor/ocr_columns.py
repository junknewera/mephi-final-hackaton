"""Second, row-oriented OCR of a borderless estimate on one raster page."""

import re
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory

from .ocr_layout import inspect_raster, word_groups
from .rules_budget import SUBTOTAL, TOTAL, TableCell
from .rules_core import normalize
from .rules_fields import DATE, parse_date
from .table_formats import (
    _ocr_heading,
    _ocr_plain_text,
    _ocr_table,
    _preamble_numbers,
    _row,
)

NUMBER_OR_SIGN = re.compile(r"\d|[+−±–—-]")


def _line(words):
    return " ".join(w[0] for w in words)


def _heading(group):
    line = _line(group)
    words = list(re.finditer(r"\S+", line))
    if len(words) != len(group):
        return None
    return _ocr_heading(line, words, [(w[1], w[2]) for w in group])


def _header_groups(groups):
    return [(i, heading) for i, g in enumerate(groups) if (heading := _heading(g))]


def _preamble(text):
    # A slash or dash inside a marked document identifier is not a separator
    # between monetary fields. Do not ignore a second number after the ID.
    rest = re.sub(
        r"(?:№|\bno\.?)\s*[а-яa-z0-9]+(?:[-/][а-яa-z0-9]+)*(?=\s|$)",
        " ",
        text,
        count=1,
        flags=re.IGNORECASE,
    )

    def calendar_day(match):
        try:
            parse_date(match[0].lower())
        except ValueError:
            return match[0]
        return " "

    return _preamble_numbers(
        re.sub(rf"(?<![\w.,]){DATE}(?!\w)", calendar_day, rest, flags=re.IGNORECASE)
    )


def _signature(text):
    # Only signed-off text without financial terms can follow the total.
    return _ocr_plain_text(re.sub(r"[.,:]", "", text))


def _agree(secondary, original):
    # The first pass can read down each column. Compare numeric tokens in the
    # same physical band, never by order in the page transcript.
    top = min(w[3] for w in secondary)
    bottom = max(w[4] for w in secondary)
    first = sorted(
        (
            w
            for w in original
            if w[3] < bottom and w[4] > top and NUMBER_OR_SIGN.search(w[0])
        ),
        key=lambda w: w[1],
    )
    second = [w for w in secondary if NUMBER_OR_SIGN.search(w[0])]
    return (
        bool(second)
        and len(first) == len(second)
        and all(
            a[0] == b[0]
            and 80 <= a[5] <= 100
            and 80 <= b[5] <= 100
            and min(a[2], b[2]) - max(a[1], b[1]) >= max(a[2] - a[1], b[2] - b[1]) / 2
            for a, b in zip(first, second, strict=True)
        )
    )


def _verify_rows(rows, groups, first, start, heading, checked, *, total=None):
    original = [w for group in first for w in group]
    for i, row in enumerate(rows, start):
        group = groups[i]
        if len(row.cells) != (2 if i == total else len(heading)):
            return False
        uncertain = i != start and (
            i + 1 in checked.disputed or not _agree(group, original)
        )
        offset = 0
        for cell in row.cells:
            words = cell.text.split()
            parts = group[offset : offset + len(words)]
            if words != [w[0] for w in parts]:
                return False
            offset += len(words)
            if not parts:
                return False
            left, right = parts[0][1], parts[-1][2]
            top, bottom = min(w[3] for w in parts), max(w[4] for w in parts)
            cell.location += f" (пикс. {left},{top} - {right},{bottom})"
            if uncertain and isinstance(cell, TableCell):
                cell.number = None
                cell.disputed = True
        if offset != len(group):
            return False
    return True


def _recover(gray, page, first, tsv):
    raw = word_groups(tsv)
    groups = list(raw.values())
    if not first or not 3 <= len(groups) <= 100 or any(len(g) > 100 for g in groups):
        return []
    headers = _header_groups(groups)
    if len(headers) != 1:
        return []
    start, heading = headers[0]
    if set(heading) - {"index"} != {"quantity", "amount", "name", "price"}:
        return []
    prior = _header_groups(first)
    if any(
        list(other) != list(heading)
        or normalize(_line(first[n])) != normalize(_line(groups[start]))
        for n, other in prior
    ):
        return []
    totals = [
        i
        for i in range(start + 2, len(groups))
        if (
            SUBTOTAL.match(normalize(_line(groups[i])))
            or TOTAL.fullmatch(normalize(_line(groups[i][:-1])).rstrip(":."))
        )
        and re.fullmatch(r"[0-9]+(?:[.,][0-9]{1,2})?", groups[i][-1][0])
    ]
    if len(totals) != 1:
        return []
    end = totals[0]
    # Never discard currency, scale, tax or discount notes around a table.
    # The page transcript can split such notes across several columns.
    if any(
        re.search(
            r"[$€₽]|\b(?:тыс|млн|миллион|миллиард|млрд|валют|руб|евро|доллар|usd|eur|ндс|скидк|наценк|удержан|доплат|аванс)\w*",
            normalize(_line(g)),
        )
        for g in groups[:start]
    ):
        return []
    if any(not _signature(_line(g)) for g in groups[end + 1 :]):
        return []
    # Even a corrupted date can resemble several columns. Its digits are
    # excluded only from the search for extra line items, never from the
    # stricter decision about the grand total.
    for group in groups[:start]:
        line = _line(group)
        if (
            _preamble(line) >= 2
            and _preamble(
                re.sub(
                    r"(?<!\d)\d{1,2}[./-]\d{1,2}[./-]\d{4}(?!\d)", " ", line, count=1
                )
            )
            >= 2
        ):
            return []
    if any(max(w[4] for w in a) > min(w[3] for w in b) for a, b in pairwise(groups)):
        return []
    # Account for the entire image. A missed row, sign or decimal point must
    # not be turned into an apparently verified grand total.
    checked = inspect_raster(gray, tsv, headings={start + 1})
    if checked.disputed is None or start + 1 in checked.disputed:
        return []
    selected = set(list(raw)[start:end])
    records = "\n".join(
        line for line in tsv.splitlines() if tuple(line.split("\t")[1:5]) in selected
    )
    lines = [(i + 1, _line(groups[i])) for i in range(start, end)]
    rows = _ocr_table(lines, page, records)
    if len(rows) != len(lines) or len(rows[0].cells) != len(heading):
        return []
    # The caption can span several columns. Require the number to overlap
    # the amount heading, separate from the entire caption.
    summary = groups[end]
    h = groups[start]
    a, b = heading["amount"]
    value = summary[-1]
    label = _line(summary[:-1])
    if (
        list(heading).index("name") != int("index" in heading)
        or next(reversed(heading)) != "amount"
        or value[2] <= h[a][1]
        or value[1] >= h[b][2]
        or summary[-2][2] >= h[a][1]
    ):
        return []
    last = _row(
        f"budget:p{page}",
        f"стр. {page}",
        end + 1,
        [(list(heading).index("name") + 1, label, 1), (len(heading), value[0], 1)],
        page,
        True,
    )
    if not TOTAL.fullmatch(normalize(label).rstrip(":.")):
        for cell in last.cells:
            cell.disputed = True
            cell.number = None
    rows.append(last)
    if not _verify_rows(rows, groups, first, start, heading, checked, total=end):
        return []
    if not checked.complete or any(_preamble(_line(g)) for g in groups[:start]):
        rows[-1].cells[-1].disputed = True
        rows[-1].cells[-1].number = None
    return rows


def secondary_ocr(gray, run, directory):
    with TemporaryDirectory(dir=directory) as tmp:
        path = Path(tmp) / "budget.pgm"
        path.write_bytes(gray)
        return run("tesseract", str(path), "stdout", "-l", "rus", "--psm", "6", "tsv")


def read_columns(gray, page, layer, original_tsv, run, directory, *, read_tsv=None):
    if not original_tsv or len(re.findall(r"\d+", layer)) < 4:
        return []
    groups = word_groups(original_tsv)
    if (
        len({k[1] for k in groups}) < 2
        or len(groups) > 200
        or [w[0] for group in groups.values() for w in group] != layer.split()
    ):
        return []
    # Only retry genuinely fragmented layouts. Two vertically shifted
    # numbers cannot be safely assigned to one line in the second pass.
    bands = sorted(
        (w[3], w[4])
        for group in groups.values()
        for w in group
        if re.search(r"\d", w[0])
    )
    if any(0 < b - c < max(b - a, d - c) / 2 for (a, b), (c, d) in pairwise(bands)):
        return []
    tsv = read_tsv() if read_tsv else secondary_ocr(gray, run, directory)
    return _recover(gray, page, list(groups.values()), tsv)
