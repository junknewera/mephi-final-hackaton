import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from auditor.documents import Document, _budget_scan
from auditor.ocr_layout import word_groups
from auditor.ocr_structure import _recover
from auditor.rules import Result, check_budget
from tests.test_ocr_layout import tsv

ROWS = (
    ((20, "Счёт"), (130, "72"), (270, "от"), (330, "2025")),
    ((20, "Работа"), (240, "Тариф"), (390, "Часы"), (510, "Сумма")),
    ((20, "Сборка"), (105, "ферм"), (240, "620"), (390, "3"), (510, "1860")),
    ((20, "Окраска"), (240, "330"), (390, "4"), (510, "1220")),
    ((20, "Ответственный"), (320, "Соловьёв")),
)
BOXES = [
    *[(2, 0.99, 10, i * 32 - 4, 600, i * 32 + 24) for i in (2, 3, 4)],
    *[
        (1, 0.99, left, 60, right, 155)
        for left, right in ((10, 210), (210, 320), (320, 475), (475, 600))
    ],
]


def image(records):
    pixels = bytearray([255]) * (640 * 240)
    for group in word_groups(records).values():
        for _, x, _, y, _, _ in group:
            pixels[y * 640 + x] = 0
    return b"P5\n640 240\n255\n" + pixels


def render():
    return b"P5\n960 360\n255\n" + b"\xff" * (960 * 360)


def digits():
    return {
        (i, j): tsv((((8, text),),))
        for i, row in enumerate(ROWS[2:4])
        for j, (_, text) in enumerate(row[-3:], 1)
    }


def recover(rows=ROWS, first=None, boxes=BOXES, values=None):
    text = tsv(rows)
    original = list(word_groups(first or text).values())
    with patch(
        "auditor.ocr_structure._read_cells",
        return_value=digits() if values is None else values,
    ):
        return _recover(image(text), 1, original, text, boxes, render, Mock(), None)


def scan(model, enabled=True):
    text = tsv(ROWS)
    doc = Document("budget", "Скан", [], raster_pages={1}, ocr_sources={1: "tesseract"})
    layer = "\n".join(" ".join(w for _, w in row) for row in ROWS)
    runtime = SimpleNamespace(locate=model)
    with (
        TemporaryDirectory() as work,
        patch.dict("sys.modules", {"auditor.table_transformer": runtime}),
        patch("auditor.documents.os") as system,
        patch("auditor.documents._gray_page", return_value=render()),
        patch("auditor.ocr_structure._read_cells", return_value=digits()),
    ):
        system.getenv.return_value = work if enabled else None
        doc.fragments = _budget_scan(
            doc,
            1,
            "",
            layer,
            [],
            text,
            Path(work) / "estimate.pdf",
            Mock(return_value=text),
            gray=image(text),
            cells={},
        )
    result = Result({"budget": doc})
    check_budget(result, doc)
    return doc, result


class TableStructureTests(unittest.TestCase):
    def test_partial_products_have_sources_but_no_grand_total(self):
        doc, result = scan(Mock(return_value=BOXES))
        self.assertEqual(doc.unverified_raster_pages, {1})
        self.assertEqual(result.checks["budget_total"], {"manual": 1})
        self.assertEqual(result.checks["budget_product"], {"passed": 1, "failed": 1})
        self.assertEqual(len(result.calculations), 2)
        cells = {c.id: c for row in doc.fragments for c in row.cells}
        for op in result.calculations:
            for ref in op["sources"]:
                self.assertIn("пикс.", cells[ref].location)

    def test_conflicting_value_disputes_only_its_row(self):
        rows = recover(first=tsv(ROWS).replace("1860", "1869"))
        self.assertTrue(all(c.disputed and c.number is None for c in rows[1].cells))
        self.assertFalse(any(c.disputed for c in rows[2].cells))

    def test_shared_numeric_misread_needs_confirmation(self):
        values = digits()
        values[0, 3] = values[0, 3].replace("1860", "1869")
        for records in (values, {}):
            with self.subTest(records=records):
                rows = recover(values=records)
                self.assertTrue(
                    all(c.disputed and c.number is None for c in rows[1].cells)
                )
                self.assertEqual(rows[2].cells[-1].disputed, not records)

    def test_changed_heading_or_units(self):
        swapped = ((20, "Работа"), (240, "Часы"), (390, "Тариф"), (510, "Сумма"))
        self.assertFalse(recover(first=tsv((ROWS[0], swapped, *ROWS[2:]))))
        self.assertFalse(
            recover(
                (
                    *ROWS,
                    ((10, "Тысяч"), (120, "рублей")),
                )
            )
        )

    def test_uncertain_structure(self):
        for boxes in (
            [],
            BOXES[1:],
            [*BOXES, BOXES[1]],
            [*BOXES, BOXES[-1]],
            [*BOXES, (5, 0.96, 50, 62, 440, 117)],
            [*BOXES[:-1], (1, 0.98, 565, 60, 625, 156)],
        ):
            with self.subTest(boxes=boxes):
                self.assertFalse(recover(boxes=boxes))

    def test_disabled_does_not_load_model(self):
        model = Mock()
        doc, result = scan(model, enabled=False)
        model.assert_not_called()
        self.assertFalse(result.calculations)
        self.assertEqual(doc.unverified_raster_pages, {1})

    def test_missing_model_leaves_manual_review(self):
        with self.assertLogs("auditor.ocr_structure", level="WARNING"):
            doc, result = scan(Mock(side_effect=RuntimeError("weights unavailable")))
        self.assertEqual(doc.unverified_raster_pages, {1})
        self.assertFalse(result.calculations)
