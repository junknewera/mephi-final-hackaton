"""Новые пробные страницы без текстового слоя. Нужны Poppler и Tesseract."""

import shutil
import subprocess
import unittest
import zlib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from auditor.documents import _tesseract, command, pdf
from auditor.ocr_grid import _digits, _read_cells, read_grid
from auditor.rules import Result, check_budget

ROWS = (
    ("Работа", "Часы", "Цена", "Сумма"),
    ("Настилка", "6", "243", "1458"),
    ("Полировка", "7", "319", "2233"),
    ("Итого", "", "", "3691"),
)


def page(stream, resource, obj):
    parts = (
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Count 1/Kids[3 0 R]>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 600 800]/Resources<<"
        + resource
        + b" 5 0 R>>>>/Contents 4 0 R>>",
        b"<</Length %d>>\nstream\n" % len(stream) + stream + b"\nendstream",
        obj,
    )
    data = b"%PDF-1.5\n"
    offsets = b"0000000000 65535 f \n"
    for index, part in enumerate(parts, 1):
        offsets += b"%010d 00000 n \n" % len(data)
        data += b"%d 0 obj\n" % index + part + b"\nendobj\n"
    return (
        data
        + b"xref\n0 6\n"
        + offsets
        + b"trailer << /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % len(data)
    )


def scan(
    rows=ROWS,
    *,
    xs=(44, 226, 318, 432, 550),
    step=46,
    stroke: float = 1,
    scale=1600,
    extra=b"",
    size=14,
    right=False,
):
    glyphs = b"".join(b"/uni%04X" % c for c in range(ord("А"), ord("я") + 1))
    font = (
        b"<</Type/Font/Subtype/TrueType/BaseFont/DejaVuSansMono/FirstChar 32/LastChar 191/Widths["
        + b"602 " * 160
        + b"]/Encoding<</Type/Encoding/BaseEncoding/WinAnsiEncoding/Differences[128"
        + glyphs
        + b"]>>>>"
    )
    top = 664
    stream = f"{stroke} w\n".encode()
    for x in xs:
        stream += f"{x} {top} m {x} {top - step * len(rows)} l S\n".encode()
    for j in range(len(rows) + 1):
        y = top - step * j
        stream += f"{xs[0]} {y} m {xs[-1]} {y} l S\n".encode()
    for j, row in enumerate(rows):
        for i, word in enumerate(row):
            if word:
                x = (
                    xs[i] + 12
                    if i == 0
                    else (xs[i] + xs[i + 1] - size * 0.602 * len(word)) / 2
                )
                if right and j and i:
                    x = xs[i + 1] - 12 - size * 0.602 * len(word)
                y = top - step * (j + 0.5) - size * 0.36
                blob = bytes(
                    ord(c) - ord("А") + 128 if ord(c) > 127 else ord(c) for c in word
                )
                stream += f"BT /F {size} Tf {x} {y} Td <{blob.hex()}> Tj ET\n".encode()
    template = page(stream + extra, b"/Font<</F", font)
    pgm = subprocess.run(
        ["pdftoppm", "-scale-to", str(scale), "-gray", "-singlefile", "-"],
        input=template,
        capture_output=True,
        check=True,
        timeout=15,
    ).stdout
    _, dim, _, pixels = pgm.split(b"\n", 3)
    w, h = dim.split()
    data = zlib.compress(pixels)
    obj = (
        b"<</Type/XObject/Subtype/Image/Width %s/Height %s/ColorSpace/DeviceGray/BitsPerComponent 8/Filter/FlateDecode/Length %d>>\nstream\n"
        % (w, h, len(data))
        + data
        + b"\nendstream"
    )
    return page(b"600 0 0 800 0 0 cm /S Do", b"/XObject<</S", obj)


def audit(data):
    doc = pdf(data, "budget", "grid.pdf")
    result = Result({"budget": doc})
    check_budget(result, doc)
    return doc, result


ALT = (
    ("Услуга", "Тариф", "Количество", "Стоимость"),
    ("Бурение", "182", "8", "1456"),
    ("Подвоз", "274", "4", "1096"),
    ("Всего", "", "", "2552"),
)
OTHER = {
    "rows": ALT,
    "xs": (30, 174, 297, 444, 567),
    "scale": 1800,
    "step": 38,
    "stroke": 1.5,
    "right": True,
}
THIN = {"scale": 2000, "stroke": 0.7, "step": 34}
SHIFTED = (
    ("Услуга", "Тариф", "Количество", "Стоимость"),
    ("Монтаж", "164", "12", "1968"),
    ("Покрытие", "29", "21", "609"),
    ("Всего", "", "", "2577"),
)
WIDE = {**OTHER, "rows": SHIFTED, "scale": 1600, "step": 42, "stroke": 1}


@unittest.skipUnless(
    all(
        shutil.which(x)
        for x in ("pdftoppm", "tesseract", "pdfinfo", "pdfimages", "pdftotext")
    )
    and Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf").is_file(),
    "Нужны Poppler, Tesseract и DejaVu Sans Mono",
)
class GridScans(unittest.TestCase):
    def test_detached_decimal(self):
        doc, result = audit(scan(**THIN, extra=b"0 g 371 608 1.2 1.2 re f"))
        self.assertEqual(doc.unverified_raster_pages, {1})
        self.assertEqual(result.checks["budget_total"], {"manual": 1})
        self.assertFalse(any(c["claimed"] == "1458.00" for c in result.calculations))

    def test_latin_names(self):
        for name in ("Windows", "AutoCAD"):
            with self.subTest(name=name):
                rows = ROWS[:1] + ((name, *ROWS[1][1:]),) + ROWS[2:]
                doc, result = audit(scan(rows=rows))
                self.assertIn(name, [c.text for r in doc.fragments for c in r.cells])
                self.assertEqual(result.checks["budget_product"], {"passed": 2})
                self.assertEqual(result.checks["budget_total"], {"passed": 1})

    def test_page_text_without_tsv(self):
        def text_only(*args, **kwargs):
            return _tesseract(*args, **kwargs)[0], None

        with patch("auditor.documents._tesseract", side_effect=text_only):
            doc, result = audit(scan())
        self.assertEqual(doc.unverified_raster_pages, {1})
        self.assertEqual(result.checks["budget_total"], {"manual": 1})
        self.assertFalse(result.calculations)

    def test_swapped_local_roles(self):
        def swapped(*args, **kwargs):
            records = _read_cells(*args, **kwargs)
            for k, v in records.items():
                label = v.split("\t")[-1]
                if label in ("Часы", "Цена"):
                    records[k] = v.replace(label, "Цена" if label == "Часы" else "Часы")
            return records

        with patch("auditor.ocr_grid._read_cells", side_effect=swapped):
            doc, result = audit(scan(**THIN))
        self.assertEqual(doc.unverified_raster_pages, {1})
        self.assertFalse(result.calculations)

    def test_bilingual_header_noise(self):
        def noisy_page(*args, **kwargs):
            layer, tsv = _tesseract(*args, **kwargs)
            assert tsv is not None
            lines = [
                line.rsplit("\t", 2)[0] + "\t37\tЦeн4"
                if line.endswith("\tЦена")
                else line
                for line in tsv.splitlines()
            ]
            return layer.replace("Цена", "Цeн4"), "\n".join(lines)

        with (
            patch("auditor.documents._tesseract", side_effect=noisy_page),
            patch("auditor.ocr_grid._read_cells", wraps=_read_cells) as calls,
        ):
            doc, result = audit(scan(**THIN))
        self.assertEqual(result.checks["budget_product"], {"passed": 2})
        self.assertEqual(result.checks["budget_total"], {"passed": 1})
        self.assertFalse(doc.unverified_raster_pages)
        self.assertEqual(calls.call_count, 2)
        self.assertEqual(calls.call_args.args[3], "rus")
        self.assertTrue(all(key[0] == 1 for _, key in calls.call_args.args[0]))

    def test_empty_page_ocr(self):
        with patch("auditor.documents._tesseract", return_value=("", None)):
            doc, result = audit(scan(**THIN))
        self.assertEqual(result.checks["budget_product"], {"passed": 2})
        self.assertEqual(result.checks["budget_total"], {"passed": 1})
        self.assertFalse(doc.unverified_raster_pages)
        self.assertTrue(
            all(
                c.ocr and "пикс." in c.location
                for row in doc.fragments
                for c in row.cells
            )
        )

    def test_second_line_and_sign_with_no_page_ocr(self):
        for mark in (
            b"0 g 268 600 4 4 re f",
            b"0.96 g 245 612 9 1 re f",
            b"0 g 250 730 12 4 re f",
        ):
            with (
                self.subTest(mark=mark),
                patch("auditor.documents._tesseract", return_value=("", None)),
            ):
                doc, result = audit(scan(extra=mark, **THIN))
                self.assertEqual(doc.unverified_raster_pages, {1})
                self.assertFalse(result.calculations)

    def test_scale_and_alignment(self):
        examples = (
            (
                ("Услуга", "Часы", "Тариф", "Стоимость"),
                ("Промывка", "12", "134", "1608"),
                ("Упаковка", "16", "87", "1392"),
                ("Итого", "", "", "3000"),
            ),
            (
                ("Работа", "Количество", "Цена", "Сумма"),
                ("Сварка", "13", "102,40", "1331,20"),
                ("Окраска", "22", "88,25", "1941,50"),
                ("Всего", "", "", "3272,70"),
            ),
        )
        before = after = 0
        for rows in examples:
            for scale, step, right in (
                (1450, 37, False),
                (1700, 52, True),
                (2200, 40, True),
            ):
                with self.subTest(scale=scale, header=rows[0]):
                    data = scan(
                        rows=rows,
                        scale=scale,
                        step=step,
                        right=right,
                        stroke=0.9,
                        xs=(25, 180, 327, 437, 574),
                    )
                    with patch("auditor.ocr_grid.read_grid", return_value=[]):
                        _, baseline = audit(data)
                    doc, candidate = audit(data)
                    before += len(baseline.calculations)
                    after += len(candidate.calculations)
                    if not candidate.calculations:
                        self.assertEqual(
                            candidate.checks["budget_total"], {"manual": 1}
                        )
                        continue
                    self.assertEqual(candidate.checks["budget_product"], {"passed": 2})
                    self.assertEqual(candidate.checks["budget_total"], {"passed": 1})
                    cells = {c.id: c.text for row in doc.fragments for c in row.cells}
                    for i, operation in enumerate(candidate.calculations[:2], 2):
                        self.assertEqual(
                            tuple(cells[k] for k in operation["sources"]),
                            rows[i - 1][1:],
                        )
                    self.assertEqual(cells["budget:p1:r4:D4"], rows[-1][-1])
        self.assertGreater(after, before)

    def test_conflict_between_page_and_cell(self):
        data = scan(**THIN)
        gray = subprocess.run(
            ["pdftoppm", "-scale-to", "1800", "-gray", "-singlefile", "-"],
            input=data,
            capture_output=True,
            check=True,
            timeout=15,
        ).stdout
        with TemporaryDirectory() as work:
            path = Path(work) / "image.pgm"
            path.write_bytes(gray)
            layer, tsv = _tesseract(command, path, True, True)
            outputs = []
            second = subprocess.run(
                ["pdftoppm", "-scale-to", "2400", "-gray", "-singlefile", "-"],
                input=data,
                capture_output=True,
                check=True,
                timeout=15,
            ).stdout

            def record(*args):
                outputs.append(command(*args))
                return outputs[-1]

            def recover(source, run):
                return read_grid(gray, layer, source, 3, run, work, lambda: second)

            self.assertEqual(len(recover(tsv, record)), len(ROWS))
            self.assertEqual(len(outputs), 1)
            self.assertFalse(read_grid(gray, "", None, 3, record, work, lambda: gray))
            self.assertFalse(
                read_grid(gray, "243", None, 3, record, work, lambda: second)
            )
            self.assertEqual(len(outputs), 1)

            def change(source, field, value):
                lines = source.splitlines()
                index = next(i for i, s in enumerate(lines) if s.endswith("\t243"))
                parts = lines[index].split("\t")
                if field is None:
                    del lines[index]
                else:
                    parts[field] = value
                    lines[index] = "\t".join(parts)
                return "\n".join(lines)

            for field, value in (
                (10, "79.9"),
                (6, "1"),
                (11, "248"),
                (11, "-243"),
                (None, None),
            ):
                with self.subTest(field=field, value=value):
                    self.assertFalse(
                        recover(change(tsv, field, value), lambda *_: outputs[0])
                    )
                    altered = change(outputs[0], field, value)
                    self.assertFalse(recover(tsv, lambda *_, data=altered: data))

    def test_cells_match_scan(self):
        for params, original, order in ((THIN, ROWS, "BCD"), (WIDE, SHIFTED, "CBD")):
            with self.subTest(order=order):
                doc, result = audit(scan(**params))
                self.assertEqual(doc.ocr_sources, {1: "tesseract"})
                self.assertEqual(result.checks["budget_product"], {"passed": 2})
                self.assertEqual(result.checks["budget_total"], {"passed": 1})
                self.assertFalse(doc.unverified_raster_pages)
                by_id = {c.id: c for row in doc.fragments for c in row.cells}
                for n, calc in enumerate(result.calculations[:2], 2):
                    refs = [f"budget:p1:r{n}:{key}{n}" for key in order]
                    self.assertEqual(calc["sources"], refs)
                    for key, ref in zip(order, refs):
                        cell = by_id[ref]
                        self.assertEqual(cell.text, original[n - 1][ord(key) - 65])
                        self.assertIn("пикс.", cell.location)
                        self.assertTrue(cell.ocr and cell.page == 1)

    def test_missing_page_observation(self):
        doc, result = audit(scan(**OTHER))
        self.assertEqual(doc.unverified_raster_pages, {1})
        self.assertFalse(result.calculations)

    def test_existing_readable_page_keeps_its_sources(self):
        doc, result = audit(scan())
        self.assertEqual(result.checks["budget_total"], {"passed": 1})
        self.assertFalse(
            any("пикс." in c.location for row in doc.fragments for c in row.cells)
        )

    def test_missing_item_and_ambiguous_header(self):
        for rows in (
            ROWS[:1] + (("Настилка", "6", "", "1458"),) + ROWS[2:],
            (("Работа", "Цена", "Цена", "Сумма"),) + ROWS[1:],
            (("Работа", "Часы", "Цена", "Сумма USD"),) + ROWS[1:],
            ROWS[:2] + (ROWS[0],) + ROWS[2:],
        ):
            with self.subTest(rows=rows):
                doc, result = audit(scan(rows=rows, **THIN))
                self.assertEqual(result.checks["budget_total"], {"manual": 1})
                self.assertFalse(
                    any(
                        "пикс." in c.location
                        for row in doc.fragments
                        for c in row.cells
                    )
                )

    def test_no_guess_from_total(self):
        changed = ROWS[:1] + (("Настилка", "6", "243", "1418"),) + ROWS[2:]
        _doc, result = audit(scan(rows=changed, **THIN))
        self.assertEqual(result.checks["budget_total"], {"failed": 1})
        self.assertEqual(result.checks["budget_product"], {"passed": 1, "failed": 1})
        self.assertEqual(result.calculations[0]["claimed"], "1418.00")
        self.assertEqual(result.calculations[0]["computed"], "1458.00")

    def test_no_recovery_with_extra_ink(self):
        for extra in (
            b"0.9 g 243 612 9 1 re f",
            b"0 g 235 740 30 5 re f",
            b"1 g 315 602 6 21 re f",
            b"0 g 317 609 12 1 re f",
        ):
            with self.subTest(extra=extra):
                doc, result = audit(scan(extra=extra, **THIN))
                self.assertEqual(result.checks["budget_total"], {"manual": 1})
                self.assertFalse(
                    any(
                        "пикс." in c.location
                        for row in doc.fragments
                        for c in row.cells
                    )
                )


class DigitInk(unittest.TestCase):
    def test_detached_mark_in_digit_projection(self):
        for scale in (1, 2):
            w, h = 24 * scale, 20 * scale
            data = bytearray([255]) * (w * h)
            for y in range(3 * scale, 15 * scale):
                for x in (4 * scale, 14 * scale):
                    data[y * w + x : y * w + x + 4 * scale] = bytes(4 * scale)
            head = b"P5\n%d %d\n255\n" % (w, h)
            self.assertTrue(_digits(head + data, "11"))
            for level in (0, 254):
                data[17 * scale * w + 6 * scale] = level
                self.assertFalse(_digits(head + data, "11"))

    def test_weak_stroke_before_or_between_digits(self):
        for paper in (255, 195):
            image = bytearray([paper]) * 48 * 24
            for y in range(5, 19):
                for x in (12, 31):
                    image[y * 48 + x : y * 48 + x + 5] = bytes(5)
            header = b"P5\n48 24\n255\n"
            self.assertTrue(_digits(header + image, "11"))
            for x in (3, 20):
                for shade in (paper - 1, min(255, paper + 1), 0):
                    if shade == paper:
                        continue
                    marked = image.copy()
                    marked[12 * 48 + x : 12 * 48 + x + 6] = bytes([shade]) * 6
                    self.assertFalse(_digits(header + marked, "11"))
